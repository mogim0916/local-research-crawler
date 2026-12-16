"""A directory can answer a question about links, not the linked policy."""

from hashlib import sha256

import pytest

from local_crawler.config import Settings
from local_crawler.extraction import extract_html_page
from local_crawler.network import FetchResult
from local_crawler.query_intent import (
    build_query_plan,
    can_excerpt_unverified,
    evaluate_document_alignment,
    section_alignment,
)
from local_crawler.service import CrawlerService
from local_crawler.universal_research import _apply_document_decision
from test_research_intent import Fetcher


URL = "https://guide.example.test/aid"
TOPIC = "한빛대 2031학년도 장학금 신청 기간"
LINKS = ('<ol><li><a href="#dates">장학금 신청 기간</a></li>'
         '<li><a href="#forms">제출 서류</a></li></ol>')
TOC = "<h2>목차</h2>" + LINKS
POINTER = "<p>자세한 일정은 별도 공지문을 확인하세요. 이 페이지는 목차입니다.</p>"
POLICY = "신청은 2월 1일부터 2월 9일까지 가능합니다. 단, 편입생은 2월 19일까지 신청할 수 있습니다."


def article(body):
    return (f'<!DOCTYPE html><html><head><meta charset="utf-8"><title>{TOPIC}</title></head>'
            f'<body><article><h1>{TOPIC}</h1>{body}</article></body></html>').encode()


def page(body):
    return extract_html_page(article(body), URL, content_type="text/html; charset=utf-8")


@pytest.mark.parametrize("body", [
    "<p>장학금 신청 기간은 아래 링크에서 확인하세요.</p>" + LINKS,
    "<p>장학금 신청 기간은 ‘학사 지원’ 메뉴에서 확인하세요.</p>",
    "<p>장학금 신청 기간은 별책에 실려 있습니다.</p>",
    "<p>Scholarship dates are listed in the online supplement.</p>",
    "<p>For scholarship dates, follow the link below.</p>" + LINKS,
    "<p>Read more about the scholarship.</p>",
    TOC + POINTER, LINKS, TOC, "<p>자세한 사항은 아래 링크를 참고하세요.</p>",
    "<h2>목차</h2><ol><li>신청 기간</li><li>제출 서류</li></ol>",
    "<h2>목차</h2><p>신청 기간</p><p>제출 서류</p>",
    "<h2>목차</h2><p>신청 기간<br>제출 서류</p>",
    "<nav>" + TOC + "</nav>",
    "<p>장학금 신청 기간</p>" + LINKS,
    "<p>공지사항 바로가기</p>" + LINKS,
    "<p>아래 링크에서 확인할 수 있습니다.</p>" + LINKS,
    LINKS + "<p>For details, please see the official notice.</p>",
    '<p><a href="/forms">제출 서류</a> | <a href="/dates">신청 기간</a></p>',
    '<p>자세한 사항은 <a href="/notice"><strong>공고문</strong></a>을 확인하세요.</p>',
    '<p>See the <a href="/guide">full guide</a> for details.</p>',
])
def test_generic_html_without_independent_body_cannot_be_promoted(body):
    source = page(body)
    plan = build_query_plan(TOPIC)
    alignment = evaluate_document_alignment(source, plan)
    assert source["quality"]["navigation_only"] is True
    assert not alignment["eligible"] and alignment["reason"] == "navigation_only"
    assert not alignment["positive_body_terms"] and not can_excerpt_unverified(alignment)
    decision = {"choice": "same_sense_relevant", "choice_confidence": .98, "score": 2.5,
                "score_confidence": .98}
    reranked = _apply_document_decision(alignment, decision, source, plan)
    assert not reranked["eligible"] and not can_excerpt_unverified(reranked)


@pytest.mark.parametrize("body", [
    TOC + '<h2 id="dates">일정</h2><p>' + POLICY + '</p><h2 id="forms">양식</h2><p>증명서 제출</p>',
    "<p>Read more about why admission is free.</p>",
    "<p>For members only, follow the link below.</p>",
    "<p>장학금 신청 기간은 7일까지 아래 링크에서 확인하세요.</p>",
    TOC + "<p>입장은 무료입니다.</p>", TOC + "<p>접수 불가</p>", TOC + "<p>일정 미정</p>",
    TOC + "<p>예약제</p>", TOC + "<p>Members only</p>", TOC + "<p>수강 대상은 초등생</p>",
    TOC + "<p>신청</p><p>비공개</p>",
    '<p><a href="/guide">장학금 신청</a>은 받지 않습니다.</p>',
    '<p><a href="/deadline">장학금 신청 기간은 3월 7일까지입니다.</a></p>',
    '<p><a href="/policy">Admission is free.</a></p>',
    '<p>자세한 일정은 추후 공지합니다.</p>',
    '<p><a href="/forms">지원서</a> 제출 필수</p>',
    '<ul><li>주민등록등본</li><li>성적표</li></ul>',
    TOC + '<dl><dt>신청</dt><dd>무료</dd></dl>',
    TOC + '<table><tr><th>마감일</th><td>2월 9일</td></tr></table>',
    TOC + '<ul><li>재학생만 신청 가능</li><li>중복 신청 금지</li></ul>',
])
def test_independent_material_survives_even_if_short_or_adjacent_to_links(body):
    source = page(body)
    assert not source["quality"].get("navigation_only")
    alignment = evaluate_document_alignment(source, build_query_plan(TOPIC))
    assert not alignment.get("navigation_only"), source["markdown"]


