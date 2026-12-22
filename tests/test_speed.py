import httpx

from mechubbench.speed import speed_probe


def test_speed_probe_reads_timings():
    bodies = []
    timings = iter(
        [
            {
                "prompt_n": 4000,
                "prompt_per_second": 1.0,
                "predicted_n": 256,
                "predicted_per_second": 1.0,
            },
            {
                "prompt_n": 4100,
                "prompt_per_second": 900.46,
                "predicted_n": 256,
                "predicted_per_second": 40.2381,
            },
        ]
    )

    def handler(request):
        bodies.append(request.read())
        return httpx.Response(200, json={"timings": next(timings)})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    result = speed_probe("http://x:8081", "drop-x", client=client)
    assert result == {
        "prompt_tps": 900.5,
        "gen_tps": 40.2,
        "prompt_n": 4100,
        "gen_n": 256,
    }
    assert len(bodies) == 2
    assert b'"max_tokens":256' in bodies[0].replace(
        b" ", b""
    ) and b'"temperature":0' in bodies[0].replace(b" ", b"")


def test_speed_probe_missing_timings_raises():
    import pytest

    client = httpx.Client(
        transport=httpx.MockTransport(lambda r: httpx.Response(200, json={}))
    )
    with pytest.raises(ValueError):
        speed_probe("http://x", "m", client=client)


def test_speed_probe_disables_prompt_cache():
    import json

    bodies = []

    def handler(request):
        bodies.append(json.loads(request.read()))
        return httpx.Response(
            200,
            json={
                "timings": {
                    "prompt_n": 1,
                    "prompt_per_second": 1,
                    "predicted_n": 1,
                    "predicted_per_second": 1,
                }
            },
        )

    speed_probe(
        "http://x", "m", client=httpx.Client(transport=httpx.MockTransport(handler))
    )
    assert len(bodies) == 2 and all(b["cache_prompt"] is False for b in bodies)


def test_speed_probe_missing_any_key_raises():
    import pytest

    timings = {"prompt_per_second": 1, "predicted_per_second": 1}
    client = httpx.Client(
        transport=httpx.MockTransport(
            lambda r: httpx.Response(200, json={"timings": timings})
        )
    )
    with pytest.raises(ValueError):
        speed_probe("http://x", "m", client=client)
