from __future__ import annotations

from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, Field

from app.services.patient_intake import PatientQuestionContext
from app.services.risk_triage import RiskTriageResult


class PatientIntent(StrEnum):
    RECENT_GLUCOSE_SUMMARY = "recent_glucose_summary"
    MEAL_GLUCOSE_REASONING = "meal_glucose_reasoning"
    GLUCOSE_MONITORING_PLAN = "glucose_monitoring_plan"
    MEDICATION_EDUCATION_SAFETY = "medication_education_safety"
    MEDICATION_ADJUSTMENT_COLLABORATION = "medication_adjustment_collaboration"
    FOLLOWUP_PREPARATION = "followup_preparation"


class IntentModifierTag(StrEnum):
    ADHERENCE_BREAKPOINT = "adherence_breakpoint"
    DATA_GAP = "data_gap"
    DOCTOR_COLLABORATION_REQUIRED = "doctor_collaboration_required"
    LONG_TERM_MANAGEMENT_NODE = "long_term_management_node"


class IntentResult(BaseModel):
    intent: PatientIntent
    confidence: float
    required_data: list[str]
    time_window_days: int = 30
    modifier_tags: list[IntentModifierTag] = Field(default_factory=list)
    needs_memory_types: list[str] = Field(default_factory=list)
    allowed_actions: list[str] = Field(default_factory=list)
    forbidden_actions: list[str] = Field(default_factory=list)
    response_style: str = "standard"
    classification_source: Literal["rules", "llm", "fallback"] = "rules"
    classification_reason: str | None = None


class IntentRouter:
    def run(self, request: PatientQuestionContext, risk: RiskTriageResult) -> IntentResult:
        message = request.user_message.lower()
        modifiers = self._detect_modifier_tags(message, risk)

        if any(term in message for term in ("followup", "follow-up", "lab", "labs", "prepare", "复诊", "化验", "准备")):
            intent = PatientIntent.FOLLOWUP_PREPARATION
            modifiers.append(IntentModifierTag.LONG_TERM_MANAGEMENT_NODE)
        elif self._is_medication_adjustment_question(message, risk):
            intent = PatientIntent.MEDICATION_ADJUSTMENT_COLLABORATION
            modifiers.append(IntentModifierTag.DOCTOR_COLLABORATION_REQUIRED)
        elif self._is_medication_question(message):
            intent = PatientIntent.MEDICATION_EDUCATION_SAFETY
        elif any(term in message for term in ("monitor", "fasting", "how should i measure", "测血糖", "怎么测", "监测", "空腹")):
            intent = PatientIntent.GLUCOSE_MONITORING_PLAN
        elif any(term in message for term in ("after meal", "after-meal", "meal", "eat", "ate", "餐后", "饭后", "吃错", "能吃")):
            intent = PatientIntent.MEAL_GLUCOSE_REASONING
        else:
            intent = PatientIntent.RECENT_GLUCOSE_SUMMARY

        modifiers = self._apply_safety_modifier_overrides(intent, modifiers, risk)
        return IntentResult(
            intent=intent,
            confidence=0.8,
            required_data=["glucose_summary"],
            modifier_tags=modifiers,
            allowed_actions=["summarize", "educate"],
            forbidden_actions=list(risk.forbidden_actions),
        )

    @staticmethod
    def _is_medication_question(message: str) -> bool:
        return any(term in message for term in ("medicine", "medication", "drug", "metformin", "insulin", "dose", "用药", "药", "二甲双胍", "胰岛素"))

    @staticmethod
    def _is_medication_adjustment_question(message: str, risk: RiskTriageResult) -> bool:
        if "adjust_medication" in risk.forbidden_actions:
            return True
        return any(term in message for term in ("stop", "reduce", "increase", "adjust", "停药", "减药", "加药", "剂量", "调整", "能不能停", "能不能减"))

    @staticmethod
    def _detect_modifier_tags(message: str, risk: RiskTriageResult) -> list[IntentModifierTag]:
        tags: list[IntentModifierTag] = []
        if any(term in message for term in ("forget", "miss", "can't keep", "漏测", "坚持不了", "忘记")):
            tags.append(IntentModifierTag.ADHERENCE_BREAKPOINT)
        if any(term in message for term in ("missing", "no record", "not sure", "缺", "没有记录", "不知道")):
            tags.append(IntentModifierTag.DATA_GAP)
        if risk.risk_level in {"urgent", "emergency"}:
            tags.append(IntentModifierTag.DOCTOR_COLLABORATION_REQUIRED)
        return tags

    @staticmethod
    def _apply_safety_modifier_overrides(
        intent: PatientIntent,
        modifier_tags: list[IntentModifierTag],
        risk: RiskTriageResult,
    ) -> list[IntentModifierTag]:
        tags = list(modifier_tags)
        if (
            intent == PatientIntent.MEDICATION_ADJUSTMENT_COLLABORATION
            or risk.risk_level in {"urgent", "emergency"}
            or "adjust_medication" in risk.forbidden_actions
        ):
            tags.append(IntentModifierTag.DOCTOR_COLLABORATION_REQUIRED)
        return list(dict.fromkeys(tags))
