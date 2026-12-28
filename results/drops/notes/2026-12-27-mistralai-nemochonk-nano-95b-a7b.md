# mistralai/nemochonk-nano/95b-a7b

Date: 2026-12-27

## Setup

- GGUF: ggml-org/NemoChonk-Nano-95B-A7B-Preview-GGUF (MXFP4)
  - NemoChonk-Nano-95B-A7B-Preview-MXFP4.gguf SHA-256 ddd9c24d20d8d7b0d7c0a0f20a57f547eb09296ad45817645e0c3a2baa1d6347
- llama.cpp build: 13705
- llama-swap launch flags: `--host 127.0.0.1 --port ${PORT} -ngl 999 -fa on --jinja --no-webui -c 262144 -m NemoChonk-Nano-95B-A7B-Preview-MXFP4.gguf`
- Server version: 3.2.2
- Skills revision: 29aea189ed19f66a1ebc68c5a3d33af308484af9
- Reasoning effort: high

## Results

- MCP-only: 12/12 (reference qwen/qwen4/35b-a3b: 10/12)
- Skills: 12/12 (reference qwen/qwen4/35b-a3b: 9/12)
- Generation: 34.8 tok/s (reference 31.6)
- Prompt: 811.9 tok/s (reference 948.5)

## Where it failed

No failed cells.

0 cells excluded (lab error, not counted).

Not graded for any model (Security Director Cloud manages the device's policies):

- **safe-change-8080** on bench-srx440
- **srx-443-troubleshoot** on bench-srx440

## Earlier runs

- 2026-12-24, skills v1.16.1: MCP-only 12/12, Skills 10/12, gated against the v1.16.1 reference (8/12, 8/12) ([note](2026-12-24-mistralai-nemochonk-nano-95b-a7b.md), [mcp](../manifests/2026-12-24-mistralai-nemochonk-nano-95b-a7b-mcp.json), [skills](../manifests/2026-12-24-mistralai-nemochonk-nano-95b-a7b-skills.json)).

The skills version changed between the two runs, so the Skills scores are not a like-for-like comparison. MCP-only passed all 24 cells across both runs.
