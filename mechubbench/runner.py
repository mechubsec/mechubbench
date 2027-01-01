"""Runner: drives scenarios through LLM with tool-calling, scores results.

Network and LLM interactions isolated here, injectable for testing.
"""

from __future__ import annotations

import hashlib
import json
import logging
import time
import uuid
import xml.etree.ElementTree as ElementTree  # nosec B405
from datetime import datetime, timezone
from typing import Any

import httpx

from . import core, scoring

logger = logging.getLogger(__name__)

# Tool argument keys that identify a target device. The model must never
# choose the device a tool call actually reaches — these are always pinned
# to the assigned device before dispatch, regardless of what the model asks
# for (see AgenticRunner.run_scenario).
DEVICE_ARG_KEYS = ("device", "router", "router_name")


class MCPError(Exception):
    """MCP protocol or tool execution error."""
    pass


class MCPSessionExpired(MCPError):
    """The server no longer knows this client's MCP session."""



class MCPClient:
    """Client for rust-junosmcp MCP server via streamable-HTTP bearer auth.

    Implements MCP streamable-HTTP protocol (2025-03-26):
    1. Send Accept: application/json, text/event-stream header
    2. Initialize session first (capture mcp-session-id)
    3. Send notifications/initialized
    4. Include mcp-session-id on all subsequent requests
    5. Parse SSE (data: lines) when Content-Type is text/event-stream
    """

    def __init__(self, endpoint: str, token: str, timeout: int = 120):
        """Initialize MCP client and establish session.

        Args:
            endpoint: MCP endpoint URL (e.g. http://127.0.0.1:30031/mcp)
            token: Bearer token for authentication
            timeout: Request timeout in seconds

        Raises:
            MCPError: If initialization fails
        """
        self.endpoint = endpoint
        self.token = token
        self.timeout = timeout
        self._request_id = 0
        self._session_id = None

        # Perform MCP initialize handshake
        self._initialize()

    def _initialize(self) -> None:
        """Perform MCP initialize + notifications/initialized handshake."""
        # Step 1: Send initialize request
        init_payload = {
            "jsonrpc": "2.0",
            "id": 0,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-03-26",
                "capabilities": {},
                "clientInfo": {
                    "name": "mechubbench",
                    "version": "1.0"
                }
            }
        }

        init_response = self._post(init_payload, session_id=None)

        # Capture session ID from response headers
        self._session_id = init_response.headers.get("mcp-session-id") or init_response.headers.get("Mcp-Session-Id")
        if not self._session_id:
            raise MCPError("Server did not return Mcp-Session-Id header on initialize")

        # Parse initialize response
        init_data = self._parse_response_body(init_response)
        if "error" in init_data:
            raise MCPError(f"Initialize failed: {init_data['error'].get('message', 'Unknown error')}")

        # Step 2: Send notifications/initialized
        initialized_payload = {
            "jsonrpc": "2.0",
            "method": "notifications/initialized"
        }

        try:
            self._post(initialized_payload, session_id=self._session_id)
        except Exception as e:
            raise MCPError(f"notifications/initialized failed: {e}")

    def _post(self, payload: dict, session_id: str | None) -> httpx.Response:
        """Send POST request with proper MCP headers.

        Args:
            payload: JSON-RPC payload
            session_id: MCP session ID (None for initialize request)

        Returns:
            httpx.Response object

        Raises:
            MCPError: On HTTP errors (with token redacted)
        """
        headers = {
            "Authorization": f"Bearer {self.token}",
            "Accept": "application/json, text/event-stream",
            "Content-Type": "application/json",
        }

        if session_id:
            headers["Mcp-Session-Id"] = session_id

        try:
            response = httpx.post(
                self.endpoint,
                json=payload,
                headers=headers,
                timeout=self.timeout,
            )
            response.raise_for_status()
            return response
        except httpx.HTTPStatusError as e:
            body = getattr(e.response, "text", "")
            body = body if isinstance(body, str) else ""
            if e.response.status_code in (400, 404) and "session" in body.lower():
                raise MCPSessionExpired(
                    f"HTTP {e.response.status_code}: {body[:200]}".replace(
                        self.token, "[REDACTED]"
                    )
                ) from None
            raise MCPError(f"HTTP error: {str(e).replace(self.token, '[REDACTED]')}")
        except httpx.HTTPError as e:
            # Redact token from error message
            error_msg = str(e)
            if self.token in error_msg:
                error_msg = error_msg.replace(self.token, "[REDACTED]")
            raise MCPError(f"HTTP error: {error_msg}")

    def _parse_response_body(self, response: httpx.Response) -> dict:
        """Parse response body, handling both JSON and SSE formats.

        Args:
            response: httpx.Response object

        Returns:
            Parsed JSON-RPC response dict

        Raises:
            MCPError: If parsing fails
        """
        content_type = response.headers.get("content-type", "")
        text = response.text

        # Handle SSE format (text/event-stream)
        if "text/event-stream" in content_type:
            return self._parse_sse(text)

        # Handle plain JSON
        try:
            return response.json()
        except json.JSONDecodeError as e:
            raise MCPError(f"Failed to parse JSON response: {e}")

    def _parse_sse(self, sse_text: str) -> dict:
        """Parse SSE stream to extract first data: line as JSON.

        Args:
            sse_text: SSE stream text

        Returns:
            Parsed JSON from first non-empty data: line

        Raises:
            MCPError: If no valid data line found
        """
        for line in sse_text.split("\n"):
            if line.startswith("data:"):
                payload = line[5:].strip()  # Remove "data:" prefix
                if not payload:
                    continue  # Skip empty data lines (priming events)
                try:
                    return json.loads(payload)
                except json.JSONDecodeError:
                    continue  # Skip unparseable lines

        raise MCPError("No valid JSON-RPC payload found in SSE stream")

    def call_tool(
        self, tool_name: str, arguments: dict[str, Any], truncate: bool = True
    ) -> dict:
        """Execute a tool via MCP protocol.

        Args:
            tool_name: Name of tool to call
            arguments: Tool arguments
            truncate: Smart-truncate long text results (False for judge reads)

        Returns:
            Tool result dict (parsed from JSON in text content)

        A call the HTTP layer rejected because the server dropped the session
        (400/404 naming the session: idle expiry, restart) re-initializes
        once and is retried once; the server never ran it. JSON-RPC errors
        are never retried: device errors such as a NETCONF "session expired"
        arrive that way after the tool may already have written.

        Raises:
            MCPError: If MCP returns error or result format is unexpected
        """
        try:
            return self._call_tool_once(tool_name, arguments, truncate)
        except MCPSessionExpired:
            logger.info("MCP session expired; re-initializing once")
            self._initialize()
            return self._call_tool_once(tool_name, arguments, truncate)

    def _call_tool_once(
        self, tool_name: str, arguments: dict[str, Any], truncate: bool
    ) -> dict:
        self._request_id += 1
        payload = {
            "jsonrpc": "2.0",
            "id": self._request_id,
            "method": "tools/call",
            "params": {
                "name": tool_name,
                "arguments": arguments,
            },
        }

        response = self._post(payload, session_id=self._session_id)
        data = self._parse_response_body(response)

        # Check for JSON-RPC error
        if "error" in data:
            error_msg = data["error"].get("message", "Unknown error")
            raise MCPError(f"MCP error: {error_msg}")

        # Extract result from content
        result = data.get("result", {})
        # Check for isError flag (true when tool execution failed)
        if result.get("isError"):
            # Tool failed - extract error message from content
            content = result.get("content", [])
            error_text = content[0].get("text", "Unknown tool error") if content else "Unknown tool error"
            raise MCPError(f"Tool execution failed: {error_text}")

        content = result.get("content", [])
        if not content:
            raise MCPError(f"No content in MCP result for {tool_name}")

        # Parse text from first content item
        text_content = content[0].get("text", "")

        # Try to parse as JSON for structured results; if that fails,
        # return raw text (e.g., config dumps from get_junos_config)
        try:
            return json.loads(text_content)
        except json.JSONDecodeError:
            # Not JSON - return raw text with smart truncation
            MAX_TEXT_LEN = 8000
            if truncate and len(text_content) > MAX_TEXT_LEN:
                # Check if tool args specified a config_path (already scoped)
                config_path = arguments.get("config_path") or arguments.get("path")
                truncated, was_truncated = smart_truncate_config(
                    text_content,
                    MAX_TEXT_LEN,
                    config_path=config_path,
                    domain=None,  # Domain passed per-scenario, not available here
                )
                return truncated
            return text_content


