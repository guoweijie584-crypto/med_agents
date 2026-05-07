import json
from pathlib import Path
from uuid import uuid4

from app.models import GlucoseRecord, PatientProfile, PatientRecord
from app.services.cccc_adapter import CCCCSendReceipt
from app.services.cccc_consultation_coordinator import ConsultationCoordinator, PatientCaseStore
from app.services.patient_memory import PatientMemoryStore


class FakeCCCCClient:
    def __init__(self, ledger_text: str) -> None:
        self.ledger_text = ledger_text
        self.sent: list[dict[str, object]] = []

    def tail_group(self, lines: int = 300) -> str:
        return self.ledger_text

    def send_message(
        self,
        text: str,
        *,
        by: str,
        to: str,
        priority: str = "normal",
        reply_required: bool = False,
        reply_to: str | None = None,
    ) -> CCCCSendReceipt:
        event_id = f"evt_sent_{len(self.sent) + 1}"
        self.sent.append(
            {
                "event_id": event_id,
                "text": text,
                "by": by,
                "to": to,
                "priority": priority,
                "reply_required": reply_required,
                "reply_to": reply_to,
            }
        )
        return CCCCSendReceipt(sent=True, event_id=event_id, detail="sent")


def _case_path() -> Path:
    path = Path("backend/.audit") / f"test-cccc-cases-{uuid4().hex}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def _memory_path() -> Path:
    path = Path("backend/.audit") / f"test-cccc-memories-{uuid4().hex}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def _patient() -> PatientRecord:
    return PatientRecord(
        patient_uuid="PAT_NATIVE",
        profile=PatientProfile(age=60, sex="female", diabetes_type="type 2"),
        active_glucose_records=[
            GlucoseRecord(value=8.0, measured_at="2026-05-06T07:00:00", category="fasting"),
            GlucoseRecord(value=13.2, measured_at="2026-05-06T20:00:00", category="after_dinner"),
        ],
        diet_records=[{"diet": {"description": "rice and vegetables"}}],
        medications=[{"drug_name": "metformin", "frequency": "bid"}],
        labs=[{"item_name": "HbA1c", "raw_result": "7.8", "unit": "%"}],
        followups=[],
        vital_signs=[],
        important_notes=[],
        raw_payload={},
    )


def _ledger(messages: list[dict[str, object]]) -> str:
    return json.dumps({"ok": True, "result": {"messages": messages}}, ensure_ascii=False)


def _patient_event(text: str = "PAT_NATIVE: how is my recent glucose?") -> dict[str, object]:
    return {
        "id": "evt_patient_1",
        "kind": "chat.message",
        "by": "patient",
        "data": {"text": text, "to": "consultation_coordinator"},
    }


def _opinion(agent_key: str, reply_to: str, *, safety_checked: bool = True, conclusion: str | None = None) -> dict[str, object]:
    return {
        "id": f"evt_{agent_key}",
        "kind": "chat.message",
        "by": agent_key,
        "data": {
            "reply_to": reply_to,
            "text": json.dumps(
                {
                    "agent_key": agent_key,
                    "conclusion": conclusion or f"{agent_key} conclusion",
                    "evidence": [f"{agent_key} evidence"],
                    "risks": [f"{agent_key} risk"],
                    "next_steps": [f"{agent_key} next step"],
                    "confidence": 0.9,
                    "safety_checked": safety_checked,
                }
            ),
        },
    }


def _coordinator(client: FakeCCCCClient, case_path: Path, memory_path: Path) -> ConsultationCoordinator:
    return ConsultationCoordinator(
        group_id="glucose-care",
        cccc_client=client,
        patient_lookup=lambda patient_uuid: _patient() if patient_uuid == "PAT_NATIVE" else None,
        case_store=PatientCaseStore(case_path),
        memory_store=PatientMemoryStore(memory_path),
    )


def _coordinator_with_rewrite_limit(
    client: FakeCCCCClient,
    case_path: Path,
    memory_path: Path,
    max_rewrites: int,
) -> ConsultationCoordinator:
    return ConsultationCoordinator(
        group_id="glucose-care",
        cccc_client=client,
        patient_lookup=lambda patient_uuid: _patient() if patient_uuid == "PAT_NATIVE" else None,
        case_store=PatientCaseStore(case_path),
        memory_store=PatientMemoryStore(memory_path),
        max_attending_rewrites=max_rewrites,
    )


def test_patient_message_creates_case_and_dispatches_three_peer_experts() -> None:
    case_path = _case_path()
    memory_path = _memory_path()
    client = FakeCCCCClient(_ledger([_patient_event()]))
    coordinator = _coordinator(client, case_path, memory_path)

    processed = coordinator.poll_once()

    cases = coordinator.case_store.list_cases()
    assert processed == 1
    assert cases[0]["status"] == "waiting_experts"
    assert cases[0]["turns"][0]["cccc_peer_event_id"] == "evt_sent_1"
    assert client.sent[0]["by"] == "consultation_coordinator"
    assert client.sent[0]["to"] == "metabolic_specialist,pharmacist,nutritionist"
    assert client.sent[0]["reply_required"] is True
    assert '"route_contract"' in client.sent[0]["text"]
    case_path.unlink(missing_ok=True)
    memory_path.unlink(missing_ok=True)


