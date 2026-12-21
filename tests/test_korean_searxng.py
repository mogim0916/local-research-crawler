"""Exercise configured SearXNG HTTP requests without a running search service."""

import asyncio
from unittest.mock import AsyncMock

import httpx
import pytest

from local_crawler.discovery import WebDiscovery

URL = "http://127.0.0.1:8080"
KO = {"configured_language": "ko"}


@pytest.fixture
def sent(monkeypatch, request):
    calls = []
    client = httpx.AsyncClient

    async def respond(req):
        calls.append(dict(req.url.params))
        await asyncio.sleep(0)
        if req.url.params["q"] == "거절":
            return httpx.Response(429)
        return httpx.Response(200, json={"results": []})

    monkeypatch.setattr(
        httpx, "AsyncClient", lambda **kw: client(transport=httpx.MockTransport(respond), **kw)
    )
    monkeypatch.setattr(
        WebDiscovery, "_health_identity", lambda _, name: f"{request.node.nodeid}:{name}"
    )
    return calls


@pytest.mark.parametrize(
    "raw, queries, language, korean",
    [
        ("Orion", None, "ko-KR", True),
        ("Orion 문서", None, None, True),
        ("Orion 알려줘", ["Orion"], None, True),
        ("Orion", ["Orion 문서"], None, True),
        ("Orion", None, None, False),
        ("Orion 문서", None, "en", False),
        ('Orion "문서"', None, None, False),
        ("Orion site:한글.test", None, None, False),
    ],
)
async def test_full_language(sent, raw, queries, language, korean):
    search = WebDiscovery(None, profile="full", searxng_url=URL)
    result = await search.search(raw, queries=queries, language=language)
    expected = {"q": queries[0] if queries else raw, "categories": "general", "format": "json"}
    if korean:
        expected["language"] = "ko"
    assert sent == [expected]
    (attempt,) = result["attempts"]
    assert attempt["backend"] is None
    assert attempt.get("provider_metadata") == (KO if korean else None)


@pytest.mark.parametrize("policy", ["parallel", "fallback"])
async def test_lite_keeps_settings_separate(sent, policy):
    search = WebDiscovery(None, searxng_url=URL, discovery_policy=policy)
    search._search_ddgs = AsyncMock(return_value=[])
    result = await search.search("Orion", language="ko", category="government")
    (params,) = sent
    assert params["language"] == "ko" and "site:go.kr" in params["q"]
    attempts = {a["provider"]: a["provider_metadata"] for a in result["attempts"]}
    assert attempts["searxng"] == KO
    assert attempts["ddgs"]["configured_region"] == "kr-ko"
    assert "configured_language" not in attempts["ddgs"]


async def test_concurrent_and_variant_language(sent):
    search = WebDiscovery(None, profile="full", searxng_url=URL)
    first, second = await asyncio.gather(
        search.search("Orion", queries=["Orion 문서", "Orion"]),
        search.search("자료", language="ja"),
    )
    assert len(sent) == 3
    assert {p["q"]: p.get("language") for p in sent} == {
        "Orion 문서": "ko",
        "Orion": None,
        "자료": None,
    }
    assert [a.get("provider_metadata") for a in first["attempts"]] == [KO, None]
    assert "provider_metadata" not in second["attempts"][0]


async def test_rate_limit_preserves_configuration(sent):
    search = WebDiscovery(None, profile="full", searxng_url=URL)
    result = await search.search("거절")
    (attempt,) = result["attempts"]
    assert attempt["outcome"] == "ratelimited" and attempt["provider_metadata"] == KO
    assert len(sent) == 1 and sent[0]["language"] == "ko"
