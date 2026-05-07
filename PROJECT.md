# Glucose Multi-Agent Consultation Platform

This repository implements a patient-facing glucose consultation management MVP.

## Architecture

- `backend/`: FastAPI API, patient sample loading, safety checks, local fallback consultation synthesis, CCCC CLI integration, and consultation audit storage.
- `frontend/`: Next.js patient dashboard with glucose trends, red flags, medication, diet, follow-up context, and four-agent consultation status.
- `infra/`: PostgreSQL and CCCC setup notes/scripts.

The backend sends real CCCC consultation tasks to group `glucose-care` when the daemon is available. If the daemon or actor runtime is unavailable, the API returns a local safety fallback and labels it as fallback.

## CCCC Actors

- `attending_doctor`: integrates specialist opinions and produces the final management plan.
- `metabolic_specialist`: analyzes glucose pattern, labs, complications, and treatment pathway.
- `pharmacist`: checks medication safety first, including hypoglycemia risk, contraindications, interactions, and adverse-effect monitoring.
- `nutritionist`: analyzes meals, carbohydrate quality/quantity, lifestyle patterns, and nutrition next steps.

## Required Actor Reply Shape

Every actor reply to a consultation task must be one JSON object:

```json
{
  "agent_key": "metabolic_specialist | pharmacist | nutritionist | attending_doctor",
  "conclusion": "short clinical conclusion",
  "evidence": ["patient data used as evidence"],
  "risks": ["safety or uncertainty notes"],
  "next_steps": ["clear next actions"],
  "confidence": 0.0,
  "safety_checked": true
}
```

The pharmacist must set `safety_checked` to `true` only after checking medication safety. The attending doctor must not mark a final plan complete unless the pharmacist safety check is present and true.

## Safety Boundary

This MVP is for assisted management design and demonstration. It must not present automated output as unconditional medical orders. Low glucose, very high glucose, ketone risk, pregnancy, children, severe kidney dysfunction, serious infection, acute symptoms, or missing critical medication context must trigger human review or urgent-care guidance.
