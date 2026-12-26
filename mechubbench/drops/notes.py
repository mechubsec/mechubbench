"""Deterministic notes and leaderboard for benchmarked drops.

Every number comes from a ledger row or a manifest and every failure
narrative quotes manifest fields verbatim; nothing here is model-written.
Cells with verdict ``infra_error`` are never presented as model failures.
"""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import datetime
from itertools import zip_longest
from pathlib import Path

from mechubbench.drops import PAUSED_ARMS, SKILLS_VERSIONS, UNGRADED_CELLS
from mechubbench.drops.ledger import Row
from mechubbench.matrix import _scrub

ARMS = (("hermes", "MCP-only", "pass_mcp"), ("hermes+skills", "Skills", "pass_skills"))
FINAL_MESSAGE_LIMIT = 300
TOOL_CALLS_SHOWN = 3
EXCLUDED_REASON_LIMIT = 300
_RANKED = ("reference", "kept")


def _passes(row: Row, field: str) -> str:
    """``passed/total`` for an arm, or ``not graded`` when it has no count."""
    value = getattr(row, field)
    return "not graded" if value is None else f"{value}/{row.total}"


def _skills_version(row: Row) -> str:
    """Recorded skills tag, else the known tag of ``skills_rev``, else its short sha."""
    return (
        row.skills_version
        or SKILLS_VERSIONS.get(row.skills_rev)
        or row.skills_rev[:7]
    )


def _speed(row: Row, field: str) -> str:
    """One speed figure as stored in the ledger, or ``n/a``."""
    value = (row.speed or {}).get(field)
    return "n/a" if value is None else str(value)


def _ranked(rows: list[Row]) -> list[Row]:
    """Reference/kept rows by skills passes then gen tok/s, then dropped rows."""

    def order(row: Row):
        return (
            -(row.pass_skills if row.pass_skills is not None else -1),
            -((row.speed or {}).get("gen_tps") or 0),
            row.key,
        )

    top = sorted((r for r in rows if r.status in _RANKED), key=order)
    return top + sorted((r for r in rows if r.status == "dropped"), key=order)


def note_name(key: str, date: str) -> str:
    """File name of a row's note under ``results/drops/notes/``."""
    return f"{date}-{key.replace('/', '-')}.md"


def _manifest_names(row: Row) -> list[str]:
    """Published raw-result file names (``results/drops/manifests/``)."""
    return [Path(manifest).name for manifest in row.manifests]


def _elapsed_s(row: Row) -> int | None:
    """Wall-clock seconds of both arms, ``started`` to ``finished`` less pauses.

    None unless the row has both arms' manifests, readable and timestamped.
    """
    if len(row.manifests) != len(ARMS):
        return None
    total = 0.0
    try:
        for path in row.manifests:
            manifest = json.loads(Path(path).read_text())
            start, end = (
                datetime.fromisoformat(manifest[field])
                for field in ("started", "finished")
            )
            paused = manifest.get("paused_s", PAUSED_ARMS.get(Path(path).name, 0))
            total += (end - start).total_seconds() - paused
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return round(total)


def _hours(seconds: int | None) -> str:
    """``5.6 h``, or ``-`` when unknown."""
    return "-" if seconds is None else f"{seconds / 3600:.1f} h"