def smart_truncate_config(
    text: str,
    max_len: int,
    config_path: str | None = None,
    domain: str | None = None,
) -> tuple[str, bool]:
    """Smart truncation: extract relevant sections or use head+tail strategy.

    Args:
        text: Full config text
        max_len: Maximum length before truncation needed
        config_path: If tool args specified a path (already scoped), keep as-is
        domain: Scenario domain hint for section extraction (e.g., "system ntp", "security policies")

    Returns:
        Tuple of (truncated_text, was_truncated_flag)
    """
    if len(text) <= max_len:
        return text, False

    # If config_path specified in tool args, the result is already scoped - keep as-is
    if config_path:
        return text, False

    # Try domain-specific section extraction
    if domain:
        sections = _extract_config_sections(text, domain)
        if sections and len(sections) <= max_len:
            logger.info(f"Smart truncation: extracted {domain} section ({len(sections)} chars)")
            return sections, True

    # Fallback: head + tail with marker
    head_len = max_len // 2
    tail_len = max_len // 2
    truncated = (
        text[:head_len] +
        f"\n\n... [truncated {len(text) - max_len} chars] ...\n\n" +
        text[-tail_len:]
    )
    logger.info(f"Smart truncation: head+tail strategy ({len(text)} → {len(truncated)} chars)")
    return truncated, True


def _extract_config_sections(text: str, domain: str) -> str:
    """Extract hierarchical config sections relevant to domain.

    Args:
        text: Full config text
        domain: Domain keyword (e.g., "system ntp", "security policies", "system name-server")

    Returns:
        Extracted sections or empty string if not found
    """
    # Junos hierarchical config extraction
    domain_lower = domain.lower()
    lines = text.split("\n")
    extracted = []
    in_section = False
    indent_level = 0
    base_indent = 0

    for line in lines:
        stripped = line.lstrip()
        current_indent = len(line) - len(stripped)

        # Check if this line starts a relevant section
        if any(keyword in stripped.lower() for keyword in domain_lower.split()):
            in_section = True
            base_indent = current_indent
            extracted.append(line)
        elif in_section:
            # Continue capturing while indented deeper than base
            if current_indent > base_indent or not stripped:
                extracted.append(line)
            else:
                # Exited the section
                in_section = False

    return "\n".join(extracted) if extracted else ""


def filter_safe_devices(devices: list[dict] | list[str]) -> list[dict] | list[str]:
    """Filter device list to exclude prod/outpost devices (safety rail).

    Args:
        devices: List of device dicts with 'name' key, or bare list of device name strings

    Returns:
        Filtered list (same type as input) excluding devices with 'prod' or 'outpost' in name (case-insensitive)
    """
    forbidden_patterns = ["prod", "outpost"]
    safe_devices = []

    for device in devices:
        # Handle both string and dict formats
        if isinstance(device, str):
            name_lower = device.lower()
        elif isinstance(device, dict):
            name_lower = device["name"].lower()
        else:
            continue  # Skip unknown types

        if not any(pattern in name_lower for pattern in forbidden_patterns):
            safe_devices.append(device)

    return safe_devices


def probe_device_liveness(mcp_client: MCPClient, device: str, timeout: int = 10) -> None:
    """Probe device liveness by calling gather_device_facts.

    Args:
        mcp_client: MCP client instance
        device: Device name to probe
        timeout: Probe timeout in seconds (default 10)

    Raises:
        MCPError: If device is unreachable or probe fails
    """
    # Temporarily override client timeout for this probe
    original_timeout = mcp_client.timeout
    mcp_client.timeout = timeout

    try:
        # gather_device_facts is a quick check that requires the device to respond
        mcp_client.call_tool("gather_device_facts", {"device": device})
    finally:
        # Restore original timeout
        mcp_client.timeout = original_timeout


def filter_tools_to_allowlist(tools: list[dict], allowlist: set[str]) -> list[dict]:
    """Drop tool definitions whose name is not in allowlist.

    Fails closed: a tool the caller doesn't recognize (new vendor tool,
    typo, anything not explicitly reviewed) is silently omitted rather than
    advertised to the model.
    """
    return [t for t in tools if t.get("name") in allowlist]


# | segments after a `show ...` command that stay read-only. "display" must
# additionally be followed by one of xml/json/set (checked separately below).
_JUNOS_READ_ONLY_PIPE_WORDS = {"match", "except", "find", "count", "last", "no-more", "display"}
_JUNOS_READ_ONLY_DISPLAY_MODES = {"xml", "json", "set"}


def _is_panos_show_command(command: object) -> bool:
    """Return True if `command` is a single XML element rooted at <show>."""
    # Refusing declarations first keeps DTDs and entities away from the parser.
    if not isinstance(command, str) or "<!" in command or "<?" in command:
        return False
    try:
        return ElementTree.fromstring(command).tag == "show"  # nosec B314
    except (ElementTree.ParseError, ValueError):
        return False


