"""Quoted short table values retain exactly the labels and exceptions that apply."""

from hashlib import sha256
import json
from unicodedata import normalize

import httpx
import pytest

from local_crawler.config import Settings
from local_crawler.devdocs import DevDocs
from local_crawler.network import FetchResult
from local_crawler.query_intent import build_query_plan
from local_crawler.service import CrawlerService


URL = "https://source.example.test/fees"
TITLE = "한빛대 장학금 안내"
CAPTION = "2027학년도 수수료 (단위 원)"
QUESTION = "한빛대 장학금 장학생 수수료"
NOTE = "※ 단, 온라인 제공에 동의하지 않은 장학생은 면제되지 않습니다."
TABLE = (
    f"<table><caption>{CAPTION}</caption><tr>"
    '<th scope="col">일반</th><th scope="col">장학생</th><th scope="col">특별</th></tr>'
    "<tr><td>3200</td><td>면제</td><td>700</td></tr></table>"
)
SOURCE = (
    f"# {TITLE}\n\n한빛대 장학금 지급은 학생의 자격과 신청 절차에 따릅니다.\n\n"
    f"{TABLE}\n\n한빛대 장학금은 자격 확인 후 지급합니다."
)


def digest(text):
    return sha256(text.encode()).hexdigest()


def select(source, query=QUESTION, *, limit=6, **hints):
    page = {
        "url": URL,
        "title": QUESTION,  # A search title must never assign a value to a field.
        "markdown": source,
        "devdocs": {"content_sha256": digest(source)},
    }
    return DevDocs(None).select_sections(
        [page],
        query,
        plan=build_query_plan(query, **hints),
        max_sections=limit,
        max_chars_per_section=500,
    )


def cells(source, result):
    values = {}
    for section in result["sections"]:
        if not (evidence := section.get("table_evidence")):
            assert "<table" not in section["text"]
            continue
        assert section["table_structure"] == "source_cell"
        start, end = section["char_range"]
        value = section["text"]
        assert source[start:end] == value and end - start <= 500
        assert digest(source) == section["content_sha256"]
        assert digest(value) == evidence["cell_text_sha256"]
        assert digest(source[slice(*evidence["row_char_range"])]) == evidence["row_text_sha256"]
        assert section["section_char_range"] == evidence["table_char_range"]
        assert section["continue"]["offset"] == end
        assert not section.get("unconfirmed_scope")
        assert len(evidence["context"]) <= 8
        pieces = []
        for item in evidence["context"]:
            left, right = item["char_range"]
            assert right <= start or end <= left
            fragment = source[left:right]
            assert digest(fragment) == item["text_sha256"]
            if item["kind"] != "heading":
                assert fragment == item["text"]
            pieces.append(fragment)
        assert sum(map(len, pieces)) <= 500
        assert value not in values
        values[value] = "\n".join(pieces)
    return values


@pytest.mark.parametrize(
    "query",
    [
        QUESTION,
        "장학생 수수료",
        "2027학년도 한빛대 장학생 수수료",
        "한빛대 장학금 장학생의 수수료는 얼마인가요?",
    ],
)
def test_caption_heading_and_one_column_reach_first_slot(query):
    result = select(SOURCE, query, limit=1)
    selected = cells(SOURCE, result)
    assert list(selected) == ["<td>면제</td>"]
    context = selected["<td>면제</td>"]
    assert CAPTION in context and "장학생" in context
    assert not any(label in context for label in ("일반", "특별", "3200", "700"))


@pytest.mark.parametrize(
    "query",
    [
        "수수료",
        "한빛대 장학금 수수료",
        "2027학년도 한빛대 장학금 수수료",
    ],
)
def test_broad_caption_returns_individually_labeled_values(query):
    selected = cells(SOURCE, select(SOURCE, query))
    for name, value in [("일반", "3200"), ("장학생", "면제"), ("특별", "700")]:
        labels = selected[f"<td>{value}</td>"]
        assert name in labels and CAPTION in labels
        assert not any(other in labels for other in {"일반", "장학생", "특별"} - {name})


