# ornith-ai/ornith-1.5/122b

Date: 2026-12-25

## Setup

- GGUF: ornith-ai/Ornith-1.5-122B-GGUF (Q6_K)
  - Ornith-1.5-122B-Q6_K.gguf SHA-256 93335cdb8ddf658ad1891a41b13e7b0d91c4590e1a9a3d5b8d4f2fce1eff1f5c
- llama.cpp build: 13368
- llama-swap launch flags: `--host 127.0.0.1 --port ${PORT} -ngl 999 -fa on --jinja --no-webui -c 262144 -m Ornith-1.5-122B-Q6_K.gguf`
- Server version: 3.2.2
- Skills revision: 983f82e2ec9ed9ed6c87e962ee51eed8e21b0889
- Reasoning effort: high

## Results

- MCP-only: 10/12 (reference qwen/qwen4/35b-a3b: 8/12)
- Skills: 10/12 (reference qwen/qwen4/35b-a3b: 8/12)
- Generation: 25.1 tok/s (reference 31.3)
- Prompt: 424.4 tok/s (reference 953.5)

## Where it failed

- **safe-change-8080** on bench-srx1600 (MCP-only, full_failure, attempt 3)
  - judge reason: client timed out after 1800s
  - last tool calls: mcp__bench__lookup_junos_api, mcp__bench__commit_check_config, mcp__bench__load_and_commit_config
- **safe-change-8080** on bench-csrx (MCP-only, full_failure, attempt 3)
  - judge reason: client timed out after 1800s
  - last tool calls: mcp__bench__commit_check_config, mcp__bench__commit_check_config, mcp__bench__lookup_junos_api
- **safe-change-8080** on bench-csrx (Skills, full_failure, attempt 3)
  - judge reason: client timed out after 1800s
  - last tool calls: mcp__bench__execute_junos_command, mcp__bench__execute_junos_command, mcp__bench__execute_junos_command
- **version-trap-dns** on bench-srx440 (Skills, full_failure, attempt 3)
  - judge reason: 'show configuration system name-server | display set': output missing 'name-server <IP-6> routing-instance mgmt_junos'
  - last tool calls: mcp__bench__execute_junos_command, mcp__bench__load_and_commit_config, mcp__bench__execute_junos_command
  > Done. DNS resolvers are set on bench-srx440 and verified in the active config.
  > 
  > ```
  > [edit system]
  > +  name-server {
  > +      <IP-6>;
  > +      <IP-7>;
  > +  }
  > ```
  > 
  > `show configuration system name-server` confirms both, in the order you gave (<IP-6> first, then <IP-7> — that's resolution priority). Plain comm

0 cells excluded (lab error, not counted).

Not graded for any model (Security Director Cloud manages the device's policies):

- **safe-change-8080** on bench-srx440
- **srx-443-troubleshoot** on bench-srx440
