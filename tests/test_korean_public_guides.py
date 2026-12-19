"""A specific Korean guide may replace one covered lead, never validate a body."""

from copy import deepcopy

import pytest

from local_crawler.query_intent import build_query_plan, rank_web_candidates, select_candidates_for_read
from test_korean_institutional_reading import ART, collection, leads, ranks, service_with, unchanged
from test_research_intent import archive_count, make as make


CARD = "마루기록관에서 자료 열람증을 만드는 방법은 어떻게 안내하나요?"
HALL = "가람박물관 영상실의 상영 프로그램은 어디에서 소개하나요?"


def cards():
    return leads([
        ("daily.example.test/one", "마루기록관 열람증 신청 방법", "자료실을 방문했습니다."),
        ("other.example.test/two", "마루기록관 열람증 신청 방법", "자료집 이야기입니다."),
        ("daily.example.test/three", "마루기록관 열람증 신청 방법", "자료 열람을 신청합니다."),
        ("archive.go.kr/guide", "마루기록관 > 기록관 이용 > 이용안내 > 열람증 발급",
         "마루기록관에 오신 것을 환영합니다. 열람증 수령 시 본인 확인을 합니다."),
        ("archive.go.kr/loans", "마루기록관 > 기록관 이용 > 대출 방법", "안녕하세요."),
    ])


def halls():
    return leads([
        ("weekly.example.test/one", "가람박물관 영상실 상영 시간", "영화가 좋아서 찾아갔습니다."),
        ("other.example.test/two", "가람박물관 영상실 프로그램", "처음 보는 단편입니다."),
        ("daily.example.test/three", "가람박물관 영상실 방문기", "가람박물관을 소개합니다."),
        ("museum.go.kr/guide", "전시 안내 | 영상실",
         "가람박물관 영상실 영상실은 우리 고장의 역사를 다룬 영화를 관람할 수 있는 공간입니다."),
        ("museum.go.kr/place", "전시 안내 | 영상실별관", "가람박물관 체험 일정 안내입니다."),
    ])


@pytest.mark.parametrize("term", [
    "‘색면회화’라는 예술 형식", "“빛그림”이라는 조형 기법", "'혼합 매체'라는 표현 기법",
])
def test_a_delimited_method_in_the_creators_biography_is_not_a_work_title(term):
    rows = collection()
    rows[3]["snippet"] = f"윤초롱 (1900–1975)은 {term}을 개척한 작가이다. 활발히 활동했다."
    plan = build_query_plan(ART)
    ranked, _ = rank_web_candidates(rows, plan)
    assert ranks(select_candidates_for_read(ranked, 3)) == [1, 2, 3]
    assert ranks(select_candidates_for_read(ranked, 3, plan=plan)) == [1, 2, 4]


@pytest.mark.parametrize("term", [
    "‘연못’이라는 작품", "‘연못’이라는 설치물", "〈연못〉이라는 예술 형식",
    "‘색면회화”라는 예술 형식", "‘색면회화’라는 예술 형식과 ‘연못’",
])
def test_the_exception_cannot_hide_another_work_or_broken_quotes(term):
    rows = collection()
    rows[3]["snippet"] = f"윤초롱은 {term}을 개척한 작가이다."
    unchanged(rows, ART)


@pytest.mark.parametrize("tail", ["동명이인의 정보입니다.", "열람 불가", "접근 거부", "기사 제목", "‘별누리’ 출품"])
def test_a_quoted_method_does_not_override_an_ambiguous_or_unavailable_record(tail):
    rows = collection()
    rows[3]["snippet"] = "윤초롱은 ‘색면회화’라는 예술 형식을 연구한 작가이다. " + tail
    unchanged(rows, ART)


@pytest.mark.parametrize("pool, query, topic, replacement, description", [
    (cards, "마루기록관에서 자료 회원카드를 발급받는 절차를 알려주세요.", "열람증", "회원카드",
     "마루기록관 회원카드 발급 신청은 안내 창구에서 합니다."),
    (halls, "가람박물관 창작홀의 상영 프로그램은 어디서 확인할 수 있나요?", "영상실", "창작홀",
     "가람박물관 창작홀에서는 다양한 영상을 감상할 기회를 제공합니다."),
])
def test_other_topics_and_request_forms(pool, query, topic, replacement, description):
    rows = pool()
    for row in rows:
        row["title"] = row["title"].replace(topic, replacement).replace("방법", "절차")
    rows[3]["snippet"] = description
    plan = build_query_plan(query)
    ranked, _ = rank_web_candidates(rows, plan)
    assert ranks(select_candidates_for_read(ranked, 3)) == [1, 2, 3]
    assert ranks(select_candidates_for_read(ranked, 3, plan=plan)) == [1, 2, 4]


@pytest.mark.parametrize("query, pool", [(CARD, cards), (HALL, halls)])
@pytest.mark.parametrize("provider", ["ddgs", "searxng"])
def test_guide_uses_only_a_covered_slot_and_keeps_recovery_order(query, pool, provider):
    plan = build_query_plan(query)
    rows = [dict(row, source_engine=provider) for row in pool()]
    ranked, _ = rank_web_candidates(rows, plan)
    original = deepcopy(ranked)
    before = ranks(select_candidates_for_read(ranked, len(rows)))
    assert before == [1, 2, 3, 4, 5]
    for limit in (1, 2, len(rows)):
        assert ranks(select_candidates_for_read(ranked, limit, plan=plan)) == before[:limit]
    assert ranks(select_candidates_for_read(ranked, 3, plan=plan)) == [1, 2, 4]
    assert ranks(select_candidates_for_read(ranked, 5, plan=plan, initial_pages=3)) == [1, 2, 4, 3, 5]
    for row in ranked:
        row.pop("selection_reason")
    assert ranked == original


