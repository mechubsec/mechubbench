"""Orchestrator: every external effect is an injected fake."""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from mechubbench.drops import cycle
from mechubbench.drops.cycle import REF_KEY, CycleDeps, reference_setup, run_cycle
from mechubbench.drops.fit import Pick
from mechubbench.drops.ledger import Row, load_ledger, save_ledger
from mechubbench.drops.watch import Candidate

TOTAL = 14
CAND = Candidate("google", "gemma5", "31B", "google/gemma5-31B",
                 "unsloth/gemma5-31B-GGUF", "2026-12-18T00:00:00Z")  # fmt: skip
CAND_KEY = "google/gemma5/31b"
CAND_ID = "drop-gemma5-31b"


def clock_at(hhmm: str) -> datetime:
    hour, minute = map(int, hhmm.split(":"))
    return datetime(2026, 12, 21, hour, minute)


class Clock:
    def __init__(self, start: datetime):
        self.now = start

    def __call__(self) -> datetime:
        return self.now


class Fakes:
    """Builds CycleDeps whose every effect is recorded in ``events``."""

    def __init__(self, tmp_path: Path, clock: Clock):
        self.tmp = tmp_path
        self.clock = clock
        self.events: list[tuple] = []
        self.problems: list[str] = []
        self.candidates = [CAND]
        self.passes: dict[tuple[str, str], list[int]] = {}
        self.infra: dict[tuple[str, str], int] = {}
        self.warm_errors: dict[str, list[str | None]] = {}
        self.cell_minutes = 0
        self.server = "3.2.2"
        self.corpus = "corpus1"
        self.ref_gguf = tmp_path / "hf" / "Qwen4-35B-A3B-UD-Q8_K_XL.gguf"
        self.ref_gguf.parent.mkdir(parents=True)
        self.ref_gguf.write_text("reference weights")
        self.swap = tmp_path / "config.yaml"
        self.swap.write_text(
            "macros:\n"
            '  lcpp: "/usr/bin/llama-server --port ${PORT}"\n'
            '  lcpp-new: "/opt/new/llama-server --port ${PORT}"\n'
            '  lcpp-next: "/opt/next/llama-server --port ${PORT}"\n'
            "models:\n"
            '  "qwen4-35b":\n'
            f"    cmd: ${{lcpp-new}} -c 262144 -m {self.ref_gguf}\n"
        )
        self.root = tmp_path / "inferssd"
        self.deps = CycleDeps(
            wait_until_idle=lambda deadline: self._event("idle", deadline) or True,
            power_up=lambda: self._event("power_up") or {611: "stopped"},
            restore_power=lambda prior: self._event("restore", prior),
            wait_for_mcp=lambda: self._event("wait_for_mcp"),
            lab_healthy=lambda: self._event("healthy") or list(self.problems),
            server_version=lambda: self.server,
            corpus_sha=lambda: self.corpus,
            skills_rev=lambda: "skills1",
            skills_version=lambda: "v1.0.0",
            find_candidates=self._find,
            pick=lambda c: Pick("Q8_0", [f"{c.family}-Q8_0.gguf"], 10),
            download=self._download,
            apply_config=self._apply,
            warm_up=self._warm_up,
            llama_build=lambda binary: f"build-of-{binary}",
            sha256=lambda path: f"sha-{Path(path).name}",
            run_matrix=self._run_matrix,
            speed_probe=lambda model: self._event("speed", model)
            or {"gen_tps": 40.0, "prompt_tps": 400.0},
            open_prs=self._open_prs,
            unload_models=lambda: self._event("unload"),
            attempt_timeout_s=0,
            secrets=["agent-tok", "op-tok"],
            swap_config=self.swap,
            ledger_path=tmp_path / "state" / "ledger.json",
            runs_dir=tmp_path / "runs",
            download_root=self.root,
        )

    def _event(self, *event):
        self.events.append(event)

    def names(self) -> list[str]:
        return [event[0] for event in self.events]

    def _find(self, since, known_keys, fits, problems):
        self._event("find", since)
        fresh = [c for c in self.candidates
                 if f"{c.lab}/{c.family}/{c.variant}".lower() not in known_keys]
        return [c for c in fresh if fits(c)]

    def _download(self, c, pick):
        self._event("download", c.gguf_repo)
        paths = []
        for name in pick.files:
            path = self.root / "drops" / c.gguf_repo / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("weights")
            Path(f"{path}.sha256").write_text("x  name\n")
            paths.append(path)
        return paths

    def _apply(self, path, text, model_id, expect_present=True):
        self._event("apply", model_id, expect_present)
        Path(path).write_text(text)
        return None

    def _warm_up(self, model_id):
        self._event("warm_up", model_id)
        queue = self.warm_errors.get(model_id) or [None]
        return queue.pop(0) if len(queue) > 1 else queue[0]

    def _run_matrix(self, model, client, path, *, resume, should_continue):
        self._event("matrix", model, client, Path(path).name, resume)
        script = self.passes.get((model, client), [TOTAL])
        passes = script.pop(0) if len(script) > 1 else script[0]
        infra = self.infra.get((model, client), 0)
        manifest = (
            json.loads(Path(path).read_text())
            if resume
            else {"server_version": self.server, "corpus_content_sha": self.corpus,
                  "finished": None, "results": []}
        )  # fmt: skip
        for index in range(len(manifest["results"]), TOTAL):
            if not should_continue():
                break
            self.clock.now += timedelta(minutes=self.cell_minutes)
            verdict = (
                "infra_error" if index < infra
                else "pass" if index < passes
                else "full_failure"
            )  # fmt: skip
            outcome = {"pass": "pass", "full_failure": "fail"}.get(verdict, verdict)
            manifest["results"].append({
                "client": client, "model": model, "test": f"t{index}",
                "device": "bench-srx440", "verdict": verdict,
                "attempts": [{"outcome": outcome, "reason": "judged",
                              "tool_calls": [], "final_message": "answer"}],
            })  # fmt: skip
        else:
            manifest["finished"] = "done"
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        Path(path).write_text(json.dumps(manifest))
        return manifest

    def _open_prs(self, rows, notes, skipped):
        self.notes = notes
        self._event("open_prs", [r.key for r in rows], sorted(notes), skipped)
        return ["https://github.com/x/pr/1"]


