from app.models import GlucoseRecord, PatientProfile, PatientRecord
from app.services.safety import build_patient_summary, detect_red_flags, risk_level


def make_patient(values: list[float]) -> PatientRecord:
    return PatientRecord(
        patient_uuid="PAT_RISK",
        profile=PatientProfile(age=45, sex="男", diabetes_type="2型"),
        active_glucose_records=[
            GlucoseRecord(value=value, measured_at=f"2026-01-0{i + 1}T07:30:00", category="早餐前")
            for i, value in enumerate(values)
        ],
        diet_records=[],
        medications=[],
        labs=[],
        followups=[],
        vital_signs=[],
        important_notes=[],
        raw_payload={},
    )


def test_detect_red_flags_marks_low_and_extreme_high_glucose() -> None:
    flags = detect_red_flags(make_patient([3.4, 22.6]))

    assert any(flag.code == "LOW_GLUCOSE" for flag in flags)
    assert any(flag.code == "EXTREME_HYPERGLYCEMIA" for flag in flags)
    assert risk_level(flags) == "critical"


def test_build_patient_summary_counts_abnormal_values() -> None:
    summary = build_patient_summary(make_patient([5.8, 8.4, 11.5, 4.0]))

    assert summary["latest_glucose"]["value"] == 4.0
    assert summary["glucose_count"] == 4
    assert summary["abnormal_count"] == 2
    assert summary["risk_level"] == "moderate"
