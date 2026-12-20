import json
from pathlib import Path

import httpx
import pytest

from mechubbench.drops.watch import _has_gguf, find_candidates

FIXTURES = Path(__file__).parent.parent / "fixtures" / "drops"


def make_hf(miss_status=404, fail_authors=(), fail_repos=(), extra_models=None,
            extra_trees=None):  # fmt: skip
    """Fake HF Hub. ``miss_status`` answers unknown repos: live, unauthenticated
    HF answers 401 "Invalid username or password." for a repo that does not
    exist (verified 2026-12-20 on ggml-org/NoSuchModel-XYZ-GGUF)."""
    models = json.loads((FIXTURES / "hf_models.json").read_text())
    trees = json.loads((FIXTURES / "hf_trees.json").read_text())
    for author, extra in (extra_models or {}).items():
        models[author] = models.get(author, []) + extra
    trees.update(extra_trees or {})

    def handler(request):
        path = request.url.path
        if path == "/api/models":
            author = request.url.params["author"]
            if author in fail_authors:
                return httpx.Response(503, text="upstream unavailable")
            return httpx.Response(200, json=models.get(author, []))
        repo = path.removeprefix("/api/models/").removesuffix("/tree/main")
        if repo in fail_repos:
            return httpx.Response(500, text="internal error")
        tree = trees.get(repo)
        if tree is None:
            error = {"error": "Invalid username or password."}
            return httpx.Response(miss_status, json=error)
        return httpx.Response(200, json=tree)

    return httpx.Client(
        transport=httpx.MockTransport(handler), base_url="https://huggingface.co"
    )


@pytest.fixture
def hf():
    return make_hf()


def _by_family(candidates):
    return {candidate.family: candidate for candidate in candidates}


def test_skips_derivatives_and_unknown_authors(hf):
    candidates = find_candidates("2026-12-01", set(), hf)
    assert all("abliterat" not in c.source_repo.lower() for c in candidates)
    assert all(not c.source_repo.startswith("x/") for c in candidates)


def test_rejects_listed_words_base_and_non_chat_with_gguf_present(hf):
    families = _by_family(find_candidates("2026-12-01", set(), hf))
    for family in ("Zeta", "Omega", "Qwen4-Embedding", "Qwen4-Reranker"):
        assert family not in families


def test_skips_base_only_or_no_gguf(hf):
    candidates = find_candidates("2026-12-01", set(), hf)
    families = _by_family(candidates)
    assert "gpt-oss" not in families  # no GGUF repo anywhere
    assert all(not c.source_repo.endswith("-Base") for c in candidates)
    assert "Qwen4-Embedding" not in families  # non-chat, even with a GGUF


def test_prefers_ggml_org_then_lab_then_unsloth(hf):
    families = _by_family(find_candidates("2026-12-01", set(), hf))
    assert families["Qwen4"].gguf_repo == "ggml-org/Qwen4-35B-A3B-GGUF"
    assert families["gemma-5"].gguf_repo == "google/gemma-5-27b-it-GGUF"
    assert (
        families["Mistral-Next"].gguf_repo
        == "mistralai/Mistral-Next-123B-Instruct-GGUF"
    )


def test_one_per_family_largest_variant_newest_first(hf):
    candidates = find_candidates("2026-12-01", set(), hf)
    assert [c.family for c in candidates] == ["gemma-5", "Mistral-Next", "Qwen4", "Big"]
    assert _by_family(candidates)["Qwen4"].variant == "35B-A3B"


def test_since_filters_old_releases(hf):
    assert find_candidates("2026-12-30", set(), hf) == []


def test_known_key_not_returned(hf):
    known = {"qwen/qwen4/35b-a3b"}
    families = _by_family(find_candidates("2026-12-01", known, hf))
    assert "Qwen4" not in families  # any known variant retires the family


def test_largest_variant_default_and_fits_fallback(hf):
    assert _by_family(find_candidates("2026-12-01", set(), hf))["Big"].variant == "400B"
    small_only = lambda cand: cand.variant != "400B"  # noqa: E731
    picked = _by_family(find_candidates("2026-12-01", set(), hf, fits=small_only))
    assert picked["Big"].variant == "30B"


@pytest.mark.parametrize("status", [401, 403])
def test_unauthenticated_missing_or_gated_repo_means_no_gguf(status):
    expected = _by_family(find_candidates("2026-12-01", set(), make_hf()))
    found = _by_family(find_candidates("2026-12-01", set(), make_hf(status)))
    assert {k: v.gguf_repo for k, v in found.items()} == {
        k: v.gguf_repo for k, v in expected.items()
    }
    assert found["Qwen4"].gguf_repo == "ggml-org/Qwen4-35B-A3B-GGUF"


def test_has_gguf_still_raises_on_server_error():
    with pytest.raises(httpx.HTTPStatusError):
        _has_gguf("ggml-org/Qwen4-35B-A3B-GGUF",
                  make_hf(fail_repos={"ggml-org/Qwen4-35B-A3B-GGUF"}))  # fmt: skip


def test_failing_author_is_skipped_and_recorded_not_fatal():
    problems = []
    hf = make_hf(401, fail_authors={"google"},
                 fail_repos={"ggml-org/Mistral-Next-123B-Instruct-GGUF"})  # fmt: skip
    families = _by_family(find_candidates("2026-12-01", set(), hf, problems=problems))
    assert "gemma-5" not in families and "Mistral-Next" not in families
    assert families["Qwen4"].gguf_repo == "ggml-org/Qwen4-35B-A3B-GGUF"
    assert len(problems) == 2
    assert any("google" in p for p in problems)
    assert any("mistralai" in p for p in problems)
