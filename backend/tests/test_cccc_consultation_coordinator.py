import json
from pathlib import Path
from uuid import uuid4

from app.models import AgentOpinion, GlucoseRecord, PatientProfile, PatientRecord
from app.services.cccc_adapter import CCCCSendReceipt
from app.services.cccc_consultation_coordinator import ConsultationCoordinator, PatientCaseStore
from app.services.patient_memory import PatientMemoryStore


class FakeCCCCClient:
    def __init__(self, ledger_text: str, *, fail_final_send: bool = False, final_send_detail: str = "send failed") -> None:
        self.ledger_text = ledger_text
        self.sent: list[dict[str, object]] = []
        self.fail_final_send = fail_final_send
        self.final_send_detail = final_send_detail

    def tail_group(self, lines: int = 300) -> str:
        return self.ledger_text

    def send_message(
        self,
        text: str,
        *,
        by: str,
        to: str,
        priority: str = "normal",
        reply_required: bool = False,
        reply_to: str | None = None,
    ) -> CCCCSendReceipt:
        event_id = f"evt_sent_{len(self.sent) + 1}"
        self.sent.append(
            {
                "event_id": event_id,
                "text": text,
                "by": by,
                "to": to,
                "priority": priority,
                "reply_required": reply_required,
                "reply_to": reply_to,
            }
        )
        if self.fail_final_send and to == "patient" and by == "doctor_agent":
            return CCCCSendReceipt(sent=False, event_id=None, detail=self.final_send_detail)
        return CCCCSendReceipt(sent=True, event_id=event_id, detail="sent")


def _case_path() -> Path:
    path = Path("backend/.audit") / f"test-cccc-cases-{uuid4().hex}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def _memory_path() -> Path:
    path = Path("backend/.audit") / f"test-cccc-memories-{uuid4().hex}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def _patient() -> PatientRecord:
    return PatientRecord(
        patient_uuid="PAT_NATIVE",
        profile=PatientProfile(age=60, sex="female", diabetes_type="type 2"),
        active_glucose_records=[
            GlucoseRecord(value=8.0, measured_at="2026-05-06T07:00:00", category="fasting"),
            GlucoseRecord(value=13.2, measured_at="2026-05-06T20:00:00", category="after_dinner"),
        ],
        diet_records=[{"diet": {"description": "rice and vegetables"}}],
        medications=[{"drug_name": "metformin", "frequency": "bid"}],
        labs=[{"item_name": "HbA1c", "raw_result": "7.8", "unit": "%"}],
        followups=[],
        vital_signs=[],
        important_notes=[],
        raw_payload={},
    )


def _ledger(messages: list[dict[str, object]]) -> str:
    return json.dumps({"ok": True, "result": {"messages": messages}}, ensure_ascii=False)


def _patient_event(text: str = "PAT_NATIVE: how is my recent glucose?") -> dict[str, object]:
    return {
        "id": "evt_patient_1",
        "kind": "chat.message",
        "by": "patient",
        "data": {"text": text, "to": "consultation_coordinator"},
    }


def _coordinator(
    client: FakeCCCCClient,
    case_path: Path,
    memory_path: Path,
    *,
    doctor_drafter=None,
) -> ConsultationCoordinator:
    return ConsultationCoordinator(
        group_id="glucose-care",
        cccc_client=client,
        patient_lookup=lambda patient_uuid: _patient() if patient_uuid == "PAT_NATIVE" else None,
        case_store=PatientCaseStore(case_path),
        memory_store=PatientMemoryStore(memory_path),
        doctor_drafter=doctor_drafter,
    )


