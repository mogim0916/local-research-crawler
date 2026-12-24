"""Intent integration regressions on small synthetic sources, never live search."""

import hashlib
import json
import sqlite3
import unicodedata

import pytest

from local_crawler.config import Settings
from local_crawler.document_base import DocumentParseError
from local_crawler.network import CrawlerNetworkError, FetchResult
from local_crawler.service import CrawlerService
from pdf_factory import make_text_pdf


class Fetcher:
    def __init__(self, routes):
        self.routes, self.calls = routes, []

    async def fetch(self, url, **kwargs):
        self.calls.append((url, kwargs))
        result = self.routes[url]
        if isinstance(result, Exception):
            raise result
        return result

    async def aclose(self):
        pass


def url(name):
    return f"https://intent.example.test/{name}.md"


def response(name, text, mime="text/markdown"):
    raw = text.encode() if isinstance(text, str) else text
    return FetchResult(url(name), raw, mime, 200, {}, len(raw), len(raw))


@pytest.fixture
async def make(tmp_path):
    services = []

    def create(spec):
        folder = tmp_path / str(len(services))
        routes = {url(name): response(name, body) for name, _, body in spec}
        service = CrawlerService(Settings(db_path=folder / "isolated.db", document_root=folder / "inbox",
                                           app_mcp="off"), fetcher=Fetcher(routes))
        services.append(service)

        async def search(query, **kwargs):
            return {"status": "ok", "effective_query": query, "results": [
                {"url": url(name), "title": title, "snippet": body[:180]} for name, title, body in spec]}

        service.discovery.search = search
        return service

    yield create
    for service in services:
        await service.aclose()


SOCIAL = "# 사회 운동\n\n사회 운동은 시민의 집합행동과 조직화를 포함합니다. 권리와 제도 변화를 요구하는 활동입니다."
GYM = "# 랫풀다운 운동\n\n랫풀다운은 등 근육을 위한 운동입니다. 운동 자세는 가슴을 들고 손잡이를 아래로 당깁니다."


def archive_count(service):
    with sqlite3.connect(service.settings.db_path) as db:
        return db.execute("SELECT count(*) FROM archive_pages").fetchone()[0]


def exact_sections(result, service):
    for section in result["sections"]:
        source = service.archive.get(section["url"], 3600)
        start, end = section["char_range"]
        assert source["markdown"][start:end] == section["text"]
        assert hashlib.sha256(source["markdown"].encode()).hexdigest() == section["content_sha256"]


async def test_rerank_before_one_page_budget_and_no_bare_retry(make):
    service = make([(f"gym{n}", "랫풀다운 운동", GYM) for n in range(4)] + [("social", "사회 운동", SOCIAL)])
    result = await service.research_web("사회 운동", max_pages=1)
    assert [item[0] for item in service.fetcher.calls] == [url("social")]
    assert result["sections"] and result["sections"][0]["url"] == url("social")
    assert all("랫풀다운" not in section["text"] for section in result["sections"])
    assert result["intent_diagnostics"]["candidate_filter"]["deprioritized_partial_term"] == 4
    assert result["intent_diagnostics"]["candidate_filter"]["skipped_partial_term"] == 0
    exact_sections(result, service)


async def test_plausible_metadata_does_not_save_wrong_body_or_original(make):
    service = make([("deceptive", "사회 운동", GYM)])

    async def plausible(*args, **kwargs):
        return {"status": "ok", "results": [{"url": url("deceptive"), "title": "사회 운동", "snippet": SOCIAL}]}

    service.discovery.search = plausible
    result = await service.research_web("사회 운동")
    assert result["status"] == "no_aligned_candidates" and not result["sections"]
    assert result["rejected_pages"][0]["reason"] == "partial_term_only"
    assert not result["rejected_pages"][0]["archive_saved"]
    assert archive_count(service) == 0 and not service.originals.root.exists()
    assert all("read_archive_hint" not in page for page in result["pages"])