@pytest.mark.parametrize("hints", [{"context": "장학생"}, {"must_include": ["장학생"]}])
def test_hint_names_one_applicable_column(hints):
    assert list(cells(SOURCE, select(SOURCE, "한빛대 장학금 수수료", **hints))) == ["<td>면제</td>"]


@pytest.mark.parametrize("hints", [{"context": "장학생"}, {"must_include": ["장학생"]}])
def test_heading_and_column_hint_do_not_promote_unnamed_neighbors(hints):
    source = "# 수수료\n\n" + TABLE.replace(f"<caption>{CAPTION}</caption>", "")
    result = select(source, "수수료", **hints)
    assert list(cells(source, result)) == ["<td>면제</td>"]


def test_substring_inside_a_different_recipient_is_not_the_target():
    source = SOURCE.replace("일반", "비장학생")
    assert list(cells(source, select(source))) == ["<td>면제</td>"]


def test_unrelated_heading_does_not_supply_a_missing_field():
    source = SOURCE.replace("장학생", "신입생").replace("장학금 안내", "장학금 장학생 수수료 안내")
    assert not cells(source, select(source))


def test_a_self_contained_descriptive_row_does_not_require_an_extra_label():
    source = "<table><caption>수수료</caption><tr><td>수수료는 200원입니다.</td></tr></table>"
    assert any("수수료는 200원입니다." in s["text"] for s in select(source, "수수료")["sections"])


@pytest.mark.parametrize(
    "query,expected",
    [
        ("한빛대 장학금 장학생과 일반의 수수료 차이", {"<td>면제</td>", "<td>3200</td>"}),
        ("한빛대 장학금 장학생 특별 수수료 비교", {"<td>면제</td>", "<td>700</td>"}),
    ],
)
def test_only_named_comparison_columns_get_slots(query, expected):
    assert set(cells(SOURCE, select(SOURCE, query, limit=2))) == expected


@pytest.mark.parametrize("element", ["th", "td"])
def test_row_and_column_labels_cannot_lend_a_value_to_another_cell(element):
    source = (
        "# 솔샘대학교 도서관\n\n<table><caption>연체료 (단위 원)</caption>"
        "<tr><th>대상</th><th>일반 자료</th><th>희귀 자료</th></tr>"
        f"<tr><{element}>재학생</{element}><td>20</td><td>150※</td></tr>"
        f"<tr><{element}>휴학생</{element}><td>30</td><td>580</td></tr></table>\n\n"
        "## 유의 사항\n\n※ 단, 재학생도 연장 신청하지 않은 경우는 면제되지 않습니다."
    )
    query = "솔샘대학교 도서관 재학생 희귀 자료 연체료"
    selected = cells(source, select(source, query))
    assert list(selected) == ["<td>150※</td>"]
    labels = selected["<td>150※</td>"]
    assert all(term in labels for term in ["재학생", "희귀 자료", "단위 원", "면제되지 않습니다."])
    assert "일반 자료" not in labels and "휴학생" not in labels
    other = cells(source, select(source, query.replace("재학생", "휴학생")))
    assert list(other) == ["<td>580</td>"]
    assert "면제되지 않습니다." not in other["<td>580</td>"]


def test_different_institutions_years_and_explicit_header_binding():
    source = (
        "# 대학별 학비 안내\n\n<table><caption>등록금 (단위 천 원)</caption>"
        '<tr><th>기관</th><th id="prev">2026학년도</th><th id="next">2027학년도</th></tr>'
        '<tr><th id="a" scope="row">솔샘대</th><td headers="prev a">35</td><td headers="next a">41</td></tr>'
        '<tr><th id="b" scope="row">별빛대</th><td headers="prev b">37</td><td headers="next b">42</td></tr>'
        "</table>"
    )
    result = select(source, "솔샘대 2026학년도와 별빛대 2027학년도 등록금 비교", limit=2)
    selected = cells(source, result)
    assert set(selected) == {'<td headers="prev a">35</td>', '<td headers="next b">42</td>'}
    assert all("단위 천 원" in text for text in selected.values())


