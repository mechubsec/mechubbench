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
    "meta-models",  # Muse Glimmer
    "openai",
    "zai-org",
    "moonshotai",
    "ornith-ai",  # Ornith: own training on Qwen3.5 (user call 2026-12-25)
]
NON_CHAT_WORDS = ("embed", "rerank", "vision", "image", "diffusion")
# Short modality tokens only count as whole name parts (Qwen4-VL-32B, *-TTS, *-OCR).
_NON_CHAT_TOKEN = re.compile(r"(?<![a-z0-9])(vl|tts|asr|ocr)(?![a-z0-9])")
DEFAULT_VARIANT = "default"  # a release whose name has no size token
# Models this small never did well (user call 2026-12-23); MoE counts total size.
MIN_BILLIONS = 9
# medgemma: a medical fine-tune, not a major general drop (user call 2026-12-20).
REJECT_WORDS = (
    "abliterat", "uncensor", "heretic", "merge", "distill", "finetune", "medgemma",
)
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


def _split_name(name: str) -> tuple[str, str]:
    """Split ``Qwen4-35B-A3B`` into (family, variant).

    A name without a size token (``GLM-4.7-Flash``) is its own family with
    variant ``default``; whether it fits is decided by ``pick_quant``.
    """
    match = _VARIANT.search(name)
    if not match or match.start() == 0:
        return name, DEFAULT_VARIANT
    return name[: match.start()], match.group(1)


def _size_billions(variant: str) -> float:
    if variant == DEFAULT_VARIANT:
        return 0.0
    number = float(re.match(r"\d+(?:\.\d+)?", variant).group())
    return number / 1000 if variant.upper().split("-")[0].endswith("M") else number


def _has_gguf(repo: str, http: httpx.Client) -> bool:
    response = http.get(
        f"{HF_BASE}/api/models/{repo}/tree/main", params={"recursive": 1}
    )
    # Unauthenticated HF answers 401 for a repo that does not exist; 403 = gated.
    if response.status_code in (401, 403, 404):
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


def _author_models(author: str, http: httpx.Client) -> list[dict]:
    """The author's 50 newest models; raises on any HTTP or JSON failure."""
    response = http.get(
        f"{HF_BASE}/api/models",
        params={"author": author, "sort": "createdAt", "direction": -1, "limit": 50},
    )
    response.raise_for_status()
    return response.json()


def _releases(
    since: str, known_keys: set[str], http: httpx.Client, problems: list[str],
    only: str | None = None,
) -> dict[tuple[str, str], list[tuple[float, str, str, str, str]]]:
    """Group eligible new releases by (lab, family); tuples sort by size.

    An author whose listing fails is skipped and recorded in ``problems``.
    ``only`` keeps just that source repo.
    """
    known_families = {key.rpartition("/")[0] for key in known_keys}
    families: dict[tuple[str, str], list[tuple[float, str, str, str, str]]] = {}
    for author in LAB_ALLOWLIST:
        try:
            models = _author_models(author, http)
        except (httpx.HTTPError, ValueError) as exc:
            problems.append(f"release watch: skipped {author}: {exc}")
            continue
        for model in models:
            repo_id, created = model["id"], model.get("createdAt", "")
            owner, _, name = repo_id.partition("/")
            if owner != author or created < since:
                continue
            if only and repo_id != only:
                continue
            lowered = repo_id.lower()
            if any(word in lowered for word in REJECT_WORDS + NON_CHAT_WORDS):
                continue
            if _NON_CHAT_TOKEN.search(lowered) or lowered.endswith("-base"):
                continue
            family, variant = _split_name(name)
            # One release = one row: any known variant retires the whole family.
            if row_key(author, family, "").rpartition("/")[0] in known_families:
                continue
            size = _size_billions(variant)
            if 0 < size < MIN_BILLIONS:  # no size in the name (0) is kept
                continue
            entry = (size, variant, repo_id, name, created)
            families.setdefault((author, family), []).append(entry)
    return families


def find_candidates(
    since: str,
    known_keys: set[str],
    http: httpx.Client,
    fits: Callable[[Candidate], bool] | None = None,
    problems: list[str] | None = None,
    only: str | None = None,
) -> list[Candidate]:
    """Return newest-first candidates since ``since``, one per family.

    A family with any variant already in ``known_keys`` is skipped. Per family
    the largest variant with a GGUF is returned; when ``fits`` is given, the
    largest variant with a GGUF for which ``fits(candidate)`` is true. An
    author whose Hub requests fail (other than a missing or gated repo) is
    skipped and recorded in ``problems``; the other authors still count.
    """
    problems = [] if problems is None else problems
    failed: set[str] = set()
    chosen: list[Candidate] = []
    for (author, family), entries in _releases(since, known_keys, http,
                                               problems, only).items():  # fmt: skip
        if author in failed:
            continue
        for _, variant, repo_id, name, created in sorted(entries, reverse=True):
            try:
                gguf_repo = _find_gguf_repo(author, name, http)
            except (httpx.HTTPError, ValueError) as exc:
                problems.append(f"release watch: skipped {author}: {exc}")
                failed.add(author)
                break
            if not gguf_repo:
                continue
            candidate = Candidate(author, family, variant, repo_id, gguf_repo, created)
            if fits is None or fits(candidate):
                chosen.append(candidate)
                break
    kept = [cand for cand in chosen if cand.lab not in failed]
    return sorted(kept, key=lambda cand: cand.created, reverse=True)