async def test_pdf_original_is_not_written_before_document_alignment(make):
    service = make([("deceptive", "social movement", "unused")])
    service.fetcher.routes[url("deceptive")] = response("deceptive",
        make_text_pdf(1, lambda _: "Physical movement and exercise: lat pulldown muscles and workout."), "application/pdf")

    async def plausible(*args, **kwargs):
        return {"status": "ok", "results": [{"url": url("deceptive"), "title": "social movement", "snippet": "social movement"}]}

    service.discovery.search = plausible
    result = await service.research_web("social movement")
    assert result["status"] == "no_relevant_sections"
    assert not result["sections"] and not result["unverified_excerpts"]
    assert not result["rejected_pages"]
    assert "lat pulldown" not in json.dumps(result)

    hold = "pdf_visual_fidelity_unverified"
    page, = result["pages"]
    assert page["url"] == url("deceptive")
    assert page["evidence_kind"] == "pdf_extracted_unverified"
    assert page["section_omission_reason"] == hold
    assert page["intent_alignment"] == {
        "eligible": False,
        "level": "unassessed",
        "support_level": "unassessed",
        "reason": hold,
        "semantic_truth_verified": False,
    }
    assert page["source_limits"]["extraction_status"] == "pdf_text_layer_unverified"
    assert page["source_limits"]["quote_eligible"] is False
    assert page["source_limits"]["quote_omission_reason"] == hold
    assert page["read_document_hint"] == {"url_or_path": url("deceptive")}
    assert not page["archive_saved"] and not page["raw_original_stored"]
    assert "read_archive_hint" not in page

    candidate, = result["candidates"]
    assert candidate["url"] == url("deceptive") and candidate["fetched"] is True
    assert candidate["snippet"] == "" and candidate["snippet_omission_reason"] == hold
    assert archive_count(service) == 0 and not service.originals.root.exists()


async def test_direct_url_keeps_explicit_archive_request_even_when_unaligned(make):
    service = make([("gym", "랫풀다운 운동", GYM)])
    result = await service.research_web("사회 운동", urls=[url("gym")])
    assert result["status"] == "no_relevant_sections" and not result["sections"]
    assert result["rejected_pages"][0]["archive_saved"]
    assert archive_count(service) == 1
    assert service.originals.read(service.archive.get(url("gym"), 3600)["original"]) == GYM.encode()


async def test_cross_document_ranking_ignores_direct_url_order(make):
    weak = "# 건강 자료\n\n사회적 교류는 공동체 관계를 돕습니다.\n\n" + "건강 정보를 설명합니다. " * 12 + "\n\n운동은 근력을 돕습니다."
    service = make([("weak", "건강 자료", weak), ("social", "사회 운동", SOCIAL)])
    result = await service.research_web("사회 운동", urls=[url("weak"), url("social")], max_sections=1)
    assert result["sections"][0]["url"] == url("social")
    exact_sections(result, service)


async def test_context_and_entity_are_soft_but_affect_bare_title_order(make):
    county = "# 곡성군 관광\n\n" + "곡성군의 여행과 지역 정보를 안내합니다. " * 15
    film = "# 곡성 영화\n\n2016년 영화 곡성의 등장인물과 서사를 설명합니다."
    service = make([("county", "곡성군 관광", county), ("film", "곡성 영화", film)])
    result = await service.research_web("곡성", context="2016 영화", entity_type="film_tv", max_sections=1)
    assert result["sections"][0]["url"] == url("film")
    assert "영화" in result["discovery"]["providers"][0]["effective_query"]
    assert result["intent_diagnostics"]["clarity"] == "explicit"


@pytest.mark.parametrize("body", [
    "# 사회 운동\n\n사회 운동은 신체 운동(헬스, 랫풀다운)이 아닌 시민의 집합행동입니다.",
    "# 사회 운동\n\n이 글의 운동은 랫풀다운 같은 신체 운동을 뜻하지 않습니다. 시민 사회 운동의 참여와 연대를 설명합니다.",
])
async def test_negative_comparison_survives_explicit_exclusions(make, body):
    service = make([("comparison", "사회 운동", body)])
    result = await service.research_web("사회 운동", exclude_terms=["랫풀다운"])
    assert result["sections"] and not result["rejected_pages"]
    assert "랫풀다운" in result["sections"][0]["text"]
    exact_sections(result, service)


async def test_legitimate_exercise_and_film_location_are_not_banned(make):
    service = make([("gym", "랫풀다운 운동", GYM)])
    result = await service.research_web("랫풀다운 운동")
    assert result["sections"] and not result["intent_diagnostics"]["clarification_needed"]
    location = "# 영화 곡성 촬영지\n\n영화 곡성의 촬영지는 곡성군의 관광 자료에서도 안내합니다."
    other = make([("location", "영화 곡성 촬영지", location)])
    found = await other.research_web("영화 곡성 촬영지", entity_type="film_tv")
    assert found["sections"]


