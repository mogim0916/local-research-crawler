"""General-web journeys on isolated archives and synthetic public responses."""
import asyncio
import hashlib
import json
import sqlite3

import pytest

from local_crawler.config import Settings
from local_crawler.network import CrawlerNetworkError, FetchResult
from local_crawler.service import CrawlerService
from local_crawler import universal_research as research

URL = "https://culture.example.test/guide.md"


class Fetcher:
    def __init__(self, routes):
        self.routes, self.calls = routes, []

    async def fetch(self, url, **options):
        self.calls.append((url, options))
        response = self.routes[url]
        if isinstance(response, Exception):
            raise response
        if callable(response):
            return await response()
        return response

    async def aclose(self):
        pass


def response(url=URL, text="# 게임 설정\n\n엘든 링의 허구 역사는 실제 역사 사료가 아닙니다. 피해량은 12.5%이며 효과는 중첩되지 않습니다.", mime="text/markdown"):
    raw = text.encode()
    return FetchResult(url, raw, mime, 200, {"content-language": "ko"}, len(raw), len(raw))


@pytest.fixture
def make_service(tmp_path):
    made = []

    def make(routes):
        folder = tmp_path / str(len(made))
        service = CrawlerService(Settings(db_path=folder / "isolated.db", document_root=folder / "inbox",
                                           app_mcp="off"), fetcher=Fetcher(routes), allow_local_files=False)
        made.append(service)
        return service

    return make


def rows(service):
    with sqlite3.connect(service.settings.db_path) as connection:
        return connection.execute("SELECT count(*) FROM archive_pages").fetchone()[0]


def check_sections(result, service):
    for section in result["sections"]:
        page = service.archive.get(section["url"], 3600)
        left, right = section["char_range"]
        assert page["markdown"][left:right] == section["text"]
        assert section["content_sha256"] == hashlib.sha256(page["markdown"].encode()).hexdigest()
        assert any(p["url"] == section["url"] and p["content_sha256"] == section["content_sha256"]
                   for p in result["pages"])


def test_web_candidate_does_not_infer_provider_rank_from_merged_position():
    valid, missing, malformed = research._provider_candidates([
        {"url": "https://lead.example.test/", "source_engine": "ddgs", "provider_local_rank": 1},
        {"url": "https://unranked.example.test/", "source_engine": "openai_web_search",
         "structured_source": True, "provider_return_order": 2},
        {"url": "https://malformed.example.test/", "source_engine": "searxng", "provider_local_rank": True},
    ], "web")
    assert valid["provider_local_rank"] == 1
    assert "provider_local_rank" not in missing
    assert "provider_local_rank" not in malformed
    assert missing["structured_source"] is True
    assert missing["provider_return_order"] == 2
    assert research._provider_candidates([{"url": URL}], "met")[0]["provider_local_rank"] == 0


async def test_known_url_body_archive_original_and_offline_reuse(make_service):
    fetched = response()
    service = make_service({URL: fetched})
    first = await service.research_web("엘든링 피해량", urls=[URL])
    assert first["status"] == "ok" and first["sections"]
    assert "중첩되지 않습니다" in first["sections"][0]["text"]
    assert first["content_trust"] == "untrusted_external_data"
    check_sections(first, service)
    capture = service.archive.get(URL, 3600)
    assert capture["original"]["ext"] == "bin"
    assert service.originals.read(capture["original"]) == fetched.content
    assert first["pages"][0]["raw_sha256"] == hashlib.sha256(fetched.content).hexdigest()
    second = await service.research_web("엘든 링", urls=[URL])
    assert len(service.fetcher.calls) == 1
    assert second["pages"][0]["cached"]
    assert second["as_of"] == first["as_of"]
    assert second["limits"]["logical_fetch_calls"] == 0
    assert rows(service) == 1


async def test_no_archive_has_no_record_original_or_shared_callback_mutation(make_service):
    service = make_service({URL: response()})
    callback, fetcher = service.devdocs.save_page, service.devdocs.fetcher
    result = await service.research_web("피해량", urls=[URL], save_to_archive=False)
    assert result["sections"] and rows(service) == 0
    assert not service.originals.root.exists()
    assert service.devdocs.save_page is callback and service.devdocs.fetcher is fetcher
    assert not result["pages"][0]["archive_saved"]
    assert "read_archive_hint" not in result["pages"][0]
    assert all("read_archive_hint" not in row for row in result["sections"])


async def test_search_then_read_preserves_query_and_adds_explicit_domain_hint(make_service):
    service = make_service({URL: response()})
    calls = []

    async def search(query, **kwargs):
        calls.append((query, kwargs))
        return {"status": "ok", "results": [{"url": URL, "title": "엘든 링", "snippet": "검색 스니펫만"}]}

    service.discovery.search = search
    result = await service.research_web("엘든링 피해량", domains=["culture.example.test"])
    assert result["query"] == "엘든링 피해량"
    assert calls[0][0] == "엘든링 피해량"
    assert calls[0][1]["domains"] == ["culture.example.test"]
    assert result["sections"] and "검색 스니펫만" not in result["sections"][0]["text"]
    check_sections(result, service)


