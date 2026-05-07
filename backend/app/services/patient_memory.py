from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Lock
from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel


class MemoryCandidate(BaseModel):
    content: str
    suggested_type: str
    source_type: str = "patient_message"
    future_usefulness: bool = True
    is_single_raw_measurement: bool = False
    involves_medication_adjustment_or_diagnosis: bool = False
    is_time_varying: bool = False
    evidence_count: int = 1
    memory_type: str | None = None


class MemoryDecision(BaseModel):
    action: Literal["discard", "upsert", "review"]
    reason: str
    memory_type: str | None = None
    ttl_days: int | None = None


def classify_memory_candidate(candidate: MemoryCandidate) -> MemoryDecision:
    if not candidate.future_usefulness:
        return MemoryDecision(action="discard", reason="not_useful")
    if candidate.is_single_raw_measurement:
        return MemoryDecision(action="discard", reason="belongs_to_structured_table")
    if candidate.involves_medication_adjustment_or_diagnosis:
        return MemoryDecision(action="review", reason="medical_boundary", memory_type=None)
    if candidate.is_time_varying:
        return MemoryDecision(
            action="upsert",
            reason="time_varying_state",
            memory_type=candidate.memory_type or candidate.suggested_type,
            ttl_days=30,
        )
    if candidate.evidence_count >= 2 or candidate.source_type in {"structured_record", "feature_store", "doctor_confirmed"}:
        return MemoryDecision(
            action="upsert",
            reason="sufficient_evidence",
            memory_type=candidate.memory_type or candidate.suggested_type,
        )
    return MemoryDecision(
        action="review",
        reason="insufficient_evidence",
        memory_type=candidate.memory_type or candidate.suggested_type,
    )


class PatientMemoryStore:
    def __init__(self, path: str | Path = "backend/.audit/patient_memories.json") -> None:
        self.path = Path(path)
        self._lock = Lock()
        self._items: list[dict[str, Any]] | None = None

    def apply_candidate(
        self,
        patient_uuid: str,
        candidate: MemoryCandidate,
        *,
        stage_id: str | None = None,
        source_ref: str | None = None,
        source_refs: list[str] | None = None,
        now: datetime | None = None,
    ) -> MemoryDecision:
        decision = classify_memory_candidate(candidate)
        if decision.action == "discard":
            return decision

        memory_type = decision.memory_type or candidate.memory_type or candidate.suggested_type
        review_status = "approved" if decision.action == "upsert" else "pending_review"
        current = now or datetime.now(UTC)
        refs = list(source_refs or [])
        if source_ref:
            refs.append(source_ref)
        expires_at = current + timedelta(days=decision.ttl_days) if decision.ttl_days else None
        self.upsert(
            {
                "id": str(uuid4()),
                "patient_uuid": patient_uuid,
                "memory_type": memory_type,
                "content": candidate.content,
                "stage_id": stage_id,
                "lifecycle_status": "active",
                "valid_at": current.isoformat(),
                "source_ref": source_ref,
                "source_refs": refs,
                "created_at": current.isoformat(),
                "updated_at": current.isoformat(),
                "expires_at": expires_at.isoformat() if expires_at else None,
                "confidence": min(1.0, 0.45 + 0.15 * candidate.evidence_count),
                "review_status": review_status,
                "decision_reason": decision.reason,
            }
        )
        return decision

    def upsert(self, item: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            items = self._load()
            items.append(item)
            self._save(items)
            return item

    def read(
        self,
        patient_uuid: str,
        *,
        scopes: list[str] | None = None,
        stage_id: str | None = None,
        timeline_scope: str | None = None,
        lifecycle_scope: list[str] | None = None,
        budget: int | None = None,
        include_pending: bool = False,
        now: datetime | None = None,
    ) -> list[dict[str, Any]]:
        current = now or datetime.now(UTC)
        with self._lock:
            items = list(self._load())
        selected: list[dict[str, Any]] = []
        for item in items:
            if item.get("patient_uuid") != patient_uuid:
                continue
            if scopes is not None and item.get("memory_type") not in scopes:
                continue
            if not _stage_matches(item, stage_id):
                continue
            if not _lifecycle_matches(item, lifecycle_scope):
                continue
            if not include_pending and item.get("review_status") != "approved":
                continue
            expires_at = _parse_datetime(item.get("expires_at"))
            if expires_at and expires_at <= current:
                continue
            if not _timeline_matches(item, timeline_scope, current):
                continue
            selected.append(item)
        selected.sort(key=_memory_sort_key, reverse=True)
        if budget is not None:
            return selected[: max(0, budget)]
        return selected

    def _load(self) -> list[dict[str, Any]]:
        if self._items is not None:
            return self._items
        if not self.path.exists():
            self._items = []
            return self._items
        payload = json.loads(self.path.read_text(encoding="utf-8"))
        self._items = payload if isinstance(payload, list) else []
        return self._items

    def _save(self, items: list[dict[str, Any]]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")


def _stage_matches(item: dict[str, Any], stage_id: str | None) -> bool:
    if not stage_id:
        return True
    item_stage = item.get("stage_id")
    return item_stage in (None, "", stage_id)


def _lifecycle_matches(item: dict[str, Any], lifecycle_scope: list[str] | None) -> bool:
    if not lifecycle_scope:
        return True
    status = str(item.get("lifecycle_status") or "active")
    return status in set(lifecycle_scope)


def _timeline_matches(item: dict[str, Any], timeline_scope: str | None, current: datetime) -> bool:
    if not timeline_scope or timeline_scope == "longitudinal":
        return True
    valid_at = _parse_datetime(item.get("valid_at") or item.get("updated_at") or item.get("created_at"))
    if valid_at is None:
        return True
    if timeline_scope in {"current_stage", "current_turn"}:
        return True
    if timeline_scope.startswith("recent_") and timeline_scope.endswith("d"):
        try:
            days = int(timeline_scope.removeprefix("recent_").removesuffix("d"))
        except ValueError:
            return True
        return valid_at >= current - timedelta(days=days)
    return True


def _parse_datetime(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed


def _memory_sort_key(item: dict[str, Any]) -> tuple[float, datetime]:
    confidence = item.get("confidence")
    try:
        parsed_confidence = float(confidence)
    except (TypeError, ValueError):
        parsed_confidence = 0.0
    timestamp = _parse_datetime(item.get("valid_at") or item.get("updated_at") or item.get("created_at"))
    return parsed_confidence, timestamp or datetime.min.replace(tzinfo=UTC)
