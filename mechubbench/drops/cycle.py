"""One unattended model-drop cycle: lab up, reference, candidates, gate, PRs.

Safety rules this module enforces:
- nothing launches from 00:30 to 04:00, nor when an attempt's timeout plus a
  10-minute margin would reach 01:00 (a run in progress pauses, resumable);
- llama-swap models are unloaded when a cycle pauses or ends;
- lab power is restored in ``finally``, also on SIGTERM/Ctrl-C;
- an unhealthy lab grades nothing;
- infrastructure trouble makes a model ``not_graded`` (weights kept), never a fail;
- only files the job downloaded, under ``<download_root>/drops``, are deleted,
  and never anything of the ``qwen4-35b`` reference;
- PRs are opened, never merged.
"""

from __future__ import annotations

import json
import re
import shlex
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

import yaml

from mechubbench.drops import UNGRADED_CELLS
from mechubbench.drops.fit import Pick, main_gguf, quant_of
from mechubbench.drops.gate import decide
from mechubbench.drops.ledger import (
    PUBLISHED,
    Row,
    load_ledger,
    row_key,
    save_ledger,
)
from mechubbench.drops.notes import render_note
from mechubbench.drops.swap import add_entry, remove_entry, swap_id
from mechubbench.drops.watch import Candidate
from mechubbench.drops.window import (
    LAUNCH_CUTOFF,
    LAUNCH_MARGIN,
    QUIET_START,
    may_launch_cell,
)

REF_MODEL = "qwen4-35b"
REF_KEY = row_key("Qwen", "Qwen4", "35B-A3B")
ARMS = {"hermes": "mcp", "hermes+skills": "skills"}  # client -> manifest suffix
SKILLS_ARM = "hermes+skills"
# Packaged llama.cpp first, then the Unsloth build, then a current upstream
# build for architectures both older ones lack (NemoChonk, 2026-12-24).
BINARIES = ("${lcpp}", "${lcpp-new}", "${lcpp-next}")
WATCH_DAYS = 60


@dataclass
class CycleReport:
    """What one cycle did. ``problems`` holds lab/infra issues, never model results."""

    graded: list[str] = field(default_factory=list)
    not_graded: dict[str, str] = field(default_factory=dict)
    skipped: dict[str, str] = field(default_factory=dict)
    paused: bool = False
    prs: list[str] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)


@dataclass
class CycleDeps:
    """Every external effect of a cycle, injectable so tests use fakes."""

    wait_until_idle: Callable[[datetime], bool]
    power_up: Callable[[], dict]
    restore_power: Callable[[dict], None]
    wait_for_mcp: Callable[[], None]
    lab_healthy: Callable[[], list[str]]
    server_version: Callable[[], str]
    corpus_sha: Callable[[], str]
    skills_rev: Callable[[], str]
    skills_version: Callable[[], str]
    # (since, known keys, fits, problems): per-author Hub failures go to problems
    find_candidates: Callable[[str, set[str], Callable, list[str]], list[Candidate]]
    pick: Callable[[Candidate], Pick | None]
    download: Callable[[Candidate, Pick], list[Path]]
    apply_config: Callable[..., str | None]  # (path, text, model_id, expect_present)
    warm_up: Callable[[str], str | None]
    llama_build: Callable[[str], str]
    sha256: Callable[[Path], str]
    run_matrix: Callable[..., dict]  # (model, client, path, *, resume, should_continue)
    speed_probe: Callable[[str], dict]
    open_prs: Callable[[list[Row], dict[str, str], list[tuple[str, str]]], list[str]]
    unload_models: Callable[[], None]  # llama-swap: unload everything
    attempt_timeout_s: int  # per-attempt client timeout; moves the last launch
    secrets: list[str]
    swap_config: Path
    ledger_path: Path
    runs_dir: Path
    download_root: Path
    quiet_hours: bool = True  # False: launch through 00:30-04:00 (box otherwise idle)


class _Paused(Exception):
    """The launch cutoff was reached; resume on the next run."""


