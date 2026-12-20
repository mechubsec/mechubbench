import pytest

from mechubbench.drops.gate import decide


@pytest.mark.parametrize(
    "cand,ref,rerun,want",
    [
        (10, 10, False, "keep"),
        (11, 10, False, "keep"),
        (9, 10, False, "rerun"),
        (8, 10, False, "rerun"),
        (7, 10, False, "drop"),
        (9, 10, True, "drop"),
        (10, 10, True, "keep"),
    ],
)
def test_decide(cand, ref, rerun, want):
    assert decide(cand, ref, rerun) == want
