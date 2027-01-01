import pytest

from mechubbench.drops.fit import QUANT_ORDER, main_gguf, pick_quant

GIB = 2**30


def test_pick_quant_largest_that_fits():
    files = [
        ("Q8_0/m-00001-of-00002.gguf", 60 * GIB),
        ("Q8_0/m-00002-of-00002.gguf", 50 * GIB),
        ("UD-Q6_K_XL/m.gguf", 95 * GIB),
        ("Q4_K_M/m.gguf", 70 * GIB),
    ]
    assert pick_quant(files).quant == "UD-Q6_K_XL"


def test_pick_quant_sums_splits_and_ignores_mmproj():
    files = [
        ("UD-Q8_K_XL/m-00001-of-00002.gguf", 20 * GIB),
        ("UD-Q8_K_XL/m-00002-of-00002.gguf", 16 * GIB),
        ("mmproj-F16.gguf", 2 * GIB),
        ("README.md", 10),
    ]
    pick = pick_quant(files)
    assert pick.quant == "UD-Q8_K_XL"
    assert pick.total_bytes == 36 * GIB
    assert len(pick.files) == 2


def test_pick_quant_flat_names():
    pick = pick_quant([("Name-Q4_K_M.gguf", GIB), ("Name-UD-Q4_K_XL.gguf", 2 * GIB)])
    assert pick.quant == "UD-Q4_K_XL"


def test_pick_quant_none_when_nothing_fits():
    assert pick_quant([("Q4_K_M/m.gguf", 101 * GIB)]) is None


def test_pick_quant_budget_is_inclusive_to_the_byte():
    shards = [
        ("Q8_0/m-00001-of-00002.gguf", 6 * GIB),
        ("Q8_0/m-00002-of-00002.gguf", 4 * GIB),
    ]
    smaller = ("Q4_K_M/m.gguf", 5 * GIB)
    assert pick_quant([*shards, smaller], budget_bytes=10 * GIB).quant == "Q8_0"
    assert pick_quant([*shards, smaller], budget_bytes=10 * GIB - 1).quant == "Q4_K_M"


# unsloth/Qwen4-35B-A3B-GGUF ships draft/MTP GGUFs carrying quant tokens next to
# the real weights (verified live 2026-12-20; the middle of each name is elided
# in the finding, so these names are representative).
UNSLOTH_QWEN4_TREE = [
    ("MTP/dflash-Qwen4-35B-A3B-Q8_0.gguf", 1 * GIB),
    ("MTP/mtp-Qwen4-35B-A3B-Q6_K.gguf", 1 * GIB),
    ("MTP/dflash-Qwen4-35B-A3B-Q4_K_M.gguf", 1 * GIB),
    ("Qwen4-35B-A3B-Q8_0.gguf", 37 * GIB),
    ("Qwen4-35B-A3B-Q6_K.gguf", 29 * GIB),
    ("Qwen4-35B-A3B-Q4_K_M.gguf", 21 * GIB),
    ("UD-Q8_K_XL/Qwen4-35B-A3B-UD-Q8_K_XL-00001-of-00002.gguf", 30 * GIB),
    ("UD-Q8_K_XL/Qwen4-35B-A3B-UD-Q8_K_XL-00002-of-00002.gguf", 18 * GIB),
    ("mmproj-F16.gguf", 1 * GIB),
    ("README.md", 10),
]


def test_pick_quant_excludes_mtp_and_draft_ggufs():
    pick = pick_quant(UNSLOTH_QWEN4_TREE, budget_bytes=40 * GIB)
    assert pick.quant == "Q8_0"
    assert pick.files == ["Qwen4-35B-A3B-Q8_0.gguf"]
    assert pick.total_bytes == 37 * GIB
    q6 = pick_quant(UNSLOTH_QWEN4_TREE, budget_bytes=30 * GIB)
    assert q6.files == ["Qwen4-35B-A3B-Q6_K.gguf"]
    drafts = [("m-Q8_0.gguf", GIB), ("Model-draft-Q8_0.gguf", GIB)]
    assert pick_quant(drafts).files == ["m-Q8_0.gguf"]


def test_main_gguf_is_first_shard_or_single_file():
    pick = pick_quant(UNSLOTH_QWEN4_TREE)
    assert pick.quant == "UD-Q8_K_XL"
    assert main_gguf(pick.files) == pick.files[0]
    shards = [
        "/d/MTP/dflash-x-Q8_0.gguf",
        "/d/UD-Q8_K_XL/x-UD-Q8_K_XL-00002-of-00002.gguf",
        "/d/UD-Q8_K_XL/x-UD-Q8_K_XL-00001-of-00002.gguf",
    ]
    assert main_gguf(shards) == "/d/UD-Q8_K_XL/x-UD-Q8_K_XL-00001-of-00002.gguf"
    old_row = ["/d/MTP/mtp-x-Q8_0.gguf", "/d/x-Q8_0.gguf"]  # pre-fix downloads
    assert main_gguf(old_row) == "/d/x-Q8_0.gguf"
    with pytest.raises(ValueError):
        main_gguf(["/d/a-Q8_0.gguf", "/d/b-Q8_0.gguf"])
    with pytest.raises(ValueError):
        main_gguf(["/d/MTP/mtp-x-Q8_0.gguf"])


def test_mxfp4_ranks_between_q8_0_and_ud_q6_k_xl():
    assert QUANT_ORDER.index("Q8_0") + 1 == QUANT_ORDER.index("MXFP4")
    assert QUANT_ORDER.index("MXFP4") + 1 == QUANT_ORDER.index("UD-Q6_K_XL")
    gpt_oss = [  # gpt-oss ships only MXFP4
        ("gpt-oss-120b-mxfp4-00001-of-00003.gguf", 30 * GIB),
        ("gpt-oss-120b-mxfp4-00002-of-00003.gguf", 30 * GIB),
        ("gpt-oss-120b-mxfp4-00003-of-00003.gguf", 3 * GIB),
    ]
    pick = pick_quant(gpt_oss)
    assert pick.quant == "MXFP4" and len(pick.files) == 3
    assert pick_quant(gpt_oss + [("x-UD-Q6_K_XL.gguf", GIB)]).quant == "MXFP4"


def test_dspark_draft_is_not_the_model():
    # ggml-org/DeepSeek-V4.1-Flash-1214-GGUF: the 7.9 GiB dspark BF16 is a draft
    # head; the model is 300+ GiB of Q2_K shards and must not fit.
    files = [
        ("dspark-DeepSeek-V4.1-Flash-1214-BF16.gguf", 8 * GIB),
        ("DeepSeek-V4.1-Flash-1214-Q2_K-00001-of-00002.gguf", 150 * GIB),
        ("DeepSeek-V4.1-Flash-1214-Q2_K-00002-of-00002.gguf", 160 * GIB),
    ]
    assert pick_quant(files) is None


def test_pick_quant_order_forces_one_quant():
    files = [("m-BF16.gguf", 52 * GIB), ("m-Q8_0.gguf", 28 * GIB)]
    assert pick_quant(files).quant == "BF16"
    assert pick_quant(files, order=["Q8_0"]).files == ["m-Q8_0.gguf"]
    assert pick_quant(files, order=["Q6_K"]) is None
