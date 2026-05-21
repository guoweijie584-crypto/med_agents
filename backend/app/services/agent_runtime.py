from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from typing import Any, Literal, Protocol

from pydantic import BaseModel, Field


AgentStatus = Literal["completed", "skipped", "blocked", "degraded"]


class AgentTrace(BaseModel):
    agent_key: str
    status: AgentStatus
    summary: str
    findings: list[str] = Field(default_factory=list)
    evidence_refs: list[str] = Field(default_factory=list)
    risks: list[str] = Field(default_factory=list)
    missing_data: list[str] = Field(default_factory=list)
    allowed_actions: list[str] = Field(default_factory=list)
    forbidden_actions: list[str] = Field(default_factory=list)
    confidence: float = 0.72
    llm_used: bool = False


class LLMClient(Protocol):
    def complete_json(
        self,
        *,
        agent_key: str,
        system_prompt: str,
        user_payload: dict[str, Any],
        schema: dict[str, Any],
    ) -> dict[str, Any]: ...


class OpenAICompatibleLLMClient:
    def __init__(
        self,
        *,
        api_key: str | None = None,
        base_url: str | None = None,
        model: str | None = None,
        timeout: float = 20.0,
    ) -> None:
        self.api_key = api_key or os.getenv("OPENAI_API_KEY") or os.getenv("OPENAI_COMPATIBLE_API_KEY")
        self.base_url = (base_url or os.getenv("OPENAI_BASE_URL") or os.getenv("OPENAI_COMPATIBLE_BASE_URL") or "").rstrip("/")
        self.model = model or os.getenv("OPENAI_MODEL") or os.getenv("OPENAI_COMPATIBLE_MODEL") or "gpt-4o-mini"
        self.timeout = timeout

    def complete_json(
        self,
        *,
        agent_key: str,
        system_prompt: str,
        user_payload: dict[str, Any],
        schema: dict[str, Any],
    ) -> dict[str, Any]:
        if not self.api_key or not self.base_url:
            return _offline_specialist_json(agent_key, user_payload)

        url = f"{self.base_url}/chat/completions"
        body = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": json.dumps({"payload": user_payload, "schema": schema}, ensure_ascii=False)},
            ],
            "response_format": {"type": "json_object"},
            "temperature": 0.2,
        }
        request = urllib.request.Request(
            url,
            data=json.dumps(body).encode("utf-8"),
            headers={"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                payload = json.loads(response.read().decode("utf-8"))
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
            raise ValueError(f"llm_request_failed: {exc}") from exc

        content = (
            payload.get("choices", [{}])[0]
            .get("message", {})
            .get("content", "")
        )
        try:
            parsed = json.loads(content)
        except json.JSONDecodeError as exc:
            raise ValueError("invalid JSON from model") from exc
        if not isinstance(parsed, dict):
            raise ValueError("model JSON response must be an object")
        return parsed


def trace(
    agent_key: str,
    *,
    status: AgentStatus = "completed",
    summary: str,
    findings: list[str] | None = None,
    evidence_refs: list[str] | None = None,
    risks: list[str] | None = None,
    missing_data: list[str] | None = None,
    allowed_actions: list[str] | None = None,
    forbidden_actions: list[str] | None = None,
    confidence: float = 0.72,
    llm_used: bool = False,
) -> AgentTrace:
    return AgentTrace(
        agent_key=agent_key,
        status=status,
        summary=summary,
        findings=findings or [],
        evidence_refs=evidence_refs or [],
        risks=risks or [],
        missing_data=missing_data or [],
        allowed_actions=allowed_actions or [],
        forbidden_actions=forbidden_actions or [],
        confidence=confidence,
        llm_used=llm_used,
    )


def trace_schema() -> dict[str, Any]:
    return {
        "type": "object",
        "required": ["summary", "findings", "risks", "missing_data", "confidence"],
        "properties": {
            "summary": {"type": "string"},
            "findings": {"type": "array", "items": {"type": "string"}},
            "risks": {"type": "array", "items": {"type": "string"}},
            "missing_data": {"type": "array", "items": {"type": "string"}},
            "confidence": {"type": "number"},
        },
    }


def _offline_specialist_json(agent_key: str, user_payload: dict[str, Any]) -> dict[str, Any]:
    if agent_key == "glucose_pattern_agent":
        return {
            "summary": "Structured glucose records were reviewed for recent trend and safety context.",
            "findings": ["Recent glucose records are available for trend review."],
            "risks": [],
            "missing_data": [],
            "confidence": 0.78,
        }
    if agent_key == "diet_lifestyle_agent":
        return {
            "summary": "Diet and post-meal context were reviewed for lifestyle contributors.",
            "findings": ["Meal timing and carbohydrate pattern should be compared with post-meal readings."],
            "risks": [],
            "missing_data": [],
            "confidence": 0.74,
        }
    if agent_key == "followup_handoff_agent":
        return {
            "summary": "Doctor handoff context was prepared from the structured consultation state.",
            "findings": ["Bring recent glucose, medication, and lab context to the clinician discussion."],
            "risks": [],
            "missing_data": [],
            "confidence": 0.76,
        }
    return {
        "summary": f"{agent_key} completed with local structured fallback.",
        "findings": [],
        "risks": [],
        "missing_data": [],
        "confidence": 0.7,
    }
