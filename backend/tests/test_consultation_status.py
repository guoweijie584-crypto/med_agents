from fastapi.testclient import TestClient

from app.main import app


def test_create_consultation_exposes_fallback_status_when_daemon_unavailable(monkeypatch) -> None:
    class DownClient:
        def check_daemon_status(self):
            from app.services.cccc_adapter import CCCCStatus

            return CCCCStatus(available=False, detail="ccccd: not running")

    monkeypatch.setattr("app.main.get_cccc_client", lambda: DownClient())
    client = TestClient(app)
    patient_uuid = client.get("/patients").json()[0]["patient_uuid"]

    created = client.post("/consultations", json={"patient_uuid": patient_uuid}).json()
    consultation_id = created["result"]["consultation_id"]
    status = client.get(f"/consultations/{consultation_id}").json()

    assert created["result"]["status"] == "daemon_unavailable"
    assert status["status"] == "fallback"
    assert status["audit"]["cccc_warning"] == "CCCC daemon unavailable; returned local structured synthesis."


def test_create_consultation_records_sent_status_when_daemon_is_available(monkeypatch) -> None:
    class UpClient:
        def check_daemon_status(self):
            from app.services.cccc_adapter import CCCCStatus

            return CCCCStatus(available=True, detail="ccccd: running")

        def send_consultation(self, text):
            from app.services.cccc_adapter import CCCCSendReceipt

            return CCCCSendReceipt(sent=True, event_id="evt_777", detail="sent")

        def tail_group(self, lines=80):
            return "[pharmacist] {\"safety_checked\": true}"

    monkeypatch.setattr("app.main.get_cccc_client", lambda: UpClient())
    client = TestClient(app)
    patient_uuid = client.get("/patients").json()[0]["patient_uuid"]

    created = client.post("/consultations", json={"patient_uuid": patient_uuid}).json()
    consultation_id = created["result"]["consultation_id"]
    status = client.get(f"/consultations/{consultation_id}").json()

    assert created["result"]["status"] == "sent_to_cccc"
    assert status["status"] == "waiting"
    assert status["audit"]["cccc_event_id"] == "evt_777"
    assert '"safety_checked": true' in status["ledger_tail"]
