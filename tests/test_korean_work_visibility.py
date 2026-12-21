"""Keep visible attributions separate from raw HTML examples in Markdown."""

from unicodedata import normalize

import pytest

from local_crawler.query_intent import _work_prose, build_query_plan, evaluate_document_alignment
from test_korean_prose_claim_boundaries import ask
from test_korean_prose_followup import pick
from test_korean_work_markup import BOOK, RIGHT, WRONG
from test_research_intent import exact_sections, make as make, response, url


REFUTE = "『고래와 자전거』의 글쓴이가 문하진이라는 주장을 반박하는 근거만 인용해 주세요."
QUOTED = ask("『고래와 자전거』의 글쓴이는 문하진이다", "반박")


@pytest.mark.parametrize("template", [
    "<main hidden>\n\n{}\n\n</main>",
    "<EM aria-hidden='true'>\n\n{}\n\n</em  >",
    "<extra-info style='visibility:hidden'>\n\n{}\n\n</extra-info>",
    "<main hidden>\n\n<main>앞부분</main>\n\n{}\n\n</main>",
    "<main hidden>\n\n<em title='</main>'>안내</em>\n\n{}\n\n</main>",
    "<em hidden>\n\n<!-- </em> -->\n\n{}\n\n</em>",
    "<aside hidden>\n\n<script>var q='</aside>';</script>\n\n{}\n\n</aside>",
    "<em hidden/>\n\n{}", "<main hidden>\n\n{}\n\n</mainly>",
])
def test_html_hidden_only_is_neither_a_credit_nor_a_rebuttal(template):
    for query, statement in ((BOOK, RIGHT), (REFUTE, WRONG), (QUOTED, WRONG)):
        body = template.format(statement)
        assert statement not in _work_prose(body)
        doc = evaluate_document_alignment({"markdown": body}, build_query_plan(query))
        assert not doc.get("work_condition") and doc["reason"] == "work_condition_unbound"
        assert not pick(query, body)


@pytest.mark.parametrize("form,sep", [("NFC", "\n\n"), ("NFD", "\r\n\r\n")])
@pytest.mark.parametrize("first", [True, False])
@pytest.mark.parametrize("query,visible,hidden", [
    (BOOK, RIGHT, WRONG), (REFUTE, WRONG, RIGHT), (QUOTED, WRONG, RIGHT),
])
def test_only_the_visible_credit_is_quoted_in_either_order(form, sep, first, query, visible, hidden):
    excluded = sep.join(["<main hidden>", "<main>추가 기록</main>", hidden, "</main>"])
    parts = [visible, excluded]
    body = normalize(form, sep.join(parts if first else reversed(parts)))
    scope = _work_prose(body)
    assert len(scope) == len(body) and normalize(form, hidden) not in scope
    row, = pick(normalize(form, query), body)
    assert row["text"] == normalize(form, visible)


@pytest.mark.parametrize("other", [
    "<img hidden src='photo.png'>", "<hr>", "<br />", "<input type='hidden'>",
    "~~~html\n<main hidden>\n~~~", "> <em hidden>", "\x60<aside hidden>\x60",
])
def test_examples_and_void_tags_do_not_hide_a_subsequent_credit(other):
    body = other + "\n\n" + RIGHT
    doc = evaluate_document_alignment({"markdown": body}, build_query_plan(BOOK))
    assert doc["eligible"] and doc["work_condition"]
    assert any(RIGHT in r["text"] for r in pick(BOOK, body))


@pytest.mark.parametrize("kind", ["text/markdown", "text/html; charset=utf-8"])
@pytest.mark.parametrize("cap", [500, 3500])
async def test_markdown_and_static_html_keep_their_own_source_bytes(make, kind, cap):
    excluded = "<main hidden>\n\n" + WRONG + "\n\n</main>"
    # A leading HTML tag alone is rejected by the Markdown MIME reader.
    body = "# 전시 소식\n\n" + excluded + "\n\n" + RIGHT
    if kind.startswith("text/html"):
        body = ("<!doctype html><html lang='ko'><head><title>기획 전시</title></head>"
                "<body><article><h1>작품 안내</h1><p>겨울 동안 모은 자료를 시민들에게 공개합니다.</p>"
                + excluded + "<p>" + RIGHT + "</p><p>관람 안내는 평일에 확인해 주세요.</p></article></body></html>")
    service = make([])
    address = url("exhibition")
    service.fetcher.routes[address] = response("exhibition", body, kind)
    for cached in (False, True):
        found = await service.research_web(BOOK, urls=[address], max_chars_per_section=cap)
        page, = found["pages"]
        assert page["cached"] is cached and len(service.fetcher.calls) == 1
        source = service.archive.get(address, 3600)["markdown"]
        assert (WRONG in source) == (kind == "text/markdown")
        assert any(RIGHT in row["text"] for row in found["sections"])
        assert all(WRONG not in row["text"] for row in found["sections"] + found["unverified_excerpts"])
        exact_sections(found, service)