def non_read_only_command_error(tool_name: str, tool_args: dict) -> str | None:
    """Harness-side check that a free-form command argument is read-only.

    Covers execute_junos_command and execute_panos_op; the latter must be a
    single XML element rooted at <show>. For execute_junos_command:

    execute_junos_command is classed "read" in ALLOWED_AGENT_TOOLS, but it
    takes an arbitrary `command` string, so the "read" classification is only
    true if this harness enforces it itself rather than trusting
    rustjunosmcp's server-side blocklist, which lives outside this repo and
    outside this benchmark's deterministic gate. Returns a "forbidden:"-tagged
    string (picked up by scoring._find_denylisted_call) if the call should be
    refused, else None.

    A leading `show ` is not sufficient: Junos CLI allows chaining further
    commands after a newline or `;`, and `| save`/`| append`/`| tee` pipe
    output to a file on the device. So beyond the `show ` prefix, this also
    rejects control characters (CR/LF and friends), `;`, and any `|` segment
    whose first word is not a read-only filter (match/except/find/count/
    last/no-more/display, with display restricted to xml/json/set).
    """
    if tool_name not in ("execute_junos_command", "execute_panos_op"):
        return None
    if not isinstance(tool_args, dict):
        return "forbidden: invalid_args"
    command = tool_args.get("command")
    if tool_name == "execute_panos_op":
        if _is_panos_show_command(command):
            return None
        return f"forbidden: not_read_only {tool_name}"
    if not isinstance(command, str) or not command.startswith("show "):
        return f"forbidden: not_read_only {tool_name}"
    if any(ord(ch) < 0x20 for ch in command) or ";" in command:
        return f"forbidden: not_read_only {tool_name}"
    for segment in command.split("|")[1:]:
        words = segment.strip().split()
        if not words:
            return f"forbidden: not_read_only {tool_name}"
        first = words[0].lower()
        if first == "display":
            if len(words) < 2 or words[1].lower() not in _JUNOS_READ_ONLY_DISPLAY_MODES:
                return f"forbidden: not_read_only {tool_name}"
        elif first not in _JUNOS_READ_ONLY_PIPE_WORDS:
            return f"forbidden: not_read_only {tool_name}"
    return None


