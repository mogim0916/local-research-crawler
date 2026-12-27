"""Offline DDGS dispatch, language selection and attempt receipts."""

import asyncio
import json
import sys
import time
import unicodedata
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, call

import httpx
import pytest

from local_crawler.discovery import WebDiscovery
from local_crawler.provider_health import ProviderResult
from test_universal_research import make_service as make_service

BACKEND = "yahoo,startpage,wikipedia"
OPTIONS = {"backend": BACKEND, "region": "kr-ko"}
ROW = {"title": "모집 요강", "href": "https://school.example.test/guide"}


@pytest.fixture
def ddgs(monkeypatch, request):
    constructor = Mock()
    constructor.return_value.text.return_value = [ROW]
    monkeypatch.setitem(sys.modules, "ddgs", SimpleNamespace(DDGS=constructor))
    monkeypatch.setattr(
        WebDiscovery, "_health_identity", lambda _, name: f"{request.node.nodeid}:{name}"
    )
    return constructor


@pytest.mark.parametrize(("category", "seed"), [("government", "go.kr"), ("university", "ac.kr")])
@pytest.mark.parametrize(("query", "language", "use_seed"), [
    ("학술 자료", None, True), ("Orion", "ko-KR", True), ("자료", "en", False),
    ('"한국" as a string', None, False), ("Orion", None, False),
])
async def test_category_starts_include_korean_namespaces_only_when_requested(
    ddgs, category, seed, query, language, use_seed
):
    from local_crawler.discovery import CATEGORY_SOURCES

    found = await WebDiscovery(None).search(query, category=category, language=language)
    expected = ([seed] if use_seed else []) + [host for _, host in CATEGORY_SOURCES[category]]
    sites = " OR ".join(f"site:{host}" for host in expected)
    assert found["effective_query"] == f"{query} ({sites})"
    assert [item["domain"] for item in found["category_sources"]] == expected
    assert ddgs.return_value.text.call_count == 1
    assert found["results"][0]["url"] == ROW["href"]


async def test_english_category_after_korean_request_does_not_inherit_a_korean_seed(ddgs):
    discovery = WebDiscovery(None)
    await discovery.search("국내 대학", category="university")
    found = await discovery.search("records", category="university")
    assert "site:ac.kr" not in found["effective_query"]


@pytest.mark.parametrize(
    "query, language, formulated",
    [
        ("가상 대학 입학 전형", None, None),
        ('"Orion  v2.4.1" 2027년 등록 기준', None, None),
        ("2027학년도 《가상  대학》 수시", None, None),
        (unicodedata.normalize("NFD", "가상대학교"), None, None),
        ("Orion API 찾아줘", None, "Orion API"),
        ("Orion API", None, "Orion API 사용법"),
        ("Orion v2.4.1", "ko", None),
        ("Orion v2.4.1", "ko-KR", None),
        ("Orion v2.4.1", "ko-kr", None),
    ],
)
async def test_korean_hint_applies_once_without_rewriting_literals_or_site(
    ddgs, query, language, formulated
):
    result = await WebDiscovery(None).search(
        query,
        limit=5,
        category="admissions",
        domains=["example.test"],
        queries=[formulated] if formulated else None,
        language=language,
    )
    effective = (formulated or query) + " site:example.test"
    ddgs.assert_called_once_with(timeout=10)
    ddgs.return_value.text.assert_called_once_with(effective, max_results=15, **OPTIONS)
    assert result["query"] == query and result["effective_query"] == effective
    assert result["provider_chain"] == ["ddgs"] and result["status"] == "ok"
    (candidate,) = result["results"]
    assert candidate["source_engine"] == "ddgs" and not candidate["content_read"]
    (attempt,) = result["attempts"]
    assert attempt["request_dispatched"] and attempt["effective_query"] == effective
    assert attempt["backend"] == "korean_ordered"
    assert attempt["provider_metadata"] == {
        "configured_backend": BACKEND,
        "configured_region": "kr-ko",
    }


@pytest.mark.parametrize(
    "query, language",
    [
        ("Orion release 2.1", None),
        ("東京大学 入試要項", None),
        ("수시 2027", "en"),
        ("가상대 입시", "ja-JP"),
        ("가상대 입시", "ko-KP"),
        ('English meaning of "등록  기준"', None),
        ("Translate 「입학」", None),
        ("Explain \x60입학\x60", None),
        ('English meaning of "입학', None),
        ("Orion site:한빛.한국", None),
        ("Orion (site:a.test OR SITE:한빛.한국)", None),
    ],
)
async def test_explicit_other_language_or_incidental_hangul_keeps_defaults(ddgs, query, language):
    answer = await WebDiscovery(None).search(
        query, language=language, category="admissions", limit=20
    )
    effective = query + " (site:ac.kr OR site:adiga.kr OR site:kcue.or.kr)"
    ddgs.return_value.text.assert_called_once_with(effective, max_results=60, backend=BACKEND)
    (attempt,) = answer["attempts"]
    assert attempt["backend"] == "ordered" and attempt["provider_metadata"] == {"configured_backend": BACKEND}


async def test_simultaneous_language_overrides_do_not_leak_between_workers(ddgs):
    discovery = WebDiscovery(None)
    korean, english = await asyncio.gather(
        discovery.search("같은 질문", language="ko-KR", limit=1),
        discovery.search("같은 질문", language="en-US", limit=2),
    )
    assert korean["attempts"][0]["backend"] == "korean_ordered"
    assert english["attempts"][0]["backend"] == "ordered"
    assert ddgs.return_value.text.call_count == 2
    ddgs.return_value.text.assert_has_calls(
        [call("같은 질문", max_results=3, **OPTIONS), call("같은 질문", max_results=6, backend=BACKEND)],
        any_order=True,
    )


