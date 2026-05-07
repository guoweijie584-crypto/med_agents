from __future__ import annotations

import re
from datetime import datetime
from typing import Literal

from pydantic import BaseModel


class PatientMessage(BaseModel):
    patient_uuid: str
    message: str


class PatientQuestionContext(BaseModel):
    request_id: str
    patient_uuid: str
    user_message: str
    now: datetime
    session_id: str | None = None
    channel: str = "cccc"
    locale: str = "zh-CN"


class ServiceAdmissionResult(BaseModel):
    admitted: bool
    route: Literal["medical_service", "light_ack", "unsupported", "emergency"]
    reason: str
    confidence: float
    should_write_memory: bool = False


LIGHT_ACK_MESSAGES = {
    "ok",
    "okay",
    "thanks",
    "thankyou",
    "thank you",
    "received",
    "got it",
    "好的",
    "好",
    "收到",
    "谢谢",
    "明白",
    "知道了",
}
MEDICAL_TERMS = (
    "glucose",
    "blood sugar",
    "fasting",
    "after meal",
    "after-meal",
    "postprandial",
    "monitor",
    "metformin",
    "insulin",
    "medicine",
    "medication",
    "dose",
    "followup",
    "lab",
    "血糖",
    "空腹",
    "餐后",
    "饭后",
    "复诊",
    "化验",
    "胰岛素",
    "二甲双胍",
    "用药",
    "药",
)
EMERGENCY_TERMS = (
    "unconscious",
    "confused",
    "chest pain",
    "shortness of breath",
    "意识不清",
    "昏迷",
    "胸痛",
    "呼吸困难",
)
URGENT_TERMS = (
    "shaky",
    "palpitation",
    "vomit",
    "vomiting",
    "dehydration",
    "ketone",
    "心慌",
    "手抖",
    "呕吐",
    "脱水",
    "酮体",
)
GLUCOSE_PATTERN = re.compile(r"\d+(?:\.\d+)?")
PATIENT_PREFIX_RE = re.compile(r"^\s*(?P<patient_uuid>PAT_[A-Za-z0-9_-]+)\s*[:：]\s*(?P<message>.+?)\s*$")
PATIENT_ASSIGN_RE = re.compile(
    r"(?:patient_uuid|patient|患者)\s*=\s*(?P<patient_uuid>PAT_[A-Za-z0-9_-]+)\s*(?P<message>.*)",
    re.IGNORECASE,
)


def parse_patient_message(text: str) -> PatientMessage:
    prefixed = PATIENT_PREFIX_RE.match(text)
    if prefixed:
        return PatientMessage(
            patient_uuid=prefixed.group("patient_uuid"),
            message=prefixed.group("message").strip(),
        )

    assigned = PATIENT_ASSIGN_RE.search(text)
    if assigned:
        message = assigned.group("message").strip(" :：,，")
        return PatientMessage(patient_uuid=assigned.group("patient_uuid"), message=message)

    raise ValueError("patient_uuid marker is required")


class ServiceAdmission:
    def run(self, request: PatientQuestionContext) -> ServiceAdmissionResult:
        message = _normalize(request.user_message)
        if not message:
            return ServiceAdmissionResult(admitted=False, route="light_ack", reason="empty_message", confidence=1.0)
        if self._has_emergency_signal(message):
            return ServiceAdmissionResult(
                admitted=True,
                route="emergency",
                reason="message_contains_emergency_or_urgent_signal",
                confidence=0.95,
                should_write_memory=True,
            )
        if self._has_medical_signal(message):
            return ServiceAdmissionResult(
                admitted=True,
                route="medical_service",
                reason="message_contains_medical_service_signal",
                confidence=0.9,
                should_write_memory=True,
            )
        if self._is_light_ack(message):
            return ServiceAdmissionResult(
                admitted=False,
                route="light_ack",
                reason="message_is_low_value_ack_or_commitment",
                confidence=0.92,
            )
        return ServiceAdmissionResult(
            admitted=True,
            route="medical_service",
            reason="uncertain_message_defaults_to_medical_flow",
            confidence=0.55,
        )

    @staticmethod
    def _has_emergency_signal(message: str) -> bool:
        return any(term in message for term in EMERGENCY_TERMS + URGENT_TERMS)

    @staticmethod
    def _has_medical_signal(message: str) -> bool:
        if any(term in message for term in MEDICAL_TERMS):
            return True
        matches = list(GLUCOSE_PATTERN.finditer(message))
        if len(matches) != 1:
            return False
        value_text = matches[0].group()
        if "." not in value_text and len(message) > 4:
            return False
        try:
            value = float(value_text)
        except ValueError:
            return False
        return 1.0 <= value <= 33.0

    @staticmethod
    def _is_light_ack(message: str) -> bool:
        compact = message.replace(" ", "")
        if message in LIGHT_ACK_MESSAGES or compact in LIGHT_ACK_MESSAGES:
            return True
        return any(compact.startswith(prefix) for prefix in ("好的", "收到", "谢谢", "thanks")) and len(compact) <= 12


def _normalize(message: str) -> str:
    return re.sub(r"[\s,，.。!！?？]+", " ", message.strip().lower()).strip()