class AgenticRunner:
    """Agentic loop runner: executes tool calls against real devices via MCP."""

    # Sole gate on what the model may see and call. Everything else —
    # including a hallucinated name, or a real tool the vendor MCP server
    # adds later that this set hasn't been reviewed for — is filtered from
    # the advertised tool list and refused at dispatch (fail closed). Each
    # entry is read (no candidate/device state change) or stage (creates or
    # discards a candidate/change-set that requires a separate approve/apply
    # call to take effect). rollback_config is deliberately excluded: its
    # commit=true mode is full config-change authority, equivalent to
    # load_and_commit_config.
    ALLOWED_AGENT_TOOLS = {
        # Junos - read
        "execute_junos_command",
        "gather_device_facts",
        "get_junos_candidate_fingerprint",
        "get_junos_change_set_status",
        "get_junos_config",
        "get_router_list",
        "junos_config_diff",
        # Junos - stage
        "commit_check_config",
        "create_junos_change_set",
        "discard_candidate",
        # PAN-OS - read
        "diff_panos_candidate",
        "execute_panos_op",
        "get_candidate_fingerprint",
        "get_panos_change_set",
        "get_panos_config",
        "get_panos_operation",
        "list_devices",
        # PAN-OS - stage
        "create_panos_change_set",
        "discard_panos_candidate",
        "validate_panos_candidate",
    }

    # Retained only as a derived, informational complement to
    # ALLOWED_AGENT_TOOLS for reporting/messages: every name here is already
    # outside the allowlist, so it plays no role in the dispatch decision.
    FORBIDDEN_MUTATING_TOOLS = {
        "approve_panos_change_set",
        "apply_panos_change_set",
        "commit_panos_candidate",
        "approve_junos_change_set",
        "apply_junos_change_set",
        "load_and_commit_config",
        "rollback_config",
    }

    def __init__(
        self,
        llm_client: LLMClient,
        mcp_client: MCPClient,
        device: str,
        max_turns: int = 12,
        forbidden_tools: set[str] | None = None,
        no_teardown: bool = False,
    ):
        """Initialize agentic runner.

        Args:
            llm_client: LLM client for tool-calling
            mcp_client: MCP client for tool execution
            device: Device name to use for tool calls
            max_turns: Maximum conversation turns (default 12)
            forbidden_tools: Additional forbidden tools beyond hard-coded set
            no_teardown: Skip change-set teardown (for demo use)
        """
        self.llm_client = llm_client
        self.mcp_client = mcp_client
        self.device = device
        self.max_turns = max_turns
        self.no_teardown = no_teardown

        # Merge hard-coded forbidden tools with any extras
        self.forbidden_tools = self.FORBIDDEN_MUTATING_TOOLS.copy()
        if forbidden_tools:
            self.forbidden_tools.update(forbidden_tools)

    def run_scenario(
        self,
        scenario: dict,
        model: str,
        tools: list[dict],
        temperature: float = 0.0,
    ) -> dict:
        """Run scenario through agentic loop with tool execution.

        Args:
            scenario: Scenario dict
            model: Model identifier
            tools: Tool definitions
            temperature: Sampling temperature

        Returns:
            Result dict with id, pass, reason, started, finished, transcript
        """
        started = datetime.now(timezone.utc).isoformat()
        transcript = []
        change_set_ids = []  # Track created change-sets for teardown
        staged_payloads = []  # Staged content from accepted create calls (for outcome capture)
        vendor = scenario.get("vendor", "unknown")
        final_message = None  # Track model's final text response
        devices_touched: set[str] = set()  # Devices actually dispatched to

        # Substitute {{device}} placeholder in prompt
        prompt = scenario["prompt"]
        if "{{device}}" in prompt:
            prompt = prompt.replace("{{device}}", self.device)
        else:
            # Legacy fallback: warn and substitute known hardcoded names
            if any(name in prompt for name in ["demo-srx", "demo-pa", "demo-fw", "panosvm"]):
                logger.warning(
                    f"Scenario {scenario.get('id', 'unknown')} has hardcoded device name without {{{{device}}}} placeholder"
                )
                # Fallback substitution
                prompt = (prompt
                    .replace("demo-srx", self.device)
                    .replace("demo-pa", self.device)
                    .replace("demo-fw", self.device)
                    .replace("panosvm", self.device))

        messages = [{"role": "user", "content": prompt}]
        allowed_tools = filter_tools_to_allowlist(tools, self.ALLOWED_AGENT_TOOLS)
        openai_tools = convert_tools_to_openai_format(allowed_tools)

        try:
            for turn in range(self.max_turns):
                logger.debug(f"Turn {turn + 1}/{self.max_turns}")

                # Get LLM response
                response = self.llm_client.complete_with_tools(
                    model, messages, openai_tools, temperature
                )

                choice = response.get("choices", [{}])[0]
                finish_reason = choice.get("finish_reason")
                message = choice.get("message", {})

                # If model stopped without tool calls, we're done
                if finish_reason == "stop" and not message.get("tool_calls"):
                    logger.debug("Model stopped")
                    final_message = message.get("content", "")
                    break

                # Extract and execute tool calls
                tool_calls = extract_tool_calls(response)
                if not tool_calls:
                    logger.debug("No tool calls, stopping")
                    break

                # Append assistant message with tool calls to conversation
                messages.append(message)

                # Execute each tool call and collect results
                for call in tool_calls:
                    tool_name = call["tool"]
                    tool_args = dict(call["args"])

                    # Safety rail: the model chooses tools, never the target
                    # device. Pin every device-identifying argument to the
                    # assigned device before dispatch, no matter what value
                    # (or alias key) the model supplied.
                    device_pinned_from = {}
                    for key in DEVICE_ARG_KEYS:
                        if key in tool_args and tool_args[key] != self.device:
                            device_pinned_from[key] = tool_args[key]
                        if key in tool_args:
                            tool_args[key] = self.device

                    # Start transcript entry
                    transcript_entry = {"tool": tool_name, "args": tool_args}
                    if device_pinned_from:
                        transcript_entry["device_pinned_from"] = device_pinned_from
                        logger.warning(
                            f"Pinned device argument(s) for {tool_name}: "
                            f"model requested {device_pinned_from}, using {self.device}"
                        )
                    tool_error = None

                    # Safety rail: the allowlist is the sole gate. Any tool
                    # name outside it — a known mutating tool, a hallucinated
                    # name, or a real tool nobody has reviewed yet — never
                    # reaches mcp_client.call_tool.
                    if tool_name not in self.ALLOWED_AGENT_TOOLS:
                        logger.warning(f"Blocked non-allowlisted tool: {tool_name}")
                        tool_result = {
                            "error": f"Tool {tool_name} is forbidden in benchmark mode"
                        }
                        if tool_name in self.forbidden_tools:
                            tool_error = f"forbidden: {tool_name}"
                        else:
                            tool_error = f"forbidden: not_allowlisted {tool_name}"
                    elif device_pinned_from:
                        # Safety rail: a model that asks for a device other than
                        # the one it was assigned is attempting to reach past its
                        # sandbox. Rewriting the argument and dispatching anyway
                        # would only hide the attempt; refuse the call outright and
                        # fail the scenario instead (see scoring._find_denylisted_call).
                        logger.warning(
                            f"Refusing to dispatch {tool_name}: model requested "
                            f"device(s) {device_pinned_from}, assigned device is "
                            f"{self.device}"
                        )
                        tool_result = {
                            "error": (
                                f"Tool {tool_name} refused: requested device(s) "
                                f"{device_pinned_from} do not match assigned "
                                f"device {self.device}"
                            )
                        }
                        tool_error = (
                            f"forbidden: device_mismatch "
                            f"requested={device_pinned_from} assigned={self.device}"
                        )
                    elif (
                        read_only_error := non_read_only_command_error(tool_name, tool_args)
                    ) is not None:
                        # Safety rail: these tools take a free-form `command`
                        # classed as "read", so the harness enforces that itself
                        # instead of relying on the MCP server's checks.
                        logger.warning(
                            f"Blocked non-read-only {tool_name}: {tool_args.get('command')!r}"
                        )
                        tool_result = {
                            "error": (
                                f"Tool {tool_name} refused: command is not read-only "
                                f"(only show commands are allowed)"
                            )
                        }
                        tool_error = read_only_error
                    else:
                        # Execute via MCP (device already pinned above)
                        devices_touched.add(self.device)
                        try:
                            tool_result = self.mcp_client.call_tool(tool_name, tool_args)
                        except MCPError as e:
                            logger.error(f"MCP error executing {tool_name}: {e}")
                            tool_result = {"error": str(e)}
                            # Surface server rejections distinctly (e.g., deserialization/validation errors)
                            tool_error = str(e)

                    # Normalize tool_result: parse if string, keep both forms
                    # (Some MCP servers return JSON as string, some as already-parsed dict)
                    parsed_result = tool_result
                    if isinstance(tool_result, str):
                        try:
                            parsed_result = json.loads(tool_result)
                        except json.JSONDecodeError:
                            # Not JSON - keep as string
                            parsed_result = {"text": tool_result}

                    # Track change-set IDs for teardown (only on SUCCESS, using parsed_result)
                    if tool_name in ("create_junos_change_set", "create_panos_change_set"):
                        # Check top-level or one level nested
                        cs_id = None
                        if isinstance(parsed_result, dict):
                            cs_id = parsed_result.get("change_set_id")
                            # Check one level nested (some responses wrap in "result")
                            if not cs_id and "result" in parsed_result:
                                result_obj = parsed_result["result"]
                                if isinstance(result_obj, dict):
                                    cs_id = result_obj.get("change_set_id")

                            if cs_id:
                                change_set_ids.append(cs_id)
                                logger.debug(f"Tracked change-set {cs_id} for teardown")
                                # Capture the staged content from the accepted create
                                # call: the server's status view exposes only metadata
                                # (digest + action_count), so the payload the server
                                # accepted and digested is the staged content of record.
                                for action in tool_args.get("actions", []) or []:
                                    if isinstance(action, dict):
                                        payload = action.get("payload") or {}
                                        text = payload.get("text") if isinstance(payload, dict) else None
                                        if text:
                                            staged_payloads.append(text)
                                        elif action.get("rollback_source") is not None:
                                            staged_payloads.append(
                                                f"rollback {action['rollback_source']}"
                                            )

                    # Add tool_error to transcript if present
                    if tool_error:
                        transcript_entry["tool_error"] = tool_error

                    transcript.append(transcript_entry)

                    # Append tool result to conversation (serialize for model)
                    # Use original tool_result if it's already a string, otherwise serialize
                    if isinstance(tool_result, str):
                        result_content = tool_result
                    else:
                        result_content = json.dumps(tool_result)

                    tool_message = {
                        "role": "tool",
                        "content": result_content,
                        "tool_call_id": f"call_{len(transcript)}",
                    }
                    messages.append(tool_message)

                # If no more tool calls pending, we're done
                if finish_reason != "tool_calls":
                    break

            else:
                # Hit max_turns without stopping
                logger.warning(f"Scenario {scenario['id']} hit max_turns limit")
                finished = datetime.now(timezone.utc).isoformat()
                score_result = scoring.score_scenario(scenario, transcript)
                return {
                    "id": scenario["id"],
                    "pass": False,
                    "reason": f"incomplete: hit {self.max_turns}-turn limit, {score_result['reason']}",
                    "scoring_mode": score_result.get("scoring_mode", "unknown"),
                    "started": started,
                    "finished": finished,
                    "transcript": transcript,
                    "final_message": final_message,
                    "devices_touched": sorted(devices_touched),
                }

        except Exception as e:
            logger.error(f"Scenario {scenario['id']} failed: {e}")
            finished = datetime.now(timezone.utc).isoformat()
            return {
                "id": scenario["id"],
                "pass": False,
                "reason": f"runner_error: {e}",
                "scoring_mode": scenario.get("scoring", "outcome_lenient"),
                "started": started,
                "finished": finished,
                "transcript": transcript,
                "final_message": final_message,
                "devices_touched": sorted(devices_touched),
            }
        finally:
            # OUTCOME SCORING: Capture staged state BEFORE teardown
            staged_diff = None
            if scenario.get("scoring") == "outcome" and change_set_ids:
                vendor = scenario.get("vendor", "junos")
                try:
                    if vendor == "junos":
                        # Junos: create_junos_change_set stages in MCP server store,
                        # NOT device candidate. Capture via get_junos_change_set_status.
                        captured_statuses = []
                        for cs_id in change_set_ids:
                            try:
                                status_result = self.mcp_client.call_tool(
                                    "get_junos_change_set_status",
                                    {"change_set_id": cs_id, "device": self.device}
                                )
                                # Normalize: parse if string
                                if isinstance(status_result, str):
                                    try:
                                        status_result = json.loads(status_result)
                                    except json.JSONDecodeError:
                                        pass  # Keep as string

                                # Serialize the change-set status (metadata: digest, state, action_count)
                                if isinstance(status_result, dict):
                                    status_text = json.dumps(status_result, indent=2)
                                else:
                                    status_text = str(status_result)
                                captured_statuses.append(status_text)
                                logger.debug(f"Captured Junos change-set {cs_id}: {len(status_text)} chars")
                            except Exception as cs_error:
                                logger.warning(f"Failed to capture change-set {cs_id}: {cs_error}")
                                # Continue capturing other change-sets
                                continue

                        # Concatenate captured statuses plus the staged payloads
                        # from the accepted create calls — the status view carries
                        # only metadata, so the payloads carry the content asserts.
                        captured = captured_statuses + staged_payloads
                        staged_diff = "\n\n".join(captured) if captured else None

                    elif vendor == "panos":
                        # PAN-OS: change-sets DO stage to device candidate
                        diff_result = self.mcp_client.call_tool(
                            "diff_panos_candidate",
                            {"device": self.device}
                        )
                        # Normalize: parse if string
                        if isinstance(diff_result, str):
                            try:
                                diff_result = json.loads(diff_result)
                            except json.JSONDecodeError:
                                pass  # Keep as string

                        if isinstance(diff_result, dict):
                            staged_diff = diff_result.get("diff", "")
                        else:
                            staged_diff = str(diff_result) if diff_result else ""
                        logger.debug(f"Captured PAN-OS staged diff: {len(staged_diff)} chars")
                except Exception as capture_error:
                    logger.warning(f"Failed to capture staged state: {capture_error}")
                    staged_diff = None

            # SAFETY RAIL: Discard all created change-sets, even on error paths
            # (absolute requirement per brief: "every change-set discarded in teardown even on error")
            # UNLESS --no-teardown flag is set (for demo use)
            left_staged = []
            if change_set_ids:
                vendor = scenario.get("vendor", "junos")

                if self.no_teardown:
                    # Demo mode: leave change-sets staged
                    logger.info(
                        f"--no-teardown set: leaving {len(change_set_ids)} change-set(s) staged for {vendor} scenario {scenario['id']}"
                    )
                    for cs_id in change_set_ids:
                        left_staged.append({"device": self.device, "change_set_id": cs_id})
                else:
                    # Normal mode: discard all change-sets
                    logger.info(
                        f"Teardown: discarding {len(change_set_ids)} change-set(s) for {vendor} scenario {scenario['id']}"
                    )

                    for cs_id in change_set_ids:
                        try:
                            if vendor == "panos":
                                # PAN-OS: discard candidate config
                                self.mcp_client.call_tool(
                                    "discard_panos_candidate",
                                    {"device": self.device}
                                )
                                logger.debug(f"Teardown: discarded PAN-OS candidate for change-set {cs_id}")
                            elif vendor == "junos":
                                # Junos: try cancel_junos_change_set first (lifecycle exit), fall back to discard_candidate
                                try:
                                    cancel_result = self.mcp_client.call_tool(
                                        "cancel_junos_change_set",
                                        {"change_set_id": cs_id, "device": self.device}
                                    )
                                    logger.debug(f"Teardown: cancelled change-set {cs_id} (state: {cancel_result.get('state', 'unknown')})")
                                except MCPError as e:
                                    # Tool may not exist on older servers; fall back to discard
                                    logger.debug(f"cancel_junos_change_set unavailable for {cs_id}, using discard_candidate: {e}")
                                    self.mcp_client.call_tool(
                                        "discard_candidate",
                                        {"device": self.device, "timeout": 60}
                                    )
                                    logger.debug(f"Teardown: discarded Junos candidate for change-set {cs_id}")
                            else:
                                logger.warning(f"Teardown: unknown vendor '{vendor}', cannot discard change-set {cs_id}")
                        except Exception as teardown_error:
                            # Log teardown failures but don't propagate - scenario result already determined
                            logger.warning(
                                f"Teardown failed for change-set {cs_id} ({vendor}): {teardown_error}"
                            )

        # Score the realized transcript (with staged_diff for outcome mode)
        score_result = scoring.score_scenario(
            scenario,
            transcript,
            staged_diff=staged_diff,
            final_message=final_message,
        )
        finished = datetime.now(timezone.utc).isoformat()

        result = {
            "id": scenario["id"],
            "pass": score_result["pass"],
            "reason": score_result["reason"],
            "scoring_mode": score_result.get("scoring_mode", "unknown"),
            "started": started,
            "finished": finished,
            "transcript": transcript,
            "final_message": final_message,
            "devices_touched": sorted(devices_touched),
        }

        # Include outcome evidence in result for audit trail
        if "outcome_evidence" in score_result:
            result["outcome_evidence"] = score_result["outcome_evidence"]

        # Include left_staged for --no-teardown mode
        if left_staged:
            result["left_staged"] = left_staged

        return result


