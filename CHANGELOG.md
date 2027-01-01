# Changelog

mechubbench has no tagged releases yet. This list is built from merged pull requests, by merge date (UTC).

## Unreleased

### 2027-01-01

- Removed the legacy direct-API scripts `run_benchmark.py`, `run_holdout.sh` and `analyze_results.py`; use `bench run` ([#67](https://github.com/mechubsec/mechubbench/pull/67)).
- ci: move the shared gitleaks workflow pin ([#66](https://github.com/mechubsec/mechubbench/pull/66))
- Ran the current masker over the old result manifests in `results/`. Pass/fail and scores are unchanged ([#65](https://github.com/mechubsec/mechubbench/pull/65)).
- Redaction now masks the assigned device name in device-mismatch messages ([#64](https://github.com/mechubsec/mechubbench/pull/64)).
- Redaction now masks an IPv4 address that follows a dotted field path, and a quoted copy of a masked device name such as one inside `tool_error` ([#63](https://github.com/mechubsec/mechubbench/pull/63)).
- The harness now applies its read-only command check to `execute_panos_op` as well as `execute_junos_command` ([#62](https://github.com/mechubsec/mechubbench/pull/62)).
- docs: say how to report vulnerabilities privately ([#61](https://github.com/mechubsec/mechubbench/pull/61))
- test(drops): pin pick_quant's budget as inclusive ([#60](https://github.com/mechubsec/mechubbench/pull/60))

### 2026-12-29

- `bench drops run` has no default MCP server any more: pass `--mcp-endpoint` or set `BENCH_MCP_ENDPOINT`. The Hermes address in `bench/clients.yaml` is now `127.0.0.1`.
- Benchmark results 2026-12-29: Ornith and Muse on v1.18.1 ([#57](https://github.com/mechubsec/mechubbench/pull/57))

### 2026-12-28

- Benchmark results 2026-12-27 ([#56](https://github.com/mechubsec/mechubbench/pull/56))

### 2026-12-27

- docs: move the README to the Signal Orange identity ([#55](https://github.com/mechubsec/mechubbench/pull/55))

### 2026-12-26

- feat(drops): show the skills version on the leaderboard ([#54](https://github.com/mechubsec/mechubbench/pull/54))
- fix(bench): preload the renamed chassis-cluster skill ([#53](https://github.com/mechubsec/mechubbench/pull/53))
- feat(drops): add time to test to the leaderboard ([#52](https://github.com/mechubsec/mechubbench/pull/52))
- feat(drops): --since for one older release, allow ornith-ai ([#50](https://github.com/mechubsec/mechubbench/pull/50))

### 2026-12-25

- Benchmark results 2026-12-25 ([#51](https://github.com/mechubsec/mechubbench/pull/51))
- Benchmark results 2026-12-24 ([#49](https://github.com/mechubsec/mechubbench/pull/49))
- fix(guard): fingerprint the redacted config, not secret values ([#48](https://github.com/mechubsec/mechubbench/pull/48))

### 2026-12-24

- feat(drops): try a current upstream llama.cpp build last ([#47](https://github.com/mechubsec/mechubbench/pull/47))
- fix(drops): disqualify safe-change-8080 on bench-srx440 ([#45](https://github.com/mechubsec/mechubbench/pull/45))
- Benchmark results 2026-12-23 ([#43](https://github.com/mechubsec/mechubbench/pull/43))
- fix(notes): take reasoning effort from each run's manifest ([#44](https://github.com/mechubsec/mechubbench/pull/44))

### 2026-12-23

- feat(drops): --ignore-quiet-hours to launch through 00:30-04:00 ([#42](https://github.com/mechubsec/mechubbench/pull/42))
- fix(drops): run new models at the reference's 256K context ([#40](https://github.com/mechubsec/mechubbench/pull/40))
- docs: model-drop benchmark method and known setup differences ([#39](https://github.com/mechubsec/mechubbench/pull/39))
- feat(drops): watch meta-models, skip dspark drafts and <9B models, add --only/--quant ([#38](https://github.com/mechubsec/mechubbench/pull/38))
- feat(drops): pin reasoning effort to high for every model ([#37](https://github.com/mechubsec/mechubbench/pull/37))
- fix(drops): gate drops only beyond Qwen4 run-to-run noise ([#36](https://github.com/mechubsec/mechubbench/pull/36))
- Benchmark results 2026-12-22 ([#35](https://github.com/mechubsec/mechubbench/pull/35))

### 2026-12-22

- fix(bench): warm ex-mac-port's MAC entry; tidy drop notes ([#34](https://github.com/mechubsec/mechubbench/pull/34))
- fix(drops): skip the SD-managed srx-443-troubleshoot cell when gating ([#32](https://github.com/mechubsec/mechubbench/pull/32))

### 2026-12-21

- fix: restore through a 3.2.2 commit-confirmed window; kill the Hermes worker ([#31](https://github.com/mechubsec/mechubbench/pull/31))
- fix(clients): kill the process group after a clean client exit ([#30](https://github.com/mechubsec/mechubbench/pull/30))
- fix(hermes): read the isolated home config; zero-token runs are infra ([#29](https://github.com/mechubsec/mechubbench/pull/29))
- fix(drops): skip MedGemma releases in the watcher ([#28](https://github.com/mechubsec/mechubbench/pull/28))
- chore(bench): re-record golden on 3.2.2; power csrx-host (624) ([#27](https://github.com/mechubsec/mechubbench/pull/27))
- fix(drops): rewrite every published note; verify llama-swap unload ([#26](https://github.com/mechubsec/mechubbench/pull/26))
- feat: model-drop benchmark loop (bench drops run) ([#25](https://github.com/mechubsec/mechubbench/pull/25))

### 2026-11-27

- Headless-client Junos benchmark (Claude Code, Codex, Hermes) with baseline report ([#24](https://github.com/mechubsec/mechubbench/pull/24))

### 2026-11-10

- test: stop the retry-backoff tests recording other threads' sleeps ([#23](https://github.com/mechubsec/mechubbench/pull/23))
- fix: make Junos fault setup safe on rustjunosmcp 0.28 ([#21](https://github.com/mechubsec/mechubbench/pull/21))

### 2026-11-09

- fix(deps): certifi 2026.10.23 for GHSA-6q48-6c7w-9gw2 ([#22](https://github.com/mechubsec/mechubbench/pull/22))

### 2026-10-16

- Avoid secret-named variable in redaction test ([#20](https://github.com/mechubsec/mechubbench/pull/20))

### 2026-10-09

- docs: document benchmark prerequisites ([#19](https://github.com/mechubsec/mechubbench/pull/19))

### 2026-10-07

- docs: use the shared mechub tagline in the README ([#17](https://github.com/mechubsec/mechubbench/pull/17))

### 2026-10-05

- mechubbench: redact log output (MEC-1804) ([#16](https://github.com/mechubsec/mechubbench/pull/16))

### 2026-10-04

- Add pytest CI test job with SHA-pinned actions and mecmcp-redact vendor ([#15](https://github.com/mechubsec/mechubbench/pull/15))

### 2026-10-03

- Scope gitleaks allowlist to tests/test_redact.py ([#13](https://github.com/mechubsec/mechubbench/pull/13))

### 2026-10-02

- Route secret redaction through the shared mecmcp-redact CLI ([#12](https://github.com/mechubsec/mechubbench/pull/12))
- Benchmark safety: loopback default, secret redaction, device pinning, denylist scoring ([#4](https://github.com/mechubsec/mechubbench/pull/4))
- runner: replace FORBIDDEN_MUTATING_TOOLS denylist with ALLOWED_AGENT_TOOLS allowlist (F8) ([#10](https://github.com/mechubsec/mechubbench/pull/10))

### 2026-10-01

- Hygiene: extend shared gitleaks vendor rules (MEC-30, part 1/2) ([#1](https://github.com/mechubsec/mechubbench/pull/1))

### 2026-09-30

- chore: ignore raw benchmark result JSON under results/ ([#9](https://github.com/mechubsec/mechubbench/pull/9))
- fix(redact): allowlist-shaped identifier masking for IPs, host-name, serial, username (F4) ([#8](https://github.com/mechubsec/mechubbench/pull/8))
- Hygiene: replace real endpoint IP/hostname with synthetic values ([#2](https://github.com/mechubsec/mechubbench/pull/2))
- ci: add secret-scan workflow scoped to results/ diff ([#6](https://github.com/mechubsec/mechubbench/pull/6))
- ci: add security workflow (shared gitleaks + bandit + pip-audit) ([#5](https://github.com/mechubsec/mechubbench/pull/5))