@pytest.mark.parametrize("index", [
    "## 목차\n\n- [장학금 신청 기간](#dates)\n- [제출 서류](#forms)",
    "## Table of contents\n\n1. Scholarship applications\n2. Eligibility",
    "[장학금 신청 기간](/dates)\n\n[제출 서류](/forms)",
    "## 관련 링크\n\n[장학금 신청 기간](/dates) · [제출 서류](/forms)",
    "## On this page\n\n[Scholarship applications](#dates)\n\nRead more.",
    "## 目次\n\n- [申請期間](#dates)\n- [必要書類](#forms)",
    "## 目录\n\n- [申请时间](#dates)\n- [申请材料](#forms)",
    "자세한 사항은 공지문을 확인하세요.",
])
def test_markdown_index_document_and_separate_index_section(index):
    plan = build_query_plan(TOPIC)
    content = f"# {TOPIC}\n\n{index}"
    alignment = evaluate_document_alignment({"markdown": content}, plan)
    assert not alignment["eligible"] and not can_excerpt_unverified(alignment)
    mixed = {"markdown": content + "\n\n## 지원 일정\n\n" + POLICY}
    accepted = evaluate_document_alignment(mixed, plan)
    assert accepted["eligible"]
    assert not section_alignment(index, [TOPIC], plan, accepted)["eligible"]
    assert section_alignment(POLICY, [TOPIC], plan, accepted)["eligible"]


@pytest.mark.parametrize("navigation", [
    "목차", "자료 목록", "공식 기록", "공고 링크", "table of contents", "list of links", "official records",
])
def test_requests_for_navigation_are_distinct_from_policy_questions(navigation):
    src = page(TOC + POINTER)
    assert evaluate_document_alignment(src, build_query_plan(f"{TOPIC} {navigation}"))["eligible"]


def test_navigation_never_overrides_an_explicit_constraint():
    src = page(TOC + POINTER)
    assert not evaluate_document_alignment(src, build_query_plan(TOPIC + " 목차 말고 본문"))["eligible"]
    assert not evaluate_document_alignment(src, build_query_plan(TOPIC, must_include=["제출 서류"]))["eligible"]
    assert evaluate_document_alignment(
        src, build_query_plan(TOPIC + " 목차", must_include=["미제공"]))["reason"] == "missing_must_include"
    mismatch = build_query_plan(TOPIC.replace("2031", "2032") + " 목차")
    assert evaluate_document_alignment(src, mismatch)["reason"] == "scope_mismatch"


def test_cached_flattened_index_and_official_record_are_not_interchangeable():
    flat = f"{TOPIC}\n목차\n장학금 신청 기간\n제출 서류\n자세한 일정은 별도 공지문을 확인하세요. 이 페이지는 목차입니다."
    article = {"title": TOPIC, "markdown": flat}
    plan = build_query_plan(TOPIC)
    assert not evaluate_document_alignment(article, plan)["eligible"]
    for kind in ("collection_record", "metadata_observation"):
        assert evaluate_document_alignment(dict(article, content_kind=kind), plan)["eligible"]


@pytest.fixture
async def service(tmp_path):
    service = CrawlerService(
        Settings(db_path=tmp_path / "test.db", document_root=tmp_path / "docs", app_mcp="off",
                 decisions_api="off"), fetcher=Fetcher({}))

    async def search(query, **kwargs):
        return {"status": "ok", "effective_query": query, "results": [
            {"url": url, "title": TOPIC, "snippet": "search metadata"} for url in service.fetcher.routes]}

    service.discovery.search = search
    try:
        yield service
    finally:
        await service.aclose()


def add(service, raw, *, url=URL, mime="text/html"):
    service.fetcher.routes[url] = FetchResult(url, raw, mime + "; charset=utf-8", 200, {}, len(raw), len(raw))