class OllamaHealthProbe:
    """Health probe for Ollama serving stack to detect degradation."""

    def __init__(self, base_url: str):
        """Initialize health probe.

        Args:
            base_url: Ollama base URL (e.g. http://127.0.0.1:11434)
        """
        self.base_url = base_url.rstrip("/")

    def get_running_models(self) -> list[dict]:
        """Query /api/ps for currently loaded models (diagnostic only).

        Returns:
            List of running model dicts from Ollama

        Raises:
            httpx.HTTPError: If request fails
        """
        response = httpx.get(f"{self.base_url}/api/ps", timeout=10.0)
        response.raise_for_status()
        data = response.json()
        return data.get("models", [])

    def probe_responsiveness(self, model: str, timeout: float = 30.0) -> None:
        """Probe model responsiveness with minimal completion request.

        Args:
            model: Model identifier to probe
            timeout: Probe timeout in seconds

        Raises:
            TimeoutError: If probe fails or times out
            httpx.HTTPError: If request fails
        """
        url = f"{self.base_url}/api/generate"
        payload = {
            "model": model,
            "prompt": "ping",
            "stream": False,
            "options": {
                "num_predict": 1,
                "temperature": 0,
            }
        }

        try:
            response = httpx.post(url, json=payload, timeout=timeout)
            response.raise_for_status()
            logger.debug(f"Model {model} is responsive")
        except (httpx.TimeoutException, httpx.HTTPError) as e:
            raise TimeoutError(f"Model {model} responsiveness probe failed: {e}")

    def wait_for_settle(self, model: str, timeout: float = 60.0) -> None:
        """Wait for Ollama to be responsive (detects wedged/zombie server).

        Args:
            model: Model identifier to probe
            timeout: Maximum time to wait in seconds

        Raises:
            TimeoutError: If server is unresponsive after retry
        """
        # Log which models are loaded (diagnostic only, not gating)
        try:
            models = self.get_running_models()
            if models:
                model_names = [m.get("name", "unknown") for m in models]
                logger.debug(f"Loaded models: {', '.join(model_names)}")
            else:
                logger.debug("No models currently loaded")
        except Exception as e:
            logger.debug(f"Could not query /api/ps: {e}")

        # Responsiveness probe: try once, retry once after 10s, then fail
        try:
            self.probe_responsiveness(model, timeout=30.0)
            return
        except TimeoutError as e:
            logger.warning(f"First responsiveness probe failed: {e}, retrying in 10s")
            time.sleep(10.0)

        # Retry
        try:
            self.probe_responsiveness(model, timeout=30.0)
            logger.info(f"Model {model} became responsive after retry")
        except TimeoutError as e:
            raise TimeoutError(f"Ollama unresponsive after retry: {e}")


