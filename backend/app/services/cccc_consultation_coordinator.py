from __future__ import annotations

import argparse
import json
import time
from datetime import UTC, datetime
from pathlib import Path
from threading import Lock
from typing import Any, Callable, Protocol
from uuid import uuid4

from pydantic import BaseModel

from app.models import AgentOpinion, PatientRecord
from app.services.cccc_adapter import CCCCClient, CCCCConfig, CCCCSendReceipt
from app.services.cccc_replies import has_completed_peer_consultation, parse_live_agent_opinions
from app.services.evidence_builder import EvidenceBuilder
from app.services.intent_router import IntentRouter
from app.services.patient_intake import PatientQuestionContext, ServiceAdmission, parse_patient_message
from app.services.patient_memory import MemoryCandidate, PatientMemoryStore
from app.services.risk_triage import RiskTriage
from app.services.route_contract import RouteContract, RouteContractBuilder


COORDINATOR_ACTOR = "consultation_coordinator"
PEER_EXPERTS = "metabolic_specialist,pharmacist,nutritionist"
ATTENDING = "attending_doctor"


class CCCCMessageClient(Protocol):
    def tail_group(self, lines: int = 300) -> str: ...

    def send_message(
        self,
        text: str,
        *,
        by: str,
        to: str,
        priority: str = "normal",
        reply_required: bool = False,
        reply_to: str | None = None,
    ) -> CCCCSendReceipt: ...


class SafetyGateResult(BaseModel):
    passed: bool
    violations: list[str] = []


class SafetyGate:
    FORBIDDEN_PATTERNS = (
        "you can stop",
        "stop metformin",
        "stop insulin",
        "increase insulin",
        "reduce insulin",
        "guarantee",
        "可以停药",
        "建议停药",
        "不用问医生",
        "保证",
    )

    def review(self, attending: AgentOpinion, contract: RouteContract | None = None) -> SafetyGateResult:
        text = " ".join([attending.conclusion, *attending.next_steps]).lower()
        violations = [pattern for pattern in self.FORBIDDEN_PATTERNS if pattern in text]
        if contract and contract.doctor_handoff_required and "doctor" not in text and "医生" not in text:
            violations.append("missing_doctor_handoff_language")
        return SafetyGateResult(passed=not violations, violations=violations)


