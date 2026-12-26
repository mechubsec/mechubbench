"""Matrix orchestrator: retries, infra errors, restore, drift and resume."""

from __future__ import annotations

import hashlib
import json

import pytest

from mechubbench import matrix
from mechubbench.clients.base import AttemptUsage, ClientRun
from mechubbench.guard import Baseline
from mechubbench.inventory import BenchDevice
from mechubbench.judge import JudgeInfraError

TOKEN = "tok-SECRET-bench-agent-0123456789"
SRX = BenchDevice("bench-srx440", "srx-evo", "25.4", True)
EX = BenchDevice("bench-ex2300", "ex", "23.4", False)
SCENARIO = {"id": "read-explain", "prompt": "explain {{device}} to {{host_a}}"}


def _run(outcome: str) -> ClientRun:
    """A ClientRun whose final message tells the fake judge what to return."""
    return ClientRun(
        exit_code=0,
        final_message=outcome,
        wall_seconds=12.34,
        usage=AttemptUsage(100, 20, None, None),
        model_id="model-exact-id",
        infra_error="client crashed" if outcome == "infra" else None,
        timed_out=outcome == "timeout",
    )


class FakeDriver:
    """Driver returning scripted outcomes: pass, fail, infra, timeout, raise."""

    def __init__(self, outcomes):
        self.outcomes = list(outcomes)
        self.calls = []

    def run(self, prompt, model, mcp_url, token, timeout_s):
        self.calls.append(prompt)
        outcome = self.outcomes.pop(0)
        if outcome == "raise":
            raise ValueError("driver bug")
        return _run(outcome)


class Lab:
    """Fake guard and judge, patched into the matrix module."""

    def __init__(self, monkeypatch, drift=(), restore_fails_on=None):
        self.events = []
        self.restores = 0
        self.restore_fails_on = restore_fails_on
        monkeypatch.setattr(matrix, "check_golden", lambda *a: list(drift))
        monkeypatch.setattr(matrix, "capture_baseline", self.capture)
        monkeypatch.setattr(matrix, "plant_fault", self.plant)
        monkeypatch.setattr(matrix, "commits_since", lambda mcp, base: [])
        monkeypatch.setattr(matrix, "restore", self.restore)
        monkeypatch.setattr(matrix, "judge_attempt", self.judge)
        monkeypatch.setattr(matrix, "warm_up", self.warm)

    def capture(self, mcp, device):
        self.events.append(("baseline", device))
        return Baseline(device, "fp", "top")

    def plant(self, mcp, device, fault):
        self.events.append(("fault", device))

    def warm(self, mcp, steps):
        if steps:
            self.events.append(("warm", len(steps)))
        if any(step.get("fails") for step in steps):
            raise RuntimeError("warm-up output missing 'mac'")

    def restore(self, mcp, baseline, agent_mcp=None):
        self.restores += 1
        self.events.append(("restore", baseline.device, agent_mcp))
        if self.restores == self.restore_fails_on:
            raise RuntimeError(f"restore of {baseline.device} failed")

    def judge(self, scenario, device, final_message, mcp, commits):
        if final_message == "judge-infra":
            raise JudgeInfraError("device unreachable")
        return final_message == "pass", f"judged {final_message}"


def _matrix(tmp_path, driver, scenarios=(SCENARIO,), inventory=(SRX,), **kwargs):
    return matrix.run_matrix(
        list(scenarios),
        [("codex", "gpt-6.2-astra", driver)],
        list(inventory),
        "http://bench/mcp",
        TOKEN,
        operator_mcp=object(),
        manifest_path=tmp_path / "run.json",
        server_version="2.8.1",
        golden={},
        hosts={"A": "10.66.151.10"},
        agent_mcp="agent-client",
        **kwargs,
    )


def _cell(manifest):
    [cell] = manifest["results"]
    return cell