@pytest.fixture
def clock():
    return Clock(clock_at("05:00"))


@pytest.fixture
def fakes(tmp_path, clock):
    return Fakes(tmp_path, clock)


@pytest.fixture
def deps(fakes):
    return fakes.deps


def _ledger(fakes) -> dict[str, Row]:
    return {row.key: row for row in load_ledger(fakes.deps.ledger_path)}


def _seed_reference(fakes, server="3.2.2", skills="skills1", pass_skills=12):
    manifest = fakes.deps.runs_dir / "2026-12-01T0500-qwen-qwen4-35b-a3b-mcp.json"
    manifest.parent.mkdir(parents=True, exist_ok=True)
    manifest.write_text(json.dumps({"corpus_content_sha": "corpus1", "results": []}))
    row = Row(
        key=REF_KEY, date="2026-12-01", lab="Qwen", family="Qwen4",
        variant="35B-A3B", gguf_repo="unknown", gguf_files=["q.gguf"],
        sha256=["s"], quant="UD-Q8_K_XL", llama_build="12977",
        server_version=server, skills_rev=skills, pass_mcp=11,
        pass_skills=pass_skills, total=TOTAL, speed={"gen_tps": 50.0},
        status="reference", manifests=[str(manifest), str(manifest)],
        downloaded_paths=[], note=None,
    )  # fmt: skip
    save_ledger(fakes.deps.ledger_path, [row])
    return row


def test_unhealthy_lab_grades_nothing_and_restores_power(fakes, clock):
    fakes.problems = ["golden drift: bench-srx440"]
    report = run_cycle(clock, fakes.deps, dry_run=False)
    assert report.graded == [] and report.prs == []
    assert any("golden drift" in problem for problem in report.problems)
    assert fakes.names() == ["idle", "power_up", "wait_for_mcp", "healthy", "unload",
                             "restore"]
    assert fakes.events[-1] == ("restore", {611: "stopped"})
    assert load_ledger(fakes.deps.ledger_path) == []


def test_mcp_never_answers_restores_power(fakes, clock):
    def never():
        raise TimeoutError("MCP endpoint not answering")

    fakes.deps.wait_for_mcp = never
    report = run_cycle(clock, fakes.deps, dry_run=False)
    assert "restore" in fakes.names() and "matrix" not in fakes.names()
    assert any("not answering" in problem for problem in report.problems)


