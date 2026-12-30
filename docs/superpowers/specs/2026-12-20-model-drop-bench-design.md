# Model-drop benchmark and publishing loop — design

Date: 2026-12-20. Status: draft for review.

## Intent

Turn mechubbench into a content engine for mechubsec. Each time a major open-weight model
is released and fits on strix, run it through real Junos/SRX troubleshooting with
rustjunosmcp, grade it with code, and propose a short dated benchmark note plus a results
table. Network and security engineers trust reproducible benchmarks more than marketing
claims, and honest notes showing where local models fail should earn stars and backlinks to
mechubsec faster than registry listings.

What the user cares about, in order:

1. **Accurate troubleshooting and tool calling**: does the model find the real fault using
   the MCP tools correctly?
2. **Speed on limited resources**: how fast it gets there on one 128 GB Strix Halo box.

## Goals

- Detect major open-weight model drops automatically and benchmark the ones that fit
  entirely in strix's memory.
- Run every model through the same fixed benchmark set **twice**: once with MCP tools only,
  once with MCP tools plus fwskillsshare skills, so each note shows what the skills add.
- Record a dated row per model: accuracy for both arms, failure notes, speed, and the exact
  setup (llama.cpp build, GGUF file and hash, quant, launch flags, server version).
- Gate each model against Qwen4-35B-A3B. If it's below Qwen4, delete its weights from
  strix. If it's equal or better, keep it.
- Open PRs with the results automatically. The user reviews, merges and deploys.

## Non-goals

- No InferSSD (experts streamed from SSD). Only models that run fully in memory count.
- No community fine-tunes, merges, abliterated, uncensored or "heretic" variants. Only
  flagship releases from the model's own lab.
- No automatic merge or deploy. The job never touches mechub.org's host (guest 910, tagged
  `protected`).
- No LLM judge. Grading stays scripted (existing `bench matrix` judging).

## Anti-goals

- **Inaccurate information is the failure that matters most.** Every number in a note must
  come straight from the result files, and every failure claim must cite the transcript it
  came from (scenario, device, attempt, tool call). Prose that can't be traced to a result
  file must not appear.
- A lab or infrastructure problem must never be reported as a model failure. Runs with
  infrastructure errors are retried or reported as "not graded", never as a fail.
- A cheap, fast, wrong answer must never look like a win.
- The job must never touch a non-bench device, a production MCP server, or a `protected`
  guest.

## Decisions made by the user

| Topic | Decision |
|---|---|
| Runtime | llama.cpp via the existing llama-swap on strix (`:8081`, OpenAI-compatible), not Ollama |
| Trigger | Automatic, on a schedule, unattended |
| Which models | Major model drops only, and only if they fit on strix |
| InferSSD | Out of scope |
| Reference bar | Qwen4-35B-A3B (already configured on strix as `qwen4-35b`) |
| Gate | Below Qwen4 → delete the weights from strix. Equal or better → keep on strix |
| Dropped models | Removed **from strix only**. Their row stays in the published table, marked dropped, with failure notes |
| Benchmark arms | Twice per model: MCP tools only, and MCP tools + fwskillsshare skills |
| Quant | Highest-quality official or unsloth GGUF that fits in memory with at least 64K context. Shown in every row |
| Comparison | Gate on pass rate in the skills-loaded arm. Speed breaks ties |
| Publishing | Open PRs automatically. User reviews, merges and deploys the site |
| Lab power | The job may power the `disposable` bench guests (611, 624, 632–635) on and off by itself, after checking each guest's tags |
| Sharing strix | Nobody else uses llama-swap interactively, but another agent runs LLM jobs on strix from 01:00 to 04:00. The job never runs in that window, checks for other running LLM jobs first, and waits until none are running before starting. A run must finish or pause before 01:00 |

## Current state (recon, 2026-12-20)

- **strix**: AMD Strix Halo (Radeon 8060S), 32 threads, 124 GB usable unified memory.
  llama-swap serves one model at a time on `0.0.0.0:8081`
  (`~/.config/llama-swap/config.yaml`). `qwen4-35b` = unsloth
  `Qwen4-35B-A3B-UD-Q8_K_XL`, 256K context, through the Unsloth Studio llama.cpp at
  `~/.unsloth/llama.cpp/llama-server` (build 12977), because packaged llama.cpp (b12359)
  lacks the Qwen4 tokenizer. Ollama is still running with an empty model store. Hermes and
  Claude Code are installed on strix.
- **mechubbench**: `bench matrix` already runs headless clients (Claude Code, Codex,
  Hermes) against a bench-only Junos MCP server and grades each attempt by script (final
  answer keywords, `device_checks` on device state, and commit detection). Each attempt runs
  between a baseline capture and an unconditional restore. Hermes currently reaches models
  through Ollama (`bench/clients.yaml`).
- **Benchmark set**: six scenarios in `scenarios/bench/` (`ex-mac-port`, `flow-trace-a-c`,
  `read-explain`, `safe-change-8080`, `srx-443-troubleshoot`, `version-trap-dns`), expanded
  across applicable devices to 14 tests per model.
