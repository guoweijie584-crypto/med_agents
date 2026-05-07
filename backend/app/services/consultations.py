from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from app.models import (
    AgentOpinion,
    AgentRole,
    AttendingSummary,
    ConsultationPayload,
    ConsultationRequest,
    ConsultationResult,
    PatientRecord,
)
from app.services.safety import build_patient_summary, detect_red_flags


AGENT_ROLES = [
    AgentRole(key="attending_doctor", title="主治医生", responsibility="整合多专家意见，形成最终管理方案。"),
    AgentRole(key="metabolic_specialist", title="代谢病医生", responsibility="分析血糖模式、化验指标和并发症风险。"),
    AgentRole(key="pharmacist", title="药剂师", responsibility="检查处方、低血糖风险、禁忌和用药安全。"),
    AgentRole(key="nutritionist", title="营养师", responsibility="分析饮食记录、餐次和生活方式干预机会。"),
]


def build_consultation_payload(request: ConsultationRequest, patient: PatientRecord) -> ConsultationPayload:
    return ConsultationPayload(
        patient_context={
            "patient_uuid": request.patient_uuid,
            "summary": build_patient_summary(patient),
            "glucose_records": [record.model_dump() for record in patient.active_glucose_records[-80:]],
            "medications": patient.medications[:20],
            "diet_records": patient.diet_records[-20:],
            "labs": patient.labs[-20:],
            "followups": patient.followups[-10:],
        },
        agent_roles=AGENT_ROLES,
    )


def render_consultation_message(payload: ConsultationPayload) -> str:
    context = payload.patient_context
    compact = {
        "patient_uuid": context["patient_uuid"],
        "summary": _compact_summary(context["summary"]),
        "recent_glucose": context["glucose_records"][-12:],
        "medications": context["medications"][:8],
        "diet_notes": [_diet_description(item) for item in context["diet_records"][-5:] if _diet_description(item)],
        "lab_names": [_lab_label(item) for item in context["labs"][-8:]],
        "followup_notes": [_followup_label(item) for item in context["followups"][-4:]],
        "agent_roles": [role.model_dump() for role in payload.agent_roles],
    }
    return (
        "请基于以下患者上下文完成血糖多智能体会诊。"
        "必须输出 JSON，字段包括 agent_key、conclusion、evidence、risks、next_steps、confidence、safety_checked。"
        "药剂师必须先执行用药安全检查；若 safety_checked 不为 true，主治医生不得标记最终方案完成。\n\n"
        + json.dumps(compact, ensure_ascii=False, separators=(",", ":"))
    )


def synthesize_mock_consultation(patient: PatientRecord) -> ConsultationResult:
    flags = detect_red_flags(patient)
    summary = build_patient_summary(patient)
    latest = summary["latest_glucose"] or {}
    latest_value = latest.get("value")
    latest_text = f"最近一次血糖 {latest_value} mmol/L。" if latest_value is not None else "暂无可用血糖记录。"
    review_required = bool(flags)

    opinions = [
        AgentOpinion(
            agent_key="metabolic_specialist",
            title="代谢病医生",
            conclusion=f"{latest_text} 当前风险等级为 {summary['risk_level']}，需要结合空腹和餐后趋势调整管理目标。",
            evidence=[f"有效血糖记录 {summary['glucose_count']} 条", f"异常记录 {summary['abnormal_count']} 条"],
            risks=[flag.title for flag in flags],
            next_steps=["补齐近 7 天空腹、餐后 2 小时和睡前血糖", "复核糖化血红蛋白和肾功能指标"],
        ),
        AgentOpinion(
            agent_key="pharmacist",
            title="药剂师",
            conclusion="已先进行用药安全检查；存在低血糖或信息缺失时，用药调整必须人工确认。",
            evidence=[drug.get("药品名称", "未知药品") for drug in patient.medications[:4]] or ["未见结构化处方信息"],
            risks=["低血糖风险需优先排查"] if any(flag.code == "LOW_GLUCOSE" for flag in flags) else ["需核对实际服药依从性"],
            next_steps=["核对当前处方、剂量、频次和服药时间", "记录低血糖发生时间与前一次用药/进餐关系"],
            safety_checked=True,
        ),
        AgentOpinion(
            agent_key="nutritionist",
            title="营养师",
            conclusion="饮食建议以稳定碳水分配、增加蔬菜和蛋白质搭配、减少餐后峰值为核心。",
            evidence=[_diet_description(item) for item in patient.diet_records[-3:] if _diet_description(item)] or ["暂无近期饮食明细"],
            risks=["餐后血糖偏高时需检查主食份量和加餐"],
            next_steps=["记录连续 3 天餐次、主食量和餐后 2 小时血糖", "晚餐后偏高时优先减少精制主食并增加餐后步行"],
        ),
        AgentOpinion(
            agent_key="attending_doctor",
            title="主治医生",
            conclusion="综合专家意见生成阶段性管理建议；红旗情况优先线下就医或人工复核。",
            evidence=["已引用代谢病医生、药剂师、营养师意见"],
            risks=[flag.message for flag in flags],
            next_steps=["按风险等级执行复测、记录和复诊计划"],
        ),
    ]

    return ConsultationResult(
        consultation_id=str(uuid4()),
        patient_uuid=patient.patient_uuid,
        status="mock_completed",
        agent_opinions=opinions,
        attending_summary=AttendingSummary(
            conclusion="建议先稳定监测数据和生活方式，再在药剂师安全检查后考虑治疗方案调整。",
            references=["metabolic_specialist", "pharmacist", "nutritionist"],
            management_plan={
                "血糖目标": ["空腹和餐前优先关注 4.4-7.0 mmol/L 区间", "餐后峰值建议结合个体目标控制"],
                "饮食建议": ["三餐规律，主食定量，优先全谷物、蔬菜和优质蛋白搭配"],
                "用药提醒": ["不要自行加减药；低血糖或急性不适时先处理安全问题并联系医生"],
                "运动建议": ["餐后 30-60 分钟进行轻中等强度步行，低血糖时暂停运动"],
                "复诊检查": ["复核 HbA1c、肾功能、血脂、尿白蛋白/肌酐比等关键指标"],
            },
            red_flags=flags,
            requires_human_review=review_required,
        ),
        audit={
            "mode": "local_synthesis_until_cccc_actor_runtime_is_configured",
            "model": "OPENAI_COMPATIBLE",
            "created_at": datetime.now(UTC).isoformat(),
        },
    )


def _diet_description(item: dict[str, Any]) -> str:
    diet = item.get("diet") if isinstance(item, dict) else None
    if isinstance(diet, dict):
        return diet.get("描述") or ""
    return ""


def _compact_summary(summary: dict[str, Any]) -> dict[str, Any]:
    return {
        "patient_uuid": summary.get("patient_uuid"),
        "profile": summary.get("profile"),
        "latest_glucose": summary.get("latest_glucose"),
        "glucose_count": summary.get("glucose_count"),
        "abnormal_count": summary.get("abnormal_count"),
        "average_glucose": summary.get("average_glucose"),
        "risk_level": summary.get("risk_level"),
        "red_flags": summary.get("red_flags"),
    }


def _lab_label(item: dict[str, Any]) -> str:
    name = item.get("项目名称") or item.get("化验项名称") or "化验"
    result = item.get("原始结果") or item.get("转换后结果") or ""
    unit = item.get("原始单位") or item.get("转换后单位") or ""
    return f"{name}:{result}{unit}".strip()


def _followup_label(item: dict[str, Any]) -> str:
    complaint = item.get("主诉") or ""
    solution = item.get("解决方案") or ""
    return f"{complaint} {solution}".strip()