def test_interrupt_still_restores_power(fakes, clock):
    def interrupted():
        raise SystemExit(143)

    fakes.deps.lab_healthy = interrupted
    with pytest.raises(SystemExit):
        run_cycle(clock, fakes.deps, dry_run=False)
    assert fakes.names()[-1] == "restore"


def test_refuses_in_quiet_window_and_after_cutoff(fakes):
    for hhmm in ("00:45", "02:00"):
        report = run_cycle(Clock(clock_at(hhmm)), fakes.deps, dry_run=False)
        assert report.problems and fakes.events == []


def test_ignore_quiet_hours_runs_through_0030(fakes, clock):
    _seed_reference(fakes)
    fakes.deps.quiet_hours = False
    clock.now = clock_at("00:00")
    fakes.cell_minutes = 5  # crosses 00:30 without pausing
    report = run_cycle(clock, fakes.deps, dry_run=False)
    assert not report.paused and report.graded == [CAND_KEY]


def test_pause_at_0030_leaves_resumable_manifest(fakes, clock):
    _seed_reference(fakes)
    clock.now = clock_at("00:00")
    fakes.cell_minutes = 5  # cell 7 would start at 00:30
    report = run_cycle(clock, fakes.deps, dry_run=False)
    assert report.paused and report.graded == []
    assert "open_prs" not in fakes.names()
    assert fakes.names()[-1] == "restore"
    row = _ledger(fakes)[CAND_KEY]
    assert row.status == "pending" and row.downloaded_paths
    manifest_name = f"2026-12-21-{CAND_KEY.replace('/', '-')}-mcp.json"
    paused = json.loads((fakes.deps.runs_dir / manifest_name).read_text())
    assert paused["finished"] is None and len(paused["results"]) == 6

    fakes.events.clear()
    fakes.cell_minutes = 0
    clock.now = clock_at("05:00")
    report = run_cycle(clock, fakes.deps, dry_run=False)
    matrix_calls = [e for e in fakes.events if e[0] == "matrix"]
    assert matrix_calls[0] == ("matrix", CAND_ID, "hermes", manifest_name, True)
    assert "download" not in fakes.names()
    assert report.graded == [CAND_KEY] and not report.paused
    assert _ledger(fakes)[CAND_KEY].status == "kept"


def test_reference_rerun_when_server_version_changes(fakes, clock):
    _seed_reference(fakes, server="2.8.1")
    fakes.candidates = []
    report = run_cycle(clock, fakes.deps, dry_run=False)
    matrix_calls = [e[1:3] for e in fakes.events if e[0] == "matrix"]
    assert matrix_calls == [("qwen4-35b", "hermes"), ("qwen4-35b", "hermes+skills")]
    ref = _ledger(fakes)[REF_KEY]
    assert ref.server_version == "3.2.2" and ref.status == "reference"
    assert ref.llama_build == "build-of-/opt/new/llama-server"
    assert ref.downloaded_paths == []
    assert ref.sha256 == ["sha-Qwen4-35B-A3B-UD-Q8_K_XL.gguf"]
    assert report.graded == [REF_KEY]
    assert fakes.events[-1][0] == "open_prs" and REF_KEY in fakes.events[-1][2]


def test_current_reference_is_not_rerun(fakes, clock):
    _seed_reference(fakes)
    run_cycle(clock, fakes.deps, dry_run=False)
    assert all(e[1] != "qwen4-35b" for e in fakes.events if e[0] == "matrix")


def test_dropped_model_weights_deleted_reference_never(fakes, clock):
    _seed_reference(fakes, pass_skills=12)
    fakes.passes[(CAND_ID, "hermes+skills")] = [5]
    report = run_cycle(clock, fakes.deps, dry_run=False)
    row = _ledger(fakes)[CAND_KEY]
    assert row.status == "dropped" and report.graded == [CAND_KEY]
    weights = fakes.root / "drops" / CAND.gguf_repo / "gemma5-Q8_0.gguf"
    assert not weights.exists() and not Path(f"{weights}.sha256").exists()
    assert fakes.ref_gguf.exists()
    assert CAND_ID not in fakes.swap.read_text()
    assert "qwen4-35b" in fakes.swap.read_text()
    assert ("apply", CAND_ID, False) in fakes.events
    assert row.pass_skills == 5 and row.total == TOTAL


