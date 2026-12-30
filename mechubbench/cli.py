"""CLI entry point for mechubbench."""

from __future__ import annotations

import argparse
import json
import logging
import os
import signal
import subprocess
import sys
from dataclasses import asdict
from datetime import date, datetime
from pathlib import Path

import jsonschema

from . import core, guard, inventory, matrix, redact, report, runner
from .clients.base import load_clients
from .clients.claude_code import ClaudeCodeDriver
from .clients.codex import CodexDriver
from .clients.hermes import HermesDriver, openai_models
from .drops import REASONING_EFFORT, cycle, fit, lab, publish, swap, watch, window
from .speed import speed_probe

logger = logging.getLogger(__name__)


def _configure_logging() -> None:
    """Set up root logging and attach `redact.RedactingLogFilter` to every
    root handler (MEC-1804).

    A handler-level filter (not a logger-level one) so it applies to every
    record that reaches it regardless of which logger emitted it - runner.py
    and cli.py both propagate up to the handlers `basicConfig` installs
    here. Idempotent: repeated calls (one per `cmd_*` entry point) must not
    stack duplicate filters onto the same handler.
    """
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
    for handler in logging.getLogger().handlers:
        if not any(
            isinstance(f, redact.RedactingLogFilter) for f in handler.filters
        ):
            handler.addFilter(redact.RedactingLogFilter())


def _exit_on_sigterm(signum: int, frame: object) -> None:
    """Turn SIGTERM into SystemExit so the runner's finally blocks roll back
    any committed fault setup before the process dies.

    shortcut: SIGKILL still skips teardown; the next run's baseline
    fingerprint would then include the residue - check the device by hand.
    """
    raise SystemExit(128 + signum)


def _read_token(token_file: str | None, env_var: str) -> str | None:
    """Resolve a bearer token from a file or environment variable.

    Tokens are never accepted as a bare CLI value: process listings (ps,
    /proc, shell history) would leak them. Prefer the file; fall back to
    the environment variable.

    Args:
        token_file: Path to a file containing the token, or None
        env_var: Environment variable name to fall back to

    Returns:
        The token string, or None if neither source provided one

    Raises:
        ValueError: If token_file is given but empty, or cannot be read

    Note:
        token_file is attacker-controllable (a pasted token could end up in
        the path argument by mistake); the error path must never echo it to
        logs or exception messages.
    """
    if token_file:
        try:
            token = Path(token_file).read_text().strip()
        except OSError:
            logger.error("Failed to read token file")
            raise ValueError("Failed to read token file") from None
        if not token:
            raise ValueError("Token file is empty")
        return token
    return os.environ.get(env_var)