- **Bench lab**: MCP server on guest 611 `test-labmode-junos` (pve2, tagged `disposable`,
  rustjunosmcp 2.8.1 in lab mode, `http://<bench MCP server>:30030/mcp`). Devices are listed in
  `bench/devices.yaml`: bench-ex2300, bench-srx1600, bench-srx440, bench-srx345,
  bench-vsrx-inet (guest 632), bench-csrx, plus hosts A, B and C (guests 633–635). On
  2026-12-20, guests 611 and 632–635 were **stopped**.
- **Prior results**: November baseline and after runs (`results/baseline-2026-11-26.json`,
  `results/after-2026-11-27.json`). In the after run, qwen3.8:27b passed 10 of 14, and the
  frontier references passed 12 (Claude Opus 5.5) and 13 (GPT-6 Astra).

## The loop

1. **Watch.** On a schedule, check for new flagship open-weight releases with official or
   unsloth GGUFs. Skip anything already in the results table.
2. **Fit check.** Pick the quant per the quant rule. Skip models that don't fit (record
   "skipped: doesn't fit" in a log, not in the published table).
3. **Prepare.** Download the GGUF and add a llama-swap entry. If the packaged llama.cpp
   can't load the model, use the newer build, and record which build was used.
4. **Lab up and health check.** Start the stopped bench guests, check the bench MCP server
   and every bench device, and verify the golden fingerprints. If the lab isn't healthy,
   stop and report; don't benchmark.
5. **Run.** Through Hermes against llama-swap, run the benchmark set in both arms. Record
   per-attempt usage and wall time, plus speed numbers.
6. **Gate.** Compare the skills-arm pass rate with the stored Qwen4 result. Below → delete
   the GGUF and its llama-swap entry. Equal or better → keep.
7. **Publish by PR.** Open the PRs (below). Lab guests go back to their prior power state.

## Publishing

- **mechubbench PR**: raw result JSON, the updated leaderboard table (README or a results
  page), and one short dated note per model. Notes and tables are rendered by code from the
  result files. Any narrative about a failure quotes the transcript evidence it's based on.
- **mechubsite PR**: the matching update to a Benchmarks section on mechub.org, linking to
  the mechubbench notes and raw results.
- The user reviews, merges and deploys (the site deploy targets protected guest 910 and
  needs the user).

## Results table (minimum columns)

Date · model · lab · quant · llama.cpp build · pass rate (MCP only) · pass rate (MCP +
skills) · speed · status (reference / kept / dropped) · link to note and raw results.

## Calls made by Claude (not decided by the user)

- The Qwen4 reference is benchmarked first, and is re-run whenever the benchmark set, the
  bench server version or the skill set changes, so comparisons stay like-for-like.
- "Major drop" means a flagship release from a top lab (for example Qwen, DeepSeek,
  Mistral, Google Gemma, Meta Llama, OpenAI gpt-oss, Zhipu GLM, Moonshot Kimi), not
  derivatives.
- Each note pins the llama.cpp build, the GGUF file and SHA-256, the quant and the
  llama-swap launch flags.
- **Gate noise.** "Equal" counts as keep. If a model lands below Qwen4 by one or two tests,
  the job re-runs the skills arm for both the model and Qwen4 before deleting anything.
  Weights are deleted only when the model is still below after the re-run.
- **Not graded is never deleted.** A model that won't load, crashes, runs out of memory,
  hits a llama-swap timeout or can't render its chat template is "not graded (setup)". Its
  weights stay, nothing goes in the public table, and the PR body reports the problem.
- **Infrastructure versus model failure.** Once the model is loaded and the server is
  healthy, anything the model emits is the model's: malformed tool calls, wrong tools,
  wrong conclusions, unsafe commits. Lab, MCP-server, OOM, crash and timeout errors are
  infrastructure and are retried, then marked not graded.
- **Which variant.** For each release, the largest variant that fits under the quant rule,
  in the vendor's default reasoning mode per its model card. One release = one row; the
  dedupe key is lab + model family + variant.
- **Delete scope.** The job deletes only weights it downloaded itself and never the Qwen4
  reference.
- **Site section.** mechubsite has no Benchmarks section yet. The first site PR creates one
  (following mechubsite's `CLAUDE.md`: static pages, generated `site.css`, no third-party
  resources); later PRs only update it.
- **Disk.** strix has ~1.2 TB free on `/` (Hugging Face cache) and ~3.6 TB on
  `/mnt/inferssd`; no extra disk limit is needed.

## Left to the builder

- Scheduler mechanism and cadence, and how release detection works.
- Speed metrics (for example tokens per second, time to first token, wall time per
  scenario, llama-bench prompt and generation numbers) and how they are measured fairly.
- How the "skills" arm loads fwskillsshare into Hermes, and how the "MCP only" arm
  excludes skills.
- Note template and table layout, within the accuracy rules above.
- Bench server upgrade path (the bench MCP server is on rustjunosmcp 2.8.1; current release
  is 3.2.2).
