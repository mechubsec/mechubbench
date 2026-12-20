"""Prompt/generation speed probe against a llama-swap endpoint."""

from __future__ import annotations

from pathlib import Path

import httpx

PROMPT_PATH = Path(__file__).with_name("speed_prompt.txt")


def speed_probe(
    base_url: str, model: str, client: httpx.Client | None = None
) -> dict[str, float]:
    """Run the fixed ~4K-token prompt twice; return the second run's timings.

    The first run loads the model and warms caches, so it is discarded.
    Returns ``prompt_tps``, ``gen_tps``, ``prompt_n`` and ``gen_n``.
    """
    http = client or httpx.Client(timeout=1800)
    payload = {
        "model": model,
        "messages": [{"role": "user", "content": PROMPT_PATH.read_text()}],
        "max_tokens": 256,
        "temperature": 0,
        "stream": False,
        "cache_prompt": False,  # else run 2 reuses run 1's KV cache
    }
    timings: dict = {}
    for _ in range(2):
        response = http.post(
            f"{base_url.rstrip('/')}/v1/chat/completions", json=payload
        )
        response.raise_for_status()
        timings = response.json().get("timings") or {}
    required = ("prompt_n", "prompt_per_second", "predicted_n", "predicted_per_second")
    missing = [key for key in required if key not in timings]
    if missing:
        raise ValueError(f"llama-server timings missing {missing}")
    return {
        "prompt_tps": timings["prompt_per_second"],
        "gen_tps": timings["predicted_per_second"],
        "prompt_n": timings["prompt_n"],
        "gen_n": timings["predicted_n"],
    }
