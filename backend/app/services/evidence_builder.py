from __future__ import annotations

from typing import Any

from app.models import PatientRecord
from app.services.route_contract import RouteContract
from app.services.safety import build_patient_summary


class EvidenceBuilder:
    def build(
        self,
        patient: PatientRecord,
        contract: RouteContract,
        *,
        memories: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        domains: dict[str, Any] = {}
        for domain in contract.required_data_domains:
            if domain == "glucose":
                domains["glucose_records"] = [record.model_dump() for record in patient.active_glucose_records[-40:]]
            elif domain == "medication":
                domains["medications"] = patient.medications[:20]
            elif domain == "diet":
                domains["diet_records"] = patient.diet_records[-20:]
            elif domain == "lab":
                domains["labs"] = patient.labs[-20:]
            elif domain == "followup":
                domains["followups"] = patient.followups[-10:]
            elif domain == "exercise":
                domains["exercise_records"] = _extract_exercise_records(patient)

        return {
            "patient_uuid": patient.patient_uuid,
            "summary": build_patient_summary(patient),
            "route_contract": contract.model_dump(mode="json"),
            "domains": domains,
            "memories": memories or [],
        }


def _extract_exercise_records(patient: PatientRecord) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    for item in patient.important_notes + patient.followups:
        text = " ".join(str(value) for value in item.values())
        if any(term in text.lower() for term in ("exercise", "walk", "运动", "步行")):
            records.append(item)
    return records[-10:]