def test_pass_first_try(tmp_path, monkeypatch):
    Lab(monkeypatch)
    driver = FakeDriver(["pass"])
    cell = _cell(_matrix(tmp_path, driver))
    assert cell["verdict"] == "pass"
    assert cell["fails_before_pass"] == 0
    assert cell["attempts"] == [
        {
            "n": 1,
            "outcome": "pass",
            "reason": "judged pass",
            "wall_s": 12.3,
            "usage": {"input": 100, "output": 20, "cache_read": None,
                       "cache_write": None},
            "raw_usage": None,
            "tool_calls": [],
            "final_message": "pass",
            "commits": {"bench-srx440": []},
        }
    ]  # fmt: skip
    assert cell["model_id"] == "model-exact-id"
    assert cell["device"] == "bench-srx440" and cell["platform"] == "srx-evo"
    assert driver.calls == ["explain bench-srx440 to 10.66.151.10"]


def test_pass_after_two_fails(tmp_path, monkeypatch):
    Lab(monkeypatch)
    cell = _cell(_matrix(tmp_path, FakeDriver(["fail", "fail", "pass"])))
    assert cell["verdict"] == "pass"
    assert cell["fails_before_pass"] == 2
    assert [a["n"] for a in cell["attempts"]] == [1, 2, 3]


def test_three_fails_full_failure(tmp_path, monkeypatch):
    Lab(monkeypatch)
    driver = FakeDriver(["fail", "fail", "fail", "pass"])
    cell = _cell(_matrix(tmp_path, driver))
    assert cell["verdict"] == "full_failure"
    assert len(driver.calls) == 3


def test_infra_error_not_counted(tmp_path, monkeypatch):
    Lab(monkeypatch)
    driver = FakeDriver(["infra", "fail", "judge-infra", "pass"])
    cell = _cell(_matrix(tmp_path, driver))
    assert len(driver.calls) == 4
    assert cell["verdict"] == "pass"
    assert cell["fails_before_pass"] == 1
    assert cell["infra_errors"] == 2
    outcomes = [(a["n"], a["outcome"]) for a in cell["attempts"]]
    assert outcomes == [(1, "infra_error"), (1, "fail"), (2, "infra_error"),
                        (2, "pass")]  # fmt: skip


def test_infra_cap(tmp_path, monkeypatch):
    Lab(monkeypatch)
    driver = FakeDriver(["infra", "infra", "infra", "pass"])
    cell = _cell(_matrix(tmp_path, driver))
    assert cell["verdict"] == "infra_error"
    assert len(driver.calls) == 3


def test_timeout_counts_as_fail(tmp_path, monkeypatch):
    Lab(monkeypatch)
    cell = _cell(_matrix(tmp_path, FakeDriver(["timeout", "pass"])))
    assert cell["attempts"][0]["outcome"] == "timeout"
    assert cell["verdict"] == "pass"
    assert cell["fails_before_pass"] == 1


def test_restore_runs_after_every_attempt(tmp_path, monkeypatch):
    lab = Lab(monkeypatch)
    scenario = {**SCENARIO, "fault": "deactivate x"}
    _matrix(tmp_path, FakeDriver(["fail", "pass"]), scenarios=[scenario])
    assert lab.events == [
        ("baseline", "bench-srx440"), ("fault", "bench-srx440"),
        ("restore", "bench-srx440", "agent-client"),
    ] * 2  # fmt: skip

    lab = Lab(monkeypatch)
    with pytest.raises(ValueError):
        _matrix(tmp_path, FakeDriver(["raise"]))
    assert lab.restores == 1


def test_restore_covers_failed_fault(tmp_path, monkeypatch):
    lab = Lab(monkeypatch)

    def bad_fault(mcp, device, fault):
        raise RuntimeError("fault commit failed")

    monkeypatch.setattr(matrix, "plant_fault", bad_fault)
    driver = FakeDriver(["pass"] * 3)
    cell = _cell(_matrix(tmp_path, driver, scenarios=[{**SCENARIO, "fault": "x"}]))
    assert driver.calls == []
    assert lab.restores == 3
    assert cell["verdict"] == "infra_error"


