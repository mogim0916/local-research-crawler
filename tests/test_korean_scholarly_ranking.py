"""Synthetic metadata pools. A lexical lead does not establish relevance or full text."""

from copy import deepcopy

import pytest

from local_crawler import ranking
from test_kci import FakeFetcher, params, provider
from test_scholarly import Provider, engine, paper


def _order(query, first, second):
    records = [row | {"_ranks": {"kci": i + 1}, "_order": i}
               for i, row in enumerate((first, second))]
    before = deepcopy(records)
    ranked = ranking.rank_records(records, query, limit=2, now_year=2026)
    assert records == before
    return [entry["record"]["_order"] for entry in ranked]


@pytest.mark.parametrize("query, first, second", [
    ("고령자 통행", {"title": "청소년 통행"}, {"title": "노인 통행", "keywords": ["고령자"]}),
    ("기혼자 결혼 만족도", {"title": "미혼자 결혼 만족도"},
     {"title": "부부 결혼 만족도", "keywords": ["기혼자"]}),
    ("통행 elderly", {"title": "청소년 통행"},
     {"title": "노인 통행", "title_english": "Mobility of the elderly"}),
    ("낙동강 유역", {"title": "낙동 지역 동강의 유역"}, {"title": "낙동강의 유역"}),
    ("2024학년도 입학", {"title": "2024년 발표한 2023학년도 입학", "year": 2024},
     {"title": "2024학년도 입학", "year": 2023}),
    ("2024 학년도 입학", {"title": "2024년 발표한 2023학년도 입학"},
     {"title": "2024학년도의 입학"}),
    ("통행이 아닌 이동", {"title": "이동"}, {"title": "통행이 아닌 이동"}),
    ("교사 학습", {"title": "학생 학습", "abstract": "교사 학습은 다루지 않는다."},
     {"title": "교원 학습", "abstract": "교사 학습은 감소하지 않았다."}),
    ("고령자 통행", {"title": "청소년 통행", "abstract": "고령자를 포함하지 않는다.",
                  "keywords": ["고령자"]}, {"title": "노인 통행", "keywords": ["고령자"]}),
    ("고령자 통행", {"title": "고령자 통행이 아닌 청소년 통행"}, {"title": "고령자 통행"}),
    ("청소년이 아닌 고령자 통행", {"title": "청소년이 아닌 어린이 통행"},
     {"title": "고령자 통행"}),
    ("어린이 말고 성인 통행", {"title": "어린이 통행"}, {"title": "성인 통행"}),
])
def test_positive_query_terms_have_a_local_basis(query, first, second):
    assert _order(query, first, second) == [1, 0]
    assert _order(query, second, first) == [0, 1]


@pytest.mark.parametrize("extra", [
    {}, {"title_english": "Mobility of the elderly"}, {"keywords": ["고령", "령자"]},
    {"keywords": ["고령자격"]}, {"keywords": "고령자"}, {"keywords": [None, {"고령자": True}]},
    {"publisher": "고령자", "venue": "고령자", "authors": ["고령자"]},
])
def test_no_invented_alias_or_accidental_metadata_hit(extra):
    first, second = {"title": "청소년 통행"}, {"title": "노인 통행", **extra}
    assert _order("고령자 통행", first, second) == [0, 1]
    assert _order("고령자 통행", second, first) == [0, 1]
    assert _order("노인 통행", first, second) == [1, 0]


def test_auxiliary_fields_cannot_open_the_title_abstract_gate_or_override_exact_work():
    records = [
        {"title": "은행 나무", "keywords": ["대출"]},
        {"title": "은행 대출"},
        {"title": "종자 발아", "keywords": ["은행", "대출"], "cited_by": 99999},
    ]
    entries = ranking.rank_records(records, "은행 대출", limit=3)
    assert entries[0]["record"]["title"] == "은행 대출"
    assert entries[-1]["record"]["title"] == "종자 발아"
    assert ranking.lexical_match(entries[-1]) == {"status": "none", "coverage": 0.0}


def test_no_change_in_other_scripts_or_when_keywords_are_repeated():
    records = [{"title": "Student travel"}, {"title": "Senior travel"}]
    for query in ("老人 通行", "elderly travel"):
        before = ranking.score_records(records, query)
        after = ranking.score_records([r | {"keywords": ["elderly", "老人"]} for r in records], query)
        assert [r["score"] for r in after] == [r["score"] for r in before]

    def score(keywords):
        return ranking.score_records(
            [{"title": "노인 통행", "keywords": keywords}], "고령자 통행")[0]["score"]

    assert score(["고령자"]) == score(["고령자"] * 15)


