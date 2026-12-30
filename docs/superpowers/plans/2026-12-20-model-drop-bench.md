# Model-drop benchmark loop Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** An unattended job on strix that finds major open-weight model drops, benchmarks the ones that fit through `bench matrix` (MCP-only and MCP+skills arms) on llama-swap, gates each against Qwen4-35B-A3B, and opens results PRs.

**Architecture:** A new `mechubbench/drops/` package holds small single-purpose modules (watch, fit, ledger, gate, swap, lab, window, notes, publish) and one orchestrator, `cycle.py`, exposed as `bench drops run`. It reuses `run_matrix` unchanged. `HermesDriver` is generalised from Ollama to any OpenAI-compatible endpoint, gains skill preloading, and records tool calls. A systemd user timer on strix runs the job; every published number is rendered by code from the ledger and manifests.

**Tech Stack:** Python 3.11, pytest, httpx, pyyaml (no new dependencies); Hugging Face Hub HTTP API; llama-swap/llama-server; Hermes CLI; `gh`; root SSH to pve2 for `pvesh`/`qm`/`pct`.

**Spec:** `docs/superpowers/specs/2026-12-20-model-drop-bench-design.md`

## Global Constraints

- Runtime is llama.cpp via llama-swap at `http://strix.mechub.org:8081/v1`; never Ollama, never InferSSD (`issd-*` entries are never created or touched).
- Reference model: llama-swap id `qwen4-35b` (unsloth `Qwen4-35B-A3B-UD-Q8_K_XL`). Never deleted.
- Lab allowlist (HF authors): `Qwen`, `deepseek-ai`, `mistralai`, `google`, `meta-llama`, `openai`, `zai-org`, `moonshotai`. Reject repos whose id contains (case-insensitive) `abliterat`, `uncensor`, `heretic`, `merge`, `distill`, `finetune`.
- GGUF sources, in preference order: `ggml-org/<name>-GGUF`, the lab's own `<author>/<name>-GGUF`, `unsloth/<name>-GGUF`.
- Fit rule: highest-quality quant whose GGUF files total ≤ 100 GiB (leaves room for ≥ 64K context in 124 GB); launch with `-c 65536`. A load failure at that size marks the model `not_graded`.
- Gate on skills-arm pass count: ≥ reference → `kept`; 1–2 below → re-run skills arm for both, then decide; still below or > 2 below → `dropped`. Speed breaks ties only for ordering, never for keep/drop.
- `not_graded` models: weights kept, no public table row, reported in the PR body.
- Deletes only weights the job downloaded (recorded in the ledger); never `qwen4-35b`.
- Quiet window: never start or continue model runs between 01:00 and 04:00 local; stop launching new cells at 00:30. Before starting, wait until no `labbot@*` unit is active, llama-swap `/running` is empty, and Ollama `/api/ps` is empty.
- Lab power: only guests whose tags contain `disposable` and not `protected` (611, 624, 632–635); prior power state restored afterwards.
- Publishing: open PRs only (mechubbench and fastrevmd-lab/mechubsite); never merge, never deploy, never touch guest 910.
- Every number in a note or table is read from the ledger or a manifest; failure narratives quote manifest fields verbatim.
- Commit trailers: `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.

## Review Focus

- A release that ships only base (non-instruct) weights, or only safetensors with no GGUF yet → skip without a ledger row and retry on later runs (test in Task 3).
- The run reaches 00:30 mid-arm → stop cleanly, leave the manifest resumable, and finish on the next run with `--resume` (test in Task 8).
- The bench lab is unhealthy (golden drift, MCP server down, guest won't start) → no model is graded or dropped that day (test in Task 8).
- llama-swap restart fails after a config edit → config restored from the backup, model `not_graded` (test in Task 5).
- A failure narrative would quote text containing a bench token or host secret → output passes through the existing `_scrub`/redaction path (test in Task 7).

---

### Task 1: Hermes driver on llama-swap with skills and tool-call capture

**Files:**
- Modify: `mechubbench/clients/hermes.py`
- Modify: `mechubbench/cli.py:440-463` (`_matrix_entries`)
- Modify: `bench/clients.yaml`
- Test: `tests/test_clients.py`, `tests/test_cli.py`

**Interfaces:**
- Produces: `HermesDriver(base_url: str, skills_dir: Path | None = None, skills: list[str] | None = None, tmp_root=None, runner=run_in_group)`; `HermesDriver.warm_up(model) -> str | None` (POST `{base_url}/chat/completions`, `max_tokens: 1`, timeout 1800); `openai_models(base_url) -> list[str]` (GET `{base_url}/models`, ids); `Parsed.tool_calls: list[dict]` and `ClientRun.tool_calls: list[dict]` (`{"name": str, "input": str}` in stream order, default empty). `clients.yaml` hermes block: `{base_url, models: "llama-swap" | [ids], exclude, skills_dir, skills, timeout_s}`. `_matrix_entries` emits client `"hermes"` (no skills) and `"hermes+skills"` (with skills) per model when `skills` is set.

- [ ] **Step 1: Write the failing tests**

```python
def test_parse_hermes_records_tool_calls(fixture_text):
    parsed = parse_hermes(fixture_text("hermes_max_turns.jsonl"), None)
    assert parsed.tool_calls[0]["name"] == "tool_search"

