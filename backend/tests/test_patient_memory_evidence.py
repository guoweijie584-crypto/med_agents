from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

from app.models import GlucoseRecord, PatientProfile, PatientRecord
from app.services.evidence_builder import EvidenceBuilder
from app.services.intent_router import IntentRouter
from app.services.patient_intake import PatientQuestionContext
from app.services.patient_memory import MemoryCandidate, PatientMemoryStore, classify_memory_candidate
from app.services.risk_triage import RiskTriage
from app.services.route_contract import RouteContractBuilder


def _patient() -> PatientRecord:
    return PatientRecord(
        patient_uuid="PAT_MEM",
        profile=PatientProfile(age=55, sex="female", diabetes_type="type 2"),
        active_glucose_records=[
            GlucoseRecord(value=8.2, measured_at="2026-05-06T07:00:00", category="fasting"),
            GlucoseRecord(value=12.8, measured_at="2026-05-06T20:00:00", category="after_dinner"),
        ],
        diet_records=[{"diet": {"description": "rice, vegetables, chicken"}, "recorded_at": "2026-05-06"}],
        medications=[{"drug_name": "metformin", "frequency": "bid"}],
        labs=[{"item_name": "HbA1c", "raw_result": "7.8", "unit": "%"}],
        followups=[{"chief_complaint": "after meal glucose high", "solution": "monitor"}],
        vital_signs=[],
        important_notes=[],
        raw_payload={},
    )


def _ctx(message: str) -> PatientQuestionContext:
    return PatientQuestionContext(
        request_id="req_mem",
        patient_uuid="PAT_MEM",
        user_message=message,
        now=datetime(2026, 5, 7, tzinfo=UTC),
    )


def _store_path() -> Path:
    path = Path("backend/.audit") / f"test-patient-memories-{uuid4().hex}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def test_memory_policy_discards_single_raw_measurement() -> None:
    decision = classify_memory_candidate(
        MemoryCandidate(
            content="glucose 8.2 at breakfast",
            suggested_type="glucose_management",
            future_usefulness=True,
            is_single_raw_measurement=True,
        )
    )

    assert decision.action == "discard"
    assert decision.reason == "belongs_to_structured_table"


def test_memory_store_upserts_time_varying_data_gap_with_ttl() -> None:
    path = _store_path()
    store = PatientMemoryStore(path)
    decision = store.apply_candidate(
        "PAT_MEM",
        MemoryCandidate(
            content="Patient has missed after-dinner glucose records recently.",
            suggested_type="glucose_management",
            source_type="patient_message",
            future_usefulness=True,
            is_time_varying=True,
            evidence_count=1,
        ),
        source_refs=["turn_1"],
    )

    memories = store.read("PAT_MEM", scopes=["glucose_management"])

    assert decision.action == "upsert"
    assert decision.ttl_days == 30
    assert len(memories) == 1
    assert memories[0]["review_status"] == "approved"
    assert memories[0]["expires_at"] is not None
    path.unlink(missing_ok=True)


def test_memory_apply_candidate_records_stage_lifecycle_source_and_validity_metadata() -> None:
    path = _store_path()
    store = PatientMemoryStore(path)
    now = datetime(2026, 5, 7, tzinfo=UTC)
    store.apply_candidate(
        "PAT_MEM",
        MemoryCandidate(
            content="Patient prefers evening reminders for glucose checks.",
            suggested_type="glucose_management",
            source_type="patient_message",
            evidence_count=2,
        ),
        stage_id="stage_intake",
        source_ref="evt_patient_1",
        source_refs=["turn_1"],
        now=now,
    )

    memories = store.read("PAT_MEM", scopes=["glucose_management"], now=now)

    assert memories[0]["stage_id"] == "stage_intake"
    assert memories[0]["lifecycle_status"] == "active"
    assert memories[0]["valid_at"] == now.isoformat()
    assert memories[0]["source_ref"] == "evt_patient_1"
    assert memories[0]["source_refs"] == ["turn_1", "evt_patient_1"]
    assert memories[0]["confidence"] > 0
    path.unlink(missing_ok=True)


def test_memory_store_queues_medication_adjustment_for_review() -> None:
    path = _store_path()
    store = PatientMemoryStore(path)
    decision = store.apply_candidate(
        "PAT_MEM",
        MemoryCandidate(
            content="Patient asked whether to reduce insulin.",
            suggested_type="doctor_handoff",
            future_usefulness=True,
            involves_medication_adjustment_or_diagnosis=True,
            evidence_count=1,
        ),
        source_refs=["turn_2"],
    )

    memories = store.read("PAT_MEM", scopes=["doctor_handoff"], include_pending=True)

    assert decision.action == "review"
    assert len(memories) == 1
    assert memories[0]["review_status"] == "pending_review"
    path.unlink(missing_ok=True)


def test_memory_read_filters_by_stage_timeline_lifecycle_expiry_and_budget() -> None:
    path = _store_path()
    store = PatientMemoryStore(path)
    now = datetime(2026, 5, 7, tzinfo=UTC)

    def add(content: str, **overrides: object) -> None:
        item = {
            "id": content,
            "patient_uuid": "PAT_MEM",
            "memory_type": "glucose_management",
            "content": content,
            "stage_id": "stage_current",
            "lifecycle_status": "active",
            "valid_at": (now - timedelta(days=2)).isoformat(),
            "expires_at": None,
            "source_refs": ["seed"],
            "confidence": 0.6,
            "review_status": "approved",
        }
        item.update(overrides)
        store.upsert(item)

    add("lower confidence current memory", confidence=0.55)
    add("higher confidence current memory", confidence=0.95)
    add("wrong stage memory", stage_id="stage_other", confidence=0.99)
    add("inactive memory", lifecycle_status="archived", confidence=0.98)
    add("old memory", valid_at=(now - timedelta(days=45)).isoformat(), confidence=0.97)
    add("expired memory", expires_at=(now - timedelta(days=1)).isoformat(), confidence=0.96)

    memories = store.read(
        "PAT_MEM",
        scopes=["glucose_management"],
        stage_id="stage_current",
        timeline_scope="recent_30d",
        lifecycle_scope=["active"],
        budget=1,
        now=now,
    )

    assert [memory["content"] for memory in memories] == ["higher confidence current memory"]
    path.unlink(missing_ok=True)


def test_evidence_builder_uses_route_contract_domains_and_memory_scopes() -> None:
    risk = RiskTriage().run(_ctx("after meals my glucose is high, did I eat wrong?"))
    intent = IntentRouter().run(_ctx("after meals my glucose is high, did I eat wrong?"), risk)
    contract = RouteContractBuilder().build(intent, risk)
    path = _store_path()
    store = PatientMemoryStore(path)
    store.apply_candidate(
        "PAT_MEM",
        MemoryCandidate(
            content="Patient often eats a large rice portion at dinner.",
            suggested_type="diet_lifestyle",
            future_usefulness=True,
            evidence_count=2,
        ),
        source_refs=["prior_turn"],
    )

    evidence = EvidenceBuilder().build(_patient(), contract, memories=store.read("PAT_MEM", scopes=contract.read_memory_scopes))

    assert evidence["patient_uuid"] == "PAT_MEM"
    assert evidence["route_contract"]["route_id"] == "route_lifestyle_intervention"
    assert "glucose_records" in evidence["domains"]
    assert "diet_records" in evidence["domains"]
    assert "labs" not in evidence["domains"]
    assert evidence["memories"][0]["content"] == "Patient often eats a large rice portion at dinner."
    path.unlink(missing_ok=True)
