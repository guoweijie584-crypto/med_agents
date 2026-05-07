# CCCC Three-Layer Patient Consultation Closed Loop

## Goal

Build the patient consultation flow around the current CCCC event model while showing the reference memory architecture end to end. The main business flow is no longer a three-expert consultation. It is an intent-driven memory loop:

`patient question -> service admission -> risk triage -> intent routing -> RouteContract -> memory dispatch -> PatientAnswerContext -> doctor answer -> safety gate -> final response`

No patient consultation REST API is added. CCCC remains the event stream, and local audit JSON remains the state source that the frontend reads.

## Visible Agents

Only three agents are visible in the patient consultation flow:

- `clinical_orchestrator_agent`: service admission, risk triage, intent classification, RouteContract, evidence assembly, and safety gate.
- `memory_agent`: intent-driven memory scheduling, stage selection, lifecycle filtering, memory reads, and writeback decisions.
- `doctor_agent`: the only agent allowed to generate the patient-facing final answer.

The local `consultation_coordinator` remains the process that listens to CCCC, deduplicates events, runs the state machine, emits compact stage events, writes audit state, and publishes the final answer.

## RouteContract And Memory Linkage

`RouteContract` is the bridge between intent and memory. It must include:

- `primary_intent`, `secondary_intents`, `route_id`
- `required_data_domains`, `analysis_agents`
- `read_memory_scopes`, `timeline_scope`, `lifecycle_scope`
- `retrieval_budget`, `writeback_policy`
- `allowed_actions`, `forbidden_actions`, `doctor_handoff_required`

The memory loop follows the reference mechanism:

`intent constraint -> stage selection -> lifecycle filtering -> memory read -> evidence assembly -> writeback update`

Memory items are service context, not source-of-truth clinical facts. Structured glucose, medication, lab, and follow-up data remain the factual source. Single raw glucose readings are discarded from long-term memory. Medication adjustment, diagnosis, and prescription-boundary items enter `pending_review`.

## Audit Shape

Each case in `backend/.audit/cccc_patient_cases.json` should expose enough information for the frontend to explain the loop:

- `current_stage`
- `visible_agents`
- `stage_events`
- `route_contract`
- `memory_trace`
- `patient_answer_context`
- `doctor_draft`
- `safety_review`
- `final_response`
- `blocked_reason`

`PatientAnswerContext` contains:

- `risk_level`
- `intent`
- `fresh_features`
- `stage_memories`
- `raw_evidence_refs`
- `writeback_candidates`
- `allowed_actions`
- `forbidden_actions`

CCCC messages should stay compact and carry only `case_id`, `turn_id`, a short summary, and pointers such as `payload_ref`. Full evidence and memory traces stay in audit JSON to avoid Windows command-line length failures.

## Frontend Experience

The patient consultation panel should show the real audit state after submission:

- A stage progress bar from submission to final answer.
- Three visible agent cards for `clinical_orchestrator_agent`, `memory_agent`, and `doctor_agent`.
- A RouteContract panel highlighting `timeline_scope`, `lifecycle_scope`, `retrieval_budget`, and `writeback_policy`.
- A memory linkage panel showing read memories, filtered memories, writeback candidates, and review/discard/upsert decisions.
- A final response panel shown only when `safety_review.passed=true` and `final_response` exists.
- A blocked/error panel when the coordinator cannot complete the loop.

The old dashboard consultation snapshot can remain as a separate debug/showcase capability, but it is not the patient consultation main path.

## Effect Test Scenarios

Use deterministic demo scenarios to prove the full loop is visible:

- `post_meal_high`: intent should be `meal_glucose_reasoning`; memory reads diet/post-meal scopes; final answer explains likely contributors and creates a candidate memory.
- `low_glucose_shaky`: risk should be `urgent`; RouteContract forbids normal advice; final answer focuses on immediate safety and medical contact.
- `followup_prepare`: intent should be `followup_preparation`; memory reads follow-up, handoff, and glucose-management scopes; final answer gives preparation checklist.
- `med_adjustment`: medication adjustment is forbidden as a direct action; memory writeback goes to `pending_review`.
- `memory_reuse`: a later related question must show previous memory being read and influencing the answer context.

## Acceptance Tests

- Lightweight acknowledgements do not enter the full consultation loop.
- Low glucose, emergency terms, and medication adjustment terms set risk and forbidden actions correctly.
- Six intents produce RouteContracts with timeline, lifecycle, retrieval budget, and writeback policy.
- Memory reads filter by scope, stage, lifecycle status, expiration, and budget.
- Memory writes cover discard, upsert, review, TTL, and pending review.
- A fake CCCC patient message produces stage events for the three visible agents and completes with a final response.
- Unsafe doctor drafts are blocked or rewritten and are never published as `final_response`.
- Frontend status polling renders progress, RouteContract, memory trace, blocked reason, and final response.

## Run Commands

```powershell
$env:PYTHONPATH = "backend"
python -m app.services.cccc_consultation_coordinator --group glucose-care --poll-interval 5
```

Frontend:

```powershell
cd frontend
npm run dev
```
