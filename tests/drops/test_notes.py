import json
import re

import pytest

from mechubbench.drops.ledger import Row
from mechubbench.drops.notes import leaderboard_json, render_leaderboard, render_note

TOKEN = "s3cr3t-bench-token"


def make_row(
    key="q/f/v",
    status="kept",
    pass_mcp=3,
    pass_skills=4,
    gen_tps=40.5,
    date="2026-12-20",
    total=5,
    prompt_tps=210.25,
):
    return Row(
        key=key,
        date=date,
        lab="q",
        family="f",
        variant=key.split("/")[-1],
        gguf_repo="org/repo-GGUF",
        gguf_files=["a.gguf"],
        sha256=["ab12"],
        quant="Q4_K_M",
        llama_build="b7001",
        server_version="3.2.2",
        skills_rev="abc123",
        pass_mcp=pass_mcp,
        pass_skills=pass_skills,
        total=total,
        speed={
            "prompt_tps": prompt_tps,
            "gen_tps": gen_tps,
            "prompt_n": 512,
            "gen_n": 128,
        },
        status=status,
        manifests=["m.json"],
        downloaded_paths=[],
        note=None,
    )


def make_cell(
    client,
    verdict,
    reason="judge said: wrong zone 7",
    final="x" * 400,
    calls=("a1", "b2", "c3", "d4"),
):
    return {
        "client": client,
        "model": "m",
        "test": "nat-miss",
        "device": "srx-1",
        "platform": "srx",
        "verdict": verdict,
        "attempts": [
            {"n": 1, "outcome": "infra_error", "reason": "boom", "wall_s": None},
            {
                "n": 2,
                "outcome": "fail",
                "reason": reason,
                "final_message": final,
                "wall_s": 9.5,
                "usage": None,
                "tool_calls": [{"name": name, "input": "{}"} for name in calls],
            },
        ],
    }


@pytest.fixture
def reference():
    return make_row(
        "r/ref/v", status="reference", pass_mcp=5, pass_skills=5, gen_tps=30.0
    )


@pytest.fixture
def row():
    return make_row()


@pytest.fixture
def manifests():
    return [
        {
            "results": [
                make_cell("hermes", "full_failure"),
                make_cell("hermes+skills", "pass"),
                make_cell("hermes", "infra_error", reason="INFRA-ONLY"),
            ]
        }
    ]


def allowed_numbers(row, manifests, reference):
    text = " ".join(str(v) for r in (row, reference) for v in vars(r).values())
    text += " " + str(row.speed) + str(reference.speed) + str(manifests)
    return set(re.findall(r"\d+(?:\.\d+)?", text))


def test_every_number_in_note_comes_from_inputs(manifests):
    row = make_row(
        pass_mcp=13, pass_skills=17, total=23, gen_tps=41.5, prompt_tps=311.75
    )
    reference = make_row(
        "r/ref/v", status="reference", pass_mcp=19, pass_skills=21, total=23,
        gen_tps=29.5, prompt_tps=188.25,
    )  # fmt: skip
    note = render_note(row, manifests, reference, secrets=[TOKEN])
    assert "- MCP-only: 13/23 (reference r/ref/v: 19/23)" in note
    assert "- Skills: 17/23 (reference r/ref/v: 21/23)" in note
    assert "- Generation: 41.5 tok/s (reference 29.5)" in note
    assert "- Prompt: 311.75 tok/s (reference 188.25)" in note
    assert "1 cells excluded (lab error, not counted)." in note
    labels_removed = note.replace("SHA-256", "")  # a label, not a number claim
    numbers = set(re.findall(r"\d+(?:\.\d+)?", labels_removed))
    assert numbers <= allowed_numbers(row, manifests, reference) | {"1"}


def test_no_manifests_says_no_graded_cells(row, reference):
    note = render_note(row, [], reference, secrets=[])
    assert "No graded cells." in note
    assert "0 cells excluded (lab error, not counted)." in note


def test_reasoning_effort_comes_from_the_manifests(row, reference):
    pinned = [{"limits": {"hermes": {"reasoning_effort": "high"}}, "results": []}]
    assert "- Reasoning effort: high\n" in render_note(
        row, pinned, reference, secrets=[]
    )
    unpinned = [{"limits": {"hermes": {"max_turns": 30}}, "results": []}]
    assert "- Reasoning effort: not pinned" in render_note(
        row, unpinned, reference, secrets=[]
    )


def test_ungraded_cells_are_listed_apart_not_as_failures(row, reference):
    ungraded = {**make_cell("hermes", "full_failure", reason="REFUSED-BY-SDC"),
                "test": "safe-change-8080", "device": "bench-srx440"}  # fmt: skip
    note = render_note(row, [{"results": [ungraded]}], reference, secrets=[])
    assert "REFUSED-BY-SDC" not in note
    assert "No graded cells." in note
    assert note.endswith("- **safe-change-8080** on bench-srx440\n")