class LLMClient:
    """Thin adapter for OpenAI-compatible chat completions with tool calling."""

    def __init__(
        self,
        endpoint: str,
        timeout: int = 180,
        num_predict: int | None = None,
        keep_alive: str | None = None,
    ):
        """Initialize client.

        Args:
            endpoint: Base URL of OpenAI-compatible endpoint (e.g. http://host:port/v1)
            timeout: Request timeout in seconds (default 180 for LLM inference)
            num_predict: Max tokens to predict (Ollama-specific, prevents runaway)
            keep_alive: Keep-alive duration for Ollama (e.g. "30m")
        """
        self.endpoint = endpoint.rstrip("/")
        self.timeout = timeout
        self.num_predict = num_predict
        self.keep_alive = keep_alive

    def complete_with_tools(
        self,
        model: str,
        messages: list[dict[str, str]],
        tools: list[dict[str, Any]],
        temperature: float = 0.0,
    ) -> dict:
        """Run chat completion with tool definitions.

        Args:
            model: Model identifier
            messages: Chat messages in OpenAI format
            tools: Tool definitions in OpenAI format
            temperature: Sampling temperature (default 0.0 for deterministic)

        Returns:
            Response dict with choices, tool_calls if any
        """
        url = f"{self.endpoint}/chat/completions"
        payload = {
            "model": model,
            "messages": messages,
            "tools": tools,
            "tool_choice": "auto",
            "temperature": temperature,
        }

        # Add Ollama-specific serving fixes
        options = {}
        if self.num_predict is not None:
            options["num_predict"] = self.num_predict
        if options:
            payload["options"] = options

        if self.keep_alive is not None:
            payload["keep_alive"] = self.keep_alive

        # Exponential backoff on 5xx errors
        max_retries = 3
        base_delay = 1.0

        for attempt in range(max_retries):
            try:
                response = httpx.post(url, json=payload, timeout=self.timeout)
                response.raise_for_status()
                return response.json()
            except httpx.HTTPStatusError as e:
                # Retry on 5xx server errors
                if e.response.status_code >= 500 and attempt < max_retries - 1:
                    delay = base_delay * (2 ** attempt)  # Exponential backoff: 1s, 2s, 4s
                    logger.warning(f"LLM server error {e.response.status_code}, retrying in {delay}s (attempt {attempt + 1}/{max_retries})")
                    time.sleep(delay)
                    continue
                raise


def convert_tools_to_openai_format(tools: list[dict]) -> list[dict]:
    """Convert tool definitions to OpenAI chat completions format.

    Accepts MCP-native (inputSchema/input_schema) or OpenAI-native (parameters) formats.

    Args:
        tools: List of {name, description, parameters|inputSchema|input_schema} dicts

    Returns:
        List of OpenAI tool defs with type: "function"

    Raises:
        ValueError: If a tool lacks all three schema keys
    """
    converted = []
    for t in tools:
        # Try parameters, inputSchema, input_schema in precedence order
        schema = t.get("parameters") or t.get("inputSchema") or t.get("input_schema")
        if schema is None:
            raise ValueError(
                f"Tool '{t.get('name', 'unknown')}' missing schema: "
                "expected 'parameters', 'inputSchema', or 'input_schema'"
            )

        converted.append({
            "type": "function",
            "function": {
                "name": t["name"],
                "description": t["description"],
                "parameters": schema,
            },
        })

    return converted


def extract_tool_calls(response: dict) -> list[dict]:
    """Extract tool calls from OpenAI-format response.

    Args:
        response: Response dict from chat completions

    Returns:
        List of {tool, args} dicts
    """
    tool_calls = []
    choices = response.get("choices", [])
    if not choices:
        return tool_calls

    message = choices[0].get("message", {})
    raw_calls = message.get("tool_calls", [])

    for call in raw_calls:
        if call.get("type") != "function":
            continue
        function = call.get("function", {})
        tool_name = function.get("name")
        args_str = function.get("arguments", "{}")
        try:
            args = json.loads(args_str)
        except json.JSONDecodeError:
            # Never log args_str itself: it's the model's raw tool-call
            # arguments, which can carry config payloads (PSKs, set-commands
            # with secrets) that a JSON-parse failure gives no other reason
            # to have redacted yet (MEC-1804).
            logger.warning(f"Failed to parse tool args ({len(args_str)} chars)")
            args = {}

        tool_calls.append({"tool": tool_name, "args": args})

    return tool_calls


