"""Write drop results into mechubbench and mechubsite and open PRs (never merges)."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable, Iterable
from dataclasses import asdict
from pathlib import Path

from mechubbench.drops.ledger import PUBLISHED, Row
from mechubbench.drops.notes import leaderboard_json, render_leaderboard
from mechubbench.matrix import _scrub

Runner = Callable[[list[str], Path], str]

COAUTHOR = "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
PR_FOOTER = "🤖 Generated with [Claude Code](https://claude.com/claude-code)"
GH_REPOS = {
    "mechubbench": "mechubsec/mechubbench",
    "mechubsite": "fastrevmd-lab/mechubsite",
}
# mechubsite's `just pages` recipe, run without mise/just (absent on strix); the
# generators are stdlib-only, so this interpreter runs them.
SITE_PAGES = [
    [sys.executable, "-m", "tools.project_pages"],
    [sys.executable, "-m", "tools.benchmarks"],
]
SITE_PATHS = ["benchmarks/leaderboard.json", "benchmarks/index.html", "sitemap.xml"]
BASE = "origin/main"
Writer = Callable[[Path], list[str]]  # writes into a checkout, returns its paths


def run_command(argv: list[str], cwd: Path) -> str:
    """Run ``argv`` in ``cwd``, raising on failure, and return stdout."""
    return subprocess.run(
        argv, cwd=cwd, check=True, capture_output=True, text=True, timeout=600
    ).stdout


def _pr_body(rows: list[Row], skipped: Iterable[tuple[str, str]],
             secrets: list[str]) -> str:  # fmt: skip
    """PR body listing ungraded and skipped models with scrubbed reasons."""
    ungraded = [
        f"- {r.key}: {r.note or 'no reason recorded'}"
        for r in rows
        if r.status == "not_graded"
    ]
    skips = [f"- {key}: {reason}" for key, reason in skipped]
    body = "\n".join([
        "Benchmark results from the unattended model-drop job. Review before merge.",
        "", "Not graded:", *(ungraded or ["- none"]),
        "", "Skipped:", *(skips or ["- none"]),
        "", PR_FOOTER,
    ])  # fmt: skip
    return _scrub(body, secrets)


def _write_bench(repo: Path, rows: list[Row], notes: dict[str, str],
                 secrets: list[str]) -> list[str]:  # fmt: skip
    """Write notes, leaderboard, ledger, manifests; return repo-relative paths.

    The ledger copy holds only published rows and is scrubbed of ``secrets``.
    """
    drops = repo / "results" / "drops"
    (drops / "notes").mkdir(parents=True, exist_ok=True)
    (drops / "manifests").mkdir(parents=True, exist_ok=True)
    written = []
    dates = {row.key: row.date for row in rows}
    for key, note in notes.items():
        name = f"notes/{dates[key]}-{key.replace('/', '-')}.md"
        (drops / name).write_text(note)
        written.append(name)
    (drops / "LEADERBOARD.md").write_text(render_leaderboard(rows))
    written.append("LEADERBOARD.md")
    # The published ledger omits downloaded_paths (local home paths).
    entries = [
        {k: v for k, v in asdict(row).items() if k != "downloaded_paths"}
        for row in sorted(rows, key=lambda row: (row.date, row.key))
        if row.status in PUBLISHED
    ]
    text = json.dumps(entries, indent=2, sort_keys=True) + "\n"
    (drops / "ledger.json").write_text(_scrub(text, secrets))
    written.append("ledger.json")
    for row in rows:
        if row.status not in PUBLISHED:  # not graded: nothing public, raw runs too
            continue
        for manifest in row.manifests:
            name = f"manifests/{Path(manifest).name}"
            shutil.copy(manifest, drops / name)
            written.append(name)
    return [f"results/drops/{name}" for name in dict.fromkeys(written)]


def _free_branch(runner: Runner, repo: Path, base: str) -> str:
    """``base``, or ``base-N``, whichever exists neither locally nor on origin."""
    candidate, suffix = base, 1
    while (
        runner(["git", "branch", "--list", candidate], repo).strip()
        or runner(["git", "ls-remote", "--heads", "origin", candidate], repo).strip()
    ):
        suffix += 1
        candidate = f"{base}-{suffix}"
    return candidate


def _publish_repo(name: str, repo: Path, write: Writer, branch: str, date: str,
                  body: str, runner: Runner) -> str | None:  # fmt: skip
    """Commit what ``write`` produces on a new branch from origin/main; open a PR.

    Everything happens in a temporary ``git worktree`` of ``repo``, so the
    checkout the job runs from is never switched or written; the worktree is
    removed in every case and an unpushed branch deleted. Returns the PR URL,
    or None when the written paths match origin/main.
    """
    runner(["git", "fetch", "origin"], repo)
    branch = _free_branch(runner, repo, branch)
    scratch = Path(tempfile.mkdtemp(prefix=f"drops-{name}-"))
    tree = scratch / name
    added = pushed = False
    try:
        runner(["git", "worktree", "add", "-b", branch, str(tree), BASE], repo)
        added = True
        paths = write(tree)
        status = ["git", "status", "--porcelain", "--ignored", "--", *paths]
        if not runner(status, tree).strip():
            return None
        runner(["git", "add", "-f", "--", *paths], tree)
        message = f"feat(drops): benchmark results {date}\n\n{COAUTHOR}"
        runner(["git", "commit", "-m", message], tree)
        runner(["git", "push", "-u", "origin", branch], tree)
        pushed = True
        out = runner(
            ["gh", "pr", "create", "--repo", GH_REPOS[name], "--head", branch,
             "--title", f"Benchmark results {date}", "--body", body],
            tree,
        )  # fmt: skip
        return out.strip()
    finally:
        try:
            if added:
                runner(["git", "worktree", "remove", "--force", str(tree)], repo)
            if added and not pushed:
                runner(["git", "branch", "-D", branch], repo)
        finally:
            shutil.rmtree(scratch, ignore_errors=True)


def _write_site(root: Path, rows: list[Row], runner: Runner,
                pages: list[list[str]]) -> list[str]:  # fmt: skip
    """Write the leaderboard data, then run the ``pages`` generators in ``root``."""
    (root / "benchmarks").mkdir(parents=True, exist_ok=True)
    (root / "benchmarks" / "leaderboard.json").write_text(
        json.dumps(leaderboard_json(rows), indent=2, sort_keys=True) + "\n"
    )
    for argv in pages:
        runner(argv, root)
    return SITE_PATHS


def open_prs(rows: list[Row], notes: dict[str, str], repo_paths: dict[str, Path],
             dry_run: bool, *, secrets: list[str], runner: Runner = run_command,
             skipped: Iterable[tuple[str, str]] = ()) -> list[str]:  # fmt: skip
    """Write results into both repos and open one PR per changed repo.

    ``repo_paths`` maps ``mechubbench`` and ``mechubsite`` to checkouts. Each
    PR is built in a temporary worktree branched from origin/main and stages
    only the files written there; a repo with no changes gets no PR. With
    ``dry_run`` the data files are written into the checkouts themselves and
    no git, page generator or gh command runs. Never merges.
    """
    if not rows:
        return []
    date = max(row.date for row in rows)
    bench, site = Path(repo_paths["mechubbench"]), Path(repo_paths["mechubsite"])
    branch = f"bench/drops-{date}"
    if dry_run:
        _write_bench(bench, rows, notes, secrets)
        _write_site(site, rows, runner, pages=[])
        return [f"dry-run: {GH_REPOS[name]} {branch}" for name in GH_REPOS]
    writers: list[tuple[str, Path, Writer]] = [
        ("mechubbench", bench, lambda root: _write_bench(root, rows, notes, secrets)),
        ("mechubsite", site, lambda root: _write_site(root, rows, runner, SITE_PAGES)),
    ]
    body = _pr_body(rows, list(skipped), secrets)
    urls = []
    for name, repo, write in writers:
        url = _publish_repo(name, repo, write, branch, date, body, runner)
        if url:
            urls.append(url)
    return urls