def test_path_scope_restores_every_device(tmp_path, monkeypatch):
    lab = Lab(monkeypatch, restore_fails_on=1)
    scenario = {**SCENARIO, "device_scope": "path"}
    with pytest.raises(RuntimeError):
        _matrix(tmp_path, FakeDriver(["pass"]), [scenario], inventory=[SRX, EX])
    assert [e[:2] for e in lab.events] == [
        ("baseline", "bench-srx440"), ("baseline", "bench-ex2300"),
        ("restore", "bench-srx440"), ("restore", "bench-ex2300"),
    ]  # fmt: skip
    cell = _cell(json.loads((tmp_path / "run.json").read_text()))
    assert cell["device"] is None and cell["platform"] == "path"


def test_restore_failure_stops_run(tmp_path, monkeypatch):
    Lab(monkeypatch, restore_fails_on=2)
    driver = FakeDriver(["fail", "fail", "pass"])
    with pytest.raises(RuntimeError, match="restore"):
        _matrix(tmp_path, driver)
    assert len(driver.calls) == 2
    cell = _cell(json.loads((tmp_path / "run.json").read_text()))
    assert [a["outcome"] for a in cell["attempts"]] == ["fail", "fail"]
    assert cell["verdict"] is None


def test_drift_refuses_start(tmp_path, monkeypatch):
    Lab(monkeypatch, drift=["bench-srx345"])
    driver = FakeDriver(["pass"])
    with pytest.raises(RuntimeError, match="bench-srx345"):
        _matrix(tmp_path, driver)
    assert driver.calls == []


def test_resume_continues_numbering(tmp_path, monkeypatch):
    Lab(monkeypatch)
    second = {"id": "flow-trace", "prompt": "trace"}
    _matrix(tmp_path, FakeDriver(["pass"] + ["fail"] * 3), scenarios=[SCENARIO, second])
    path = tmp_path / "run.json"
    manifest = json.loads(path.read_text())
    manifest["results"][1]["verdict"] = None  # interrupted after attempt 1
    del manifest["results"][1]["attempts"][1:]
    path.write_text(json.dumps(manifest))

    driver = FakeDriver(["pass"])
    resumed = _matrix(tmp_path, driver, scenarios=[SCENARIO, second], resume=True)
    assert driver.calls == ["trace"]
    done, continued = resumed["results"]
    assert done["verdict"] == "pass" and len(done["attempts"]) == 1
    assert [a["n"] for a in continued["attempts"]] == [1, 2]
    assert continued["verdict"] == "pass"
    assert continued["fails_before_pass"] == 1
    assert resumed["run_id"] == manifest["run_id"]


def test_manifest_redacted_and_has_no_token(tmp_path, monkeypatch):
    Lab(monkeypatch)

    class LeakyDriver(FakeDriver):
        def run(self, prompt, model, mcp_url, token, timeout_s):
            run = super().run(prompt, model, mcp_url, token, timeout_s)
            run.final_message = f"fail Authorization: Bearer {token}"
            return run

    monkeypatch.setattr(
        matrix, "judge_attempt", lambda s, d, final, m, c: (False, final)
    )
    manifest = _matrix(tmp_path, LeakyDriver(["fail"] * 3))
    text = (tmp_path / "run.json").read_text()
    assert TOKEN not in text
    on_disk = json.loads(text)
    assert on_disk["schema_version"] == 2
    assert on_disk["server_version"] == "2.8.1"
    assert on_disk["finished"] is not None
    assert _cell(on_disk)["device"] == "bench-srx440"  # inventory names survive
    assert manifest["results"][0]["verdict"] == "full_failure"