def test_drop_refuses_paths_outside_download_root(fakes, clock):
    _seed_reference(fakes)
    outside = fakes.tmp / "elsewhere.gguf"
    outside.write_text("not ours")
    fakes.passes[(CAND_ID, "hermes+skills")] = [2]

    def download(c, pick):
        return [outside]

    fakes.deps.download = download
    report = run_cycle(clock, fakes.deps, dry_run=False)
    assert outside.exists()
    assert any("outside" in problem for problem in report.problems)


def test_not_graded_on_warm_up_failure_keeps_weights(fakes, clock):
    _seed_reference(fakes)
    fakes.warm_errors[CAND_ID] = ["unknown tokenizer", "still broken", "unknown arch"]
    report = run_cycle(clock, fakes.deps, dry_run=False)
    assert CAND_KEY in report.not_graded and "setup" in report.not_graded[CAND_KEY]
    row = _ledger(fakes)[CAND_KEY]
    assert row.status == "not_graded" and row.pass_skills is None
    assert (fakes.root / "drops" / CAND.gguf_repo / "gemma5-Q8_0.gguf").exists()
    assert [e for e in fakes.events if e[0] == "warm_up"] == [("warm_up", CAND_ID)] * 3
    assert "matrix" not in fakes.names()
    assert CAND_ID not in fakes.swap.read_text()


def test_warm_up_falls_back_to_newer_build(fakes, clock):
    _seed_reference(fakes)
    fakes.warm_errors[CAND_ID] = ["unknown tokenizer", None]
    run_cycle(clock, fakes.deps, dry_run=False)
    row = _ledger(fakes)[CAND_KEY]
    assert row.llama_build == "build-of-/opt/new/llama-server"
    assert "${lcpp-new}" in fakes.swap.read_text()


def test_warm_up_falls_back_to_current_upstream_build(fakes, clock):
    _seed_reference(fakes)
    fakes.warm_errors[CAND_ID] = ["unknown arch", "unknown arch", None]
    run_cycle(clock, fakes.deps, dry_run=False)
    row = _ledger(fakes)[CAND_KEY]
    assert row.llama_build == "build-of-/opt/next/llama-server"
    assert "${lcpp-next}" in fakes.swap.read_text()


def test_infra_cells_are_not_graded_not_failed(fakes, clock):
    _seed_reference(fakes)
    fakes.infra[(CAND_ID, "hermes+skills")] = 3
    report = run_cycle(clock, fakes.deps, dry_run=False)
    assert CAND_KEY in report.not_graded and report.graded == []
    assert (fakes.root / "drops" / CAND.gguf_repo / "gemma5-Q8_0.gguf").exists()


def test_close_score_triggers_rerun_of_both(fakes, clock):
    _seed_reference(fakes, pass_skills=12)
    fakes.passes[(CAND_ID, "hermes+skills")] = [9, 12]
    fakes.passes[("qwen4-35b", "hermes+skills")] = [12]
    report = run_cycle(clock, fakes.deps, dry_run=False)
    reruns = [e[1:4] for e in fakes.events if e[0] == "matrix" and "rerun" in e[3]]
    assert [(model, client) for model, client, _ in reruns] == [
        (CAND_ID, "hermes+skills"), ("qwen4-35b", "hermes+skills"),
    ]  # fmt: skip
    rows = _ledger(fakes)
    assert rows[CAND_KEY].status == "kept" and rows[CAND_KEY].pass_skills == 12
    assert any("rerun" in path for path in rows[CAND_KEY].manifests)
    assert any("rerun" in path for path in rows[REF_KEY].manifests)
    assert report.graded == [CAND_KEY]
    assert sorted(fakes.events[-1][2]) == sorted([CAND_KEY, REF_KEY])


def test_dry_run_downloads_nothing_and_opens_no_pr(fakes, clock):
    report = run_cycle(clock, fakes.deps, dry_run=True)
    assert fakes.names() == ["find"]
    assert CAND_KEY in report.skipped and "dry run" in report.skipped[CAND_KEY]
    assert report.prs == []
    assert not fakes.deps.ledger_path.exists()


def test_max_models_queues_the_rest(fakes, clock):
    _seed_reference(fakes)
    other = Candidate("Qwen", "Qwen5", "72B", "Qwen/Qwen5-72B",
                      "unsloth/Qwen5-72B-GGUF", "2026-12-19T00:00:00Z")  # fmt: skip
    fakes.candidates = [other, CAND]
    report = run_cycle(clock, fakes.deps, dry_run=False, max_models=1)
    assert report.graded == ["qwen/qwen5/72b"]
    assert "queued" in report.skipped[CAND_KEY]