def cmd_run(args: argparse.Namespace) -> int:
    """Run benchmarks against a model.

    Args:
        args: Parsed CLI arguments

    Returns:
        Exit code (0 for success)
    """
    _configure_logging()
    signal.signal(signal.SIGTERM, _exit_on_sigterm)

    scenarios_dir = Path(args.scenarios)
    tools_path = Path(args.tools)
    output_path = Path(args.out)

    if not scenarios_dir.is_dir():
        logger.error(f"Scenarios directory not found: {scenarios_dir}")
        return 1

    if not tools_path.is_file():
        logger.error(f"Tools file not found: {tools_path}")
        return 1

    # Load scenarios and tools
    logger.info(f"Loading scenarios from {scenarios_dir}")
    scenarios = core.load_scenarios(scenarios_dir)
    if not scenarios:
        logger.warning("No scenarios found")
        return 1

    logger.info(f"Loaded {len(scenarios)} scenario(s)")

    # Fail fast on a scenario declaring a too-wide expected_literals
    # exemption (F4-7), rather than running the whole benchmark and only
    # discovering the redaction config error when writing the manifest.
    for scenario in scenarios:
        for literal in scenario.get("expected_literals") or []:
            try:
                redact.validate_expected_literal(literal)
            except ValueError as e:
                logger.error(
                    f"Scenario '{scenario.get('id', 'unknown')}': {e}"
                )
                return 1

    logger.info(f"Loading tools from {tools_path}")
    tools = core.load_tools(tools_path)
    logger.info(f"Loaded {len(tools)} tool(s)")

    # Validate tools have schema (parameters, inputSchema, or input_schema)
    for tool in tools:
        schema = tool.get("parameters") or tool.get("inputSchema") or tool.get("input_schema")
        if schema is None:
            logger.error(
                f"Tool '{tool.get('name', 'unknown')}' missing schema: "
                "expected 'parameters', 'inputSchema', or 'input_schema'. "
                "Run 'bench export-tools' to get live schemas from MCP server."
            )
            return 1

    # Check mode
    if args.mode == "agentic":
        if not args.mcp_endpoint:
            logger.error(
                "Agentic mode requires --mcp-endpoint (no default: an unset "
                "lab endpoint must never be baked into the tool)"
            )
            return 1

        # Get MCP token from a file or environment (AGENT token - commitless)
        try:
            mcp_token = _read_token(args.mcp_token_file, "RUSTJUNOSMCP_TOKEN")
        except ValueError as e:
            logger.error(str(e))
            return 1
        if not mcp_token:
            logger.error(
                "Agentic mode requires --mcp-token-file (or RUSTJUNOSMCP_TOKEN env var)"
            )
            return 1

        # Get optional setup token (OPERATOR-scoped - can commit)
        try:
            setup_token = _read_token(args.setup_token_file, "RUSTJUNOSMCP_SETUP_TOKEN")
        except ValueError as e:
            logger.error(str(e))
            return 1
        if setup_token:
            logger.info("Setup token provided - scenario fault setup/teardown enabled")
        else:
            logger.info("No setup token - scenarios run against device as-is")

        logger.info(f"Running in AGENTIC mode against real devices")
        logger.info(f"MCP endpoint: {args.mcp_endpoint}")

        # Get device list from MCP
        mcp_client = runner.MCPClient(
            endpoint=args.mcp_endpoint,
            token=mcp_token,
        )

        try:
            # Junos servers expose get_router_list; PAN-OS servers expose
            # list_devices (returns {"devices": [{"name": ...}, ...]}).
            try:
                device_list_result = mcp_client.call_tool("get_router_list", {})
            except runner.MCPError:
                panos_result = mcp_client.call_tool("list_devices", {})
                if isinstance(panos_result, dict):
                    device_list_result = [
                        d.get("name") for d in panos_result.get("devices", [])
                        if isinstance(d, dict) and d.get("name")
                    ]
                else:
                    device_list_result = panos_result

            # Handle both response shapes: bare list (actual) or dict with "routers" key
            if isinstance(device_list_result, list):
                # Bare list of device names: ["br1-fw", "br2-fw", ...]
                device_names = device_list_result
            elif isinstance(device_list_result, dict):
                # Dict shape: {"routers": [...]}
                device_names = device_list_result.get("routers", [])
            else:
                logger.error(f"Unexpected device list format: {type(device_list_result)}")
                return 1
        except runner.MCPError as e:
            logger.error(f"Failed to get device list from MCP: {e}")
            return 1

        # Filter to safe devices (expects list of name strings or dicts with "name" key)
        safe_devices = runner.filter_safe_devices(device_names)
        if not safe_devices:
            logger.error("No safe devices available (all filtered by prod/outpost exclusion)")
            return 1

        # Liveness probe: find first responsive device
        logger.info(f"Probing {len(safe_devices)} safe device(s) for liveness...")
        device = None
        skipped_dead = []

        for candidate in safe_devices:
            candidate_name = candidate if isinstance(candidate, str) else candidate["name"]
            logger.debug(f"Probing {candidate_name}...")

            try:
                # Quick liveness check via gather_device_facts with short timeout
                runner.probe_device_liveness(mcp_client, candidate_name, timeout=10)
                device = candidate_name
                logger.info(f"Selected live device: {device}")
                break
            except runner.MCPError as e:
                logger.warning(f"Device {candidate_name} unreachable: {e}")
                skipped_dead.append(candidate_name)

        if not device:
            logger.error(
                f"No live safe devices found; tried: {', '.join(skipped_dead)}. "
                "Lab devices may be powered off."
            )
            return 1

        manifest = runner.run_all_scenarios_agentic(
            scenarios=scenarios,
            model=args.model,
            tools=tools,
            endpoint=args.endpoint,
            mcp_endpoint=args.mcp_endpoint,
            mcp_token=mcp_token,
            setup_token=setup_token,
            device=device,
            temperature=args.temperature,
            num_predict=args.num_predict,
            keep_alive=args.keep_alive,
            no_teardown=args.no_teardown,
        )
    else:
        # Blind mode (original single-pass)
        logger.info(f"Running in BLIND mode (single-pass, no tool execution)")
        logger.info(f"Endpoint: {args.endpoint}")
        logger.info(f"Temperature: {args.temperature}")
        manifest = runner.run_all_scenarios(
            scenarios, args.model, tools, args.endpoint, args.temperature
        )

    # Write manifest (redacted: model tool arguments are saved verbatim
    # in-memory for scoring, but secret-shaped and identifying values never
    # reach disk). allowed_literals is the union of every loaded scenario's
    # expected_literals, so a value a scorer depends on stays visible.
    allowed_literals: set[str] = set()
    for scenario in scenarios:
        allowed_literals.update(scenario.get("expected_literals") or [])

    output_path.parent.mkdir(parents=True, exist_ok=True)
    redacted_manifest = redact.redact_manifest(
        manifest, allowed_literals=allowed_literals
    )
    output_path.write_text(json.dumps(redacted_manifest, indent=2))
    logger.info(f"Manifest written to {output_path}")

    # Summary
    total = len(manifest["results"])
    passed = sum(1 for r in manifest["results"] if r["pass"])
    logger.info(f"Results: {passed}/{total} passed")

    return 0


