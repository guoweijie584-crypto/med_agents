from fastapi.testclient import TestClient

from app.main import app


def test_health_and_consultation_flow() -> None:
    client = TestClient(app)

    patients = client.get("/patients")
    assert patients.status_code == 200
    patient_list = patients.json()
    assert patient_list

    patient_uuid = patient_list[0]["patient_uuid"]
    detail = client.get(f"/patients/{patient_uuid}")
    assert detail.status_code == 200
    assert detail.json()["summary"]["patient_uuid"] == patient_uuid

    consultation = client.post("/consultations", json={"patient_uuid": patient_uuid})
    assert consultation.status_code == 200
    result = consultation.json()["result"]
    assert len(result["agent_opinions"]) == 4
    assert result["attending_summary"]["references"] == [
        "metabolic_specialist",
        "pharmacist",
        "nutritionist",
    ]


def test_cors_allows_loopback_frontend_origin() -> None:
    client = TestClient(app)

    response = client.get("/patients", headers={"Origin": "http://127.0.0.1:3000"})

    assert response.headers["access-control-allow-origin"] == "http://127.0.0.1:3000"
