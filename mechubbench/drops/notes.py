"""Deterministic notes and leaderboard for benchmarked drops.

Every number comes from a ledger row or a manifest and every failure
narrative quotes manifest fields verbatim; nothing here is model-written.
Cells with verdict ``infra_error`` are never presented as model failures.
"""

from __future__ import annotations

from dataclasses import replace
from itertools import zip_longest
from pathlib import Path

from mechubbench.drops.ledger import Row
from mechubbench.matrix import _scrub

ARMS = (("hermes", "MCP-only", "pass_mcp"), ("hermes+skills", "Skills", "pass_skills"))
FINAL_MESSAGE_LIMIT = 300
TOOL_CALLS_SHOWN = 3
_RANKED = ("reference", "kept")


def _passes(row: Row, field: str) -> str:
    """``passed/total`` for an arm, or ``not graded`` when it has no count."""
    value = getattr(row, field)
    return "not graded" if value is None else f"{value}/{row.total}"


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


def render_leaderboard(rows: list[Row]) -> str:
    """Markdown leaderboard; ``not_graded`` and ``pending`` rows are excluded.

    Links are relative to ``results/drops/``: the model to its note, and the
    raw results to the manifests its numbers come from.
    """
    lines = [
        "| Model | Quant | llama.cpp build | MCP-only | Skills | Gen tok/s "
        "| Prompt tok/s | Status | Date | Raw results |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for row in _ranked(rows):
        raw = " ".join(f"[{name}](manifests/{name})" for name in _manifest_names(row))
        lines.append(
            f"| [{row.key}](notes/{note_name(row.key, row.date)}) | {row.quant} "
            f"| {row.llama_build} | {_passes(row, 'pass_mcp')} "
            f"| {_passes(row, 'pass_skills')} | {_speed(row, 'gen_tps')} "
            f"| {_speed(row, 'prompt_tps')} | {row.status} | {row.date} "
            f"| {raw or 'n/a'} |"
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
                "gguf_repo": r.gguf_repo,
                "server_version": r.server_version,
                "skills_rev": r.skills_rev,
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
        "",
        "## Results",
        "",
    ]
    for _, label, field in ARMS:
        lines.append(
            f"- {label}: {_passes(row, field)} (reference {reference.key}: "
            f"{_passes(reference, field)})"
        )
    lines += [
        f"- Generation: {_speed(row, 'gen_tps')} tok/s "
        f"(reference {_speed(reference, 'gen_tps')})",
        f"- Prompt: {_speed(row, 'prompt_tps')} tok/s "
        f"(reference {_speed(reference, 'prompt_tps')})",
        "",
        "## Where it failed",
        "",
    ]
    cells = [c for manifest in manifests for c in manifest.get("results", [])]
    excluded = sum(1 for cell in cells if cell.get("verdict") == "infra_error")
    items = [item for cell in cells if (item := _failure_item(cell, secrets))]
    empty = "No failed cells." if cells else "No graded cells."
    lines += items or [empty]
    lines += ["", f"{excluded} cells excluded (lab error)."]
    return _scrub("\n".join(lines) + "\n", secrets)