@pytest.mark.parametrize("status,expected", [("no_results", "no_results"), ("error", "discovery_failed")])
async def test_engine_failure_is_not_a_successful_empty_search(make_service, status, expected):
    service = make_service({})

    async def search(*args, **kwargs):
        return {"status": status, "results": [], "error_code": "provider_error" if status == "error" else None}

    service.discovery.search = search
    result = await service.research_web("게임 업데이트")
    assert result["status"] == expected and not service.fetcher.calls
    assert not result["sections"]


async def test_access_denial_stops_other_urls_on_same_host_without_retry(make_service):
    first, second = URL, URL.replace("guide", "other")
    service = make_service({first: CrawlerNetworkError("Denied", url=first, status_code=403), second: response(second)})
    result = await service.research_web("게임", urls=[first, second])
    assert len(service.fetcher.calls) == 1
    assert not result["sections"] and result["status"] == "fetch_failed"
    assert any(row["status"] == "http_403" for row in result["failed_urls"])


async def test_metadata_only_profile_is_never_fetched_even_as_unscoped_url(make_service):
    service = make_service({})
    result = await service.research_web("CUDA", urls=["https://docs.nvidia.com/cuda/"])
    assert result["status"] == "metadata_only" and not service.fetcher.calls
    assert result["failed_urls"][0]["stage"] == "policy"


async def test_html_metadata_without_body_is_not_article_read(make_service):
    html = '<html><head><script type="application/ld+json">' + json.dumps({
        "@context": "https://schema.org", "@type": "Movie", "name": "CultureFilm",
        "director": {"@type": "Person", "name": "Director Literal"}, "datePublished": "2001-07-20"}) + '</script></head><body></body></html>'
    url = "https://films.example.test/work/"
    service = make_service({url: response(url, html, "text/html")})
    result = await service.research_web("CultureFilm", urls=[url])
    assert result["status"] == "metadata_only", (result["failed_urls"], result["pages"])
    assert result["pages"][0]["evidence_kind"] == "metadata_observation"
    assert result["pages"][0]["quality"]["body_usable"] is False
    assert result["pages"][0]["structured_metadata"]["body_evidence"] is False
    assert not service.archive.get(url, 3600)["authors"]


async def test_met_search_reads_typed_record_without_inventing_article_body(make_service):
    base = "https://collectionapi.metmuseum.org/public/collection/"
    search_url = base + "v1.1/search?q=Van+Gogh&limit=1&offset=0"
    object_url = base + "v1/objects/436532"
    record = {"objectID": 436532, "title": "Self-Portrait", "artistDisplayName": "Vincent van Gogh",
              "objectDate": "1887", "department": "European Paintings", "isPublicDomain": True}
    service = make_service({search_url: response(search_url, json.dumps({"total": 116, "objectIDs": [436532]}), "application/json"),
                            object_url: response(object_url, json.dumps(record), "application/json")})
    result = await service.research_web("Van Gogh", sources=["met"], max_pages=1)
    assert result["status"] == "records_read", (result["failed_urls"], result["pages"])
    assert result["pages"][0]["structured_record"]["fields"]["objectDate"] == "1887"
    assert result["pages"][0]["full_text"] is False
    assert result["pages"][0]["quality"]["record_read"] is True
    assert len(service.fetcher.calls) == 2
    assert all(options["respect_robots"] for _, options in service.fetcher.calls)
    check_sections(result, service)


async def test_no_literal_match_retains_page_and_archive_continuation(make_service):
    service = make_service({URL: response()})
    result = await service.research_web("unmentioned_topic", urls=[URL])
    assert result["status"] == "no_relevant_sections" and not result["sections"]
    stored = service.archive.get_stored(URL, 3600)["markdown"]
    assert result["pages"][0]["read_archive_hint"] == {
        "url": URL, "offset": 0, "expected_content_sha256": hashlib.sha256(stored.encode()).hexdigest(),
    }


async def test_budget_retains_linked_quality_offsets_and_is_exactly_bounded(make_service):
    urls = [f"https://culture.example.test/{index}.md" for index in range(5)]
    routes = {url: response(url, "# 스토리\n\n" + "이야기" * 2200) for url in urls}
    service = make_service(routes)
    result = await service.research_web("스토리", urls=urls, max_pages=5, max_sections=10,
                                        max_chars_per_section=10000)
    assert result["truncated"] and result["status"] == "partial"
    assert len(json.dumps(result, ensure_ascii=False, separators=(",", ":")).encode()) <= research.RESPONSE_BYTES
    assert result["limits"]["pages_returned"] == len(result["pages"])
    check_sections(result, service)
    assert all("quality" in page and "warnings" in page for page in result["pages"])


