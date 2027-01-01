<p align="center"><img src="mechub-mark.svg" width="64" alt="mechub mark"></p>

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="core-axiom.svg">
    <img src="core-axiom-light.svg" width="604" alt="Core axiom: Deterministic decides. The model explains. A human approves.">
  </picture>
</p>

<h1 align="center">mechubbench</h1>

<p align="center">
  <a href="CHANGELOG.md"><img alt="mechubbench version" src="https://img.shields.io/badge/mechubbench-unreleased-BA3909.svg"></a>
  <a href="https://github.com/mechubsec/mechubbench/actions/workflows/test.yml"><img alt="CI" src="https://github.com/mechubsec/mechubbench/actions/workflows/test.yml/badge.svg"></a>
  <a href="LICENSE"><img alt="License: MIT" src="https://img.shields.io/badge/license-MIT-393834.svg"></a>
</p>

mechubbench is a benchmark that measures how well an LLM calls tools on network automation tasks. It runs scenarios against a model or an AI agent client and scores the tool calls and results. It covers Junos, SRX and PAN-OS tasks.

## How to install

### Manual

You need Git, [uv](https://docs.astral.sh/uv/), Python 3.11 or newer, and a stable Rust toolchain from [rustup](https://rustup.rs).

```bash
git clone https://github.com/mechubsec/mechubbench
cd mechubbench
uv sync
bash scripts/vendor_mecmcp_redact.sh
uv run bench lint scenarios/
```

The script builds `mecmcp-redact`, which removes secrets from results before they are saved. It fails if you have set a custom Cargo target directory; in that case run it as `CARGO_TARGET_DIR="$PWD/.mecmcp-redact/src/target" bash scripts/vendor_mecmcp_redact.sh`.

### With an AI agent

Paste this into your AI coding agent:

```text
Install mechubbench from https://github.com/mechubsec/mechubbench.
It needs Git, uv, Python 3.11 or newer and a stable Rust toolchain. Tell me before
you install any of them. Clone the repository, and inside it run "uv sync" and then
"bash scripts/vendor_mecmcp_redact.sh". If that script can't find the built binary
because a custom Cargo target directory is set, run it as
CARGO_TARGET_DIR="$PWD/.mecmcp-redact/src/target" bash scripts/vendor_mecmcp_redact.sh
Check the install with "uv run bench lint scenarios/"; it must report all scenarios valid.
Then ask me for the model name and the URL of my OpenAI-compatible endpoint. Never ask
me for passwords, keys or tokens. Don't run a benchmark until I approve it, and
don't use agent mode or "bench matrix" against any device without my approval.
```

## How to use

Start a model server with an OpenAI-compatible API. The default is Ollama at `http://127.0.0.1:11434/v1`.

```bash
uv run bench run --model llama3.2:3b --scenarios scenarios/ --out manifest.json
uv run bench lint scenarios/
```

The default mode is `blind`: the model answers once and no tool is run.

| Flag for `bench run` | What it does |
|------|--------------|
| `--endpoint <url>` | Use another model server |
| `--tools <file>` | Tool definitions to offer (default `tools/junos-tools.json`) |
| `--mode agentic` | Multi-turn run with real tool calls on lab devices; needs `--mcp-endpoint` and a token |

Published results for new open-weight models are at [mechub.org/benchmarks](https://mechub.org/benchmarks/) and in [results/drops/LEADERBOARD.md](results/drops/LEADERBOARD.md).

The [reference](docs/reference.md) covers agent mode, the client matrix on lab devices, reports, the scenario format and tests. [Model-drop benchmark](docs/model-drops.md) describes how new models are tested.

## Reporting a vulnerability

Please report vulnerabilities privately, not in a public issue: [open a private report](https://github.com/mechubsec/mechubbench/security/advisories/new). See the [security policy](https://github.com/mechubsec/.github/blob/main/SECURITY.md).

## Version history

Versions and the features added in each one are in [CHANGELOG.md](CHANGELOG.md).

---

> **Unofficial / community project.** This is an independent project. It is not affiliated with, endorsed by, sponsored by or supported by Hewlett Packard Enterprise, Juniper Networks, Palo Alto Networks, Anthropic or OpenAI. Product names and trademarks belong to their owners and are used only to say what this software works with. For product support and licensing, contact the vendor. <!-- gitleaks:allow (fixed notice wording, not an SNMP community) -->

<p align="center"><sub>a mechub project · <a href="https://github.com/mechubsec">github.com/mechubsec</a></sub></p>
