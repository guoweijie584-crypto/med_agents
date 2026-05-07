from __future__ import annotations

import json
from typing import Any

from app.models import AgentOpinion


LIVE_AGENT_KEYS = ("metabolic_specialist", "pharmacist", "nutritionist", "attending_doctor")
LIVE_AGENT_TITLES = {
    "metabolic_specialist": "Metabolic Specialist",
    "pharmacist": "Pharmacist",
    "nutritionist": "Nutritionist",
    "attending_doctor": "Attending Doctor",
}
PEER_AGENT_KEYS = ("metabolic_specialist", "pharmacist", "nutritionist")


def parse_live_agent_opinions(
    ledger_text: str,
    reply_to_event_id: str | None,
    attending_event_id: str | None = None,
) -> list[AgentOpinion]:
    if not reply_to_event_id:
        return []

    events = _iter_cccc_events(ledger_text)
    event_by_id = {str(event.get("id")): event for event in events if event.get("id")}
    opinions: dict[str, AgentOpinion] = {}
    roots = [reply_to_event_id]
    if attending_event_id:
        roots.append(attending_event_id)
    for event in events:
        if event.get("kind") != "chat.message":
            continue
        data = event.get("data") if isinstance(event.get("data"), dict) else {}
        if not any(_replies_to_event(event, root, event_by_id) for root in roots):
            continue

        payload = _parse_json_object(str(data.get("text") or ""))
        if not payload:
            continue

        agent_key = str(payload.get("agent_key") or event.get("by") or "")
        if agent_key not in LIVE_AGENT_KEYS:
            continue

        opinions[agent_key] = AgentOpinion(
            agent_key=agent_key,
            title=LIVE_AGENT_TITLES[agent_key],
            conclusion=str(payload.get("conclusion") or ""),
            evidence=_string_list(payload.get("evidence")),
            risks=_string_list(payload.get("risks")),
            next_steps=_string_list(payload.get("next_steps")),
            confidence=_confidence(payload.get("confidence")),
            safety_checked=bool(payload.get("safety_checked")),
        )

    return [opinions[key] for key in LIVE_AGENT_KEYS if key in opinions]


def has_completed_live_consultation(opinions: list[AgentOpinion]) -> bool:
    by_key = {opinion.agent_key: opinion for opinion in opinions}
    return all(key in by_key for key in LIVE_AGENT_KEYS) and bool(by_key["pharmacist"].safety_checked)


def has_completed_peer_consultation(opinions: list[AgentOpinion]) -> bool:
    by_key = {opinion.agent_key: opinion for opinion in opinions}
    return all(key in by_key for key in PEER_AGENT_KEYS) and bool(by_key["pharmacist"].safety_checked)


def _iter_cccc_events(text: str) -> list[dict[str, Any]]:
    parsed = _parse_json_object(text)
    if parsed:
        return _events_from_payload(parsed)

    events: list[dict[str, Any]] = []
    for line in text.splitlines():
        parsed_line = _parse_json_object(line)
        if parsed_line:
            events.extend(_events_from_payload(parsed_line))
    return events


def _events_from_payload(payload: dict[str, Any]) -> list[dict[str, Any]]:
    result = payload.get("result")
    messages = result.get("messages") if isinstance(result, dict) else None
    if isinstance(messages, list):
        return [item for item in messages if isinstance(item, dict)]
    if payload.get("kind"):
        return [payload]
    return []


def _replies_to_event(event: dict[str, Any], root_event_id: str, event_by_id: dict[str, dict[str, Any]]) -> bool:
    visited: set[str] = set()
    current = event
    while True:
        data = current.get("data") if isinstance(current.get("data"), dict) else {}
        reply_to = data.get("reply_to")
        if not reply_to:
            return False

        reply_to_id = str(reply_to)
        if reply_to_id == root_event_id:
            return True
        if reply_to_id in visited:
            return False
        visited.add(reply_to_id)

        parent = event_by_id.get(reply_to_id)
        if not parent:
            return False
        current = parent


def _parse_json_object(text: str) -> dict[str, Any] | None:
    stripped = text.strip()
    if not stripped:
        return None
    try:
        payload = json.loads(stripped)
    except json.JSONDecodeError:
        start = stripped.find("{")
        end = stripped.rfind("}")
        if start < 0 or end <= start:
            return None
        try:
            payload = json.loads(stripped[start : end + 1])
        except json.JSONDecodeError:
            return None
    return payload if isinstance(payload, dict) else None


def _string_list(value: Any) -> list[str]:
    if isinstance(value, list):
        return [str(item) for item in value if item is not None]
    if value is None:
        return []
    return [str(value)]


def _confidence(value: Any) -> float:
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return 0.72
    return max(0.0, min(parsed, 1.0))