def test_hermes_skills_arm_preloads_each_skill(tmp_path, fake_runner):
    skills = tmp_path / "skills"; (skills / "srx-nat").mkdir(parents=True)
    (skills / "srx-nat" / "SKILL.md").write_text("---\nname: srx-nat\n---\n")
    driver = HermesDriver("http://x/v1", skills_dir=skills, skills=["srx-nat"],
                          runner=fake_runner)
    driver.run("p", "m", "http://mcp", "tok", 5)
    argv = fake_runner.calls[0].argv
    assert argv[argv.index("-s") + 1] == "srx-nat"
    assert fake_runner.calls[0].home_had("skills/srx-nat/SKILL.md")

def test_hermes_no_skills_arm_passes_no_s_flag(fake_runner): ...  # "-s" not in argv

def test_matrix_entries_expands_two_arms(monkeypatch):
    monkeypatch.setattr(cli, "openai_models", lambda url: ["qwen4-35b", "issd-x"])
    config = {"hermes": {"base_url": "http://s:8081/v1", "models": "llama-swap",
                         "skills_dir": "/s", "skills": ["srx-nat"]}}
    names = [(c, m) for c, m, _ in cli._matrix_entries(config, ["hermes"])]
    assert names == [("hermes", "qwen4-35b"), ("hermes+skills", "qwen4-35b")]
```

Extend the existing fake runner in `tests/test_clients.py` so it records argv and a snapshot of files under the isolated home. `issd-*` ids are always filtered out.

- [ ] **Step 2: Run the tests and confirm they fail**

Run: `uv run pytest tests/test_clients.py tests/test_cli.py -q`
Expected: FAIL (no `tool_calls`, unknown kwargs).

- [ ] **Step 3: Implement**

Copy each named skill directory into `<home>/skills/<name>/` and add `-s <name>` per skill. `PROVIDER` becomes `"bench-openai"`. Hermes `config.yaml` uses `base_url` directly. Tool calls come from `type == "tool_use"` events, and `matrix.attempt` stores `tool_calls` on each attempt record (`mechubbench/matrix.py:143-182`). Update `bench/clients.yaml` to `base_url: "http://strix.mechub.org:8081/v1"`, `models: llama-swap`, `skills_dir: "~/fwskillsshare/skills"`, and `skills` set to the nine SRX skills (`srx-nat`, `srx-policy`, `srx-ipsec-hub-spoke`, `srx-autovpn-full-tunnel`, `srx-advpn`, `srx-mnha`, `srx-chassis-cluster-proxmox`, `srx-syslog-logging`, `srx-initial-setup`), with `timeout_s: 1800`.

- [ ] **Step 4: Run the full suite**

Run: `uv run pytest -q && uv run ruff check .`
Expected: all pass.

- [ ] **Step 5: Commit**: `feat(hermes): OpenAI-compatible endpoint, skills arm, tool-call capture`

### Task 2: Ledger and gate

**Files:**
- Create: `mechubbench/drops/__init__.py`, `mechubbench/drops/ledger.py`, `mechubbench/drops/gate.py`
- Test: `tests/drops/test_ledger.py`, `tests/drops/test_gate.py`

**Interfaces:**
- Produces: `@dataclass Row(key: str, date: str, lab: str, family: str, variant: str, gguf_repo: str, gguf_files: list[str], sha256: list[str], quant: str, llama_build: str, server_version: str, skills_rev: str, pass_mcp: int | None, pass_skills: int | None, total: int, speed: dict | None, status: Literal["reference","kept","dropped","not_graded","pending"], manifests: list[str], downloaded_paths: list[str], note: str | None)`. `load_ledger(path) -> list[Row]`, `save_ledger(path, rows)` (sorted by date then key, stable JSON), `row_key(lab, family, variant) -> str` (lower-case `lab/family/variant`). `Decision = Literal["keep","drop","rerun"]`; `decide(candidate: int, reference: int, rerun_done: bool) -> Decision`.

- [ ] **Step 1: Write the failing tests**

```python
@pytest.mark.parametrize("cand,ref,rerun,want", [
    (10, 10, False, "keep"), (11, 10, False, "keep"),
    (9, 10, False, "rerun"), (8, 10, False, "rerun"), (7, 10, False, "drop"),
    (9, 10, True, "drop"), (10, 10, True, "keep"),
])
def test_decide(cand, ref, rerun, want):
    assert decide(cand, ref, rerun) == want

