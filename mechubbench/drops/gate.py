"""Qwen4 reference gate for a candidate model."""

from __future__ import annotations

from typing import Literal

Decision = Literal["keep", "drop", "rerun"]

# Qwen4 runs of one setup scored 8-11 skills passes: a shortfall under
# this is noise, not evidence the candidate is worse.
NOISE_MARGIN = 3
MAX_RERUN_SHORTFALL = 4


def decide(candidate: int, reference: int, rerun_done: bool) -> Decision:
    """Gate a candidate's pass count against the reference.

    Under NOISE_MARGIN below keeps; 3-4 below reruns once (then drops
    unless back under the margin); more drops.
    """
    shortfall = reference - candidate
    if shortfall < NOISE_MARGIN:
        return "keep"
    if shortfall > MAX_RERUN_SHORTFALL or rerun_done:
        return "drop"
    return "rerun"
