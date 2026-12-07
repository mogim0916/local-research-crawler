"""Korean lexical continuity and topic preservation on synthetic metadata."""
import pytest

from local_crawler import ranking
from local_crawler.scholarly import ScholarlySearch
from types import SimpleNamespace


@pytest.mark.parametrize("query,title,expected", [
    ("강화학습", "강화 유리의 화학적 성질", False),
    ("자기지도학습", "자기 소개 지도와 초등 학습 자료", False),
    ("뇌과학", "뇌 과학 연구", True),
    ("뇌 MRI", "MRI scanner calibration", False),
    ("fMRI 감정조절", "fMRI acquisition protocol", False),
    ("기억을 전두엽에서", "전두엽 기억 연구", True),
    ("한국어 혐오 표현 탐지", "한국어 문법 표현 연구", False),
    ("한국어 혐오 표현 탐지", "한국어 혐오표현 자동 탐지", True),
    ("민주주의", "민주주의의 위기", True),
    ("기억학습", "기억 MRI 학습", False),
])
def test_korean_gate_preserves_contiguous_topics(query, title, expected):
    entry = ranking.score_records([{"title": title}], query)[0]
    assert entry["on_topic"] is expected


def test_hangul_does_not_interleave_high_citation_noise():
    pool = [{"title": "강화학습 개론", "_ranks": {"kci": 1}, "cited_by": 10},
            {"title": "강화 유리의 화학적 성질", "_ranks": {"crossref": 1}, "cited_by": 100000},
            {"title": "강화학습 알고리즘", "_ranks": {"kci": 2}, "cited_by": 20}]
    entries = ranking.rank_records(pool, "강화학습", limit=3)
    assert entries[-1]["record"]["title"] == "강화 유리의 화학적 성질"
    assert all(e["pick"] != "influence" for e in entries)


@pytest.mark.parametrize("alias,resolved", [("역사학", "humanities"), ("history", "humanities"),
    ("컴퓨터 과학", "computer_science"), ("교육학", "education"), ("정치학", "social_sciences"),
    ("심리학", "psychology"), (" PHYSICS ", "physics")])
def test_discipline_alias_keeps_original_input(alias, resolved):
    search = ScholarlySearch(None, SimpleNamespace(), providers={})
    route = search._routing(None, alias, "history")
    assert route["discipline"] == resolved
    assert route["requested_discipline"] == alias
    assert route["discipline_alias"] == {"input": alias, "resolved": resolved}
    if resolved == "humanities":
        assert route["related_tools"] == ["search_primary_sources"]