def test_ledger_round_trip_is_stable(tmp_path): ...  # save, load, save → identical bytes
def test_row_key_normalises_case():
    assert row_key("Qwen", "Qwen4", "35B-A3B") == "qwen/qwen4/35b-a3b"
```

- [ ] **Step 2: Run and confirm failure**: `uv run pytest tests/drops -q` fails with an import error.
- [ ] **Step 3: Implement** the dataclass, the JSON I/O (`results/drops/ledger.json`) and `decide`.
- [ ] **Step 4: Run** `uv run pytest tests/drops -q`; all pass.
- [ ] **Step 5: Commit**: `feat(drops): results ledger and Qwen4 gate`

### Task 3: Release watcher and fit check

**Files:**
- Create: `mechubbench/drops/watch.py`, `mechubbench/drops/fit.py`
- Test: `tests/drops/test_watch.py`, `tests/drops/test_fit.py`, fixtures `tests/fixtures/drops/hf_*.json`

**Interfaces:**
- Consumes: `row_key` (Task 2).
- Produces: `@dataclass Candidate(lab: str, family: str, variant: str, source_repo: str, gguf_repo: str, created: str)`; `find_candidates(since: str, known_keys: set[str], http: httpx.Client) -> list[Candidate]` (newest first, at most one per family: the largest variant with a GGUF). `@dataclass Pick(quant: str, files: list[str], total_bytes: int)`; `pick_quant(files: list[tuple[str, int]], budget_bytes: int = 100 * 2**30) -> Pick | None`. `QUANT_ORDER` best-first: `BF16, F16, UD-Q8_K_XL, Q8_0, UD-Q6_K_XL, Q6_K, UD-Q5_K_XL, Q5_K_M, UD-Q4_K_XL, Q4_K_M, IQ4_XS`.

- [ ] **Step 1: Write the failing tests** using recorded HF API JSON fixtures (`/api/models?author=…&sort=createdAt&direction=-1&limit=50`, `/api/models/<repo>/tree/main?recursive=1`):

```python
def test_skips_derivatives_and_unknown_authors(hf): ...   # "x/Qwen4-35B-A3B-abliterated-GGUF" excluded
def test_skips_base_only_or_no_gguf(hf): ...              # Review Focus 1: no candidate, no error
def test_prefers_ggml_org_then_lab_then_unsloth(hf): ...
def test_known_key_not_returned(hf): ...
def test_pick_quant_largest_that_fits():
    files = [("Q8_0/m-00001-of-00002.gguf", 60*2**30), ("Q8_0/m-00002-of-00002.gguf", 50*2**30),
             ("UD-Q6_K_XL/m.gguf", 95*2**30), ("Q4_K_M/m.gguf", 70*2**30)]
    assert pick_quant(files).quant == "UD-Q6_K_XL"
def test_pick_quant_none_when_nothing_fits(): ...
```

- [ ] **Step 2: Run and confirm failure.**
- [ ] **Step 3: Implement.** Quant is parsed from a directory or file-name token, split files are summed, and `mmproj*` files are ignored. The variant is the size token from the repo name (`35B-A3B`, `120B`). Instruct/chat repos only: reject names ending in `-Base`.
- [ ] **Step 4: Run** `uv run pytest tests/drops -q`; all pass.
- [ ] **Step 5: Commit**: `feat(drops): HF release watcher and quant fit check`

### Task 4: Quiet window and busy check

**Files:**
- Create: `mechubbench/drops/window.py`
- Test: `tests/drops/test_window.py`

**Interfaces:**
- Produces: `in_quiet_window(now: datetime) -> bool` (01:00 ≤ t < 04:00); `may_launch_cell(now: datetime) -> bool` (false from 00:30 to 04:00); `busy_reasons(run=subprocess.run, http=httpx) -> list[str]` (active `labbot@*` units via `systemctl --user list-units 'labbot@*' --state=active --no-legend`, non-empty `http://127.0.0.1:8081/running`, non-empty `http://127.0.0.1:11434/api/ps`); `wait_until_idle(deadline: datetime, poll_s=300, ...) -> bool`.