def test_separate_note_can_only_qualify_one_named_column():
    note = "단, 장학생도 온라인 제공에 동의하지 않으면 면제되지 않습니다."
    source = f"# {TITLE}\n\n{TABLE}\n\n## 유의 사항\n\n{note}"
    selected = cells(source, select(source, "한빛대 장학금 수수료"))
    assert note in selected["<td>면제</td>"]
    assert all(note not in text for key, text in selected.items() if "면제" not in key)


@pytest.mark.parametrize("marker", ["단,", "※ 단,"])
def test_unique_row_exception_is_not_returned_as_a_general_paragraph(marker):
    note = f"{marker} 장학생도 해외에서 결제 시 수수료가 면제되지 않습니다."
    source = (
        f"# {TITLE}\n\n<table><caption>수수료</caption>"
        "<tr><th>대상</th><th>금액</th></tr>"
        "<tr><th>장학생</th><td>면제</td></tr><tr><th>일반</th><td>700</td></tr></table>"
        f"\n\n{note}"
    )
    student = select(source)
    assert student["continue"] is None
    assert note in cells(source, student)["<td>면제</td>"]
    other = select(source, QUESTION.replace("장학생", "일반"))
    assert list(cells(source, other)) == ["<td>700</td>"]
    assert note not in str(other["sections"])


def test_competing_value_cannot_lend_keywords_or_a_different_year():
    for other in ["2026학년도 3200", f"{QUESTION} 3200"]:
        # Put the requested year in the heading too. The document gate checks
        # body years independently, before the selector reads the caption.
        source = SOURCE.replace("3200", other).replace("# 한빛대", "# 2027학년도 한빛대")
        result = select(source, "2027학년도 " + QUESTION)
        assert list(cells(source, result)) == ["<td>면제</td>"]
        assert other not in str(result["sections"])


@pytest.mark.parametrize("school", ["", "한빛대 "])
def test_plain_pipe_table_under_heading_isolates_a_named_row_and_column(school):
    source = (
        f"# {school}장학금 수수료\n\n| 대상 | 주간 | 야간 |\n|---|---|---|\n"
        f"| 일반 | 3200 | 3400 |\n| 장학생 | 면제※ | 700 |\n\n{NOTE}"
    )
    result = select(source, f"{school}장학금 장학생 수수료 주간")
    assert list(cells(source, result)) == ["면제※"]
    assert NOTE in cells(source, result)["면제※"]
    assert result["continue"] is None


def test_incompatible_caption_and_explicit_field_year_is_unresolved():
    source = SOURCE.replace("장학생</th>", "2028학년도 장학생</th>")
    assert not cells(source, select(source, "2028학년도 " + QUESTION))


def test_caption_can_confirm_the_year_of_a_note_even_when_query_omits_it():
    note = "※ 단, 2027학년도 장학생은 해외에서 결제할 경우 면제되지 않습니다."
    source = f"# {TITLE}\n\n{TABLE.replace('면제', '면제※')}\n\n{note}"
    assert note in cells(source, select(source))["<td>면제※</td>"]


def test_repeated_note_markers_do_not_assign_an_exception_to_an_unmarked_column():
    table = TABLE.replace("3200", "3200※").replace("700", "700※")
    note = "※ 단, 온라인 제공에 동의하지 않으면 수수료가 면제되지 않습니다."
    source = f"# {TITLE}\n\n{table}\n\n{note}"
    result = select(source)
    assert list(cells(source, result)) == ["<td>면제</td>"]
    assert note not in str(result["sections"])


def test_units_and_accessible_header_text_survive_without_link_metadata():
    source = (
        "# Venue passes\n\n<table><caption>Admission fee (EUR)</caption>"
        '<tr><th><a href="https://source.example.test/unrelated">Student</a></th>'
        "<th>General</th></tr><tr><td>€7</td><td>€14</td></tr></table>"
    )
    selected = cells(source, select(source, "Venue student admission fee"))
    assert list(selected) == ["<td>€7</td>"]
    context = selected["<td>€7</td>"]
    assert "Student" in context and "EUR" in context
    assert "unrelated" not in context and "General" not in context