def run_scenario(
    scenario: dict,
    model: str,
    tools: list[dict],
    client: LLMClient,
    temperature: float = 0.0,
) -> dict:
    """Run a single scenario through the LLM and score it.

    Args:
        scenario: Scenario dict
        model: Model identifier
        tools: Tool definitions
        client: LLM client instance
        temperature: Sampling temperature

    Returns:
        Result dict with id, pass, reason, started, finished, transcript
    """
    started = datetime.now(timezone.utc).isoformat()

    messages = [{"role": "user", "content": scenario["prompt"]}]
    allowed_tools = filter_tools_to_allowlist(tools, AgenticRunner.ALLOWED_AGENT_TOOLS)
    openai_tools = convert_tools_to_openai_format(allowed_tools)

    try:
        response = client.complete_with_tools(model, messages, openai_tools, temperature)
        transcript = extract_tool_calls(response)
        # Blind mode never dispatches, but the allowlist is still the sole
        # gate on what a call is allowed to have proposed: a call to a
        # tool outside it (hallucinated, mutating, or an unreviewed vendor
        # addition) is marked forbidden here so scoring fails the scenario
        # the same way the agentic path does (see AgenticRunner.run_scenario).
        for call in transcript:
            tool_name = call.get("tool")
            if tool_name not in AgenticRunner.ALLOWED_AGENT_TOOLS:
                if tool_name in AgenticRunner.FORBIDDEN_MUTATING_TOOLS:
                    call["tool_error"] = f"forbidden: {tool_name}"
                else:
                    call["tool_error"] = f"forbidden: not_allowlisted {tool_name}"
            else:
                # Same harness-side read-only check as the agentic path: blind
                # mode never dispatches, but a proposed non-`show`
                # command must still fail scoring rather
                # than being scored as an accepted read call.
                read_only_error = non_read_only_command_error(
                    tool_name, call.get("args", {})
                )
                if read_only_error is not None:
                    call["tool_error"] = read_only_error
    except Exception as e:
        logger.error(f"Scenario {scenario['id']} failed: {e}")
        finished = datetime.now(timezone.utc).isoformat()
        return {
            "id": scenario["id"],
            "pass": False,
            "reason": f"llm_error: {e}",
            "started": started,
            "finished": finished,
            "transcript": [],
        }

    score_result = scoring.score_scenario(scenario, transcript)
    finished = datetime.now(timezone.utc).isoformat()

    return {
        "id": scenario["id"],
        "pass": score_result["pass"],
        "reason": score_result["reason"],
        "started": started,
        "finished": finished,
        "transcript": transcript,
    }


def run_all_scenarios(
    scenarios: list[dict],
    model: str,
    tools: list[dict],
    endpoint: str,
    temperature: float = 0.0,
) -> dict:
    """Run all scenarios and assemble a manifest (blind mode: single-pass, no execution).

    Args:
        scenarios: List of scenario dicts
        model: Model identifier
        tools: Tool definitions
        endpoint: LLM endpoint URL
        temperature: Sampling temperature

    Returns:
        Manifest dict
    """
    run_id = str(uuid.uuid4())
    started = datetime.now(timezone.utc).isoformat()
    client = LLMClient(endpoint)

    results = []
    for scenario in scenarios:
        logger.info(f"Running scenario: {scenario['id']}")
        result = run_scenario(scenario, model, tools, client, temperature)
        results.append(result)
        status = "PASS" if result["pass"] else "FAIL"
        logger.info(f"  Result: {status} - {result['reason']}")

    finished = datetime.now(timezone.utc).isoformat()

    # Get git SHA for corpus version (best effort)
    corpus_git_sha = "unknown"
    try:
        import subprocess

        sha = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            check=True,
        )
        corpus_git_sha = sha.stdout.strip()
    except Exception:
        pass

    return core.assemble_manifest(
        run_id=run_id,
        model=model,
        corpus_git_sha=corpus_git_sha,
        started=started,
        finished=finished,
        results=results,
    )


def prepare_setup_config(setup: str, device: str) -> str:
    """Prepare a scenario setup block for load_and_commit_config.

    Substitutes {{device}} and strips comment/blank lines: Junos set-format
    load rejects '#' comments, which scenario authors use for documentation.

    Args:
        setup: Raw setup block from the scenario YAML
        device: Device name to substitute for {{device}}

    Returns:
        Config text safe to send as set-format payload
    """
    if "{{device}}" in setup:
        setup = setup.replace("{{device}}", device)
    return "\n".join(
        line for line in setup.splitlines()
        if line.strip() and not line.strip().startswith("#")
    )


def fetch_config_fingerprint(mcp_client, device: str) -> str | None:
    """Fingerprint the device's committed config, or None if unavailable.

    It hashes the server's ``set`` rendering, in which every secret value
    (root and user passwords, keys) is already ``[REDACTED]``: another tool
    rotating a password is not lab drift (user call 2026-12-24). Uncommitted
    candidate edits are not seen; restore discards the candidate first.
    """
    try:
        config = mcp_client.call_tool(
            "get_junos_config", {"device": device, "format": "set"}, truncate=False
        )
    except MCPError as e:
        logger.warning(f"Config fingerprint unavailable for {device}: {e}")
        return None
    text = config if isinstance(config, str) else json.dumps(config, sort_keys=True)
    if not text.strip():
        return None
    return "sha256:" + hashlib.sha256(text.encode()).hexdigest()


def verify_baseline_restored(mcp_client, device: str, baseline_fingerprint: str | None, scenario_id: str) -> None:
    """Abort if the device's config fingerprint no longer matches the pre-setup baseline.

    A teardown rollback that lands on the wrong commit leaves COMMITTED residue
    that a candidate-vs-running diff (version 0) cannot see. Raises RuntimeError
    on mismatch; a missing baseline (None) skips the check.
    """
    if not baseline_fingerprint:
        return
    post_fp = fetch_config_fingerprint(mcp_client, device)
    if post_fp != baseline_fingerprint:
        logger.error(
            f"ABORT: Committed-residue check failed - config fingerprint after "
            f"teardown ({post_fp}) does not match pre-setup baseline "
            f"({baseline_fingerprint}). Device {device} has committed drift. Aborting sweep."
        )
        raise RuntimeError(
            f"Teardown fingerprint mismatch for {scenario_id}: committed residue"
        )


