from datetime import datetime, timedelta

import pytest

from mechubbench.drops.window import (
    busy_reasons,
    in_quiet_window,
    may_launch_cell,
    wait_until_idle,
)


def at(hhmm):
    hour, minute = map(int, hhmm.split(":"))
    return datetime(2026, 12, 21, hour, minute)


@pytest.mark.parametrize(
    "hhmm,quiet,launch",
    [
        ("00:29", False, True),
        ("00:30", False, False),
        ("01:00", True, False),
        ("03:59", True, False),
        ("04:00", False, True),
        ("12:00", False, True),
    ],
)
def test_windows(hhmm, quiet, launch):
    assert in_quiet_window(at(hhmm)) is quiet
    assert may_launch_cell(at(hhmm)) is launch


class FakeRun:
    def __init__(self, stdout):
        self.stdout = stdout
        self.calls = []

    def __call__(self, cmd, **kwargs):
        self.calls.append(cmd)
        return type("Result", (), {"stdout": self.stdout, "returncode": 0})()


class FakeResponse:
    def __init__(self, payload):
        self.payload = payload

    def json(self):
        return self.payload

    def raise_for_status(self):
        pass


class FakeHttp:
    """Maps URL -> payload, or an exception to raise."""

    def __init__(self, payloads):
        self.payloads = payloads

    def get(self, url, **kwargs):
        payload = self.payloads[url]
        if isinstance(payload, Exception):
            raise payload
        return FakeResponse(payload)


LLAMA = "http://127.0.0.1:8081/running"
OLLAMA = "http://127.0.0.1:11434/api/ps"


def test_busy_reasons_lists_labbot_and_loaded_models():
    run = FakeRun("labbot@qwen.service loaded active running x\n")
    http = FakeHttp(
        {LLAMA: {"running": [{"model": "m1"}]}, OLLAMA: {"models": [{"name": "o1"}]}}
    )
    reasons = busy_reasons(run=run, http=http)
    assert len(reasons) == 3
    assert any("labbot@qwen.service" in reason for reason in reasons)
    assert any("llama-swap" in reason for reason in reasons)
    assert any("ollama" in reason.lower() for reason in reasons)


def test_busy_reasons_idle_and_unreachable_are_not_busy():
    refused = ConnectionError("refused")
    assert (
        busy_reasons(
            run=FakeRun(""),
            http=FakeHttp({LLAMA: {"running": []}, OLLAMA: {"models": []}}),
        )
        == []
    )
    assert (
        busy_reasons(
            run=FakeRun("\n"), http=FakeHttp({LLAMA: refused, OLLAMA: refused})
        )
        == []
    )


def test_wait_until_idle_returns_true_when_idle():
    assert wait_until_idle(
        at("02:00"), busy=lambda: [], now=lambda: at("00:00"), sleep=lambda s: None
    )


def test_wait_until_idle_gives_up_at_deadline():
    clock = {"now": at("00:00")}
    sleeps = []

    def fake_sleep(seconds):
        sleeps.append(seconds)
        clock["now"] += timedelta(seconds=seconds)

    result = wait_until_idle(
        at("00:20"),
        poll_s=300,
        busy=lambda: ["busy"],
        now=lambda: clock["now"],
        sleep=fake_sleep,
    )
    assert result is False
    assert sleeps == [300] * 4


def test_busy_reasons_fail_closed_when_systemctl_fails():
    idle = FakeHttp({LLAMA: {"running": []}, OLLAMA: {"models": []}})

    def failing(cmd, **kwargs):
        return type("Result", (), {"stdout": "", "returncode": 1})()

    def missing(cmd, **kwargs):
        raise FileNotFoundError("systemctl")

    assert busy_reasons(run=failing, http=idle) != []
    assert busy_reasons(run=missing, http=idle) != []


@pytest.mark.parametrize(
    "hhmm,launch",
    [("00:19", True), ("00:20", True), ("00:21", False), ("23:00", True),
     ("04:00", True), ("00:45", False)],
)  # fmt: skip
def test_no_launch_when_attempt_plus_margin_would_reach_0100(hhmm, launch):
    # hermes timeout_s 1800 + 10 min margin: the last launch is 00:20
    assert may_launch_cell(at(hhmm), attempt_timeout_s=1800) is launch


def test_unload_models_hits_llama_swap_unload():
    from mechubbench.drops.swap import unload_models

    calls = []

    class Http:
        def get(self, url, **kwargs):
            calls.append(url)
            return FakeResponse({})

    unload_models("http://127.0.0.1:8081", http=Http())
    assert calls == ["http://127.0.0.1:8081/unload"]
