"""Offline search opt-in, wire shapes and scheduler integration."""

import asyncio
import json
import time
from contextlib import aclosing
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from local_crawler import config, provider_health
from local_crawler.config import Settings
from local_crawler.discovery import WebDiscovery
from local_crawler.network import USER_AGENT, SafeFetcher
from local_crawler.provider_health import ProviderResult
from local_crawler.search_providers import keyed_providers

KEYS = dict(naver_client_id="Naver-Test-ID", naver_client_secret="Naver-Secret+Test/=",
            kakao_rest_api_key="Mock-Kakao-Key", brave_search_api_key="Mock-Brave-Key")
IP = "93.184.216.34"
ROOT = "https://자료.example.org/"


@pytest.fixture(autouse=True)
def isolate(monkeypatch):
    monkeypatch.setattr(provider_health, "_STATES", {})


async def resolve(host, port):
    assert port == 443
    return [IP]


def test_keys_are_opt_in_and_hidden(monkeypatch):
    env = {"NAVER_CLIENT_ID": "ignored", "BRAVE_SEARCH_API_KEY": "ignored"}
    monkeypatch.setattr(config, "load_dotenv", lambda *args, **kwargs: None)
    monkeypatch.setattr(config.os, "getenv", env.get)
    assert keyed_providers(Settings.from_env(), None) == {}
    for name in ("naver_client_id", "naver_client_secret"):
        assert not keyed_providers(Settings(**{name: KEYS[name]}), None)
    env.update({"CRAWLER_" + name.upper(): value for name, value in KEYS.items()})
    settings = Settings.from_env()
    providers = keyed_providers(settings, None)
    assert list(providers) == ["naver", "kakao", "brave"]
    for name, value in KEYS.items():
        assert getattr(settings, name) == value
        assert value not in repr((settings, providers))


@pytest.mark.parametrize("name", KEYS)
@pytest.mark.parametrize("bad", ["mock\r\nHeader:value", " mock", "mock\t", "모의키", "x" * 1025, 1, None])
def test_bad_key_does_not_reach_headers_or_errors(name, bad):
    with pytest.raises(ValueError, match="CRAWLER_" + name.upper()) as error:
        Settings(**{name: bad})
    assert "mock" not in str(error.value)
    assert len(str(error.value)) < 120


@pytest.mark.parametrize("name", ["naver_client_secret", "brave_search_api_key", "openai_api_key", "llm_api_key"])
def test_no_cross_service_key_reuse(name):
    with pytest.raises(ValueError, match="재사용") as error:
        Settings(kakao_rest_api_key=KEYS["kakao_rest_api_key"], **{name: KEYS["kakao_rest_api_key"]})
    assert KEYS["kakao_rest_api_key"] not in str(error.value)


