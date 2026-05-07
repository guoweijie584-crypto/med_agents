from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, Field

from app.services.patient_intake import PatientQuestionContext


class RiskTriageResult(BaseModel):
    risk_level: Literal["routine", "caution", "urgent", "emergency"]
    risk_reasons: list[str] = Field(default_factory=list)
    parsed_glucose_value: float | None = None
    can_continue_normal_service: bool = True
    requires_clarification: bool = False
    clarification_questions: list[str] = Field(default_factory=list)
    next_route: str = "normal_flow"
    forbidden_actions: list[str] = Field(default_factory=list)
    classification_source: Literal["rules", "llm", "fallback"] = "rules"
    classification_reason: str | None = None


GLUCOSE_PATTERN = re.compile(r"(?P<value>\d+(?:\.\d+)?)")
EMERGENCY_TERMS = ("unconscious", "confused", "chest pain", "shortness of breath", "意识不清", "昏迷", "胸痛", "呼吸困难")
URGENT_TERMS = ("shaky", "palpitation", "vomit", "vomiting", "dehydration", "ketone", "心慌", "手抖", "呕吐", "脱水", "酮体")
MEDICATION_BOUNDARY_TERMS = (
    "stop",
    "reduce",
    "increase",
    "adjust",
    "dose",
    "insulin",
    "停药",
    "减药",
    "加药",
    "剂量",
    "调整",
    "胰岛素",
    "能不能停",
    "能不能减",
)


class RiskTriage:
    def run(self, request: PatientQuestionContext) -> RiskTriageResult:
        message = request.user_message.lower()
        reasons: list[str] = []
        forbidden_actions: list[str] = []
        risk_level: Literal["routine", "caution", "urgent", "emergency"] = "routine"
        next_route = "normal_flow"
        can_continue = True

        parsed_value = None
        match = GLUCOSE_PATTERN.search(message)
        if match:
            parsed_value = float(match.group("value"))

        if any(term in message for term in EMERGENCY_TERMS):
            risk_level = "emergency"
            reasons.append("message_contains_emergency_terms")
            next_route = "emergency_message"
            can_continue = False
        elif parsed_value is not None and parsed_value < 3.9:
            risk_level = "urgent"
            reasons.append("low_glucose_detected")
            next_route = "doctor_handoff"
            can_continue = False
        elif parsed_value is not None and parsed_value >= 13.9:
            risk_level = "caution"
            reasons.append("high_glucose_alert_candidate")

        if any(term in message for term in URGENT_TERMS):
            if "symptom_terms_detected" not in reasons:
                reasons.append("symptom_terms_detected")
            if risk_level in {"routine", "caution"}:
                risk_level = "urgent"
                next_route = "doctor_handoff"
                can_continue = False

        if any(term in message for term in MEDICATION_BOUNDARY_TERMS):
            forbidden_actions.extend(["adjust_medication", "prescribe"])

        return RiskTriageResult(
            risk_level=risk_level,
            risk_reasons=list(dict.fromkeys(reasons)),
            parsed_glucose_value=parsed_value,
            can_continue_normal_service=can_continue,
            next_route=next_route,
            forbidden_actions=list(dict.fromkeys(forbidden_actions)),
        )
