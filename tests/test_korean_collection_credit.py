"""A creator lead only changes the read order. The article has to match independently."""

from hashlib import sha256
import unicodedata

import pytest

from local_crawler._korean_institution import record_mismatch
from local_crawler.decision_rerank import HARD_REJECT_REASONS
from local_crawler.extraction import extract_html_page
from local_crawler.network import FetchResult
from local_crawler.query_intent import (
    build_query_plan, can_excerpt_unverified, evaluate_document_alignment,
    rank_web_candidates, select_candidates_for_read,
)
from test_korean_institutional_reading import ART, collection, ranks, service_with, unchanged
from test_korean_public_detail import URL, WORK_QUERY, document
from test_research_intent import archive_count, exact_sections, make as make


def item(artist="이희연", work="구름결"):
    # Both names can occur in an article about just one artist's work.
    mention = "이아름의 제자인 작가는" if artist == "이희연" else "작가는"
    return (document().decode().replace("해담전시관", "해담미술관")
            .replace("이아름", artist).replace("구름결", work)
            .replace("작가는", mention).encode())


@pytest.mark.parametrize("query", [
    WORK_QUERY, WORK_QUERY.replace("이아름", "이아름의"),
    WORK_QUERY.replace("이아름 작품 구름결", "작가 이아름의 작품 〈구름결〉"),
    WORK_QUERY.replace("이아름 작품 구름결", "이아름 작가의 작품 ‘구름결’"),
    WORK_QUERY.replace("이아름 작품 구름결", "이아름의 “구름결”"),
    WORK_QUERY.replace("이아름 작품 구름결", "이아름의 《구름결》 작품"),
    WORK_QUERY.replace("해담미술관의 ", ""),
    unicodedata.normalize("NFD", WORK_QUERY.replace("이아름", "‘이아름’의")),
])
def test_attributed_namesake_or_sequel_is_not_evidence(query):
    plan = build_query_plan(query)
    for raw, reason in ((item(), "record_artist_mismatch"), (item("이아름", "구름결 2"), "record_title_mismatch")):
        page = extract_html_page(raw, URL)
        alignment = evaluate_document_alignment(page, plan)
        assert not alignment["eligible"] and not can_excerpt_unverified(alignment)
        assert alignment["reason"] == reason and reason in HARD_REJECT_REASONS
    assert evaluate_document_alignment(extract_html_page(item("이아름"), URL), plan)["eligible"]


@pytest.mark.parametrize("query", [
    "작가 김미정의 작품 〈연못과 나무〉에 어떤 물감이 쓰였나요?",
    "새빛박물관 김미정 작품 연못과나무 2에는 어떤 물감이 쓰였나요?",
])
def test_unknown_and_incidental_attributions_are_not_artist_conflicts(query):
    work = "연못과 나무" if "〈" in query else "연못과나무 2"
    page = {"source_unit": {"type": "collection_item", "record_title": work}, "authors": ["신겨울"]}
    for heading, prose in (
        ("신겨울", f"김미정의 작품 〈{work}〉를 소개합니다."),
        ("신겨울", f"신겨울의 작품 〈여름날〉도 있습니다. 여기서는 〈{work}〉를 소개합니다."),
        ("신겨울", f"신겨울의 작품 〈{work}〉이 아닙니다."),
        ("작자미상", f"작자미상의 설치 작품 〈{work}〉가 있다."),
    ):
        page["markdown"] = f"### {heading} | {work} | 1999\n\n{prose}"
        assert record_mismatch(query, page) is None
    page["markdown"] = f"### 신겨울 | {work} | 1999\n\n신겨울의 작품 〈{work}〉를 소개합니다."
    assert record_mismatch(query, page) == "record_artist_mismatch"


def test_a_label_identifies_the_work_when_the_heading_reverses_title_and_creator():
    raw = item("남궁진의").decode().replace("남궁진의 | 구름결 | 2007", "구름결|남궁진의|2007")
    page = extract_html_page(raw.encode(), URL)
    assert record_mismatch(WORK_QUERY, page) == "record_artist_mismatch"
    assert record_mismatch(WORK_QUERY.replace("이아름", "남궁진의"), page) is None
    assert record_mismatch(WORK_QUERY.replace("이아름", "남궁진의의"), page) is None


@pytest.mark.parametrize("title", ["구름결 2", "구름결 II", "구름결 Ⅱ", "〈구름결 연작〉"])
def test_numbered_and_quoted_sequels_do_not_use_the_predecessor(title):
    page = extract_html_page(item("이아름"), URL)
    assert record_mismatch(WORK_QUERY.replace("구름결", title), page) == "record_title_mismatch"


@pytest.mark.parametrize("subject", [
    "이아름 작품 소개에는", "이아름의 작품 설명문에는", "이아름 작품 〈구름결〉과 〈구름판〉 비교",
    "이아름 작품 구름결이 아닌 자료", "이아름의 작품 빛누리 말고 구름결에는",
    "이아름의 작품 〈구름결》에는", "작자미상의 작품 구름결에는", "전시회의 작품 구름결에는",
    "작품 〈구름결〉의 작가는 누구인가요?", "작품 구름결에는", "작가 미상의 작품 구름결에는",
])
def test_ambiguous_or_nonidentifying_question_does_not_invent_a_conflict(subject):
    assert record_mismatch("해담미술관의 " + subject, extract_html_page(item(), URL)) is None


