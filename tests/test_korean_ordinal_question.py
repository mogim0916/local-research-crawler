"""A dated, explicitly labelled history row is a lead, not an inferred event date."""

from hashlib import sha256
from unicodedata import normalize

import pytest

from local_crawler.devdocs import DevDocs
from local_crawler.extraction import extract_html_page
from local_crawler.query_intent import build_query_plan, matched_query_terms, rank_web_candidates


TITLE = "해솔문화재단"
QUERY = "해솔문화재단 연혁을 보면 제7전시관은 언제 문을 열었나요?"
URL = "https://city.example.test/construction"
INTRO = "## 복합 문화시설\n\n### 제7 전시관의 규모\n\n제7전시관 내부에는 전시실이 있습니다.\n\n## 건설 사업\n\n"
ROW = (
    '<tr><th scope="row">주요연혁</th><td><div><p>2015.01.30 사업 계획 승인</p>'
    "<p>2016.02.29 제7전시관 공사 착수</p><p>2019.05.01 해솔 제7 전시관 개장</p></div></td></tr>"
)
TABLE = (
    "<table><caption>건설 사업 &gt; 시설 개요 - 규모, 주요연혁</caption>"
    '<tbody><tr><th scope="row">규모</th><td>제7 전시관 880㎡</td></tr>'
    + ROW + '<tr><th scope="row">기간</th><td>2015 ~ 2019</td></tr></tbody></table>'
)


def digest(text):
    return sha256(text.encode()).hexdigest()


def read(body=INTRO + TABLE, query=QUERY, title=TITLE, limit=3500, **options):
    page = {"url": URL, "title": title, "markdown": body, "engine": "html",
            "devdocs": {"content_sha256": digest(body)}}
    return DevDocs(None).select_sections([page], query, plan=build_query_plan(query, **options),
                                         max_sections=1, max_chars_per_section=limit)


@pytest.mark.parametrize("form", ["NFC", "NFD"])
@pytest.mark.parametrize("limit", [300, 3500])
def test_history_row_keeps_both_dated_events_and_the_original_label(form, limit):
    body = normalize(form, INTRO + TABLE)
    result = read(body, normalize(form, QUERY), limit=limit)
    (section,) = result["sections"]
    assert section["text"] == body[slice(*section["char_range"])] == normalize(form, ROW)
    assert section["content_sha256"] == digest(body)
    assert section["table_structure"] == "source_row"
    evidence = section["table_evidence"]
    assert evidence["row_text_sha256"] == digest(section["text"])
    assert body[slice(*evidence["table_char_range"])] == normalize(form, TABLE)
    assert {item["kind"] for item in evidence["context"]} == {"heading", "caption"}
    for item in evidence["context"]:
        assert item["text_sha256"] == digest(body[slice(*item["char_range"])])
    assert set(section["matched_terms"]) == {"제7전시관은", "연혁을"}
    assert "korean_ordinal_history" in section["match_kinds"]
    assert section["intent_alignment"] == {"level": "weak", "document_level": "weak"}
    (alignment,) = result["alignments"]
    assert not alignment["semantic_truth_verified"]
    assert alignment["support_level"] == "weak_unverified"
    assert {"열었나요", "문을"} <= set(alignment["missing_terms"])


def test_previous_section_pipe_table_does_not_belong_to_a_new_heading():
    previous = "## 장비\n\n| 분류 | 크기 |\n|---|---|\n| 부품 | 80mm |\n\n"
    result = read(previous + "## 건설 사업\n\n" + TABLE)
    assert [s["text"] for s in result["sections"] if "korean_ordinal_history" in s["match_kinds"]] == [ROW]


def test_other_institution_number_and_event_wording():
    body = (INTRO + TABLE).replace("해솔", "가람").replace("제7", "제31").replace("전시관", "체육관")
    result = read(body, "가람도시공사 연혁에 따르면 제31체육관은 언제 개장했나요?", "가람도시공사")
    (section,) = result["sections"]
    assert section["table_structure"] == "source_row"
    assert "제31체육관은" in section["matched_terms"]
    assert "제31 체육관 개장" in section["text"]
    assert section["intent_alignment"]["level"] == "weak"


@pytest.mark.parametrize("name", ["제7전시관", "제7 전시관"])
def test_visible_html_table_can_have_consistent_spacing_in_both_entries(name):
    table = TABLE.replace("제7 전시관", name).replace("제7전시관", name)
    html = (f"<html><head><title>{TITLE}</title></head><body><main><h2>시설 개요</h2>"
            f"<details open><summary>사업 개요</summary>{table}</details></main></body></html>")
    page = extract_html_page(html.encode(), URL, content_type="text/html;charset=utf-8")
    (section,) = read(page["markdown"], title=page["title"])["sections"]
    assert section["table_structure"] == "source_row"
    assert section["text"] == page["markdown"][slice(*section["char_range"])]
    assert section["text"].count(name) == 2
    assert "제7전시관은" in section["matched_terms"]


