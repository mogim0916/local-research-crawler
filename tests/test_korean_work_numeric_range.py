"""A printed interval can accompany a credit without permitting other markup."""

from unicodedata import normalize

import pytest

from local_crawler.query_intent import _work_prose, build_query_plan, evaluate_document_alignment
from test_korean_prose_followup import pick
from test_research_intent import exact_sections, make as make, response, url


ASK = "『소금 시계』의 저자나 작가는 누구인가요? 근거를 인용해 줘."
LEAD = "노가람의 중편소설 『소금 시계』는 1988~1992년의 작은 어촌을 배경으로 삼는다."
OTHER = "강하진의 시집 『유리 항구』는 짙은 안개를 그렸다."
RIVAL = "『소금 시계』의 작가는 윤서준입니다."


@pytest.mark.parametrize("interval", ["1988~1992", "1988\\~1992", "1988 ~ 1992", "1988 \\~ 1992"])
@pytest.mark.parametrize("form,sep", [("NFC", "\n\n"), ("NFD", "\r\n\r\n")])
@pytest.mark.parametrize("cap", [500, 3500])
def test_a_numeric_separator_preserves_the_exact_weak_attribution(interval, form, sep, cap):
    line = normalize(form, LEAD.replace("1988~1992", interval))
    source = sep.join(["# 서가", OTHER, line, "[『소금 시계』 안내](/list)", "> " + RIVAL])
    row, = pick(normalize(form, ASK), source, cap)
    assert row["text"] == line and row["heading_path"] == ["서가"]
    assert row["intent_alignment"]["level"] == "weak"
    assert row["char_range"] == [source.index(line), source.index(line) + len(line)]


@pytest.mark.parametrize("kind", ["장편소설", "단편소설", "수필집", "시집"])
@pytest.mark.parametrize("query", [ASK, "『소금 시계』의 글쓴이는 누구인지 원문을 인용해 주세요."])
def test_the_relation_is_not_tied_to_years_or_one_question(kind, query):
    line = f"최한솔의 {kind} 『소금 시계』는 7~9세 아이들을 위한 책입니다."
    row, = pick(query, line)
    assert row["text"] == line and row["intent_alignment"]["level"] == "weak"


@pytest.mark.parametrize("text", [
    LEAD.replace("~", "~~"), LEAD.replace("~", "\\\\~"), LEAD.replace("~", "~약 "),
    LEAD.replace("1988~1992", "당시~1992"), LEAD.replace("1988~1992", "1988~당시"),
    LEAD.replace("~", " ~ ~ "), "~~" + LEAD + "~~", "\x60" + LEAD + "\x60",
    "<main hidden>\n\n" + LEAD + "\n\n</main>", "~~~\n" + LEAD + "\n~~~", "> " + LEAD,
    "    " + LEAD, "[" + LEAD + "](/book)", "![사진](/" + LEAD + ")",
    "| 참고 |\n| --- |\n| " + LEAD + " |", "[자료](/other) " + LEAD, "“" + LEAD + "”",
    "노가람의 중편소설 1~2 『소금 시계』 3~4년 사이의 이야기다.",
])
def test_a_numeric_range_cannot_override_protected_material(text):
    assert "노가람" not in _work_prose(text, numeric_range=True)
    assert not pick(ASK, text)


@pytest.mark.parametrize("text", [
    LEAD.replace("노가람의 중편소설", "소장자 노가람이 구입한"),
    LEAD.replace("노가람", "작자미상"), LEAD.replace("노가람", "기증자"),
    LEAD.replace("중편소설", "목판화"), LEAD.replace("배경으로 삼는다", "배경으로 삼지 않는다"),
    LEAD + "\n\n" + RIVAL, LEAD + "\n\n" + LEAD.replace("노가람", "윤서준"),
    LEAD + " 위 기록은 철회됐습니다.", LEAD + "\n\n그 작가는 다른 사람입니다.", "예시입니다. " + LEAD,
    OTHER + "\n\n『소금 시계』는 2~3월에 별도로 전시된다.",
])
def test_an_uncertain_or_competing_credit_is_not_resolved_by_a_range(text):
    assert not pick(ASK, text)


@pytest.mark.parametrize("field", ["그린이", "옮긴이", "영어판 작가", "사진 작가"])
def test_a_literary_possessive_cannot_answer_another_role(field):
    assert not pick(ASK.replace("저자나 작가", field), LEAD)


@pytest.mark.parametrize("extra", [
    OTHER, "[유리 항구](/other)", "~~" + OTHER + "~~", "> " + OTHER,
    "<em hidden>\n\n" + OTHER + "\n\n</em>", "<main hidden>\n\n" + RIVAL + "\n\n</main>",
    "~~~\n" + OTHER + "\n~~~", "| 서명 |\n|---|\n| " + OTHER + " |",
])
def test_a_broader_section_cannot_reintroduce_a_protected_or_foreign_credit(extra):
    for body in (extra + "\n\n" + LEAD, LEAD + "\n\n" + extra):
        for row in pick(ASK, body):
            assert row["text"] == LEAD and row["intent_alignment"]["level"] == "weak"


@pytest.mark.parametrize("cap", [500, 3500])
async def test_escaped_range_from_static_html_reopens_without_rewriting_the_source(make, cap):
    raw = ("<!doctype html><html lang='ko'><head><title>문학 자료</title></head>"
           f"<body><main><article><p>{LEAD} 마을 사람들의 기억을 더듬어 가는 이야기다.</p>"
           f"<p>{OTHER}</p></article></main></body></html>")
    service = make([])
    address = url("novel")
    service.fetcher.routes[address] = response("novel", raw, "text/html; charset=utf-8")
    for cached in (False, True):
        result = await service.research_web(ASK, urls=[address], max_chars_per_section=cap)
        assert not result["failed_urls"] and not result["unverified_excerpts"]
        assert result["pages"][0]["cached"] is cached and len(service.fetcher.calls) == 1
        row, = result["sections"]
        assert row["text"] == LEAD.replace("~", "\\~") and row["intent_alignment"]["level"] == "weak"
        assert service.read_archive(**row["read_archive_hint"])["markdown"].startswith(row["text"])
        assert not result["intent_diagnostics"]["caller_handoff"]["evidence_counts"]["source_passages"]
        exact_sections(result, service)


def test_the_original_nonrange_markup_guard_is_unchanged():
    body = LEAD.replace("1988~1992년", "1988년") + " [다른 보기](/link)"
    doc = evaluate_document_alignment({"markdown": body}, build_query_plan(ASK))
    assert not doc["eligible"] and doc["reason"] == "work_condition_unbound"