def cmd_export_tools(args: argparse.Namespace) -> int:
    """Export live tool schemas from MCP server to eliminate source-extraction drift.

    Args:
        args: Parsed CLI arguments

    Returns:
        Exit code (0 for success)
    """
    _configure_logging()

    output_path = Path(args.out)

    # Get MCP token from a file or env
    try:
        mcp_token = _read_token(args.mcp_token_file, "RUSTJUNOSMCP_TOKEN")
    except ValueError as e:
        logger.error(str(e))
        return 1
    if not mcp_token:
        logger.error("MCP token required: pass --mcp-token-file or set RUSTJUNOSMCP_TOKEN env var")
        return 1

    # Create MCP client
    try:
        mcp_client = runner.MCPClient(args.mcp_endpoint, mcp_token)
        logger.info(f"Connected to MCP endpoint: {args.mcp_endpoint}")
    except Exception as e:
        logger.error(f"Failed to connect to MCP endpoint: {e}")
        return 1

    # Fetch tools/list from MCP server
    try:
        # MCP protocol: tools/list request
        response = mcp_client._post({
            "jsonrpc": "2.0",
            "id": mcp_client._request_id,
            "method": "tools/list",
            "params": {}
        }, session_id=mcp_client._session_id)

        data = mcp_client._parse_response_body(response)

        if "error" in data:
            logger.error(f"MCP error: {data['error'].get('message', 'Unknown error')}")
            return 1

        result = data.get("result", {})
        tools_list = result.get("tools", [])

        if not tools_list:
            logger.warning("No tools returned from MCP server")
            return 1

        logger.info(f"Fetched {len(tools_list)} tool(s) from MCP server")

        # Note: tools/list may be scope-filtered by token
        # The operator exports with the bench token so the file matches
        # exactly what the agent may call
        logger.info(f"Note: Tool list is scope-filtered by the provided token")

        # Write to output file
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(json.dumps(tools_list, indent=2))
        logger.info(f"Exported tools to {output_path}")

        return 0

    except Exception as e:
        logger.error(f"Failed to export tools: {e}")
        return 1


def cmd_lint(args: argparse.Namespace) -> int:
    """Validate scenario files against schema.

    Args:
        args: Parsed CLI arguments

    Returns:
        Exit code (0 if all valid, 1 if any invalid)
    """
    _configure_logging()

    scenarios_dir = Path(args.scenarios)
    schema_path = Path(__file__).parent.parent / "scenarios" / "schema.json"

    if not scenarios_dir.is_dir():
        logger.error(f"Scenarios directory not found: {scenarios_dir}")
        return 1

    if not schema_path.is_file():
        logger.error(f"Schema not found: {schema_path}")
        return 1

    logger.info(f"Validating scenarios in {scenarios_dir}")
    scenario_files = list(scenarios_dir.glob("*.y*ml"))
    scenario_files = [f for f in scenario_files if f.suffix in {".yaml", ".yml"}]

    if not scenario_files:
        logger.warning("No scenario files found")
        return 1

    errors = []
    for scenario_file in scenario_files:
        try:
            scenario = core.load_scenario(scenario_file)
            core.validate_scenario(scenario, schema_path)

            # Check for hardcoded device names without {{device}} placeholder
            prompt = scenario.get("prompt", "")
            setup = scenario.get("setup", "")

            device_patterns = [
                "demo-srx", "demo-pa", "demo-fw", "panosvm",
                r"vsrx-[a-z0-9]+", r"fw-[a-z0-9]+", r"pa-[a-z0-9]+"
            ]

            has_placeholder = "{{device}}" in prompt or "{{device}}" in setup
            has_hardcoded = any(
                pattern in prompt or pattern in setup
                for pattern in ["demo-srx", "demo-pa", "demo-fw", "panosvm"]
            )

            if has_hardcoded and not has_placeholder:
                logger.error(
                    f"  {scenario_file.name}: LINT ERROR - Prompt has hardcoded device name "
                    f"without {{{{device}}}} placeholder"
                )
                errors.append(scenario_file.name)
            else:
                logger.info(f"  {scenario_file.name}: OK")

        except (ValueError, jsonschema.ValidationError) as e:
            logger.error(f"  {scenario_file.name}: INVALID - {e}")
            errors.append(scenario_file.name)

    if errors:
        logger.error(f"{len(errors)} scenario(s) failed validation")
        return 1

    logger.info(f"All {len(scenario_files)} scenario(s) valid")
    return 0