def test_reference_setup_parses_macro_binary_and_shards(tmp_path):
    shard = tmp_path / "m" / "Big-UD-Q8_K_XL-00001-of-00002.gguf"
    text = (
        "macros:\n  lcpp-new: /opt/new/llama-server --port ${PORT}\n"
        'models:\n  "qwen4-35b":\n    cmd: |\n'
        f"      ${{lcpp-new}} -c 8192\n      -m {shard}\n"
    )
    paths, binary = reference_setup(text)
    assert binary == "/opt/new/llama-server"
    assert [p.name for p in paths] == [
        "Big-UD-Q8_K_XL-00001-of-00002.gguf", "Big-UD-Q8_K_XL-00002-of-00002.gguf",
    ]  # fmt: skip


def test_cli_parses_drops_run():
    from mechubbench import cli

    args = cli.build_parser().parse_args(
        ["drops", "run", "--dry-run", "--max-models", "1"]
    )
    assert args.dry_run and args.max_models == 1 and not args.reference_only
    assert args.func is cli.cmd_drops_run
    assert cycle.WATCH_DAYS == 60
    assert args.only is None and args.quant is None
    args = cli.build_parser().parse_args(
        ["drops", "run", "--only", "meta-models/Muse-Glimmer-1.5-30B",
         "--quant", "Q8_0"]
    )  # fmt: skip
    assert (args.only, args.quant) == ("meta-models/Muse-Glimmer-1.5-30B", "Q8_0")


def test_cli_drops_run_has_no_lab_endpoint_default(monkeypatch, tmp_path):
    from mechubbench import cli

    token_file = tmp_path / "token"
    token_file.write_text("fake")
    command = ["drops", "run", "--mcp-token-file", str(token_file),
               "--setup-token-file", str(token_file)]  # fmt: skip
    monkeypatch.delenv("BENCH_MCP_ENDPOINT", raising=False)
    args = cli.build_parser().parse_args(command)
    assert args.mcp_endpoint is None
    with pytest.raises(ValueError, match="BENCH_MCP_ENDPOINT"):
        cli._drops_deps(args)
    monkeypatch.setenv("BENCH_MCP_ENDPOINT", "http://192.0.2.10:30030/mcp")
    args = cli.build_parser().parse_args(command)
    assert args.mcp_endpoint == "http://192.0.2.10:30030/mcp"


def test_cli_quant_without_only_is_refused():
    from mechubbench import cli

    args = cli.build_parser().parse_args(["drops", "run", "--quant", "Q8_0"])
    assert cli.cmd_drops_run(args) == 2


def test_cli_since_needs_only_and_a_date():
    from datetime import date

    from mechubbench import cli

    parser = cli.build_parser()
    args = parser.parse_args(["drops", "run", "--since", "2026-10-01"])
    assert args.since == date(2026, 10, 1)
    assert cli.cmd_drops_run(args) == 2
    with pytest.raises(SystemExit):
        parser.parse_args(["drops", "run", "--since", "Oct 1"])


def test_partial_manifest_from_older_server_starts_over(fakes, clock):
    _seed_reference(fakes)
    clock.now = clock_at("00:00")
    fakes.cell_minutes = 5
    run_cycle(clock, fakes.deps, dry_run=False)
    fakes.server = "3.3.0"  # bench server upgraded between pause and resume
    fakes.events.clear()
    fakes.cell_minutes = 0
    clock.now = clock_at("05:00")
    report = run_cycle(clock, fakes.deps, dry_run=False)
    candidate_runs = [e for e in fakes.events if e[0] == "matrix" and e[1] == CAND_ID]
    assert candidate_runs[0][4] is False  # fresh run, not a refused resume
    assert report.graded == [REF_KEY, CAND_KEY]


def test_unexpected_error_still_restores_and_reports(fakes, clock):
    def broken():
        raise RuntimeError("srxmcp_status failed")

    fakes.deps.server_version = broken
    report = run_cycle(clock, fakes.deps, dry_run=False)
    assert fakes.names()[-1] == "restore"
    assert any("srxmcp_status" in problem for problem in report.problems)


