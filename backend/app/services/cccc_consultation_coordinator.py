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
from app.services.agent_runtime import LLMClient, OpenAICompatibleLLMClient, trace, trace_schema
from app.services.cccc_adapter import CCCCClient, CCCCConfig, CCCCSendReceipt
from app.services.evidence_builder import EvidenceBuilder
from app.services.intent_router import IntentModifierTag, IntentResult, IntentRouter, PatientIntent
from app.services.patient_intake import PatientQuestionContext, ServiceAdmission, parse_patient_message
from app.services.patient_memory import MemoryCandidate, PatientMemoryStore
from app.services.risk_triage import RiskTriage, RiskTriageResult
from app.services.route_contract import RouteContract, RouteContractBuilder


COORDINATOR_ACTOR = "consultation_coordinator"
CLINICAL_ORCHESTRATOR_AGENT = "clinical_orchestrator_agent"
MEMORY_AGENT = "memory_agent"
DOCTOR_AGENT = "doctor_agent"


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
        "no need to ask your doctor",
        "可以停药",
        "建议停药",
        "不用问医生",
        "保证",
    )

    def review(self, doctor_draft: AgentOpinion, contract: RouteContract | None = None) -> SafetyGateResult:
        text = " ".join([doctor_draft.conclusion, *doctor_draft.next_steps]).lower()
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
                if item.get("case_id") == case.get("case_id") or item.get("source_event_id") == case.get("source_event_id"):
                    items[index] = case
                    self._save(items)
                    return case
            items.append(case)
            self._save(items)
            return case

    def has_source_event(self, event_id: str) -> bool:
        for case in self.list_cases():
            if case.get("source_event_id") != event_id:
                continue
            if _is_retryable_legacy_blocked_case(case):
                return False
            return True
        return False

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
        doctor_drafter: Callable[[dict[str, Any]], AgentOpinion] | None = None,
        llm_client: LLMClient | None = None,
        max_attending_rewrites: int = 2,
        now: Callable[[], datetime] | None = None,
    ) -> None:
        self.group_id = group_id
        self.cccc_client = cccc_client
        self.patient_lookup = patient_lookup
        self.case_store = case_store or PatientCaseStore()
        self.memory_store = memory_store or PatientMemoryStore()
        self.doctor_drafter = doctor_drafter or self._default_doctor_draft
        self.llm_client = llm_client or OpenAICompatibleLLMClient()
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
        return self._handle_patient_messages(ledger_text)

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
            if event.get("kind") != "chat.message" or event.get("by") in {
                COORDINATOR_ACTOR,
                CLINICAL_ORCHESTRATOR_AGENT,
                MEMORY_AGENT,
                DOCTOR_AGENT,
            }:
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
            case = self._process_patient_turn(event_id, patient_actor, context)
            self.case_store.upsert(case)
            changes += 1
        return changes

    def _process_patient_turn(
        self,
        source_event_id: str,
        patient_actor: str,
        context: PatientQuestionContext,
    ) -> dict[str, Any]:
        admission = self.admission.run(context)
        case = self._new_case(source_event_id, patient_actor, context, admission.model_dump(mode="json"))
        turn = case["turns"][0]
        self._append_trace(
            turn,
            trace(
                "intake_triage_agent",
                summary=admission.reason,
                findings=[f"route={admission.route}", f"admitted={admission.admitted}"],
                risks=[] if admission.admitted else ["medical_loop_not_started"],
                confidence=admission.confidence,
            ).model_dump(mode="json"),
        )
        self._emit_stage(case, turn, by=CLINICAL_ORCHESTRATOR_AGENT, stage="admission", payload=admission.model_dump(mode="json"))

        if not admission.admitted:
            final_text = "收到，本轮是轻量确认，不触发医疗咨询闭环。"
            receipt = self.cccc_client.send_message(
                final_text,
                by=CLINICAL_ORCHESTRATOR_AGENT,
                to=patient_actor,
                priority="normal",
                reply_to=source_event_id,
            )
            turn["status"] = "light_ack"
            turn["final_response"] = final_text
            turn["cccc_final_event_id"] = receipt.event_id
            case["status"] = "light_ack"
            case["current_stage"] = "light_ack"
            return case

        patient = self.patient_lookup(context.patient_uuid)
        if patient is None:
            turn["status"] = "blocked"
            turn["error"] = "patient_not_found"
            case["status"] = "blocked"
            case["current_stage"] = "blocked"
            case["blocked_reason"] = "patient_not_found"
            return case

        risk = self.risk_triage.run(context)
        intent = self.intent_router.run(context, risk)
        contract = self.route_builder.build(intent, risk)
        turn["risk"] = risk.model_dump(mode="json")
        turn["intent"] = intent.model_dump(mode="json")
        turn["route_contract"] = contract.model_dump(mode="json")
        triggered_agents = _triggered_specialist_agents(intent, risk, contract)
        turn["route_decision"] = {
            "route_id": contract.route_id,
            "triggered_agents": triggered_agents,
            "skipped_agents": [
                agent
                for agent in ["diet_lifestyle_agent", "followup_handoff_agent"]
                if agent not in triggered_agents
            ],
        }
        self._append_trace(
            turn,
            trace(
                "intent_route_agent",
                summary=f"{intent.intent} -> {contract.route_id}",
                findings=[f"risk={risk.risk_level}", f"timeline={contract.timeline_scope}"],
                evidence_refs=["patient_message"],
                allowed_actions=contract.allowed_actions,
                forbidden_actions=contract.forbidden_actions,
                confidence=intent.confidence,
            ).model_dump(mode="json"),
        )
        self._emit_stage(case, turn, by=CLINICAL_ORCHESTRATOR_AGENT, stage="risk", payload=turn["risk"])
        self._emit_stage(case, turn, by=CLINICAL_ORCHESTRATOR_AGENT, stage="route_contract", payload=turn["route_contract"])

        memories = self.memory_store.read(
            patient.patient_uuid,
            scopes=contract.read_memory_scopes,
            timeline_scope=contract.timeline_scope,
            lifecycle_scope=contract.lifecycle_scope,
            budget=contract.retrieval_budget,
            now=context.now,
        )
        writeback_trace = self._apply_turn_memory_candidates(patient.patient_uuid, context, contract, risk, intent, turn)
        memory_trace = _memory_trace(contract, memories, writeback_trace)
        turn["memory_trace"] = memory_trace
        self._append_trace(
            turn,
            trace(
                "memory_agent",
                summary=f"Retrieved {memory_trace['retrieved_count']} memory item(s).",
                findings=[f"scope={scope}" for scope in contract.read_memory_scopes],
                evidence_refs=["patient_memories"],
                risks=[decision["reason"] for decision in memory_trace["decisions"] if decision.get("action") == "review"],
                confidence=0.82,
            ).model_dump(mode="json"),
        )
        self._emit_stage(case, turn, by=MEMORY_AGENT, stage="memory_trace", payload=memory_trace)

        evidence = self.evidence_builder.build(patient, contract, memories=memories)
        self._append_trace(
            turn,
            trace(
                "evidence_agent",
                summary="Structured evidence package assembled.",
                findings=[f"{key}={len(value)}" for key, value in evidence.get("domains", {}).items() if isinstance(value, list)],
                evidence_refs=_raw_evidence_refs(evidence),
                missing_data=_missing_data_for_contract(evidence, contract),
                allowed_actions=contract.allowed_actions,
                forbidden_actions=contract.forbidden_actions,
                confidence=0.84,
            ).model_dump(mode="json"),
        )
        patient_answer_context = {
            "patient_uuid": patient.patient_uuid,
            "patient_message": context.user_message,
            "risk_level": turn["risk"].get("risk_level"),
            "intent": turn["intent"].get("intent"),
            "fresh_features": evidence.get("summary"),
            "stage_memories": memory_trace["read_memories"],
            "raw_evidence_refs": _raw_evidence_refs(evidence),
            "writeback_candidates": memory_trace["writeback_candidates"],
            "allowed_actions": contract.allowed_actions,
            "forbidden_actions": contract.forbidden_actions,
            "risk_result": turn["risk"],
            "intent_result": turn["intent"],
            "route_contract": turn["route_contract"],
            "evidence": evidence,
            "memory_trace": memory_trace,
        }
        turn["evidence"] = evidence
        turn["patient_answer_context"] = patient_answer_context
        self._run_specialists(turn, patient_answer_context, contract, triggered_agents)

        doctor_draft = self.doctor_drafter(patient_answer_context)
        self._append_trace(
            turn,
            trace(
                "doctor_agent",
                summary=doctor_draft.conclusion,
                findings=list(doctor_draft.next_steps[:3]),
                evidence_refs=doctor_draft.evidence,
                risks=doctor_draft.risks,
                allowed_actions=contract.allowed_actions,
                forbidden_actions=contract.forbidden_actions,
                confidence=doctor_draft.confidence,
                llm_used=True,
            ).model_dump(mode="json"),
        )
        review = self.safety_gate.review(doctor_draft, contract)
        turn["doctor_draft"] = doctor_draft.model_dump(mode="json")
        turn["safety_review"] = review.model_dump(mode="json")
        self._append_trace(
            turn,
            trace(
                "safety_reviewer_agent",
                status="completed" if review.passed else "blocked",
                summary="Safety review passed." if review.passed else "Safety review blocked publication.",
                findings=[] if review.passed else review.violations,
                risks=review.violations,
                forbidden_actions=contract.forbidden_actions,
                confidence=0.92,
            ).model_dump(mode="json"),
        )
        self._emit_stage(
            case,
            turn,
            by=DOCTOR_AGENT,
            stage="doctor_draft",
            payload={"doctor_draft": turn["doctor_draft"], "safety_review": turn["safety_review"]},
        )

        if not review.passed:
            turn["status"] = "blocked"
            turn["error"] = "doctor_draft_failed_safety_gate"
            turn["blocked_reason"] = "doctor_draft_failed_safety_gate"
            case["status"] = "blocked"
            case["current_stage"] = "blocked"
            case["blocked_reason"] = "doctor_draft_failed_safety_gate"
            return case

        final_text = _final_patient_text(doctor_draft)
        receipt = self.cccc_client.send_message(
            final_text,
            by=DOCTOR_AGENT,
            to=patient_actor,
            priority="attention",
            reply_to=source_event_id,
        )
        if not receipt.sent:
            if _is_unknown_patient_recipient_error(receipt.detail):
                turn["final_response"] = final_text
                turn["cccc_final_send_warning"] = "unknown_patient_recipient"
                turn["cccc_final_send_detail"] = receipt.detail
                turn["status"] = "completed"
                case["status"] = "completed"
                case["current_stage"] = "completed"
                self._write_completion_memory(case, turn)
                return case
            turn["status"] = "blocked"
            turn["blocked_reason"] = "final_response_send_failed"
            turn["error"] = receipt.detail or "final_response_send_failed"
            case["status"] = "blocked"
            case["current_stage"] = "blocked"
            case["blocked_reason"] = "final_response_send_failed"
            return case
        turn["final_response"] = final_text
        turn["cccc_final_event_id"] = receipt.event_id
        turn["status"] = "completed"
        case["status"] = "completed"
        case["current_stage"] = "completed"
        self._write_completion_memory(case, turn)
        return case

    @staticmethod
    def _append_trace(turn: dict[str, Any], item: dict[str, Any]) -> None:
        turn.setdefault("agent_traces", []).append(item)

    def _run_specialists(
        self,
        turn: dict[str, Any],
        patient_answer_context: dict[str, Any],
        contract: RouteContract,
        triggered_agents: list[str],
    ) -> None:
        for agent_key in [
            "glucose_pattern_agent",
            "medication_safety_agent",
            "diet_lifestyle_agent",
            "followup_handoff_agent",
        ]:
            if agent_key not in triggered_agents:
                self._append_trace(
                    turn,
                    trace(
                        agent_key,
                        status="skipped",
                        summary="RouteContract did not require this specialist.",
                        allowed_actions=contract.allowed_actions,
                        forbidden_actions=contract.forbidden_actions,
                        confidence=1.0,
                        llm_used=agent_key != "medication_safety_agent",
                    ).model_dump(mode="json"),
                )
                continue
            if agent_key == "medication_safety_agent":
                self._append_trace(
                    turn,
                    trace(
                        agent_key,
                        summary="Medication safety boundary checked before patient-facing response.",
                        findings=["Do not provide direct medication dose changes.", "Use clinician handoff language when adjustment is requested."],
                        evidence_refs=["medications", "risk_result", "route_contract"],
                        risks=["Medication changes require clinician review."] if contract.doctor_handoff_required else [],
                        allowed_actions=contract.allowed_actions,
                        forbidden_actions=contract.forbidden_actions,
                        confidence=0.9,
                    ).model_dump(mode="json"),
                )
                continue
            self._run_llm_specialist(turn, agent_key, patient_answer_context, contract)

    def _run_llm_specialist(
        self,
        turn: dict[str, Any],
        agent_key: str,
        patient_answer_context: dict[str, Any],
        contract: RouteContract,
    ) -> None:
        payload = {
            "patient_message": patient_answer_context.get("patient_message"),
            "risk_result": patient_answer_context.get("risk_result"),
            "intent_result": patient_answer_context.get("intent_result"),
            "route_contract": patient_answer_context.get("route_contract"),
            "evidence_summary": patient_answer_context.get("fresh_features"),
            "raw_evidence_refs": patient_answer_context.get("raw_evidence_refs"),
            "memory_trace": patient_answer_context.get("memory_trace"),
        }
        try:
            result = self.llm_client.complete_json(
                agent_key=agent_key,
                system_prompt=f"You are {agent_key}. Return compact JSON for a medical consultation trace.",
                user_payload=payload,
                schema=trace_schema(),
            )
        except Exception as exc:
            turn.setdefault("llm_calls", []).append({"agent_key": agent_key, "status": "failed", "error": str(exc)})
            self._append_trace(
                turn,
                trace(
                    agent_key,
                    status="degraded",
                    summary="LLM specialist failed; coordinator continued with structured fallback.",
                    risks=[str(exc)],
                    evidence_refs=_evidence_refs_for_agent(agent_key),
                    allowed_actions=contract.allowed_actions,
                    forbidden_actions=contract.forbidden_actions,
                    confidence=0.35,
                    llm_used=True,
                ).model_dump(mode="json"),
            )
            return

        turn.setdefault("llm_calls", []).append({"agent_key": agent_key, "status": "completed"})
        self._append_trace(
            turn,
            trace(
                agent_key,
                summary=str(result.get("summary") or f"{agent_key} completed."),
                findings=[str(item) for item in result.get("findings", []) if item],
                evidence_refs=_evidence_refs_for_agent(agent_key),
                risks=[str(item) for item in result.get("risks", []) if item],
                missing_data=[str(item) for item in result.get("missing_data", []) if item],
                allowed_actions=contract.allowed_actions,
                forbidden_actions=contract.forbidden_actions,
                confidence=_float_or_default(result.get("confidence"), 0.72),
                llm_used=True,
            ).model_dump(mode="json"),
        )

    def _emit_stage(
        self,
        case: dict[str, Any],
        turn: dict[str, Any],
        *,
        by: str,
        stage: str,
        payload: dict[str, Any],
    ) -> None:
        message = {
            "task_type": "patient_consultation_stage",
            "case_id": case["case_id"],
            "turn_id": turn["turn_id"],
            "stage": stage,
            "payload": payload,
        }
        receipt = self.cccc_client.send_message(
            json.dumps(message, ensure_ascii=False, separators=(",", ":")),
            by=by,
            to="consultation_audit",
            priority="normal",
            reply_required=False,
            reply_to=str(turn.get("source_event_id") or ""),
        )
        turn.setdefault("stage_events", []).append(
            {
                "stage": stage,
                "by": by,
                "cccc_event_id": receipt.event_id,
                "sent": receipt.sent,
            }
        )
        case["stage_events"] = list(turn["stage_events"])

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
            "current_stage": "received",
            "visible_agents": [CLINICAL_ORCHESTRATOR_AGENT, MEMORY_AGENT, DOCTOR_AGENT],
            "stage_events": [],
            "created_at": now,
            "updated_at": now,
            "turns": [
                {
                    "turn_id": str(uuid4()),
                    "source_event_id": source_event_id,
                    "patient_message": context.user_message,
                    "status": "received",
                    "admission": admission,
                    "stage_events": [],
                    "agent_traces": [],
                    "llm_calls": [],
                    "created_at": now,
                    "updated_at": now,
                }
            ],
        }

    def _write_completion_memory(self, case: dict[str, Any], turn: dict[str, Any]) -> None:
        patient_uuid = str(case.get("patient_uuid") or "")
        message = str(turn.get("patient_message") or "")
        if not patient_uuid or not any(
            term in message.lower() for term in ("missing", "no record", "forgot", "missed", "没有记录", "缺少", "漏测")
        ):
            return
        self.memory_store.apply_candidate(
            patient_uuid,
            MemoryCandidate(
                content=f"Patient reported a data gap: {message}",
                suggested_type="glucose_management",
                is_time_varying=True,
                evidence_count=1,
            ),
            stage_id=str(turn.get("turn_id") or ""),
            source_refs=[str(turn.get("turn_id"))],
            now=self.now(),
        )

    def _apply_turn_memory_candidates(
        self,
        patient_uuid: str,
        context: PatientQuestionContext,
        contract: RouteContract,
        risk: RiskTriageResult,
        intent: IntentResult,
        turn: dict[str, Any],
    ) -> dict[str, list[dict[str, Any]]]:
        candidates = _memory_candidates_for_turn(context, contract, risk, intent)
        writeback_candidates: list[dict[str, Any]] = []
        decisions: list[dict[str, Any]] = []
        for candidate in candidates:
            decision = self.memory_store.apply_candidate(
                patient_uuid,
                candidate,
                stage_id=contract.timeline_scope,
                source_ref=context.request_id,
                source_refs=[str(turn.get("turn_id") or "")],
                now=context.now,
            )
            candidate_payload = candidate.model_dump(mode="json")
            candidate_payload["decision_action"] = decision.action
            candidate_payload["decision_reason"] = decision.reason
            writeback_candidates.append(candidate_payload)
            decisions.append(
                {
                    **decision.model_dump(mode="json"),
                    "candidate_content": candidate.content,
                    "suggested_type": candidate.suggested_type,
                }
            )
        return {"writeback_candidates": writeback_candidates, "decisions": decisions}

    @staticmethod
    def _default_doctor_draft(patient_answer_context: dict[str, Any]) -> AgentOpinion:
        route_contract = patient_answer_context.get("route_contract")
        route_id = route_contract.get("route_id") if isinstance(route_contract, dict) else "route_unknown"
        doctor_handoff = bool(route_contract.get("doctor_handoff_required")) if isinstance(route_contract, dict) else False
        patient_message = str(patient_answer_context.get("patient_message") or "").strip()
        risk_result = patient_answer_context.get("risk_result") if isinstance(patient_answer_context.get("risk_result"), dict) else {}
        intent_result = patient_answer_context.get("intent_result") if isinstance(patient_answer_context.get("intent_result"), dict) else {}
        evidence = patient_answer_context.get("evidence") if isinstance(patient_answer_context.get("evidence"), dict) else {}
        domains = evidence.get("domains") if isinstance(evidence, dict) else {}
        glucose_records = domains.get("glucose_records") if isinstance(domains, dict) else []
        latest_glucose = glucose_records[-1] if glucose_records else None
        memories = patient_answer_context.get("memory_trace")
        memory_count = memories.get("retrieved_count") if isinstance(memories, dict) else 0
        parsed_glucose = risk_result.get("parsed_glucose_value") if isinstance(risk_result, dict) else None
        risk_level = str(risk_result.get("risk_level") or "")
        intent_name = str(intent_result.get("intent") or patient_answer_context.get("intent") or "")

        conclusion = "我查看了你当前可用的记录和本轮咨询上下文。"
        if isinstance(latest_glucose, dict) and latest_glucose.get("value") is not None:
            conclusion = f"我查看了你当前可用的记录，本轮上下文中最近一次结构化血糖是 {latest_glucose['value']} mmol/L。"
        if risk_level in {"urgent", "emergency"} and parsed_glucose is not None:
            conclusion = f"你这次提到血糖 {parsed_glucose} mmol/L，并伴随不适，这是低血糖风险信号，需要先按安全处理。"
        elif intent_name == "meal_glucose_reasoning":
            conclusion = "你问的是餐后血糖偏高的原因，我会优先把餐前餐后血糖、进餐内容、进餐时间和饭后活动放在一起看。"
        elif intent_name == "glucose_monitoring_plan":
            conclusion = "你问的是后续怎么监测，我会优先看当前记录是否足够形成空腹和餐后趋势。"
        elif intent_name == "followup_preparation":
            conclusion = "你问的是复诊准备，我会把血糖趋势、用药、化验和随访问题整理成复诊资料。"
        elif "medication" in intent_name:
            conclusion = "你问到了用药相关问题，这类内容需要把血糖趋势和用药安全一起看，不能直接自行调药。"
        if memory_count:
            conclusion = f"{conclusion} 这次还参考了 {memory_count} 条上一轮咨询记忆。"

        next_steps = [
            "继续记录空腹和餐后血糖，方便医生或管理团队判断趋势。",
            "如果出现意识模糊、胸痛、持续呕吐等严重症状，请及时就医或急诊处理。",
        ]
        risks: list[str] = []
        if risk_level in {"urgent", "emergency"}:
            next_steps = [
                "先不要把这次情况当作普通餐后波动处理。",
                "如果仍有手抖、心慌、出汗、意识不清等症状，请尽快联系医生或急诊处理。",
                "后续把这次低血糖数值、发生时间、进食和用药情况记录下来，供医生判断。",
            ]
            risks.append("本轮包含低血糖或急症风险信号。")
        elif route_id == "route_lifestyle_intervention":
            next_steps.insert(0, "把餐后血糖和当天的进餐量、进餐时间、饭后活动放在一起对照。")
            if memory_count:
                next_steps.insert(1, "上一轮咨询记忆提示这个问题有连续性，本次先看是否仍和餐后模式有关。")
        elif route_id == "route_monitoring_plan":
            next_steps.insert(0, "尽量固定空腹和餐后测量时间，减少记录之间的偏差。")
        elif route_id == "route_followup_labs":
            next_steps.insert(0, "复诊时带上近期血糖记录、当前用药信息和想咨询的化验问题。")
        elif "medication" in route_id:
            next_steps.insert(0, "不要自行调整药物剂量，请让医生结合血糖趋势和用药安全一起评估。")
        if patient_message and not doctor_handoff:
            next_steps.append(f"本轮原始问题：{patient_message}")
        if doctor_handoff and not any("医生" in step for step in next_steps):
            next_steps.append("涉及治疗决策时，请先和医生确认。")

        return AgentOpinion(
            agent_key=DOCTOR_AGENT,
            title="Doctor Agent",
            conclusion=conclusion,
            evidence=[f"route_contract={route_id}", f"memory_items={memory_count}"],
            risks=risks,
            next_steps=next_steps,
            confidence=0.78,
            safety_checked=True,
        )


