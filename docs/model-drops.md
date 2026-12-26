# Model-drop benchmark

`bench drops run` benchmarks new open-weight models on one AMD Strix Halo box
and publishes the results to `results/drops/` and to
<https://mechub.org/benchmarks/>. The aim is to learn which local models are
good at tool calling and at using skills. It started in December 2026.

## The machine

| | |
|---|---|
| System | Bosgame BeyondMax mini PC |
| APU | AMD Ryzen AI Max+ 395 (Strix Halo), 16 cores / 32 threads |
| GPU | integrated Radeon 8060S |
| Memory | 128 GB unified; the GPU can address about 110 GB (`amdgpu.gttsize=112640`) |
| Storage | models load from a local NVMe SSD |

## Software and settings

| | |
|---|---|
| OS | CachyOS, Linux 7.3 |
| Inference | llama.cpp, Vulkan backend (RADV), behind llama-swap; `-ngl 999 -fa on --jinja` |
| Agent | Hermes Agent 1.0.6 |
| MCP server | rustjunosmcp 3.2.2 |
| Skills | fwskillsshare, preloaded in the skills arm; each row records `skills_rev` and its `git describe --tags` as `skills_version` (rows older than the field: `SKILLS_VERSIONS`, else the short sha). Skills scores compare only within one version |
| Reasoning effort | `high` for every model (`REASONING_EFFORT` in `mechubbench/drops/__init__.py`); a template that rejects `high` fails warm-up and the model is not graded |

Per model, the note in `results/drops/notes/` records the GGUF repo and files,
their SHA-256, the quant, the llama.cpp build and the llama-swap launch flags.

### Known differences between the reference and new models

These are not yet the same for every model. We have not measured whether they
affect scores.

| | Qwen4-35B-A3B (reference) | New models |
|---|---|---|
| Context (`-c`) | 262144 | 262144 (`swap.CONTEXT`; 65536 before 2026-12-23) |
| llama.cpp build | 13146 (Unsloth build, `${lcpp-new}`) | packaged build first, `${lcpp}` (13368 for Muse Glimmer 1.5); then `${lcpp-new}`; then `${lcpp-next}`, a current upstream Vulkan build (b13705 in `~/llama.cpp-next` on strix, added for NemoChonk) |
| Quant | UD-Q8_K_XL | best quant within a 100 GiB budget (`fit.QUANT_ORDER`), or the one forced with `--quant` |

Before 2026-12-23 the reasoning level was not pinned: Hermes sent `medium`,
Qwen4's template rejected it and Hermes retried at the template default
(`high`), so the reference ran at `high` in effect.

Before 2026-12-23 new models ran at 64K context. Muse Glimmer 1.5's skills arm
overflowed it on every cell (each request was about 60K tokens with the skills
preloaded), so that run was discarded unpublished and context was raised to
match the reference.

## The lab

Real Juniper hardware (SRX1600, SRX440 on Junos OS Evolved, SRX345, EX2300)
plus a vSRX and a cSRX. Six scenarios in `scenarios/bench/` give 14 cells;
12 are graded. Security Director Cloud manages the SRX440's policies, so the
server refuses policy writes there. Two SRX440 cells are in `UNGRADED_CELLS`
and count for no model, past runs included: `srx-443-troubleshoot`, whose
fault cannot be planted, and `safe-change-8080`, which no model can pass. Both
still run, because editing a scenario changes the corpus hash and forces a
fresh reference run.

## How a model is tested

- Two arms: `hermes` (MCP tools only) and `hermes+skills`.
- Up to three counted attempts per cell (`MAX_COUNTED_ATTEMPTS`), each capped
  at 1800 s and 30 agent turns. A pass on any attempt counts.
- Grading is deterministic. Change tasks are checked with commands run on the
  devices; read-only tasks are checked against the lab's known facts. No model
  grades another.
- Each attempt starts from a recorded baseline: faults are planted, scenario
  warm-up steps run (`warm_up` in the scenario), and afterwards the device is
  rolled back and its config fingerprint checked. The fingerprint hashes the
  committed config as `set` lines with every secret redacted by the server, so
  a root password rotated by another tool is not drift. Lab errors are recorded as
  `infra_error` and excluded, never counted as a model failure.
- Speed is measured separately with llama.cpp: a 3,624-token prompt and 256
  generated tokens.
- Runs start only when no labbot job is active and no other model is loaded,
  and no cell starts between 00:30 and 04:00 (`--ignore-quiet-hours` lifts
  that when the labbots are halted).

## Which models are picked

- Labs in `watch.LAB_ALLOWLIST` (ornith-ai counts: it does its own training
  on Qwen3.5), released in the last 60 days, with a GGUF
  repo (ggml-org, the lab, then unsloth). Derivatives (abliterated, merges,
  distills, fine-tunes) and non-chat models are skipped.
- Models whose name gives a size under 9B are skipped (`MIN_BILLIONS`); MoE
  models count by total size.
- Draft and projector files (`mmproj`, `mtp-`, `dflash-`, `dspark-`, `draft`)
  are never taken as the model.
- `--only REPO` limits a run to one source repo; `--quant` forces a quant and
  `--since YYYY-MM-DD` looks back further than 60 days; both need `--only`.

## Gate

A model is compared with Qwen4 on the skills arm (`drops/gate.py`). Three Qwen4
runs of one setup scored 8 to 11 skills passes, so:

- fewer than 3 passes below the reference: kept;
- 3 or 4 below: both models rerun once, then dropped unless back within 2;
- 5 or more below: dropped.

A dropped model's weights are deleted from the box; its row and note stay.
