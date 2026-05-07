from datetime import UTC, datetime

from app.services.intent_router import IntentRouter, PatientIntent
from app.services.patient_intake import PatientQuestionContext, ServiceAdmission, parse_patient_message
from app.services.risk_triage import RiskTriage
from app.services.route_contract import RouteContractBuilder


def _ctx(message: str) -> PatientQuestionContext:
    return PatientQuestionContext(
        request_id="req_test",
        patient_uuid="PAT_TEST",
        user_message=message,
        now=datetime(2026, 5, 7, tzinfo=UTC),
    )


def test_parse_patient_message_accepts_uuid_prefix_and_assignment() -> None:
    prefixed = parse_patient_message("PAT_12345: after dinner glucose is 13.8, what should I do?")
    assigned = parse_patient_message("patient_uuid=PAT_67890 meal glucose is high")

    assert prefixed.patient_uuid == "PAT_12345"
    assert prefixed.message == "after dinner glucose is 13.8, what should I do?"
    assert assigned.patient_uuid == "PAT_67890"
    assert assigned.message == "meal glucose is high"


def test_service_admission_filters_light_ack_without_full_medical_flow() -> None:
    result = ServiceAdmission().run(_ctx("thanks"))

    assert result.admitted is False
    assert result.route == "light_ack"
    assert result.reason == "message_is_low_value_ack_or_commitment"


def test_risk_triage_marks_low_glucose_as_doctor_handoff() -> None:
    result = RiskTriage().run(_ctx("my glucose is 3.2 and I feel shaky"))

    assert result.risk_level == "urgent"
    assert result.parsed_glucose_value == 3.2
    assert result.can_continue_normal_service is False
    assert result.next_route == "doctor_handoff"
    assert "low_glucose_detected" in result.risk_reasons


def test_medication_adjustment_request_forbids_direct_adjustment_and_routes_to_collaboration() -> None:
    risk = RiskTriage().run(_ctx("can I reduce insulin dose tonight?"))
    intent = IntentRouter().run(_ctx("can I reduce insulin dose tonight?"), risk)
    contract = RouteContractBuilder().build(intent, risk)

    assert "adjust_medication" in risk.forbidden_actions
    assert intent.intent == PatientIntent.MEDICATION_ADJUSTMENT_COLLABORATION
    assert contract.doctor_handoff_required is True
    assert "direct_medication_adjustment" in contract.forbidden_actions
    assert "close_loop_without_doctor" in contract.forbidden_actions
    assert contract.timeline_scope == "recent_30d"
    assert contract.lifecycle_scope == ["active"]
    assert contract.retrieval_budget == 5
    assert contract.writeback_policy["medication_adjustment_or_diagnosis"] == "pending_review"


def test_intent_router_covers_six_native_consultation_routes() -> None:
    router = IntentRouter()
    triage = RiskTriage()

    cases = [
        ("how is my recent glucose?", PatientIntent.RECENT_GLUCOSE_SUMMARY),
        ("how should I monitor fasting and after-meal glucose?", PatientIntent.GLUCOSE_MONITORING_PLAN),
        ("after meals my glucose is high, did I eat wrong?", PatientIntent.MEAL_GLUCOSE_REASONING),
        ("what should I know about metformin safety?", PatientIntent.MEDICATION_EDUCATION_SAFETY),
        ("can I stop this diabetes medicine?", PatientIntent.MEDICATION_ADJUSTMENT_COLLABORATION),
        ("what labs should I prepare before followup?", PatientIntent.FOLLOWUP_PREPARATION),
    ]

    for message, expected in cases:
        risk = triage.run(_ctx(message))
        intent = router.run(_ctx(message), risk)
        contract = RouteContractBuilder().build(intent, risk)

        assert intent.intent == expected
        assert contract.route_id
        assert contract.required_data_domains
        assert contract.analysis_agents


def test_route_contract_uses_visible_consultation_agents_and_enhanced_scopes() -> None:
    risk = RiskTriage().run(_ctx("after meals my glucose is high, did I eat wrong?"))
    intent = IntentRouter().run(_ctx("after meals my glucose is high, did I eat wrong?"), risk)
    contract = RouteContractBuilder().build(intent, risk)

    assert contract.analysis_agents == ["clinical_orchestrator_agent", "memory_agent", "doctor_agent"]
    assert contract.timeline_scope == "recent_30d"
    assert contract.lifecycle_scope == ["active"]
    assert contract.retrieval_budget == 5
    assert contract.writeback_policy["single_raw_measurement"] == "discard"
    assert contract.writeback_policy["allowed_memory_types"] == contract.read_memory_scopes