async def test_discovered_index_is_not_archived_as_policy_direct_read_still_reopens(service):
    raw = article(TOC + POINTER)
    add(service, raw)
    discovered = await service.research_web(TOPIC, sources=["web"])
    direct = await service.research_web(TOPIC, urls=[URL])
    cached = await service.research_web(TOPIC, urls=[URL])
    assert len(service.fetcher.calls) == 2 and cached["pages"][0]["cached"]
    for response, saved in [(discovered, False), (direct, True), (cached, True)]:
        assert not response["sections"] and not response["unverified_excerpts"]
        assert response["limits"]["pages_accepted"] == 0
        handoff = response["intent_diagnostics"]["caller_handoff"]
        assert handoff["evidence_counts"]["source_passages"] == 0
        assert handoff["next_if_needed"] == "disclose_limits"
        assert "navigation" in handoff["action_hint"].lower()
        assert "cite" not in handoff["action_hint"]
        assert not {"scrape_url", "research_web"}.intersection(handoff["suggested_next_tools"])
        p, = response["pages"]
        assert p["evidence_kind"] == "metadata_observation"
        assert p["raw_sha256"] == sha256(raw).hexdigest()
        assert p["archive_saved"] is saved and ("read_archive_hint" in p) is saved
        if saved:
            assert p["read_archive_hint"] == {"url": URL, "offset": 0, "expected_content_sha256": p["content_sha256"]}
    assert not discovered["pages"][0]["raw_original_stored"]
    reading = service.read_archive(**p["read_archive_hint"])
    assert reading["content_sha256"] == p["content_sha256"] == sha256(reading["markdown"].encode()).hexdigest()
    assert "별도 공지문" in reading["markdown"]
    assert len({result["pages"][0]["content_sha256"] for result in (discovered, direct, cached)}) == 1


async def test_explicit_index_query_returns_the_requested_labels_as_metadata(service):
    add(service, article(TOC))
    response = await service.research_web(TOPIC + " 목차", urls=[URL])
    handoff = response["intent_diagnostics"]["caller_handoff"]
    assert handoff["evidence_counts"]["source_passages"] == 0
    assert handoff["evidence_counts"]["metadata_observation"] > 0
    assert "navigation" in handoff["action_hint"].lower()
    section = response["sections"][0]
    assert "신청 기간" in section["text"] and section["evidence_kind"] == "metadata_observation"
    reading = service.read_archive(**section["read_archive_hint"])
    assert reading["markdown"].startswith(section["text"])


@pytest.mark.parametrize("notice,question", [
    ("장학금 신청 기간은 학사 소식 메뉴에서 확인하세요.", "장학금 신청 기간은 어느 메뉴에서 확인하나요?"),
    ("장학금 신청 기간에 대한 문의가 접수됐습니다.", "장학금 신청 기간에 대한 문의가 접수됐나요?"),
])
async def test_direct_read_preserves_notice_and_cache_without_implying_the_answer(service, notice, question):
    raw = article(f"<p>{notice}</p><p>한빛대는 행사장에 안내판 14개를 설치했습니다.</p>")
    add(service, raw)
    result = await service.research_web(TOPIC, urls=[URL])
    assert not result["sections"] and not result["unverified_excerpts"]
    handoff = result["intent_diagnostics"]["caller_handoff"]
    assert handoff["evidence_counts"]["source_passages"] == 0
    assert handoff["next_if_needed"] == "disclose_limits"
    (page,) = result["pages"]
    assert page["raw_sha256"] == sha256(raw).hexdigest()
    stored = service.read_archive(**page["read_archive_hint"])
    assert notice in stored["markdown"] and "14개" in stored["markdown"]
    assert stored["content_sha256"] == sha256(stored["markdown"].encode()).hexdigest()

    followup = await service.research_web(question, urls=[URL])
    assert followup["pages"][0]["cached"] and len(service.fetcher.calls) == 1
    (section,) = followup["sections"]
    assert notice in section["text"] and section["content_sha256"] == stored["content_sha256"]
    assert section["text"] == stored["markdown"][slice(*section["char_range"])]
    assert service.read_archive(**section["read_archive_hint"])["markdown"].startswith(section["text"])


async def test_actual_body_wins_single_slot_and_exact_saved_offsets(service):
    add(service, article(TOC + POINTER))
    body = TOC + '<h2 id="dates">일정</h2><p>' + POLICY + '</p><h2 id="forms">양식</h2><p>정부기관 증명서 제출</p>'
    add(service, article(body), url=URL + "-actual")
    response = await service.research_web(TOPIC, sources=["web"], max_sections=1)
    section, = response["sections"]
    assert section["url"] == URL + "-actual" and POLICY in section["text"]
    assert response["intent_diagnostics"]["caller_handoff"]["evidence_counts"]["source_passages"] == 1
    assert "cite" in response["intent_diagnostics"]["caller_handoff"]["action_hint"]
    reading = service.read_archive(**section["read_archive_hint"])
    assert reading["markdown"].startswith(section["text"])
    assert section["content_sha256"] == reading["content_sha256"]


async def test_separate_markdown_index_does_not_win_the_only_slot(service):
    query = "Scholarship applications"
    text = (f"# {query}\n\n## Table of contents\n\n- [{query}](#dates)\n- [{query} forms](#forms)"
            f"\n\n## Dates\n\n{query} close on 9 February. Transfers may apply until 19 February.")
    add(service, text.encode(), mime="text/markdown")
    result = await service.research_web(query, urls=[URL], max_sections=1, save_to_archive=False)
    section, = result["sections"]
    assert "9 February" in section["text"] and "Table of contents" not in section["text"]
    start, end = section["char_range"]
    assert section["text"] == text[start:end]
    assert not section["archive_saved"] and "read_archive_hint" not in section