def render_leaderboard(rows: list[Row]) -> str:
    """Markdown leaderboard; ``not_graded`` and ``pending`` rows are excluded.

    Links are relative to ``results/drops/``: the model to its note, and the
    raw results to the manifests its numbers come from.
    """
    lines = [
        "| Model | Quant | llama.cpp build | MCP-only | Skills | Skills version "
        "| Gen tok/s | Prompt tok/s | Time to test | Status | Date | Raw results |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for row in _ranked(rows):
        raw = " ".join(f"[{name}](manifests/{name})" for name in _manifest_names(row))
        lines.append(
            f"| [{row.key}](notes/{note_name(row.key, row.date)}) | {row.quant} "
            f"| {row.llama_build} | {_passes(row, 'pass_mcp')} "
            f"| {_passes(row, 'pass_skills')} | {_skills_version(row)} "
            f"| {_speed(row, 'gen_tps')} "
            f"| {_speed(row, 'prompt_tps')} | {_hours(_elapsed_s(row))} "
            f"| {row.status} | {row.date} | {raw or 'n/a'} |"
        )
    return "\n".join(lines) + "\n"


def leaderboard_json(rows: list[Row]) -> dict:
    """Site data: ranked rows with only publishable ledger fields."""
    ranked = _ranked(rows)
    return {
        "updated": max((r.date for r in ranked), default=""),
        "rows": [
            {
                "key": r.key,
                "date": r.date,
                "quant": r.quant,
                "status": r.status,
                "pass_mcp": r.pass_mcp,
                "pass_skills": r.pass_skills,
                "total": r.total,
                "gen_tps": (r.speed or {}).get("gen_tps"),
                "prompt_tps": (r.speed or {}).get("prompt_tps"),
                "elapsed_s": _elapsed_s(r),
                "gguf_repo": r.gguf_repo,
                "server_version": r.server_version,
                "skills_rev": r.skills_rev,
                "skills_version": _skills_version(r),
                "llama_build": r.llama_build,
                "manifests": _manifest_names(r),
            }
            for r in ranked
        ],
    }


def _failure_item(cell: dict, secrets: list[str]) -> str | None:
    """Markdown item for one failed cell, or None when it is not a model failure.

    Every quoted field is scrubbed before it is truncated, so a token that
    straddles the truncation boundary cannot leak a prefix.
    """
    if cell.get("verdict") in (None, "pass", "infra_error"):
        return None
    counted = [
        (attempt.get("n", position), attempt)
        for position, attempt in enumerate(cell.get("attempts", []), start=1)
        if attempt.get("outcome") != "infra_error"
    ]
    if not counted:
        return None
    number, attempt = counted[-1]
    arm = dict((c, label) for c, label, _ in ARMS).get(cell["client"], cell["client"])
    names = [
        _scrub(str(call["name"]), secrets) for call in attempt.get("tool_calls") or []
    ][-TOOL_CALLS_SHOWN:]
    reason = _scrub(str(attempt.get("reason", "")), secrets).replace("\n", "\n  ")
    device = _scrub(str(cell.get("device") or "n/a"), secrets)
    test = _scrub(str(cell["test"]), secrets)
    lines = [
        f"- **{test}** on {device} ({arm}, {cell['verdict']}, attempt {number})",
        f"  - judge reason: {reason}",
        f"  - last tool calls: {', '.join(names) if names else 'none'}",
    ]
    final = _scrub(str(attempt.get("final_message") or ""), secrets)
    lines += [f"  > {line}" for line in final[:FINAL_MESSAGE_LIMIT].splitlines()]
    return "\n".join(lines)


def _excluded_item(cell: dict, secrets: list[str]) -> str:
    """Markdown item naming an excluded cell and its last lab-error reason.

    Scrubbed before truncation, as in ``_failure_item``.
    """
    attempts = cell.get("attempts") or [{}]
    arm = dict((c, label) for c, label, _ in ARMS).get(cell["client"], cell["client"])
    reason = _scrub(str(attempts[-1].get("reason", "")), secrets).replace("\n", " ")
    device = _scrub(str(cell.get("device") or "n/a"), secrets)
    return (
        f"- **{_scrub(str(cell['test']), secrets)}** on {device} ({arm}): "
        f"{reason[:EXCLUDED_REASON_LIMIT]}"
    )


def _reasoning_effort(manifests: list[dict]) -> str:
    """The effort the runs recorded; runs before it was pinned record none."""
    efforts = {
        limits["reasoning_effort"]
        for manifest in manifests
        for limits in (manifest.get("limits") or {}).values()
        if isinstance(limits, dict) and limits.get("reasoning_effort")
    }
    return ", ".join(sorted(efforts)) or "not pinned (the chat template's default)"


def render_note(row: Row, manifests: list[dict], reference: Row, *,
                secrets: list[str]) -> str:  # fmt: skip
    """Per-model Markdown note; all quoted text is scrubbed of ``secrets``.

    Reference pass counts are the ones ``row`` was gated against when stored
    on it (``ref_*``), else the reference row's current counts.
    """
    if row.ref_total is not None:
        reference = replace(
            reference, pass_mcp=row.ref_pass_mcp,
            pass_skills=row.ref_pass_skills, total=row.ref_total,
        )  # fmt: skip
    lines = [
        f"# {row.key}",
        "",
        f"Date: {row.date}",
        "",
        "## Setup",
        "",
        f"- GGUF: {row.gguf_repo} ({row.quant})",
        *[
            f"  - {name} SHA-256 {sha}"
            for name, sha in zip_longest(row.gguf_files, row.sha256,
                                         fillvalue="not recorded")
        ],  # fmt: skip
        f"- llama.cpp build: {row.llama_build}",
        "- llama-swap launch flags: "
        + (f"`{row.launch_flags}`" if row.launch_flags else "not recorded"),
        f"- Server version: {row.server_version}",
        f"- Skills revision: {row.skills_rev}",
        f"- Reasoning effort: {_reasoning_effort(manifests)}",
        "",
        "## Results",
        "",
    ]
    is_reference = row.key == reference.key
    if is_reference:
        lines += ["This model is the reference every drop is gated against.", ""]
    for _, label, field in ARMS:
        compared = f" (reference {reference.key}: {_passes(reference, field)})"
        lines.append(
            f"- {label}: {_passes(row, field)}{'' if is_reference else compared}"
        )
    for label, field in (("Generation", "gen_tps"), ("Prompt", "prompt_tps")):
        compared = f" (reference {_speed(reference, field)})"
        lines.append(
            f"- {label}: {_speed(row, field)} tok/s"
            f"{'' if is_reference else compared}"
        )
    lines += [
        "",
        "## Where it failed",
        "",
    ]
    every_cell = [c for manifest in manifests for c in manifest.get("results", [])]
    ungraded = sorted({
        (c["test"], c.get("device")) for c in every_cell
        if (c.get("test"), c.get("device")) in UNGRADED_CELLS
    })  # fmt: skip
    cells = [
        c for c in every_cell if (c.get("test"), c.get("device")) not in UNGRADED_CELLS
    ]
    excluded = [
        _excluded_item(c, secrets) for c in cells if c.get("verdict") == "infra_error"
    ]
    items = [item for cell in cells if (item := _failure_item(cell, secrets))]
    empty = "No failed cells." if cells else "No graded cells."
    lines += items or [empty]
    lines += ["", f"{len(excluded)} cells excluded (lab error, not counted)."]
    lines += ["", *excluded] if excluded else []
    if ungraded:
        lines += ["", "Not graded for any model (Security Director Cloud manages "
                  "the device's policies):", ""]
        lines += [f"- **{test}** on {device}" for test, device in ungraded]
    return _scrub("\n".join(lines) + "\n", secrets)