def test_no_ordinal_alias_for_generic_matches_or_candidate_metadata():
    plan = build_query_plan(QUERY)
    assert plan.raw_query == plan.provider_query == QUERY
    assert matched_query_terms("제7 전시관 제7전시관", plan) == []
    rows, _ = rank_web_candidates(
        [{"url": URL, "title": TITLE, "snippet": "주요연혁 제7 전시관 개장 제7전시관"}], plan
    )
    assert "제7전시관은" not in rows[0]["intent_alignment"]["matched_terms"]


@pytest.mark.parametrize(("old", "new"), [
    ("제7 전시관 개장", "제17 전시관 개장"),
    ("제7전시관 공사", "제70전시관 공사"),
    ("제7 전시관 개장", "제7 전시관별관 개장"),
    ("제7 전시관 개장", "제7 전시장 개장"),
    ("제7전시관 공사", "국제7전시관 공사"),
    ("제7전시관 공사", "X-제7전시관 공사"),
    ("제7전시관 공사", "제7전시관.pdf 공사"),
    ("제7전시관 공사", "<code>제7전시관</code> 공사"),
    ("제7전시관 공사", "<span hidden>제7전시관</span> 공사"),
    ("제7전시관 공사", "‘제7전시관’ 공사"),
    ("2016.02.29", "2017.02.29"),
    ("2016.02.29", "2019.05.01"),
    ("2019.05.01", "2019.05.01㎡"),
    ("2019.05.01", "2019.05 ~ 2020.05"),
    ("2019.05.01 해솔", "2019.05.01</p><p>해솔"),
    ("사업 계획 승인", "사업 계획 승인 110만원"),
    ("시설 개요", "단위 만원"),
    ("시설 개요", "별빛문화재단 시설 개요"),
    ("시설 개요", "별빛박물관 시설 개요"),
    ("<table>", "아래 일정은 예시입니다.\n\n변경 내역\n\n<table>"),
    ("시설 개요", "2021년 ~ 2022년 시설 개요"),
    ("해솔 제7", "이웃 제7"),
    ("개장", "개장하지 않았습니다"),
    ("개장", "미개장"),
    ("개장", "개장 중지"),
    ("개장", "공사 착수"),
    ("개장", "개장 아님"),
    ("개장", "개장 취소"),
    ("개장", "개장 예정"),
    ("개장", "개장 제외"),
    ("개장", "개장 비교"),
    ("개장", "개장 70명"),
    ('scope="row">주요연혁', 'scope="col">주요연혁'),
    ("주요연혁</th>", "사업비</th>"),
    ("</div></td>", "</div></td><td>다른 값</td>"),
    (ROW, ROW + ROW.replace("2019.05.01", "2021.05.01")),
    ("</table>", "</table>\n\n※ 개장은 취소되었습니다."),
])
def test_wrong_or_unavailable_evidence_has_no_ordinal_match(old, new):
    result = read(INTRO + TABLE.replace(old, new))
    assert not any(s["table_count"] or "제7전시관은" in s["matched_terms"] for s in result["sections"])


@pytest.mark.parametrize("body", [
    "~~~html\n" + TABLE + "\n~~~",
    "<blockquote>" + TABLE + "</blockquote>",
    TABLE + "\n\n" + TABLE.replace("2019.05.01", "2022.05.02"),
    "| 개요 | 주요연혁 |\n|---|---|\n| 규모 | 시설 |\n|---|---|\n"
    "| 주요연혁 | 2016.02.29 제7전시관 공사 착수 2019.05.01 해솔 제7 전시관 개장 |",
])
def test_code_quotes_or_unresolved_tables_cannot_supply_an_ordinal_row(body):
    assert not any(s.get("table_evidence") for s in read(INTRO + body)["sections"])


@pytest.mark.parametrize("options", [
    {"query": QUERY.replace("제7전시관은", "제17전시관은")},
    {"query": QUERY.replace("제7전시관은", '"제7전시관은"')},
    {"query": QUERY.replace("제7전시관은", "--제7전시관은")},
    {"query": QUERY.replace("언제", "언제 안")},
    {"query": QUERY.replace("언제", "언제부터")},
    {"query": QUERY.replace("언제", "2017년 이후 언제")},
    {"query": QUERY.replace("언제", "제2전시관과 비교해 언제")},
    {"title": "이웃해솔문화재단"},
    {"limit": len(ROW) - 1},
    {"context": "아래층"},
    {"entity_type": "place"},
    {"must_include": ["규모"]},
    {"exclude_terms": ["기간"]},
    {"aliases": {"해솔문화재단": ["해솔"]}},
])
def test_supplement_cannot_satisfy_other_constraints(options):
    result = read(**options)
    assert not any("korean_ordinal_history" in s["match_kinds"] for s in result["sections"])
