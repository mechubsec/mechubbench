"""Results ledger for benchmarked model drops (results/drops/ledger.json)."""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Literal

Status = Literal["reference", "kept", "dropped", "not_graded", "pending"]
PUBLISHED = ("reference", "kept", "dropped")  # statuses that appear in public files


@dataclass
class Row:
    """One benchmarked model variant."""

    key: str
    date: str
    lab: str
    family: str
    variant: str
    gguf_repo: str
    gguf_files: list[str]
    sha256: list[str]
    quant: str
    llama_build: str
    server_version: str
    skills_rev: str
    pass_mcp: int | None
    pass_skills: int | None
    total: int
    speed: dict | None
    status: Status
    manifests: list[str]
    downloaded_paths: list[str]
    note: str | None
    # Added after the first ledgers; the defaults keep older rows loadable.
    launch_flags: str = ""  # llama-swap cmd after the binary (paths cut to names)
    ref_pass_mcp: int | None = None  # reference counts this row was gated against
    ref_pass_skills: int | None = None
    ref_total: int | None = None
    skills_version: str = ""  # ``git describe --tags`` at run time


def row_key(lab: str, family: str, variant: str) -> str:
    """Return the lower-case ``lab/family/variant`` ledger key."""
    return f"{lab}/{family}/{variant}".lower()


def load_ledger(path: Path) -> list[Row]:
    """Load the ledger; a missing file is an empty ledger."""
    path = Path(path)
    if not path.exists():
        return []
    return [Row(**entry) for entry in json.loads(path.read_text())]


def save_ledger(path: Path, rows: list[Row]) -> None:
    """Atomically write rows sorted by date then key as stable, indented JSON."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    ordered = sorted(rows, key=lambda row: (row.date, row.key))
    payload = [asdict(row) for row in ordered]
    staging = path.with_name(f".{path.name}.tmp")
    staging.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n")
    os.replace(staging, path)  # atomic: the ledger holds the paths used for deletion
