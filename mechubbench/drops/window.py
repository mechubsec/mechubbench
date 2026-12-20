"""Quiet window and shared-box busy check for unattended drop runs."""

from __future__ import annotations

import subprocess
import time
from datetime import datetime
from datetime import time as clock_time

import httpx

QUIET_START = clock_time(1, 0)
QUIET_END = clock_time(4, 0)
LAUNCH_CUTOFF = clock_time(0, 30)
LLAMA_SWAP_URL = "http://127.0.0.1:8081/running"
OLLAMA_URL = "http://127.0.0.1:11434/api/ps"


def in_quiet_window(now: datetime) -> bool:
    """True from 01:00 up to (not including) 04:00 local; nothing may run."""
    return QUIET_START <= now.time() < QUIET_END


def may_launch_cell(now: datetime) -> bool:
    """False from 00:30 up to 04:00, so no new cell starts near the window."""
    return not (LAUNCH_CUTOFF <= now.time() < QUIET_END)


def _loaded(http, url: str, key: str) -> list:
    """Loaded-model list from an endpoint; unreachable counts as idle."""
    try:
        return http.get(url, timeout=5).json().get(key) or []
    except (httpx.HTTPError, OSError, ValueError):
        return []


def busy_reasons(run=subprocess.run, http=httpx) -> list[str]:
    """Reasons the box is busy: active labbot@* units, loaded models.

    A failing or missing ``systemctl`` counts as busy (fail closed).
    """
    reasons = []
    try:
        units = run(
            ["systemctl", "--user", "list-units", "labbot@*"]
            + ["--state=active", "--no-legend"],
            capture_output=True, text=True, check=False,
        )  # fmt: skip
    except (OSError, subprocess.SubprocessError) as exc:
        return [f"systemctl unavailable: {exc}"]  # fail closed: cannot see labbot
    if units.returncode != 0:
        return [f"systemctl list-units failed (exit {units.returncode})"]
    for line in (units.stdout or "").splitlines():
        if line.strip():
            reasons.append(f"unit active: {line.split()[0]}")
    for model in _loaded(http, LLAMA_SWAP_URL, "running"):
        reasons.append(f"llama-swap loaded: {model}")
    for model in _loaded(http, OLLAMA_URL, "models"):
        reasons.append(f"ollama loaded: {model}")
    return reasons


def wait_until_idle(
    deadline: datetime,
    poll_s: int = 300,
    busy=busy_reasons,
    now=datetime.now,
    sleep=time.sleep,
) -> bool:
    """Poll until nothing is busy (True) or the deadline passes (False)."""
    while True:
        if not busy():
            return True
        if now() >= deadline:
            return False
        sleep(poll_s)
