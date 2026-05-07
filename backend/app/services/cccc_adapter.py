from __future__ import annotations

import subprocess
from dataclasses import dataclass


@dataclass(frozen=True)
class CCCCStatus:
    available: bool
    detail: str


def check_daemon_status() -> CCCCStatus:
    try:
        completed = subprocess.run(
            ["cccc", "daemon", "status"],
            check=False,
            capture_output=True,
            text=True,
            timeout=8,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired) as exc:
        return CCCCStatus(available=False, detail=str(exc))
    return CCCCStatus(available=completed.returncode == 0, detail=(completed.stdout or completed.stderr).strip())