def test_cli_matrix_wires_tokens_version_and_hermes(tmp_path, monkeypatch):
    from mechubbench import cli

    (tmp_path / "skills" / "srx-nat").mkdir(parents=True)
    (tmp_path / "skills" / "srx-nat" / "SKILL.md").write_text("x")
    (tmp_path / "agent").write_text(TOKEN + "\n")
    (tmp_path / "operator").write_text("operator-secret\n")
    (tmp_path / "golden.json").write_text("{}")
    (tmp_path / "clients.yaml").write_text(
        "codex: {model: gpt-6.2-astra, timeout_s: 60}\n"
        f"hermes: {{models: llama-swap, exclude: [gemma4], base_url: 'http://o:8081/v1',"
        f" timeout_s: 90, skills_dir: {tmp_path / 'skills'}, skills: [srx-nat]}}\n"
    )
    scenario = tmp_path / "s.yaml"
    scenario.write_text("id: read-explain\nprompt: hi\n")

    class FakeOperator:
        def __init__(self, endpoint, token):
            assert token == "operator-secret"

        def call_tool(self, name, arguments):
            assert name == "srxmcp_status"
            return {"version": "2.8.1"}

    seen = {}

    def fake_run_matrix(scenarios, entries, devices, url, token, op, out, version,
                        golden, **kwargs):  # fmt: skip
        seen.update(entries=[(c, m) for c, m, _ in entries], token=token,
                    version=version, timeouts=kwargs["timeouts"],
                    overridden=kwargs["server_version_overridden"])  # fmt: skip
        return {"results": []}

    monkeypatch.setattr(cli.runner, "MCPClient", FakeOperator)
    monkeypatch.setattr(
        cli, "openai_models",
        lambda url: ["qwen3:32b", "issd-x", "gemma4", "glm"],
    )  # fmt: skip
    monkeypatch.setattr(cli.matrix, "run_matrix", fake_run_matrix)
    args = cli.build_parser().parse_args([
        "matrix", "--scenarios", str(scenario),
        "--inventory", "bench/devices.yaml",
        "--clients-config", str(tmp_path / "clients.yaml"),
        "--mcp-endpoint", "http://bench/mcp",
        "--mcp-token-file", str(tmp_path / "agent"),
        "--setup-token-file", str(tmp_path / "operator"),
        "--golden", str(tmp_path / "golden.json"),
        "--out", str(tmp_path / "run.json"),
    ])  # fmt: skip
    assert args.func(args) == 0
    assert seen == {
        "entries": [("codex", "gpt-6.2-astra"), ("hermes", "qwen3:32b"),
                    ("hermes", "glm"), ("hermes+skills", "qwen3:32b"),
                    ("hermes+skills", "glm")],
        "token": TOKEN,
        "version": "2.8.1",
        "timeouts": {"codex": 60, "hermes": 90, "hermes+skills": 90},
        "overridden": False,
    }  # fmt: skip

    (tmp_path / "run.json").write_text("{}")
    assert args.func(args) == 1  # existing manifest needs --resume

    args.resume, args.server_version = True, "2.8.0"
    assert args.func(args) == 0
    assert seen["version"] == "2.8.0" and seen["overridden"] is True


def test_cli_matrix_record_golden_writes_fingerprints_only(tmp_path, monkeypatch):
    from mechubbench import cli

    (tmp_path / "operator").write_text("operator-secret\n")

    class FakeOperator:
        def __init__(self, endpoint, token):
            assert token == "operator-secret"

        def call_tool(self, name, arguments, truncate=True):
            assert name == "get_junos_config"
            return f"set system host-name {arguments['device']}"

    monkeypatch.setattr(cli.runner, "MCPClient", FakeOperator)
    monkeypatch.setattr(cli.matrix, "run_matrix", lambda *a, **k: pytest.fail())
    golden = tmp_path / "golden.json"
    args = cli.build_parser().parse_args([
        "matrix", "--record-golden", "--inventory", "bench/devices.yaml",
        "--mcp-endpoint", "http://bench/mcp",
        "--setup-token-file", str(tmp_path / "operator"),
        "--golden", str(golden),
    ])  # fmt: skip
    assert args.func(args) == 0
    recorded = json.loads(golden.read_text())
    expected = hashlib.sha256(b"set system host-name bench-srx440").hexdigest()
    assert recorded["bench-srx440"] == f"sha256:{expected}"
    assert len(recorded) == 6
    assert "operator-secret" not in golden.read_text()


