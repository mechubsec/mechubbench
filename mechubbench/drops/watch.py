"""Find newly released open-weight chat models that have a GGUF on the HF Hub."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass

import httpx

from mechubbench.drops.ledger import row_key

LAB_ALLOWLIST = [
    "Qwen",
    "deepseek-ai",
    "mistralai",
    "google",
    "meta-llama",
    "openai",
    "zai-org",
    "moonshotai",
]
NON_CHAT_WORDS = ("embed", "rerank")
REJECT_WORDS = ("abliterat", "uncensor", "heretic", "merge", "distill", "finetune")
HF_BASE = "https://huggingface.co"

# e.g. 35B-A3B, 120b, 27B; preceded by a separator, followed by a separator or end.
_VARIANT = re.compile(
    r"-(\d+(?:\.\d+)?[BM](?:-A\d+(?:\.\d+)?[BM])?)(?=-|$)", re.IGNORECASE
)


@dataclass
class Candidate:
    """A new release with a usable GGUF repo."""

    lab: str
    family: str
    variant: str
    source_repo: str
    gguf_repo: str
    created: str


def _split_name(name: str) -> tuple[str, str] | None:
    """Split ``Qwen4-35B-A3B`` into (family, variant); None if no size token."""
    match = _VARIANT.search(name)
    if not match or match.start() == 0:
        return None
    return name[: match.start()], match.group(1)


def _size_billions(variant: str) -> float:
    number = float(re.match(r"\d+(?:\.\d+)?", variant).group())
    return number / 1000 if variant.upper().split("-")[0].endswith("M") else number


def _has_gguf(repo: str, http: httpx.Client) -> bool:
    response = http.get(
        f"{HF_BASE}/api/models/{repo}/tree/main", params={"recursive": 1}
    )
    if response.status_code == 404:
        return False
    response.raise_for_status()
    return any(
        entry.get("path", "").lower().endswith(".gguf") for entry in response.json()
    )


def _find_gguf_repo(author: str, name: str, http: httpx.Client) -> str | None:
    for owner in ("ggml-org", author, "unsloth"):
        repo = f"{owner}/{name}-GGUF"
        if _has_gguf(repo, http):
            return repo
    return None


def _releases(
    since: str, known_keys: set[str], http: httpx.Client
) -> dict[tuple[str, str], list[tuple[float, str, str, str, str]]]:
    """Group eligible new releases by (lab, family); tuples sort by size."""
    known_families = {key.rpartition("/")[0] for key in known_keys}
    families: dict[tuple[str, str], list[tuple[float, str, str, str, str]]] = {}
    for author in LAB_ALLOWLIST:
        response = http.get(
            f"{HF_BASE}/api/models",
            params={
                "author": author,
                "sort": "createdAt",
                "direction": -1,
                "limit": 50,
            },
        )
        response.raise_for_status()
        for model in response.json():
            repo_id, created = model["id"], model.get("createdAt", "")
            owner, _, name = repo_id.partition("/")
            if owner != author or created < since:
                continue
            lowered = repo_id.lower()
            if any(word in lowered for word in REJECT_WORDS + NON_CHAT_WORDS):
                continue
            if lowered.endswith("-base"):
                continue
            parts = _split_name(name)
            if not parts:
                continue
            family, variant = parts
            # One release = one row: any known variant retires the whole family.
            if row_key(author, family, "").rpartition("/")[0] in known_families:
                continue
            entry = (_size_billions(variant), variant, repo_id, name, created)
            families.setdefault((author, family), []).append(entry)
    return families


def find_candidates(
    since: str,
    known_keys: set[str],
    http: httpx.Client,
    fits: Callable[[Candidate], bool] | None = None,
) -> list[Candidate]:
    """Return newest-first candidates since ``since``, one per family.

    A family with any variant already in ``known_keys`` is skipped. Per family
    the largest variant with a GGUF is returned; when ``fits`` is given, the
    largest variant with a GGUF for which ``fits(candidate)`` is true.
    """
    chosen: list[Candidate] = []
    for (author, family), entries in _releases(since, known_keys, http).items():
        for _, variant, repo_id, name, created in sorted(entries, reverse=True):
            gguf_repo = _find_gguf_repo(author, name, http)
            if not gguf_repo:
                continue
            candidate = Candidate(author, family, variant, repo_id, gguf_repo, created)
            if fits is None or fits(candidate):
                chosen.append(candidate)
                break
    return sorted(chosen, key=lambda cand: cand.created, reverse=True)