async def test_parallel_exact_credentials_round_robin_domain_filter_and_dedup():
    calls = []
    query = "고래와 海洋 + &user=1"
    naver, kakao, brave = "openapi.naver.com", "dapi.kakao.com", "api.search.brave.com"
    credentials = {
        naver: {"x-naver-client-id": KEYS["naver_client_id"], "x-naver-client-secret": KEYS["naver_client_secret"]},
        kakao: {"authorization": "KakaoAK " + KEYS["kakao_rest_api_key"]},
        brave: {"x-subscription-token": KEYS["brave_search_api_key"]},
    }
    shapes = {
        naver: ("/v1/search/webkr.json", "query", "display"),
        kakao: ("/v2/search/web", "query", "size"),
        brave: ("/res/v1/web/search", "q", "count"),
    }
    more = {brave: {"text_decorations": "false", "search_lang": "ko", "country": "KR"}}

    def respond(request):
        calls.append(request)
        host = request.headers["host"]
        if host == naver:
            return httpx.Response(200, json={"items": [
                {"link": ROOT + "a?utm_medium=test", "title": "<b>연구</b> 기록", "description": "바다 &amp; 해류"},
                {"link": ROOT + "a", "title": "중복"},
                {"link": "https://example.org.evil.test/", "title": "범위 밖"},
                {"link": ROOT + "d", "title": "일지"},
            ]})
        if host == kakao:
            return httpx.Response(200, json={"documents": [
                {"url": ROOT + "b", "title": "관찰", "contents": "物語", "datetime": "2026-09-19T04:30:00+09:00"},
                {"url": ROOT + "e", "title": "두 번째"},
            ]})
        return httpx.Response(200, json={"web": {"results": [
            {"url": ROOT + "c", "title": "第三", "description": "관측"},
            {"url": ROOT + "b", "title": "이미 있음"},
        ]}})

    async with SafeFetcher(interval=0, resolver=resolve, transport=httpx.MockTransport(respond)) as fetcher:
        providers = keyed_providers(Settings(**KEYS), fetcher)
        discovery = WebDiscovery(fetcher, ddgs_search="off", discovery_policy="parallel",
                                 keyed_providers=dict(reversed(providers.items())))
        async with aclosing(discovery):
            result = await discovery.search(query, domains=["example.org"], language="ko", context="private scope")
        assert not fetcher._closed
        assert all(provider.closed for provider in providers.values())
    assert result["provider_chain"] == ["naver", "kakao", "brave"]
    assert len(calls) == 3
    assert {request.headers["host"] for request in calls} == set(shapes)
    for request in calls:
        host = request.headers["host"]
        assert request.method == "GET" and request.url.scheme == "https" and request.url.host == IP
        assert request.extensions["sni_hostname"] == host and request.headers["user-agent"] == USER_AGENT
        assert "cookie" not in request.headers and request.headers["accept-encoding"] == "identity"
        assert all(key not in str(request.url) for key in KEYS.values())
        actual = {k: v for k, v in request.headers.items()
                  if k not in {"host", "user-agent", "accept", "accept-encoding"}}
        path, text, count = shapes[host]
        assert actual == credentials[host] and request.url.path == path
        assert dict(request.url.params) == {text: query + " site:example.org", count: "20", **more.get(host, {})}
    assert "private scope" not in str(result)
    assert "호출 한도와 요금" in str(result["warnings"])
    assert all(a["request_dispatched"] and a["estimated_cost_usd"] is None for a in result["attempts"])
    assert result["status"] == "ok" and result["completeness"] == "complete"
    assert [row["url"].split("/")[-1] for row in result["results"]] == list("abcde")
    assert [row["provider_local_rank"] for row in result["results"]] == [1, 1, 1, 4, 2]
    assert result["results"][0]["title"] == "연구 기록"
    assert result["results"][0]["snippet"] == "바다 & 해류"
    assert result["results"][1]["published_at"] == "2026-09-19T04:30:00+09:00"
    assert all(row["metadata_only"] and not row["content_read"] for row in result["results"])
    assert all(key not in json.dumps(result) for key in KEYS.values())


@pytest.mark.parametrize("query,language,market", [
    ("고래 관측", None, {"search_lang": "ko", "country": "KR"}), ("whales", None, {}),
    ("whales", "en-GB", {"search_lang": "en", "country": "GB"}), ("鯨", "ja", {"search_lang": "ja", "country": "ALL"}),
    ("鯨魚", "zh-TW", {"search_lang": "zh-hant", "country": "TW"}), ("walfisch", "de-LI", {"search_lang": "de", "country": "ALL"}),
    ("mwari", "sw", {"country": "ALL"}),
])
async def test_brave_is_asked_in_the_market_of_the_question(query, language, market):
    asked = []

    def respond(request):
        asked.append(dict(request.url.params))
        return httpx.Response(200, json={"web": {"results": []}})

    async with SafeFetcher(interval=0, resolver=resolve, transport=httpx.MockTransport(respond)) as fetcher:
        settings = Settings(brave_search_api_key=KEYS["brave_search_api_key"])
        engine = WebDiscovery(fetcher, ddgs_search="off", keyed_providers=keyed_providers(settings, fetcher))
        async with aclosing(engine):
            await engine.search(query, language=language)
    assert asked == [{"q": query, "count": "20", "text_decorations": "false", **market}]