@pytest.mark.parametrize("language", [None, "ko", "en"])
async def test_research_reports_formulated_terms_and_actual_dispatch(ddgs, make_service, language):
    service = make_service({})
    ddgs.return_value.text.return_value = []
    try:
        answer = await service.research_web(
            '"Orion  API" 찾아줘',
            domains=["example.test"],
            max_pages=1,
            language=language,
            save_to_archive=False,
        )
    finally:
        await service.aclose()
    effective = '"Orion  API" site:example.test'
    options = {"backend": BACKEND} if language == "en" else OPTIONS
    ddgs.return_value.text.assert_called_once_with(effective, max_results=30, **options)
    assert answer["status"] == "no_results" and not service.fetcher.calls
    assert answer["routing"]["provider_queries"] == [effective]
    assert answer["routing"]["language_hint"] == language
    (attempt,) = answer["discovery"]["attempts"]
    assert attempt["outcome"] == "empty" and attempt["request_dispatched"]
    assert attempt["backend"] == ("korean_ordered" if options is OPTIONS else "ordered")
    assert len(json.dumps(answer, ensure_ascii=False).encode()) <= 48 * 1024


async def test_parallel_official_path_keeps_its_own_arguments_and_receipt(ddgs):
    official = SimpleNamespace(
        search=AsyncMock(
            return_value=ProviderResult(
                outcome="empty", backend="responses", metadata={"request_dispatched": True}
            )
        )
    )
    discovery = WebDiscovery(None, openai_provider=official, discovery_policy="parallel")
    answer = await discovery.search("Orion", limit=2, language="ko", context="supplied context")
    ddgs.return_value.text.assert_called_once_with("Orion", max_results=6, **OPTIONS)
    official.search.assert_awaited_once()
    assert official.search.await_args.args == ("Orion", 6)
    assert official.search.await_args.kwargs["language"] == "ko"
    assert official.search.await_args.kwargs["context"] == "supplied context"
    first, second = answer["attempts"]
    assert first["backend"] == "korean_ordered" and second["backend"] == "responses"
    assert "provider_metadata" not in second and not answer["fallback_used"]


async def test_korean_transport_error_does_not_replay_or_leak(ddgs):
    ddgs.return_value.text.side_effect = httpx.ConnectError("private-failure-marker")
    answer = await WebDiscovery(None).search("입시")
    ddgs.return_value.text.assert_called_once_with("입시", max_results=30, **OPTIONS)
    (attempt,) = answer["attempts"]
    assert attempt["outcome"] == "network_error" and attempt["request_dispatched"]
    assert attempt["backend"] == "korean_ordered"
    assert attempt["provider_metadata"]["configured_backend"] == BACKEND
    assert "private-failure-marker" not in json.dumps(answer)


async def test_korean_rate_limit_preserves_shared_breaker_and_dispatch_receipts(ddgs):
    failure = type("RatelimitException", (Exception,), {"__module__": "ddgs.exceptions"})
    ddgs.return_value.text.side_effect = failure("private-rate-limit-marker")
    discovery = WebDiscovery(None)
    expired = await discovery.search("입시", deadline=time.monotonic() - 1)
    limited = await discovery.search("입시")
    blocked = await discovery.search("admissions")
    ddgs.return_value.text.assert_called_once_with("입시", max_results=30, **OPTIONS)
    (skipped,) = expired["attempts"]
    assert skipped["outcome"] == "skipped_deadline" and not skipped["request_dispatched"]
    (attempt,) = limited["attempts"]
    assert attempt["outcome"] == "ratelimited" and attempt["breaker_after"] == "open"
    assert "private-rate-limit-marker" not in json.dumps(limited)
    (next_attempt,) = blocked["attempts"]
    assert next_attempt["outcome"] == "skipped_open_circuit"
    assert not next_attempt["request_dispatched"] and next_attempt["backend"] == "ordered"


async def test_relative_only_batch_keeps_counts_and_configured_fallback(ddgs):
    ddgs.return_value.text.return_value = [{"href": "/private-path", "title": "비공개"}] * 15
    discovery = WebDiscovery(None, searxng_url="https://search.example.test")
    discovery._search_searxng = AsyncMock(return_value=[ROW])
    answer = await discovery.search("입시", limit=5)
    ddgs.return_value.text.assert_called_once_with("입시", max_results=15, **OPTIONS)
    discovery._search_searxng.assert_awaited_once_with("입시", 5)
    first, second = answer["attempts"]
    assert first["outcome"] == "invalid_response"
    assert first["candidate_counts"]["relative_url"] == 15
    assert second["outcome"] == "ok" and second["backend"] is None
    assert second["provider_metadata"] == {"configured_language": "ko"}
    assert answer["completeness"] == "partial" and answer["source_engine"] == "searxng"
    assert "private-path" not in json.dumps(answer)


@pytest.mark.parametrize("options", [{"ddgs_search": "off"}, {"profile": "full"}])
async def test_korean_never_enables_disabled_provider(ddgs, options):
    discovery = WebDiscovery(None, searxng_url="https://search.example.test", **options)
    discovery._search_searxng = AsyncMock(return_value=[ROW])
    answer = await discovery.search("입시", language="ko")
    ddgs.assert_not_called()
    assert answer["provider_chain"] == ["searxng"]
    assert answer["attempts"][0]["backend"] is None
    assert answer["attempts"][0]["provider_metadata"] == {"configured_language": "ko"}
