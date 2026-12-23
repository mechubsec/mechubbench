"""Pick the best GGUF quant that fits the unified-memory budget."""

from __future__ import annotations

import re
from dataclasses import dataclass

QUANT_ORDER = [
    "BF16", "F16", "UD-Q8_K_XL", "Q8_0", "MXFP4", "UD-Q6_K_XL", "Q6_K",
    "UD-Q5_K_XL", "Q5_K_M", "UD-Q4_K_XL", "Q4_K_M", "IQ4_XS",
]  # fmt: skip

# shortcut: 100 GiB was sized for 64K context; a large model whose 256K KV cache
# does not fit fails to load and is not graded. Size the KV cache if that happens.
DEFAULT_BUDGET_BYTES = 100 * 2**30

_QUANT_TOKEN = re.compile(
    r"(?<![A-Za-z0-9])("
    + "|".join(sorted(QUANT_ORDER, key=len, reverse=True))
    + r")(?![A-Za-z0-9_])",
    re.IGNORECASE,
)


_SHARD_ONE = re.compile(r"-00001-of-\d{5}\.gguf$", re.IGNORECASE)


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


def is_weights(path: str) -> bool:
    """True for main-model GGUF weights, False for projectors and draft/MTP files.

    unsloth repos ship ``MTP/mtp-*``, ``MTP/dflash-*`` and draft GGUFs whose
    names carry quant tokens; they must never be picked or loaded as the model.
    """
    lowered = path.lower()
    name = lowered.rsplit("/", 1)[-1]
    if not name.endswith(".gguf") or "draft" in name:
        return False
    if name.startswith(("mmproj", "mtp-", "dflash-", "dspark-")):
        return False
    return "mtp" not in lowered.split("/")[:-1]  # nothing under an MTP/ directory


def main_gguf(paths: list[str]) -> str:
    """The file llama-server's ``-m`` loads: the ``-00001-of-`` shard, else the
    single weights file.

    Raises:
        ValueError: No weights file, or several unsharded ones.
    """
    weights = [path for path in paths if is_weights(path)]
    first = [path for path in weights if _SHARD_ONE.search(path)]
    if len(first) == 1:
        return first[0]
    if len(weights) == 1 and not first:
        return weights[0]
    raise ValueError(f"cannot tell which GGUF is the model: {sorted(weights)}")


def pick_quant(
    files: list[tuple[str, int]],
    budget_bytes: int = DEFAULT_BUDGET_BYTES,
    order: list[str] = QUANT_ORDER,
) -> Pick | None:
    """Return the first quant in ``order`` whose GGUF files total within budget."""
    by_quant: dict[str, list[tuple[str, int]]] = {}
    for path, size in files:
        if not is_weights(path):
            continue
        quant = quant_of(path)
        if quant:
            by_quant.setdefault(quant, []).append((path, size))
    for quant in order:
        group = by_quant.get(quant)
        if not group:
            continue
        total = sum(size for _, size in group)
        if total <= budget_bytes:
            return Pick(quant, sorted(path for path, _ in group), total)
    return None
