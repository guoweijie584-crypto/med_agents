import json

from app.services.cccc_replies import has_completed_peer_consultation, parse_live_agent_opinions


def _agent_text(agent_key: str, *, safety_checked: bool = True) -> str:
    return json.dumps(
        {
            "agent_key": agent_key,
            "conclusion": f"{agent_key} conclusion",
            "evidence": [f"{agent_key} evidence"],
            "risks": [f"{agent_key} risk"],
            "next_steps": [f"{agent_key} next step"],
            "confidence": 0.84,
            "safety_checked": safety_checked,
        }
    )


def test_parse_live_agent_opinions_follows_reply_chain_from_backend_event() -> None:
    ledger_text = json.dumps(
        {
            "ok": True,
            "result": {
                "messages": [
                    {
                        "id": "evt_backend",
                        "kind": "chat.message",
                        "by": "backend",
                        "data": {"text": "consultation request"},
                    },
                    {
                        "id": "evt_pharmacist",
                        "kind": "chat.message",
                        "by": "pharmacist",
                        "data": {"text": _agent_text("pharmacist"), "reply_to": "evt_backend"},
                    },
                    {
                        "id": "evt_metabolic",
                        "kind": "chat.message",
                        "by": "metabolic_specialist",
                        "data": {"text": _agent_text("metabolic_specialist"), "reply_to": "evt_pharmacist"},
                    },
                    {
                        "id": "evt_nutritionist",
                        "kind": "chat.message",
                        "by": "nutritionist",
                        "data": {"text": _agent_text("nutritionist"), "reply_to": "evt_pharmacist"},
                    },
                ]
            },
        }
    )

    opinions = parse_live_agent_opinions(ledger_text, "evt_backend")

    assert [opinion.agent_key for opinion in opinions] == [
        "metabolic_specialist",
        "pharmacist",
        "nutritionist",
    ]
    assert has_completed_peer_consultation(opinions)
