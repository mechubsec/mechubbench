"""Write drop results into mechubbench and mechubsite and open PRs (never merges)."""

from __future__ import annotations

import json
import shutil
import subprocess
from collections.abc import Callable, Iterable
from pathlib import Path

from mechubbench.drops.ledger import Row, save_ledger
from mechubbench.drops.notes import leaderboard_json, render_leaderboard

Runner = Callable[[list[str], Path], str]

COAUTHOR = "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
PR_FOOTER = "🤖 Generated with [Claude Code](https://claude.com/claude-code)"
GH_REPOS = {
    "mechubbench": "mechubsec/mechubbench",
    "mechubsite": "fastrevmd-lab/mechubsite",
}
JUST_PAGES = [
    str(Path.home() / ".local/bin/mise"),
    "exec",
    "just@1.42.4",
    "--",
    "just",
    "pages",
]


def run_command(argv: list[str], cwd: Path) -> str:
    """Run ``argv`` in ``cwd``, raising on failure, and return stdout."""
    return subprocess.run(
        argv, cwd=cwd, check=True, capture_output=True, text=True, timeout=600
    ).stdout


def _pr_body(rows: list[Row], skipped: Iterable[tuple[str, str]]) -> str:
    """PR body listing ungraded and skipped models with reasons."""
    ungraded = [f"- {r.key}: {r.note or 'no reason recorded'}" for r in rows
                if r.status == "not_graded"]  # fmt: skip
    skips = [f"- {key}: {reason}" for key, reason in skipped]
    return "\n".join([
        "Benchmark results from the unattended model-drop job. Review before merge.",
        "", "Not graded:", *(ungraded or ["- none"]),
        "", "Skipped:", *(skips or ["- none"]),
        "", PR_FOOTER,
    ])  # fmt: skip


def _write_bench(repo: Path, rows: list[Row], notes: dict[str, str], date: str) -> None:
    """Write notes, leaderboard, ledger and manifests under results/drops."""
    drops = repo / "results" / "drops"
    (drops / "notes").mkdir(parents=True, exist_ok=True)
    (drops / "manifests").mkdir(parents=True, exist_ok=True)
    for key, note in notes.items():
        (drops / "notes" / f"{date}-{key.replace('/', '-')}.md").write_text(note)
    (drops / "LEADERBOARD.md").write_text(render_leaderboard(rows))
    save_ledger(drops / "ledger.json", rows)
    for row in rows:
        for manifest in row.manifests:
            shutil.copy(manifest, drops / "manifests" / Path(manifest).name)


def open_prs(rows: list[Row], notes: dict[str, str], repo_paths: dict[str, Path],
             dry_run: bool, *, runner: Runner = run_command,
             skipped: Iterable[tuple[str, str]] = ()) -> list[str]:  # fmt: skip
    """Write results into both repos and open one PR per repo; return the URLs.

    ``repo_paths`` maps ``mechubbench`` and ``mechubsite`` to checkouts. With
    ``dry_run`` the files are written but no git, just or gh command runs.
    Never merges.
    """
    date = max(row.date for row in rows)
    branch = f"bench/drops-{date}"
    bench, site = Path(repo_paths["mechubbench"]), Path(repo_paths["mechubsite"])
    _write_bench(bench, rows, notes, date)
    (site / "benchmarks").mkdir(parents=True, exist_ok=True)
    (site / "benchmarks" / "leaderboard.json").write_text(
        json.dumps(leaderboard_json(rows), indent=2, sort_keys=True) + "\n"
    )
    plans = [
        ("mechubbench", bench, ["results/drops"], None),
        ("mechubsite", site, ["benchmarks", "sitemap.xml"], JUST_PAGES),
    ]
    body = _pr_body(rows, list(skipped))
    urls = []
    for name, repo, paths, pre_step in plans:
        if dry_run:
            urls.append(f"dry-run: {GH_REPOS[name]} {branch}")
            continue
        message = f"feat(drops): benchmark results {date}\n\n{COAUTHOR}"
        runner(["git", "checkout", "-b", branch], repo)
        if pre_step:
            runner(pre_step, repo)
        runner(["git", "add", "-f", *paths], repo)
        runner(["git", "commit", "-m", message], repo)
        runner(["git", "push", "-u", "origin", branch], repo)
        out = runner(
            ["gh", "pr", "create", "--repo", GH_REPOS[name], "--head", branch,
             "--title", f"Benchmark results {date}", "--body", body],
            repo,
        )  # fmt: skip
        urls.append(out.strip())
    return urls
