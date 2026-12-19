"""Offline keyword discovery. A reordered lead is still unread search metadata."""

from copy import deepcopy
from unittest.mock import AsyncMock
import unicodedata

import pytest

from local_crawler.discovery import WebDiscovery
from local_crawler.provider_health import ProviderResult

QUERY = "가람해양박물관의 조류발전 원리"
TITLE = "조류발전 | 가람해양박물관"
DICTIONARY = "국립직물원 자수공예 바늘 매듭법 역할"
ENTRY = "직물사전 : 표제어"
PROSE = "자수공예의 주요 도구는 바늘과 실이다. 매듭법을 익힌 다음에 무늬를 만든다."
FLAG = "named_source_reordered"


def lead(title=TITLE, body="", host="garam.go.kr", path="item"):
    return {"title": title, "body": body, "href": f"https://{host}/{path}"}


def pool(*extras):
    return [lead(f"자료 {i}", host=f"other{i}.example.test") for i in range(1, 4)] + list(extras)


@pytest.fixture
def engine(monkeypatch, request):
    search = WebDiscovery(None)
    monkeypatch.setattr(search, "_health_identity", lambda name: f"{request.node.nodeid}:{name}")
    search._search_ddgs = AsyncMock()
    return search


def ranks(result):
    return [item["provider_local_rank"] for item in result["results"]]


@pytest.mark.parametrize(
    "query, target",
    [
        (QUERY, lead()),
        ("가람해양박물관에서 조류발전 원리를 알려줘", lead("가람해양박물관 > 조류발전 원리")),
        (
            "여울과학백과사전에서 산성비의 배경을 찾아줘",
            lead("산성비 - 여울과학백과사전", host="books.yeoul.ac.kr"),
        ),
        ("한빛생태연구원 산성비 원인", lead("산성비 | 한빛생태연구원", host="lab.re.kr")),
        (
            "가람해양박물관 자료에서 여름철에 갯벌을 찾는 이유를 찾아줄래?",
            lead(
                "갯벌 | 가람해양박물관 어린이박물관", "우리 마을의 갯벌은 다양한 생물의 집입니다."
            ),
        ),
        (DICTIONARY, lead(ENTRY, PROSE)),
        (unicodedata.normalize("NFD", QUERY), lead(unicodedata.normalize("NFD", TITLE))),
    ],
)
async def test_advance_one_delimited_topic_before_cutoff_without_extra_calls(engine, query, target):
    rows = pool(target, dict(target, href=target["href"] + "2"))
    before = deepcopy(rows)
    engine._search_ddgs.return_value = rows
    engine._openai_provider = AsyncMock()
    result = await engine.search(query, limit=3)
    assert ranks(result) == [1, 4, 2]
    engine._search_ddgs.assert_awaited_once_with(query, 3)
    engine._openai_provider.search.assert_not_awaited()
    assert rows == before
    (attempt,) = result["attempts"]
    assert attempt["provider_metadata"][FLAG] is True
    assert attempt["result_count"] == attempt["candidate_counts"]["examined"] == len(rows)
    item = result["results"][1]
    assert item["title"] == target["title"] and item["url"] == target["href"]
    assert item["metadata_only"] and item["content_read"] is False


@pytest.mark.parametrize(
    "query, options",
    [
        ("조류발전 원리", {}),
        ("Garam museum tidal energy", {"language": "ko"}),
        (QUERY, {"language": "en"}),
        (QUERY, {"category": "government"}),
        (QUERY, {"domains": ["example.test", "garam.go.kr"]}),
        (QUERY, {"context": "체험 전시"}),
        (QUERY, {"queries": [QUERY + " 보도자료"]}),
        (QUERY, {"queries": [QUERY + " site:garam.go.kr"]}),
        ('가람해양박물관 "조류발전" 원리', {}),
        (QUERY + " 2024년", {}),
        (QUERY + " XR-2", {}),
        (QUERY + " C++", {}),
        (QUERY + " 원작", {}),
        (QUERY + " 이후", {}),
        (QUERY + " 제외", {}),
        (QUERY + " 비교", {}),
        (QUERY + " 말고", {}),
        (QUERY + " 여울과학관", {}),
        ("가람해양박물관이 아닌 곳의 조류발전 원리", {}),
        ("가람해양박물관과 여울과학관의 조류발전 원리", {}),
    ],
)
async def test_no_reordering_outside_a_single_unqualified_request(engine, query, options):
    engine._search_ddgs.return_value = pool(lead())
    result = await engine.search(query, **options)
    assert ranks(result) == [1, 2, 3, 4]
    assert FLAG not in result["attempts"][0].get("provider_metadata", {})


@pytest.mark.parametrize(
    "target",
    [
        lead(host="garam.kr"),
        lead(host="garam.co.kr"),
        lead(host="garam.go.kr.example.test"),
        lead(host="garamgo.kr"),
        lead(host="example.test", path="garam.go.kr"),
        lead("조류발전 | 여울해양박물관", "가람해양박물관 제공"),
        lead("조류발전", "가람해양박물관 공식 홈페이지입니다."),
        lead("가람해양박물관", "조류발전 원리"),
        lead("조류발전 | 북가람해양박물관"),
        lead("조류발전 | 가람해양박물관장"),
        lead("조류발전 | 가람해양박물관 후기"),
        lead("조류발전 | 가람해양박물관 어린이도서관"),
        lead("조류발전소 | 가람해양박물관"),
        lead("조류발전 | 가람해양박물관", "조류발전 자료 미제공"),
        lead(TITLE, "조류발전 원리를 설명하지 않습니다."),
        lead(TITLE, "조류발전 자료가 없는 글입니다."),
        lead(TITLE, "여울해양박물관 문서를 옮겼습니다."),
        lead(TITLE, "관련 링크 모음 ↗ 조류발전 ↗ 전시 ↗ 예약"),
        lead("채용 공고 | 가람해양박물관", "조류발전 원리"),
        lead("원리 | 가람해양박물관", "조류발전 원리"),
        lead("조류발전 원리 - 가람해양박물관 - 뉴스"),
        lead("조류발전 | 가람해양박물관", host="garam.go.kr", path="link?url=https://other.test"),
    ],
)
async def test_no_credit_from_lookalikes_mentions_partial_words_and_link_lists(engine, target):
    engine._search_ddgs.return_value = pool(target)
    result = await engine.search(QUERY)
    assert ranks(result) == [1, 2, 3, 4]
    assert FLAG not in result["attempts"][0]["provider_metadata"]


