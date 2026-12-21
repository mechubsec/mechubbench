"""Bench lab power: start stopped bench guests, check health, restore state.

Safety: only guests tagged `disposable` and not `protected` are ever touched,
checked against fresh cluster data immediately before every start/stop.
"""

from __future__ import annotations

import json
import re
import subprocess
import time
from dataclasses import dataclass
from typing import Callable, Literal

from mechubbench.guard import check_golden
from mechubbench.inventory import BenchDevice

BENCH_GUESTS = (611, 624, 632, 633, 634, 635)  # 624 csrx-host runs bench-csrx
CLUSTER_HOST = "pve2.mechub.org"
GUEST_RUNNING_TIMEOUT_S = 300
MCP_READY_TIMEOUT_S = 600
POLL_INTERVAL_S = 5

Ssh = Callable[[str, list[str]], str]


class LabRefused(RuntimeError):
    """A target guest is missing, not `disposable`, or `protected`."""


@dataclass(frozen=True)
class Guest:
    """One Proxmox guest as reported by the cluster resources API."""

    vmid: int
    name: str
    node: str
    kind: Literal["qemu", "lxc"]
    status: str
    tags: set[str]


def run_ssh(host: str, argv: list[str]) -> str:
    """Run `argv` on `root@host` over ssh and return stdout."""
    result = subprocess.run(
        ["ssh", f"root@{host}", *argv],
        capture_output=True,
        text=True,
        check=True,
        timeout=120,
    )
    return result.stdout


def guests(ssh: Ssh = run_ssh) -> list[Guest]:
    """Return every cluster guest, from one `pvesh get /cluster/resources` call."""
    raw = ssh(
        CLUSTER_HOST,
        [
            "pvesh", "get", "/cluster/resources",
            "--type", "vm", "--output-format", "json",
        ],
    )
    return [
        Guest(
            vmid=int(item["vmid"]),
            name=item.get("name", ""),
            node=item["node"],
            kind=item["type"],
            status=item["status"],
            tags=set(re.split(r"[;,\s]+", (item.get("tags") or "").casefold())) - {""},
        )
        for item in json.loads(raw)
    ]


_TOOL_BY_KIND = {"qemu": "qm", "lxc": "pct"}


def _check_guest(vmid: int, guest: Guest | None) -> None:
    """Raise LabRefused unless `guest` has a known type and is safe to touch."""
    if guest is None:
        raise LabRefused(f"guest {vmid} is missing from the cluster")
    if guest.kind not in _TOOL_BY_KIND:
        raise LabRefused(f"guest {vmid} has unsupported type {guest.kind!r}")
    if "protected" in guest.tags or "disposable" not in guest.tags:
        raise LabRefused(
            f"guest {vmid} ({guest.name}) tags {sorted(guest.tags)} "
            "fail the disposable/not-protected check"
        )


def _checked_targets(ssh: Ssh) -> dict[int, Guest]:
    """Fresh-fetch the bench guests; raise LabRefused if any fails the check."""
    by_vmid = {guest.vmid: guest for guest in guests(ssh)}
    for vmid in BENCH_GUESTS:
        _check_guest(vmid, by_vmid.get(vmid))
    return {vmid: by_vmid[vmid] for vmid in BENCH_GUESTS}


def _control(ssh: Ssh, vmid: int, verb: str) -> None:
    """Start or shut down one guest on its own node after a fresh tag check of it."""
    guest = {g.vmid: g for g in guests(ssh)}.get(vmid)
    _check_guest(vmid, guest)
    ssh(f"{guest.node}.mechub.org", [_TOOL_BY_KIND[guest.kind], verb, str(vmid)])


def _wait_running(vmid, ssh, sleep, clock, timeout_s) -> None:
    deadline = clock() + timeout_s
    while True:
        guest = {g.vmid: g for g in guests(ssh)}.get(vmid)
        if guest is not None and guest.status == "running":
            return
        if clock() >= deadline:
            raise TimeoutError(f"guest {vmid} not running after {timeout_s}s")
        sleep(POLL_INTERVAL_S)


def power_up(
    ssh: Ssh = run_ssh,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> dict[int, str]:
    """Start the stopped bench guests; return each guest's prior status.

    On any failure after the first start, guests already started are shut
    down (best effort) and the original error is re-raised with the partial
    prior states on its `prior` attribute.

    Raises:
        LabRefused: Before starting anything, if any target fails the check.
        TimeoutError: If a started guest is not running within 300 s.
    """
    prior = {vmid: guest.status for vmid, guest in _checked_targets(ssh).items()}
    started: dict[int, str] = {}
    try:
        for vmid, status in prior.items():
            if status == "running":
                continue
            started[vmid] = status  # recorded first: a failed start may still have run
            _control(ssh, vmid, "start")
            _wait_running(vmid, ssh, sleep, clock, GUEST_RUNNING_TIMEOUT_S)
    except BaseException as exc:  # SIGTERM (SystemExit) and Ctrl-C roll back too
        try:
            restore_power(started, ssh)
        except Exception:
            pass  # best effort; the original error matters more
        exc.prior = prior
        raise
    return prior


def restore_power(prior: dict, ssh: Ssh = run_ssh) -> None:
    """Shut down only the guests `power_up` started (prior status not running).

    Each guest gets its own fresh tag check; a failure never stops the
    remaining guests. Keys may be strings (JSON round trip).

    Raises:
        LabRefused: Listing every guest that could not be shut down.
    """
    failures = []
    for raw_key, status in prior.items():
        try:
            vmid = int(raw_key)
        except (TypeError, ValueError):
            failures.append(f"invalid vmid key {raw_key!r}")
            continue
        if vmid not in BENCH_GUESTS:
            failures.append(f"vmid {vmid} is not a bench guest")
            continue
        if status == "running":
            continue
        try:
            _control(ssh, vmid, "shutdown")
        except Exception as exc:
            failures.append(f"{vmid}: {exc}")
    if failures:
        raise LabRefused("restore_power failed: " + "; ".join(failures))


def wait_for_mcp(
    probe: Callable[[], object],
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
    timeout_s: int = MCP_READY_TIMEOUT_S,
) -> None:
    """Call `probe` until it succeeds; raise TimeoutError after 600 s."""
    deadline = clock() + timeout_s
    while True:
        try:
            probe()
            return
        except Exception as exc:  # endpoint still booting
            if clock() >= deadline:
                raise TimeoutError(f"MCP endpoint not answering: {exc}") from None
            sleep(POLL_INTERVAL_S)


def lab_healthy(
    operator_mcp, inventory: list[BenchDevice], golden: dict[str, str]
) -> list[str]:
    """Return human-readable lab problems (empty when healthy); never raises."""
    problems = []
    try:
        operator_mcp.call_tool("get_router_list", {}, truncate=False)
    except Exception as exc:
        problems.append(f"MCP probe failed: {exc}")
    try:
        problems += [
            f"golden drift: {name}"
            for name in check_golden(operator_mcp, inventory, golden)
        ]
    except Exception as exc:
        problems.append(f"golden check failed: {exc}")
    return problems