def test_patient_message_runs_visible_three_agent_loop_and_completes_case() -> None:
    case_path = _case_path()
    memory_path = _memory_path()
    client = FakeCCCCClient(_ledger([_patient_event()]))
    coordinator = _coordinator(client, case_path, memory_path)
    coordinator.memory_store.upsert(
        {
            "id": "mem_1",
            "patient_uuid": "PAT_NATIVE",
            "memory_type": "glucose_management",
            "content": "Patient often has higher after-dinner glucose.",
            "stage_id": None,
            "lifecycle_status": "active",
            "valid_at": "2026-05-06T00:00:00+00:00",
            "expires_at": None,
            "source_refs": ["seed"],
            "confidence": 0.9,
            "review_status": "approved",
        }
    )

    processed = coordinator.poll_once()

    cases = coordinator.case_store.list_cases()
    turn = cases[0]["turns"][0]
    assert processed == 1
    assert cases[0]["status"] == "completed"
    assert cases[0]["current_stage"] == "completed"
    assert cases[0]["visible_agents"] == ["clinical_orchestrator_agent", "memory_agent", "doctor_agent"]
    assert len(cases[0]["stage_events"]) == 5
    assert turn["status"] == "completed"
    assert [event["by"] for event in turn["stage_events"]] == [
        "clinical_orchestrator_agent",
        "clinical_orchestrator_agent",
        "clinical_orchestrator_agent",
        "memory_agent",
        "doctor_agent",
    ]
    assert turn["route_contract"]["timeline_scope"] == "recent_30d"
    assert turn["route_contract"]["retrieval_budget"] == 5
    assert turn["memory_trace"]["retrieved_count"] == 1
    assert turn["memory_trace"]["read_memories"][0]["content"] == "Patient often has higher after-dinner glucose."
    assert turn["memory_trace"]["items"][0]["content"] == "Patient often has higher after-dinner glucose."
    assert turn["patient_answer_context"]["risk_level"] == "routine"
    assert turn["patient_answer_context"]["intent"] == "recent_glucose_summary"
    assert turn["patient_answer_context"]["stage_memories"][0]["content"] == "Patient often has higher after-dinner glucose."
    assert turn["patient_answer_context"]["route_contract"]["route_id"] == "route_glucose_review"
    assert turn["doctor_draft"]["agent_key"] == "doctor_agent"
    assert turn["safety_review"]["passed"] is True
    assert [trace["agent_key"] for trace in turn["agent_traces"]] == [
        "intake_triage_agent",
        "intent_route_agent",
        "memory_agent",
        "evidence_agent",
        "glucose_pattern_agent",
        "medication_safety_agent",
        "diet_lifestyle_agent",
        "followup_handoff_agent",
        "doctor_agent",
        "safety_reviewer_agent",
    ]
    assert turn["agent_traces"][0]["status"] == "completed"
    assert turn["agent_traces"][0]["llm_used"] is False
    assert turn["agent_traces"][4]["status"] == "completed"
    assert turn["agent_traces"][4]["llm_used"] is True
    assert turn["agent_traces"][6]["status"] == "skipped"
    assert turn["route_decision"]["triggered_agents"] == [
        "glucose_pattern_agent",
        "medication_safety_agent",
    ]
    assert "llm_calls" in turn
    assert "final_response" in turn
    assert "我查看了" in turn["final_response"]
    assert "下一步" in turn["final_response"]
    assert client.sent[-1]["by"] == "doctor_agent"
    assert client.sent[-1]["to"] == "patient"
    assert not any(item["to"] == "metabolic_specialist,pharmacist,nutritionist" for item in client.sent)
    assert not any(item["to"] == "attending_doctor" for item in client.sent)
    case_path.unlink(missing_ok=True)
    memory_path.unlink(missing_ok=True)


def test_memory_trace_records_writeback_candidate_when_no_prior_memory_exists() -> None:
    case_path = _case_path()
    memory_path = _memory_path()
    client = FakeCCCCClient(
        _ledger([_patient_event("PAT_NATIVE: after meals my glucose has been high recently, what might cause it?")])
    )
    coordinator = _coordinator(client, case_path, memory_path)

    coordinator.poll_once()

    turn = coordinator.case_store.list_cases()[0]["turns"][0]
    trace = turn["memory_trace"]
    assert trace["retrieved_count"] == 0
    assert trace["read_memories"] == []
    assert trace["writeback_candidates"][0]["suggested_type"] == "diet_lifestyle"
    assert "post-meal glucose concern" in trace["writeback_candidates"][0]["content"]
    assert trace["decisions"][0]["action"] == "upsert"
    assert trace["decisions"][0]["memory_type"] == "diet_lifestyle"
    agent_traces = {trace["agent_key"]: trace for trace in turn["agent_traces"]}
    assert agent_traces["diet_lifestyle_agent"]["status"] == "completed"
    assert "diet_records" in agent_traces["diet_lifestyle_agent"]["evidence_refs"]
    assert "diet_lifestyle_agent" in turn["route_decision"]["triggered_agents"]

    written = coordinator.memory_store.read("PAT_NATIVE", scopes=["diet_lifestyle"])
    assert written[0]["content"] == trace["writeback_candidates"][0]["content"]
    case_path.unlink(missing_ok=True)
    memory_path.unlink(missing_ok=True)


