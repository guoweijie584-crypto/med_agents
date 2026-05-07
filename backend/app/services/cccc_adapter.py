from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass
import json
from typing import Callable


@dataclass(frozen=True)
class CCCCStatus:
    available: bool
    detail: str


@dataclass(frozen=True)
class CCCCConfig:
    group_id: str = "glucose-care"
    runtime: str = "codex"
    scope: str = "."


@dataclass(frozen=True)
class CCCCCommandResult:
    args: list[str]
    returncode: int
    stdout: str
    stderr: str


@dataclass(frozen=True)
class CCCCOperationReport:
    available: bool
    commands: list[CCCCCommandResult]
    detail: str


@dataclass(frozen=True)
class CCCCSendReceipt:
    sent: bool
    event_id: str | None
    detail: str


Runner = Callable[[list[str]], CCCCCommandResult]


ACTOR_TITLES = {
    "consultation_coordinator": "Consultation Coordinator",
    "clinical_orchestrator_agent": "Clinical Orchestrator Agent",
    "memory_agent": "Memory Agent",
    "doctor_agent": "Doctor Agent",
    "attending_doctor": "主治医生",
    "metabolic_specialist": "代谢病医生",
    "pharmacist": "药剂师",
    "nutritionist": "营养师",
}


def default_runner(args: list[str]) -> CCCCCommandResult:
    try:
        completed = subprocess.run(args, check=False, capture_output=True, text=True, timeout=30)
    except (FileNotFoundError, subprocess.TimeoutExpired) as exc:
        return CCCCCommandResult(args=args, returncode=127, stdout="", stderr=str(exc))
    return CCCCCommandResult(
        args=args,
        returncode=completed.returncode,
        stdout=completed.stdout,
        stderr=completed.stderr,
    )


class CCCCClient:
    def __init__(self, config: CCCCConfig | None = None, runner: Runner = default_runner) -> None:
        self.config = config or CCCCConfig()
        self.runner = runner

    def check_daemon_status(self) -> CCCCStatus:
        result = self.runner(["cccc", "daemon", "status"])
        detail = (result.stdout or result.stderr).strip()
        return CCCCStatus(available=result.returncode == 0, detail=detail)

    def resolve_group_id(self) -> str | None:
        if self.config.group_id.startswith("g_"):
            return self.config.group_id
        result = self.runner(["cccc", "groups"])
        if result.returncode != 0:
            return None
        try:
            payload = json.loads(result.stdout)
        except json.JSONDecodeError:
            return None
        for group in payload.get("result", {}).get("groups", []):
            if group.get("title") == self.config.group_id:
                return group.get("group_id")
        return None

    def bootstrap_group(self) -> CCCCOperationReport:
        commands: list[CCCCCommandResult] = []
        status = self.check_daemon_status()
        commands.append(CCCCCommandResult(["cccc", "daemon", "status"], 0 if status.available else 1, status.detail, ""))
        if not status.available:
            return CCCCOperationReport(False, commands, status.detail)

        created = self.runner(["cccc", "group", "create", "--title", self.config.group_id, "--topic", "Multi-agent glucose consultation"])
        commands.append(created)
        group_id = _extract_group_id(created.stdout) or self.resolve_group_id() or self.config.group_id

        bootstrap_commands = [
            ["cccc", "attach", "--group", group_id, self.config.scope],
            ["cccc", "group", "use", group_id],
        ]
        for actor_id in ACTOR_TITLES:
            bootstrap_commands.append(
                [
                    "cccc",
                    "actor",
                    "add",
                    actor_id,
                    "--title",
                    ACTOR_TITLES[actor_id],
                    "--runtime",
                    self.config.runtime,
                    "--group",
                    group_id,
                ]
            )
        bootstrap_commands.append(["cccc", "group", "start"])

        for command in bootstrap_commands:
            result = self.runner(command)
            commands.append(result)
            if result.returncode != 0 and "already" not in (result.stdout + result.stderr).lower():
                return CCCCOperationReport(False, commands, (result.stdout or result.stderr).strip())
        return CCCCOperationReport(True, commands, "CCCC group bootstrapped")

    def send_consultation(self, text: str) -> CCCCSendReceipt:
        return self.send_message(
            text,
            by="backend",
            to="metabolic_specialist,pharmacist,nutritionist",
            priority="attention",
            reply_required=True,
        )

    def send_attending_summary(self, text: str) -> CCCCSendReceipt:
        return self.send_message(
            text,
            by="backend",
            to="attending_doctor",
            priority="attention",
            reply_required=True,
        )

    def send_message(
        self,
        text: str,
        *,
        by: str,
        to: str,
        priority: str = "normal",
        reply_required: bool = False,
        reply_to: str | None = None,
    ) -> CCCCSendReceipt:
        group_id = self.resolve_group_id() or self.config.group_id
        if reply_to:
            args = ["cccc", "reply", "--group", group_id, "--by", by]
            if to != "patient":
                args.extend(["--to", to])
            args.extend(["--priority", priority])
        else:
            args = ["cccc", "send", "--group", group_id, "--by", by, "--to", to, "--priority", priority]
        if reply_required:
            args.append("--reply-required")
        if reply_to:
            args.append(reply_to)
        args.append(text)
        result = self.runner(args)
        detail = (result.stdout or result.stderr).strip()
        return CCCCSendReceipt(sent=result.returncode == 0, event_id=_extract_event_id(detail), detail=detail)

    def tail_group(self, lines: int = 80) -> str:
        group_id = self.resolve_group_id() or self.config.group_id
        result = self.runner(["cccc", "tail", "--group", group_id, "-n", str(lines)])
        return (result.stdout or result.stderr).strip()


def check_daemon_status() -> CCCCStatus:
    return CCCCClient().check_daemon_status()


def _extract_event_id(text: str) -> str | None:
    try:
        payload = json.loads(text)
        event_id = payload.get("result", {}).get("event", {}).get("id")
        if isinstance(event_id, str):
            return event_id
    except json.JSONDecodeError:
        pass
    match = re.search(r"(?:event_id|event|id)\s*[:=]\s*([A-Za-z0-9_.:-]+)", text)
    return match.group(1) if match else None


def _extract_group_id(text: str) -> str | None:
    try:
        payload = json.loads(text)
        group_id = payload.get("result", {}).get("group_id")
        if isinstance(group_id, str):
            return group_id
    except json.JSONDecodeError:
        pass
    match = re.search(r"group_id\s*[:=]\s*([A-Za-z0-9_.:-]+)", text)
    return match.group(1) if match else None