class _Stop(Exception):
    """Lab or infrastructure trouble: stop the cycle (not a model result)."""


def _slug(key: str) -> str:
    return key.replace("/", "-")


def _load(path: Path) -> dict | None:
    try:
        return json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return None


def _binary(config_text: str, token: str) -> str:
    """Executable for ``token``: a ``${macro}`` from the config, or a path."""
    match = re.fullmatch(r"\$\{([^}]+)\}", token)
    if not match:
        return token
    macros = (yaml.safe_load(config_text) or {}).get("macros") or {}
    return shlex.split(str(macros[match.group(1)]))[0]


_SECRET_FLAG = re.compile(r"^--?[\w-]*(key|token|secret|password)", re.IGNORECASE)


def launch_flags(config_text: str, model_id: str) -> str:
    """Published llama-swap launch flags of ``model_id``: its cmd after the binary.

    A ``${macro}`` binary is expanded so its flags count too; absolute paths
    are cut to file names and key/token/secret/password values redacted.

    Raises:
        KeyError: The entry or its macro is missing.
    """
    config = yaml.safe_load(config_text) or {}
    argv = shlex.split(str(config["models"][model_id]["cmd"]))
    macro = re.fullmatch(r"\$\{([^}]+)\}", argv[0])
    if macro:
        argv = shlex.split(str((config.get("macros") or {})[macro.group(1)])) + argv[1:]
    flags, redact_next = [], False
    for arg in argv[1:]:
        if redact_next:
            flags.append("[REDACTED]")
            redact_next = False
        elif _SECRET_FLAG.match(arg):
            name, equals, _ = arg.partition("=")
            flags.append(f"{name}=[REDACTED]" if equals else arg)
            redact_next = not equals
        else:
            flags.append(Path(arg).name if arg.startswith(("/", "~")) else arg)
    return " ".join(flags)


def reference_setup(config_text: str) -> tuple[list[Path], str]:
    """GGUF file(s) and llama-server binary of the ``qwen4-35b`` llama-swap entry.

    A split GGUF (``-00001-of-0000N.gguf``) expands to all N shards.

    Raises:
        KeyError, ValueError: The entry, its ``-m`` argument or its macro is missing.
    """
    config = yaml.safe_load(config_text) or {}
    argv = shlex.split(str(config["models"][REF_MODEL]["cmd"]))
    flag = next(i for i, arg in enumerate(argv) if arg in ("-m", "--model"))
    model = Path(argv[flag + 1])
    shards = re.search(r"-00001-of-(\d{5})\.gguf$", model.name)
    paths = [model]
    if shards:
        count = int(shards.group(1))
        paths = [
            model.with_name(model.name.replace("-00001-of-", f"-{i:05d}-of-"))
            for i in range(1, count + 1)
        ]
    return paths, _binary(config_text, argv[0])


def _arm_result(manifest: dict, client: str) -> tuple[int, int] | str:
    """(passes, graded cells) for one arm, or why the arm cannot be graded.

    Cells in ``UNGRADED_CELLS`` count for no model, so gating stays fair.
    """
    cells = [
        c for c in manifest.get("results", [])
        if c.get("client") == client
        and (c.get("test"), c.get("device")) not in UNGRADED_CELLS
    ]  # fmt: skip
    infra = sum(1 for c in cells if c.get("verdict") == "infra_error")
    if infra:
        return f"{infra} cell(s) ended in lab/infra errors"
    graded = [c for c in cells if c.get("verdict") is not None]
    if not graded:
        return "no graded cells: " + "; ".join(manifest.get("notes") or ["none run"])
    return sum(1 for c in graded if c["verdict"] == "pass"), len(graded)


def _model_id(row: Row) -> str:
    """llama-swap id of a candidate row (``drop-*``)."""
    return swap_id(Candidate(row.lab, row.family, row.variant, "", row.gguf_repo, ""))


