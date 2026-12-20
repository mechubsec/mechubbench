from mechubbench.drops.ledger import Row, load_ledger, row_key, save_ledger


def _row(key, date):
    return Row(
        key=key, date=date, lab="l", family="f", variant="v", gguf_repo="r/x",
        gguf_files=["a.gguf"], sha256=["ab"], quant="Q4", llama_build="b1",
        server_version="s1", skills_rev="k1", pass_mcp=3, pass_skills=None,
        total=5, speed={"tps": 1.5}, status="kept", manifests=["m"],
        downloaded_paths=["/p"], note=None,
    )


def test_ledger_round_trip_is_stable(tmp_path):
    path = tmp_path / "drops" / "ledger.json"
    rows = [_row("b", "2026-02-01"), _row("a", "2026-02-01"), _row("z", "2026-01-01")]
    save_ledger(path, rows)
    first = path.read_bytes()
    loaded = load_ledger(path)
    assert [r.key for r in loaded] == ["z", "a", "b"]
    save_ledger(path, loaded)
    assert path.read_bytes() == first


def test_load_missing_ledger_is_empty(tmp_path):
    assert load_ledger(tmp_path / "none.json") == []


def test_row_key_normalises_case():
    assert row_key("Qwen", "Qwen4", "35B-A3B") == "qwen/qwen4/35b-a3b"
