"""Offline coverage for paid search opt-in, provider wiring, and shutdown."""

from __future__ import annotations

import json
import logging
import sys
from types import ModuleType

import httpx
import pytest

from local_crawler.config import Settings
from local_crawler.desktop.host import DesktopHost
from local_crawler.desktop.logs import configure_logging
from local_crawler.service import CrawlerService


@pytest.fixture
def clean_env(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    for name in (
        "OPENAI_API_KEY", "CRAWLER_DECISIONS_API", "CRAWLER_OPENAI_WEB_SEARCH",
        "CRAWLER_OPENAI_WEB_SEARCH_MODEL", "CRAWLER_OPENAI_WEB_SEARCH_DAILY_CAP",
        "CRAWLER_OPENAI_WEB_SEARCH_TIMEOUT", "CRAWLER_WEB_SEARCH_POLICY", "CRAWLER_DDGS_SEARCH",
    ):
        monkeypatch.delenv(name, raising=False)


def test_existing_key_does_not_opt_in_to_paid_search(clean_env, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "synthetic-existing-key")
    settings = Settings.from_env()
    assert settings.decisions_api_active
    assert not settings.openai_web_search_active
    assert settings.openai_web_search == "off"
    assert settings.openai_web_search_model == "gpt-6-luna"
    assert settings.openai_web_search_daily_cap == 200
    assert settings.openai_web_search_timeout_seconds == 20.0
    assert settings.web_search_policy == "fallback"
    assert settings.ddgs_search == "on"


def test_explicit_env_opt_in_is_independent_of_decisions(clean_env, monkeypatch):
    for name, value in {
        "CRAWLER_OPENAI_WEB_SEARCH": "on",
        "CRAWLER_OPENAI_WEB_SEARCH_MODEL": "synthetic-model",
        "CRAWLER_OPENAI_WEB_SEARCH_DAILY_CAP": "10000",
        "CRAWLER_OPENAI_WEB_SEARCH_TIMEOUT": "0.5",
        "CRAWLER_WEB_SEARCH_POLICY": "parallel",
        "CRAWLER_DDGS_SEARCH": "off",
        "CRAWLER_DECISIONS_API": "off",
    }.items():
        monkeypatch.setenv(name, value)
    unconfigured = Settings.from_env()
    assert unconfigured.openai_web_search == "on"
    assert not unconfigured.openai_web_search_active
    monkeypatch.setenv("OPENAI_API_KEY", "synthetic-existing-key")
    settings = Settings.from_env()
    assert settings.openai_web_search_active
    assert not settings.decisions_api_active
    assert settings.openai_web_search_model == "synthetic-model"
    assert settings.openai_web_search_daily_cap == 10000
    assert settings.openai_web_search_timeout_seconds == 0.5
    assert settings.web_search_policy == "parallel"
    assert settings.ddgs_search == "off"


@pytest.mark.parametrize(("name", "value"), [
    ("CRAWLER_OPENAI_WEB_SEARCH", "auto"),
    ("CRAWLER_DDGS_SEARCH", "yes"),
    ("CRAWLER_WEB_SEARCH_POLICY", "always"),
    ("CRAWLER_OPENAI_WEB_SEARCH_MODEL", "has space"),
    ("CRAWLER_OPENAI_WEB_SEARCH_MODEL", "x" * 65),
    ("CRAWLER_OPENAI_WEB_SEARCH_DAILY_CAP", "0"),
    ("CRAWLER_OPENAI_WEB_SEARCH_DAILY_CAP", "10001"),
    ("CRAWLER_OPENAI_WEB_SEARCH_DAILY_CAP", "1.0"),
    ("CRAWLER_OPENAI_WEB_SEARCH_DAILY_CAP", "１"),
    ("CRAWLER_OPENAI_WEB_SEARCH_DAILY_CAP", "9" * 5000),
    ("CRAWLER_OPENAI_WEB_SEARCH_TIMEOUT", "NaN"),
    ("CRAWLER_OPENAI_WEB_SEARCH_TIMEOUT", "Infinity"),
    ("CRAWLER_OPENAI_WEB_SEARCH_TIMEOUT", "0.49"),
    ("CRAWLER_OPENAI_WEB_SEARCH_TIMEOUT", "25.1"),
    ("CRAWLER_OPENAI_WEB_SEARCH_TIMEOUT", "synthetic-invalid-timeout"),
])
def test_invalid_env_values_are_rejected(clean_env, monkeypatch, name, value):
    monkeypatch.setenv(name, value)
    with pytest.raises(ValueError, match=name):
        Settings.from_env()


@pytest.mark.parametrize(("field", "value"), [
    ("openai_web_search", 1),
    ("ddgs_search", []),
    ("web_search_policy", True),
    ("openai_web_search_model", ""),
    ("openai_web_search_model", "a\x00b"),
    ("openai_web_search_daily_cap", True),
    ("openai_web_search_daily_cap", 1.0),
    ("openai_web_search_timeout_seconds", True),
    ("openai_web_search_timeout_seconds", "20"),
    ("openai_web_search_timeout_seconds", float("nan")),
    ("openai_web_search_timeout_seconds", 10 ** 1000),
])
def test_invalid_constructor_values_are_rejected(field, value):
    with pytest.raises(ValueError, match="CRAWLER_"):
        Settings(**{field: value})


def test_bool_compatibility_and_constructor_boundaries():
    settings = Settings(openai_web_search=True, ddgs_search=False,
                        openai_web_search_model="m" * 64, openai_web_search_daily_cap=1,
                        openai_web_search_timeout_seconds=25)
    assert settings.openai_web_search == "on"
    assert settings.ddgs_search == "off"
    assert not settings.openai_web_search_active


class OfflineFetcher:
    def __init__(self):
        self.closed = False

    async def fetch(self, *args, **kwargs):
        raise AssertionError("Only the injected search transport may handle a request")

    async def aclose(self):
        self.closed = True


async def test_service_with_existing_key_skips_openai_search_module(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, "local_crawler.openai_search", None)
    service = CrawlerService(
        Settings(db_path=tmp_path / "archive.db", openai_api_key="synthetic-existing-key"),
        fetcher=OfflineFetcher(),
    )
    try:
        assert service.web_search_client is None
        assert service.decision_reranker.enabled
    finally:
        await service.aclose()


@pytest.mark.parametrize("discovery_raises", [False, True])
async def test_service_passes_provider_options_and_closes_even_on_error(
    tmp_path, monkeypatch, discovery_raises,
):
    events = []
    params = {}
    provider_module = ModuleType("local_crawler.openai_search")

    class FakeProvider:
        def __init__(self, api_key, **kwargs):
            events.append("provider initialized")
            params["provider"] = (api_key, kwargs)

        async def aclose(self):
            events.append("provider closed")

    class FakeDiscovery:
        def __init__(self, fetcher, *, openai_provider, **kwargs):
            self.provider = openai_provider
            params["discovery"] = (fetcher, kwargs)

        async def aclose(self):
            await self.provider.aclose()
            if discovery_raises:
                raise RuntimeError("discovery close failed")

    provider_module.OpenAIWebSearch = FakeProvider
    monkeypatch.setitem(sys.modules, provider_module.__name__, provider_module)
    monkeypatch.setattr("local_crawler.service.WebDiscovery", FakeDiscovery)
    fetcher = OfflineFetcher()
    search_transport = httpx.MockTransport(lambda _: pytest.fail("unexpected search request"))
    service = CrawlerService(
        Settings(
            db_path=tmp_path / "archive.db", openai_api_key="synthetic-key",
            decisions_api="off", openai_web_search="on", openai_web_search_model="synthetic-model",
            openai_web_search_daily_cap=15, openai_web_search_timeout_seconds=10,
            ddgs_search="off", web_search_policy="parallel",
        ),
        fetcher=fetcher, web_search_transport=search_transport,
    )
    assert service.web_search_client is service.discovery.provider
    assert not service.decision_reranker.enabled
    assert params["provider"] == (
        "synthetic-key",
        {"model": "synthetic-model", "timeout_seconds": 10, "daily_cap": 15, "transport": search_transport},
    )
    assert params["discovery"] == (
        fetcher, {"profile": "lite", "searxng_url": "", "ddgs_search": "off", "discovery_policy": "parallel"},
    )

    async def fail():
        raise RuntimeError("decision close failed")

    monkeypatch.setattr(service.decision_reranker, "aclose", fail)
    error = "discovery close failed" if discovery_raises else "decision close failed"
    with pytest.raises(RuntimeError, match=error):
        await service.aclose()
    assert events == ["provider initialized", "provider closed"]
    assert fetcher.closed


@pytest.mark.parametrize("adapter", ["native", "search_only", "delegating"])
@pytest.mark.parametrize("failure", [None, "decision close failed", "search transport close failed"])
async def test_service_closes_an_open_search_transport_when_discovery_is_wrapped(
    tmp_path, monkeypatch, adapter, failure,
):
    calls = []

    def mocked_response(request):
        calls.append(request.url)
        return httpx.Response(200, json={
            "status": "completed",
            "output": [{
                "type": "web_search_call",
                "status": "completed",
                "action": {"type": "search", "sources": [{"type": "url", "url": "https://example.com/source"}]},
            }],
        })

    class SearchTransport(httpx.MockTransport):
        close_count = 0

        async def aclose(self):
            self.close_count += 1
            if failure == "search transport close failed":
                raise RuntimeError(failure)

    transport = SearchTransport(mocked_response)
    fetcher = OfflineFetcher()
    service = CrawlerService(
        Settings(
            db_path=tmp_path / "archive.db", openai_api_key="synthetic-lifecycle-key",
            decisions_api="off", openai_web_search="on", ddgs_search="off",
        ),
        web_search_transport=transport, fetcher=fetcher,
    )
    native_discovery = service.discovery

    class SearchOnlyAdapter:
        async def search(self, query, **kwargs):
            return await native_discovery.search(query, **kwargs)

    class DelegatingAdapter(SearchOnlyAdapter):
        async def aclose(self):
            await native_discovery.aclose()

    if adapter == "search_only":
        service.discovery = SearchOnlyAdapter()
    elif adapter == "delegating":
        service.discovery = DelegatingAdapter()
    if failure == "decision close failed":
        async def fail():
            raise RuntimeError(failure)

        monkeypatch.setattr(service.decision_reranker, "aclose", fail)

    native_close = native_discovery.aclose
    native_close_calls = []

    async def count_native_close():
        native_close_calls.append(True)
        await native_close()

    monkeypatch.setattr(native_discovery, "aclose", count_native_close)
    try:
        result = await service.search_web("synthetic topic")
        assert result["status"] == "ok"
        assert calls == [httpx.URL("https://api.openai.com/v1/responses")]
    finally:
        if failure is None:
            await service.aclose()
        else:
            with pytest.raises(RuntimeError, match=failure):
                await service.aclose()
    assert native_close_calls == [True]
    assert transport.close_count == 1
    assert fetcher.closed


@pytest.mark.parametrize("api_key", ["", "synthetic-desktop-key"])
def test_desktop_status_shows_only_search_modes_and_flags(tmp_path, monkeypatch, api_key):
    settings = Settings(
        db_path=tmp_path / "archive.db", openai_api_key=api_key,
        openai_web_search="on", openai_web_search_model="private-model-marker",
        ddgs_search="off", web_search_policy="parallel",
    )
    # configure_logging reassigns shared loggers; restore their handlers after checking registration.
    for name in (
        "local_crawler.desktop", "uvicorn", "uvicorn.error", "uvicorn.access", "httpx", "httpcore",
    ):
        log = logging.getLogger(name)
        monkeypatch.setattr(log, "handlers", [])
        monkeypatch.setattr(log, "level", log.level)
        monkeypatch.setattr(log, "propagate", log.propagate)
    logger, redactor = configure_logging(tmp_path / "logs", settings)
    try:
        host = DesktopHost(settings, tmp_path / "runtime", b"k" * 32, logger, redactor, open_mode="none")
        status = host.status()
        assert status["openai_web_search"] is bool(api_key)
        assert status["openai_web_search_mode"] == "on"
        assert status["web_search_policy"] == "parallel"
        assert status["ddgs_search"] is False
        assert status["ddgs_search_mode"] == "off"
        assert status["keys_configured"]["openai"] is bool(api_key)
        serialized = json.dumps(status)
        assert "private-model-marker" not in serialized
        if api_key:
            assert api_key not in serialized
            assert api_key not in repr(settings)
            assert redactor.clean(api_key) == "[redacted]"
    finally:
        for handler in logger.handlers:
            handler.close()
