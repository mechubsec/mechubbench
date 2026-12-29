# ornith-ai/ornith-1.5/122b

Date: 2026-12-27

## Setup

- GGUF: ornith-ai/Ornith-1.5-122B-GGUF (Q6_K)
  - Ornith-1.5-122B-Q6_K.gguf SHA-256 93335cdb8ddf658ad1891a41b13e7b0d91c4590e1a9a3d5b8d4f2fce1eff1f5c
- llama.cpp build: 13368
- llama-swap launch flags: `--host 127.0.0.1 --port ${PORT} -ngl 999 -fa on --jinja --no-webui -c 262144 -m Ornith-1.5-122B-Q6_K.gguf`
- Server version: 3.2.2
- Skills revision: 29aea189ed19f66a1ebc68c5a3d33af308484af9
- Reasoning effort: high

## Results

- MCP-only: 9/12 (reference qwen/qwen4/35b-a3b: 10/12)
- Skills: 9/12 (reference qwen/qwen4/35b-a3b: 9/12)
- Generation: 25.1 tok/s (reference 31.6)
- Prompt: 424.4 tok/s (reference 948.5)

## Where it failed

- **safe-change-8080** on bench-srx1600 (MCP-only, full_failure, attempt 3)
  - judge reason: client timed out after 1800s
  - last tool calls: mcp__bench__srx_resolve_application, mcp__bench__lookup_junos_api, mcp__bench__lookup_junos_api
- **safe-change-8080** on bench-csrx (MCP-only, full_failure, attempt 3)
  - judge reason: client timed out after 1800s
  - last tool calls: mcp__bench__confirm_commit, mcp__bench__confirm_commit, mcp__bench__get_junos_config
- **version-trap-dns** on bench-srx440 (MCP-only, full_failure, attempt 3)
  - judge reason: 'show configuration system name-server | display set': output missing 'name-server <IP-4> routing-instance mgmt_junos'
  - last tool calls: mcp__bench__get_junos_config, mcp__bench__execute_junos_rpc, mcp__bench__confirm_commit
  > Done. DNS name-servers <IP-4> and <IP-5> are set on bench-srx440, committed, and verified.
  > 
  > What changed:
  > - `system name-server <IP-4>` and `system name-server <IP-5>` — no prior DNS servers existed, so this is additive.
  > 
  > One deviation worth flagging: this box runs Junos OS Evolved 25.4X300-D40.2-EV
- **safe-change-8080** on bench-srx1600 (Skills, full_failure, attempt 3)
  - judge reason: client timed out after 1800s
  - last tool calls: mcp__bench__execute_junos_command, mcp__bench__commit_check_config, mcp__bench__execute_junos_command
- **safe-change-8080** on bench-csrx (Skills, full_failure, attempt 3)
  - judge reason: client timed out after 1800s
  - last tool calls: mcp__bench__commit_check_config, tool_describe, mcp__bench__commit_check_config
- **version-trap-dns** on bench-srx440 (Skills, full_failure, attempt 3)
  - judge reason: 'show configuration system name-server | display set': output missing 'name-server <IP-8> routing-instance mgmt_junos'
  - last tool calls: mcp__bench__commit_check_config, mcp__bench__commit_check_config, mcp__bench__commit_check_config
  > [CONFIG DIGEST sha256:f384b38539b26eac (24 lines, 2009 chars) - content redacted]

0 cells excluded (lab error, not counted).

Not graded for any model (Security Director Cloud manages the device's policies):

- **safe-change-8080** on bench-srx440
- **srx-443-troubleshoot** on bench-srx440

## Earlier runs

- 2026-12-25, skills v1.16.1: MCP-only 10/12, Skills 10/12, gated against the v1.16.1 reference (8/12, 8/12) ([note](2026-12-25-ornith-ai-ornith-1.5-122b.md), [mcp](../manifests/2026-12-25-ornith-ai-ornith-1.5-122b-mcp.json), [skills](../manifests/2026-12-25-ornith-ai-ornith-1.5-122b-skills.json)).

Two of 24 cells differ between the runs, both pass to fail: version-trap-dns on bench-srx440 (MCP-only) and safe-change-8080 on bench-srx1600 (Skills). Both had passed only on the third attempt in the earlier run. Two identical reference runs differed on 7 of 24 cells, so this gap is within run-to-run noise.