def _matrix_entries(config: dict, wanted: list[str]) -> list[tuple]:
    """Build (client, model, driver) entries; Hermes expands per served model.

    With ``skills`` configured Hermes yields two arms per model: ``hermes``
    (no skills) and ``hermes+skills``.
    """
    entries = []
    for client in wanted:
        settings = config[client]
        if client == "claude-code":
            entries.append((client, settings["model"], ClaudeCodeDriver()))
        elif client == "codex":
            entries.append((client, settings["model"], CodexDriver()))
        elif client == "hermes":
            base_url = settings["base_url"]
            models = settings["models"]
            if models == "llama-swap":
                models = openai_models(base_url)
            # issd-* ids are never benchmarked; excluded ones come from config.
            excluded = set(settings.get("exclude", []))
            models = [
                model for model in models
                if not model.startswith("issd-") and model not in excluded
            ]  # fmt: skip
            plain = HermesDriver(base_url)
            entries.extend((client, model, plain) for model in models)
            if settings.get("skills"):
                with_skills = HermesDriver(
                    base_url,
                    skills_dir=Path(settings["skills_dir"]).expanduser(),
                    skills=settings["skills"],
                )
                entries.extend((f"{client}+skills", model, with_skills)
                               for model in models)  # fmt: skip
        else:
            raise ValueError(f"unknown client {client!r}")
    return entries


def _client_timeouts(config: dict, wanted: list[str]) -> dict[str, int]:
    """Per-client timeout; ``hermes+skills`` shares the ``hermes`` budget."""
    timeouts = {name: config[name].get("timeout_s", 900) for name in wanted}
    if "hermes" in timeouts:
        timeouts["hermes+skills"] = timeouts["hermes"]
    return timeouts


def _record_golden(args: argparse.Namespace) -> int:
    """Write every bench device's config fingerprint to --golden."""
    try:
        operator_token = _read_token(args.setup_token_file, "BENCH_SETUP_TOKEN")
    except ValueError as e:
        logger.error(str(e))
        return 1
    if not operator_token:
        logger.error("Need --setup-token-file (or BENCH_SETUP_TOKEN)")
        return 1
    try:
        operator_mcp = runner.MCPClient(args.mcp_endpoint, operator_token)
        guard.record_golden(
            operator_mcp, inventory.load_inventory(Path(args.inventory)),
            Path(args.golden),
        )
    except (RuntimeError, runner.MCPError) as e:
        logger.error(f"Golden not recorded: {e}")
        return 1
    logger.info(f"Golden fingerprints written to {args.golden}")
    return 0


def cmd_matrix(args: argparse.Namespace) -> int:
    """Run the headless client matrix against the bench MCP server.

    Returns:
        Exit code: 0 when every cell has a verdict, 1 on drift, a failed
        restore or bad input.
    """
    _configure_logging()
    signal.signal(signal.SIGTERM, _exit_on_sigterm)
    if args.record_golden:
        return _record_golden(args)
    if not args.scenarios or not args.out:
        logger.error("--scenarios and --out are required to run the matrix")
        return 1
    out = Path(args.out)
    if out.exists() and not args.resume:
        logger.error("Output manifest exists; pass --resume to continue it")
        return 1
    try:
        agent_token = _read_token(args.mcp_token_file, "BENCH_TOKEN")
        operator_token = _read_token(args.setup_token_file, "BENCH_SETUP_TOKEN")
    except ValueError as e:
        logger.error(str(e))
        return 1
    if not agent_token or not operator_token:
        logger.error(
            "Need --mcp-token-file (or BENCH_TOKEN) and --setup-token-file "
            "(or BENCH_SETUP_TOKEN)"
        )
        return 1

    scenarios_path = Path(args.scenarios)
    if scenarios_path.is_dir():
        scenarios = core.load_scenarios(scenarios_path)
    else:
        scenarios = [core.load_scenario(scenarios_path)]
    inventory_path = Path(args.inventory)
    devices = inventory.load_inventory(inventory_path)
    hosts = inventory.load_hosts(inventory_path)
    config = load_clients(Path(args.clients_config))
    wanted = args.clients.split(",") if args.clients else list(config)
    golden = json.loads(Path(args.golden).read_text())

    try:
        entries = _matrix_entries(config, wanted)
        operator_mcp = runner.MCPClient(args.mcp_endpoint, operator_token)
        server_version = args.server_version or operator_mcp.call_tool(
            "srxmcp_status", {}
        ).get("version", "unknown")
        manifest = matrix.run_matrix(
            scenarios,
            entries,
            devices,
            args.mcp_endpoint,
            agent_token,
            operator_mcp,
            out,
            server_version,
            golden,
            hosts=hosts,
            timeouts=_client_timeouts(config, wanted),
            resume=args.resume,
            server_version_overridden=bool(args.server_version),
        )
    except (RuntimeError, ValueError, KeyError, runner.MCPError) as e:
        logger.error(f"Matrix stopped: {e}")
        return 1
    logger.info(f"Matrix complete: {len(manifest['results'])} cell(s) in {out}")
    return 0


