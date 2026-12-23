"""llama-swap config entries, model download and service restart."""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
import time
from collections.abc import Callable
from pathlib import Path

import httpx

from mechubbench.drops.fit import Pick
from mechubbench.drops.watch import HF_BASE, Candidate

SWAP_URL = "http://127.0.0.1:8081"
_ID = re.compile(r"^drop-[a-z0-9][a-z0-9._-]*$")
# The Qwen4 reference runs at 256K; preloaded skills overflow 64K (Muse Glimmer 1.5).
CONTEXT = 262144


def swap_id(c: Candidate) -> str:
    """Return the llama-swap model id, ``drop-<family>-<variant>``, lower-case."""
    raw = f"drop-{c.family}-{c.variant}".lower()
    return re.sub(r"[^a-z0-9._-]+", "-", raw)


def _check_id(model_id: str) -> None:
    # Only drop-* ids are ever ours; issd-* and hand-written entries stay untouched.
    if not _ID.match(model_id):
        raise ValueError(f"refusing model id {model_id!r}: must match drop-*")


def _markers(model_id: str) -> tuple[str, str]:
    return (f"  # bench-drop:{model_id}:begin", f"  # bench-drop:{model_id}:end")


def add_entry(config_text: str, model_id: str, gguf_path: str, binary: str) -> str:
    """Insert a marked entry right under ``models:``, leaving all else intact."""
    _check_id(model_id)
    if re.search(r"\s", gguf_path):
        raise ValueError("gguf_path must not contain whitespace")
    begin, end = _markers(model_id)
    if begin in config_text:
        raise ValueError(f"{model_id} already present")
    lines = config_text.splitlines(keepends=True)
    index = next((i for i, ln in enumerate(lines) if ln.rstrip() == "models:"), None)
    if index is None:
        raise ValueError("config has no top-level 'models:' key")
    block = [
        f"{begin}\n",
        f'  "{model_id}":\n',
        f"    cmd: {binary} -c {CONTEXT} -m {gguf_path}\n",
        "    ttl: 900\n",
        f"{end}\n",
    ]
    return "".join(lines[: index + 1] + block + lines[index + 1 :])


def remove_entry(config_text: str, model_id: str) -> str:
    """Delete the marked block for ``model_id``; unmarked entries are never touched."""
    if not _ID.match(model_id):
        return config_text
    begin, end = _markers(model_id)
    lines = config_text.splitlines(keepends=True)
    stripped = [ln.rstrip() for ln in lines]
    if begin not in stripped or end not in stripped:
        return config_text
    start, stop = stripped.index(begin), stripped.index(end)
    if stop < start:
        return config_text
    return "".join(lines[:start] + lines[stop + 1 :])


def _systemctl_restart() -> None:
    subprocess.run(
        ["systemctl", "--user", "restart", "llama-swap"],
        check=True,
        capture_output=True,
        text=True,
        timeout=120,
    )


def _fetch_model_ids(base_url: str = SWAP_URL) -> list[str] | None:
    """Return served model ids, or None when llama-swap does not answer."""
    try:
        response = httpx.get(f"{base_url}/v1/models", timeout=5)
        response.raise_for_status()
        return [m["id"] for m in response.json().get("data", [])]
    except (httpx.HTTPError, ValueError, KeyError):
        return None


def _atomic_write(path: Path, text: str) -> None:
    """Replace ``path`` with ``text`` via a temp file in the same dir + os.replace.

    A symlinked config is written through to its target, never replaced by a file.
    """
    target = Path(path).resolve()
    staging = target.with_name(f".{target.name}.tmp")
    staging.write_text(text)
    shutil.copymode(target, staging)
    os.replace(staging, target)