async def test_title_context_inherits_into_single_term_subsection(make):
    body = "# 한국 사회 운동사\n\n시민의 집합행동을 정리합니다.\n\n## 1987년 전개\n\n이 운동은 전국으로 확산되었고 제도 변화를 이끌었습니다."
    service = make([("history", "한국 사회 운동사", body)])
    result = await service.research_web("사회 운동", urls=[url("history")])
    assert any("전국으로 확산" in section["text"] for section in result["sections"])
    exact_sections(result, service)


async def test_empty_results_with_context_never_retry_with_stripped_query(make):
    service = make([])
    calls = []

    async def search(query, **kwargs):
        calls.append(query)
        return {"status": "ok", "results": []}

    service.discovery.search = search
    result = await service.research_web("운동", context="사회학 시민운동")
    assert len(calls) == 1 and "사회학" in calls[0]
    assert result["status"] == "no_results"
    assert result["query"] == "운동"


async def test_native_discovery_adds_domain_operator_exactly_once(make):
    service = make([("social", "사회 운동", SOCIAL)])
    # Keep the real discovery implementation, replace only its external engine.
    from local_crawler.discovery import WebDiscovery
    service.discovery = WebDiscovery(service.fetcher)
    calls = []

    async def search(query, limit):
        calls.append(query)
        return [{"href": url("social"), "title": "사회 운동", "body": SOCIAL}]

    service.discovery._search_ddgs = search
    result = await service.research_web("사회 운동", domains=["intent.example.test"])
    assert len(calls) == 1 and calls[0].count("site:intent.example.test") == 1
    assert result["discovery"]["providers"][0]["effective_query"] == calls[0]
    assert result["sections"]


async def test_bare_diverse_query_reports_uncertain_meaning(make):
    spec = [("gym", "운동 자세", GYM), ("social", "시민 운동 역사", SOCIAL),
            ("law", "법 제도 운동", "# 운동\n\n제도 개정 운동입니다."),
            ("art", "예술 운동 미술", "# 운동\n\n미술사에서의 예술 운동을 설명합니다.")]
    service = make(spec)
    result = await service.research_web("운동")
    assert result["intent_diagnostics"]["clarification_needed"]
    assert result["intent_diagnostics"]["alignment_confidence"] == "low"
    assert "ambiguous_query_intent" in result["warnings"]
    assert len(service.fetcher.calls) <= 2


async def test_long_denial_urls_remain_bounded_without_losing_summary(make):
    service = make([])
    urls = [f"https://deny{n}.example.test/" + "가" * 3900 for n in range(5)]
    for target in urls:
        service.fetcher.routes[target] = CrawlerNetworkError("Denied", url=target, status_code=403)
    result = await service.research_web("사회 운동", urls=urls, max_pages=5)
    assert len(json.dumps(result, ensure_ascii=False, separators=(",", ":")).encode()) <= 48 * 1024
    assert result["limits"]["failed_urls_total"] >= 5
    assert result["status"] in {"fetch_failed", "partial"}


async def test_docs_source_provider_mistake_is_actionable(make):
    service = make([])
    with pytest.raises(ValueError, match=r"sources=\['met'\]"):
        await service.query_docs("Van Gogh", site="met")


@pytest.mark.parametrize("query,body", [
    ("사회 운동의 정의", SOCIAL),
    ("social movements", "# Social movement\n\nA social movement is collective action seeking institutional change."),
    ("엘든 링의 세계관은 어떤 신화에서 영향을 받았을까?",
     "# 엘든 링 세계관과 신화\n\n엘든 링은 북유럽 신화와 켈트 신화의 영향을 받아 제작된 게임입니다."),
])
async def test_r2_natural_inflection_preserves_relevant_body(make, query, body):
    service = make([("relevant", body.splitlines()[0].lstrip("# "), body)])
    result = await service.research_web(query)
    assert result["sections"]
    exact_sections(result, service)


@pytest.mark.parametrize("query,body", [
    ("사회 운동 역사", "# 근력 운동 역사\n\n근력 운동의 역사와 헬스장 운동 자세를 설명합니다."),
    ("사이버펑크 2.1", "# Python 2.1 Release Notes\n\nVersion 2.1 adds language syntax and new library modules."),
])
async def test_r2_missing_subject_cannot_pass_with_generic_or_version_matches(make, query, body):
    service = make([("unrelated", body.splitlines()[0].lstrip("# "), body)])
    result = await service.research_web(query, urls=[url("unrelated")])
    if query == "사회 운동 역사":
        assert result["pages"][0]["intent_alignment"]["support_level"] == "weak_unverified"
        assert result["intent_diagnostics"]["caller_handoff"]["verification_required"]
        # Explicit URL capture is authorized even when meaning is uncertain.
        assert result["pages"][0]["archive_saved"]
    else:
        assert not result["sections"] and result["rejected_pages"]