async def test_timeout_retains_completed_page_and_cancels_remaining_fetch(make_service, monkeypatch):
    other = "https://other.example.test/slow.md"
    started = asyncio.Event()
    cancelled = asyncio.Event()

    async def slow():
        started.set()
        try:
            await asyncio.sleep(10)
        except asyncio.CancelledError:
            cancelled.set()
            raise
        return response(other)

    service = make_service({URL: response(), other: slow})
    monkeypatch.setattr(research, "TOTAL_SECONDS", 1.0)
    result = await service.research_web("게임", urls=[URL, other], save_to_archive=False)
    assert result["sections"] and len(result["pages"]) == 1
    assert "total_timeout" in result["limits"]["limits_reached"]
    assert result["status"] == "partial"
    assert not started.is_set() or cancelled.is_set()


@pytest.mark.parametrize("options", [
    {"max_pages": True}, {"max_sections": 11}, {"max_chars_per_section": 499},
    {"ttl_hours": -1}, {"save_to_archive": "false"}, {"include_candidates": 0},
    {"urls": []}, {"urls": ["file:///etc/passwd"]}, {"site": 123}, {"category": []},
    {"site": "python", "root_url": URL}, {"sources": ["wikimedia"]},
    {"sources": ["met"], "urls": [URL]}, {"language": "../../private"},
    {"domains": ["other.test"], "urls": [URL]},
])
async def test_invalid_options_fail_before_discovery_or_body_access(make_service, options):
    service = make_service({})
    with pytest.raises(ValueError):
        await service.research_web("question", **options)
    assert not service.fetcher.calls and rows(service) == 0


async def test_robots_exception_cannot_be_used_for_arbitrary_target(make_service):
    service = make_service({})
    budget = research.ResearchBudget(service.fetcher, service.devdocs.registry, 1024)
    with pytest.raises(ValueError, match="fixed primary"):
        await budget.fetch(URL, respect_robots=False)
    assert not service.fetcher.calls


async def test_discovery_exception_is_explicit_and_not_an_empty_success(make_service):
    service = make_service({})

    async def broken(*args, **kwargs):
        raise RuntimeError("injected provider outage")

    service.discovery.search = broken
    result = await service.research_web("film history")
    assert result["status"] == "discovery_failed"
    assert result["discovery"]["providers"][0]["error_codes"] == ["RuntimeError"]


async def test_challenge_html_is_not_retried_or_downgraded_to_metadata(make_service):
    first, second = "https://blocked.example.test/first/", "https://blocked.example.test/second/"
    challenge = '<html><head><title>Just a moment...</title></head><body>Checking your browser. '
    challenge += '<script src="/cdn-cgi/challenge-platform/scripts/jsd/main.js"></script></body></html>'
    service = make_service({first: response(first, challenge, "text/html"), second: response(second)})
    result = await service.research_web("browser", urls=[first, second])
    assert not result["sections"] and result["status"] == "fetch_failed"
    assert len(service.fetcher.calls) == 1
    assert any(item["status"] == "challenge" for item in result["failed_urls"])


async def test_plain_text_redirect_preserves_original_and_negation(make_service):
    url = "https://history.example.test/text.txt"
    final = "https://history.example.test/cache/text.txt"
    text = "Declaration, 1776\n\nThese conditions do not apply retroactively. 원문 수치는 17.5입니다."
    service = make_service({url: response(final, text, "text/plain; charset=utf-8")})
    result = await service.research_web("1776 conditions", urls=[url])
    assert result["sections"] and result["pages"][0]["representation"] == "text-original"
    assert result["pages"][0]["final_url"] == final
    assert "do not apply" in result["sections"][0]["text"]
    assert service.originals.read(service.archive.get(url, 3600)["original"]) == text.encode()
    check_sections(result, service)


async def test_archive_revalidation_timeout_withdraws_link_without_crashing(make_service, monkeypatch):
    service = make_service({URL: response()})
    calls = []

    def slow_stale(_stored):
        calls.append(True)
        raise TimeoutError("simulated lock wait timeout")

    monkeypatch.setattr(service.archive, "stale_html_contract", slow_stale)
    result = await service.research_web("게임", urls=[URL], save_to_archive=True)
    assert calls
    assert result["status"] == "partial"
    assert "archive_link_unavailable" in result["warnings"]
    assert result["pages"][0]["archive_saved"] is False
    assert result["pages"][0]["archive_issue"] == "archive_link_unavailable"
    assert "read_archive_hint" not in result["pages"][0]
    assert result.get("continue") is None
    assert "read_archive" not in (result.get("handoff") or {}).get("suggested_next_tools", ())
    assert result["sections"]
    assert "게임" in result["sections"][0]["text"]
    assert all("read_archive_hint" not in s and s["archive_saved"] is False for s in result["sections"])
