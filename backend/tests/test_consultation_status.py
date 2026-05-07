import json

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
        tail_lines: int | None = None

        def check_daemon_status(self):
            from app.services.cccc_adapter import CCCCStatus

            return CCCCStatus(available=True, detail="ccccd: running")

        def send_consultation(self, text):
            from app.services.cccc_adapter import CCCCSendReceipt

            return CCCCSendReceipt(sent=True, event_id="evt_777", detail="sent")

        def tail_group(self, lines=80):
            self.tail_lines = lines
            return "[pharmacist] {\"safety_checked\": true}"

    cccc_client = UpClient()
    monkeypatch.setattr("app.main.get_cccc_client", lambda: cccc_client)
    client = TestClient(app)
    patient_uuid = client.get("/patients").json()[0]["patient_uuid"]

    created = client.post("/consultations", json={"patient_uuid": patient_uuid}).json()
    consultation_id = created["result"]["consultation_id"]
    first_status = client.get(f"/consultations/{consultation_id}").json()
    assert first_status["status"] == "waiting"

    status = client.get(f"/consultations/{consultation_id}").json()

    assert created["result"]["status"] == "sent_to_cccc"
    assert status["status"] == "waiting"
    assert status["audit"]["cccc_event_id"] == "evt_777"
    assert '"safety_checked": true' in status["ledger_tail"]
    assert cccc_client.tail_lines == 200


def test_consultation_status_completes_from_live_cccc_replies(monkeypatch) -> None:
    live_tail = json.dumps(
        {
            "ok": True,
            "result": {
                "messages": [
                    {
                        "kind": "chat.message",
                        "by": "metabolic_specialist",
                        "data": {
                            "text": json.dumps(
                                {
                                    "agent_key": "metabolic_specialist",
                                    "conclusion": "血糖稳定，暂不需要强化降糖。",
                                    "evidence": ["近12次血糖多数达标"],
                                    "risks": ["仍需关注餐后波动"],
                                    "next_steps": ["继续现有方案"],
                                    "confidence": 0.88,
                                    "safety_checked": True,
                                },
                                ensure_ascii=False,
                            ),
                            "reply_to": "evt_777",
                        },
                    },
                    {
                        "kind": "chat.message",
                        "by": "attending_doctor",
                        "data": {
                            "text": json.dumps(
                                {
                                    "agent_key": "attending_doctor",
                                    "conclusion": "主治医生已整合三方意见，维持当前方案并补齐随访检查。",
                                    "evidence": ["引用代谢病医生、药剂师、营养师意见"],
                                    "risks": ["若出现水肿、气促或血糖明显异常需线下复核"],
                                    "next_steps": ["维持监测", "补查HbA1c和肝肾功能"],
                                    "confidence": 0.9,
                                    "safety_checked": True,
                                },
                                ensure_ascii=False,
                            ),
                            "reply_to": "evt_attending",
                        },
                    },
                    {
                        "kind": "chat.message",
                        "by": "pharmacist",
                        "data": {
                            "text": json.dumps(
                                {
                                    "agent_key": "pharmacist",
                                    "conclusion": "维持吡格列酮30mg qd",
                                    "evidence": ["当前单药且依从性好"],
                                    "risks": ["需要监测水肿和体重变化"],
                                    "next_steps": ["继续现有剂量"],
                                    "confidence": 0.93,
                                    "safety_checked": True,
                                },
                                ensure_ascii=False,
                            ),
                            "reply_to": "evt_777",
                        },
                    },
                    {
                        "kind": "chat.message",
                        "by": "nutritionist",
                        "data": {
                            "text": json.dumps(
                                {
                                    "agent_key": "nutritionist",
                                    "conclusion": "餐盘法优化主食结构。",
                                    "evidence": ["饮食中有大饼、包子和米饭"],
                                    "risks": ["精制主食偏多"],
                                    "next_steps": ["减少精制主食"],
                                    "confidence": 0.86,
                                    "safety_checked": True,
                                },
                                ensure_ascii=False,
                            ),
                            "reply_to": "evt_777",
                        },
                    },
                    {
                        "kind": "chat.message",
                        "by": "pharmacist",
                        "data": {
                            "text": json.dumps(
                                {
                                    "agent_key": "pharmacist",
                                    "conclusion": "旧事件回复，不应影响当前会诊。",
                                    "safety_checked": True,
                                },
                                ensure_ascii=False,
                            ),
                            "reply_to": "evt_old",
                        },
                    },
                ]
            },
        },
        ensure_ascii=False,
    )

    class UpClient:
        attending_payload: str | None = None

        def check_daemon_status(self):
            from app.services.cccc_adapter import CCCCStatus

            return CCCCStatus(available=True, detail="ccccd: running")

        def send_consultation(self, text):
            from app.services.cccc_adapter import CCCCSendReceipt

            return CCCCSendReceipt(sent=True, event_id="evt_777", detail="sent")

        def tail_group(self, lines=80):
            return live_tail

        def send_attending_summary(self, text):
            self.attending_payload = text
            from app.services.cccc_adapter import CCCCSendReceipt

            return CCCCSendReceipt(sent=True, event_id="evt_attending", detail="sent attending")

    cccc_client = UpClient()
    monkeypatch.setattr("app.main.get_cccc_client", lambda: cccc_client)
    client = TestClient(app)
    patient_uuid = client.get("/patients").json()[0]["patient_uuid"]

    created = client.post("/consultations", json={"patient_uuid": patient_uuid}).json()
    consultation_id = created["result"]["consultation_id"]
    first_status = client.get(f"/consultations/{consultation_id}").json()
    assert first_status["status"] == "waiting"
    assert first_status["audit"]["cccc_attending_event_id"] == "evt_attending"

    status = client.get(f"/consultations/{consultation_id}").json()

    assert created["result"]["status"] == "sent_to_cccc"
    assert status["status"] == "completed"
    assert status["result"]["status"] == "completed"
    assert [opinion["agent_key"] for opinion in status["result"]["agent_opinions"]] == [
        "metabolic_specialist",
        "pharmacist",
        "nutritionist",
        "attending_doctor",
    ]
    assert status["audit"]["consultation_status"] == "completed"
    assert status["audit"]["live_reply_count"] == 4
    assert cccc_client.attending_payload is not None