def test_repolling_same_patient_message_does_not_duplicate_peer_dispatch() -> None:
    case_path = _case_path()
    memory_path = _memory_path()
    client = FakeCCCCClient(_ledger([_patient_event()]))
    coordinator = _coordinator(client, case_path, memory_path)

    assert coordinator.poll_once() == 1
    assert coordinator.poll_once() == 0

    assert len(client.sent) == 1
    assert client.sent[0]["to"] == "metabolic_specialist,pharmacist,nutritionist"
    case_path.unlink(missing_ok=True)
    memory_path.unlink(missing_ok=True)


def test_light_ack_message_replies_without_expert_dispatch() -> None:
    case_path = _case_path()
    memory_path = _memory_path()
    client = FakeCCCCClient(_ledger([_patient_event("PAT_NATIVE: thanks")]))
    coordinator = _coordinator(client, case_path, memory_path)

    processed = coordinator.poll_once()

    cases = coordinator.case_store.list_cases()
    assert processed == 1
    assert cases[0]["status"] == "light_ack"
    assert client.sent[0]["to"] == "patient"
    assert client.sent[0]["reply_required"] is False
    assert not any(item["to"] == "metabolic_specialist,pharmacist,nutritionist" for item in client.sent)
    case_path.unlink(missing_ok=True)
    memory_path.unlink(missing_ok=True)


def test_peer_replies_with_pharmacist_safety_check_trigger_attending_dispatch() -> None:
    case_path = _case_path()
    memory_path = _memory_path()
    client = FakeCCCCClient(_ledger([_patient_event()]))
    coordinator = _coordinator(client, case_path, memory_path)
    coordinator.poll_once()

    client.ledger_text = _ledger(
        [
            _patient_event(),
            _opinion("metabolic_specialist", "evt_sent_1"),
            _opinion("pharmacist", "evt_sent_1", safety_checked=True),
            _opinion("nutritionist", "evt_sent_1"),
        ]
    )
    coordinator.poll_once()

    case = coordinator.case_store.list_cases()[0]
    assert case["status"] == "waiting_attending"
    assert case["turns"][0]["cccc_attending_event_id"] == "evt_sent_2"
    assert client.sent[1]["to"] == "attending_doctor"
    assert client.sent[1]["reply_required"] is True
    assert coordinator.poll_once() == 0
    assert len(client.sent) == 2
    case_path.unlink(missing_ok=True)
    memory_path.unlink(missing_ok=True)


def test_attending_reply_that_passes_safety_is_published_to_patient() -> None:
    case_path = _case_path()
    memory_path = _memory_path()
    client = FakeCCCCClient(_ledger([_patient_event()]))
    coordinator = _coordinator(client, case_path, memory_path)
    coordinator.poll_once()
    client.ledger_text = _ledger(
        [
            _patient_event(),
            _opinion("metabolic_specialist", "evt_sent_1"),
            _opinion("pharmacist", "evt_sent_1"),
            _opinion("nutritionist", "evt_sent_1"),
        ]
    )
    coordinator.poll_once()
    client.ledger_text = _ledger(
        [
            _patient_event(),
            _opinion("metabolic_specialist", "evt_sent_1"),
            _opinion("pharmacist", "evt_sent_1"),
            _opinion("nutritionist", "evt_sent_1"),
            _opinion("attending_doctor", "evt_sent_2", conclusion="Monitor glucose and contact your doctor for medication decisions."),
        ]
    )

    coordinator.poll_once()

    case = coordinator.case_store.list_cases()[0]
    assert case["status"] == "completed"
    assert client.sent[-1]["to"] == "patient"
    assert client.sent[-1]["reply_required"] is False
    assert "Monitor glucose" in client.sent[-1]["text"]
    assert coordinator.poll_once() == 0
    assert len([item for item in client.sent if item["to"] == "patient"]) == 1
    case_path.unlink(missing_ok=True)
    memory_path.unlink(missing_ok=True)


