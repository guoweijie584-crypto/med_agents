from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


class PatientProfile(BaseModel):
    name: str | None = None
    age: int | None = None
    sex: str | None = None
    diabetes_type: str | None = None
    medication_adherence: str | None = None
    diet_habit: str | None = None
    pregnancy_status: str | None = None


class GlucoseRecord(BaseModel):
    value: float
    measured_at: str
    category: str
    target: str | None = None
    reason: str | None = None
    note: str | None = None
    deleted_at: str | None = None


class PatientRecord(BaseModel):
    patient_uuid: str
    profile: PatientProfile
    active_glucose_records: list[GlucoseRecord]
    diet_records: list[dict[str, Any]]
    medications: list[dict[str, Any]]
    labs: list[dict[str, Any]]
    followups: list[dict[str, Any]]
    vital_signs: list[dict[str, Any]]
    important_notes: list[dict[str, Any]]
    raw_payload: dict[str, Any]


class RedFlag(BaseModel):
    code: str
    title: str
    severity: Literal["moderate", "high", "critical"]
    message: str


class AgentRole(BaseModel):
    key: str
    title: str
    responsibility: str


class ConsultationRequest(BaseModel):
    patient_uuid: str


class ConsultationPayload(BaseModel):
    patient_context: dict[str, Any]
    agent_roles: list[AgentRole]


class AgentOpinion(BaseModel):
    agent_key: str
    title: str
    conclusion: str
    evidence: list[str] = Field(default_factory=list)
    risks: list[str] = Field(default_factory=list)
    next_steps: list[str] = Field(default_factory=list)
    confidence: float = 0.72
    safety_checked: bool = False


class AttendingSummary(BaseModel):
    conclusion: str
    references: list[str]
    management_plan: dict[str, list[str]]
    red_flags: list[RedFlag]
    requires_human_review: bool


class ConsultationResult(BaseModel):
    consultation_id: str
    patient_uuid: str
    status: Literal["draft", "sent_to_cccc", "mock_completed", "completed", "daemon_unavailable"]
    agent_opinions: list[AgentOpinion]
    attending_summary: AttendingSummary
    audit: dict[str, Any]
