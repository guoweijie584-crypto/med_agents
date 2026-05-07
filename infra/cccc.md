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

Bootstrap the local group:

```powershell
.\infra\bootstrap_cccc.ps1 -GroupId glucose-care -Runtime codex
```

Manual equivalent:

```powershell
cccc daemon start
# Create the group and copy the returned result.group_id, for example g_603df0e1c4d6.
cccc group create --title glucose-care --topic "Multi-agent glucose consultation"
cccc attach --group <group_id> .
cccc group use <group_id>
cccc actor add attending_doctor --title 主治医生 --runtime codex --group <group_id>
cccc actor add metabolic_specialist --title 代谢病医生 --runtime codex --group <group_id>
cccc actor add pharmacist --title 药剂师 --runtime codex --group <group_id>
cccc actor add nutritionist --title 营养师 --runtime codex --group <group_id>
cccc group start
```

The backend prepares the patient context and sends a JSON-required consultation task with:

```powershell
cccc send --group glucose-care --by backend --to metabolic_specialist,pharmacist,nutritionist --priority attention --reply-required "<payload>"
```

If the daemon or actor runtime is unavailable, the API returns a local safety fallback and marks the consultation status as `fallback`.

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
