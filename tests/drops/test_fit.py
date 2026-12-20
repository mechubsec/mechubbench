from mechubbench.drops.fit import pick_quant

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
