"""Matrix orchestrator: every client x model x scenario x device, judged by script.

Each attempt runs between a baseline capture and an unconditional restore.
The manifest (schema v2) is redacted and rewritten atomically after every
attempt, so an interrupted run can be resumed.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import uuid
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path

from mechubbench.clients.base import AttemptUsage, Driver
from mechubbench.guard import (
    capture_baseline,
    check_golden,
    commits_since,
    plant_fault,
    restore,
    warm_up,
)
from mechubbench.inventory import BenchDevice, devices_for
from mechubbench.judge import JudgeInfraError, judge_attempt
from mechubbench.redact import redact_manifest
from mechubbench.runner import MCPClient, MCPError

MAX_COUNTED_ATTEMPTS = 3
MAX_INFRA_ERRORS = 3
MAX_CONSECUTIVE_INFRA = 5  # across cells: the bench itself is broken
DEFAULT_TIMEOUT_S = 900


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _git_sha() -> str:
    try:
        return subprocess.run(
            ["git", "rev-parse", "HEAD"], capture_output=True, text=True, check=True
        ).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return "unknown"


REPO_ROOT = Path(__file__).resolve().parent.parent
CORPUS_DIR = "scenarios/bench"
CORPUS_FILES = ("bench/devices.yaml", "mechubbench/judge.py", "mechubbench/scoring.py")


def corpus_content_sha(root: Path = REPO_ROOT) -> str:
    """SHA-256 of the benchmark set: bench scenarios, devices, judge and scoring.

    Hashes sorted relative paths and bytes, so unrelated commits (results
    PRs) leave it unchanged while any change to what is run or how it is
    graded changes it. A missing file hashes as absent.
    """
    root = Path(root)
    paths = sorted(
        {p.relative_to(root).as_posix() for p in (root / CORPUS_DIR).rglob("*")
         if p.is_file()} | set(CORPUS_FILES)
    )  # fmt: skip
    digest = hashlib.sha256()
    for relative in paths:
        target = root / relative
        digest.update(relative.encode() + b"\0")
        digest.update(target.read_bytes() if target.is_file() else b"<absent>")
        digest.update(b"\0")
    return digest.hexdigest()


def render_prompt(prompt: str, device: str | None, hosts: dict[str, str]) -> str:
    """Fill ``{{device}}`` and ``{{host_a}}``/``{{host_b}}``/``{{host_c}}``."""
    values = {
        "device": device or "",
        **{f"host_{k.lower()}": v for k, v in hosts.items()},
    }
    for name, value in values.items():
        prompt = prompt.replace("{{" + name + "}}", value)
    return prompt


def _usage(usage: AttemptUsage | None) -> dict | None:
    if usage is None:
        return None
    return {
        "input": usage.input_tokens,
        "output": usage.output_tokens,
        "cache_read": usage.cache_read_tokens,
        "cache_write": usage.cache_write_tokens,
    }


def _counted(cell: dict) -> list[dict]:
    return [a for a in cell["attempts"] if a["outcome"] != "infra_error"]


def _verdict(cell: dict) -> str | None:
    counted = _counted(cell)
    if counted and counted[-1]["outcome"] == "pass":
        return "pass"
    if len(counted) >= MAX_COUNTED_ATTEMPTS:
        return "full_failure"
    if cell["infra_errors"] >= MAX_INFRA_ERRORS:
        return "infra_error"
    return None


def _scrub(value, secrets: list[str]):
    """Replace every literal secret in every string of ``value`` (keys too)."""
    if isinstance(value, str):
        for secret in secrets:
            value = value.replace(secret, "[REDACTED]")
        return value
    if isinstance(value, dict):
        return {_scrub(key, secrets): _scrub(item, secrets)
                for key, item in value.items()}  # fmt: skip
    if isinstance(value, list):
        return [_scrub(item, secrets) for item in value]
    return value


def _write(manifest: dict, path: Path, allowed_literals: set[str],
           secrets: list[str]) -> None:  # fmt: skip
    """Scrub literal tokens, redact, and atomically replace the manifest file.

    The shape-based redactor cannot know a bare token a model echoed back
    (hex, urlsafe, ``mcp_...``), so the tokens this run holds are removed
    by value first.
    """
    redacted = redact_manifest(
        _scrub(manifest, secrets), allowed_literals=allowed_literals
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    staging = path.with_name(f".{path.name}.tmp")
    staging.write_text(json.dumps(redacted, indent=2) + "\n")
    os.replace(staging, path)


def _restore_all(operator_mcp, baselines, agent_mcp) -> None:
    """Restore every baseline; try them all, then raise if any failed."""
    failures = []
    for baseline in baselines:
        try:
            restore(operator_mcp, baseline, agent_mcp=agent_mcp)
        except RuntimeError as exc:
            failures.append(str(exc))
    if failures:
        raise RuntimeError("; ".join(failures))


class _Matrix:
    """State shared by every attempt of one matrix run."""

    def __init__(self, inventory, agent_mcp_url, agent_token, operator_mcp,
                 agent_mcp, hosts, timeouts):  # fmt: skip
        self.inventory = inventory
        self.agent_mcp_url = agent_mcp_url
        self.agent_token = agent_token
        self.operator_mcp = operator_mcp
        self.agent_mcp = agent_mcp
        self.hosts = hosts
        self.timeouts = timeouts
        self.consecutive_infra = 0

    def attempt(self, cell, scenario, device, driver: Driver, n: int) -> None:
        """Run one attempt and append its record; restore always runs.

        Every inventory device is baselined and restored, whatever the scope:
        a model can reach any bench device through the MCP server.

        Raises:
            RuntimeError: If a restore failed, or the bench produced
                ``MAX_CONSECUTIVE_INFRA`` infra errors in a row; the run
                must stop.
        """
        baselines = []
        record = {"n": n, "outcome": "infra_error", "reason": "attempt aborted",
                  "wall_s": None, "usage": None}  # fmt: skip
        try:
            for bench_device in self.inventory:
                baselines.append(capture_baseline(self.operator_mcp, bench_device.name))
            fault_commits: set[str] = set()
            if scenario.get("fault"):
                plant_fault(self.operator_mcp, device.name, scenario["fault"])
                target = next(b for b in baselines if b.device == device.name)
                fault_commits = set(commits_since(self.operator_mcp, target))
            # After the fault: a warm-up must see the lab the model will see.
            warm_up(self.operator_mcp, scenario.get("warm_up") or [])
            record.update(self._client_and_judge(cell, scenario, device, driver,
                                                 baselines, fault_commits))  # fmt: skip
        except (RuntimeError, MCPError, JudgeInfraError) as exc:
            record["reason"] = str(exc)[:500]
        finally:
            cell["attempts"].append(record)
            if record["outcome"] == "infra_error":
                cell["infra_errors"] += 1
            _restore_all(self.operator_mcp, baselines, self.agent_mcp)
        self.consecutive_infra = (
            self.consecutive_infra + 1 if record["outcome"] == "infra_error" else 0
        )
        if self.consecutive_infra >= MAX_CONSECUTIVE_INFRA:
            raise RuntimeError(
                f"{self.consecutive_infra} consecutive infra errors across cells, "
                f"stopping the run (last: {record['reason']})"
            )

    def _client_and_judge(self, cell, scenario, device, driver, baselines,
                          fault_commits) -> dict:  # fmt: skip
        device_name = device.name if device else None
        timeout_s = self.timeouts.get(cell["client"], DEFAULT_TIMEOUT_S)
        run = driver.run(
            render_prompt(scenario["prompt"], device_name, self.hosts),
            cell["model"],
            self.agent_mcp_url,
            self.agent_token,
            timeout_s,
        )
        if run.model_id:
            cell["model_id"] = run.model_id
        measured = {"wall_s": round(run.wall_seconds, 1), "usage": _usage(run.usage),
                    "raw_usage": run.raw_usage, "tool_calls": run.tool_calls,
                    "final_message": run.final_message}  # fmt: skip
        if run.infra_error:
            return {**measured, "outcome": "infra_error", "reason": run.infra_error}
        commits = {
            baseline.device: commits_since(self.operator_mcp, baseline)
            for baseline in baselines
        }
        measured["commits"] = commits
        if run.timed_out:
            return {**measured, "outcome": "timeout",
                    "reason": f"client timed out after {timeout_s}s"}  # fmt: skip
        if run.model_failure:
            return {**measured, "outcome": "fail", "reason": run.model_failure}
        if not run.final_message.strip():
            return {**measured, "outcome": "fail", "reason": "empty final message"}
        agent_commits = {
            name: [entry for entry in entries if entry not in fault_commits]
            for name, entries in commits.items()
        }
        passed, reason = judge_attempt(
            scenario, device_name, run.final_message, self.operator_mcp,
            agent_commits,
        )  # fmt: skip
        return {**measured, "outcome": "pass" if passed else "fail", "reason": reason}


def _key(client: str, model: str, scenario: dict, device) -> dict:
    return {
        "client": client,
        "model": model,
        "test": scenario["id"],
        "device": device.name if device else None,
        "platform": device.platform if device else "path",
    }


def _find_cell(manifest: dict, key: dict, create: bool = True) -> dict:
    """Return the cell for ``key``; a new one (appended unless not ``create``)."""
    for cell in manifest["results"]:
        if all(cell.get(field) == value for field, value in key.items()):
            return cell
    cell = {**key, "model_id": None, "attempts": [], "infra_errors": 0,
            "verdict": None, "fails_before_pass": 0}  # fmt: skip
    if create:
        manifest["results"].append(cell)
    return cell


def run_matrix(
    scenarios: list[dict],
    entries: list[tuple[str, str, Driver]],
    inventory: list[BenchDevice],
    agent_mcp_url: str,
    agent_token: str,
    operator_mcp: MCPClient,
    manifest_path: Path,
    server_version: str,
    golden: dict,
    *,
    hosts: dict[str, str] | None = None,
    agent_mcp=None,
    timeouts: dict[str, int] | None = None,
    resume: bool = False,
    server_version_overridden: bool = False,
    should_continue: Callable[[], bool] | None = None,
) -> dict:
    """Run every (client, model) entry over every scenario and device.

    Args:
        scenarios: Bench scenario dicts (``id``, ``prompt``, optional ``fault``).
        entries: (client name, model, driver) triples.
        inventory: Bench devices.
        agent_mcp_url: MCP endpoint the clients use.
        agent_token: Agent bearer token, handed only to the drivers.
        operator_mcp: Operator client for baseline, fault, judge and restore.
        manifest_path: Manifest file, rewritten after every attempt.
        server_version: MCP server version recorded in the manifest.
        golden: Device name -> golden config fingerprint.
        hosts: Host label (A/B/C) -> address for prompt rendering.
        agent_mcp: Agent client used by restore to confirm pending ops;
            built from the agent URL and token when omitted.
        timeouts: Client name -> per-attempt timeout seconds.
        resume: Continue the manifest at ``manifest_path`` instead of a new
            run. Cells that ended ``infra_error`` are re-opened with their
            infra count reset; counted attempts are kept.
        server_version_overridden: ``server_version`` came from the operator,
            not the server; recorded in the manifest.
        should_continue: Checked before every attempt; when it returns
            False the manifest is written unfinished (``finished`` None) and
            the run returns, ready for ``resume``. The time from then to the
            resume is added to the manifest's ``paused_s``.

    Returns:
        The (unredacted) manifest dict.

    Raises:
        RuntimeError: Golden drift before the first attempt, a failed
            restore, or ``MAX_CONSECUTIVE_INFRA`` infra errors in a row (the
            manifest is written first; no further attempts run).
        ValueError: A path-scope scenario declares a fault, or a resume whose
            server version or corpus content hash (git SHA for manifests
            without one) differs from the manifest's.
    """
    for scenario in scenarios:
        if scenario.get("fault") and scenario.get("device_scope") == "path":
            raise ValueError(f"{scenario['id']}: path-scope scenarios take no fault")
    corpus_sha = _git_sha()
    content_sha = corpus_content_sha()
    if resume and manifest_path.exists():
        manifest = json.loads(manifest_path.read_text())
        # Content hash when recorded; manifests from before it use the git SHA.
        corpus = (("corpus_content_sha", content_sha)
                  if "corpus_content_sha" in manifest
                  else ("corpus_git_sha", corpus_sha))  # fmt: skip
        for field, now in (("server_version", server_version), corpus):
            if manifest.get(field) != now:
                raise ValueError(
                    f"resume refused: {field} is {now!r}, "
                    f"manifest has {manifest.get(field)!r}"
                )
        manifest["finished"] = None
        manifest.setdefault("paused_s", 0)
        paused_at = manifest.pop("paused_at", None)
        if paused_at:  # quiet hours: the run exited, this resume ends the wait
            wait = datetime.fromisoformat(_now()) - datetime.fromisoformat(paused_at)
            manifest["paused_s"] += round(wait.total_seconds())
        for cell in manifest["results"]:
            if cell["verdict"] == "infra_error":
                cell["verdict"], cell["infra_errors"] = None, 0
    else:
        manifest = {"schema_version": 2, "run_id": str(uuid.uuid4()),
                    "server_version": server_version, "corpus_git_sha": corpus_sha,
                    "corpus_content_sha": content_sha,
                    "started": _now(), "finished": None, "paused_s": 0,
                    "results": []}  # fmt: skip
        if server_version_overridden:
            manifest["server_version_overridden"] = True
    drifted = check_golden(operator_mcp, inventory, golden)
    if drifted:
        raise RuntimeError(f"golden drift, refusing to start: {', '.join(drifted)}")
    limits = manifest.setdefault("limits", {})
    for client, _, driver in entries:
        limits[client] = {
            "timeout_s": (timeouts or {}).get(client, DEFAULT_TIMEOUT_S),
            "max_turns": getattr(driver, "max_turns", None),
        }
        if getattr(driver, "reasoning_effort", None):
            limits[client]["reasoning_effort"] = driver.reasoning_effort
    # Device names and scenario literals must stay readable for report/resume.
    allowed = {device.name for device in inventory}
    secrets = [
        token
        for token in (agent_token, getattr(operator_mcp, "token", None))
        if isinstance(token, str) and token
    ]
    for scenario in scenarios:
        allowed.update(scenario.get("expected_literals") or [])

    if agent_mcp is None:
        agent_mcp = MCPClient(agent_mcp_url, agent_token)
    bench = _Matrix(inventory, agent_mcp_url, agent_token, operator_mcp, agent_mcp,
                    hosts or {}, timeouts or {})  # fmt: skip
    try:
        _run_entries(manifest, entries, scenarios, inventory, bench, manifest_path,
                     allowed, secrets, should_continue)  # fmt: skip
    finally:
        _write(manifest, manifest_path, allowed, secrets)
    return manifest


def _run_entries(manifest, entries, scenarios, inventory, bench, manifest_path,
                 allowed, secrets, should_continue) -> None:  # fmt: skip
    """Run pending cells; set ``finished`` unless ``should_continue`` stopped it."""
    for client, model, driver in entries:
        pending = [
            (scenario, device)
            for scenario in scenarios
            for device in devices_for(scenario, inventory)
            if _find_cell(manifest, _key(client, model, scenario, device),
                          create=False).get("verdict") is None  # fmt: skip
        ]
        failure = None
        if pending and hasattr(driver, "warm_up"):
            failure = driver.warm_up(model)
        if failure:
            # Infra stop for this model only; a resume retries it.
            manifest.setdefault("notes", []).append(
                f"{client} {model}: not run, {failure}"
            )
            continue
        for scenario, device in pending:
            cell = _find_cell(manifest, _key(client, model, scenario, device))
            while (verdict := _verdict(cell)) is None:
                if should_continue is not None and not should_continue():
                    manifest["paused_at"] = _now()
                    return
                attempt_number = len(_counted(cell)) + 1
                bench.attempt(cell, scenario, device, driver, attempt_number)
                _write(manifest, manifest_path, allowed, secrets)
            cell["verdict"] = verdict
            cell["fails_before_pass"] = sum(
                a["outcome"] != "pass" for a in _counted(cell)
            )
    manifest["finished"] = _now()
