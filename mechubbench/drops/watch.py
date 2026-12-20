"""Find newly released open-weight chat models that have a GGUF on the HF Hub."""

from __future__ import annotations

import re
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


def find_candidates(
    since: str, known_keys: set[str], http: httpx.Client
) -> list[Candidate]:
    """Return newest-first candidates since ``since``, one per family (largest)."""
    best: dict[tuple[str, str], tuple[float, Candidate]] = {}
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
            if any(
                word in repo_id.lower() for word in REJECT_WORDS
            ) or name.lower().endswith("-base"):
                continue
            parts = _split_name(name)
            if not parts or row_key(author, *parts) in known_keys:
                continue
            family, variant = parts
            size = _size_billions(variant)
            slot = (author, family.lower())
            if slot in best and best[slot][0] >= size:
                continue
            gguf_repo = _find_gguf_repo(author, name, http)
            if gguf_repo:
                best[slot] = (
                    size,
                    Candidate(author, family, variant, repo_id, gguf_repo, created),
                )
    return sorted(
        (cand for _, cand in best.values()), key=lambda cand: cand.created, reverse=True
    )