def _next_cutoff(start: datetime, attempt_timeout_s: int) -> datetime:
    """Next last-launch time: 00:30, or earlier when an attempt could reach 01:00."""
    day = start.date()
    cutoff = min(
        datetime.combine(day, LAUNCH_CUTOFF),
        datetime.combine(day, QUIET_START)
        - timedelta(seconds=attempt_timeout_s) - LAUNCH_MARGIN,
    )
    return cutoff if cutoff > start else cutoff + timedelta(days=1)


def _may_launch(now: datetime, deps: CycleDeps) -> bool:
    return not deps.quiet_hours or may_launch_cell(now, deps.attempt_timeout_s)


def run_cycle(
    now_fn: Callable[[], datetime],
    deps: CycleDeps,
    dry_run: bool,
    *,
    max_models: int = 2,
    reference_only: bool = False,
) -> CycleReport:
    """Run one cycle; see the module docstring for the safety rules.

    Order: refuse from 00:30 to 04:00, wait until strix is idle, power the lab
    up and check it, refresh the reference if stale, resume paused models,
    then benchmark up to ``max_models`` new ones; power is restored before
    PRs open. ``dry_run`` only lists what would be benchmarked.
    """
    report = CycleReport()
    start = now_fn()
    if not _may_launch(start, deps):
        report.problems.append("refused: an attempt could run into 01:00-04:00")
        return report
    try:
        run = _Cycle(now_fn, deps, report)  # a bad ledger fails before the lab
    except (OSError, ValueError, TypeError, KeyError) as exc:
        report.problems.append(f"cannot read the ledger: {exc!r}")
        return report
    if dry_run:
        run.dry_run()
        return report
    cutoff = (_next_cutoff(start, deps.attempt_timeout_s) if deps.quiet_hours
              else start + timedelta(hours=12))  # fmt: skip
    if not deps.wait_until_idle(cutoff):
        report.problems.append("strix stayed busy until the launch cutoff; nothing run")
        return report
    try:
        prior = deps.power_up()
    except Exception as exc:  # power_up already shut down what it started
        report.problems.append(f"lab power-up failed: {exc}")
        return report
    try:
        run.bench(max_models, reference_only)
    finally:
        try:  # paused or finished: nothing may stay loaded into 01:00
            deps.unload_models()
        except Exception as exc:  # noqa: BLE001 - reported, power still restored
            report.problems.append(f"unloading llama-swap models failed: {exc}")
        try:
            deps.restore_power(prior)
        except Exception as exc:  # noqa: BLE001 - reported, never masks the run
            report.problems.append(f"restoring lab power failed: {exc}")
    run.publish()
    return report


