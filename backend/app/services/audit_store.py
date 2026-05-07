from __future__ import annotations

import json
from pathlib import Path
from threading import Lock
from typing import Any


class ConsultationAuditStore:
    def __init__(self, path: str | Path = "backend/.audit/consultations.json") -> None:
        self.path = Path(path)
        self._lock = Lock()
        self._items: dict[str, dict[str, Any]] | None = None

    def upsert(self, consultation_id: str, record: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            items = self._load()
            items[consultation_id] = {**items.get(consultation_id, {}), **record}
            self._save(items)
            return items[consultation_id]

    def get(self, consultation_id: str) -> dict[str, Any] | None:
        with self._lock:
            return self._load().get(consultation_id)

    def _load(self) -> dict[str, dict[str, Any]]:
        if self._items is not None:
            return self._items
        if not self.path.exists():
            self._items = {}
            return self._items
        self._items = json.loads(self.path.read_text(encoding="utf-8"))
        return self._items

    def _save(self, items: dict[str, dict[str, Any]]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")


audit_store = ConsultationAuditStore()