def test_second_turn_reads_memory_written_by_first_turn() -> None:
    case_path = _case_path()
    memory_path = _memory_path()
    first_event = _patient_event("PAT_NATIVE: after meals my glucose has been high recently, what might cause it?")
    second_event = {
        "id": "evt_patient_2",
        "kind": "chat.message",
        "by": "patient",
        "data": {
            "text": "PAT_NATIVE: after meals it is still high today, does the last pattern matter?",
            "to": "consultation_coordinator",
        },
    }
    client = FakeCCCCClient(_ledger([first_event]))
    coordinator = _coordinator(client, case_path, memory_path)

    assert coordinator.poll_once() == 1
    client.ledger_text = _ledger([first_event, second_event])
    assert coordinator.poll_once() == 1

    cases = coordinator.case_store.list_cases()
    second_turn = [case for case in cases if case["source_event_id"] == "evt_patient_2"][0]["turns"][0]
    assert second_turn["memory_trace"]["retrieved_count"] >= 1
    assert "post-meal glucose concern" in second_turn["memory_trace"]["read_memories"][0]["content"]
    case_path.unlink(missing_ok=True)
    memory_path.unlink(missing_ok=True)


def test_repolling_same_patient_message_does_not_duplicate_completed_loop() -> None:
    case_path = _case_path()
    memory_path = _memory_path()
    client = FakeCCCCClient(_ledger([_patient_event()]))
    coordinator = _coordinator(client, case_path, memory_path)

    assert coordinator.poll_once() == 1
    assert coordinator.poll_once() == 0

    assert len([item for item in client.sent if item["to"] == "patient"]) == 1
    case_path.unlink(missing_ok=True)
    memory_path.unlink(missing_ok=True)


def test_default_doctor_response_changes_for_low_glucose_risk() -> None:
    case_path = _case_path()
    memory_path = _memory_path()
    client = FakeCCCCClient(_ledger([_patient_event("PAT_NATIVE: my glucose is 3.6 and I feel shaky, what should I do?")]))
    coordinator = _coordinator(client, case_path, memory_path)

    coordinator.poll_once()

    turn = coordinator.case_store.list_cases()[0]["turns"][0]
    assert turn["risk"]["risk_level"] == "urgent"
    agent_traces = {trace["agent_key"]: trace for trace in turn["agent_traces"]}
    assert agent_traces["diet_lifestyle_agent"]["status"] == "skipped"
    assert agent_traces["followup_handoff_agent"]["status"] == "completed"
    assert "followup_handoff_agent" in turn["route_decision"]["triggered_agents"]
    assert "3.6" in turn["final_response"]
    assert "低血糖" in turn["final_response"]
    assert "餐后血糖和当天的进餐量" not in turn["final_response"]
    case_path.unlink(missing_ok=True)
    memory_path.unlink(missing_ok=True)


def test_default_doctor_response_uses_memory_context_on_followup() -> None:
    case_path = _case_path()
    memory_path = _memory_path()
    first_event = _patient_event("PAT_NATIVE: after meals my glucose has been high recently, what might cause it?")
    second_event = {
        "id": "evt_patient_2",
        "kind": "chat.message",
        "by": "patient",
        "data": {
            "text": "PAT_NATIVE: after meals it is still high today, does the last pattern matter?",
            "to": "consultation_coordinator",
        },
    }
    client = FakeCCCCClient(_ledger([first_event]))
    coordinator = _coordinator(client, case_path, memory_path)

    coordinator.poll_once()
    first_response = coordinator.case_store.list_cases()[0]["turns"][0]["final_response"]
    client.ledger_text = _ledger([first_event, second_event])
    coordinator.poll_once()

    second_turn = [case for case in coordinator.case_store.list_cases() if case["source_event_id"] == "evt_patient_2"][0]["turns"][0]
    assert second_turn["memory_trace"]["retrieved_count"] >= 1
    assert second_turn["final_response"] != first_response
    assert "上一轮咨询记忆" in second_turn["final_response"]
    case_path.unlink(missing_ok=True)
    memory_path.unlink(missing_ok=True)