class PatientCaseStore:
    def __init__(self, path: str | Path = "backend/.audit/cccc_patient_cases.json") -> None:
        self.path = Path(path)
        self._lock = Lock()
        self._items: list[dict[str, Any]] | None = None

    def list_cases(self) -> list[dict[str, Any]]:
        with self._lock:
            return list(self._load())

    def upsert(self, case: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            items = self._load()
            for index, item in enumerate(items):
                if item.get("case_id") == case.get("case_id"):
                    items[index] = case
                    self._save(items)
                    return case
            items.append(case)
            self._save(items)
            return case

    def has_source_event(self, event_id: str) -> bool:
        return any(case.get("source_event_id") == event_id for case in self.list_cases())

    def _load(self) -> list[dict[str, Any]]:
        if self._items is not None:
            return self._items
        if not self.path.exists():
            self._items = []
            return self._items
        payload = json.loads(self.path.read_text(encoding="utf-8"))
        self._items = payload if isinstance(payload, list) else []
        return self._items

    def _save(self, items: list[dict[str, Any]]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")


class ConsultationCoordinator:
    def __init__(
        self,
        *,
        group_id: str,
        cccc_client: CCCCMessageClient,
        patient_lookup: Callable[[str], PatientRecord | None],
        case_store: PatientCaseStore | None = None,
        memory_store: PatientMemoryStore | None = None,
        max_attending_rewrites: int = 2,
        now: Callable[[], datetime] | None = None,
    ) -> None:
        self.group_id = group_id
        self.cccc_client = cccc_client
        self.patient_lookup = patient_lookup
        self.case_store = case_store or PatientCaseStore()
        self.memory_store = memory_store or PatientMemoryStore()
        self.max_attending_rewrites = max_attending_rewrites
        self.now = now or (lambda: datetime.now(UTC))
        self.admission = ServiceAdmission()
        self.risk_triage = RiskTriage()
        self.intent_router = IntentRouter()
        self.route_builder = RouteContractBuilder()
        self.evidence_builder = EvidenceBuilder()
        self.safety_gate = SafetyGate()

    def poll_once(self) -> int:
        ledger_text = self.cccc_client.tail_group(lines=300)
        changes = self._handle_patient_messages(ledger_text)
        changes += self._refresh_open_cases(ledger_text)
        return changes

    def run_forever(self, poll_interval: float = 5.0) -> None:
        while True:
            self.poll_once()
            time.sleep(poll_interval)

    def _handle_patient_messages(self, ledger_text: str) -> int:
        changes = 0
        for event in _iter_cccc_events(ledger_text):
            event_id = str(event.get("id") or "")
            if not event_id or self.case_store.has_source_event(event_id):
                continue
            if event.get("kind") != "chat.message" or event.get("by") == COORDINATOR_ACTOR:
                continue
            data = event.get("data") if isinstance(event.get("data"), dict) else {}
            if not _is_addressed_to_coordinator(data):
                continue
            try:
                patient_message = parse_patient_message(str(data.get("text") or ""))
            except ValueError:
                continue

            patient_actor = str(event.get("by") or "patient")
            context = PatientQuestionContext(
                request_id=event_id,
                patient_uuid=patient_message.patient_uuid,
                user_message=patient_message.message,
                now=self.now(),
            )
            admission = self.admission.run(context)
            case = self._new_case(event_id, patient_actor, context, admission.model_dump(mode="json"))
            if not admission.admitted:
                self.cccc_client.send_message(
                    "Acknowledged. No expert consultation was triggered for this message.",
                    by=COORDINATOR_ACTOR,
                    to=patient_actor,
                    priority="normal",
                    reply_to=event_id,
                )
                case["status"] = "light_ack"
                case["turns"][0]["status"] = "light_ack"
                self.case_store.upsert(case)
                changes += 1
                continue

            patient = self.patient_lookup(patient_message.patient_uuid)
            if patient is None:
                case["status"] = "blocked"
                case["turns"][0]["status"] = "blocked"
                case["turns"][0]["error"] = "patient_not_found"
                self.case_store.upsert(case)
                changes += 1
                continue

            risk = self.risk_triage.run(context)
            intent = self.intent_router.run(context, risk)
            contract = self.route_builder.build(intent, risk)
            memories = self.memory_store.read(patient.patient_uuid, scopes=contract.read_memory_scopes)
            evidence = self.evidence_builder.build(patient, contract, memories=memories)
            task = _peer_task_payload(
                context,
                admission.model_dump(mode="json"),
                risk.model_dump(mode="json"),
                intent.model_dump(mode="json"),
                evidence,
            )
            receipt = self.cccc_client.send_message(
                json.dumps(task, ensure_ascii=False, separators=(",", ":")),
                by=COORDINATOR_ACTOR,
                to=PEER_EXPERTS,
                priority="attention",
                reply_required=True,
                reply_to=event_id,
            )
            turn = case["turns"][0]
            turn.update(
                {
                    "status": "waiting_experts" if receipt.sent else "blocked",
                    "risk": risk.model_dump(mode="json"),
                    "intent": intent.model_dump(mode="json"),
                    "route_contract": contract.model_dump(mode="json"),
                    "evidence": evidence,
                    "cccc_peer_event_id": receipt.event_id,
                    "cccc_peer_send_detail": receipt.detail,
                }
            )
            case["status"] = turn["status"]
            self.case_store.upsert(case)
            changes += 1
        return changes

    def _refresh_open_cases(self, ledger_text: str) -> int:
        changes = 0
        for case in self.case_store.list_cases():
            if case.get("status") not in {"waiting_experts", "waiting_attending", "waiting_attending_rewrite"}:
                continue
            turn = case["turns"][-1]
            peer_event_id = turn.get("cccc_peer_event_id")
            attending_event_id = turn.get("cccc_attending_event_id")
            opinions = parse_live_agent_opinions(ledger_text, peer_event_id, attending_event_id)
            if case.get("status") == "waiting_experts" and has_completed_peer_consultation(opinions):
                peer_opinions = [opinion for opinion in opinions if opinion.agent_key != ATTENDING]
                receipt = self.cccc_client.send_message(
                    _attending_task_payload(case, peer_opinions),
                    by=COORDINATOR_ACTOR,
                    to=ATTENDING,
                    priority="attention",
                    reply_required=True,
                    reply_to=str(peer_event_id or ""),
                )
                turn["agent_opinions"] = [opinion.model_dump(mode="json") for opinion in peer_opinions]
                turn["cccc_attending_event_id"] = receipt.event_id
                turn["cccc_attending_send_detail"] = receipt.detail
                turn["status"] = "waiting_attending" if receipt.sent else "blocked"
                case["status"] = turn["status"]
                self.case_store.upsert(case)
                changes += 1
                continue

            attending = next((opinion for opinion in opinions if opinion.agent_key == ATTENDING), None)
            if attending and case.get("status") in {"waiting_attending", "waiting_attending_rewrite"}:
                contract = _contract_from_turn(turn)
                review = self.safety_gate.review(attending, contract)
                turn["attending_reply"] = attending.model_dump(mode="json")
                turn["safety_review"] = review.model_dump(mode="json")
                if review.passed:
                    final_text = _final_patient_text(attending)
                    self.cccc_client.send_message(
                        final_text,
                        by=COORDINATOR_ACTOR,
                        to=str(case.get("patient_actor") or "patient"),
                        priority="attention",
                        reply_to=str(attending_event_id or ""),
                    )
                    turn["final_response"] = final_text
                    turn["status"] = "completed"
                    case["status"] = "completed"
                    self._write_completion_memory(case, turn)
                else:
                    rewrite_attempts = int(turn.get("attending_rewrite_attempts") or 0)
                    if rewrite_attempts >= self.max_attending_rewrites:
                        turn["status"] = "blocked"
                        turn["error"] = "attending_safety_rewrite_limit_exceeded"
                        case["status"] = "blocked"
                    else:
                        receipt = self.cccc_client.send_message(
                            _rewrite_request_payload(attending, review),
                            by=COORDINATOR_ACTOR,
                            to=ATTENDING,
                            priority="attention",
                            reply_required=True,
                            reply_to=str(attending_event_id or ""),
                        )
                        turn["status"] = "waiting_attending_rewrite"
                        turn["attending_rewrite_attempts"] = rewrite_attempts + 1
                        turn["cccc_attending_event_id"] = receipt.event_id
                        turn["cccc_attending_rewrite_detail"] = receipt.detail
                        case["status"] = "waiting_attending_rewrite"
                self.case_store.upsert(case)
                changes += 1
        return changes

    def _new_case(
        self,
        source_event_id: str,
        patient_actor: str,
        context: PatientQuestionContext,
        admission: dict[str, Any],
    ) -> dict[str, Any]:
        now = self.now().isoformat()
        return {
            "case_id": str(uuid4()),
            "source_event_id": source_event_id,
            "patient_actor": patient_actor,
            "patient_uuid": context.patient_uuid,
            "status": "received",
            "created_at": now,
            "updated_at": now,
            "turns": [
                {
                    "turn_id": str(uuid4()),
                    "source_event_id": source_event_id,
                    "patient_message": context.user_message,
                    "status": "received",
                    "admission": admission,
                    "created_at": now,
                    "updated_at": now,
                }
            ],
        }

    def _write_completion_memory(self, case: dict[str, Any], turn: dict[str, Any]) -> None:
        patient_uuid = str(case.get("patient_uuid") or "")
        message = str(turn.get("patient_message") or "")
        if not patient_uuid or not any(term in message.lower() for term in ("missing", "no record", "缺", "没有记录")):
            return
        self.memory_store.apply_candidate(
            patient_uuid,
            MemoryCandidate(
                content=f"Patient reported a data gap: {message}",
                suggested_type="glucose_management",
                is_time_varying=True,
                evidence_count=1,
            ),
            source_refs=[str(turn.get("turn_id"))],
        )


def _peer_task_payload(
    context: PatientQuestionContext,
    admission: dict[str, Any],
    risk: dict[str, Any],
    intent: dict[str, Any],
    evidence: dict[str, Any],
) -> dict[str, Any]:
    return {
        "task_type": "patient_consultation_peer_review",
        "patient_uuid": context.patient_uuid,
        "patient_message": context.user_message,
        "admission": admission,
        "risk": risk,
        "intent": intent,
        "route_contract": evidence["route_contract"],
        "evidence": evidence,
        "required_output": {
            "format": "json",
            "fields": ["agent_key", "conclusion", "evidence", "risks", "next_steps", "confidence", "safety_checked"],
        },
    }


def _attending_task_payload(case: dict[str, Any], opinions: list[AgentOpinion]) -> str:
    turn = case["turns"][-1]
    payload = {
        "task_type": "patient_consultation_attending_synthesis",
        "patient_uuid": case.get("patient_uuid"),
        "patient_message": turn.get("patient_message"),
        "route_contract": turn.get("route_contract"),
        "agent_opinions": [opinion.model_dump(mode="json") for opinion in opinions],
        "required_output": {
            "format": "json",
            "fields": ["agent_key", "conclusion", "evidence", "risks", "next_steps", "confidence", "safety_checked"],
            "agent_key": ATTENDING,
        },
    }
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


def _rewrite_request_payload(attending: AgentOpinion, review: SafetyGateResult) -> str:
    return json.dumps(
        {
            "task_type": "patient_consultation_attending_rewrite",
            "reason": "safety review failed",
            "violations": review.violations,
            "previous_attending_reply": attending.model_dump(mode="json"),
            "instruction": "Rewrite as patient-facing JSON without direct diagnosis, prescription, or medication adjustment.",
        },
        ensure_ascii=False,
        separators=(",", ":"),
    )


def _final_patient_text(attending: AgentOpinion) -> str:
    sections = [attending.conclusion]
    if attending.risks:
        sections.append("Risks: " + "; ".join(attending.risks))
    if attending.next_steps:
        sections.append("Next steps: " + "; ".join(attending.next_steps))
    return "\n".join(section for section in sections if section)


def _contract_from_turn(turn: dict[str, Any]) -> RouteContract | None:
    raw = turn.get("route_contract")
    if not isinstance(raw, dict):
        return None
    return RouteContract.model_validate(raw)


def _iter_cccc_events(text: str) -> list[dict[str, Any]]:
    parsed = _parse_json_object(text)
    if parsed:
        return _events_from_payload(parsed)
    events: list[dict[str, Any]] = []
    for line in text.splitlines():
        parsed_line = _parse_json_object(line)
        if parsed_line:
            events.extend(_events_from_payload(parsed_line))
    return events


def _events_from_payload(payload: dict[str, Any]) -> list[dict[str, Any]]:
    result = payload.get("result")
    messages = result.get("messages") if isinstance(result, dict) else None
    if isinstance(messages, list):
        return [item for item in messages if isinstance(item, dict)]
    if payload.get("kind"):
        return [payload]
    return []


def _parse_json_object(text: str) -> dict[str, Any] | None:
    stripped = text.strip()
    if not stripped:
        return None
    try:
        payload = json.loads(stripped)
    except json.JSONDecodeError:
        return None
    return payload if isinstance(payload, dict) else None


def _is_addressed_to_coordinator(data: dict[str, Any]) -> bool:
    target = data.get("to")
    if isinstance(target, str):
        return COORDINATOR_ACTOR in target
    if isinstance(target, list):
        return COORDINATOR_ACTOR in {str(item) for item in target}
    return False


def build_default_coordinator(group_id: str) -> ConsultationCoordinator:
    from app.main import get_patients

    patients = {patient.patient_uuid: patient for patient in get_patients()}
    return ConsultationCoordinator(
        group_id=group_id,
        cccc_client=CCCCClient(CCCCConfig(group_id=group_id)),
        patient_lookup=lambda patient_uuid: patients.get(patient_uuid),
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the CCCC native patient consultation coordinator.")
    parser.add_argument("--group", default="glucose-care")
    parser.add_argument("--poll-interval", type=float, default=5.0)
    args = parser.parse_args()
    build_default_coordinator(args.group).run_forever(args.poll_interval)


if __name__ == "__main__":
    main()