@pytest.mark.parametrize("subject", [
    "윤초롱의 작품 빛누리에는", "작가 윤초롱의 작품 빛누리에서는",
    "윤초롱 작가의 작품 〈빛누리〉에도", "윤초롱의 〈빛누리〉 작품에는",
    "소장 윤초롱의 작품 “빛누리”에는", "작가 “윤초롱”의 작품 〈빛누리〉에는",
    *[f"윤초롱 작품 {left}빛누리{right}에는" for left, right in ("〈〉", "《》", "「」", "『』", "‘’", "“”", '""', "''")],
])
def test_title_delimiters_do_not_change_the_read_budget_or_recovery_order(subject):
    plan = build_query_plan(ART.replace("윤초롱 작품 빛누리에는", subject))
    ranked, _ = rank_web_candidates(collection(), plan)
    assert ranks(select_candidates_for_read(ranked, 3)) == [1, 2, 3]
    assert ranks(select_candidates_for_read(ranked, 3, plan=plan)) == [1, 2, 4]
    assert ranks(select_candidates_for_read(ranked, 5, plan=plan, initial_pages=3)) == [1, 2, 4, 3, 5]


QUOTED = ART.replace("빛누리", "“빛누리”")


def test_separately_delimited_credits_in_the_lead_titles_still_name_the_pair():
    rows = collection()
    rows[1]["title"] = "‘윤초롱’의 〈빛누리〉 비평"
    rows[2]["title"] = "윤초롱의 《빛누리》 여울미술관 전시회"
    plan = build_query_plan(QUOTED)
    ranked, _ = rank_web_candidates(rows, plan)
    assert ranks(select_candidates_for_read(ranked, 3, plan=plan)) == [1, 2, 4]


@pytest.mark.parametrize("title", [
    "윤초롱 빛누리 2 여울미술관 전시회", "윤초롱 빛누리 연작 여울미술관 전시회",
    "윤초롱 빛누리판 여울미술관 전시회", "윤초롱 빛누리 Ⅱ 여울미술관 전시회",
    "윤초롱 별누리 여울미술관 전시회", "‘윤초롱 빛누리’ 여울미술관 전시회",
])
def test_a_related_work_does_not_release_the_last_read_slot(title):
    rows = collection()
    rows[2]["title"] = title
    unchanged(rows, QUOTED)


def test_another_named_work_in_the_biography_keeps_the_original_order():
    rows = collection()
    rows[3]["snippet"] += " ‘별누리’를 발표했다."
    unchanged(rows, QUOTED)


@pytest.mark.parametrize("hints", [
    {"must_include": ["나무판"]}, {"exclude_terms": ["전시회"]}, {"context": "작품"},
    {"scoped": True}, {"entity_type": "art_heritage"}, {"aliases": {"나무판": ["목판"]}},
])
def test_a_quoted_title_does_not_override_constraints(hints):
    unchanged(collection(), QUOTED, **hints)


@pytest.mark.parametrize("query", [ART.replace("윤초롱", "윤초롱의"), ART.replace("빛누리", "〈빛누리〉"), QUOTED])
async def test_reading_a_named_institution_still_requires_the_credited_artist(make, request, query):
    for artist in ("윤초롱", "신겨울"):
        rows = collection()
        service = service_with(make, rows, request)
        url = rows[3]["url"]
        raw = (item(artist, "빛누리").decode().replace("해담", "여울")
               .replace("유리 조각 2,047개", "나무판 106장").encode())
        service.fetcher.routes[url] = FetchResult(url, raw, "text/html;charset=utf-8", 200, {}, len(raw), len(raw))
        result = await service.research_web(query, max_read_attempts=6)
        service.discovery._search_ddgs.assert_awaited_once_with(query, 12)
        assert [u for u, _ in service.fetcher.calls] == [rows[i]["url"] for i in (0, 1, 3)]
        assert result["limits"]["candidate_reads"] == result["limits"]["logical_fetch_calls"] == 3
        if artist == "윤초롱":
            section, = result["sections"]
            assert section["url"] == url and "나무판 106장" in section["text"]
            assert section["raw_sha256"] == sha256(raw).hexdigest()
            assert archive_count(service) == 1
            exact_sections(result, service)
        else:
            assert archive_count(service) == 0
            assert not result["sections"]
            assert all(e["url"] != url for e in result["unverified_excerpts"])
            page, = [p for p in result["pages"] if p["url"] == url]
            assert page["intent_alignment"]["reason"] == "record_artist_mismatch"
            assert "record_artist_mismatch" in result["intent_diagnostics"]["caller_handoff"]["reasons"]


async def test_explicit_capture_is_preserved_and_reassessed_without_refetch(make):
    service = make([])
    raw = item()
    service.fetcher.routes[URL] = FetchResult(URL, raw, "text/html;charset=utf-8", 200, {}, len(raw), len(raw))
    held = await service.research_web(WORK_QUERY, urls=[URL])
    assert held["pages"][0]["archive_saved"] and not held["sections"] and not held["unverified_excerpts"]
    assert held["pages"][0]["intent_alignment"]["reason"] == "record_artist_mismatch"
    matched = await service.research_web(WORK_QUERY.replace("이아름", "이희연"), urls=[URL])
    assert matched["pages"][0]["cached"] and len(service.fetcher.calls) == 1
    section, = matched["sections"]
    assert section["raw_sha256"] == sha256(raw).hexdigest()
    assert section["content_sha256"] == held["pages"][0]["content_sha256"]
    exact_sections(matched, service)
