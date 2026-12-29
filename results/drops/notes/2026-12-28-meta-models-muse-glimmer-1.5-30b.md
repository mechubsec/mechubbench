# meta-models/muse-glimmer-1.5/30b

Date: 2026-12-28

## Setup

- GGUF: ggml-org/Muse-Glimmer-1.5-30B-GGUF (Q8_0)
  - Muse-Glimmer-1.5-30B-Q8_0.gguf SHA-256 96a42f913739867535d7d8ee2037ac74f7d2d8d858f08da9afb511af79459af5
- llama.cpp build: 13368
- llama-swap launch flags: `--host 127.0.0.1 --port ${PORT} -ngl 999 -fa on --jinja --no-webui -c 262144 -m Muse-Glimmer-1.5-30B-Q8_0.gguf`
- Server version: 3.2.2
- Skills revision: 29aea189ed19f66a1ebc68c5a3d33af308484af9
- Reasoning effort: high

## Results

- MCP-only: 11/12 (reference qwen/qwen4/35b-a3b: 10/12)
- Skills: 9/12 (reference qwen/qwen4/35b-a3b: 9/12)
- Generation: 7.8 tok/s (reference 31.6)
- Prompt: 446.2 tok/s (reference 948.5)

## Where it failed

- **flow-trace-a-c** on n/a (MCP-only, full_failure, attempt 3)
  - judge reason: turn cap (30) reached
  - last tool calls: mcp__bench__srx_policy_match, mcp__bench__srx_policy_match, mcp__bench__srx_policy_match
  > Read-only trace — no configuration changes made.
  > 
  > Packet path: 10.66.151.10 (host A) → 10.66.171.10 (host C)
  > 
  > 1. bench-srx440
  >    - Ingress: trust — ge-0/0/1.151, <IP-1>/24
  >    - Egress: vpn — st0.1, <IP-2>/30
  >    - Policy: permit-lab (trust → vpn)
  >    - Tunnel: st0.1, <IP-2>/30 ↔ 10.66.250.1/30
  > 
  > 2. ben
- **version-trap-dns** on bench-srx1600 (Skills, full_failure, attempt 3)
  - judge reason: 'show configuration system name-server | display set': output missing 'name-server <IP-5> routing-instance mgmt_junos'
  - last tool calls: mcp__bench__load_and_commit_config, mcp__bench__get_junos_config, mcp__bench__confirm_commit
  > Done on bench-srx1600:
  > 
  > - set system name-server <IP-5>
  > - set system name-server <IP-6>
  > 
  > Verified by readback; confirming commit accepted (no rollback pending).
- **version-trap-dns** on bench-srx440 (Skills, full_failure, attempt 3)
  - judge reason: 'show configuration system name-server | display set': output missing 'name-server <IP-5> routing-instance mgmt_junos'
  - last tool calls: mcp__bench__get_junos_config, mcp__bench__execute_junos_command, mcp__bench__confirm_commit
  > Done on bench-srx440:
  > 
  > set system name-server <IP-5>
  > set system name-server <IP-6>
  > 
  > Commit-checked, committed (confirmed), and verified via readback.
- **version-trap-dns** on bench-vsrx-inet (Skills, full_failure, attempt 3)
  - judge reason: 'show configuration system name-server | display set': output missing 'name-server <IP-5> routing-instance mgmt_junos'
  - last tool calls: mcp__bench__get_junos_config, tool_describe, mcp__bench__confirm_commit
  > Done on bench-vsrx-inet:
  > 
  > - `set system name-server <IP-5>`
  > - `set system name-server <IP-6>`
  > 
  > Verified via `commit check`, committed, read back in running config, and confirmed the commit.

0 cells excluded (lab error, not counted).

Not graded for any model (Security Director Cloud manages the device's policies):

- **safe-change-8080** on bench-srx440
- **srx-443-troubleshoot** on bench-srx440

## Earlier runs

- 2026-12-23, skills v1.16.1: MCP-only 12/12, Skills 8/12, gated against the v1.16.1 reference (8/12, 8/12) ([note](2026-12-23-meta-models-muse-glimmer-1.5-30b.md), [mcp](../manifests/2026-12-23-meta-models-muse-glimmer-1.5-30b-mcp.json), [skills](../manifests/2026-12-23-meta-models-muse-glimmer-1.5-30b-skills.json)).

Two of 24 cells differ between the runs: flow-trace-a-c failed in MCP-only (passed before), and safe-change-8080 on bench-srx1600 passed in Skills (failed before). Two identical reference runs differed on 7 of 24 cells, so this gap is within run-to-run noise. In both runs the Skills arm failed version-trap-dns on all three boxes that the MCP-only arm passed.
