"""Synthetic source leads share the same page budget. Metadata cannot verify a passage."""

from copy import deepcopy
import unicodedata

import pytest

from local_crawler.query_intent import (
    build_query_plan,
    rank_web_candidates,
    select_candidates_for_read,
)
from test_research_intent import archive_count, exact_sections, make as make, response, url


QUERY = "가람시립박물관 목요일 야간 개장 관람시간"
TITLE = "가람시립박물관>관람 정보>관람 안내 - sample.test"
SNIPPET = (
    "관람 안내와 건물의 각종 시설 이용 지침입니다. 입구에서 지도와 대여 물품을 수령해 주세요. "
    "휠체어와 유모차는 나가실 때 돌려주십시오."
)


def candidates(query=QUERY, *, title=TITLE, snippet=SNIPPET, generated=False, **hints):
    rows = [
        {"title": title, "snippet": snippet, "title_generated": generated},
        {"title": f"{query} 방문 후기", "snippet": "개인 기록"},
        {"title": f"{query} 체험기", "snippet": "나의 일기"},
    ]
    for i, row in enumerate(rows, 1):
        row.update(url=url(str(i)), source_engine="ddgs", provider_local_rank=i)
    original = deepcopy(rows)
    ranked, _ = rank_web_candidates(rows, build_query_plan(query, **hints))
    assert rows == original
    return ranked


@pytest.mark.parametrize(("query", "title", "snippet"), [
    (QUERY, TITLE, SNIPPET),
    (unicodedata.normalize("NFD", QUERY), unicodedata.normalize("NFD", TITLE), SNIPPET),
    ("여울중앙도서관의 어린이도서 월요일 대출기간을 알려줘", "여울중앙도서관 › 자료 이용 › 대출 정보",
     "대출을 원하는 분은 회원증을 제시해 주세요. 어린이 자료실은 입구 왼편에 있습니다. 자료실에는 음식물을 반입할 수 없습니다."),
], ids=["guide", "nfd", "library"])
def test_named_guide_keeps_the_provider_slot_only(query, title, snippet):
    assert len(snippet) >= 60
    ranked = candidates(query, title=title, snippet=snippet)
    assert select_candidates_for_read(ranked, 1)[0]["provider_local_rank"] == 2
    first, guide = select_candidates_for_read(ranked, 2)
    assert first["selection_reason"] == "selected_intent_top"
    assert guide["title"] == title and guide["selection_reason"] == "selected_provider_guard"
    assert guide["meta_tier"] == "neutral_meta"
    alignment = guide["intent_alignment"]
    assert alignment["matched_terms"] == [build_query_plan(query).core_terms[0]]
    assert alignment["deprioritized_partial"] and not alignment["metadata_is_body_evidence"]


@pytest.mark.parametrize("changes", [
    {"title": "가람시립박물관"},
    {"title": "가람시립박물관>채용 안내"},
    {"title": "가람시립박물관>관람 정보>채용 안내"},
    {"title": "가람시립박물관>관람객 안내"},
    {"title": "가람시립박물관>특별관람 안내"},
    {"title": "가람시립박물관별관>관람 안내"},
    {"title": "동가람시립박물관>관람 안내"},
    {"title": "관람 안내", "snippet": "가람시립박물관 " + SNIPPET},
    {"snippet": SNIPPET.replace("관람", "관람객")},
    {"query": QUERY.replace("관람시간", "관람차량")},
    {"query": QUERY + " 비교"},
    {"query": QUERY.replace("관람시간", '"관람시간"')},
    {"query": QUERY + " 2026년", "snippet": "2025년 " + SNIPPET},
    {"query": QUERY + " XR2", "snippet": "XR20 " + SNIPPET},
    {"query": QUERY + " C++", "snippet": "Java " + SNIPPET},
    {"query": QUERY + " 원작", "snippet": "영화판 " + SNIPPET},
    {"snippet": "이 글은 관람 안내를 다루지 않습니다. " + SNIPPET},
    {"snippet": "관람 안내 미제공. " + SNIPPET},
    {"snippet": "관람 안내를 제외한 자료입니다. " + SNIPPET},
    {"generated": True},
    {"exclude_terms": ["시설"]},
    {"context": "외국어"},
    {"must_include": ["외국어"]},
])
def test_an_unrelated_or_conflicting_first_hit_stays_demoted(changes):
    ranked = candidates(**changes)
    assert [r["provider_local_rank"] for r in select_candidates_for_read(ranked, 2)] == [2, 3]
    assert next(row for row in ranked if row["provider_rank"] == 0)["meta_tier"] == "demoted_meta"


def test_only_the_first_provider_result_can_keep_the_guard():
    plan = build_query_plan(QUERY)
    guide = {"url": url("guide"), "title": TITLE, "snippet": SNIPPET}
    full = {"url": url("review"), "title": QUERY}
    for rows, prior in (([full, guide], True), ([guide, full], False)):
        ranked, _ = rank_web_candidates(rows, plan, use_provider_prior=prior)
        assert next(row for row in ranked if row["title"] == TITLE)["meta_tier"] == "demoted_meta"


@pytest.mark.parametrize("aligned", [False, True])
async def test_reading_the_guide_still_requires_a_body_match(make, aligned):
    service = make([
        ("guide", TITLE, SNIPPET),
        ("blog", QUERY + " 방문 후기", "첫 번째 일기입니다."),
        ("review", QUERY + " 체험기", "두 번째 일기입니다."),
    ])
    body = ("# 가람시립박물관\n\n목요일 야간 개장 관람시간은 오후 여섯 시부터 밤 아홉 시까지입니다."
            if aligned else "전시실 내부 공사 안내입니다.")
    service.fetcher.routes[url("guide")] = response("guide", body)
    result = await service.research_web(QUERY, max_pages=2)
    assert [link for link, _ in service.fetcher.calls] == [url("blog"), url("guide")]
    assert bool(result["sections"]) is aligned
    assert archive_count(service) == int(aligned)
    if aligned:
        assert result["sections"][0]["url"] == url("guide")
        exact_sections(result, service)
