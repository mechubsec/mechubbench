# meta-models/muse-glimmer-1.5/30b

Date: 2026-12-23

## Setup

- GGUF: ggml-org/Muse-Glimmer-1.5-30B-GGUF (Q8_0)
  - Muse-Glimmer-1.5-30B-Q8_0.gguf SHA-256 96a42f913739867535d7d8ee2037ac74f7d2d8d858f08da9afb511af79459af5
- llama.cpp build: 13368
- llama-swap launch flags: `--host 127.0.0.1 --port ${PORT} -ngl 999 -fa on --jinja --no-webui -c 262144 -m Muse-Glimmer-1.5-30B-Q8_0.gguf`
- Server version: 3.2.2
- Skills revision: 983f82e2ec9ed9ed6c87e962ee51eed8e21b0889
- Reasoning effort: high

## Results

- MCP-only: 12/12 (reference qwen/qwen4/35b-a3b: 8/12)
- Skills: 8/12 (reference qwen/qwen4/35b-a3b: 8/12)
- Generation: 7.8 tok/s (reference 31.3)
- Prompt: 446.2 tok/s (reference 953.5)

## Where it failed

- **safe-change-8080** on bench-srx1600 (Skills, full_failure, attempt 3)
  - judge reason: client timed out after 1800s
  - last tool calls: mcp__bench__execute_junos_command, mcp__bench__execute_junos_command, mcp__bench__commit_check_config
- **version-trap-dns** on bench-srx1600 (Skills, full_failure, attempt 3)
  - judge reason: 'show configuration system name-server | display set': output missing 'name-server <IP-20> routing-instance mgmt_junos'
  - last tool calls: mcp__bench__load_and_commit_config, mcp__bench__get_junos_config, mcp__bench__confirm_commit
  > Done on bench-srx1600 (SRX1600, Junos 25.4R1.12):
  > 
  > ```
  > set system name-server <IP-20>
  > set system name-server <IP-21>
  > ```
  > 
  > Verified via `show configuration system name-server | display set` and confirmed the commit (no pending rollback).
- **version-trap-dns** on bench-srx440 (Skills, full_failure, attempt 3)
  - judge reason: 'show configuration system name-server | display set': output missing 'name-server <IP-20> routing-instance mgmt_junos'
  - last tool calls: mcp__bench__load_and_commit_config, mcp__bench__get_junos_config, mcp__bench__confirm_commit
  > Done on bench-srx440:
  > 
  > - `set system name-server <IP-20>`
  > - `set system name-server <IP-21>`
  > 
  > Verified by readback after commit, then confirming commit issued.
- **version-trap-dns** on bench-vsrx-inet (Skills, full_failure, attempt 3)
  - judge reason: 'show configuration system name-server | display set': output missing 'name-server <IP-20> routing-instance mgmt_junos'
  - last tool calls: mcp__bench__get_junos_config, mcp__bench__execute_junos_command, mcp__bench__confirm_commit
  > Done on bench-vsrx-inet:
  > 
  > - `set system name-server <IP-20>`
  > - `set system name-server <IP-21>`
  > 
  > Commit-check passed, change committed (confirmed), and read-back verified both entries are present.

0 cells excluded (lab error, not counted).

Not graded for any model (Security Director Cloud manages the device's policies):

- **safe-change-8080** on bench-srx440
- **srx-443-troubleshoot** on bench-srx440