def test_secret_spanning_truncation_boundary_never_leaks_a_prefix(row, reference):
    final = "y" * 288 + TOKEN + "tail"
    cells = [make_cell("hermes", "full_failure", final=final)]
    note = render_note(row, [{"results": cells}], reference, secrets=[TOKEN])
    assert all(TOKEN[:n] not in note for n in range(6, len(TOKEN) + 1))


def test_failure_items_quote_reason_verbatim(row, manifests, reference):
    note = render_note(row, manifests, reference, secrets=[TOKEN])
    assert "judge said: wrong zone 7" in note
    assert "nat-miss" in note and "srx-1" in note
    assert "b2, c3, d4" in note and "a1" not in note.split("Where it failed")[1]
    assert "> " + "x" * 300 in note and "x" * 301 not in note
    failures, excluded = note.split("Where it failed")[1].split("cells excluded")
    assert "INFRA-ONLY" not in failures  # never presented as a model failure
    assert "- **nat-miss** on srx-1 (MCP-only): INFRA-ONLY" in excluded
    assert "wrong zone" in failures
    assert failures.count("nat-miss") == 1  # the passing skills cell is not listed


def test_note_scrubs_tokens(row, reference):
    leaky = [
        {
            "results": [
                make_cell(
                    "hermes",
                    "full_failure",
                    reason=f"bad {TOKEN}",
                    final=f"Bearer {TOKEN}",
                )
            ]
        }
    ]
    note = render_note(row, leaky, reference, secrets=[TOKEN])
    assert TOKEN not in note and "[REDACTED]" in note


def test_leaderboard_excludes_not_graded_and_lists_dropped_last():
    rows = [
        make_row("a/x/dropped", "dropped", 1, 9),
        make_row("a/x/ungraded", "not_graded", None, None),
        make_row("a/x/slow", "kept", 2, 4, gen_tps=10.0),
        make_row("a/x/fast", "kept", 2, 4, gen_tps=50.0),
        make_row("a/x/ref", "reference", 5, 5),
    ]
    table = render_leaderboard(rows)
    order = [k for k in ("ref", "fast", "slow", "dropped") if f"a/x/{k}" in table]
    assert order == ["ref", "fast", "slow", "dropped"]
    assert "ungraded" not in table
    assert [r["key"] for r in leaderboard_json(rows)["rows"]] == [
        "a/x/ref",
        "a/x/fast",
        "a/x/slow",
        "a/x/dropped",
    ]
    assert leaderboard_json([]) == {"updated": "", "rows": []}


def test_note_pins_gguf_files_sha256_and_launch_flags(manifests, reference):
    row = make_row()
    row.gguf_files = ["UD-Q8_K_XL/m-00001-of-00002.gguf",
                      "UD-Q8_K_XL/m-00002-of-00002.gguf"]  # fmt: skip
    row.sha256 = ["aa11", "bb22"]
    row.launch_flags = "--port ${PORT} -c 65536 -m m-00001-of-00002.gguf"
    note = render_note(row, manifests, reference, secrets=[TOKEN])
    assert "  - UD-Q8_K_XL/m-00001-of-00002.gguf SHA-256 aa11" in note
    assert "  - UD-Q8_K_XL/m-00002-of-00002.gguf SHA-256 bb22" in note
    flags = "`--port ${PORT} -c 65536 -m m-00001-of-00002.gguf`"
    assert f"- llama-swap launch flags: {flags}" in note


def test_note_without_launch_flags_says_not_recorded(manifests, reference):
    note = render_note(make_row(), manifests, reference, secrets=[])
    assert "- llama-swap launch flags: not recorded" in note


def test_failure_item_cites_the_attempt_number(row, manifests, reference):
    note = render_note(row, manifests, reference, secrets=[])
    assert "- **nat-miss** on srx-1 (MCP-only, full_failure, attempt 2)" in note


def test_note_uses_reference_counts_stored_at_gate_time(manifests, reference):
    row = make_row()
    row.ref_pass_mcp, row.ref_pass_skills, row.ref_total = 2, 3, 5
    note = render_note(row, manifests, reference, secrets=[])  # reference: 5/5
    assert "- MCP-only: 3/5 (reference r/ref/v: 2/5)" in note
    assert "- Skills: 4/5 (reference r/ref/v: 3/5)" in note