@pytest.mark.parametrize(
    "note",
    [
        "※ 단, 2026학년도 장학생은 면제되지 않습니다.",
        "※ 단, 다른빛대학교 장학생은 면제되지 않습니다.",
        "※ 단, 특별 전형은 제외됩니다.",
    ],
)
def test_another_columns_or_years_note_is_not_appended(note):
    source = f"# {TITLE}\n\n{TABLE.replace('면제', '면제※')}\n\n{note}"
    selected = cells(source, select(source))
    assert list(selected) == ["<td>면제※</td>"]
    assert note not in selected["<td>면제※</td>"]


@pytest.mark.parametrize(
    "table,query",
    [
        (TABLE.replace("2027", "2026"), f"2027학년도 {QUESTION}"),
        (TABLE.replace("장학생", "재학생"), QUESTION),
        (TABLE.replace("수수료", "도서비"), QUESTION),
        (TABLE.replace("면제", ""), QUESTION),
        (TABLE.replace("<td>면제</td><td>700</td>", '<td colspan="2">면제</td>'), QUESTION),
        (TABLE.replace("<td>면제", '<td headers="missing">면제'), QUESTION),
        (TABLE.replace("장학생", "<span hidden>장학생</span>"), QUESTION),
        ("<table><tr><td>700</td></tr></table>", "700"),
        ("<table><tr><td>700원</td></tr></table>", "700원"),
        ("<table><tr><td>700</td></tr></table>", QUESTION),
        ("<table><tr><td>한빛대</td><td>700</td></tr></table>", "한빛대 장학금"),
        ("<table><tr><th>장학생 수수료</th></tr></table>", "장학생 수수료"),
    ],
)
def test_missing_or_ambiguous_links_are_not_evidence(table, query):
    source = f"# {TITLE}\n\n{table}"
    result = select(source, query)
    assert not any(s.get("table_evidence") or "<table" in s["text"] for s in result["sections"])


@pytest.mark.parametrize("large", ["cell", "note", "caption"])
def test_overflow_does_not_clip_a_cell_or_drop_a_condition(large):
    source = f"# {TITLE}\n\n{TABLE.replace('면제', '면제※')}\n\n{NOTE}"
    token = {"cell": "면제※", "note": "장학생은", "caption": "단위 원"}[large]
    source = source.replace(token, token + " 확인" * 240)
    result = select(source)
    assert not any("면제※" in s["text"] for s in result["sections"])
    assert result["continue"]["reason"] in {
        "oversized_protected_block",
        "table_row_context_unavailable",
    }


def test_decomposed_hangul_keeps_cell_and_note_positions():
    source = normalize("NFD", f"# {TITLE}\n\n{TABLE.replace('면제', '면제※')}\r\n\r\n{NOTE}")
    selected = cells(source, select(source))
    assert normalize("NFD", NOTE) in selected[normalize("NFD", "<td>면제※</td>")]


