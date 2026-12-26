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


def test_save_ledger_is_atomic(tmp_path, monkeypatch):
    import os

    path = tmp_path / "ledger.json"
    save_ledger(path, [_row("a", "2026-01-01")])
    before = path.read_bytes()
    replaced = []
    real_replace = os.replace

    def spy(src, dst):
        replaced.append((src, dst))
        real_replace(src, dst)

    monkeypatch.setattr(os, "replace", spy)
    save_ledger(path, [_row("b", "2026-01-02")])
    assert replaced and replaced[0][1] == path
    assert path.read_bytes() != before
    assert [p.name for p in tmp_path.iterdir()] == ["ledger.json"]


def test_old_rows_without_new_fields_still_load(tmp_path):
    import json
    from dataclasses import asdict

    old = asdict(_row("a", "2026-01-01"))
    for new_field in (
        "launch_flags", "ref_pass_mcp", "ref_pass_skills", "ref_total",
        "skills_version",
    ):
        old.pop(new_field, None)
    path = tmp_path / "ledger.json"
    path.write_text(json.dumps([old]))
    [row] = load_ledger(path)
    assert row.launch_flags == ""
    assert row.skills_version == ""
    assert (row.ref_pass_mcp, row.ref_pass_skills, row.ref_total) == (None, None, None)