- [ ] **Step 1: Write the failing tests**

```python
@pytest.mark.parametrize("hhmm,quiet,launch", [
    ("00:29", False, True), ("00:30", False, False), ("01:00", True, False),
    ("03:59", True, False), ("04:00", False, True), ("12:00", False, True)])
def test_windows(hhmm, quiet, launch): ...
def test_busy_reasons_lists_labbot_and_loaded_models(fake_run, fake_http): ...
def test_wait_until_idle_gives_up_at_deadline(fake_clock): ...
```

- [ ] **Step 2: Run and confirm failure.** - [ ] **Step 3: Implement.** - [ ] **Step 4: Run; all pass.**
- [ ] **Step 5: Commit**: `feat(drops): quiet window and busy check`

### Task 5: llama-swap model lifecycle and speed probe

**Files:**
- Create: `mechubbench/drops/swap.py`, `mechubbench/speed.py`
- Test: `tests/drops/test_swap.py`, `tests/test_speed.py`

**Interfaces:**
- Consumes: `Candidate`, `Pick` (Task 3).
- Produces: `swap_id(c: Candidate) -> str` (`drop-<family>-<variant>`, lower-case); `add_entry(config_text: str, model_id: str, gguf_path: str, binary: str) -> str` and `remove_entry(config_text: str, model_id: str) -> str`. Entries sit between `# bench-drop:<id>:begin` and `# bench-drop:<id>:end` marker lines under `models:`, using `${lcpp}` or `${lcpp-new}` plus `-c 65536 -m <path>` and `ttl: 900`. Text editing keeps the user's comments. `apply_config(path, new_text, restart=…) -> str | None` writes a `.bak`, runs `systemctl --user restart llama-swap`, polls `/v1/models` for the id, and on failure restores the `.bak`, restarts, and returns the error. `download(c, pick, hf_home) -> list[Path]` (`hf download` or HTTP with resume, SHA-256 recorded). `llama_build(binary) -> str` (`--version`, `build N`). `speed_probe(base_url, model) -> dict` posts a fixed ~4K-token prompt (`mechubbench/speed_prompt.txt`, committed) with `max_tokens: 256`, `temperature: 0`, twice, discards the first, and returns `{"prompt_tps", "gen_tps", "prompt_n", "gen_n"}` from llama-server's `timings`.

- [ ] **Step 1: Write the failing tests**

```python
def test_add_then_remove_entry_round_trips(sample_config):
    added = add_entry(sample_config, "drop-x-7b", "/m/x.gguf", "${lcpp}")
    assert "# bench-drop:drop-x-7b:begin" in added and "qwen4-35b" in added
    assert remove_entry(added, "drop-x-7b") == sample_config
def test_remove_never_touches_unmarked_entries(sample_config):
    assert remove_entry(sample_config, "qwen4-35b") == sample_config
def test_apply_config_restores_backup_when_restart_fails(tmp_path, failing_restart): ...  # Review Focus 4
def test_speed_probe_reads_timings(fake_http): ...
def test_llama_build_parses_version(): ...
```

Use a copy of strix's `config.yaml` header and the `qwen4-35b` entry as `sample_config`, with paths sanitised.

- [ ] **Step 2: Run and confirm failure.** - [ ] **Step 3: Implement.** If the packaged binary fails to load the model, try `${lcpp-new}`, and record which one worked. - [ ] **Step 4: Run; all pass.**
- [ ] **Step 5: Commit**: `feat(drops): llama-swap entries, download and speed probe`

### Task 6: Bench lab power with tag guard

**Files:**
- Create: `mechubbench/drops/lab.py`
- Test: `tests/drops/test_lab.py`

**Interfaces:**
- Produces: `BENCH_GUESTS = (611, 632, 633, 634, 635)`; `@dataclass Guest(vmid: int, name: str, node: str, kind: Literal["qemu","lxc"], status: str, tags: set[str])`; `guests(ssh=run_ssh) -> list[Guest]` (one `ssh root@pve2.mechub.org pvesh get /cluster/resources --type vm --output-format json`); `power_up(ssh=…) -> dict[int, str]` (prior states), `restore_power(prior, ssh=…)`. It raises `LabRefused` if any target guest lacks `disposable` or has `protected`, and resolves each guest's node before `qm`/`pct start|shutdown` over `ssh root@<node>.mechub.org`. `lab_healthy(operator_mcp, inventory, golden) -> list[str]` wraps `check_golden` plus an MCP `tools/list` probe and returns problems (empty means healthy).

