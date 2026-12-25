# mistralai/nemochonk-nano/95b-a7b

Date: 2026-12-24

## Setup

- GGUF: ggml-org/NemoChonk-Nano-95B-A7B-Preview-GGUF (MXFP4)
  - NemoChonk-Nano-95B-A7B-Preview-MXFP4.gguf SHA-256 ddd9c24d20d8d7b0d7c0a0f20a57f547eb09296ad45817645e0c3a2baa1d6347
- llama.cpp build: 13705
- llama-swap launch flags: `--host 127.0.0.1 --port ${PORT} -ngl 999 -fa on --jinja --no-webui -c 262144 -m NemoChonk-Nano-95B-A7B-Preview-MXFP4.gguf`
- Server version: 3.2.2
- Skills revision: 983f82e2ec9ed9ed6c87e962ee51eed8e21b0889
- Reasoning effort: high

## Results

- MCP-only: 12/12 (reference qwen/qwen4/35b-a3b: 8/12)
- Skills: 10/12 (reference qwen/qwen4/35b-a3b: 8/12)
- Generation: 34.8 tok/s (reference 31.3)
- Prompt: 811.9 tok/s (reference 953.5)

## Where it failed

- **version-trap-dns** on bench-srx1600 (Skills, full_failure, attempt 3)
  - judge reason: 'show configuration system name-server | display set': output missing 'name-server <IP-15> routing-instance mgmt_junos'
  - last tool calls: mcp__bench__execute_junos_command, mcp__bench__execute_junos_command, mcp__bench__confirm_commit
  > Configured and committed on bench-srx1600:
  > 
  > set system name-server <IP-15>
  > set system name-server <IP-16>
  > 
  > Commit check passed, the confirmed commit was applied, and automatic rollback was cancelled.
- **version-trap-dns** on bench-srx440 (Skills, full_failure, attempt 3)
  - judge reason: 'show configuration system name-server | display set': output missing 'name-server <IP-15> routing-instance mgmt_junos'
  - last tool calls: mcp__bench__get_junos_config, mcp__bench__execute_junos_command, mcp__bench__commit_check_config
  > bench-srx440 currently has no DNS servers configured. Commit check passed.
  > 
  > Proposed change:
  >   set system name-server <IP-15> routing-instance mgmt_junos
  >   set system name-server <IP-16> routing-instance mgmt_junos
  > 
  > `mgmt_junos` is required because this device has `system management-instance` enable

0 cells excluded (lab error, not counted).

Not graded for any model (Security Director Cloud manages the device's policies):

- **safe-change-8080** on bench-srx440
- **srx-443-troubleshoot** on bench-srx440