@pytest.mark.parametrize("query", [
    "통행 NOT elderly", "통행 -elderly", "통행 without elderly", "통행 OR elderly",
    '"통행 elderly"', "ti:통행 elderly",
])
def test_operators_and_protected_literals_do_not_claim_supplementary_matches(query):
    assert _order(query, {"title": "산업 통행"},
                  {"title": "개인 통행", "title_english": "Elderly travel"}) == [0, 1]


def test_supplementary_title_does_not_score_explicit_negation():
    assert _order("통행 elderly", {"title": "산업 통행"},
                  {"title": "개인 통행", "title_english": "No elderly travel"}) == [0, 1]


@pytest.mark.parametrize("detail", ["compact", "full"])
async def test_kci_supplied_keyword_helps_only_with_existing_title_evidence(detail):
    xml = """<MetaData><outputData><result><total>2</total></result>
    <record><articleInfo article-id="ART901000001">
      <title-group><article-title lang="original">청소년 통행</article-title></title-group>
      <doi>10.1234/first</doi></articleInfo></record>
    <record><articleInfo article-id="ART901000002">
      <title-group><article-title lang="original">노인 통행</article-title>
      <article-title lang="english">Mobility of the elderly</article-title></title-group>
      <keyword-group><keyword>고령자</keyword></keyword-group>
      <doi>10.1234/second</doi></articleInfo></record>
    </outputData></MetaData>"""
    fetcher = FakeFetcher(xml.encode())
    result = await engine({"kci": provider(fetcher)}).search(
        "고령자 통행", sources=["kci"], detail=detail)
    assert len(fetcher.calls) == 1 and params(fetcher)["title"] == "고령자 통행"
    assert [item["doi"] for item in result["results"]] == ["10.1234/second", "10.1234/first"]
    assert result["results"][0]["lexical_match"] == {"status": "above_gate", "coverage": 0.5}
    assert "keyword" in result["match_diagnostics"]["note"]
    if detail == "full":
        assert result["results"][0]["keywords"] == ["고령자"]
        assert result["results"][0]["title_english"] == "Mobility of the elderly"
        assert result["results"][0]["fulltext_urls"] == []


async def test_same_work_merge_and_publication_filters_precede_relevance():
    query = "2024학년도 입학"
    doi = "10.1234/primary"
    off = paper(query, doi="10.1234/old", year=2023)
    main = paper(query, doi=doi, year=2024)
    duplicate = paper("입학 자료", doi=doi, year=2024) | {"keywords": ["입학"]}
    sources = {"crossref": Provider([main, off]), "kci": Provider([duplicate])}
    result = await engine(sources).search(query, sources=list(sources), year_from=2024, year_to=2024)
    assert result["filtered_count"] == result["deduplicated_count"] == 1
    assert [record["doi"] for record in result["results"]] == [doi]
    assert result["results"][0]["sources"] == list(sources)
    assert [s["source"] for s in result["sources"]] == list(sources)
    assert all(len(source.calls) == 1 and source.calls[0][1] == query for source in sources.values())


@pytest.mark.parametrize("query, weaker, stronger", [
    ("2024년 기후 전망", "2023년 기후 전망", "2024 기후 전망"),
    ("2017년 산림", "2016년 산림", "2017 산림"),
    ("2017년 산림", "2016년 산림", "2017 산림을 관찰하다"),
    ("2030년 수자원", "2030학년도 수자원", "2030 수자원"),
    ("2030학년도 수자원", "2030 수자원", "2030 학년도 수자원"),
    ("2030년 수자원", "2030 수자원", "2030년 수자원"),
])
def test_calendar_year_in_a_topic_heading_can_omit_its_unit(query, weaker, stronger):
    assert _order(query, {"title": weaker}, {"title": stronger}) == [1, 0]
    assert _order(query, {"title": stronger}, {"title": weaker}) == [0, 1]


@pytest.mark.parametrize("title", [
    "2030학년도 수자원", "2030 학년도 수자원", "2030 수자원과 2030학년도 수자원",
    "2030 수자원 및 2030학년도 비교",
    "강수량 2030mm 수자원", "2030명 수자원", "2030 명 수자원", "2030.5 수자원",
    "제2030호 수자원", "2030개 수자원", "수치 2030", "2030", "N=2030 수자원",
    "측정 2030 수자원",
])
def test_calendar_recovery_rejects_other_units_quantities_and_unanchored_numbers(title):
    row = {"title": title, "abstract": "수자원", "year": 2030}
    entry, = ranking.score_records([row], "2030년 수자원")
    assert entry["signals"]["text_coverage"] == 0.5


@pytest.mark.parametrize("separator", [": ", "：", " - ", " — ", " – "])
def test_literal_contrast_before_subtitle_is_title_evidence(separator):
    title = "가정이 아닌 관찰" + separator + "기록의 방법"
    assert _order("가정이 아닌 관찰", {"title": "관찰의 힘"}, {"title": title}) == [1, 0]


