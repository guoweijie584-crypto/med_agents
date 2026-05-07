from app.services.cccc_adapter import CCCCClient, CCCCCommandResult, CCCCConfig


class FakeRunner:
    def __init__(self, results: list[CCCCCommandResult]) -> None:
        self.results = results
        self.calls: list[list[str]] = []

    def __call__(self, args: list[str]) -> CCCCCommandResult:
        self.calls.append(args)
        if not self.results:
            return CCCCCommandResult(args=args, returncode=0, stdout="", stderr="")
        result = self.results.pop(0)
        return CCCCCommandResult(args=args, returncode=result.returncode, stdout=result.stdout, stderr=result.stderr)


def ok(stdout: str = "") -> CCCCCommandResult:
    return CCCCCommandResult(args=[], returncode=0, stdout=stdout, stderr="")


def test_bootstrap_group_creates_group_attaches_scope_and_adds_native_three_layer_agents() -> None:
    runner = FakeRunner(
        [
            ok("ccccd: running"),
            ok('{"ok": true, "result": {"group_id": "g_123", "title": "glucose-care"}}'),
            ok("attached\n"),
            ok("active\n"),
            ok("added orchestrator\n"),
            ok("added memory\n"),
            ok("added doctor\n"),
            ok("added attending\n"),
            ok("added metabolic\n"),
            ok("added pharmacist\n"),
            ok("added nutritionist\n"),
            ok("started\n"),
        ]
    )
    client = CCCCClient(CCCCConfig(group_id="glucose-care", runtime="codex"), runner=runner)

    report = client.bootstrap_group()

    assert report.available is True
    assert ["cccc", "group", "create", "--title", "glucose-care", "--topic", "Multi-agent glucose consultation"] in runner.calls
    assert ["cccc", "attach", "--group", "g_123", "."] in runner.calls
    assert any(call[:4] == ["cccc", "actor", "add", "consultation_coordinator"] for call in runner.calls)
    assert any(call[:4] == ["cccc", "actor", "add", "clinical_orchestrator_agent"] for call in runner.calls)
    assert any(call[:4] == ["cccc", "actor", "add", "memory_agent"] for call in runner.calls)
    assert any(call[:4] == ["cccc", "actor", "add", "doctor_agent"] for call in runner.calls)
    assert ["cccc", "actor", "add", "pharmacist", "--title", "药剂师", "--runtime", "codex", "--group", "g_123"] in runner.calls
    assert ["cccc", "group", "start"] in runner.calls


def test_resolve_group_id_from_groups_output_by_title() -> None:
    runner = FakeRunner(
        [
            ok(
                '{"ok": true, "result": {"groups": ['
                '{"group_id": "g_old", "title": "other"},'
                '{"group_id": "g_care", "title": "glucose-care"}'
                "]}}"
            )
        ]
    )
    client = CCCCClient(CCCCConfig(group_id="glucose-care"), runner=runner)

    assert client.resolve_group_id() == "g_care"
    assert runner.calls[0] == ["cccc", "groups"]


def test_send_consultation_uses_reply_required_and_all_non_attending_recipients() -> None:
    runner = FakeRunner([ok('{"ok": true, "result": {"event": {"id": "evt_123"}}}')])
    client = CCCCClient(CCCCConfig(group_id="g_care"), runner=runner)

    receipt = client.send_consultation("payload text")

    assert receipt.sent is True
    assert receipt.event_id == "evt_123"
    assert runner.calls[0] == [
        "cccc",
        "send",
        "--group",
        "g_care",
        "--by",
        "backend",
        "--to",
        "metabolic_specialist,pharmacist,nutritionist",
        "--priority",
        "attention",
        "--reply-required",
        "payload text",
    ]


def test_send_attending_summary_targets_attending_doctor() -> None:
    runner = FakeRunner([ok('{"ok": true, "result": {"event": {"id": "evt_attending"}}}')])
    client = CCCCClient(CCCCConfig(group_id="g_care"), runner=runner)

    receipt = client.send_attending_summary("summary payload")

    assert receipt.sent is True
    assert receipt.event_id == "evt_attending"
    assert runner.calls[0] == [
        "cccc",
        "send",
        "--group",
        "g_care",
        "--by",
        "backend",
        "--to",
        "attending_doctor",
        "--priority",
        "attention",
        "--reply-required",
        "summary payload",
    ]


def test_send_message_with_reply_to_uses_cccc_reply_command() -> None:
    runner = FakeRunner([ok('{"ok": true, "result": {"event": {"id": "evt_native"}}}')])
    client = CCCCClient(CCCCConfig(group_id="g_care"), runner=runner)

    receipt = client.send_message(
        "native payload",
        by="consultation_coordinator",
        to="patient",
        priority="attention",
        reply_required=True,
        reply_to="evt_patient",
    )

    assert receipt.sent is True
    assert receipt.event_id == "evt_native"
    assert runner.calls[0] == [
        "cccc",
        "reply",
        "--group",
        "g_care",
        "--by",
        "consultation_coordinator",
        "--priority",
        "attention",
        "--reply-required",
        "evt_patient",
        "native payload",
    ]


def test_tail_group_returns_recent_ledger_text() -> None:
    runner = FakeRunner([ok("[pharmacist] {\"safety_checked\": true}")])
    client = CCCCClient(CCCCConfig(group_id="g_care"), runner=runner)

    text = client.tail_group(lines=20)

    assert '"safety_checked": true' in text
    assert runner.calls[0] == ["cccc", "tail", "--group", "g_care", "-n", "20"]