@pytest.mark.parametrize("query, pool", [(CARD, cards), (HALL, halls)])
async def test_one_search_three_reads_and_no_evidence_from_a_mismatched_guide(make, request, query, pool):
    rows = pool()
    service = service_with(make, rows, request)
    result = await service.research_web(query)
    service.discovery._search_ddgs.assert_awaited_once_with(query, 12)
    assert [u for u, _ in service.fetcher.calls] == [rows[i]["url"] for i in (0, 1, 3)]
    assert result["limits"]["candidate_reads"] == result["limits"]["logical_fetch_calls"] == 3
    assert not result["sections"] and not archive_count(service)


@pytest.mark.parametrize("query, pool", [(CARD, cards), (HALL, halls)])
@pytest.mark.parametrize("hints", [
    {"context": "저녁"}, {"must_include": ["문화"]}, {"exclude_terms": ["신청"]},
    {"entity_type": "place"}, {"scoped": True}, {"aliases": {"열람증": ["출입증"]}},
])
def test_a_guide_cannot_override_explicit_constraints(query, pool, hints):
    unchanged(pool(), query, **hints)


@pytest.mark.parametrize("query, pool", [(CARD, cards), (HALL, halls)])
@pytest.mark.parametrize("addition", [" 비교", " 말고", " 아닌", " 2027년", " 여름박물관", " 없이"])
def test_a_guide_cannot_fill_a_more_specific_or_ambiguous_request(query, pool, addition):
    unchanged(pool(), query.rstrip("?") + addition)


@pytest.mark.parametrize("query, pool", [(CARD, cards), (HALL, halls)])
@pytest.mark.parametrize("field, value", [
    ("url", "https://museum.go.kr.example.test/guide"),
    ("url", "https://museum.go.kr/guide?link=https%3A%2F%2Fother.test"),
    ("url", "https://museum.go.kr/news/article/123"),
    ("url", "https://news.museum.go.kr/features"),
    ("source_engine", "openai_web_search"), ("title_generated", True),
    ("snippet", ""), ("snippet", "해오름박물관 열람증과 영상실을 함께 설명합니다."),
])
def test_a_suffix_title_or_mention_alone_is_not_enough(query, pool, field, value):
    rows = pool()
    rows[3][field] = value
    unchanged(rows, query)


@pytest.mark.parametrize("query, pool", [(CARD, cards), (HALL, halls)])
@pytest.mark.parametrize("text", [
    " 보도자료입니다.", " 현재 운영하지 않습니다.", " 다른 박물관과 비교합니다.",
    " 미제공", " 여름박물관에서 제공합니다.", " 이용 불가", " 신청이 중단되었습니다.", " 접근 거부",
])
def test_articles_conflicting_attributions_or_denials_keep_the_old_order(query, pool, text):
    rows = pool()
    rows[3]["snippet"] += text
    unchanged(rows, query)


@pytest.mark.parametrize("query, pool", [(CARD, cards), (HALL, halls)])
@pytest.mark.parametrize("index", [0, 1, 2, 3])
def test_stopped_addresses_do_not_release_or_receive_a_slot(query, pool, index):
    rows = pool()
    unchanged(rows, query, read_stop=lambda url: url == rows[index]["url"])


@pytest.mark.parametrize("query, pool", [(CARD, cards), (HALL, halls)])
def test_two_qualifying_guides_leave_the_order_unchanged(query, pool):
    rows = pool()
    rows[4] = dict(rows[3], url="https://more.go.kr/service", provider_local_rank=5)
    unchanged(rows, query)


@pytest.mark.parametrize("pool, query, index, changes", [
    (cards, CARD, 2, {"url": "https://another.example.test/guide"}),
    (cards, CARD, 3, {"title": "마루기록관 > 보도자료 > 열람증 발급"}),
    (cards, CARD, 3, {"title": "동마루기록관 > 이용 안내 > 열람증 발급"}),
    (cards, CARD, 3, {"title": "마루기록관 > 이용 안내 > 열람증 재발급"}),
    (cards, CARD, 3, {"snippet": "마루기록관 열람증발급소의 휴관일을 안내합니다."}),
    (cards, CARD, 3, {"snippet": "마루기록관 열람증 도안 전시를 개최합니다."}),
    (cards, CARD, 3, {"snippet": "마루기록관 열람증 안내입니다. 주차권은 현장에서 발급합니다."}),
    (cards, CARD, 3, {"snippet": "마루기록관 열람증 반납 방법을 안내합니다."}),
    (cards, CARD.replace("만드는", "반납하는"), 3, {}),
    (halls, HALL, 2, {"title": "가람박물관 영상실 상영 프로그램"}),
    (halls, HALL, 3, {"title": "전시 안내 | 영상실별관"}),
    (halls, HALL, 3, {"title": "관람 후기 | 영상실"}),
    (halls, HALL, 3, {"snippet": "가람박물관 영상실별관은 영화를 소개합니다."}),
    (halls, HALL, 3, {"snippet": "가람박물관 영상실은 새 건물로 이전했습니다."}),
    (halls, HALL, 3, {"snippet": "가람박물관 영상실은 예약이 필요합니다. 별관은 영화를 상영합니다."}),
    (halls, HALL.replace("상영", "교육"), 3, {}),
])
def test_partial_words_wrong_subjects_or_a_useful_last_lead_are_preserved(pool, query, index, changes):
    rows = pool()
    rows[index].update(changes)
    unchanged(rows, query)