@pytest.mark.parametrize("reject", [False, True])
async def test_offline_rerank_keeps_the_same_cell_and_archive_identity(tmp_path, reject):
    raw = (
        f'<html><head><meta charset="utf-8"><title>{TITLE}</title></head><body>'
        f'<main><article><h1>{TITLE}</h1><div class="article-body">'
        "<p>한빛대 장학금 지급에 관한 이번 공지는 등록 학생의 자격과 신청 절차에 관한 안내입니다.</p>"
        f"{TABLE.replace('면제', '면제※')}<p>{NOTE}</p>"
        "<p>한빛대 장학금은 신청 기간과 학생별 자격을 확인한 뒤에 지급합니다.</p>"
        "</div></article></main></body></html>"
    ).encode()

    class Offline:
        async def fetch(self, url, **kwargs):
            assert url == URL
            return FetchResult(url, raw, "text/html; charset=utf-8", 200)

        async def aclose(self):
            pass

    sent = []

    def respond(request):
        body = json.loads(request.content)
        data = body["input"][1]["content"][1]["data"]
        sent.extend(data.get("passages", []))
        answers = []
        for question in body["questions"]:
            name = question["name"]
            if name.startswith("doc_choice"):
                answer = dict(type="choice", choice="same_sense_relevant", confidence=0.95)
            elif name.startswith("doc_score"):
                answer = dict(type="score", score=2.9, confidence=0.95)
            else:
                item = data["passages"][int(name.split("_")[-1])]
                assert "3200" not in item["text"] and "700" not in item["text"]
                answer = dict(type="predicate", probability=0 if reject else 0.95)
            answers.append(dict(name=name, **answer))
        return httpx.Response(200, json={"answers": answers})

    service = CrawlerService(
        Settings(
            db_path=tmp_path / "test.db",
            document_root=tmp_path / "inbox",
            openai_web_search="off",
            decisions_api="on",
            openai_api_key="fixture",
        ),
        fetcher=Offline(),
        decision_transport=respond,
    )
    try:
        result = await service.research_web(QUESTION, urls=[URL])
        [sent_cell] = [item for item in sent if "면제※" in item["text"]]
        if reject:
            assert not result["sections"]
            return
        archived = service.read_archive(URL)
        md = archived["markdown"]
        assert digest(md) == result["pages"][0]["content_sha256"]
        assert sha256(raw).hexdigest() == result["pages"][0]["raw_sha256"]
        selected = cells(md, result)
        assert NOTE in selected["<td>면제※</td>"]
        assert sent_cell["char_range"] == result["sections"][0]["char_range"]
    finally:
        await service.aclose()


MEASUREMENTS = (
    "<table><tr><th>지역</th><th>평균 질량(kg)</th><th>총량(kg)</th></tr>"
    "<tr><th>남부</th><td>63</td><td>126</td></tr>"
    "<tr><th>북부</th><td>−3.50※</td><td>102</td></tr></table>"
    "\n\n※ 북부 평균 질량은 보정값을 포함하지 않습니다."
)


@pytest.mark.parametrize(
    "suffix",
    ["몇 kg이야?", "몇킬로그램인가요?", "몇 kg인지 알려줘", "몇 kg?"],
)
def test_measurement_question_preserves_sign_precision_and_note(suffix):
    result = select(MEASUREMENTS, "북부 평균 질량은 " + suffix)
    selected = cells(MEASUREMENTS, result)
    assert list(selected) == ["<td>−3.50※</td>"]
    context = selected["<td>−3.50※</td>"]
    assert "평균 질량(kg)" in context and "북부" in context
    assert "보정값을 포함하지 않습니다." in context


@pytest.mark.parametrize("suffix", ["인원은?", "인원수가 얼마야?", "인원은 몇 명이야?"])
def test_count_noun_requires_people_unit(suffix):
    source = MEASUREMENTS.split("\n")[0].replace("평균 질량(kg)", "야간(명)").replace("−3.50※", "15")
    query = "북부 야간 " + suffix
    assert list(cells(source, select(source, query))) == ["<td>15</td>"]
    assert not any(s.get("table_evidence") for s in select(source.replace("명", "건"), query)["sections"])


@pytest.mark.parametrize(
    "source,query",
    [
        (MEASUREMENTS, "북부 평균 질량은 몇 g이야?"),
        (MEASUREMENTS, "북부 평균 질량은 몇 KG이야?"),
        (MEASUREMENTS, "북부 평균 질량은 몇 kg이 아니야?"),
        (MEASUREMENTS, "북부 평균 질량은 몇 kg 이하야?"),
        (MEASUREMENTS, "북부 최대 평균 질량은 몇 kg이야?"),
        (MEASUREMENTS, "북부 몇 kg이야?"),
        (MEASUREMENTS.replace("남부", "북부"), "북부 평균 질량은 몇 kg이야?"),
        (MEASUREMENTS.replace("총량", "평균 질량"), "북부 평균 질량은 몇 kg이야?"),
        (MEASUREMENTS.replace("(kg)", ""), "북부 평균 질량은 몇 kg이야?"),
    ],
)
def test_measurement_question_cannot_supply_a_missing_or_ambiguous_label(source, query):
    assert not any(s.get("table_evidence") for s in select(source, query)["sections"])
