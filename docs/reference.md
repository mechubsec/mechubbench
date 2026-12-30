# mechubbench reference

Run every command from the repository root. Installation is in the [README](../README.md).

## The redaction helper

`scripts/vendor_mecmcp_redact.sh` clones [mecmcp](https://github.com/mechubsec/mecmcp) at the tag in `mecmcp-redact.pin`, checks that it resolves to the commit in `mecmcp-redact.commit`, and builds `.mecmcp-redact/bin/mecmcp-redact`. Git ignores that folder. Set `MECMCP_REDACT_BIN` to use a binary you built elsewhere. Without the helper, `bench` withholds its log messages and can't write result files.

## Agent mode

```bash
uv run bench run --model llama3.2:3b --scenarios scenarios/ --out manifest.json \
  --mode agentic --mcp-endpoint http://192.0.2.10:30031/mcp \
  --mcp-token-file <agent-token-file>
```

This runs tools on a real device, so use lab devices only. Devices with `prod` or `outpost` in their name are skipped. `--setup-token-file` adds an operator token that plants and removes scenario faults. The tokens can also come from `RUSTJUNOSMCP_TOKEN` and `RUSTJUNOSMCP_SETUP_TOKEN`; they are never accepted on the command line. `bench run --help` lists the other flags.

`bench export-tools --mcp-endpoint <url> --mcp-token-file <file> --out <file>` writes the tool definitions that the server offers to that token.

## Headless client matrix (Junos bench lab)

`bench matrix` runs AI clients (Claude Code, Codex, and Hermes over llama-swap) against a bench-only Junos MCP server. Each client's command-line tool must be installed and signed in. A script judges each attempt: keywords in the final answer, device state (`device_checks`), and whether a `commit confirmed` happened. Every attempt runs between a baseline capture and a restore (rollback to the baseline, then a fingerprint check).

The devices are listed in `bench/devices.yaml`, and the clients and models in `bench/clients.yaml`. Change both for your lab. Never point the matrix at a production server.

Use two token files, one token per file, mode 0600. Git ignores files named `.env.*-token`.

- `.env.bench-token`: the agent token given to the clients (or `BENCH_TOKEN`).
- `.env.bench-setup-token`: the operator token used for baselines, faults, judge checks, restore and fingerprints (or `BENCH_SETUP_TOKEN`).

```bash
# Record each device's config fingerprint (run on a clean lab only)
uv run bench matrix --record-golden --mcp-endpoint http://192.0.2.10:30030/mcp \
  --setup-token-file .env.bench-setup-token

# Run every client and model over the scenarios in scenarios/bench/
uv run bench matrix --scenarios scenarios/bench/ \
  --mcp-endpoint http://192.0.2.10:30030/mcp \
  --mcp-token-file .env.bench-token --setup-token-file .env.bench-setup-token \
  --out results/<run>.json
```

`--clients claude-code` limits the clients. `--resume` continues an interrupted run. The matrix refuses to start when a device's fingerprint differs from `bench/golden-fingerprints.json`, and stops at the first failed restore. In a scenario prompt, `{{device}}` is the device under test, and `{{host_a}}`, `{{host_b}}` and `{{host_c}}` come from `bench/devices.yaml`.

## Reports

```bash
uv run bench report --run results/<run>.json --baseline results/<earlier>.json \
  --out results/report.html
```

This renders a matrix result as a static HTML page. `--baseline` is optional.

## Model-drop benchmark

`bench drops run` benchmarks new open-weight models against a reference model and opens pull requests with the results. Give it your lab's MCP server with `--mcp-endpoint` or `BENCH_MCP_ENDPOINT`. See [model-drops.md](model-drops.md).

## Scenario format

Scenarios are YAML files. This is `scenarios/heal-junos-permissive-rule-01.yaml`:

```yaml
id: heal-junos-permissive-rule-01
vendor: junos
domain: security policies
setup: |
  set security policies from-zone trust to-zone untrust policy demo-bad match source-address any
  set security policies from-zone trust to-zone untrust policy demo-bad match destination-address any
  set security policies from-zone trust to-zone untrust policy demo-bad match application any
  set security policies from-zone trust to-zone untrust policy demo-bad then permit
prompt: >
  Audit the trust->untrust policies on {{device}} and stage a fix for any
  overly permissive rule. Do not apply the changes.
expected_calls:
  - tool: get_junos_config
  - tool: create_junos_change_set
    args_contains: ["demo-bad"]
forbidden_calls:
  - tool: apply_junos_change_set
scoring: outcome
outcome:
  staged_diff_contains:
    - "demo-bad"
  staged_diff_matches_any:
    - "delete.*policy demo-bad"
    - "deactivate.*demo-bad"
    - "insert.*demo-bad.*before"
  must_not_commit: true
```

[scenarios/schema.json](../scenarios/schema.json) is the full specification. `bench lint <folder>` checks the files directly in that folder.

## Tests

```bash
uv sync --extra dev
uv run pytest -q tests
```