def test_consultation_status_waits_for_attending_reply_after_peer_replies(monkeypatch) -> None:
    peer_tail = json.dumps(
        {
            "ok": True,
            "result": {
                "messages": [
                    {
                        "kind": "chat.message",
                        "by": "metabolic_specialist",
                        "data": {
                            "text": json.dumps({"agent_key": "metabolic_specialist", "conclusion": "stable", "safety_checked": True}),
                            "reply_to": "evt_777",
                        },
                    },
                    {
                        "kind": "chat.message",
                        "by": "pharmacist",
                        "data": {
                            "text": json.dumps({"agent_key": "pharmacist", "conclusion": "safe", "safety_checked": True}),
                            "reply_to": "evt_777",
                        },
                    },
                    {
                        "kind": "chat.message",
                        "by": "nutritionist",
                        "data": {
                            "text": json.dumps({"agent_key": "nutritionist", "conclusion": "diet", "safety_checked": True}),
                            "reply_to": "evt_777",
                        },
                    },
                ]
            },
        }
    )

    class UpClient:
        attending_payload: str | None = None

        def check_daemon_status(self):
            from app.services.cccc_adapter import CCCCStatus

            return CCCCStatus(available=True, detail="ccccd: running")

        def send_consultation(self, text):
            from app.services.cccc_adapter import CCCCSendReceipt

            return CCCCSendReceipt(sent=True, event_id="evt_777", detail="sent")

        def send_attending_summary(self, text):
            self.attending_payload = text
            from app.services.cccc_adapter import CCCCSendReceipt

            return CCCCSendReceipt(sent=True, event_id="evt_attending", detail="sent attending")

        def tail_group(self, lines=80):
            return peer_tail

    cccc_client = UpClient()
    monkeypatch.setattr("app.main.get_cccc_client", lambda: cccc_client)
    client = TestClient(app)
    patient_uuid = client.get("/patients").json()[0]["patient_uuid"]

    created = client.post("/consultations", json={"patient_uuid": patient_uuid}).json()
    consultation_id = created["result"]["consultation_id"]
    status = client.get(f"/consultations/{consultation_id}").json()

    assert status["status"] == "waiting"
    assert status["result"]["status"] == "sent_to_cccc"
    assert status["audit"]["consultation_status"] == "waiting"
    assert status["audit"]["attending_status"] == "waiting"
    assert status["audit"]["cccc_attending_event_id"] == "evt_attending"
    assert status["audit"]["live_reply_count"] == 3
    assert cccc_client.attending_payload is not None