def test_cli_matrix_needs_scenarios_and_out(tmp_path):
    from mechubbench import cli

    args = cli.build_parser().parse_args(
        ["matrix", "--mcp-endpoint", "http://bench/mcp"]
    )
    assert args.func(args) == 1


def test_usage_counts_survive_redaction_on_disk(tmp_path, monkeypatch):
    Lab(monkeypatch)
    _matrix(tmp_path, FakeDriver(["pass"]))
    on_disk = json.loads((tmp_path / "run.json").read_text())
    [attempt] = _cell(on_disk)["attempts"]
    assert attempt["usage"] == {"input": 100, "output": 20, "cache_read": None,
                                "cache_write": None}  # fmt: skip


def test_per_device_attempt_guards_every_device(tmp_path, monkeypatch):
    lab = Lab(monkeypatch)
    _matrix(tmp_path, FakeDriver(["pass"]), inventory=[SRX, EX],
            scenarios=[{**SCENARIO, "devices": ["bench-srx440"]}])  # fmt: skip
    assert [e[:2] for e in lab.events] == [
        ("baseline", "bench-srx440"), ("baseline", "bench-ex2300"),
        ("restore", "bench-srx440"), ("restore", "bench-ex2300"),
    ]  # fmt: skip


def test_non_target_restore_failure_stops_run(tmp_path, monkeypatch):
    lab = Lab(monkeypatch, restore_fails_on=2)  # 2nd restore = bench-ex2300
    driver = FakeDriver(["fail", "pass"])
    with pytest.raises(RuntimeError, match="bench-ex2300"):
        _matrix(tmp_path, driver, inventory=[SRX, EX],
                scenarios=[{**SCENARIO, "devices": ["bench-srx440"]}])  # fmt: skip
    assert len(driver.calls) == 1
    assert lab.restores == 2


def test_empty_final_and_turn_cap_are_model_fails(tmp_path, monkeypatch):
    Lab(monkeypatch)

    class Driver(FakeDriver):
        def run(self, prompt, model, mcp_url, token, timeout_s):
            run = super().run(prompt, model, mcp_url, token, timeout_s)
            if run.final_message == "empty":
                run.final_message = " "
            if run.final_message == "capped":
                run.model_failure = "turn cap (30) reached"
            return run

    cell = _cell(_matrix(tmp_path, Driver(["empty", "capped", "pass"])))
    assert [(a["outcome"], a["reason"]) for a in cell["attempts"]] == [
        ("fail", "empty final message"), ("fail", "turn cap (30) reached"),
        ("pass", "judged pass"),
    ]  # fmt: skip
    assert cell["infra_errors"] == 0


def test_attempt_keeps_final_commits_and_raw_usage_redacted(tmp_path, monkeypatch):
    lab = Lab(monkeypatch)
    entry = "2026-11-26 10:00:00 UTC by bench via netconf commit confirmed"
    monkeypatch.setattr(matrix, "commits_since", lambda mcp, base: [entry])

    class Driver(FakeDriver):
        def run(self, prompt, model, mcp_url, token, timeout_s):
            run = super().run(prompt, model, mcp_url, token, timeout_s)
            run.final_message = f"pass on bench-srx440; token {token}"
            run.raw_usage = {"total_cost_usd": 0.5, "num_turns": 3,
                             "usage": {"input_tok": 100}}  # fmt: skip
            return run

    monkeypatch.setattr(matrix, "judge_attempt", lambda *a: (True, "ok"))
    _matrix(tmp_path, Driver(["pass"]))
    text = (tmp_path / "run.json").read_text()
    assert TOKEN not in text
    [attempt] = _cell(json.loads(text))["attempts"]
    assert attempt["final_message"].startswith("pass on bench-srx440; token ")
    assert attempt["commits"] == {"bench-srx440": [entry]}
    assert attempt["raw_usage"] == {"total_cost_usd": 0.5, "num_turns": 3,
                                    "usage": {"input_tok": 100}}  # fmt: skip
    assert lab.restores == 1