class _Cycle:
    """State of one cycle: ledger rows, versions, and the rows it changed."""

    def __init__(self, now_fn, deps: CycleDeps, report: CycleReport):
        self.now_fn = now_fn
        self.deps = deps
        self.report = report
        self.rows = load_ledger(deps.ledger_path)
        self.changed: list[str] = []
        self.picks: dict[str, Pick] = {}

    # -- ledger -------------------------------------------------------------

    def _row(self, key: str) -> Row | None:
        return next((row for row in self.rows if row.key == key), None)

    def _put(self, row: Row, changed: bool = True) -> None:
        self.rows = [r for r in self.rows if r.key != row.key] + [row]
        if changed and row.key not in self.changed:
            self.changed.append(row.key)
        save_ledger(self.deps.ledger_path, self.rows)

    def _not_graded(self, row: Row, reason: str) -> None:
        """Record ``reason``; weights stay, the llama-swap entry goes."""
        row.status, row.note = "not_graded", reason
        self.report.not_graded[row.key] = reason
        self._put(row)
        error = self._remove_entry(_model_id(row))
        if error:
            self.report.problems.append(
                f"{row.key}: llama-swap entry removal failed: {error}"
            )

    # -- time and runs ------------------------------------------------------

    def _launch_ok(self) -> bool:
        return _may_launch(self.now_fn(), self.deps)

    def _may_launch(self) -> None:
        if not self._launch_ok():
            raise _Paused

    def _path(self, stamp: str, key: str, suffix: str) -> Path:
        return self.deps.runs_dir / f"{stamp}-{_slug(key)}-{suffix}.json"

    def _arm(self, model: str, client: str, path: Path) -> dict:
        """Finished manifest at ``path``: reused, resumed, or run fresh."""
        existing = _load(path) if path.exists() else None
        versions = (self.server_version, self.corpus_sha)
        if existing and (existing.get("server_version"),
                         existing.get("corpus_content_sha")) != versions:  # fmt: skip
            existing = None  # another server or corpus: start over, never mix
        if existing and existing.get("finished"):
            return existing
        self._may_launch()
        try:
            manifest = self.deps.run_matrix(
                model, client, path, resume=existing is not None,
                should_continue=self._launch_ok,
            )  # fmt: skip
        except Exception as exc:  # golden drift, failed restore, infra streak
            raise _Stop(f"{model} {client}: run stopped: {exc}") from exc
        if manifest.get("finished") is None:
            raise _Paused
        return manifest

    def _speed(self, model: str) -> dict | None:
        self._may_launch()
        try:
            return self.deps.speed_probe(model)
        except Exception as exc:  # noqa: BLE001 - speed only breaks ties
            self.report.problems.append(f"speed probe of {model} failed: {exc}")
            return None

    # -- phases -------------------------------------------------------------

    def dry_run(self) -> None:
        """List what a real run would benchmark; touches nothing."""
        for candidate, pick in self._candidates():
            key = row_key(candidate.lab, candidate.family, candidate.variant)
            self.report.skipped[key] = (
                f"dry run: would benchmark {candidate.gguf_repo} {pick.quant}"
            )

    def bench(self, max_models: int, reference_only: bool) -> None:
        """Lab check, reference refresh, then candidates; stops cleanly on pause."""
        try:
            self.deps.wait_for_mcp()
        except Exception as exc:  # noqa: BLE001 - lab trouble, grade nothing
            self.report.problems.append(f"lab MCP not ready: {exc}")
            return
        problems = self.deps.lab_healthy()
        if problems:
            self.report.problems += [f"lab unhealthy: {p}" for p in problems]
            return
        self.today = self.now_fn().date().isoformat()
        try:
            self.server_version = self.deps.server_version()
            self.corpus_sha = self.deps.corpus_sha()
            self.skills_rev = self.deps.skills_rev()
            self.skills_version = self.deps.skills_version()
            self._reference()
            if reference_only:
                return
            budget = max_models
            for row in [r for r in self.rows if r.status == "pending"]:
                if budget <= 0:
                    break
                budget -= 1
                self._candidate(row)
            for candidate, pick in self._candidates():
                key = row_key(candidate.lab, candidate.family, candidate.variant)
                if budget <= 0:
                    self.report.skipped[key] = "queued: --max-models reached"
                    continue
                budget -= 1
                row = self._download(candidate, pick)
                if row is not None:
                    self._candidate(row)
        except _Paused:
            self.report.paused = True
        except _Stop as exc:
            self.report.problems.append(str(exc))
        except Exception as exc:  # noqa: BLE001 - power is restored, rows kept
            self.report.problems.append(f"cycle stopped unexpectedly: {exc!r}")

    def _candidates(self) -> list[tuple[Candidate, Pick]]:
        """New releases that fit, with their quant pick; misfits go to skipped."""

        def fits(candidate: Candidate) -> bool:
            pick = self.deps.pick(candidate)
            key = row_key(candidate.lab, candidate.family, candidate.variant)
            if pick is None:
                self.report.skipped[key] = "doesn't fit in memory"
                return False
            self.picks[key] = pick
            return True

        since = (self.now_fn().date() - timedelta(days=WATCH_DAYS)).isoformat()
        known = {row.key for row in self.rows} | {REF_KEY}
        try:
            found = self.deps.find_candidates(since, known, fits, self.report.problems)
        except Exception as exc:  # noqa: BLE001 - HF outage: try again next run
            self.report.problems.append(f"release watch failed: {exc}")
            return []
        pairs = []
        for candidate in found:
            key = row_key(candidate.lab, candidate.family, candidate.variant)
            self.report.skipped.pop(key, None)  # a smaller variant was chosen
            pick = self.picks.get(key) or self.deps.pick(candidate)
            if pick is None:
                self.report.skipped[key] = "doesn't fit in memory"
                continue
            pairs.append((candidate, pick))
        return pairs

    def _reference(self) -> None:
        """Re-run ``qwen4-35b`` when server, corpus or skills changed since its row."""
        current = self._row(REF_KEY)
        if current and self._reference_current(current):
            if current.speed is None:  # paused or failed in the probe last time
                current.speed = self._speed(REF_MODEL)
                if current.speed is not None:
                    self._put(current)
            return
        try:
            gguf_paths, binary = reference_setup(self.deps.swap_config.read_text())
        except (OSError, KeyError, ValueError, StopIteration, IndexError) as exc:
            raise _Stop(f"cannot read the {REF_MODEL} llama-swap entry: {exc}") from exc
        try:  # before the arms: a late failure here would cost a full re-run
            sha256 = [self.deps.sha256(p) for p in gguf_paths]
            build = self.deps.llama_build(binary)
            flags = launch_flags(self.deps.swap_config.read_text(), REF_MODEL)
        except Exception as exc:  # noqa: BLE001 - reference setup, not a model result
            raise _Stop(f"cannot identify the {REF_MODEL} setup: {exc}") from exc
        stamp = self._reference_stamp()
        paths = {c: self._path(stamp, REF_KEY, suffix) for c, suffix in ARMS.items()}
        results = {c: _arm_result(self._arm(REF_MODEL, c, p), c)
                   for c, p in paths.items()}  # fmt: skip
        errors = [f"{c}: {r}" for c, r in results.items() if isinstance(r, str)]
        if errors:
            raise _Stop("reference not graded, nothing gated: " + "; ".join(errors))
        repo = re.search(r"models--([^/]+)--([^/]+)", str(gguf_paths[0]))
        row = Row(
            key=REF_KEY, date=stamp[:10], lab="Qwen", family="Qwen4",
            variant="35B-A3B",
            gguf_repo=f"{repo.group(1)}/{repo.group(2)}" if repo else "unknown",
            gguf_files=[p.name for p in gguf_paths],
            sha256=sha256,
            quant=quant_of(gguf_paths[0].name) or "unknown",
            llama_build=build,
            server_version=self.server_version, skills_rev=self.skills_rev,
            pass_mcp=results["hermes"][0], pass_skills=results[SKILLS_ARM][0],
            total=results[SKILLS_ARM][1], speed=None, status="reference",
            manifests=[str(p) for p in paths.values()], downloaded_paths=[],
            note=None, launch_flags=flags, skills_version=self.skills_version,
        )  # fmt: skip
        self._put(row)  # saved before the probe: a pause there keeps the arms
        self.report.graded.append(REF_KEY)
        row.speed = self._speed(REF_MODEL)
        self._put(row)

    def _reference_current(self, ref: Row) -> bool:
        stored = (ref.server_version, ref.skills_rev)
        if stored != (self.server_version, self.skills_rev):
            return False
        manifest = _load(ref.manifests[0]) if ref.manifests else None
        return bool(manifest) and manifest.get("corpus_content_sha") == self.corpus_sha

    def _reference_stamp(self) -> str:
        """Stamp of an unfinished reference run on these versions, else a new one."""
        for mcp in sorted(self.deps.runs_dir.glob(f"*-{_slug(REF_KEY)}-mcp.json"),
                          reverse=True):  # fmt: skip
            stamp = mcp.name[: -len(f"-{_slug(REF_KEY)}-mcp.json")]
            first = _load(mcp) or {}
            if (first.get("server_version"), first.get("corpus_content_sha")) != (
                self.server_version, self.corpus_sha,
            ):  # fmt: skip
                continue
            skills = _load(self._path(stamp, REF_KEY, "skills")) or {}
            if not first.get("finished") or not skills.get("finished"):
                return stamp
        return self.now_fn().strftime("%Y-%m-%dT%H%M")

    def _download(self, candidate: Candidate, pick: Pick) -> Row | None:
        """Download and record a pending row (paths saved before anything else)."""
        key = row_key(candidate.lab, candidate.family, candidate.variant)
        try:
            paths = self.deps.download(candidate, pick)
        except Exception as exc:  # noqa: BLE001 - resumable next run
            self.report.skipped[key] = f"download failed: {exc}"
            return None
        row = Row(
            key=key, date=self.today, lab=candidate.lab, family=candidate.family,
            variant=candidate.variant, gguf_repo=candidate.gguf_repo,
            gguf_files=list(pick.files), sha256=[], quant=pick.quant,
            llama_build="", server_version=self.server_version,
            skills_rev=self.skills_rev, pass_mcp=None, pass_skills=None, total=0,
            speed=None, status="pending", manifests=[],
            downloaded_paths=[str(p) for p in paths], note=None,
            skills_version=self.skills_version,
        )  # fmt: skip
        self._put(row, changed=False)
        row.sha256 = [self.deps.sha256(Path(p)) for p in paths]
        self._put(row, changed=False)
        return row

    def _candidate(self, row: Row) -> None:
        """Set up, run both arms, gate; a lab stop leaves it pending once."""
        try:
            self._grade(row)
        except _Paused:
            self._put(row, changed=False)
            raise
        except _Stop as exc:
            if row.note and row.note.startswith("run stopped"):
                self._not_graded(row, f"infra: {exc}")
            else:
                row.note = f"run stopped once: {exc}"
                self._put(row, changed=False)
            raise

    def _grade(self, row: Row) -> None:
        model_id = _model_id(row)
        self._may_launch()
        error = self._setup(row, model_id)
        if error:
            self._not_graded(row, f"setup: {error}")
            return
        paths = {c: self._path(row.date, row.key, s) for c, s in ARMS.items()}
        results = {c: _arm_result(self._arm(model_id, c, p), c)
                   for c, p in paths.items()}  # fmt: skip
        errors = [f"{c}: {r}" for c, r in results.items() if isinstance(r, str)]
        if errors:
            self._not_graded(row, "infra: " + "; ".join(errors))
            return
        row.pass_mcp = results["hermes"][0]
        row.pass_skills, row.total = results[SKILLS_ARM]
        row.manifests = [str(p) for p in paths.values()]
        row.server_version, row.skills_rev = self.server_version, self.skills_rev
        row.skills_version = self.skills_version
        if row.speed is None:
            row.speed = self._speed(model_id)
        reference = self._row(REF_KEY)
        if reference.total != row.total:
            reason = f"graded {row.total} cells, reference {reference.total}"
            self._not_graded(row, reason)
            return
        decision = decide(row.pass_skills, reference.pass_skills, rerun_done=False)
        if decision == "rerun":
            if not self._rerun(row, reference, model_id):
                return
            decision = decide(row.pass_skills, reference.pass_skills, rerun_done=True)
        # The note must show what this row was gated against; a later rerun
        # for another candidate overwrites the reference row's counts.
        row.ref_pass_mcp, row.ref_pass_skills, row.ref_total = (
            reference.pass_mcp, reference.pass_skills, reference.total,
        )  # fmt: skip
        row.status, row.note = ("kept" if decision == "keep" else "dropped"), None
        if row.status == "dropped":
            self._drop(row, model_id)
        self._put(row)
        self.report.graded.append(row.key)

    def _rerun(self, row: Row, reference: Row, model_id: str) -> bool:
        """Re-run the skills arm of both models; False if it could not be graded."""
        mine = self._path(row.date, row.key, "skills-rerun")
        theirs = self._path(row.date, REF_KEY, f"skills-rerun-for-{_slug(row.key)}")
        runs = {"candidate": (model_id, mine), "reference": (REF_MODEL, theirs)}
        results = {
            who: _arm_result(self._arm(model, SKILLS_ARM, path), SKILLS_ARM)
            for who, (model, path) in runs.items()
        }
        errors = [f"{who} rerun: {r}" for who, r in results.items()
                  if isinstance(r, str)]  # fmt: skip
        if errors:
            self._not_graded(row, "infra: " + "; ".join(errors))
            return False
        if results["candidate"][1] != results["reference"][1]:
            self._not_graded(row, "rerun graded cell counts differ")
            return False
        # A rerun replaces the earlier skills manifest for both published rows.
        row.pass_skills, row.manifests[1] = results["candidate"][0], str(mine)
        reference.pass_skills = results["reference"][0]
        reference.manifests[1] = str(theirs)
        self._put(reference)
        return True

    def _setup(self, row: Row, model_id: str) -> str | None:
        """Add the llama-swap entry and warm up, packaged build then newer one."""
        path = self.deps.swap_config
        error = None
        for token in BINARIES:
            try:
                text = add_entry(remove_entry(path.read_text(), model_id), model_id,
                                 main_gguf(row.downloaded_paths), token)  # fmt: skip
                error = self.deps.apply_config(path, text, model_id, True)
                error = error or self.deps.warm_up(model_id)
                if error is None:
                    row.llama_build = self.deps.llama_build(_binary(text, token))
                    row.launch_flags = launch_flags(text, model_id)
                    return None
            except Exception as exc:  # noqa: BLE001 - any setup failure is setup
                error = f"{token}: {exc!r}"
        return error

    def _remove_entry(self, model_id: str) -> str | None:
        """Remove our entry if present; an error string when that failed."""
        path = self.deps.swap_config
        try:
            current = path.read_text()
            trimmed = remove_entry(current, model_id)
            if trimmed == current:
                return None
            return self.deps.apply_config(path, trimmed, model_id, False)
        except Exception as exc:  # noqa: BLE001 - reported by the caller
            return f"{exc!r}"

    def _drop(self, row: Row, model_id: str) -> None:
        """Remove the entry, then delete exactly the files this job downloaded."""
        error = self._remove_entry(model_id)
        if error:
            self.report.problems.append(
                f"{row.key}: weights kept, llama-swap entry removal failed: {error}"
            )
            return
        root = (self.deps.download_root / "drops").resolve()
        kept = []
        for raw in row.downloaded_paths:
            target = Path(raw).resolve()
            if not target.is_relative_to(root):
                self.report.problems.append(
                    f"{row.key}: not deleting {raw}, outside {root}"
                )
                kept.append(raw)
                continue
            target.unlink(missing_ok=True)
            Path(f"{target}.sha256").unlink(missing_ok=True)
        row.downloaded_paths = kept

    def publish(self) -> None:
        """Render notes for every published row and open PRs (never merges).

        Every note is rewritten (rendering is deterministic, so unchanged notes
        add no diff), so a note lost to a failed render or a closed PR comes back
        and the leaderboard never links to a missing file.
        """
        if not self.changed:
            return
        reference = self._row(REF_KEY)
        notes = {}
        for row in self.rows:
            key = row.key
            if row.status not in PUBLISHED or reference is None:
                continue
            manifests = [_load(path) for path in row.manifests]
            if not manifests or None in manifests:
                self.report.problems.append(
                    f"{key}: note skipped, manifest missing or unreadable"
                )
                continue
            try:
                notes[key] = render_note(row, manifests, reference,
                                         secrets=self.deps.secrets)  # fmt: skip
            except Exception as exc:  # noqa: BLE001 - other notes still publish
                self.report.problems.append(f"{key}: note failed: {exc!r}")
        rows = [row for row in self.rows if row.status != "pending"]
        try:
            self.report.prs = self.deps.open_prs(
                rows, notes, sorted(self.report.skipped.items())
            )
        except Exception as exc:  # noqa: BLE001 - results stay in the ledger
            self.report.problems.append(f"opening PRs failed: {exc}")