async def test_rate_limit_opens_circuit_and_three_results_stop_fallback():
    calls = []

    def respond(request):
        calls.append(request.headers["host"])
        if calls[-1] == "openapi.naver.com":
            return httpx.Response(429, headers={"Retry-After": "999999"}, json={"error": KEYS})
        return httpx.Response(200, json={"documents": [{"title": "자료", "url": ROOT + x} for x in "abc"]})

    async with SafeFetcher(interval=0, resolver=resolve, transport=httpx.MockTransport(respond)) as fetcher:
        engine = WebDiscovery(fetcher, keyed_providers=keyed_providers(Settings(**KEYS), fetcher))
        engine._search_ddgs = AsyncMock(return_value=[])
        async with aclosing(engine):
            first = await engine.search("관측")
            second = await engine.search("수집")
    assert first["fallback_used"] and first["provider_chain"] == ["ddgs", "naver", "kakao"]
    assert first["completeness"] == "partial" and first["source_engine"] == "kakao"
    limited = first["attempts"][1]
    assert limited["outcome"] == "ratelimited" and limited["retry_after_s"] == 300
    assert "호출 한도" in str(first["warnings"])
    assert second["attempts"][1]["outcome"] == "skipped_open_circuit"
    assert calls == ["openapi.naver.com", "dapi.kakao.com", "dapi.kakao.com"]


@pytest.mark.parametrize("policy", ["fallback", "parallel"])
async def test_per_call_model_exclusion_including_variant_and_concurrent_fallback(policy):
    entered, release = asyncio.Event(), asyncio.Event()

    async def search(query, *args, **kwargs):
        if query == "model allowed":
            entered.set()
            await release.wait()
        return ProviderResult(outcome="empty", metadata={"request_dispatched": True})

    model = SimpleNamespace(name="openai_web_search", search=AsyncMock(side_effect=search), aclose=AsyncMock())
    keyed = SimpleNamespace(name="brave", search=AsyncMock(side_effect=search), aclose=AsyncMock())
    engine = WebDiscovery(None, profile="full", searxng_url="https://example.org", openai_provider=model,
                          keyed_providers={"brave": keyed}, discovery_policy=policy)
    engine._search_searxng = AsyncMock(return_value=[])
    async with asyncio.timeout(4), aclosing(engine):
        pending = asyncio.create_task(engine.search("model allowed"))
        await entered.wait()
        try:
            result = await engine.search("자료", queries=["첫 질문", "재검색"], allow_model=False)
        finally:
            release.set()
        other = await pending
        after = await engine.search("new call")
    assert result["provider_chain"] == ["searxng", "brave"]
    assert [a["query_role"] for a in result["attempts"]] == ["primary"] * 2 + ["variant"] * 2
    assert other["provider_chain"] == after["provider_chain"] == ["searxng", "brave", "openai_web_search"]
    assert [call.args[0] for call in model.search.await_args_list] == ["model allowed", "new call"]
    model.aclose.assert_awaited_once()
    keyed.aclose.assert_awaited_once()


async def test_unconfigured_no_model_cannot_reenter_by_alias_or_invalid_flag():
    model = SimpleNamespace(name="openai_web_search", search=AsyncMock(), aclose=AsyncMock())
    for name in ("openai_web_search", "other_model", "naver"):
        with pytest.raises(ValueError):
            WebDiscovery(None, keyed_providers={name: model})
    engine = WebDiscovery(None, openai_provider=model, ddgs_search="off")
    async with aclosing(engine):
        result = await engine.search("topic", allow_model=False)
        assert result["attempts"] == [] and result["status"] == "error"
        with pytest.raises(ValueError):
            await engine.search("topic", allow_model="false")
    model.search.assert_not_awaited()