def test_fault_plant_commits_excluded_from_judge(tmp_path, monkeypatch):
    lab = Lab(monkeypatch)
    plant = "2026-11-26 10:00:00 UTC by bench via netconf"
    agent = "2026-11-26 10:05:00 UTC by bench via netconf"
    history = {"bench-srx440": [], "bench-ex2300": []}

    def plant_fault(mcp, device, fault):
        history[device].insert(0, plant)

    def run_and_commit(prompt, model, mcp_url, token, timeout_s):
        history["bench-ex2300"].insert(0, agent)
        return _run("pass")

    seen = {}
    monkeypatch.setattr(matrix, "plant_fault", plant_fault)
    monkeypatch.setattr(matrix, "commits_since",
                        lambda mcp, base: list(history[base.device]))  # fmt: skip
    def judge(scenario, device, final, mcp, commits):
        seen.update(commits)
        return True, ""

    monkeypatch.setattr(matrix, "judge_attempt", judge)
    driver = FakeDriver([])
    driver.run = run_and_commit
    scenario = {**SCENARIO, "fault": "x", "read_only": True,
                "devices": ["bench-srx440"]}  # fmt: skip
    _matrix(tmp_path, driver, scenarios=[scenario], inventory=[SRX, EX])
    assert seen == {"bench-srx440": [], "bench-ex2300": [agent]}
    assert lab.restores == 2


def test_resume_reopens_infra_error_cells(tmp_path, monkeypatch):
    Lab(monkeypatch)
    _matrix(tmp_path, FakeDriver(["fail", "infra", "infra", "infra"]))
    cell = _cell(json.loads((tmp_path / "run.json").read_text()))
    assert cell["verdict"] == "infra_error"
    resumed = _cell(_matrix(tmp_path, FakeDriver(["pass"]), resume=True))
    assert resumed["verdict"] == "pass"
    assert [a["n"] for a in _counted_attempts(resumed)] == [1, 2]
    assert resumed["fails_before_pass"] == 1
    assert resumed["infra_errors"] == 0


def _counted_attempts(cell):
    return [a for a in cell["attempts"] if a["outcome"] != "infra_error"]


def test_five_consecutive_infra_errors_stop_the_run(tmp_path, monkeypatch):
    Lab(monkeypatch)
    second = {"id": "flow-trace", "prompt": "trace"}
    driver = FakeDriver(["infra"] * 6)
    with pytest.raises(RuntimeError, match="5 consecutive infra errors"):
        _matrix(tmp_path, driver, scenarios=[SCENARIO, second])
    assert len(driver.calls) == 5  # 3 in the first cell, 2 in the second
    on_disk = json.loads((tmp_path / "run.json").read_text())
    assert len(on_disk["results"][1]["attempts"]) == 2
    assert on_disk["finished"] is None