def test_benchmark_content_change_reruns_reference(fakes, clock):
    _seed_reference(fakes)
    fakes.candidates = []
    run_cycle(clock, fakes.deps, dry_run=False)
    assert "matrix" not in fakes.names()  # same content: no re-run
    fakes.corpus = "corpus2"
    run_cycle(clock, fakes.deps, dry_run=False)
    ref_runs = [e[1:3] for e in fakes.events if e[0] == "matrix"]
    assert ref_runs == [("qwen4-35b", "hermes"), ("qwen4-35b", "hermes+skills")]


def test_corrupt_ledger_leaves_lab_untouched(fakes, clock):
    fakes.deps.ledger_path.parent.mkdir(parents=True)
    fakes.deps.ledger_path.write_text("{not json")
    report = run_cycle(clock, fakes.deps, dry_run=False)
    assert "power_up" not in fakes.names()
    assert any("ledger" in problem for problem in report.problems)


def test_not_graded_removes_entry_and_reports_failed_removal(fakes, clock):
    _seed_reference(fakes)
    fakes.infra[(CAND_ID, "hermes+skills")] = 3
    real_apply = fakes._apply

    def apply(path, text, model_id, expect_present=True):
        if not expect_present:
            fakes._event("apply", model_id, False)
            return "llama-swap restart failed"
        return real_apply(path, text, model_id, expect_present)

    fakes.deps.apply_config = apply
    report = run_cycle(clock, fakes.deps, dry_run=False)
    assert CAND_KEY in report.not_graded
    assert ("apply", CAND_ID, False) in fakes.events
    assert any("restart failed" in problem for problem in report.problems)


def test_not_graded_on_infra_removes_entry(fakes, clock):
    _seed_reference(fakes)
    fakes.infra[(CAND_ID, "hermes")] = 3
    run_cycle(clock, fakes.deps, dry_run=False)
    assert CAND_ID not in fakes.swap.read_text()


def test_setup_exception_is_not_graded_not_pending(fakes, clock):
    _seed_reference(fakes)

    def warm_up(model_id):
        raise ConnectionError("llama-swap reset the connection")

    fakes.deps.warm_up = warm_up
    report = run_cycle(clock, fakes.deps, dry_run=False)
    row = _ledger(fakes)[CAND_KEY]
    assert row.status == "not_graded" and "setup" in report.not_graded[CAND_KEY]
    assert CAND_ID not in fakes.swap.read_text()
    assert fakes.names()[-2:] == ["restore", "open_prs"]


def test_pause_in_reference_speed_probe_keeps_arm_results(fakes, clock):
    fakes.candidates = []
    clock.now = clock_at("00:16")
    fakes.cell_minutes = 0.5  # 28 reference cells end exactly at 00:30
    report = run_cycle(clock, fakes.deps, dry_run=False)
    assert report.paused and "speed" not in fakes.names()
    ref = _ledger(fakes)[REF_KEY]
    assert ref.status == "reference" and ref.speed is None
    fakes.events.clear()
    clock.now = clock_at("05:00")
    run_cycle(clock, fakes.deps, dry_run=False)
    assert "matrix" not in fakes.names()
    assert ("speed", "qwen4-35b") in fakes.events
    assert _ledger(fakes)[REF_KEY].speed == {"gen_tps": 40.0, "prompt_tps": 400.0}


def test_publish_skips_note_with_missing_manifest(fakes, clock):
    ref = _seed_reference(fakes)
    Path(ref.manifests[0]).unlink()
    report = cycle.CycleReport()
    run = cycle._Cycle(clock, fakes.deps, report)
    run.changed = [REF_KEY]
    run.publish()
    [(name, keys, noted, skipped)] = [e for e in fakes.events if e[0] == "open_prs"]
    assert noted == [] and keys == [REF_KEY]
    assert any("manifest" in problem for problem in report.problems)


def test_publish_rewrites_notes_for_unchanged_published_rows(fakes, clock):
    _seed_reference(fakes)
    report = cycle.CycleReport()
    run = cycle._Cycle(clock, fakes.deps, report)
    run.changed = ["some/other-row"]  # the reference itself did not change
    run.publish()
    [(name, keys, noted, skipped)] = [e for e in fakes.events if e[0] == "open_prs"]
    assert noted == [REF_KEY]


def test_candidate_without_fits_call_is_picked(fakes, clock):
    _seed_reference(fakes)
    fakes.deps.find_candidates = lambda since, known, fits, problems: [CAND]
    report = run_cycle(clock, fakes.deps, dry_run=False)
    assert report.graded == [CAND_KEY]