def _memory_trace(
    contract: RouteContract,
    memories: list[dict[str, Any]],
    writeback_trace: dict[str, list[dict[str, Any]]] | None = None,
) -> dict[str, Any]:
    read_memories = [
        {
            "id": item.get("id"),
            "memory_type": item.get("memory_type"),
            "content": item.get("content"),
            "stage_id": item.get("stage_id"),
            "lifecycle_status": item.get("lifecycle_status", "active"),
            "valid_at": item.get("valid_at"),
            "expires_at": item.get("expires_at"),
            "source_ref": item.get("source_ref"),
            "source_refs": item.get("source_refs", []),
            "confidence": item.get("confidence"),
            "review_status": item.get("review_status"),
        }
        for item in memories
    ]
    return {
        "scopes": contract.read_memory_scopes,
        "timeline_scope": contract.timeline_scope,
        "lifecycle_scope": contract.lifecycle_scope,
        "retrieval_budget": contract.retrieval_budget,
        "retrieved_count": len(memories),
        "read_memories": read_memories,
        "filtered_memories": [],
        "writeback_candidates": list((writeback_trace or {}).get("writeback_candidates", [])),
        "decisions": list((writeback_trace or {}).get("decisions", [])),
        "items": read_memories,
    }


def _triggered_specialist_agents(
    intent: IntentResult,
    risk: RiskTriageResult,
    contract: RouteContract,
) -> list[str]:
    agents = ["glucose_pattern_agent", "medication_safety_agent"]
    if intent.intent is PatientIntent.MEAL_GLUCOSE_REASONING and risk.risk_level not in {"urgent", "emergency"}:
        agents.append("diet_lifestyle_agent")
    if (
        intent.intent is PatientIntent.FOLLOWUP_PREPARATION
        or intent.intent is PatientIntent.MEDICATION_ADJUSTMENT_COLLABORATION
        or contract.doctor_handoff_required
        or risk.risk_level in {"urgent", "emergency"}
    ):
        agents.append("followup_handoff_agent")
    return list(dict.fromkeys(agents))


