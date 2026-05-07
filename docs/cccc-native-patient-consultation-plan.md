# CCCC Native Patient Consultation Closed Loop

## Goal

Build patient consultation around the existing CCCC group interaction model, without adding a new patient consultation REST API. A local `consultation_coordinator` process listens to CCCC ledger messages, runs intake/risk/intent/route/evidence/memory orchestration, dispatches work to three expert actors, routes completed peer opinions to the attending doctor, gates the final response for safety, and publishes the final patient-facing answer back into CCCC.

## Architecture

The CCCC ledger is the source event stream. Local JSON files are used only for case state, deduplication, and patient memory cache:

- `backend/.audit/cccc_patient_cases.json`: coordinator case and turn state.
- `backend/.audit/patient_memories.json`: lightweight memory items and review queue.

The existing FastAPI service remains available for sample data and the existing dashboard. The patient consultation flow does not add `/patient-chat/*` or another REST entry point.

## Message Protocol

Patient messages are CCCC chat messages addressed to `consultation_coordinator`. They must include a patient id marker, either `patient_uuid=PAT_xxx`, `PAT_xxx: question`, or `PAT_xxx：question`.

Coordinator messages use `by=consultation_coordinator`.

Expert actors remain:

- `metabolic_specialist`
- `pharmacist`
- `nutritionist`
- `attending_doctor`

## Closed Loop

1. The coordinator polls `cccc tail --group glucose-care`.
2. It extracts new patient messages addressed to `consultation_coordinator`.
3. `ServiceAdmission` rejects lightweight acknowledgements such as "好的", "收到", or "谢谢" and replies with a short acknowledgement.
4. Medical messages run through `RiskTriage`, `IntentRouter`, and `RouteContractBuilder`.
5. `EvidenceBuilder` assembles patient data and matching memory items based on the route contract.
6. The coordinator sends a structured JSON task to `metabolic_specialist,pharmacist,nutritionist`.
7. When all three peer opinions arrive and the pharmacist has `safety_checked=true`, the coordinator sends an attending synthesis task to `attending_doctor`.
8. When the attending doctor replies, the coordinator runs `SafetyGate`.
9. If safety passes, the coordinator publishes the final patient-facing response to CCCC and marks the turn completed.
10. If safety fails, the coordinator sends a rewrite request to `attending_doctor` and keeps the turn in `waiting_attending_rewrite`.
11. Memory candidates are classified after each completed turn: single raw measurements are discarded, time-varying states get TTL, medication adjustment/diagnosis memories go to review.

## File Map

- `backend/app/services/patient_intake.py`: service admission and patient message parsing.
- `backend/app/services/risk_triage.py`: rule-based risk classification with safety overlay.
- `backend/app/services/intent_router.py`: six-intent rule router.
- `backend/app/services/route_contract.py`: route contract profiles and forbidden actions.
- `backend/app/services/evidence_builder.py`: compact CCCC-ready patient evidence.
- `backend/app/services/patient_memory.py`: JSON memory store and write policy.
- `backend/app/services/cccc_consultation_coordinator.py`: polling loop, state machine, dispatch, safety gate, CLI entry.
- `backend/tests/test_patient_intake_routing.py`: intake/risk/intent/route coverage.
- `backend/tests/test_patient_memory_evidence.py`: evidence and memory policy coverage.
- `backend/tests/test_cccc_consultation_coordinator.py`: coordinator integration coverage with fake CCCC client.

## State Machine

- `received`: patient message accepted by the coordinator.
- `light_ack`: lightweight message acknowledged without expert dispatch.
- `waiting_experts`: peer task sent to the three expert actors.
- `waiting_attending`: peer opinions complete and attending task sent.
- `waiting_attending_rewrite`: attending response failed safety review; rewrite requested.
- `completed`: attending response passed safety and final patient answer was published.
- `blocked`: CCCC send failed or patient data could not be found.

## Reference Mapping

- `service_admission.py` -> `patient_intake.py`
- `risk_triage.py` and `llm_risk_triage.py` -> `risk_triage.py` rules now, optional LLM client later.
- `intent_router.py` and `llm_intent_classifier.py` -> `intent_router.py` rules now, optional LLM client later.
- `route_contract.py` -> `route_contract.py`
- `memory_manager.py`, `clinical_memory.py`, `write_policy.py` -> `patient_memory.py`
- `safety/rule_engine.py` and `configs/policies/medical_safety.yaml` -> coordinator `SafetyGate`

## Acceptance Tests

- Lightweight messages do not trigger expert CCCC dispatch.
- Low glucose, urgent symptoms, and medication adjustment requests raise risk and forbid direct medication adjustment.
- Six patient intents produce expected route contracts.
- Evidence assembly follows the route contract and keeps prompts compact.
- Memory policy discards single raw measurements, writes TTL for time-varying data gaps, and queues medication adjustment memories for review.
- A fake ledger patient message creates a case and sends peer tasks.
- Three peer JSON replies trigger attending dispatch only after pharmacist safety check.
- Attending JSON response publishes a final CCCC message only after safety passes.
- Unsafe attending text triggers an attending rewrite request, not local medical advice generation.

## Run Command

```powershell
$env:PYTHONPATH = "backend"
python -m app.services.cccc_consultation_coordinator --group glucose-care --poll-interval 5
```