@pytest.mark.parametrize(
    "target",
    [
        lead("주제사전 : 표제어", PROSE),
        lead("직물사전 모음 : 표제어", PROSE),
        lead("직물사전 : 채용", PROSE),
        lead(ENTRY, PROSE, host="garam.re.kr"),
        lead(ENTRY, PROSE, host="garam.go.kr.example.test"),
        lead(ENTRY, "자수공예의 역사입니다."),
        lead(ENTRY, PROSE.replace("바늘과", "바늘꽃과")),
        lead(ENTRY, "자수공예 바늘 매듭법"),
        lead(ENTRY, "자수공예 | 바늘 | 매듭법 이용을 환영합니다."),
        lead(ENTRY, PROSE + " 관련 링크 모음 ↗"),
        lead(ENTRY, "다른직물원 자료입니다. " + PROSE),
        lead(ENTRY, "국립의류원에서 발표한 내용입니다. " + PROSE),
        lead(ENTRY, "“" + PROSE + "”"),
        lead(ENTRY, PROSE + " 매듭법은 다루지 않습니다."),
    ],
)
async def test_subject_dictionary_requires_three_independent_topics_in_prose(engine, target):
    engine._search_ddgs.return_value = pool(target)
    result = await engine.search(DICTIONARY)
    assert ranks(result) == [1, 2, 3, 4]
    assert FLAG not in result["attempts"][0]["provider_metadata"]


@pytest.mark.parametrize(
    "query, snippet",
    [
        ("가람해양박물관 갯벌을 찾는 이유", "갯벌 탐방"),
        ("가람해양박물관 갯벌을 찾는 이유", "갯벌길은 아름답습니다."),
        ("가람해양박물관 갯벌을 찾는 이유", "“갯벌은 아름답습니다.”"),
        ("가람해양박물관 해파리 갯벌을 찾는 이유", "갯벌은 아름답습니다."),
    ],
)
async def test_short_object_requires_independent_prose_and_all_subjects(engine, query, snippet):
    engine._search_ddgs.return_value = pool(lead("갯벌 | 가람해양박물관", snippet))
    result = await engine.search(query)
    assert ranks(result) == [1, 2, 3, 4]
    assert FLAG not in result["attempts"][0]["provider_metadata"]


@pytest.mark.parametrize("slot, limit", [(0, 5), (1, 5), (3, 1)])
async def test_no_receipt_for_a_lead_already_early_or_outside_the_budget(engine, slot, limit):
    rows = pool(lead(path="second"))
    rows.insert(slot, lead())
    engine._search_ddgs.return_value = rows
    result = await engine.search(QUERY, limit=limit)
    assert ranks(result) == list(range(1, limit + 1))
    assert FLAG not in result["attempts"][0]["provider_metadata"]


async def test_provider_rank_invalid_duplicates_and_diversity_survive_the_move(engine):
    rows = pool(lead())
    engine._search_ddgs.return_value = [
        rows[0],
        {},
        rows[0],
        lead("기타", host="m.other1.example.test"),
        lead("기타", host="www.other1.example.test"),
        *rows[1:],
    ]
    result = await engine.search(QUERY + " 알려줘", queries=[QUERY])
    assert ranks(result) == [1, 8, 4, 6, 7, 5]
    (attempt,) = result["attempts"]
    assert attempt["provider_metadata"][FLAG] and attempt["provider_metadata"]["host_diversified"]
    assert attempt["candidate_counts"]["duplicate"] == attempt["candidate_counts"]["invalid"] == 1


async def test_parallel_provider_slots_and_structured_provider_are_unchanged(engine):
    engine._policy = "parallel"
    engine.searxng_url = "https://search.example.test"
    engine._search_ddgs.return_value = pool(lead())
    engine._search_searxng = AsyncMock(
        return_value=[dict(row, href=row["href"] + "b") for row in pool(lead())]
    )
    engine._openai_provider = AsyncMock()
    engine._openai_provider.search.return_value = ProviderResult(
        results=[
            dict(title=row["title"], url=row["href"] + "c", structured_source=True)
            for row in pool(lead())
        ]
    )
    result = await engine.search(QUERY, limit=9)
    assert ranks(result) == [1, 1, 1, 4, 2, 4, 2, 3, 2]
    assert [item["source_engine"] for item in result["results"]] == [
        "ddgs",
        "openai_web_search",
        "searxng",
    ] * 3
    changed = {
        a["provider"] for a in result["attempts"] if a.get("provider_metadata", {}).get(FLAG)
    }
    assert changed == {"ddgs", "searxng"}


async def test_exact_publisher_label_before_an_inferred_publication(engine):
    engine._search_ddgs.return_value = pool(
        lead(ENTRY, PROSE),
        lead("자수공예 바늘 매듭법 | 국립직물원", host="www.example.go.kr"),
    )
    result = await engine.search(DICTIONARY)
    assert ranks(result) == [1, 5, 2, 3, 4]
