"""Qwen4 reference gate for a candidate model."""

from __future__ import annotations

from typing import Literal

Decision = Literal["keep", "drop", "rerun"]

MAX_RERUN_SHORTFALL = 2


def decide(candidate: int, reference: int, rerun_done: bool) -> Decision:
    """Gate a candidate's pass count against the reference.

    Equal or better keeps; 1-2 below reruns once (then drops); more drops.
    """
    shortfall = reference - candidate
    if shortfall <= 0:
        return "keep"
    if shortfall > MAX_RERUN_SHORTFALL or rerun_done:
        return "drop"
    return "rerun"