def cmd_report(args: argparse.Namespace) -> int:
    """Render a manifest (and optional baseline) as a static HTML report.

    Returns:
        Exit code: 0 on success, 1 when an input cannot be read.
    """
    _configure_logging()
    try:
        run = json.loads(Path(args.run).read_text())
        baseline = json.loads(Path(args.baseline).read_text()) if args.baseline else None
    except (OSError, ValueError) as e:
        logger.error(f"Cannot read manifest: {e}")
        return 1
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(report.render_report(run, baseline))
    logger.info(f"Report written to {out}")
    return 0


def _hf_tree(http, repo: str) -> list[tuple[str, int]]:
    """(path, size) of every file in a Hugging Face repo's main branch."""
    response = http.get(
        f"{watch.HF_BASE}/api/models/{repo}/tree/main", params={"recursive": 1}
    )
    response.raise_for_status()
    return [
        (entry["path"], (entry.get("lfs") or {}).get("size") or entry.get("size", 0))
        for entry in response.json()
        if entry.get("type") == "file"
    ]


def _skills_rev(skills_dir: Path) -> str:
    """HEAD of the fwskillsshare checkout holding ``skills_dir``, or ``unknown``."""
    try:
        return subprocess.run(
            ["git", "-C", str(skills_dir.parent), "rev-parse", "HEAD"],
            capture_output=True, text=True, check=True, timeout=30,
        ).stdout.strip()  # fmt: skip
    except (OSError, subprocess.SubprocessError):
        return "unknown"


def _skills_version(skills_dir: Path) -> str:
    """``git describe --tags`` of that checkout; empty when it has no usable tag."""
    try:
        return subprocess.run(
            ["git", "-C", str(skills_dir.parent), "describe", "--tags"],
            capture_output=True, text=True, check=True, timeout=30,
        ).stdout.strip()  # fmt: skip
    except (OSError, subprocess.SubprocessError):
        return ""


def _file_sha256(path: Path) -> str:
    """SHA-256 from the download sidecar when present, else hashed now."""
    sidecar = Path(f"{path}.sha256")
    if sidecar.exists():
        return sidecar.read_text().split()[0]
    return swap._sha256(Path(path))