async def test_no_credential_in_any_route_or_receipt():
    settings = Settings(**KEYS, openai_api_key="Existing-Model-Key")
    engine = WebDiscovery(None, keyed_providers=keyed_providers(settings, None))
    engine._search_ddgs = AsyncMock(return_value=[])
    async with aclosing(engine):
        for options in (dict(query=settings.openai_api_key), dict(query=KEYS["kakao_rest_api_key"]),
                        dict(query="x", context=KEYS["naver_client_id"]),
                        dict(query="x", queries=["a", "Mock%2DBrave%2DKey"]),
                        dict(query="x", domains=["Mock-Kakao-Key.example.org"])):
            with pytest.raises(ValueError, match="인증값") as error:
                await engine.search(**options)
            assert all(key not in str(error.value) for key in KEYS.values())
    engine._search_ddgs.assert_not_awaited()


@pytest.mark.parametrize("field", ["crawler_contact", "searxng_url"])
def test_key_cannot_be_disclosed_via_contact_or_fallback_address(field):
    key = KEYS["kakao_rest_api_key"]
    with pytest.raises(ValueError, match="인증값") as error:
        Settings(**KEYS, **{field: "https://example.org/" + key})
    assert key not in str(error.value)


async def test_independently_supplied_fetcher_or_fallback_cannot_disclose_a_key():
    address = "https://example.org/" + KEYS["kakao_rest_api_key"]
    settings = Settings(**KEYS)
    async with SafeFetcher(contact=address, resolver=resolve, transport=httpx.MockTransport(AsyncMock())) as fetcher:
        with pytest.raises(ValueError, match="인증값"):
            keyed_providers(settings, fetcher)
    with pytest.raises(ValueError, match="인증값"):
        WebDiscovery(None, searxng_url=address, keyed_providers=keyed_providers(settings, None))


@pytest.mark.parametrize("query,limit,deadline", [
    ("", 1, 1), ("a" * 4097, 1, 1), (KEYS["brave_search_api_key"], 1, 1),
    ("topic", True, 1), ("topic", 61, 1), ("topic", 1, float("nan")), ("topic", 1, -10 ** 1000),
])
async def test_invalid_direct_search_never_dispatches(query, limit, deadline):
    fetcher = SimpleNamespace(fetch_search_api=AsyncMock())
    provider = keyed_providers(Settings(**KEYS), fetcher)["kakao"]
    result = await provider.search(query, limit, deadline=deadline)
    assert result.outcome in {"invalid_response", "skipped_deadline"} and not result.metadata["request_dispatched"]
    fetcher.fetch_search_api.assert_not_awaited()


async def test_deadlines_cancellation_and_reuse():
    started, cancelled = asyncio.Event(), asyncio.Event()

    async def respond(request):
        if request.url.params["q"] != "ok":
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()
        return httpx.Response(200, json={"web": {"results": []}})

    async with SafeFetcher(interval=0, resolver=resolve, transport=httpx.MockTransport(respond)) as fetcher:
        providers = keyed_providers(Settings(brave_search_api_key=KEYS["brave_search_api_key"]), fetcher)
        engine = WebDiscovery(fetcher, ddgs_search="off", keyed_providers=providers)
        async with asyncio.timeout(4), aclosing(engine):
            result = await engine.search("expired", deadline=time.monotonic() - 1)
            assert result["attempts"][0]["outcome"] == "skipped_deadline" and not started.is_set()
            result = await engine.search("slow", deadline=time.monotonic() + 0.2)
            attempt, = result["attempts"]
            assert attempt["outcome"] == "timeout" and attempt["request_dispatched"]
            assert cancelled.is_set()
            started.clear()
            cancelled.clear()
            pending = asyncio.create_task(engine.search("cancel"))
            await started.wait()
            pending.cancel()
            with pytest.raises(asyncio.CancelledError):
                await pending
            assert cancelled.is_set()
            assert (await engine.search("ok"))["status"] == "no_results"
    assert (await providers["brave"].search("ok", 1, deadline=time.monotonic() + 1)).outcome == "skipped_unconfigured"