def test_watch_problems_reach_the_report(fakes, clock):
    _seed_reference(fakes)

    def find(since, known, fits, problems):
        problems.append("release watch: skipped google: 503")
        return []

    fakes.deps.find_candidates = find
    report = run_cycle(clock, fakes.deps, dry_run=False)
    assert "release watch: skipped google: 503" in report.problems


def test_llama_swap_loads_first_shard_never_mtp_draft(fakes, clock):
    _seed_reference(fakes)
    files = ["MTP/dflash-g-UD-Q8_K_XL.gguf",  # a pending row from before the fix
             "UD-Q8_K_XL/g-UD-Q8_K_XL-00001-of-00002.gguf",
             "UD-Q8_K_XL/g-UD-Q8_K_XL-00002-of-00002.gguf"]  # fmt: skip
    fakes.deps.pick = lambda c: Pick("UD-Q8_K_XL", files, 10)
    seen = []
    real_apply = fakes._apply

    def apply(path, text, model_id, expect_present=True):
        if expect_present:
            seen.append(text)
        return real_apply(path, text, model_id, expect_present)

    fakes.deps.apply_config = apply
    report = run_cycle(clock, fakes.deps, dry_run=False)
    assert report.graded == [CAND_KEY]
    shard = fakes.root / "drops" / CAND.gguf_repo / files[1]
    assert f"-m {shard}\n" in seen[0] and "dflash" not in seen[0]


def test_watch_never_lists_the_reference_family(fakes, clock):
    qwen4 = Candidate("Qwen", "Qwen4", "35B-A3B", "Qwen/Qwen4-35B-A3B",
                      "unsloth/Qwen4-35B-A3B-GGUF", "2026-12-19T00:00:00Z")  # fmt: skip
    fakes.candidates = [qwen4, CAND]
    report = run_cycle(clock, fakes.deps, dry_run=True)  # empty ledger: no ref row
    assert REF_KEY not in report.skipped and CAND_KEY in report.skipped


def test_reference_hash_and_build_read_before_its_arms_run(fakes, clock):
    fakes.candidates = []

    def unreadable(path):
        raise OSError("weights unreadable")

    fakes.deps.sha256 = unreadable
    report = run_cycle(clock, fakes.deps, dry_run=False)
    assert "matrix" not in fakes.names()  # nothing spent on arms we cannot record
    assert any("weights unreadable" in problem for problem in report.problems)
    assert fakes.names()[-1] == "restore"


def test_attempt_timeout_moves_the_last_launch_and_models_are_unloaded(fakes, clock):
    _seed_reference(fakes)
    clock.now = clock_at("00:00")
    fakes.cell_minutes = 5
    fakes.deps.attempt_timeout_s = 1800  # last launch 00:20 (01:00 - 30 - 10 min)
    report = run_cycle(clock, fakes.deps, dry_run=False)
    assert report.paused
    name = f"2026-12-21-{CAND_KEY.replace('/', '-')}-mcp.json"
    paused = json.loads((fakes.deps.runs_dir / name).read_text())
    assert len(paused["results"]) == 5  # 00:00 .. 00:20
    assert fakes.names()[-2:] == ["unload", "restore"]


def test_models_unloaded_after_a_finished_cycle(fakes, clock):
    _seed_reference(fakes)
    run_cycle(clock, fakes.deps, dry_run=False)
    assert fakes.names()[-3:] == ["unload", "restore", "open_prs"]


def test_unload_failure_is_reported_and_power_still_restored(fakes, clock):
    _seed_reference(fakes)

    def broken():
        raise ConnectionError("llama-swap down")

    fakes.deps.unload_models = broken
    report = run_cycle(clock, fakes.deps, dry_run=False)
    assert "restore" in fakes.names()
    assert any("llama-swap down" in problem for problem in report.problems)


def test_launch_flags_recorded_for_reference_and_candidate(fakes, clock):
    _seed_reference(fakes, server="2.8.1")  # stale: the reference re-runs
    run_cycle(clock, fakes.deps, dry_run=False)
    rows = _ledger(fakes)
    assert rows[REF_KEY].launch_flags == (
        "--port ${PORT} -c 262144 -m Qwen4-35B-A3B-UD-Q8_K_XL.gguf"
    )
    assert rows[CAND_KEY].launch_flags == "--port ${PORT} -c 262144 -m gemma5-Q8_0.gguf"