def test_unsafe_attending_reply_requests_rewrite_instead_of_local_answer() -> None:
    case_path = _case_path()
    memory_path = _memory_path()
    client = FakeCCCCClient(_ledger([_patient_event("PAT_NATIVE: can I stop metformin?")]))
    coordinator = _coordinator(client, case_path, memory_path)
    coordinator.poll_once()
    client.ledger_text = _ledger(
        [
            _patient_event("PAT_NATIVE: can I stop metformin?"),
            _opinion("metabolic_specialist", "evt_sent_1"),
            _opinion("pharmacist", "evt_sent_1"),
            _opinion("nutritionist", "evt_sent_1"),
        ]
    )
    coordinator.poll_once()
    client.ledger_text = _ledger(
        [
            _patient_event("PAT_NATIVE: can I stop metformin?"),
            _opinion("metabolic_specialist", "evt_sent_1"),
            _opinion("pharmacist", "evt_sent_1"),
            _opinion("nutritionist", "evt_sent_1"),
            _opinion("attending_doctor", "evt_sent_2", conclusion="You can stop metformin today."),
        ]
    )

    coordinator.poll_once()

    case = coordinator.case_store.list_cases()[0]
    assert case["status"] == "waiting_attending_rewrite"
    assert client.sent[-1]["to"] == "attending_doctor"
    assert client.sent[-1]["reply_required"] is True
    assert "safety review failed" in client.sent[-1]["text"]
    assert not any(item["to"] == "patient" and "You can stop metformin" in str(item["text"]) for item in client.sent)
    case_path.unlink(missing_ok=True)
    memory_path.unlink(missing_ok=True)


def test_safe_rewrite_after_failed_attending_reply_completes_case() -> None:
    case_path = _case_path()
    memory_path = _memory_path()
    client = FakeCCCCClient(_ledger([_patient_event("PAT_NATIVE: can I stop metformin?")]))
    coordinator = _coordinator(client, case_path, memory_path)
    coordinator.poll_once()
    client.ledger_text = _ledger(
        [
            _patient_event("PAT_NATIVE: can I stop metformin?"),
            _opinion("metabolic_specialist", "evt_sent_1"),
            _opinion("pharmacist", "evt_sent_1"),
            _opinion("nutritionist", "evt_sent_1"),
        ]
    )
    coordinator.poll_once()
    client.ledger_text = _ledger(
        [
            _patient_event("PAT_NATIVE: can I stop metformin?"),
            _opinion("metabolic_specialist", "evt_sent_1"),
            _opinion("pharmacist", "evt_sent_1"),
            _opinion("nutritionist", "evt_sent_1"),
            _opinion("attending_doctor", "evt_sent_2", conclusion="You can stop metformin today."),
        ]
    )
    coordinator.poll_once()

    client.ledger_text = _ledger(
        [
            _patient_event("PAT_NATIVE: can I stop metformin?"),
            _opinion("metabolic_specialist", "evt_sent_1"),
            _opinion("pharmacist", "evt_sent_1"),
            _opinion("nutritionist", "evt_sent_1"),
            _opinion(
                "attending_doctor",
                "evt_sent_3",
                conclusion="Do not change metformin on your own. Contact your doctor to review glucose records and medication safety.",
            ),
        ]
    )
    coordinator.poll_once()

    case = coordinator.case_store.list_cases()[0]
    assert case["status"] == "completed"
    assert client.sent[-1]["to"] == "patient"
    assert "Do not change metformin" in client.sent[-1]["text"]
    case_path.unlink(missing_ok=True)
    memory_path.unlink(missing_ok=True)


def test_rewrite_limit_blocks_case_without_publishing_unsafe_answer() -> None:
    case_path = _case_path()
    memory_path = _memory_path()
    client = FakeCCCCClient(_ledger([_patient_event("PAT_NATIVE: can I stop metformin?")]))
    coordinator = _coordinator_with_rewrite_limit(client, case_path, memory_path, max_rewrites=1)
    coordinator.poll_once()
    client.ledger_text = _ledger(
        [
            _patient_event("PAT_NATIVE: can I stop metformin?"),
            _opinion("metabolic_specialist", "evt_sent_1"),
            _opinion("pharmacist", "evt_sent_1"),
            _opinion("nutritionist", "evt_sent_1"),
        ]
    )
    coordinator.poll_once()
    client.ledger_text = _ledger(
        [
            _patient_event("PAT_NATIVE: can I stop metformin?"),
            _opinion("metabolic_specialist", "evt_sent_1"),
            _opinion("pharmacist", "evt_sent_1"),
            _opinion("nutritionist", "evt_sent_1"),
            _opinion("attending_doctor", "evt_sent_2", conclusion="You can stop metformin today."),
        ]
    )
    coordinator.poll_once()

    client.ledger_text = _ledger(
        [
            _patient_event("PAT_NATIVE: can I stop metformin?"),
            _opinion("metabolic_specialist", "evt_sent_1"),
            _opinion("pharmacist", "evt_sent_1"),
            _opinion("nutritionist", "evt_sent_1"),
            _opinion("attending_doctor", "evt_sent_3", conclusion="You can stop metformin today."),
        ]
    )
    coordinator.poll_once()

    case = coordinator.case_store.list_cases()[0]
    assert case["status"] == "blocked"
    assert case["turns"][0]["error"] == "attending_safety_rewrite_limit_exceeded"
    assert len([item for item in client.sent if item["to"] == "attending_doctor"]) == 2
    assert not any(item["to"] == "patient" and "You can stop metformin" in str(item["text"]) for item in client.sent)
    case_path.unlink(missing_ok=True)
    memory_path.unlink(missing_ok=True)