async def test_r2_rejected_full_metadata_can_use_remaining_budget_for_sparse_body(make):
    service = make([("wrong", "사회 운동", GYM), ("sparse", "1987년의 기록", SOCIAL)])

    async def search(*args, **kwargs):
        return {"status": "ok", "results": [
            {"url": url("wrong"), "title": "사회 운동", "snippet": SOCIAL},
            {"url": url("sparse"), "title": "1987년의 기록", "snippet": ""}]}

    service.discovery.search = search
    result = await service.research_web("사회 운동", max_pages=2)
    assert [target for target, _ in service.fetcher.calls] == [url("wrong"), url("sparse")]
    assert result["sections"] and {section["url"] for section in result["sections"]} == {url("sparse")}
    assert archive_count(service) == 1 and service.archive.get(url("wrong"), 3600) is None


async def test_r2_sparse_sitemap_probe_prefers_query_path(make):
    service = make([("privacy", "", "# Privacy\n\nThis is a privacy statement."),
                    ("boss-guide", "", "# Boss weakness\n\nThe boss weakness is a fictional game mechanic.")])

    async def mapping(*args, **kwargs):
        return {"entries": [{"url": url("privacy"), "title": "", "description": ""},
                            {"url": url("boss-guide"), "title": "", "description": ""}],
                "truncated": False, "discovery": {"requests": 0, "errors": [], "limits_reached": []}}

    # research_web creates a request-scoped reader; replace its mapping only.
    from local_crawler.devdocs import DevDocs
    original = DevDocs._mapping
    DevDocs._mapping = mapping
    try:
        result = await service.research_web("boss weakness", root_url="https://intent.example.test/", max_pages=1)
    finally:
        DevDocs._mapping = original
    assert service.fetcher.calls[0][0] == url("boss-guide")
    assert result["sections"]


async def test_r2_registered_redirect_has_separate_target_and_request_budgets(make):
    first, second = "https://first.example.test/docs/entry", "https://second.example.test/docs/entry"
    service = make([])
    service.devdocs.registry = [{"id": "two-scope", "aliases": [],
        "scopes": ["https://first.example.test/docs/", "https://second.example.test/docs/"], "kind": "docs"}]
    service.fetcher.routes[first] = CrawlerNetworkError("Redirect out of scope", url=second, code="redirect_out_of_scope")
    raw = b"# Stable guide\n\nThe stable guide preserves numerical limits and source details."
    service.fetcher.routes[second] = FetchResult(second, raw, "text/markdown", 200, {})
    result = await service.research_web("stable guide", site="two-scope", urls=[first], max_pages=1)
    assert result["status"] == "ok" and result["sections"]
    assert len(service.fetcher.calls) == 2 and result["limits"]["logical_fetch_calls"] == 2
    assert not result["failed_urls"]
    assert result["discovery"]["recovered_scope_checks"][0]["recovered_via_registered_scope"]
    assert result["pages"][0]["final_url"] == second
    exact_sections(result, service)


async def test_r2_admission_alias_survives_strict_research_and_context_docs(make):
    root = "https://admission.snu.ac.kr/undergraduate/"
    target = root + "synthetic-guide.md"
    raw = "# 2027학년도 수시모집 안내\n\n수시모집 안내는 전형별 지원자격과 제출 서류를 안내합니다. 수시 전형별 기준을 확인하세요.".encode()
    service = make([])
    service.fetcher.routes[target] = FetchResult(target, raw, "text/markdown", 200, {})
    for method in (service.research_web, service.query_docs):
        result = await method("모집요강", site="snu-admissions", urls=[target], context="수시")
        assert result["sections"]
        assert "모집요강" in result["sections"][0]["matched_terms"]
        exact_sections(result, service)


