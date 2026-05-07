from __future__ import annotations

import json
import os
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware

from app.models import ConsultationRequest, PatientRecord
from app.services.audit_store import audit_store
from app.services.cccc_adapter import CCCCClient, CCCCConfig
from app.services.cccc_replies import (
    has_completed_live_consultation,
    has_completed_peer_consultation,
    parse_live_agent_opinions,
)
from app.services.consultations import build_consultation_payload, render_consultation_message, synthesize_mock_consultation
from app.services.importer import load_patient_sample
from app.services.safety import build_patient_summary


DATA_PATH = Path(os.getenv("PATIENT_DATA_PATH", "patient_structured_all_desensitize.json"))
SAMPLE_LIMIT = int(os.getenv("PATIENT_SAMPLE_LIMIT", "20"))
CCCC_GROUP_ID = os.getenv("CCCC_GROUP_ID", "glucose-care")
CCCC_RUNTIME = os.getenv("CCCC_RUNTIME", "codex")
DEFAULT_CORS_ORIGINS = "http://localhost:3000,http://127.0.0.1:3000"

app = FastAPI(title="Glucose Multi-Agent Consultation API", version="0.1.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=[origin.strip() for origin in os.getenv("CORS_ORIGINS", DEFAULT_CORS_ORIGINS).split(",") if origin.strip()],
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


def get_cccc_client() -> CCCCClient:
    return CCCCClient(CCCCConfig(group_id=CCCC_GROUP_ID, runtime=CCCC_RUNTIME))


@app.get("/health")
def health() -> dict[str, object]:
    daemon = get_cccc_client().check_daemon_status()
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
    cccc_client = get_cccc_client()
    daemon = cccc_client.check_daemon_status()
    payload = build_consultation_payload(request, patient)
    result = synthesize_mock_consultation(patient)
    if daemon.available:
        receipt = cccc_client.send_consultation(render_consultation_message(payload))
        if receipt.sent:
            result.status = "sent_to_cccc"
            result.audit["cccc_detail"] = daemon.detail
            result.audit["cccc_event_id"] = receipt.event_id
            result.audit["cccc_send_detail"] = receipt.detail
            result.audit["consultation_status"] = "waiting"
        else:
            result.status = "daemon_unavailable"
            result.audit["cccc_warning"] = "CCCC daemon is running but send failed; returned local structured synthesis."
            result.audit["cccc_detail"] = receipt.detail
            result.audit["consultation_status"] = "fallback"
    else:
        result.status = "daemon_unavailable"
        result.audit["cccc_warning"] = "CCCC daemon unavailable; returned local structured synthesis."
        result.audit["cccc_detail"] = daemon.detail
        result.audit["consultation_status"] = "fallback"
    audit_store.upsert(
        result.consultation_id,
        {
            "consultation_id": result.consultation_id,
            "patient_uuid": patient.patient_uuid,
            "status": result.audit["consultation_status"],
            "payload": payload.model_dump(),
            "result": result.model_dump(),
            "audit": result.audit,
        },
    )
    return {"payload": payload.model_dump(), "result": result.model_dump()}


@app.get("/consultations/{consultation_id}")
def get_consultation_status(consultation_id: str) -> dict[str, object]:
    record = audit_store.get(consultation_id)
    if record is None:
        raise HTTPException(status_code=404, detail=f"Consultation {consultation_id} not found")
    if record.get("status") == "waiting":
        try:
            cccc_client = get_cccc_client()
            record["ledger_tail"] = cccc_client.tail_group(lines=200)
            audit = record.get("audit") if isinstance(record.get("audit"), dict) else {}
            opinions = parse_live_agent_opinions(
                record["ledger_tail"],
                audit.get("cccc_event_id"),
                audit.get("cccc_attending_event_id"),
            )
            if opinions:
                result = record.get("result") if isinstance(record.get("result"), dict) else {}
                result["agent_opinions"] = [opinion.model_dump() for opinion in opinions]
                audit["live_reply_count"] = len(opinions)
                if has_completed_live_consultation(opinions):
                    record["status"] = "completed"
                    result["status"] = "completed"
                    audit["consultation_status"] = "completed"
                    audit["attending_status"] = "completed"
                elif (
                    has_completed_peer_consultation(opinions)
                    and not audit.get("cccc_attending_event_id")
                    and audit.get("attending_status") != "failed"
                ):
                    receipt = cccc_client.send_attending_summary(render_attending_summary_message(record, opinions))
                    audit["attending_status"] = "waiting" if receipt.sent else "failed"
                    audit["cccc_attending_event_id"] = receipt.event_id
                    audit["cccc_attending_send_detail"] = receipt.detail
                record["result"] = result
                record["audit"] = audit
                audit_store.upsert(consultation_id, record)
        except Exception as exc:  # pragma: no cover - defensive API boundary
            record["ledger_tail"] = ""
            record["ledger_error"] = str(exc)
    return record


def render_attending_summary_message(record: dict[str, object], opinions: list[object]) -> str:
    payload = record.get("payload") if isinstance(record.get("payload"), dict) else {}
    patient_context = payload.get("patient_context") if isinstance(payload.get("patient_context"), dict) else {}
    opinion_items = [opinion.model_dump() for opinion in opinions if getattr(opinion, "agent_key", "") != "attending_doctor"]
    return (
        "请作为主治医生整合以下三位专家意见，输出一个 JSON 对象。"
        "字段必须包括 agent_key、conclusion、evidence、risks、next_steps、confidence、safety_checked。"
        "agent_key 必须为 attending_doctor；必须引用代谢病医生、药剂师、营养师意见；"
        "若药剂师 safety_checked 不为 true，不得标记安全检查通过。\n\n"
        + json.dumps(
            {
                "patient_uuid": patient_context.get("patient_uuid") or record.get("patient_uuid"),
                "summary": patient_context.get("summary"),
                "agent_opinions": opinion_items,
            },
            ensure_ascii=False,
            separators=(",", ":"),
        )
    )