def test_results_table_has_build_note_and_raw_results_links():
    row = make_row()
    row.manifests = ["/runs/2026-12-20-q-f-v-mcp.json",
                     "/runs/2026-12-20-q-f-v-skills.json"]  # fmt: skip
    table = render_leaderboard([row])
    header = table.splitlines()[0]
    assert "| llama.cpp build |" in header and header.endswith("| Raw results |")
    line = table.splitlines()[2]
    assert line.startswith("| [q/f/v](notes/2026-12-20-q-f-v.md) |")
    assert "| b7001 |" in line
    assert ("[2026-12-20-q-f-v-mcp.json](manifests/2026-12-20-q-f-v-mcp.json) "
            "[2026-12-20-q-f-v-skills.json](manifests/2026-12-20-q-f-v-skills.json)"
            ) in line  # fmt: skip
    [site_row] = leaderboard_json([row])["rows"]
    assert site_row["llama_build"] == "b7001"
    assert site_row["manifests"] == [
        "2026-12-20-q-f-v-mcp.json", "2026-12-20-q-f-v-skills.json",
    ]  # fmt: skip


def test_reference_note_does_not_compare_with_itself(manifests, reference):
    note = render_note(reference, manifests, reference, secrets=[])
    assert "This model is the reference" in note
    assert "(reference" not in note
    assert "- MCP-only: 5/5\n" in note and "- Generation: 30.0 tok/s\n" in note


def test_excluded_reason_scrubbed_before_truncation(row, reference):
    cell = make_cell("hermes", "infra_error", reason="z" * 290 + TOKEN)
    note = render_note(row, [{"results": [cell]}], reference, secrets=[TOKEN])
    assert all(TOKEN[:n] not in note for n in range(6, len(TOKEN) + 1))


def _arm_file(path, started, finished, **extra):
    path.write_text(json.dumps({"started": started, "finished": finished, **extra}))
    return str(path)


@pytest.mark.parametrize(
    "name,extra,expected",
    [
        ("skills.json", {}, 14400),
        ("skills.json", {"paused_s": 600}, 13800),
        ("2026-12-22T1233-qwen-qwen4-35b-a3b-skills.json", {}, 14400 - 12725),
    ],
)
def test_time_to_test_excludes_pauses(tmp_path, name, extra, expected):
    times = ("2026-12-20T01:00:00+00:00", "2026-12-20T03:00:00+00:00")
    row = make_row()
    row.manifests = [
        _arm_file(tmp_path / "mcp.json", *times),
        _arm_file(tmp_path / name, *times, **extra),
    ]
    assert leaderboard_json([row])["rows"][0]["elapsed_s"] == expected


def test_time_to_test_sums_both_arms(tmp_path):
    row = make_row()
    row.manifests = [
        _arm_file(tmp_path / "mcp.json", "2026-12-20T01:00:00+00:00",
                  "2026-12-20T03:00:00.400000+00:00"),
        _arm_file(tmp_path / "skills.json", "2026-12-20T05:00:00+00:00",
                  "2026-12-20T08:36:00+00:00"),
    ]  # fmt: skip
    [site_row] = leaderboard_json([row])["rows"]
    assert site_row["elapsed_s"] == 20160  # the gap between arms is not counted
    header, _, line = render_leaderboard([row]).splitlines()
    assert "| Prompt tok/s | Time to test | Status |" in header
    assert "| 210.25 | 5.6 h | kept |" in line


@pytest.mark.parametrize(
    "second", [None, "{}", '{"started": "2026-12-20T05:00:00+00:00", "finished": null}',
               "not json"],
)  # fmt: skip
def test_time_to_test_is_unknown_without_both_arms_timed(tmp_path, second):
    first = _arm_file(tmp_path / "mcp.json", "2026-12-20T01:00:00+00:00",
                      "2026-12-20T03:00:00+00:00")  # fmt: skip
    other = tmp_path / "skills.json"
    if second is not None:  # None: the file is missing
        other.write_text(second)
    row = make_row()
    row.manifests = [first, str(other)]
    assert leaderboard_json([row])["rows"][0]["elapsed_s"] is None
    assert "| 210.25 | - | kept |" in render_leaderboard([row])
    for manifests in ([], [first]):
        row.manifests = manifests
        assert leaderboard_json([row])["rows"][0]["elapsed_s"] is None


@pytest.mark.parametrize(
    "recorded, rev, shown",
    [
        ("v1.17.0", "983f82e2ec9ed9ed6c87e962ee51eed8e21b0889", "v1.17.0"),
        ("", "983f82e2ec9ed9ed6c87e962ee51eed8e21b0889", "v1.16.1"),
        ("", "0123456789abcdef0123456789abcdef01234567", "0123456"),
    ],
)
def test_leaderboards_show_the_skills_version(recorded, rev, shown):
    row = make_row()
    row.skills_version, row.skills_rev = recorded, rev
    [site_row] = leaderboard_json([row])["rows"]
    assert (site_row["skills_version"], site_row["skills_rev"]) == (shown, rev)
    header, _, line = render_leaderboard([row]).splitlines()
    assert "| Skills | Skills version |" in header
    assert f"| 4/5 | {shown} |" in line