async def test_r2_rejected_body_does_not_promote_metadata_to_body_status(make):
    service = make([("meta", "CultureFilm", "unused"), ("wrong", "CultureFilm", GYM)])
    raw = b'<html><head><script type="application/ld+json">{"@type":"Movie","name":"CultureFilm"}</script></head><body></body></html>'
    service.fetcher.routes[url("meta")] = response("meta", raw, "text/html")

    async def search(*args, **kwargs):
        return {"status": "ok", "results": [
            {"url": url(name), "title": "CultureFilm", "snippet": "CultureFilm collection"} for name in ("meta", "wrong")]}

    service.discovery.search = search
    result = await service.research_web("CultureFilm", max_pages=2)
    assert result["status"] == "metadata_only"
    assert result["sections"] and all(section["evidence_kind"] == "metadata_observation" for section in result["sections"])
    assert result["rejected_pages"]


async def test_r2_docs_preserve_rejected_candidate_counts_without_reporting_provider_error(make):
    service = make([("gym", "랫풀다운 운동", GYM)])

    async def mapping(*args, **kwargs):
        return {"entries": [{"url": url("gym"), "title": "랫풀다운 운동", "description": GYM * 3}],
            "truncated": False, "discovery": {"requests": 0, "errors": [], "limits_reached": []}}

    service.devdocs._mapping = mapping
    result = await service.query_docs("사회 운동", root_url="https://intent.example.test/")
    assert result["status"] == "no_aligned_candidates"
    assert result["intent_diagnostics"]["candidate_filter"]["total"] == 1
    assert result["intent_diagnostics"]["candidate_filter"]["deprioritized_partial_term"] == 1
    assert result["intent_diagnostics"]["candidate_filter"]["skipped_partial_term"] == 0
    assert len(service.fetcher.calls) == 1 and result["rejected_pages"]


async def test_r2_specific_document_failure_is_preserved(make):
    service = make([])
    service.fetcher.routes[url("encrypted")] = DocumentParseError("Encrypted document unsupported", code="encrypted_document")
    result = await service.research_web("사회 운동", urls=[url("encrypted")])
    assert any(row.get("error_code") == "encrypted_document_unsupported" for row in result["failed_urls"])


async def test_r3_partial_meaning_discovery_does_not_automatically_archive(make):
    service = make([("partial", "근력 운동 역사", "# 근력 운동 역사\n\n근력 운동의 역사와 신체 활동을 설명합니다.")])
    result = await service.research_web("사회 운동 역사")
    assert result["status"] == "partial" and result["sections"]
    assert result["pages"][0]["intent_alignment"]["support_level"] == "weak_unverified"
    assert not result["pages"][0]["archive_saved"] and archive_count(service) == 0
    assert result["intent_diagnostics"]["caller_handoff"]["verification_required"]


async def test_r3_overlong_provider_query_requests_refinement_without_discovery_or_fetch(make):
    service = make([])
    calls = []

    async def discovery(*args, **kwargs):
        calls.append((args, kwargs))
        raise AssertionError("Overlong query must not be sent")

    service.discovery.search = discovery
    query = "사회 운동 " * 90
    result = await service.research_web(query)
    assert result["query"] == query and result["status"] == "needs_query_refinement"
    assert not calls and not service.fetcher.calls and archive_count(service) == 0
    assert all(not row["request_attempted"] for row in result["discovery"]["providers"])
    assert result["intent_diagnostics"]["query_refinement_required"]


async def test_r3_provider_whitespace_is_folded_without_changing_original_query(make):
    service = make([("social", "사회 운동", SOCIAL)])
    result = await service.research_web(" 사회\n운동\t ")
    assert result["query"] == " 사회\n운동\t "
    assert result["discovery"]["providers"][0]["effective_query"] == "사회 운동"
    assert result["sections"]


async def test_r3_long_known_url_query_keeps_2000_character_reader_contract(make):
    service = make([("social", "사회 운동", SOCIAL)])
    query = "사회 운동 " * 90
    result = await service.research_web(query, urls=[url("social")])
    assert result["sections"] and result["query"] == query
    assert result["status"] != "needs_query_refinement"
    assert len(service.fetcher.calls) == 1


async def test_r2_long_nfd_aliased_excerpt_keeps_original_offsets(make):
    body = "# Historical notes\n\n" + "보존된 부록의 설명입니다. " * 280
    body += unicodedata.normalize("NFD", "사회 운동은 시민의 집합행동입니다. 이 개념은 신체 운동을 뜻하지 않습니다. 수치는 17.5입니다.")
    body += " 추가 설명입니다." * 80
    service = make([("nfd", "사회 운동", body)])
    result = await service.research_web("사회 운동의", urls=[url("nfd")], max_chars_per_section=500)
    assert result["sections"]
    assert "사회 운동은" in unicodedata.normalize("NFC", result["sections"][0]["text"])
    exact_sections(result, service)
