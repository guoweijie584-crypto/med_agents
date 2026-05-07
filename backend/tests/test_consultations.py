from app.models import ConsultationRequest, GlucoseRecord, PatientProfile, PatientRecord
from app.services.consultations import (
    AGENT_ROLES,
    build_consultation_payload,
    render_consultation_message,
    synthesize_mock_consultation,
)


def test_consultation_payload_contains_all_agent_roles() -> None:
    patient = PatientRecord(
        patient_uuid="PAT_CONSULT",
        profile=PatientProfile(age=39, sex="男", diabetes_type="2型"),
        active_glucose_records=[
            GlucoseRecord(value=12.2, measured_at="2026-01-01T20:00:00", category="晚餐后")
        ],
        diet_records=[{"diet": {"描述": "米饭、青菜、鸡蛋"}}],
        medications=[{"药品名称": "盐酸吡格列酮片", "频次": "每日一次"}],
        labs=[{"项目名称": "糖化血红蛋白", "原始结果": "7.8", "原始单位": "%"}],
        followups=[{"主诉": "餐后偏高", "解决方案": "减少主食并运动"}],
        vital_signs=[],
        important_notes=[],
        raw_payload={},
    )

    payload = build_consultation_payload(ConsultationRequest(patient_uuid="PAT_CONSULT"), patient)

    assert [role.key for role in payload.agent_roles] == [role.key for role in AGENT_ROLES]
    assert payload.patient_context["patient_uuid"] == "PAT_CONSULT"
    assert payload.patient_context["summary"]["latest_glucose"]["value"] == 12.2


def test_synthesize_mock_consultation_requires_pharmacist_before_final_plan() -> None:
    patient = PatientRecord(
        patient_uuid="PAT_CONSULT",
        profile=PatientProfile(age=39, sex="男", diabetes_type="2型"),
        active_glucose_records=[
            GlucoseRecord(value=3.5, measured_at="2026-01-01T20:00:00", category="晚餐前")
        ],
        diet_records=[],
        medications=[{"药品名称": "胰岛素", "频次": "每日两次"}],
        labs=[],
        followups=[],
        vital_signs=[],
        important_notes=[],
        raw_payload={},
    )

    result = synthesize_mock_consultation(patient)

    assert len(result.agent_opinions) == 4
    assert result.attending_summary.references == ["metabolic_specialist", "pharmacist", "nutritionist"]
    assert result.attending_summary.requires_human_review is True
    assert any(opinion.agent_key == "pharmacist" and opinion.safety_checked for opinion in result.agent_opinions)


def test_render_consultation_message_is_compact_for_cli_transport() -> None:
    patient = PatientRecord(
        patient_uuid="PAT_CONSULT",
        profile=PatientProfile(age=39, sex="男", diabetes_type="2型"),
        active_glucose_records=[
            GlucoseRecord(value=float(index % 12 + 4), measured_at=f"2026-01-{index % 28 + 1:02d}T07:00:00", category="早餐前")
            for index in range(120)
        ],
        diet_records=[{"diet": {"描述": "米饭和蔬菜"}} for _ in range(40)],
        medications=[{"药品名称": "二甲双胍", "频次": "每日两次"}],
        labs=[{"项目名称": "糖化血红蛋白", "原始结果": "7.8", "原始单位": "%"} for _ in range(50)],
        followups=[{"主诉": "餐后偏高", "解决方案": "增加运动"} for _ in range(30)],
        vital_signs=[],
        important_notes=[],
        raw_payload={},
    )

    payload = build_consultation_payload(ConsultationRequest(patient_uuid="PAT_CONSULT"), patient)
    message = render_consultation_message(payload)

    assert len(message) < 12000
    assert "药剂师必须先执行用药安全检查" in message
    assert "glucose_records" not in message
    assert "recent_diets" not in message
