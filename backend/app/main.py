from __future__ import annotations

import os
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware

from app.models import ConsultationRequest, PatientRecord
from app.services.cccc_adapter import check_daemon_status
from app.services.consultations import build_consultation_payload, synthesize_mock_consultation
from app.services.importer import load_patient_sample
from app.services.safety import build_patient_summary


DATA_PATH = Path(os.getenv("PATIENT_DATA_PATH", "patient_structured_all_desensitize.json"))
SAMPLE_LIMIT = int(os.getenv("PATIENT_SAMPLE_LIMIT", "20"))

app = FastAPI(title="Glucose Multi-Agent Consultation API", version="0.1.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=os.getenv("CORS_ORIGINS", "http://localhost:3000").split(","),
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

_patients: list[PatientRecord] | None = None


def get_patients() -> list[PatientRecord]:
    global _patients
    if _patients is None:
        path = DATA_PATH if DATA_PATH.is_absolute() else Path(__file__).resolve().parents[2] / DATA_PATH
        if path.exists():
            _patients = load_patient_sample(path, SAMPLE_LIMIT)
        else:
            _patients = []
    return _patients


def find_patient(patient_uuid: str) -> PatientRecord:
    for patient in get_patients():
        if patient.patient_uuid == patient_uuid:
            return patient
    raise HTTPException(status_code=404, detail=f"Patient {patient_uuid} not found")


@app.get("/health")
def health() -> dict[str, object]:
    daemon = check_daemon_status()
    return {
        "ok": True,
        "cccc_daemon": daemon.available,
        "cccc_detail": daemon.detail,
        "patient_sample_count": len(get_patients()),
    }


@app.get("/patients")
def list_patients() -> list[dict[str, object]]:
    return [build_patient_summary(patient) for patient in get_patients()]


@app.get("/patients/{patient_uuid}")
def get_patient(patient_uuid: str) -> dict[str, object]:
    patient = find_patient(patient_uuid)
    return {
        "summary": build_patient_summary(patient),
        "glucose_records": [record.model_dump() for record in patient.active_glucose_records[-120:]],
        "diet_records": patient.diet_records[-20:],
        "medications": patient.medications,
        "labs": patient.labs[-30:],
        "followups": patient.followups[-15:],
        "important_notes": patient.important_notes[-10:],
    }


@app.post("/consultations")
def create_consultation(request: ConsultationRequest) -> dict[str, object]:
    patient = find_patient(request.patient_uuid)
    daemon = check_daemon_status()
    payload = build_consultation_payload(request, patient)
    result = synthesize_mock_consultation(patient)
    if daemon.available:
        result.status = "sent_to_cccc"
        result.audit["cccc_detail"] = daemon.detail
    else:
        result.audit["cccc_warning"] = "CCCC daemon unavailable; returned local structured synthesis."
        result.audit["cccc_detail"] = daemon.detail
    return {"payload": payload.model_dump(), "result": result.model_dump()}
