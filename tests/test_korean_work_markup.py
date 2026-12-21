"""A catalogue credit must survive unrelated blocks and belong to the selected prose."""

from hashlib import sha256
from unicodedata import normalize

import pytest

from local_crawler.decision_rerank import HARD_REJECT_REASONS
from local_crawler.query_intent import (
    build_query_plan, build_unverified_excerpt, evaluate_document_alignment, section_alignment,
)
from test_korean_prose_followup import pick
from test_research_intent import exact_sections, make as make, url


BOOK = "『고래와 자전거』의 글쓴이가 문하진이라고 나와 있나요? 맞으면 그 문장을 인용해 주세요."
RIGHT = "『고래와 자전거』의 글쓴이는 문하진이고 그린이는 장이슬입니다."
WRONG = "『고래와 자전거』의 글쓴이는 장이슬이고 그린이는 문하진입니다."
VENUE = "연극 ‘빈 객석’이 초연된 곳은 매화극장이라는 문장을 원문으로 보여 줘."
STAGE = "연극 ‘빈 객석’은 매화극장에서 초연됐다."
TABLE = "| 관람 안내 | 장소 |\n| --- | --- |\n| 매표 | 별관 |"
HTML = "<table><tr><th>관람 안내</th></tr><tr><td>별관</td></tr></table>"


@pytest.mark.parametrize("other", [
    "개관은 10시~18시입니다.", "R&D 안내", "[문의](/about)", "![사진](/cover.png)",
    "- 관람료 무료", "1. 매표 안내", "행사 **안내**", TABLE, HTML, "~~~\n안내\n~~~",
])
@pytest.mark.parametrize("first", [True, False])
def test_the_credit_is_checked_beside_an_unrelated_block(other, first):
    def page(text):
        return "# 소장품\n\n" + "\n\n".join([other, text] if first else [text, other])

    plan = build_query_plan(BOOK)
    rejected = evaluate_document_alignment({"markdown": page(WRONG)}, plan)
    assert rejected["reason"] == "record_artist_mismatch" and not rejected["eligible"]
    assert not pick(BOOK, page(WRONG))
    doc = evaluate_document_alignment({"markdown": page(RIGHT)}, plan)
    assert doc["eligible"] and doc["work_condition"]
    assert any(RIGHT in s["text"] for s in pick(BOOK, page(RIGHT)))
    assert not section_alignment(WRONG, [], plan, doc)["eligible"]


@pytest.mark.parametrize("query,statement,mismatch", [
    (VENUE, STAGE.replace("초연", "재연"), "work_condition_unbound"),
    (VENUE, STAGE.replace("매화", "진달래"), "quotation_attribute_mismatch"),
    ("『동산』 한국어판의 첫 발행 연도는 1976년이라는 근거를 인용해 줘.",
     "『동산』 영어판은 1976년에 처음 출간됐다.", "work_condition_unbound"),
    ("〈겨울새〉가 목판화라는 문장을 원문으로 보여 줘.",
     "〈겨울새〉는 동판화입니다.", "quotation_attribute_mismatch"),
    (BOOK, RIGHT.replace("고래와 자전거", "돌고래와 자전거"), "record_title_mismatch"),
    ("『산길』의 그린이는 누구야? 한 문장을 인용해 줘.",
     "『산길』의 글쓴이는 장보라입니다.", "work_condition_unbound"),
])
def test_predicate_role_and_edition_keep_their_own_scope(query, statement, mismatch):
    body = normalize("NFD", "# 작품 안내\r\n\r\n" + statement + "\r\n\r\n[관람 방법](intro)")
    doc = evaluate_document_alignment({"markdown": body}, build_query_plan(normalize("NFD", query)))
    assert not doc["eligible"] and doc["reason"] == mismatch


@pytest.mark.parametrize("template", [
    "    {}", "~~~\n{}\n~~~", "\x60{}\x60", "~~{}~~", "> {}", "> 인용\n{}",
    "<del>\n\n{}\n\n</del>", "<blockquote>\n{}\n</blockquote>", "<!--\n\n{}\n\n-->",
    "“{}”", "“지난 예문입니다. {} 이 설명은 오류입니다.”", "<span hidden>\n\n{}\n\n</span>",
    "# 『고래와 자전거』\n\n> {}",
    "<code>{}</code>", "[{}](url)", "![{}](url)", "- {}", "- 묶음\n  {}",
    "| 항목 |\n| --- |\n| {} |", "<table><tr><td>{}</td></tr></table>",
])
def test_protected_and_structured_mentions_cannot_supply_or_contradict_a_credit(template):
    plan = build_query_plan(BOOK)
    doc = evaluate_document_alignment({"markdown": RIGHT}, plan)
    for statement in (RIGHT, WRONG):
        text = template.format(statement)
        held = evaluate_document_alignment({"markdown": text}, plan)
        assert held["reason"] not in HARD_REJECT_REASONS
        assert not held.get("work_condition") and not held.get("work_credit")
        assert not section_alignment(text, [], plan, doc)["eligible"]
        assert not pick(BOOK, text)
        both = evaluate_document_alignment({"markdown": text + "\n\n" + RIGHT}, plan)
        assert both["eligible"] and both["work_condition"]


def test_an_ordinary_title_mention_cannot_supply_the_credit_from_a_code_sample():
    assert not pick(BOOK, "『고래와 자전거』 소개입니다.\n\n~~~\n" + RIGHT + "\n~~~")


@pytest.mark.parametrize("protected", [
    "> " + RIGHT,
    "~~~\n" + "들어가기 " * 98 + "\n" + RIGHT + "\n" + "읽기 " * 500 + "\n~~~",
])
def test_a_protected_credit_at_the_start_does_not_license_a_truncated_preview(protected):
    body = protected + "\n\n" + ("관람을 마치고 안내 데스크를 방문하세요. " * 85) + "\n\n" + RIGHT
    page = {"url": url("show"), "markdown": body, "devdocs": {
        "content_sha256": sha256(body.encode()).hexdigest(), "retrieved_at": "now",
    }}
    plan = build_query_plan(BOOK)
    doc = evaluate_document_alignment(page, plan)
    assert doc["eligible"] and doc["work_condition"]
    assert build_unverified_excerpt(page, dict(doc, support_level="weak_unverified"), plan) is None


@pytest.mark.parametrize("cap", [500, 3500])
async def test_the_same_mixed_page_reopens_only_the_correct_role(make, cap):
    body = "# 상설 전시장\n\n[방문 안내](guide)\n\n" + WRONG
    service = make([("credit", "상설 전시장", body)])
    options = dict(urls=[url("credit")], max_chars_per_section=cap)
    rejected = await service.research_web(BOOK, **options)
    assert rejected["pages"][0]["intent_alignment"]["reason"] == "record_artist_mismatch"
    assert not rejected["sections"] and not rejected["unverified_excerpts"]
    found = await service.research_web(BOOK.replace("문하진", "장이슬"), **options)
    assert found["pages"][0]["cached"] and len(service.fetcher.calls) == 1
    assert any(WRONG in row["text"] for row in found["sections"])
    exact_sections(found, service)