- [ ] **Step 1: Write the failing tests**

```python
def test_refuses_protected_or_untagged(fake_ssh_with(611, tags="protected;test")): ...
def test_starts_only_stopped_guests_on_their_own_node(fake_ssh): ...
def test_restore_power_stops_only_what_it_started(fake_ssh): ...
def test_lab_healthy_reports_golden_drift(fake_mcp): ...
```

- [ ] **Step 2: Run and confirm failure.** - [ ] **Step 3: Implement.** Wait up to 300 s per guest for `running`, and up to 600 s for the MCP endpoint to answer. - [ ] **Step 4: Run; all pass.**
- [ ] **Step 5: Commit**: `feat(drops): bench lab power-up with tag guard`

### Task 7: Notes, leaderboard and PR publishing

**Files:**
- Create: `mechubbench/drops/notes.py`, `mechubbench/drops/publish.py`
- Create (in fastrevmd-lab/mechubsite): `tools/benchmarks/__init__.py`, `tools/benchmarks/__main__.py`, `benchmarks/leaderboard.json`, generated `benchmarks/index.html`; modify `justfile` (`pages` also runs `python -m tools.benchmarks`), `index.html` (nav link), `sitemap.xml`, `CHANGES.md`
- Test: `tests/drops/test_notes.py`, `tests/drops/test_publish.py`; mechubsite `tests/benchmarks/test_render.py`