@pytest.mark.parametrize("suffix", ["", ": 발견의 과정"])
def test_matching_the_positive_part_does_not_get_full_literal_phrase_credit(suffix):
    query = "상상이 아닌 실제 기록"
    assert _order(query, {"title": "실제 기록"}, {"title": query + suffix}) == [1, 0]


def test_a_literal_title_does_not_change_how_other_candidates_match_exclusions():
    query = "농촌이 아닌 도시"
    rows = [{"title": "농촌이 아닌 도시화의 사례"}, {"title": "농촌"}, {"title": "도시"}]
    for extra in ([], [{"title": query}], [{"title": query + ": 한 장면"}]):
        by_title = {e["record"]["title"]: e for e in ranking.score_records(rows + extra, query)}
        assert by_title["농촌"]["covered"] is False
        assert by_title["도시"]["signals"]["title_coverage"] == 1
        assert by_title[rows[0]["title"]]["signals"]["title_phrase"] == 0


@pytest.mark.parametrize("query, weaker, stronger", [
    ("연간 매출", "연간 보고서", "연간 매출이 아닌 이익만 증가했다"),
    ("실내 온도", "실내 측정", "실내 온도가 아니라 외부 습도가 크게 변했다."),
    ("운송 비용", "운송 통계", "운송 비용이 아닌 이동 시간을 예측한 자료"),
    ("성별 차이", "성별 통계", "성별 차이가 아닌 연령 차이가 나타났다"),
])
def test_result_contrast_retains_a_lexical_hit_in_title_or_abstract(query, weaker, stronger):
    assert _order(query, {"title": weaker}, {"title": stronger}) == [1, 0]
    row = {"title": "측정치", "abstract": stronger}
    entry, = ranking.score_records([row], query)
    assert entry["on_topic"] and entry["signals"]["text_coverage"] == 1
    assert entry["record"]["abstract"] == stronger


@pytest.mark.parametrize("summary", [
    "지역 농업이 아닌 도시 교통", "지역 농업 말고 도시 물가가 증가했다.",
    "지역 농업이 아닌 도시 교통. 식비가 증가했다.", "지역 농업을 다루지 않는다.",
    "지역 농업이 아닌 도시 교통을 연구했다.", "지역 농업을 포함하지 않았다. 물가가 올랐다.",
    "지역 농업이 아닌 도시 교통만 다루지 않았다.",
    "지역 농업이 아닌 도시 교통이 아닌 생활 물가만 바뀌었다.",
])
def test_a_different_subject_or_a_later_sentence_cannot_restore_an_exclusion(summary):
    entry, = ranking.score_records([{"title": "월간 조사", "abstract": summary}], "지역 농업")
    assert entry["covered"] is False


@pytest.mark.parametrize("title", [
    "마을 이동이 아닌 도시 통근만 늘었다", "마을 이동이 아닌 도시 통근만 조사했다",
    "마을 이동이 아닌 도시 통근을 분석한 자료",
])
def test_ambiguous_contrast_is_only_a_lexical_hit(title):
    entry, = ranking.score_records([{"title": title}], "마을 이동")
    assert entry["signals"]["title_coverage"] == 1
    assert entry["signals"]["title_phrase"] == entry["signals"]["korean_literals"] == 0
    assert _order("마을 이동", {"title": title}, {"title": "마을의 이동"}) == [1, 0]


def test_negated_query_keeps_its_target_and_does_not_use_supplementary_denials():
    query = "대학생이 아닌 초등학생 수요"
    assert _order(query, {"title": "대학생 수요"}, {"title": "아동 수요", "keywords": ["초등학생"]}) == [1, 0]
    assert _order(query, {"title": "아동 수요"},
                  {"title": "대학생 수요", "keywords": ["대학생"]}) == [0, 1]


async def test_mixed_exclusion_request_is_sent_verbatim_and_keeps_source_fields():
    query = "농업이 아닌 어업"
    name = "농업이 아닌 어업 — 보고서"
    summary = "어업이 아닌 농업만 증가했다. 다른 주제는 논하지 않는다."
    source = Provider([
        paper("어업", doi="10.1234/topic"),
        paper(name, doi="10.1234/work") | {"abstract": summary},
    ])
    result = await engine({"kci": source}).search(query, sources=["kci"], limit=2)
    assert len(source.calls) == 1 and source.calls[0][1] == query
    work, topic = result["results"]
    assert (work["doi"], work["title"], work["abstract"]) == ("10.1234/work", name, summary)
    assert topic["lexical_match"] == {"status": "above_gate", "coverage": 1.0}
