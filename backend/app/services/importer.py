from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Iterator

from app.models import GlucoseRecord, PatientProfile, PatientRecord


_NON_STANDARD_JSON = re.compile(r"(?<=[:\[,]\s)(NaN|Infinity|-Infinity)(?=\s*[,}\]])")


def _sanitize_chunk(text: str) -> str:
    return _NON_STANDARD_JSON.sub("null", text).replace('"NaT"', "null").replace(": NaT", ": null")


def _clean_value(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: _clean_value(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_clean_value(item) for item in value]
    if value == "NaT":
        return None
    return value


def iter_patient_records(path: str | Path, chunk_size: int = 1024 * 1024) -> Iterator[dict[str, Any]]:
    decoder = json.JSONDecoder()
    buffer = ""
    started = False
    with Path(path).open("r", encoding="utf-8") as handle:
        while True:
            chunk = handle.read(chunk_size)
            if not chunk and not buffer:
                return
            buffer += _sanitize_chunk(chunk)
            if not started:
                start = buffer.find("[")
                if start < 0:
                    if not chunk:
                        return
                    continue
                buffer = buffer[start + 1 :]
                started = True

            while True:
                buffer = buffer.lstrip("\ufeff\r\n\t ,")
                if not buffer:
                    break
                if buffer[0] == "]":
                    return
                try:
                    record, index = decoder.raw_decode(buffer)
                except json.JSONDecodeError:
                    break
                yield _clean_value(record)
                buffer = buffer[index:]

            if not chunk:
                return


def normalize_patient(raw: dict[str, Any]) -> PatientRecord:
    base = raw.get("基础信息") or {}
    patient_info = _first(base.get("u_patient"))
    disease = _first(base.get("u_patient_base_disease"))
    habit = _first(base.get("u_patient_base_habit"))

    glucose_records = [
        _normalize_glucose(item)
        for item in raw.get("血糖记录", [])
        if not item.get("删除时间")
    ]

    medications: list[dict[str, Any]] = []
    for prescription in raw.get("处方信息", []):
        medications.extend(prescription.get("records") or [])

    checks = raw.get("各类检查") or {}
    vital_signs = checks.get("t_exam_body_bp") or []
    followups = (raw.get("随访记录") or {}).get("c_follow_detail") or []

    return PatientRecord(
        patient_uuid=raw.get("患者UUID") or patient_info.get("患者UUID") or "",
        profile=PatientProfile(
            name=patient_info.get("姓名"),
            age=patient_info.get("年龄"),
            sex=patient_info.get("性别"),
            diabetes_type=disease.get("糖尿病类型"),
            medication_adherence=disease.get("是否规律用药"),
            diet_habit=habit.get("饮食习惯"),
            pregnancy_status=patient_info.get("妊娠状态"),
        ),
        active_glucose_records=glucose_records,
        diet_records=raw.get("饮食记录") or [],
        medications=medications,
        labs=raw.get("化验信息") or [],
        followups=followups,
        vital_signs=vital_signs,
        important_notes=raw.get("重要信息") or [],
        raw_payload=raw,
    )


def load_patient_sample(path: str | Path, limit: int = 20) -> list[PatientRecord]:
    patients: list[PatientRecord] = []
    for raw in iter_patient_records(path):
        patient = normalize_patient(raw)
        if patient.patient_uuid:
            patients.append(patient)
        if len(patients) >= limit:
            break
    return patients


def _first(items: Any) -> dict[str, Any]:
    if isinstance(items, list) and items:
        return items[0] if isinstance(items[0], dict) else {}
    return {}


def _normalize_glucose(item: dict[str, Any]) -> GlucoseRecord:
    return GlucoseRecord(
        value=float(item.get("血糖值")),
        measured_at=item.get("测量时间") or item.get("创建时间") or "",
        category=item.get("血糖类别") or "未知",
        target=item.get("血糖目标"),
        reason=item.get("原因"),
        note=item.get("备注"),
        deleted_at=item.get("删除时间"),
    )
