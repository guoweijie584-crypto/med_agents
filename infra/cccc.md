# CCCC Runtime Notes

The backend expects the CCCC CLI to be available on `PATH` and checks:

```powershell
cccc daemon status
```

Recommended actor names for the glucose consultation group:

- `attending_doctor`
- `metabolic_specialist`
- `pharmacist`
- `nutritionist`

The MVP backend currently prepares the patient context and structured consultation payload, then returns a local structured synthesis when the daemon or actor runtime is unavailable. Once the CCCC runtime is configured, wire the payload into the group and persist the ledger response beside the structured `ConsultationResult`.

Required actor output shape:

```json
{
  "agent_key": "pharmacist",
  "conclusion": "string",
  "evidence": ["string"],
  "risks": ["string"],
  "next_steps": ["string"],
  "confidence": 0.0,
  "safety_checked": true
}
```
