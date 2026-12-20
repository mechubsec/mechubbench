import json

from mechubbench.drops.publish import open_prs
from tests.drops.test_notes import TOKEN, make_row


class Recorder:
    """Fake runner: records calls; can report changes, existing branches, failures."""

    def __init__(self, changed=True, existing=(), fail_on=None):
        self.calls = []
        self.changed = changed
        self.existing = set(existing)
        self.fail_on = fail_on

    def __call__(self, argv, cwd):
        self.calls.append((argv, cwd))
        if self.fail_on and argv[:2] == self.fail_on:
            raise RuntimeError("boom")
        if argv[:3] == ["gh", "pr", "create"]:
            return "https://github.com/x/y/pull/1\n"
        if argv[:3] == ["git", "rev-parse", "--abbrev-ref"]:
            return "feature-x\n"
        if argv[:2] == ["git", "status"]:
            return "!! results/drops/ledger.json\n" if self.changed else ""
        if argv[:2] == ["git", "branch"]:
            return argv[3] if argv[3] in self.existing else ""
        if argv[:2] == ["git", "ls-remote"]:
            return argv[4] if argv[4] in self.existing else ""
        return ""

    def lines(self):
        return [" ".join(argv) for argv, _ in self.calls]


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
        secrets=[TOKEN],
        runner=recorder,
        skipped=[("x/y/z", "too big")],
    )
    assert recorder.calls == []
    assert all(u.startswith("dry-run:") for u in urls) and len(urls) == 2
    bench = repos["mechubbench"] / "results" / "drops"
    assert (bench / "notes" / "2026-12-20-q-f-v.md").read_text() == "# note\n"
    assert "q/f/v" in (bench / "LEADERBOARD.md").read_text()
    assert (bench / "manifests" / "m.json").exists()
    published_ledger = json.loads((bench / "ledger.json").read_text())
    assert [e["key"] for e in published_ledger] == ["q/f/v"]  # not_graded omitted
    assert all("downloaded_paths" not in entry for entry in published_ledger)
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
        secrets=[TOKEN],
        runner=recorder,
        skipped=[("x/y/z", "too big")],
    )
    assert urls == ["https://github.com/x/y/pull/1"] * 2
    argvs = [" ".join(argv) for argv, _ in recorder.calls]
    assert not any(a.startswith(("gh pr merge", "git merge")) for a in argvs)
    assert sum("git push -u origin bench/drops-2026-12-20" in a for a in argvs) == 2
    assert (
        sum(a == "git switch -c bench/drops-2026-12-20 origin/main" for a in argvs) == 2
    )
    assert sum(a == "git fetch origin" for a in argvs) == 2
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


def test_branch_from_origin_main_stages_only_written_paths_and_switches_back(tmp_path):
    rows, notes, repos = setup(tmp_path)
    recorder = Recorder()
    open_prs(rows, notes, repos, dry_run=False, secrets=[], runner=recorder)
    lines = recorder.lines()
    assert lines.count("git switch feature-x") == 2
    adds = [line for line in lines if line.startswith("git add")]
    assert all(line.startswith("git add -f -- ") for line in adds)
    assert not any(line.endswith(" results/drops") for line in adds)
    assert "results/drops/notes/2026-12-20-q-f-v.md" in adds[0]
    assert "results/drops/manifests/m.json" in adds[0]
    assert "runs" not in adds[0]


def test_switches_back_on_failure(tmp_path):
    rows, notes, repos = setup(tmp_path)
    recorder = Recorder(fail_on=["git", "push"])
    try:
        open_prs(rows, notes, repos, dry_run=False, secrets=[], runner=recorder)
    except RuntimeError:
        pass
    else:
        raise AssertionError("expected failure")
    assert recorder.lines()[-1] == "git switch feature-x"


def test_repo_without_changes_gets_no_branch_or_pr(tmp_path):
    rows, notes, repos = setup(tmp_path)
    recorder = Recorder(changed=False)
    assert (
        open_prs(rows, notes, repos, dry_run=False, secrets=[], runner=recorder) == []
    )
    assert not any(
        line.startswith(("git switch", "git push", "gh")) for line in recorder.lines()
    )


def test_existing_branch_gets_unique_suffix(tmp_path):
    rows, notes, repos = setup(tmp_path)
    recorder = Recorder(existing={"bench/drops-2026-12-20", "bench/drops-2026-12-20-2"})
    open_prs(rows, notes, repos, dry_run=False, secrets=[], runner=recorder)
    assert "git switch -c bench/drops-2026-12-20-3 origin/main" in recorder.lines()


def test_pr_body_reasons_are_scrubbed(tmp_path):
    rows, notes, repos = setup(tmp_path)
    rows[1].note = f"failed with {TOKEN}"
    recorder = Recorder()
    open_prs(rows, notes, repos, dry_run=False, secrets=[TOKEN],
             skipped=[("x/y/z", f"leak {TOKEN}")], runner=recorder)  # fmt: skip
    assert not any(TOKEN in line for line in recorder.lines())


def test_empty_rows_returns_empty_list(tmp_path):
    _, _, repos = setup(tmp_path)
    recorder = Recorder()
    assert open_prs([], {}, repos, dry_run=False, secrets=[], runner=recorder) == []
    assert recorder.calls == []


def test_note_file_uses_its_own_row_date(tmp_path):
    rows, notes, repos = setup(tmp_path)
    old = make_row("o/l/d", date="2026-11-01")
    old.manifests = []
    rows.append(old)
    notes[old.key] = "# old\n"
    open_prs(rows, notes, repos, dry_run=True, secrets=[])
    notes_dir = repos["mechubbench"] / "results" / "drops" / "notes"
    assert (notes_dir / "2026-11-01-o-l-d.md").exists()
    assert (notes_dir / "2026-12-20-q-f-v.md").exists()


def test_published_ledger_has_only_published_rows_and_is_scrubbed(tmp_path):
    rows, notes, repos = setup(tmp_path)
    rows[0].launch_flags = f"--api-key {TOKEN}"
    pending = make_row("a/x/pend", "pending", None, None)
    open_prs(rows + [pending], notes, repos, dry_run=True, secrets=[TOKEN])
    text = (repos["mechubbench"] / "results" / "drops" / "ledger.json").read_text()
    assert TOKEN not in text and "[REDACTED]" in text
    assert [entry["key"] for entry in json.loads(text)] == ["q/f/v"]
