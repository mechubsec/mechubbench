"""Deterministic notes and leaderboard for benchmarked drops.

Every number comes from a ledger row or a manifest and every failure
narrative quotes manifest fields verbatim; nothing here is model-written.
Cells with verdict ``infra_error`` are never presented as model failures.
"""

from __future__ import annotations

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


def render_leaderboard(rows: list[Row]) -> str:
    """Markdown leaderboard; ``not_graded`` and ``pending`` rows are excluded."""
    lines = [
        "| Model | Quant | MCP-only | Skills | Gen tok/s | Prompt tok/s "
        "| Status | Date |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for row in _ranked(rows):
        lines.append(
            f"| {row.key} | {row.quant} | {_passes(row, 'pass_mcp')} "
            f"| {_passes(row, 'pass_skills')} | {_speed(row, 'gen_tps')} "
            f"| {_speed(row, 'prompt_tps')} | {row.status} | {row.date} |"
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
            }
            for r in ranked
        ],
    }


def _failure_item(cell: dict) -> str | None:
    """Markdown item for one failed cell, or None when it is not a model failure."""
    if cell.get("verdict") in (None, "pass", "infra_error"):
        return None
    counted = [a for a in cell.get("attempts", []) if a.get("outcome") != "infra_error"]
    if not counted:
        return None
    attempt = counted[-1]
    arm = dict((c, label) for c, label, _ in ARMS).get(cell["client"], cell["client"])
    names = [call["name"] for call in attempt.get("tool_calls") or []][
        -TOOL_CALLS_SHOWN:
    ]
    reason = str(attempt.get("reason", "")).replace("\n", "\n  ")
    lines = [
        f"- **{cell['test']}** on {cell.get('device') or 'n/a'} "
        f"({arm}, {cell['verdict']})",
        f"  - judge reason: {reason}",
        f"  - last tool calls: {', '.join(names) if names else 'none'}",
    ]
    final = str(attempt.get("final_message") or "")[:FINAL_MESSAGE_LIMIT]
    lines += [f"  > {line}" for line in final.splitlines()]
    return "\n".join(lines)


def render_note(row: Row, manifests: list[dict], reference: Row,
                secrets: list[str] | None = None) -> str:  # fmt: skip
    """Per-model Markdown note; all text is scrubbed of ``secrets``."""
    lines = [
        f"# {row.key}",
        "",
        f"Date: {row.date}",
        "",
        "## Setup",
        "",
        f"- GGUF: {row.gguf_repo} ({row.quant})",
        f"- llama.cpp build: {row.llama_build}",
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
    items = [
        item
        for manifest in manifests
        for cell in manifest.get("results", [])
        if (item := _failure_item(cell))
    ]
    lines += items or [
        "No failed cells. Cells with infra errors are excluded, not counted."
    ]
    return _scrub("\n".join(lines) + "\n", secrets or [])
