import json
from pathlib import Path

import httpx
import pytest

from mechubbench.drops.watch import find_candidates

FIXTURES = Path(__file__).parent.parent / "fixtures" / "drops"


@pytest.fixture
def hf():
    models = json.loads((FIXTURES / "hf_models.json").read_text())
    trees = json.loads((FIXTURES / "hf_trees.json").read_text())

    def handler(request):
        path = request.url.path
        if path == "/api/models":
            return httpx.Response(
                200, json=models.get(request.url.params["author"], [])
            )
        repo = path.removeprefix("/api/models/").removesuffix("/tree/main")
        tree = trees.get(repo)
        if tree is None:
            return httpx.Response(404, json={"error": "Repository not found"})
        return httpx.Response(200, json=tree)

    return httpx.Client(
        transport=httpx.MockTransport(handler), base_url="https://huggingface.co"
    )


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
