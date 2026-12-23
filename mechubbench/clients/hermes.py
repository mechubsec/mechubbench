"""Headless Hermes Agent driver (`hermes chat -q --format stream-json`)."""

from __future__ import annotations

import json
import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path

import httpx
import yaml

from mechubbench.clients.base import (
    AttemptUsage,
    ClientRun,
    Parsed,
    client_env,
    execute,
    isolated_home,
    json_lines,
    kill_by_env,
    run_in_group,
)

PROVIDER = "bench-openai"
MAX_TURNS = 30


def openai_models(base_url: str) -> list[str]:
    """Return the model ids an OpenAI-compatible server offers (GET /models)."""
    response = httpx.get(f"{base_url.rstrip('/')}/models", timeout=10)
    response.raise_for_status()
    return [model["id"] for model in response.json().get("data", [])]


def parse_hermes(stdout: str, usage_file: Path | None) -> Parsed:
    """Parse Hermes stream-json.

    Counts come from ``usage_file`` when it exists, else the stream's result
    event. A result carrying an ``error`` (provider/API) has no usage. A
    non-zero ``exit_code`` without one is the ``--max-turns`` cap (captured
    live, fixture ``hermes_max_turns.jsonl``): a model failure. A result with
    no input or output tokens means the model never ran (worker or provider
    setup failed, fixture ``hermes_no_worker.jsonl``): no usage, so infra.
    """
    events = json_lines(stdout)
    tool_calls = [
        {"name": event.get("name"), "input": json.dumps(event.get("input"))}
        for event in events
        if event.get("type") == "tool_use"
    ]
    model_id = next(
        (event.get("model") for event in events if event.get("subtype") == "init"), None
    )
    result = next((event for event in events if event.get("type") == "result"), None)
    if result is None:
        return Parsed("", None, model_id, tool_calls=tool_calls)
    final = result.get("text") or ""
    raw = {key: result[key] for key in ("tokens", "duration_ms") if key in result}
    # Hermes' stderr starts with startup chatter; its result text names the error.
    error = final.strip().splitlines()[0][:500] if final.strip() else None
    if result.get("error"):
        return Parsed(final, None, model_id, raw, tool_calls=tool_calls, error=error)
    # shortcut: Hermes marks the turn cap only by exit_code 1 with no error;
    # if another error-less non-zero exit appears, match it here.
    cap = f"turn cap ({MAX_TURNS}) reached" if result.get("exit_code") else None
    # Hermes' input already excludes the cached prompt (cache_read is separate).
    if usage_file is not None and usage_file.exists():
        report = json.loads(usage_file.read_text())
        keys = ("input_tokens", "output_tokens", "cache_read_tokens")
        counts = [report.get(key) for key in (*keys, "cache_write_tokens")]
    else:
        tokens = result.get("tokens") or {}
        counts = [tokens.get(key) for key in ("input", "output", "cache_read")]
        counts.append(tokens.get("cache_write"))
    if counts[0] is None or not (counts[0] or counts[1]):
        return Parsed(final, None, model_id, raw, tool_calls=tool_calls, error=error)
    return Parsed(final, AttemptUsage(*counts), model_id, raw, cap, tool_calls)


class HermesDriver:
    """Runs Hermes with only the bench MCP toolset on an OpenAI-compatible server."""

    max_turns = MAX_TURNS

    def __init__(
        self,
        base_url: str,
        skills_dir: Path | None = None,
        skills: list[str] | None = None,
        tmp_root: Path | None = None,
        runner: Callable[..., subprocess.CompletedProcess] = run_in_group,
        reasoning_effort: str | None = None,
    ):
        if skills and skills_dir is None:
            raise ValueError("hermes skills are set but skills_dir is not")
        for name in skills or []:
            if not (skills_dir / name / "SKILL.md").is_file():
                raise ValueError(f"hermes skill {name!r} not found in {skills_dir}")
        self.base_url = base_url.rstrip("/")
        self.skills_dir = skills_dir
        self.skills = skills or []
        self.tmp_root = tmp_root
        self.runner = runner
        self.reasoning_effort = reasoning_effort

    def warm_up(self, model: str) -> str | None:
        """Load ``model`` in the server with a one-token completion (untimed).

        Sends the pinned ``reasoning_effort``: a template that rejects it fails
        here instead of Hermes quietly retrying at the template's default.

        Returns:
            None when the server answered, else a one-line error for the manifest.
        """
        body = {"model": model, "max_tokens": 1,
                "messages": [{"role": "user", "content": "ok"}]}  # fmt: skip
        if self.reasoning_effort:
            body["reasoning_effort"] = self.reasoning_effort
        try:
            response = httpx.post(
                f"{self.base_url}/chat/completions", json=body, timeout=1800
            )
            response.raise_for_status()
        except httpx.HTTPError as exc:
            return f"warm-up of {model} failed: {str(exc)[:200]}"
        return None

    def run(
        self, prompt: str, model: str, mcp_url: str, token: str, timeout_s: int
    ) -> ClientRun:
        """Run one prompt in a throwaway HERMES_HOME and return the outcome."""
        home = isolated_home(self.tmp_root)
        try:
            url = self.base_url
            config = {
                "model": {"provider": PROVIDER, "default": model, "base_url": url},
                "providers": {PROVIDER: {"base_url": url, "default_model": model}},
                # Hermes interpolates ${BENCH_TOKEN} from the env at load time.
                "mcp_servers": {
                    "bench": {
                        "url": mcp_url,
                        "headers": {"Authorization": "Bearer ${BENCH_TOKEN}"},
                    }
                },
            }
            if self.reasoning_effort:
                config["agent"] = {"reasoning_effort": self.reasoning_effort}
            (home / "config.yaml").write_text(yaml.safe_dump(config))
            skill_args = []
            for name in self.skills:
                shutil.copytree(self.skills_dir / name, home / "skills" / name)
                skill_args += ["-s", name]
            argv = [
                "hermes", "chat", "-q", prompt, "--oneshot",
                "--format", "stream-json",
                # No --ignore-user-config: Hermes 1.0.6 then skips the home's
                # config.yaml (the bench provider); the home is a fresh temp dir.
                "--ignore-rules",
                "-m", model,
                "--provider", PROVIDER,
                "--max-turns", str(MAX_TURNS),
                # MCP discovery runs after `mcp-bench` is validated, so only the
                # server-name alias selects the bench tools; built-ins stay off.
                "-t", "bench",
                "--source", "tool",
                *skill_args,
            ]  # fmt: skip
            return execute(
                argv,
                client_env(home, token, HERMES_HOME=str(home)),
                home,
                timeout_s,
                self.runner,
                lambda stdout: parse_hermes(stdout, None),
            )
        finally:
            # The managed worker runs in its own session; the group kill misses it.
            kill_by_env("HERMES_HOME", str(home))
            shutil.rmtree(home, ignore_errors=True)
