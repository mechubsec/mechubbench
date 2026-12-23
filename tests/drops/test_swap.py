# ruff: noqa: E501  (sample_config keeps strix lines verbatim)
import hashlib
from pathlib import Path

import httpx
import pytest
import yaml

from mechubbench.drops.fit import Pick
from mechubbench.drops.swap import (
    add_entry,
    apply_config,
    download,
    llama_build,
    remove_entry,
    swap_id,
    unload_models,
)
from mechubbench.drops.watch import Candidate

SAMPLE = """\
# llama-swap on strix: one OpenAI-compatible endpoint (:8081) that loads one model at a time.
# llama.cpp models reuse Ollama's GGUF blobs; issd-* models run through InferSSD from /mnt/inferssd.
healthCheckTimeout: 1800   # InferSSD profiles the machine and indexes experts on first launch
logLevel: info
startPort: 10001

macros:
  "lcpp": >
    /usr/bin/llama-server --host 127.0.0.1 --port ${PORT}
    -ngl 999 -fa on --jinja --no-webui
  "lcpp-new": >
    /home/user/.unsloth/llama.cpp/llama-server --host 127.0.0.1 --port ${PORT}
    -ngl 999 -fa on --jinja --no-webui
  "blobs": "/mnt/inferssd/models/ollama/blobs"
  "issd": "/home/user/.local/bin/inferssd serve --host 127.0.0.1 --port ${PORT}"

models:
  # ---- llama.cpp (Vulkan, Radeon 8060S) ----

  "qwen4-35b":
    # packaged llama.cpp (b12359) lacks the qwen4 tokenizer; Studio bundles b12966
    cmd: ${lcpp-new} -c 262144 -m /home/user/.cache/huggingface/hub/models--unsloth--Qwen4-35B-A3B-GGUF/snapshots/abc/UD-Q8_K_XL/Qwen4-35B-A3B-UD-Q8_K_XL-00001-of-00002.gguf
    ttl: 900


  # ---- InferSSD (experts streamed from the 990 PRO) ----

  "issd-example":
    cmd: ${issd} --model /mnt/inferssd/example
    ttl: 900
"""


@pytest.fixture
def sample_config():
    return SAMPLE


def test_swap_id_lowercase():
    cand = Candidate("Qwen", "Qwen4", "35B-A3B", "Qwen/Qwen4-35B-A3B", "u/x-GGUF", "d")
    assert swap_id(cand) == "drop-qwen4-35b-a3b"


def test_add_then_remove_entry_round_trips(sample_config):
    added = add_entry(sample_config, "drop-x-7b", "/m/x.gguf", "${lcpp}")
    assert "# bench-drop:drop-x-7b:begin" in added and "qwen4-35b" in added
    models = yaml.safe_load(added)["models"]
    assert models["drop-x-7b"]["cmd"] == "${lcpp} -c 262144 -m /m/x.gguf"
    assert models["drop-x-7b"]["ttl"] == 900
    assert "issd-example" in models
    assert remove_entry(added, "drop-x-7b") == sample_config


def test_remove_never_touches_unmarked_entries(sample_config):
    assert remove_entry(sample_config, "qwen4-35b") == sample_config
    assert remove_entry(sample_config, "issd-example") == sample_config


def test_add_refuses_issd_and_bad_ids(sample_config):
    for bad in ("issd-x", "qwen4-35b", "drop-a b"):
        with pytest.raises(ValueError):
            add_entry(sample_config, bad, "/m/x.gguf", "${lcpp}")


def test_add_twice_refused(sample_config):
    added = add_entry(sample_config, "drop-x", "/m/x.gguf", "${lcpp}")
    with pytest.raises(ValueError):
        add_entry(added, "drop-x", "/m/x.gguf", "${lcpp}")


