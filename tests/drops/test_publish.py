import json

from mechubbench.drops.ledger import load_ledger
from mechubbench.drops.publish import open_prs
from tests.drops.test_notes import make_row


class Recorder:
    def __init__(self):
        self.calls = []

    def __call__(self, argv, cwd):
        self.calls.append((argv, cwd))
        return (
            "https://github.com/x/y/pull/1\n"
            if argv[:3] == ["gh", "pr", "create"]
            else ""
        )


def setup(tmp_path):
    bench, site = tmp_path / "bench", tmp_path / "site"
    for repo in (bench, site):
        repo.mkdir()
    manifest = tmp_path / "m.json"
    manifest.write_text(json.dumps({"results": []}))
    row = make_row()
    row.manifests = [str(manifest)]
    ungraded = make_row("a/x/ung", "not_graded", None, None)
    ungraded.manifests = []
    rows = [row, ungraded]
    return rows, {row.key: "# note\n"}, {"mechubbench": bench, "mechubsite": site}


def test_open_prs_dry_run_runs_no_gh_or_git_push(tmp_path):
    rows, notes, repos = setup(tmp_path)
    recorder = Recorder()
    urls = open_prs(
        rows,
        notes,
        repos,
        dry_run=True,
        runner=recorder,
        skipped=[("x/y/z", "too big")],
    )
    assert recorder.calls == []
    assert all(u.startswith("dry-run:") for u in urls) and len(urls) == 2
    bench = repos["mechubbench"] / "results" / "drops"
    assert (bench / "notes" / "2026-12-20-q-f-v.md").read_text() == "# note\n"
    assert "q/f/v" in (bench / "LEADERBOARD.md").read_text()
    assert (bench / "manifests" / "m.json").exists()
    assert [r.key for r in load_ledger(bench / "ledger.json")] == ["a/x/ung", "q/f/v"]
    published = json.loads(
        (repos["mechubsite"] / "benchmarks" / "leaderboard.json").read_text()
    )
    assert [r["key"] for r in published["rows"]] == ["q/f/v"]


def test_open_prs_real_mode_branches_pushes_and_never_merges(tmp_path):
    rows, notes, repos = setup(tmp_path)
    recorder = Recorder()
    urls = open_prs(
        rows,
        notes,
        repos,
        dry_run=False,
        runner=recorder,
        skipped=[("x/y/z", "too big")],
    )
    assert urls == ["https://github.com/x/y/pull/1"] * 2
    argvs = [" ".join(argv) for argv, _ in recorder.calls]
    assert not any(a.startswith(("gh pr merge", "git merge")) for a in argvs)
    assert sum("git push -u origin bench/drops-2026-12-20" in a for a in argvs) == 2
    assert any(a.startswith("git checkout -b bench/drops-2026-12-20") for a in argvs)
    assert any("just pages" in a for a in argvs)
    commit = next(a for a in recorder.calls if a[0][:2] == ["git", "commit"])
    assert "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>" in commit[0][-1]
    body = next(a[0] for a in recorder.calls if a[0][:3] == ["gh", "pr", "create"])
    text = body[body.index("--body") + 1]
    assert "a/x/ung" in text and "x/y/z: too big" in text
    assert text.endswith(
        "🤖 Generated with [Claude Code](https://claude.com/claude-code)"
    )
    assert "mechubsec/mechubbench" in " ".join(
        body
    ) or "fastrevmd-lab/mechubsite" in " ".join(body)