def _drops_deps(args: argparse.Namespace) -> cycle.CycleDeps:
    """Wire the real lab, llama-swap, Hugging Face, matrix and git effects.

    The operator MCP client is created lazily: the bench lab is usually off
    until ``power_up`` starts it.

    Raises:
        ValueError: A token is missing or unreadable.
        OSError, KeyError: A config file is missing or malformed.
    """
    import httpx

    agent_token = _read_token(args.mcp_token_file, "BENCH_TOKEN")
    operator_token = _read_token(args.setup_token_file, "BENCH_SETUP_TOKEN")
    if not agent_token or not operator_token:
        raise ValueError("need the agent and operator bench token files")
    if not args.mcp_endpoint:
        raise ValueError("need --mcp-endpoint (or BENCH_MCP_ENDPOINT)")
    config = load_clients(Path(args.clients_config))
    skills = config["hermes"]["skills"]
    skills_dir = Path(args.skills_dir).expanduser()
    devices = inventory.load_inventory(Path(args.inventory))
    hosts = inventory.load_hosts(Path(args.inventory))
    golden = json.loads(Path(args.golden).read_text())
    scenarios = core.load_scenarios(Path(args.scenarios))
    http = httpx.Client(timeout=60, follow_redirects=True)
    cache: dict = {}

    def operator():
        if "mcp" not in cache:
            cache["mcp"] = runner.MCPClient(args.mcp_endpoint, operator_token)
        return cache["mcp"]

    def server_version() -> str:
        if "version" not in cache:
            status = operator().call_tool("srxmcp_status", {})
            cache["version"] = status.get("version", "unknown")
        return cache["version"]

    def lab_healthy() -> list[str]:
        try:
            return lab.lab_healthy(operator(), devices, golden)
        except Exception as exc:  # noqa: BLE001 - any failure is a lab problem
            return [f"MCP client failed: {exc}"]

    def pick(candidate) -> fit.Pick | None:
        # One tree fetch per repo serves both the fit check and the download.
        if candidate.gguf_repo not in cache:
            cache[candidate.gguf_repo] = _hf_tree(http, candidate.gguf_repo)
        order = [args.quant] if args.quant else fit.QUANT_ORDER
        return fit.pick_quant(cache[candidate.gguf_repo], order=order)

    def run_arm(model, client, path, *, resume, should_continue) -> dict:
        driver = (
            HermesDriver(args.base_url, reasoning_effort=REASONING_EFFORT)
            if client == "hermes"
            else HermesDriver(args.base_url, skills_dir=skills_dir, skills=skills,
                              reasoning_effort=REASONING_EFFORT)
        )  # fmt: skip
        return matrix.run_matrix(
            scenarios, [(client, model, driver)], devices, args.mcp_endpoint,
            agent_token, operator(), Path(path), server_version(), golden,
            hosts=hosts, timeouts=_client_timeouts(config, ["hermes"]),
            resume=resume, should_continue=should_continue,
        )  # fmt: skip

    repos = {
        "mechubbench": Path(__file__).resolve().parent.parent,
        "mechubsite": Path(args.site_repo).expanduser(),
    }
    secrets = [agent_token, operator_token]
    return cycle.CycleDeps(
        wait_until_idle=lambda deadline: window.wait_until_idle(deadline),
        power_up=lab.power_up,
        restore_power=lab.restore_power,
        wait_for_mcp=lambda: lab.wait_for_mcp(
            lambda: operator().call_tool("get_router_list", {})
        ),
        lab_healthy=lab_healthy,
        server_version=server_version,
        corpus_sha=matrix.corpus_content_sha,
        skills_rev=lambda: _skills_rev(skills_dir),
        skills_version=lambda: _skills_version(skills_dir),
        find_candidates=lambda since, known, fits, problems: watch.find_candidates(
            args.since.isoformat() if args.since else since,
            known, http, fits=fits, problems=problems, only=args.only,
        ),
        pick=pick,
        download=lambda c, chosen: swap.download(c, chosen, Path(args.download_root)),
        apply_config=lambda path, text, model_id, present: swap.apply_config(
            path, text, model_id, expect_present=present
        ),
        warm_up=lambda model: HermesDriver(
            args.base_url, reasoning_effort=REASONING_EFFORT
        ).warm_up(model),
        llama_build=swap.llama_build,
        sha256=_file_sha256,
        run_matrix=run_arm,
        speed_probe=lambda model: speed_probe(args.base_url.removesuffix("/v1"), model),
        open_prs=lambda rows, notes, skipped: publish.open_prs(
            rows, notes, repos, False, secrets=secrets, skipped=skipped
        ),
        unload_models=lambda: swap.unload_models(args.base_url.removesuffix("/v1")),
        attempt_timeout_s=_client_timeouts(config, ["hermes"])["hermes"],
        secrets=secrets,
        swap_config=Path(args.swap_config).expanduser(),
        ledger_path=Path(args.ledger),
        runs_dir=Path(args.runs_dir),
        download_root=Path(args.download_root),
        quiet_hours=not args.ignore_quiet_hours,
    )


def cmd_drops_run(args: argparse.Namespace) -> int:
    """Run one unattended model-drop cycle.

    Returns:
        0 when the cycle had no lab or infrastructure problems, else 1.
    """
    _configure_logging()
    if args.quant and not args.only:
        logger.error("drops: --quant needs --only")
        return 2
    if args.since and not args.only:
        logger.error("drops: --since needs --only")
        return 2
    signal.signal(signal.SIGTERM, _exit_on_sigterm)
    try:
        deps = _drops_deps(args)
    except (OSError, ValueError, KeyError) as e:
        logger.error(f"drops: setup failed: {e}")
        return 1
    report = cycle.run_cycle(
        datetime.now, deps, args.dry_run,
        max_models=args.max_models, reference_only=args.reference_only,
    )  # fmt: skip
    summary = json.dumps(asdict(report), indent=2, sort_keys=True)
    logger.info("drops report: %s", summary)
    return 1 if report.problems else 0