**Interfaces:**
- Consumes: `Row`, `load_ledger` (Task 2); manifest v2 attempts with `tool_calls` (Task 1); `matrix._scrub`.
- Produces: `render_leaderboard(rows: list[Row]) -> str` (Markdown table with the spec's columns, `reference`/`kept` first by `pass_skills` then `speed.gen_tps`, then `dropped`; `not_graded` excluded). `render_note(row: Row, manifests: list[dict], reference: Row) -> str`: date, setup pins, both arms' pass counts versus reference, speed, and a "Where it failed" list with one item per failed cell: test, device, the judge `reason` verbatim, the last ≤ 3 `tool_calls` names, and ≤ 300 characters of `final_message` in a quote block. All text goes through `_scrub` with the bench tokens. `leaderboard_json(rows) -> dict` gives the site data. `open_prs(rows, notes, repo_paths, dry_run) -> list[str]`: branch `bench/drops-<date>`, it writes `results/drops/notes/<date>-<key-slug>.md`, `results/drops/LEADERBOARD.md`, `results/drops/ledger.json` and the manifests in mechubbench, copies `leaderboard.json` to mechubsite, runs its `just pages`, commits both, then `gh pr create`. The PR body lists `not_graded` and skipped models with reasons. It returns the PR URLs and never merges.

- [ ] **Step 1: Write the failing tests**

```python
def test_every_number_in_note_comes_from_inputs(row, manifests, reference):
    note = render_note(row, manifests, reference)
    numbers = set(re.findall(r"\d+(?:\.\d+)?", note))
    assert numbers <= allowed_numbers(row, manifests, reference)
def test_failure_items_quote_reason_verbatim(row, manifests, reference): ...
def test_note_scrubs_tokens(row, manifests_with_token, reference):  # Review Focus 5
    assert "s3cr3t-bench-token" not in render_note(row, manifests_with_token, reference)
def test_leaderboard_excludes_not_graded_and_lists_dropped_last(rows): ...
def test_open_prs_dry_run_runs_no_gh_or_git_push(tmp_repos, recorder): ...
```

mechubsite: `test_render_is_deterministic_and_self_hosted`. Render twice and get identical bytes, with no external URLs except `github.com/mechubsec/*` links, which matches its `tests/project_pages/test_committed.py` rule.

- [ ] **Step 2: Run and confirm failure.** - [ ] **Step 3: Implement.** The mechubsite page uses the same template style as `tools/project_pages/template.html`; check its `CLAUDE.md` before writing. - [ ] **Step 4: Run** both suites (`uv run pytest -q`, and in mechubsite `python -m unittest discover -s tests -p 'test_*.py'`); all pass.
- [ ] **Step 5: Commit** in each repo: `feat(drops): deterministic notes, leaderboard and PRs` / `feat(benchmarks): leaderboard page from mechubbench data`

### Task 8: Orchestrator, CLI and timer

**Files:**
- Create: `mechubbench/drops/cycle.py`, `deploy/strix/mechubbench-drops.service`, `deploy/strix/mechubbench-drops.timer`
- Modify: `mechubbench/cli.py` (subcommand `drops` with `run [--dry-run] [--reference-only] [--max-models N]`)
- Test: `tests/drops/test_cycle.py`

**Interfaces:**
- Consumes: everything above; `run_matrix` (`mechubbench/matrix.py:246`).
- Produces: `run_cycle(now_fn, deps: CycleDeps, dry_run: bool) -> CycleReport`. `CycleDeps` bundles the injectable functions from Tasks 3–7, so tests use fakes. `CycleReport(graded: list[str], not_graded: dict[str,str], skipped: dict[str,str], paused: bool, prs: list[str])`.

Order per run:
1. Refuse in the quiet window, then `wait_until_idle` until 00:30.
2. `power_up`, then `lab_healthy`. If problems → restore power, report, and grade nothing.
3. Ensure the reference row is current: if `server_version`, corpus SHA or `skills_rev` differs from the reference row's, run `qwen4-35b` first.
4. For each candidate (`--max-models`, default 2): download, add the swap entry, warm up, then `run_matrix` for both arms into `results/drops/runs/<date>-<key-slug>.json`, checking `may_launch_cell` between cells. When it returns false, write `paused` and resume next run with `resume=True`.
5. Speed probe, then `decide`; on `rerun`, re-run the skills arm for both models.
6. Drop: `remove_entry`, `apply_config`, and delete `downloaded_paths`.
7. `restore_power` in `finally`, then `open_prs`.

The `.timer` uses `OnCalendar=*-*-* 05:00` and `Persistent=false`. The `.service` runs `uv run bench drops run` from `~/mechubbench` with the token files and `TimeoutStartSec=infinity`.

- [ ] **Step 1: Write the failing tests**

```python
def test_unhealthy_lab_grades_nothing_and_restores_power(deps): ...   # Review Focus 3
def test_pause_at_0030_leaves_resumable_manifest(deps, clock_at("00:29")): ...  # Review Focus 2
def test_reference_rerun_when_server_version_changes(deps): ...
def test_dropped_model_weights_deleted_reference_never(deps): ...
def test_not_graded_on_warm_up_failure_keeps_weights(deps): ...
def test_close_score_triggers_rerun_of_both(deps): ...
def test_dry_run_downloads_nothing_and_opens_no_pr(deps): ...
```

- [ ] **Step 2: Run and confirm failure.** - [ ] **Step 3: Implement.** - [ ] **Step 4: Run** `uv run pytest -q && uv run ruff check .`; all pass.
- [ ] **Step 5: Commit**: `feat(drops): orchestrator, CLI and strix timer`

### Task 9: Bring-up on strix and the Qwen4 reference run (operational)

No new code; every step has a check.

- [ ] **Step 1:** Upgrade bench MCP guest 611 to rustjunosmcp v3.2.2 (lab mode, same inventory and tokens). Verify: the MCP `initialize` response from `http://<bench MCP server>:30030/mcp` reports server version `3.2.2`. First confirm 611 is tagged `disposable` and not `protected`.
- [ ] **Step 2:** Re-record golden fingerprints on a clean lab with `bench matrix --record-golden …`, and commit `bench/golden-fingerprints.json`.
- [ ] **Step 3:** On strix, clone mechubbench to `~/mechubbench`, clone fwskillsshare to `~/fwskillsshare`, run `uv sync`, then `bash scripts/vendor_mecmcp_redact.sh`. Copy the `.env.bench-token` and `.env.bench-setup-token` files (mode 0600) and confirm `ssh root@pve2.mechub.org true` and `gh auth status` succeed from strix.
- [ ] **Step 4:** Run `uv run bench drops run --dry-run`. Expected: a candidate list, fit picks and a lab health report; no downloads and no PRs.
- [ ] **Step 5:** Run `uv run bench drops run --reference-only`. Expected: the `qwen4-35b` reference row in the ledger with both arms' pass counts and speed, and one PR per repo. Review the note by hand against the manifest, as the accuracy check.
- [ ] **Step 6:** Install the timer with `systemctl --user enable --now mechubbench-drops.timer`. Verify that `systemctl --user list-timers` shows the next run at 05:00.