def test_apply_config_success_keeps_new_text(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text("old")
    restarts = []
    error = apply_config(
        path,
        "new",
        "drop-x",
        restart=lambda: restarts.append(1),
        list_models=lambda: ["drop-x"],
        timeout=1,
    )
    assert error is None and path.read_text() == "new"
    assert (tmp_path / "config.yaml.bak").read_text() == "old"
    assert len(restarts) == 1


def test_apply_config_restores_backup_when_restart_fails(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text("old")
    calls = []

    def failing_restart():
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("unit failed")

    error = apply_config(
        path,
        "new",
        "drop-x",
        restart=failing_restart,
        list_models=lambda: [],
        timeout=1,
    )
    assert "unit failed" in error
    assert path.read_text() == "old"
    assert len(calls) == 2  # restarted again on the restored config


def test_apply_config_restores_when_model_never_appears(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text("old")
    error = apply_config(
        path,
        "new",
        "drop-x",
        restart=lambda: None,
        list_models=lambda: ["other"],
        timeout=0.05,
        poll_interval=0.01,
    )
    assert "drop-x" in error and path.read_text() == "old"


def test_llama_build_parses_version():
    def run(cmd):
        assert cmd == ["/bin/llama-server", "--version"]
        return "version: 1.1.1-dev (build 12977, commit 1579b02545)\n"

    assert llama_build("/bin/llama-server", run=run) == "12977"


def test_llama_build_unparseable():
    with pytest.raises(ValueError):
        llama_build("x", run=lambda cmd: "nothing")


def test_download_resumes_and_records_sha(tmp_path):
    body = b"0123456789" * 10
    seen_ranges = []

    def handler(request):
        assert request.url.path == "/u/x-GGUF/resolve/main/Q8_0/m-00001-of-00002.gguf"
        rng = request.headers.get("range")
        seen_ranges.append(rng)
        if rng:
            start = int(rng.split("=")[1].rstrip("-"))
            return httpx.Response(206, content=body[start:])
        return httpx.Response(200, content=body)

    part = tmp_path / "drops/u/x-GGUF/Q8_0/m-00001-of-00002.gguf.part"
    part.parent.mkdir(parents=True)
    part.write_bytes(body[:30])
    cand = Candidate("Q", "F", "7B", "Q/F-7B", "u/x-GGUF", "d")
    pick = Pick("Q8_0", ["Q8_0/m-00001-of-00002.gguf"], len(body))
    client = httpx.Client(transport=httpx.MockTransport(handler))
    paths = download(cand, pick, tmp_path, client=client)
    assert seen_ranges == ["bytes=30-"]
    assert paths[0].read_bytes() == body
    sidecar = Path(f"{paths[0]}.sha256")
    assert sidecar.read_text().split()[0] == hashlib.sha256(body).hexdigest()
    assert not part.exists()


def test_download_rejects_path_escape(tmp_path):
    cand = Candidate("Q", "F", "7B", "Q/F-7B", "u/x-GGUF", "d")
    with pytest.raises(ValueError):
        download(
            cand, Pick("Q8_0", ["../evil.gguf"], 1), tmp_path, client=httpx.Client()
        )


def test_apply_config_removal_rolls_back_when_server_unreachable(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text("old")
    restarts = []
    error = apply_config(
        path,
        "new",
        "drop-x",
        restart=lambda: restarts.append(1),
        list_models=lambda: None,
        timeout=0.05,
        poll_interval=0.01,
        expect_present=False,
    )
    assert error is not None and path.read_text() == "old"
    assert len(restarts) == 2


def test_apply_config_writes_atomically_in_the_same_dir(tmp_path, monkeypatch):
    import mechubbench.drops.swap as swap_module

    path = tmp_path / "config.yaml"
    path.write_text("old")
    path.chmod(0o600)
    replaced = []
    real_replace = swap_module.os.replace

    def recording_replace(src, dst):
        replaced.append((Path(src), Path(dst), Path(src).read_text()))
        real_replace(src, dst)

    monkeypatch.setattr(swap_module.os, "replace", recording_replace)
    error = apply_config(path, "new", "drop-x", restart=lambda: None,
                         list_models=lambda: ["drop-x"], timeout=1)  # fmt: skip
    assert error is None and path.read_text() == "new"
    [(src, dst, text)] = replaced
    assert dst == path.resolve() and src.parent == path.resolve().parent and text == "new"
    assert (path.stat().st_mode & 0o777) == 0o600
    assert (tmp_path / "config.yaml.bak").read_text() == "old"
    names = sorted(p.name for p in tmp_path.iterdir())
    assert names == ["config.yaml", "config.yaml.bak"]


class _UnloadHttp:
    """Records GETs; ``/running`` answers with the given models."""

    def __init__(self, running):
        self.urls = []
        self.running = running

    def get(self, url, timeout):
        self.urls.append(url)
        payload = {"running": [{"model": name} for name in self.running]}
        return httpx.Response(200, json=payload, request=httpx.Request("GET", url))


def test_unload_models_checks_nothing_is_running():
    http = _UnloadHttp([])
    unload_models("http://strix:8081/", http=http)
    assert http.urls == ["http://strix:8081/unload", "http://strix:8081/running"]


def test_unload_models_raises_when_a_model_stays_loaded():
    with pytest.raises(RuntimeError, match="drop-glm"):
        unload_models("http://strix:8081", http=_UnloadHttp(["drop-glm"]))
