"""Write drop results into mechubbench and mechubsite and open PRs (never merges)."""

from __future__ import annotations

import json
import shutil
import subprocess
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
JUST_PAGES = [
    str(Path.home() / ".local/bin/mise"), "exec", "just@1.42.4", "--", "just", "pages",
]  # fmt: skip
BASE = "origin/main"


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


def _publish_repo(
    name: str, repo: Path, paths: list[str], pre_step: list[str] | None,
    branch: str, date: str, body: str, runner: Runner,
) -> str | None:  # fmt: skip
    """Branch from origin/main, commit ``paths``, push, open a PR; None if no change."""
    original = runner(["git", "rev-parse", "--abbrev-ref", "HEAD"], repo).strip()
    runner(["git", "fetch", "origin"], repo)
    if pre_step:
        runner(pre_step, repo)
    if not runner(
        ["git", "status", "--porcelain", "--ignored", "--", *paths], repo
    ).strip():
        return None
    branch = _free_branch(runner, repo, branch)
    try:
        runner(["git", "switch", "-c", branch, BASE], repo)
        runner(["git", "add", "-f", "--", *paths], repo)
        message = f"feat(drops): benchmark results {date}\n\n{COAUTHOR}"
        runner(["git", "commit", "-m", message], repo)
        runner(["git", "push", "-u", "origin", branch], repo)
        out = runner(
            ["gh", "pr", "create", "--repo", GH_REPOS[name], "--head", branch,
             "--title", f"Benchmark results {date}", "--body", body],
            repo,
        )  # fmt: skip
        return out.strip()
    finally:
        runner(["git", "switch", original], repo)


def open_prs(rows: list[Row], notes: dict[str, str], repo_paths: dict[str, Path],
             dry_run: bool, *, secrets: list[str], runner: Runner = run_command,
             skipped: Iterable[tuple[str, str]] = ()) -> list[str]:  # fmt: skip
    """Write results into both repos and open one PR per changed repo.

    ``repo_paths`` maps ``mechubbench`` and ``mechubsite`` to checkouts. Each
    PR branches from origin/main and stages only the files written here; a
    repo with no changes gets no PR. With ``dry_run`` the files are written
    but no git, just or gh command runs. Never merges.
    """
    if not rows:
        return []
    date = max(row.date for row in rows)
    bench, site = Path(repo_paths["mechubbench"]), Path(repo_paths["mechubsite"])
    bench_paths = _write_bench(bench, rows, notes, secrets)
    (site / "benchmarks").mkdir(parents=True, exist_ok=True)
    (site / "benchmarks" / "leaderboard.json").write_text(
        json.dumps(leaderboard_json(rows), indent=2, sort_keys=True) + "\n"
    )
    site_paths = ["benchmarks/leaderboard.json", "benchmarks/index.html", "sitemap.xml"]
    plans = [
        ("mechubbench", bench, bench_paths, None),
        ("mechubsite", site, site_paths, JUST_PAGES),
    ]
    body = _pr_body(rows, list(skipped), secrets)
    urls = []
    for name, repo, paths, pre_step in plans:
        if dry_run:
            urls.append(f"dry-run: {GH_REPOS[name]} bench/drops-{date}")
            continue
        url = _publish_repo(name, repo, paths, pre_step, f"bench/drops-{date}",
                            date, body, runner)  # fmt: skip
        if url:
            urls.append(url)
    return urls