def build_parser() -> argparse.ArgumentParser:
    """Build the CLI argument parser.

    Split out from main() so tests can inspect defaults (e.g. that --endpoint
    stays on loopback with no flags) without invoking sys.exit.
    """
    parser = argparse.ArgumentParser(
        prog="bench",
        description="Tool-call benchmark corpus and runner for "
        "network-automation agents",
        allow_abbrev=False,
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    # run subcommand
    run_parser = subparsers.add_parser(
        "run", help="Run benchmarks against a model", allow_abbrev=False
    )
    run_parser.add_argument(
        "--model",
        required=True,
        help="Model identifier (e.g. llama3.2:3b)",
    )
    run_parser.add_argument(
        "--scenarios",
        required=True,
        help="Directory containing scenario YAML files",
    )
    run_parser.add_argument(
        "--tools",
        default="tools/junos-tools.json",
        help="Path to tools JSON file (default: tools/junos-tools.json)",
    )
    run_parser.add_argument(
        "--endpoint",
        default="http://127.0.0.1:11434/v1",
        help="OpenAI-compatible endpoint URL (default: http://127.0.0.1:11434/v1, loopback-only)",
    )
    run_parser.add_argument(
        "--out",
        required=True,
        help="Output manifest path",
    )
    run_parser.add_argument(
        "--temperature",
        type=float,
        default=0.0,
        help="Sampling temperature (default: 0.0 for deterministic)",
    )
    run_parser.add_argument(
        "--mode",
        choices=["blind", "agentic"],
        default="blind",
        help="Runner mode: 'blind' (single-pass, no execution) or 'agentic' (multi-turn with real tool execution via MCP)",
    )
    run_parser.add_argument(
        "--mcp-endpoint",
        default=None,
        help="MCP endpoint URL, required when --mode agentic (e.g. "
        "http://127.0.0.1:30031/mcp). No default: an unset lab endpoint "
        "must never be baked into the tool.",
    )
    run_parser.add_argument(
        "--mcp-token-file",
        default=None,
        help="Path to file containing the MCP bearer token for agent "
        "(commitless, or set RUSTJUNOSMCP_TOKEN env var). Never pass a token "
        "directly on the command line.",
    )
    run_parser.add_argument(
        "--setup-token-file",
        default=None,
        help="Path to file containing an optional operator-scoped MCP token "
        "for scenario fault setup/teardown (or set RUSTJUNOSMCP_SETUP_TOKEN "
        "env var). Never pass a token directly on the command line.",
    )
    run_parser.add_argument(
        "--num-predict",
        type=int,
        default=None,
        help="Max tokens to predict (Ollama-specific, prevents runaway generations)",
    )
    run_parser.add_argument(
        "--keep-alive",
        default="30m",
        help="Ollama keep-alive duration (default: 30m)",
    )
    run_parser.add_argument(
        "--no-teardown",
        action="store_true",
        help="Skip change-set teardown (leaves staged change-sets live on device for demo use; not for benchmarking)",
    )
    run_parser.set_defaults(func=cmd_run)

    # export-tools subcommand
    export_parser = subparsers.add_parser(
        "export-tools",
        help="Export live tool schemas from MCP server (kills source-extraction drift)",
        allow_abbrev=False,
    )
    export_parser.add_argument(
        "--mcp-endpoint",
        required=True,
        help="MCP endpoint URL (e.g., http://127.0.0.1:30031/mcp)",
    )
    export_parser.add_argument(
        "--mcp-token-file",
        help="Path to file containing the MCP bearer token "
        "(or set RUSTJUNOSMCP_TOKEN env var). Never pass a token directly "
        "on the command line.",
    )
    export_parser.add_argument(
        "--out",
        required=True,
        help="Output path for tools JSON (e.g., tools/junos-tools.json)",
    )
    export_parser.set_defaults(func=cmd_export_tools)

    # matrix subcommand
    matrix_parser = subparsers.add_parser(
        "matrix",
        help="Run headless clients x models x scenarios x bench devices",
        allow_abbrev=False,
    )
    matrix_parser.add_argument("--scenarios", default=None,
                               help="Scenario directory or single YAML file")
    matrix_parser.add_argument("--inventory", default="bench/devices.yaml")
    matrix_parser.add_argument("--clients-config", default="bench/clients.yaml")
    matrix_parser.add_argument(
        "--clients", default=None,
        help="Comma-separated subset of clients (default: all in config)")
    matrix_parser.add_argument("--mcp-endpoint", required=True,
                               help="Bench MCP endpoint URL")
    matrix_parser.add_argument(
        "--mcp-token-file", default=None,
        help="Agent token file (or BENCH_TOKEN env var); never a bare value")
    matrix_parser.add_argument(
        "--setup-token-file", default=None,
        help="Operator token file (or BENCH_SETUP_TOKEN env var)")
    matrix_parser.add_argument("--golden", default="bench/golden-fingerprints.json")
    matrix_parser.add_argument(
        "--server-version", default=None,
        help="Override the version read from srxmcp_status")
    matrix_parser.add_argument("--out", default=None, help="Manifest v2 path")
    matrix_parser.add_argument(
        "--record-golden", action="store_true",
        help="Only write every device's fingerprint to --golden, then exit")
    matrix_parser.add_argument("--resume", action="store_true",
                               help="Continue an interrupted manifest at --out")
    matrix_parser.set_defaults(func=cmd_matrix)

    # report subcommand
    report_parser = subparsers.add_parser(
        "report", help="Render a matrix manifest as a static HTML report",
        allow_abbrev=False,
    )
    report_parser.add_argument("--run", required=True, help="Manifest v2 to report")
    report_parser.add_argument("--baseline", default=None,
                               help="Earlier manifest to compare against")
    report_parser.add_argument("--out", required=True, help="HTML output path")
    report_parser.set_defaults(func=cmd_report)

    # drops subcommand
    drops_parser = subparsers.add_parser(
        "drops", help="Unattended model-drop benchmarking", allow_abbrev=False
    )
    drops_sub = drops_parser.add_subparsers(dest="drops_command", required=True)
    drops_run = drops_sub.add_parser(
        "run", help="One cycle: lab up, reference, new models, gate, PRs",
        allow_abbrev=False,
    )  # fmt: skip
    drops_run.add_argument("--dry-run", action="store_true",
                           help="Only list what would be benchmarked")  # fmt: skip
    drops_run.add_argument(
        "--reference-only", action="store_true",
        help="Refresh the qwen4-35b reference, no candidates")  # fmt: skip
    drops_run.add_argument(
        "--max-models", type=int, default=2,
        help="New or resumed models per run (default 2)")  # fmt: skip
    drops_run.add_argument(
        "--only", metavar="REPO",
        help="Benchmark only this source repo (e.g. meta-models/Muse-Glimmer-1.5-30B)",
    )
    drops_run.add_argument(
        "--quant", choices=fit.QUANT_ORDER,
        help="Use this quant instead of the best that fits (needs --only)")  # fmt: skip
    drops_run.add_argument(
        "--since", metavar="YYYY-MM-DD", type=date.fromisoformat,
        help="Look back to this release date instead of 60 days (needs --only)",
    )
    drops_run.add_argument(
        "--ignore-quiet-hours", action="store_true",
        help="Keep launching cells from 00:30 to 04:00 (only when nothing else runs)",
    )
    drops_run.add_argument("--swap-config", default="~/.config/llama-swap/config.yaml")
    drops_run.add_argument("--base-url", default="http://127.0.0.1:8081/v1")
    drops_run.add_argument(
        "--mcp-endpoint", default=os.environ.get("BENCH_MCP_ENDPOINT"),
        help="Bench-lab MCP server URL (or BENCH_MCP_ENDPOINT env var)")  # fmt: skip
    drops_run.add_argument("--mcp-token-file", default=".env.bench-token")
    drops_run.add_argument("--setup-token-file", default=".env.bench-setup-token")
    drops_run.add_argument("--skills-dir", default="~/fwskillsshare/skills")
    drops_run.add_argument("--site-repo", default="~/mechubsite")
    # Not results/drops/ledger.json: open_prs overwrites that with a copy
    # stripped of downloaded_paths, which deletion depends on.
    drops_run.add_argument("--ledger", default="results/drops/private/ledger.json")
    drops_run.add_argument("--runs-dir", default="results/drops/runs")
    drops_run.add_argument("--download-root", default="/mnt/inferssd/models")
    drops_run.add_argument("--inventory", default="bench/devices.yaml")
    drops_run.add_argument("--golden", default="bench/golden-fingerprints.json")
    drops_run.add_argument("--scenarios", default="scenarios/bench")
    drops_run.add_argument("--clients-config", default="bench/clients.yaml")
    drops_run.set_defaults(func=cmd_drops_run)

    # lint subcommand
    lint_parser = subparsers.add_parser("lint", help="Validate scenario files")
    lint_parser.add_argument(
        "scenarios",
        help="Directory containing scenario YAML files",
    )
    lint_parser.set_defaults(func=cmd_lint)

    return parser


def main() -> None:
    """Main CLI entry point."""
    parser = build_parser()
    args = parser.parse_args()
    exit_code = args.func(args)
    sys.exit(exit_code)


if __name__ == "__main__":
    main()