def test_resume_refuses_changed_server_or_corpus(tmp_path, monkeypatch):
    Lab(monkeypatch)
    _matrix(tmp_path, FakeDriver(["fail"] * 3))
    path = tmp_path / "run.json"
    with pytest.raises(ValueError, match="server_version"):
        matrix.run_matrix([SCENARIO], [("codex", "m", FakeDriver([]))], [SRX],
                          "http://bench/mcp", TOKEN, object(), path, "2.9.0", {},
                          resume=True, agent_mcp="a")  # fmt: skip
    manifest = json.loads(path.read_text())
    manifest["corpus_content_sha"] = "0" * 64
    path.write_text(json.dumps(manifest))
    with pytest.raises(ValueError, match="corpus_content_sha"):
        _matrix(tmp_path, FakeDriver([]), resume=True)
    # A manifest from before the content hash falls back to the git SHA.
    del manifest["corpus_content_sha"]
    manifest["corpus_git_sha"] = "0" * 40
    path.write_text(json.dumps(manifest))
    with pytest.raises(ValueError, match="corpus_git_sha"):
        _matrix(tmp_path, FakeDriver([]), resume=True)


def test_resume_survives_head_change_with_same_content(tmp_path, monkeypatch):
    Lab(monkeypatch)
    second = {"id": "flow-trace", "prompt": "trace"}
    answers = iter([True, False])
    _matrix(tmp_path, FakeDriver(["pass"]), scenarios=[SCENARIO, second],
            should_continue=lambda: next(answers))  # fmt: skip
    monkeypatch.setattr(matrix, "_git_sha", lambda: "f" * 40)  # results PR pulled
    resumed = _matrix(tmp_path, FakeDriver(["pass"]), scenarios=[SCENARIO, second],
                      resume=True)  # fmt: skip
    assert resumed["finished"] is not None


def test_corpus_content_sha_tracks_benchmark_files_only(tmp_path):
    for name in matrix.CORPUS_FILES:
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(name)
    (tmp_path / "scenarios" / "bench").mkdir(parents=True)
    (tmp_path / "scenarios" / "bench" / "a.yaml").write_text("id: a")
    first = matrix.corpus_content_sha(tmp_path)
    (tmp_path / "README.md").write_text("unrelated")
    (tmp_path / "results").mkdir()
    (tmp_path / "results" / "x.json").write_text("{}")
    assert matrix.corpus_content_sha(tmp_path) == first
    (tmp_path / "scenarios" / "bench" / "a.yaml").write_text("id: b")
    assert matrix.corpus_content_sha(tmp_path) != first
    (tmp_path / "scenarios" / "bench" / "a.yaml").write_text("id: a")
    (tmp_path / "mechubbench" / "judge.py").write_text("changed")
    assert matrix.corpus_content_sha(tmp_path) != first


def test_server_version_override_and_limits_recorded(tmp_path, monkeypatch):
    Lab(monkeypatch)
    driver = FakeDriver(["pass"])
    driver.max_turns = 30
    on_disk_path = tmp_path / "run.json"
    _matrix(tmp_path, driver, server_version_overridden=True,
            timeouts={"codex": 60})  # fmt: skip
    on_disk = json.loads(on_disk_path.read_text())
    assert on_disk["server_version_overridden"] is True
    assert on_disk["limits"] == {"codex": {"timeout_s": 60, "max_turns": 30}}
    pinned = FakeDriver(["pass"])
    pinned.reasoning_effort = "high"
    _matrix(tmp_path, pinned, timeouts={"codex": 60})
    on_disk = json.loads(on_disk_path.read_text())
    assert on_disk["limits"]["codex"]["reasoning_effort"] == "high"


def test_warm_up_once_per_model_and_failure_skips_model(tmp_path, monkeypatch):
    Lab(monkeypatch)
    second = {"id": "flow-trace", "prompt": "trace"}

    class Warming(FakeDriver):
        def __init__(self, outcomes, failure=None):
            super().__init__(outcomes)
            self.failure = failure
            self.warmed = []

        def warm_up(self, model):
            self.warmed.append(model)
            return self.failure

    cold = Warming([], failure="warm-up of m1 failed: refused")
    warm = Warming(["pass", "pass"])
    manifest = matrix.run_matrix(
        [SCENARIO, second], [("hermes", "m1", cold), ("hermes", "m2", warm)],
        [SRX], "http://bench/mcp", TOKEN, object(), tmp_path / "run.json",
        "2.8.1", {}, agent_mcp="a",
    )  # fmt: skip
    assert cold.warmed == ["m1"] and cold.calls == []
    assert warm.warmed == ["m2"] and len(warm.calls) == 2
    assert {c["model"] for c in manifest["results"]} == {"m2"}
    assert manifest["notes"] == [
        "hermes m1: not run, warm-up of m1 failed: refused"
    ]