def _missing_data_for_contract(evidence: dict[str, Any], contract: RouteContract) -> list[str]:
    domains = evidence.get("domains") if isinstance(evidence.get("domains"), dict) else {}
    missing: list[str] = []
    domain_keys = {
        "glucose": "glucose_records",
        "medication": "medications",
        "diet": "diet_records",
        "lab": "labs",
        "followup": "followups",
        "exercise": "exercise_records",
    }
    for domain in contract.required_data_domains:
        key = domain_keys.get(domain, domain)
        if not domains.get(key):
            missing.append(domain)
    return missing


def _evidence_refs_for_agent(agent_key: str) -> list[str]:
    refs = {
        "glucose_pattern_agent": ["glucose_records", "labs"],
        "diet_lifestyle_agent": ["diet_records", "glucose_records", "exercise_records"],
        "followup_handoff_agent": ["followups", "labs", "medications", "glucose_records"],
    }
    return refs.get(agent_key, ["route_contract"])


def _float_or_default(value: Any, default: float) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _memory_candidates_for_turn(
    context: PatientQuestionContext,
    contract: RouteContract,
    risk: RiskTriageResult,
    intent: IntentResult,
) -> list[MemoryCandidate]:
    message = context.user_message.strip()
    if not message:
        return []

    candidates: list[MemoryCandidate] = []
    if intent.intent is PatientIntent.MEAL_GLUCOSE_REASONING:
        candidates.append(
            MemoryCandidate(
                content=f"Patient reported a recent post-meal glucose concern: {message}",
                suggested_type="diet_lifestyle",
                is_time_varying=True,
                evidence_count=1,
            )
        )
    elif IntentModifierTag.DATA_GAP in intent.modifier_tags or IntentModifierTag.ADHERENCE_BREAKPOINT in intent.modifier_tags:
        candidates.append(
            MemoryCandidate(
                content=f"Patient reported a data gap: {message}",
                suggested_type="glucose_management",
                is_time_varying=True,
                evidence_count=1,
            )
        )
    elif intent.intent is PatientIntent.MEDICATION_ADJUSTMENT_COLLABORATION or contract.doctor_handoff_required:
        candidates.append(
            MemoryCandidate(
                content=f"Patient raised a doctor handoff or medication boundary question: {message}",
                suggested_type="doctor_handoff",
                involves_medication_adjustment_or_diagnosis=True,
                evidence_count=1,
            )
        )

    if risk.parsed_glucose_value is not None and not candidates:
        candidates.append(
            MemoryCandidate(
                content=f"Single reported glucose value from this turn: {risk.parsed_glucose_value} mmol/L",
                suggested_type="glucose_management",
                is_single_raw_measurement=True,
                evidence_count=1,
            )
        )
    return candidates


def _raw_evidence_refs(evidence: dict[str, Any]) -> list[str]:
    domains = evidence.get("domains") if isinstance(evidence.get("domains"), dict) else {}
    return [key for key, value in domains.items() if value]


def _final_patient_text(doctor_draft: AgentOpinion) -> str:
    sections = [doctor_draft.conclusion]
    if doctor_draft.risks:
        sections.append("风险提示：" + "；".join(doctor_draft.risks))
    if doctor_draft.next_steps:
        sections.append("下一步：" + "；".join(doctor_draft.next_steps))
    return "\n".join(section for section in sections if section)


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


def _is_retryable_legacy_blocked_case(case: dict[str, Any]) -> bool:
    if case.get("status") != "blocked":
        return False
    for turn in case.get("turns") or []:
        if not isinstance(turn, dict):
            continue
        if turn.get("cccc_peer_send_detail") or turn.get("cccc_attending_send_detail"):
            return True
        if turn.get("blocked_reason") == "final_response_send_failed" and _is_unknown_patient_recipient_error(
            str(turn.get("error") or "")
        ):
            return True
    return False


def _is_unknown_patient_recipient_error(detail: str) -> bool:
    return "invalid_recipient" in detail and "unknown recipient: patient" in detail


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