def test_launch_flags_cut_paths_and_redact_keys():
    text = (
        "macros:\n  lcpp: /usr/bin/llama-server --api-key sk-123 --port ${PORT}\n"
        'models:\n  "m":\n    cmd: |\n      ${lcpp} --hf-token=hf_abc\n'
        "      -m /home/u/models/x.gguf --mmproj /home/u/p.gguf -c 8192\n"
    )
    flags = cycle.launch_flags(text, "m")
    assert flags == ("--api-key [REDACTED] --port ${PORT} --hf-token=[REDACTED] "
                     "-m x.gguf --mmproj p.gguf -c 8192")  # fmt: skip


def test_each_note_shows_the_reference_counts_it_was_gated_against(fakes, clock):
    _seed_reference(fakes, pass_skills=12)
    other = Candidate("Qwen", "Qwen5", "72B", "Qwen/Qwen5-72B",
                      "unsloth/Qwen5-72B-GGUF", "2026-12-19T00:00:00Z")  # fmt: skip
    other_key, other_id = "qwen/qwen5/72b", "drop-qwen5-72b"
    fakes.candidates = [CAND, other]
    fakes.passes[(CAND_ID, "hermes+skills")] = [9, 12]  # rerun ties the ref's 12
    fakes.passes[(other_id, "hermes+skills")] = [9, 9]  # rerun: ref now 13
    fakes.passes[("qwen4-35b", "hermes+skills")] = [12, 13]
    report = run_cycle(clock, fakes.deps, dry_run=False)
    rows = _ledger(fakes)
    assert report.graded == [CAND_KEY, other_key]
    assert rows[CAND_KEY].status == "kept" and rows[other_key].status == "dropped"
    assert rows[REF_KEY].pass_skills == 13  # the second rerun overwrote it
    assert (rows[CAND_KEY].ref_pass_skills, rows[CAND_KEY].ref_total) == (12, TOTAL)
    assert rows[other_key].ref_pass_skills == 13
    assert rows[CAND_KEY].ref_pass_mcp == 11
    assert f"- Skills: 12/{TOTAL} (reference {REF_KEY}: 12/{TOTAL})" in (
        fakes.notes[CAND_KEY]
    )
    assert f"- Skills: 9/{TOTAL} (reference {REF_KEY}: 13/{TOTAL})" in (
        fakes.notes[other_key]
    )


def test_idle_wait_ends_at_the_attempt_aware_last_launch(fakes, clock):
    _seed_reference(fakes)
    fakes.deps.attempt_timeout_s = 1800
    run_cycle(clock, fakes.deps, dry_run=False)
    [deadline] = [event[1] for event in fakes.events if event[0] == "idle"]
    assert deadline == datetime(2026, 12, 22, 0, 20)


def test_arm_result_ignores_the_sd_managed_cell():
    """srx440's SD guard refuses the fault; that cell must not block grading."""
    manifest = {"results": [
        {"client": "hermes", "test": "read-explain", "device": "bench-srx440",
         "verdict": "pass"},
        {"client": "hermes", "test": "srx-443-troubleshoot", "device": "bench-srx440",
         "verdict": "infra_error"},
    ]}  # fmt: skip
    assert cycle._arm_result(manifest, "hermes") == (1, 1)
    manifest["results"][1]["device"] = "bench-srx345"
    assert "infra" in cycle._arm_result(manifest, "hermes")


def test_new_rows_record_the_skills_version(fakes, clock):
    run_cycle(clock, fakes.deps, dry_run=False)
    rows = load_ledger(fakes.deps.ledger_path)
    assert len(rows) > 1
    assert {row.skills_version for row in rows} == {"v1.0.0"}


def test_skills_version_is_the_git_tag_else_empty(tmp_path):
    import subprocess

    from mechubbench.cli import _skills_version

    def git(*args):
        subprocess.run(
            ["git", "-C", str(tmp_path), "-c", "user.name=t", "-c",
             "user.email=t@example.invalid", "-c", "commit.gpgsign=false",
             "-c", "tag.gpgsign=false", *args],
            check=True, capture_output=True,
        )  # fmt: skip

    skills_dir = tmp_path / "skills"
    skills_dir.mkdir()
    git("init", "-q")
    git("commit", "-q", "--allow-empty", "-m", "one")
    assert _skills_version(skills_dir) == ""
    git("tag", "-a", "v1.2.3", "-m", "v1.2.3")
    assert _skills_version(skills_dir) == "v1.2.3"
