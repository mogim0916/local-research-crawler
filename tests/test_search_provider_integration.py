"""Cross-check service wiring, desktop secrecy and per-request provider limits offline."""

from contextlib import aclosing
import logging
from unittest.mock import AsyncMock

import httpx
import pytest

from local_crawler import provider_health
from local_crawler.config import Settings
from local_crawler.desktop.logs import Redactor, configure_logging
from local_crawler.discovery import WebDiscovery
from local_crawler.network import SafeFetcher
from local_crawler.query_intent import select_candidates_for_read
from local_crawler.search_providers import keyed_providers
from local_crawler.service import CrawlerService


@pytest.fixture
def keyed(tmp_path, monkeypatch):
    monkeypatch.setattr(provider_health, "_STATES", {})
    return Settings(db_path=tmp_path / "synthetic.db", ddgs_search="off", decisions_api="off",
                    naver_client_id="sample-Nv-987", naver_client_secret="synthetic-Nv-871")


def _fetcher(handler):
    return SafeFetcher(interval=0, transport=httpx.MockTransport(handler),
                       resolver=AsyncMock(return_value=["93.184.216.34"]))


async def test_keyed_search_from_the_service_only_sends_tokens_to_the_named_api(keyed):
    headers = []

    def reply(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        headers.append(request.headers)
        return httpx.Response(200, json={"items": [{"title": "시험 자료", "link": "https://reports.example/1"}]})

    async with aclosing(CrawlerService(keyed, fetcher=_fetcher(reply))) as service:
        result = await service.search_web("전시 안내", limit=1)
    assert result["status"] == "ok" and result["provider_chain"] == ["naver"]
    assert len(headers) == 1 and headers[0]["host"] == "openapi.naver.com"
    assert headers[0]["x-naver-client-secret"] == keyed.naver_client_secret
    assert keyed.naver_client_id not in str(result) and keyed.naver_client_secret not in str(result)


async def test_no_unreported_auth_retry_on_a_closed_keepalive(keyed):
    sent = []

    def dropped(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        sent.append(request.url.path)
        request.extensions["reused_connection"] = True
        raise httpx.ReadError("dropped on a reused connection")

    async with _fetcher(dropped) as fetcher:
        async with aclosing(WebDiscovery(fetcher, ddgs_search="off",
                                        keyed_providers=keyed_providers(keyed, fetcher))) as engine:
            result = await engine.search("해수 온도")
    assert result["status"] == "error"
    assert 1 <= len(sent) == sum(a["request_dispatched"] for a in result["attempts"]) <= 2


@pytest.mark.parametrize("inherited", [False, True])
def test_desktop_hides_keys_after_project_configuration(keyed, tmp_path, monkeypatch, inherited):
    # Isolate process-wide handler changes. The launcher can pass an earlier redactor on to the host.
    loggers = {}
    monkeypatch.setattr(logging, "getLogger", lambda name=None: loggers.setdefault(name, logging.Logger(name or "")))
    old = Redactor(["prior-value"]) if inherited else None
    logger, redactor = configure_logging(tmp_path, keyed, redactor=old)
    try:
        logger.warning("failure %s %s", keyed.naver_client_id, keyed.naver_client_secret)
        log = (tmp_path / "host.log").read_text(encoding="utf-8")
        assert redactor.contains_secret(keyed.naver_client_id)
        assert redactor.contains_secret(keyed.naver_client_secret)
        assert keyed.naver_client_id not in log and keyed.naver_client_secret not in log
        if inherited:
            assert redactor is old and redactor.contains_secret("prior-value")
    finally:
        for handler in logger.handlers:
            handler.close()


@pytest.mark.parametrize("engine", ["naver", "kakao", "brave"])
def test_first_web_hit_is_considered_for_the_next_read_across_providers(engine):
    rows = [
        {"source_engine": source, "provider_rank": index, "provider_local_rank": rank,
         "meta_tier": "ordinary_meta", "intent_alignment": {"score": score}}
        for index, (source, rank, score) in enumerate([("ddgs", 1, 10), ("ddgs", 2, 8), (engine, 1, 5)])
    ]
    assert [item["source_engine"] for item in select_candidates_for_read(rows, 2)] == ["ddgs", engine]
    rows[-1]["provider_local_rank"] = 2
    assert [item["source_engine"] for item in select_candidates_for_read(rows, 2)] == ["ddgs", "ddgs"]


def test_configuration_only_reports_enabled_names(tmp_path, keyed, monkeypatch, capsys):
    import json
    from dataclasses import replace
    from local_crawler import migration, server

    monkeypatch.chdir(tmp_path)
    settings = replace(keyed, brave_search_api_key="sample-private-Br-996")
    monkeypatch.setattr(Settings, "from_env", staticmethod(lambda: settings))
    monkeypatch.setattr("sys.argv", ["local-crawler", "doctor"])
    server.main()
    report = migration.check(settings, probe=lambda: (set(), set()))
    for projected in (json.loads(capsys.readouterr().out), report["configuration"]):
        assert projected["keyed_search_providers"] == ["naver", "brave"]
        for value in (keyed.naver_client_id, keyed.naver_client_secret, settings.brave_search_api_key):
            assert value not in str(projected)
    assert not replace(keyed, naver_client_secret="").keyed_search_providers