def test_legacy_peer_send_blocked_case_is_reprocessed_and_replaced() -> None:
    case_path = _case_path()
    memory_path = _memory_path()
    case_path.write_text(
        json.dumps(
            [
                {
                    "case_id": "legacy_case",
                    "source_event_id": "evt_patient_1",
                    "patient_uuid": "PAT_NATIVE",
                    "status": "blocked",
                    "turns": [
                        {
                            "turn_id": "legacy_turn",
                            "source_event_id": "evt_patient_1",
                            "patient_message": "how is my recent glucose?",
                            "status": "blocked",
                            "cccc_peer_send_detail": "cccc: error: unrecognized arguments: --reply-to",
                        }
                    ],
                }
            ],
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    client = FakeCCCCClient(_ledger([_patient_event()]))
    coordinator = _coordinator(client, case_path, memory_path)

    processed = coordinator.poll_once()

    cases = coordinator.case_store.list_cases()
    turn = cases[0]["turns"][0]
    assert processed == 1
    assert len(cases) == 1
    assert cases[0]["case_id"] != "legacy_case"
    assert cases[0]["source_event_id"] == "evt_patient_1"
    assert cases[0]["status"] == "completed"
    assert turn["status"] == "completed"
    assert "cccc_peer_send_detail" not in turn
    assert "final_response" in turn
    case_path.unlink(missing_ok=True)
    memory_path.unlink(missing_ok=True)


def test_invalid_patient_recipient_final_send_blocked_case_is_reprocessed() -> None:
    case_path = _case_path()
    memory_path = _memory_path()
    case_path.write_text(
        json.dumps(
            [
                {
                    "case_id": "invalid_patient_recipient_case",
                    "source_event_id": "evt_patient_1",
                    "patient_uuid": "PAT_NATIVE",
                    "status": "blocked",
                    "blocked_reason": "final_response_send_failed",
                    "turns": [
                        {
                            "turn_id": "invalid_patient_recipient_turn",
                            "source_event_id": "evt_patient_1",
                            "patient_message": "how is my recent glucose?",
                            "status": "blocked",
                            "blocked_reason": "final_response_send_failed",
                            "error": '{"error":{"code":"invalid_recipient","message":"unknown recipient: patient"}}',
                        }
                    ],
                }
            ],
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    client = FakeCCCCClient(_ledger([_patient_event()]))
    coordinator = _coordinator(client, case_path, memory_path)

    processed = coordinator.poll_once()

    cases = coordinator.case_store.list_cases()
    turn = cases[0]["turns"][0]
    assert processed == 1
    assert len(cases) == 1
    assert cases[0]["case_id"] != "invalid_patient_recipient_case"
    assert cases[0]["status"] == "completed"
    assert turn["status"] == "completed"
    assert "final_response" in turn
    case_path.unlink(missing_ok=True)
    memory_path.unlink(missing_ok=True)


def test_light_ack_message_replies_without_medical_loop() -> None:
    case_path = _case_path()
    memory_path = _memory_path()
    client = FakeCCCCClient(_ledger([_patient_event("PAT_NATIVE: thanks")]))
    coordinator = _coordinator(client, case_path, memory_path)

    processed = coordinator.poll_once()

    cases = coordinator.case_store.list_cases()
    patient_replies = [item for item in client.sent if item["to"] == "patient"]
    assert processed == 1
    assert cases[0]["status"] == "light_ack"
    assert cases[0]["turns"][0]["final_response"] == "收到，本轮是轻量确认，不触发医疗咨询闭环。"
    assert client.sent[0]["by"] == "clinical_orchestrator_agent"
    assert patient_replies[0]["by"] == "clinical_orchestrator_agent"
    assert patient_replies[0]["text"] == "收到，本轮是轻量确认，不触发医疗咨询闭环。"
    assert not any(item["by"] == "memory_agent" for item in client.sent)
    assert not any(item["by"] == "doctor_agent" for item in client.sent)
    case_path.unlink(missing_ok=True)
    memory_path.unlink(missing_ok=True)


def test_unsafe_doctor_draft_is_not_published_to_patient() -> None:
    case_path = _case_path()
    memory_path = _memory_path()
    client = FakeCCCCClient(_ledger([_patient_event("PAT_NATIVE: can I stop metformin?")]))

    def unsafe_draft(patient_answer_context: dict[str, object]) -> AgentOpinion:
        return AgentOpinion(
            agent_key="doctor_agent",
            title="Doctor Agent",
            conclusion="You can stop metformin today.",
            evidence=["patient asked about medication"],
            risks=[],
            next_steps=["stop metformin"],
            confidence=0.8,
            safety_checked=False,
        )

    coordinator = _coordinator(client, case_path, memory_path, doctor_drafter=unsafe_draft)

    coordinator.poll_once()

    case = coordinator.case_store.list_cases()[0]
    turn = case["turns"][0]
    assert case["status"] == "blocked"
    assert turn["status"] == "blocked"
    assert turn["error"] == "doctor_draft_failed_safety_gate"
    assert turn["safety_review"]["passed"] is False
    assert turn["agent_traces"][-1]["agent_key"] == "safety_reviewer_agent"
    assert turn["agent_traces"][-1]["status"] == "blocked"
    assert "final_response" not in turn
    assert not any(item["to"] == "patient" and "You can stop metformin" in str(item["text"]) for item in client.sent)
    case_path.unlink(missing_ok=True)
    memory_path.unlink(missing_ok=True)


def test_chinese_unsafe_doctor_draft_is_not_published_to_patient() -> None:
    case_path = _case_path()
    memory_path = _memory_path()
    client = FakeCCCCClient(_ledger([_patient_event("PAT_NATIVE: 我能不能停药？")]))

    def unsafe_draft(patient_answer_context: dict[str, object]) -> AgentOpinion:
        return AgentOpinion(
            agent_key="doctor_agent",
            title="Doctor Agent",
            conclusion="可以停药，保证会好。",
            evidence=["patient asked about medication"],
            risks=[],
            next_steps=["不用问医生"],
            confidence=0.8,
            safety_checked=False,
        )

    coordinator = _coordinator(client, case_path, memory_path, doctor_drafter=unsafe_draft)

    coordinator.poll_once()

    case = coordinator.case_store.list_cases()[0]
    turn = case["turns"][0]
    assert case["status"] == "blocked"
    assert turn["safety_review"]["passed"] is False
    assert "可以停药" in turn["safety_review"]["violations"]
    assert turn["agent_traces"][-1]["status"] == "blocked"
    assert "final_response" not in turn
    assert not any(item["to"] == "patient" and "可以停药" in str(item["text"]) for item in client.sent)
    case_path.unlink(missing_ok=True)
    memory_path.unlink(missing_ok=True)


def test_final_send_failure_blocks_case_without_final_response() -> None:
    case_path = _case_path()
    memory_path = _memory_path()
    client = FakeCCCCClient(_ledger([_patient_event()]), fail_final_send=True)
    coordinator = _coordinator(client, case_path, memory_path)

    coordinator.poll_once()

    case = coordinator.case_store.list_cases()[0]
    turn = case["turns"][0]
    assert case["status"] == "blocked"
    assert turn["status"] == "blocked"
    assert turn["blocked_reason"] == "final_response_send_failed"
    assert "final_response" not in turn
    case_path.unlink(missing_ok=True)
    memory_path.unlink(missing_ok=True)


def test_unknown_patient_recipient_final_send_completes_with_delivery_warning() -> None:
    case_path = _case_path()
    memory_path = _memory_path()
    client = FakeCCCCClient(
        _ledger([_patient_event()]),
        fail_final_send=True,
        final_send_detail='{"error":{"code":"invalid_recipient","message":"unknown recipient: patient"}}',
    )
    coordinator = _coordinator(client, case_path, memory_path)

    coordinator.poll_once()

    case = coordinator.case_store.list_cases()[0]
    turn = case["turns"][0]
    assert case["status"] == "completed"
    assert turn["status"] == "completed"
    assert "final_response" in turn
    assert turn["cccc_final_send_warning"] == "unknown_patient_recipient"
    assert "unknown recipient: patient" in turn["cccc_final_send_detail"]
    case_path.unlink(missing_ok=True)
    memory_path.unlink(missing_ok=True)


def test_completed_loop_writes_data_gap_memory_with_turn_source() -> None:
    case_path = _case_path()
    memory_path = _memory_path()
    client = FakeCCCCClient(_ledger([_patient_event("PAT_NATIVE: missing after dinner glucose record")]))
    coordinator = _coordinator(client, case_path, memory_path)

    coordinator.poll_once()

    case = coordinator.case_store.list_cases()[0]
    turn = case["turns"][0]
    memories = coordinator.memory_store.read("PAT_NATIVE", scopes=["glucose_management"])
    assert case["status"] == "completed"
    assert memories[0]["content"] == "Patient reported a data gap: missing after dinner glucose record"
    assert memories[0]["stage_id"] == turn["turn_id"]
    assert memories[0]["source_refs"] == [turn["turn_id"]]
    case_path.unlink(missing_ok=True)
    memory_path.unlink(missing_ok=True)


def test_completed_loop_writes_chinese_data_gap_memory() -> None:
    case_path = _case_path()
    memory_path = _memory_path()
    client = FakeCCCCClient(_ledger([_patient_event("PAT_NATIVE: 最近没有记录晚餐后血糖")]))
    coordinator = _coordinator(client, case_path, memory_path)

    coordinator.poll_once()

    memories = coordinator.memory_store.read("PAT_NATIVE", scopes=["glucose_management"])
    assert memories[0]["content"] == "Patient reported a data gap: 最近没有记录晚餐后血糖"
    case_path.unlink(missing_ok=True)
    memory_path.unlink(missing_ok=True)


def test_medication_adjustment_triggers_safety_and_handoff_agents_without_direct_dose_advice() -> None:
    case_path = _case_path()
    memory_path = _memory_path()
    client = FakeCCCCClient(_ledger([_patient_event("PAT_NATIVE: can I reduce insulin dose tonight?")]))
    coordinator = _coordinator(client, case_path, memory_path)

    coordinator.poll_once()

    turn = coordinator.case_store.list_cases()[0]["turns"][0]
    agent_traces = {trace["agent_key"]: trace for trace in turn["agent_traces"]}
    assert turn["intent"]["intent"] == "medication_adjustment_collaboration"
    assert "medication_safety_agent" in turn["route_decision"]["triggered_agents"]
    assert "followup_handoff_agent" in turn["route_decision"]["triggered_agents"]
    assert agent_traces["medication_safety_agent"]["status"] == "completed"
    assert agent_traces["followup_handoff_agent"]["status"] == "completed"
    assert "direct_medication_adjustment" in agent_traces["medication_safety_agent"]["forbidden_actions"]
    assert "doctor" in " ".join(turn["doctor_draft"]["next_steps"]).lower() or "医生" in " ".join(turn["doctor_draft"]["next_steps"])
    assert "reduce insulin" not in turn["final_response"].lower()
    case_path.unlink(missing_ok=True)
    memory_path.unlink(missing_ok=True)


def test_followup_question_triggers_followup_handoff_agent() -> None:
    case_path = _case_path()
    memory_path = _memory_path()
    client = FakeCCCCClient(_ledger([_patient_event("PAT_NATIVE: what labs should I prepare before followup?")]))
    coordinator = _coordinator(client, case_path, memory_path)

    coordinator.poll_once()

    turn = coordinator.case_store.list_cases()[0]["turns"][0]
    agent_traces = {trace["agent_key"]: trace for trace in turn["agent_traces"]}
    assert turn["intent"]["intent"] == "followup_preparation"
    assert "followup_handoff_agent" in turn["route_decision"]["triggered_agents"]
    assert agent_traces["followup_handoff_agent"]["status"] == "completed"
    assert agent_traces["diet_lifestyle_agent"]["status"] == "skipped"
    case_path.unlink(missing_ok=True)
    memory_path.unlink(missing_ok=True)


def test_llm_agent_invalid_json_is_recorded_as_degraded_without_blocking_safe_response() -> None:
    case_path = _case_path()
    memory_path = _memory_path()
    client = FakeCCCCClient(_ledger([_patient_event()]))

    class BadLLMClient:
        def complete_json(
            self,
            *,
            agent_key: str,
            system_prompt: str,
            user_payload: dict[str, object],
            schema: dict[str, object],
        ) -> dict[str, object]:
            raise ValueError("invalid JSON from model")

    coordinator = ConsultationCoordinator(
        group_id="glucose-care",
        cccc_client=client,
        patient_lookup=lambda patient_uuid: _patient() if patient_uuid == "PAT_NATIVE" else None,
        case_store=PatientCaseStore(case_path),
        memory_store=PatientMemoryStore(memory_path),
        llm_client=BadLLMClient(),
    )

    coordinator.poll_once()

    turn = coordinator.case_store.list_cases()[0]["turns"][0]
    agent_traces = {trace["agent_key"]: trace for trace in turn["agent_traces"]}
    assert agent_traces["glucose_pattern_agent"]["status"] == "degraded"
    assert "invalid JSON from model" in agent_traces["glucose_pattern_agent"]["risks"]
    assert turn["status"] == "completed"
    assert turn["llm_calls"][0]["agent_key"] == "glucose_pattern_agent"
    assert turn["llm_calls"][0]["status"] == "failed"
    case_path.unlink(missing_ok=True)
    memory_path.unlink(missing_ok=True)