def apply_config(
    path: Path,
    new_text: str,
    model_id: str,
    restart: Callable[[], None] = _systemctl_restart,
    list_models: Callable[[], list[str] | None] = _fetch_model_ids,
    timeout: float = 60,
    poll_interval: float = 1,
    expect_present: bool = True,
) -> str | None:
    """Write ``new_text``, restart llama-swap, and wait for ``model_id``.

    The config is replaced atomically; a ``.bak`` of the old one is kept.
    If the restart fails or the model does not appear (or, with
    ``expect_present=False``, does not disappear) within ``timeout``, the
    backup is restored, llama-swap restarted again, and the error string
    returned. Returns None on success.
    """
    path = Path(path)
    backup = path.with_name(path.name + ".bak")
    shutil.copy2(path, backup)
    _atomic_write(path, new_text)
    error = _restart_and_wait(
        restart, list_models, model_id, timeout, poll_interval, expect_present
    )
    if error is None:
        return None
    _atomic_write(path, backup.read_text())
    try:
        restart()
    except Exception as exc:  # noqa: BLE001 - report both failures
        error += f"; restoring backup also failed: {exc}"
    return error


def _restart_and_wait(restart, list_models, model_id, timeout, poll_interval, present):
    try:
        restart()
    except Exception as exc:  # noqa: BLE001 - any restart failure triggers rollback
        return f"llama-swap restart failed: {exc}"
    deadline = time.monotonic() + timeout
    while True:
        ids = list_models()
        # None = unreachable: never counts as verified, even for removals.
        if ids is not None and (model_id in ids) == present:
            return None
        if time.monotonic() >= deadline:
            state = "appear in" if present else "leave"
            return f"{model_id} did not {state} /v1/models within {timeout}s"
        time.sleep(poll_interval)


def unload_models(base_url: str = SWAP_URL, http=httpx) -> None:
    """Unload every model llama-swap is running (``GET /unload``).

    Called when a cycle pauses or ends, so no model stays resident (its TTL
    is 900 s) into the other agent's 01:00 jobs.

    Raises:
        httpx.HTTPError: llama-swap did not answer or refused.
        RuntimeError: ``GET /running`` still lists a model after the unload.
    """
    base = base_url.rstrip("/")
    http.get(f"{base}/unload", timeout=60).raise_for_status()
    response = http.get(f"{base}/running", timeout=30)
    response.raise_for_status()
    still = [entry.get("model", "?") for entry in response.json().get("running", [])]
    if still:
        raise RuntimeError(f"still loaded after /unload: {', '.join(still)}")


def llama_build(binary: str, run: Callable[[list[str]], str] | None = None) -> str:
    """Return the llama-server build number from ``--version`` (``build N``)."""
    cmd = [binary, "--version"]
    if run is None:
        done = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
        output = done.stdout + done.stderr
    else:
        output = run(cmd)
    match = re.search(r"build\s+(\d+)", output)
    if not match:
        raise ValueError(f"no build number in {binary} --version output")
    return match.group(1)


def _download_file(url: str, dest: Path, client: httpx.Client) -> None:
    part = dest.with_name(dest.name + ".part")
    have = part.stat().st_size if part.exists() else 0
    headers = {"Range": f"bytes={have}-"} if have else {}
    with client.stream("GET", url, headers=headers, follow_redirects=True) as resp:
        if resp.status_code == 416:  # nothing left to fetch
            part.rename(dest)
            return
        resp.raise_for_status()
        mode = "ab" if resp.status_code == 206 else "wb"  # 200: server ignored Range
        with part.open(mode) as handle:
            for chunk in resp.iter_bytes(1 << 20):
                handle.write(chunk)
    part.rename(dest)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(1 << 20):
            digest.update(chunk)
    return digest.hexdigest()


def download(
    c: Candidate, pick: Pick, hf_home: Path, client: httpx.Client | None = None
) -> list[Path]:
    """Download the picked GGUF files with HTTP Range resume.

    Files land under ``<hf_home>/drops/<gguf_repo>/<file>``; a ``<file>.sha256``
    sidecar records each file's SHA-256. Returns the local paths in pick order.
    """
    http = client or httpx.Client(timeout=httpx.Timeout(60, read=300))
    root = (Path(hf_home) / "drops" / c.gguf_repo).resolve()
    paths: list[Path] = []
    for name in pick.files:
        dest = (root / name).resolve()
        if not dest.is_relative_to(root):
            raise ValueError(f"file path escapes download root: {name}")
        dest.parent.mkdir(parents=True, exist_ok=True)
        if not dest.exists():
            _download_file(f"{HF_BASE}/{c.gguf_repo}/resolve/main/{name}", dest, http)
        Path(f"{dest}.sha256").write_text(f"{_sha256(dest)}  {dest.name}\n")
        paths.append(dest)
    return paths
