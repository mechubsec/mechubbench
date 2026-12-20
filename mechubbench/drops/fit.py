"""Pick the best GGUF quant that fits the unified-memory budget."""

from __future__ import annotations

import re
from dataclasses import dataclass

QUANT_ORDER = [
    "BF16", "F16", "UD-Q8_K_XL", "Q8_0", "UD-Q6_K_XL", "Q6_K",
    "UD-Q5_K_XL", "Q5_K_M", "UD-Q4_K_XL", "Q4_K_M", "IQ4_XS",
]  # fmt: skip

# 100 GiB leaves room for >= 64K context in 124 GB.
DEFAULT_BUDGET_BYTES = 100 * 2**30

_QUANT_TOKEN = re.compile(
    r"(?<![A-Za-z0-9])("
    + "|".join(sorted(QUANT_ORDER, key=len, reverse=True))
    + r")(?![A-Za-z0-9_])",
    re.IGNORECASE,
)


@dataclass
class Pick:
    """A chosen quant: its GGUF files and their total size."""

    quant: str
    files: list[str]
    total_bytes: int


def quant_of(path: str) -> str | None:
    """Return the quant token found in a directory or file name, if any."""
    match = _QUANT_TOKEN.search(path)
    return match.group(1).upper() if match else None


def pick_quant(
    files: list[tuple[str, int]], budget_bytes: int = DEFAULT_BUDGET_BYTES
) -> Pick | None:
    """Return the highest-quality quant whose GGUF files total within budget."""
    by_quant: dict[str, list[tuple[str, int]]] = {}
    for path, size in files:
        name = path.rsplit("/", 1)[-1].lower()
        if not name.endswith(".gguf") or name.startswith("mmproj"):
            continue
        quant = quant_of(path)
        if quant:
            by_quant.setdefault(quant, []).append((path, size))
    for quant in QUANT_ORDER:
        group = by_quant.get(quant)
        if not group:
            continue
        total = sum(size for _, size in group)
        if total <= budget_bytes:
            return Pick(quant, sorted(path for path, _ in group), total)
    return None