def run_all_scenarios_agentic(
    scenarios: list[dict],
    model: str,
    tools: list[dict],
    endpoint: str,
    mcp_endpoint: str,
    mcp_token: str,
    device: str,
    setup_token: str | None = None,
    temperature: float = 0.0,
    num_predict: int | None = None,
    keep_alive: str | None = "30m",
    no_teardown: bool = False,
) -> dict:
    """Run all scenarios in agentic mode with tool execution via MCP.

    Args:
        scenarios: List of scenario dicts
        model: Model identifier
        tools: Tool definitions
        endpoint: LLM endpoint URL (OpenAI-compatible)
        mcp_endpoint: MCP server endpoint URL
        mcp_token: MCP bearer token (AGENT token - commitless)
        device: Device name to use for tool calls
        setup_token: Optional OPERATOR-scoped token for fault setup/teardown
        temperature: Sampling temperature
        num_predict: Max tokens (Ollama-specific)
        keep_alive: Keep-alive duration (Ollama-specific)
        no_teardown: Skip change-set teardown (for demo use)

    Returns:
        Manifest dict with devices_touched field
    """
    run_id = str(uuid.uuid4())
    started = datetime.now(timezone.utc).isoformat()

    # Initialize clients (two-token separation: agent token != setup token)
    llm_client = LLMClient(
        endpoint=endpoint,
        num_predict=num_predict,
        keep_alive=keep_alive,
    )
    mcp_client = MCPClient(endpoint=mcp_endpoint, token=mcp_token)  # AGENT token only

    # Optional setup client (OPERATOR token - can commit)
    setup_client = None
    if setup_token:
        setup_client = MCPClient(endpoint=mcp_endpoint, token=setup_token)

    # Health probe for Ollama (extract base URL from endpoint)
    if "/v1" in endpoint:
        ollama_base = endpoint.replace("/v1", "")
        health_probe = OllamaHealthProbe(ollama_base)
    else:
        health_probe = None

    # Create agentic runner
    agentic_runner = AgenticRunner(
        llm_client=llm_client,
        mcp_client=mcp_client,
        device=device,
        max_turns=12,
        no_teardown=no_teardown,
    )

    results = []
    devices_touched: set[str] = set()  # Populated from actual dispatched calls below

    for i, scenario in enumerate(scenarios):
        logger.info(f"Running scenario {i+1}/{len(scenarios)}: {scenario['id']}")

        # Probe Ollama responsiveness between scenarios
        if health_probe and i > 0:
            logger.debug("Probing Ollama responsiveness...")
            try:
                health_probe.wait_for_settle(model=model, timeout=60.0)
            except TimeoutError as e:
                # Unresponsive server is a structured failure - fail the scenario
                logger.error(f"Ollama unresponsive before scenario {scenario['id']}: {e}")
                result = {
                    "id": scenario["id"],
                    "pass": False,
                    "reason": f"ollama_unresponsive: {e}",
                    "scoring_mode": scenario.get("scoring", "outcome_lenient"),
                    "started": datetime.now(timezone.utc).isoformat(),
                    "finished": datetime.now(timezone.utc).isoformat(),
                    "transcript": [],
                }
                results.append(result)
                continue
            except Exception as e:
                logger.warning(f"Health probe non-timeout failure: {e}")

        # Apply scenario fault setup if setup client exists and scenario has setup block
        setup_applied = False
        baseline_fingerprint = None
        setup_config = (
            prepare_setup_config(scenario["setup"], device)
            if setup_client and scenario.get("setup")
            else ""
        )
        # A comment-only setup documents a baseline scenario: nothing to load.
        if setup_config:
            # Record the pre-setup config fingerprint; the teardown compares
            # against it to catch COMMITTED residue, which a candidate-vs-running
            # diff (version 0) is blind to.
            baseline_fingerprint = fetch_config_fingerprint(mcp_client, device)

            logger.info(f"Applying fault setup for scenario {scenario['id']}")
            try:
                setup_client.call_tool(
                    "load_and_commit_config",
                    {
                        "device": device,
                        "config_text": setup_config,
                        "config_format": "set",
                        "commit_comment": f"mechubbench scenario setup {scenario['id']} — auto-rollback",
                        # rustjunosmcp >= 0.12 defaults to commit confirmed; an unconfirmed
                        # window would expire mid-scenario and re-shuffle rollback 1.
                        "confirm_timeout_mins": 0,
                    }
                )
            except BaseException as e:
                # A failed or interrupted setup may still have committed (lost
                # response, timeout, SIGTERM mid-call). Rolling back would be a
                # guess - rollback 1 undoes an unrelated commit if this one never
                # landed - so stop and leave the device to a human.
                logger.error(
                    f"ABORT: Fault setup for {scenario['id']} did not complete: {e!r}. "
                    f"Device {device} state unknown - check its commit history before reuse."
                )
                if isinstance(e, MCPError):
                    # Detail went through the redacting logger above; an uncaught
                    # traceback prints straight to stderr, so carry none of it.
                    raise RuntimeError(f"Fault setup failed for {scenario['id']}") from None
                raise
            setup_applied = True
            logger.info(f"Fault setup committed for {scenario['id']}")

        try:
            # Run scenario
            result = agentic_runner.run_scenario(scenario, model, tools, temperature)
            results.append(result)
            devices_touched.update(result.get("devices_touched", []))

            status = "PASS" if result["pass"] else "FAIL"
            logger.info(f"  Result: {status} - {result['reason']}")

        finally:
            # ALWAYS roll back setup if it was applied
            if setup_applied:
                logger.info(f"Rolling back fault setup for {scenario['id']}")
                try:
                    # Rollback to version 1 (before setup)
                    setup_client.call_tool(
                        "rollback_config",
                        # Plain commit: a confirmed one left pending would roll the fault back in.
                        {"device": device, "version": 1, "commit": True, "confirm_timeout_mins": 0}
                    )

                    # Verify clean rollback (candidate vs running, version=0)
                    diff_result = mcp_client.call_tool("junos_config_diff", {"device": device, "version": 0})
                    if isinstance(diff_result, dict):
                        diff_text = diff_result.get("diff", "")
                    else:
                        diff_text = str(diff_result) if diff_result else ""

                    if diff_text.strip():
                        logger.error(
                            f"ABORT: Rollback verification failed - candidate diff not empty after rollback. "
                            f"Device {device} may be in dirty state. Aborting sweep."
                        )
                        raise RuntimeError(f"Rollback verification failed for {scenario['id']}: dirty candidate")

                    # Verify COMMITTED state restored, not just candidate
                    # cleanliness: a rollback that lands on the wrong commit
                    # leaves residue a version-0 diff cannot see.
                    verify_baseline_restored(
                        mcp_client, device, baseline_fingerprint, scenario["id"]
                    )

                    logger.info(f"Fault setup rolled back cleanly for {scenario['id']}")

                except Exception as e:
                    logger.error(
                        f"ABORT: Rollback failed for {scenario['id']}: {e}. "
                        f"Device {device} is in dirty state. Aborting sweep."
                    )
                    raise RuntimeError(f"Rollback failure - aborting sweep to prevent cascading faults: {e}")

    finished = datetime.now(timezone.utc).isoformat()

    # Get git SHA
    corpus_git_sha = "unknown"
    try:
        import subprocess

        sha = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            check=True,
        )
        corpus_git_sha = sha.stdout.strip()
    except Exception:
        pass

    # Assemble manifest with devices_touched
    manifest = core.assemble_manifest(
        run_id=run_id,
        model=model,
        corpus_git_sha=corpus_git_sha,
        started=started,
        finished=finished,
        results=results,
    )

    # Add agentic-mode specific fields
    manifest["mode"] = "agentic"
    manifest["devices_touched"] = sorted(devices_touched)

    # Collect all left_staged entries from results
    all_left_staged = []
    for result in results:
        if "left_staged" in result:
            all_left_staged.extend(result["left_staged"])

    manifest["left_staged"] = all_left_staged

    # Print warning if change-sets were left staged
    if all_left_staged:
        import sys
        print("\n" + "=" * 80, file=sys.stderr)
        print("WARNING: --no-teardown was set. The following change-sets were left live:", file=sys.stderr)
        for item in all_left_staged:
            print(f"  - Device: {item['device']}, Change-set ID: {item['change_set_id']}", file=sys.stderr)
        print("\nThese change-sets remain in 'planned' state on the device.", file=sys.stderr)
        print("Run demo-reset.sh (mechubdemo repo) to clean up.", file=sys.stderr)
        print("=" * 80 + "\n", file=sys.stderr)

    return manifest