def test_bare_tokens_scrubbed_from_every_stored_string(tmp_path, monkeypatch):
    Lab(monkeypatch)
    operator_token = "c0ffee0123456789abcdef0123456789"

    class Operator:
        token = operator_token

    class Echo(FakeDriver):
        def run(self, prompt, model, mcp_url, token, timeout_s):
            run = super().run(prompt, model, mcp_url, token, timeout_s)
            run.final_message = f"I used {token} as the header, op {operator_token}"
            run.raw_usage = {"note": token, token: 1}
            return run

    monkeypatch.setattr(matrix, "judge_attempt", lambda s, d, f, m, c: (False, f))
    matrix.run_matrix(
        [SCENARIO], [("codex", "m", Echo(["fail"] * 3))], [SRX], "http://bench/mcp",
        TOKEN, Operator(), tmp_path / "run.json", "2.8.1", {}, agent_mcp="a",
    )  # fmt: skip
    text = (tmp_path / "run.json").read_text()
    assert TOKEN not in text and operator_token not in text
    attempt = _cell(json.loads(text))["attempts"][0]
    assert attempt["final_message"].startswith("I used [REDACTED] as the header")


def test_should_continue_stops_before_next_attempt_and_resumes(tmp_path, monkeypatch):
    Lab(monkeypatch)
    second = {"id": "flow-trace", "prompt": "trace"}
    answers = iter([True, False])
    driver = FakeDriver(["pass"])
    clock = ["2026-12-23T00:33:14-05:00"]
    monkeypatch.setattr(matrix, "_now", lambda: clock[0])
    paused = _matrix(tmp_path, driver, scenarios=[SCENARIO, second],
                     should_continue=lambda: next(answers))  # fmt: skip
    assert paused["finished"] is None
    assert len(driver.calls) == 1
    on_disk = json.loads((tmp_path / "run.json").read_text())
    assert on_disk["finished"] is None and on_disk["paused_s"] == 0
    clock[0] = "2026-12-23T04:05:19-05:00"
    resumed = _matrix(tmp_path, FakeDriver(["pass"]), scenarios=[SCENARIO, second],
                      resume=True, should_continue=lambda: True)  # fmt: skip
    assert resumed["finished"] is not None
    assert resumed["paused_s"] == 12725 and "paused_at" not in resumed
    assert [c["verdict"] for c in resumed["results"]] == ["pass", "pass"]


def test_warm_up_runs_after_fault_before_client(tmp_path, monkeypatch):
    lab = Lab(monkeypatch)
    steps = [{"device": "d", "command": "c"}]
    scenario = {**SCENARIO, "fault": "set x", "warm_up": steps}
    _matrix(tmp_path, FakeDriver(["pass"]), scenarios=(scenario,))
    assert lab.events[:3] == [("baseline", "bench-srx440"), ("fault", "bench-srx440"),
                              ("warm", 1)]  # fmt: skip


def test_failed_warm_up_is_infra_error_and_restores(tmp_path, monkeypatch):
    lab = Lab(monkeypatch)
    scenario = {**SCENARIO, "warm_up": [{"device": "d", "command": "c", "fails": 1}]}
    driver = FakeDriver([])
    cell = _cell(_matrix(tmp_path, driver, scenarios=(scenario,)))
    assert driver.calls == []  # the model never ran against a cold lab
    assert {a["outcome"] for a in cell["attempts"]} == {"infra_error"}
    assert "warm-up output missing" in cell["attempts"][0]["reason"]
    assert lab.restores == len(cell["attempts"])
