from __future__ import annotations

from typing import Any

from app.models import PatientRecord, RedFlag


def detect_red_flags(patient: PatientRecord) -> list[RedFlag]:
    flags: list[RedFlag] = []
    values = [record.value for record in patient.active_glucose_records]
    if any(value < 3.9 for value in values):
        flags.append(
            RedFlag(
                code="LOW_GLUCOSE",
                title="低血糖风险",
                severity="critical",
                message="发现低于 3.9 mmol/L 的血糖记录，需要立即处理低血糖并复测。",
            )
        )
    if any(value >= 22.2 for value in values):
        flags.append(
            RedFlag(
                code="EXTREME_HYPERGLYCEMIA",
                title="极高血糖风险",
                severity="critical",
                message="发现达到或超过 22.2 mmol/L 的血糖记录，应警惕酮症酸中毒等急症风险。",
            )
        )
    if patient.profile.pregnancy_status and patient.profile.pregnancy_status != "非妊娠":
        flags.append(
            RedFlag(
                code="PREGNANCY",
                title="妊娠相关风险",
                severity="high",
                message="妊娠状态需要更严格的血糖目标和线下专科评估。",
            )
        )
    if not patient.medications and values:
        flags.append(
            RedFlag(
                code="MISSING_MEDICATION_CONTEXT",
                title="缺少用药上下文",
                severity="moderate",
                message="当前建议缺少处方信息支撑，用药相关结论需要人工确认。",
            )
        )
    return flags


def risk_level(flags: list[RedFlag]) -> str:
    severities = {flag.severity for flag in flags}
    if "critical" in severities:
        return "critical"
    if "high" in severities:
        return "high"
    if "moderate" in severities:
        return "moderate"
    return "stable"


def build_patient_summary(patient: PatientRecord) -> dict[str, Any]:
    records = sorted(patient.active_glucose_records, key=lambda record: record.measured_at)
    flags = detect_red_flags(patient)
    values = [record.value for record in records]
    latest = records[-1] if records else None
    abnormal_count = sum(1 for record in records if _is_abnormal(record.value, record.category))
    return {
        "patient_uuid": patient.patient_uuid,
        "profile": patient.profile.model_dump(),
        "latest_glucose": latest.model_dump() if latest else None,
        "glucose_count": len(records),
        "abnormal_count": abnormal_count,
        "average_glucose": round(sum(values) / len(values), 2) if values else None,
        "risk_level": risk_level(flags),
        "red_flags": [flag.model_dump() for flag in flags],
        "medications": patient.medications[:8],
        "recent_diets": patient.diet_records[-6:],
        "recent_labs": patient.labs[-8:],
        "recent_followups": patient.followups[-5:],
    }


def _is_abnormal(value: float, category: str) -> bool:
    if value < 3.9:
        return True
    if any(token in category for token in ["早餐前", "午餐前", "晚餐前", "空腹"]):
        return value > 7.0
    if any(token in category for token in ["早餐后", "午餐后", "晚餐后", "餐后"]):
        return value > 10.0
    return value > 10.0
