from app.main import app, get_patients
from app.models import ConsultationRequest
from app.services.consultations import synthesize_mock_consultation


patients = get_patients()
assert app.title == "Glucose Multi-Agent Consultation API"
assert patients, "No patient samples loaded"
result = synthesize_mock_consultation(patients[0])
assert ConsultationRequest(patient_uuid=patients[0].patient_uuid)
assert len(result.agent_opinions) == 4
print(
    {
        "patients": len(patients),
        "first_patient": patients[0].patient_uuid,
        "opinions": len(result.agent_opinions),
        "status": result.status,
    }
)
