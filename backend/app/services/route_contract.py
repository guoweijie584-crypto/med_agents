from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, Field

from app.services.intent_router import IntentModifierTag, IntentResult, PatientIntent
from app.services.risk_triage import RiskTriageResult


class RouteContract(BaseModel):
    primary_intent: PatientIntent
    secondary_intents: list[PatientIntent] = Field(default_factory=list)
    modifiers: list[IntentModifierTag] = Field(default_factory=list)
    route_id: str
    required_data_domains: list[str] = Field(default_factory=list)
    analysis_agents: list[str] = Field(default_factory=list)
    read_memory_scopes: list[str] = Field(default_factory=list)
    allowed_actions: list[str] = Field(default_factory=list)
    forbidden_actions: list[str] = Field(default_factory=list)
    doctor_handoff_required: bool = False
    timeline_scope: str = "recent_30d"
    lifecycle_scope: list[str] = Field(default_factory=lambda: ["active"])
    retrieval_budget: int = 5
    writeback_policy: dict[str, Any] = Field(default_factory=dict)


@dataclass(frozen=True)
class RouteProfile:
    route_id: str
    required_data_domains: list[str]
    analysis_agents: list[str]
    read_memory_scopes: list[str]
    allowed_actions: list[str]


ROUTE_PROFILES: dict[PatientIntent, RouteProfile] = {
    PatientIntent.RECENT_GLUCOSE_SUMMARY: RouteProfile(
        route_id="route_glucose_review",
        required_data_domains=["glucose", "medication", "lab"],
        analysis_agents=["glucose_analysis_agent"],
        read_memory_scopes=["glucose_management", "clinical_state"],
        allowed_actions=["trend_summary", "data_gap_prompt", "monitoring_suggestion"],
    ),
    PatientIntent.GLUCOSE_MONITORING_PLAN: RouteProfile(
        route_id="route_monitoring_plan",
        required_data_domains=["glucose", "medication"],
        analysis_agents=["glucose_analysis_agent", "monitoring_plan_agent"],
        read_memory_scopes=["glucose_management", "service_plan"],
        allowed_actions=["monitoring_plan", "data_gap_prompt", "followup_schedule"],
    ),
    PatientIntent.MEAL_GLUCOSE_REASONING: RouteProfile(
        route_id="route_lifestyle_intervention",
        required_data_domains=["glucose", "diet", "exercise", "medication"],
        analysis_agents=["glucose_analysis_agent", "diet_lifestyle_agent"],
        read_memory_scopes=["diet_lifestyle", "glucose_management"],
        allowed_actions=["causal_explanation", "lifestyle_suggestion", "supplemental_monitoring_suggestion"],
    ),
    PatientIntent.MEDICATION_EDUCATION_SAFETY: RouteProfile(
        route_id="route_medication_education",
        required_data_domains=["medication", "glucose"],
        analysis_agents=["medication_safety_agent"],
        read_memory_scopes=["medication_safety", "doctor_handoff"],
        allowed_actions=["medication_education", "safety_check", "doctor_question_list"],
    ),
    PatientIntent.MEDICATION_ADJUSTMENT_COLLABORATION: RouteProfile(
        route_id="route_medication_adjustment",
        required_data_domains=["medication", "glucose", "lab"],
        analysis_agents=["medication_safety_agent", "doctor_handoff_agent"],
        read_memory_scopes=["medication_safety", "doctor_handoff", "glucose_management"],
        allowed_actions=["doctor_handoff_pack", "risk_summary", "question_list"],
    ),
    PatientIntent.FOLLOWUP_PREPARATION: RouteProfile(
        route_id="route_followup_labs",
        required_data_domains=["glucose", "medication", "lab", "followup"],
        analysis_agents=["followup_preparation_agent", "glucose_analysis_agent"],
        read_memory_scopes=["followup", "doctor_handoff", "glucose_management"],
        allowed_actions=["visit_checklist", "doctor_question_list", "data_gap_prompt"],
    ),
}

SAFETY_FORBIDDEN_ACTIONS = ["direct_medication_adjustment", "prescription_conclusion"]
VISIBLE_CONSULTATION_AGENTS = ["clinical_orchestrator_agent", "memory_agent", "doctor_agent"]


class RouteContractBuilder:
    def build(self, intent: IntentResult, risk: RiskTriageResult) -> RouteContract:
        profile = ROUTE_PROFILES[intent.intent]
        doctor_handoff_required = self._doctor_handoff_required(intent, risk)
        forbidden_actions = self._forbidden_actions(risk, doctor_handoff_required)
        return RouteContract(
            primary_intent=intent.intent,
            secondary_intents=self._secondary_intents(intent),
            modifiers=list(intent.modifier_tags),
            route_id=self._route_id(profile, risk),
            required_data_domains=list(profile.required_data_domains),
            analysis_agents=list(VISIBLE_CONSULTATION_AGENTS),
            read_memory_scopes=list(profile.read_memory_scopes),
            allowed_actions=list(profile.allowed_actions),
            forbidden_actions=forbidden_actions,
            doctor_handoff_required=doctor_handoff_required,
            timeline_scope=self._timeline_scope(intent),
            lifecycle_scope=["active"],
            retrieval_budget=5,
            writeback_policy=self._writeback_policy(profile),
        )

    @staticmethod
    def _secondary_intents(intent: IntentResult) -> list[PatientIntent]:
        if intent.intent is PatientIntent.MEAL_GLUCOSE_REASONING:
            return [PatientIntent.RECENT_GLUCOSE_SUMMARY]
        if intent.intent is PatientIntent.MEDICATION_ADJUSTMENT_COLLABORATION:
            return [PatientIntent.MEDICATION_EDUCATION_SAFETY]
        return []

    @staticmethod
    def _route_id(profile: RouteProfile, risk: RiskTriageResult) -> str:
        if risk.risk_level == "emergency":
            return "route_safety_triage"
        if risk.risk_level == "urgent" and not risk.can_continue_normal_service:
            return "route_safety_triage"
        return profile.route_id

    @staticmethod
    def _doctor_handoff_required(intent: IntentResult, risk: RiskTriageResult) -> bool:
        return (
            intent.intent is PatientIntent.MEDICATION_ADJUSTMENT_COLLABORATION
            or IntentModifierTag.DOCTOR_COLLABORATION_REQUIRED in intent.modifier_tags
            or risk.risk_level in {"urgent", "emergency"}
            or "adjust_medication" in risk.forbidden_actions
            or risk.next_route in {"doctor_handoff", "emergency_message"}
        )

    @staticmethod
    def _forbidden_actions(risk: RiskTriageResult, doctor_handoff_required: bool) -> list[str]:
        forbidden = list(SAFETY_FORBIDDEN_ACTIONS)
        forbidden.extend(risk.forbidden_actions)
        if doctor_handoff_required:
            forbidden.append("close_loop_without_doctor")
        return list(dict.fromkeys(forbidden))

    @staticmethod
    def _timeline_scope(intent: IntentResult) -> str:
        if IntentModifierTag.LONG_TERM_MANAGEMENT_NODE in intent.modifier_tags:
            return "longitudinal"
        return f"recent_{intent.time_window_days}d"

    @staticmethod
    def _writeback_policy(profile: RouteProfile) -> dict[str, Any]:
        return {
            "single_raw_measurement": "discard",
            "medication_adjustment_or_diagnosis": "pending_review",
            "allowed_memory_types": list(profile.read_memory_scopes),
            "default_lifecycle_status": "active",
        }
