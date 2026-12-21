"""Paired work claims in synthetic prose. No live search or model calls."""

import unicodedata

import pytest

from local_crawler._korean_work_credit import work_evidence
from local_crawler.decision_rerank import HARD_REJECT_REASONS
from local_crawler.query_intent import (
    build_query_plan, build_unverified_excerpt, evaluate_document_alignment, section_alignment,
)
from local_crawler.universal_research import _apply_document_decision
from test_research_intent import exact_sections, make as make, url


DRAW = "소식지에 『무늬 정류장』의 삽화를 마다은이 그렸다고 적을 건데, 그 근거를 원문 그대로 인용해 줘."
DRAWING = "『무늬 정류장』의 삽화는 마다은이 그렸습니다."
VENUE = "연극 ‘첫 차와 막차’가 초연된 곳은 솔잎극장이라는 문장을 원문으로 보여 줘."
PREMIERE = "연극 ‘첫 차와 막차’는 솔잎극장에서 초연됐다."
YEAR = "서지 메모를 준비해요. 밤톨출판사에서 『잡초의 날씨』 일본어판을 2013년에 처음 냈다는 문구를 인용해 줘."
EDITION = "밤톨출판사는 2013년에 『잡초의 날씨』 일본어판을 처음 펴냈다."
MEDIUM = "〈낚싯배와 고양이〉는 동판화라는 근거를 원문에서 한 줄 인용해 줘."
ART = "〈낚싯배와 고양이〉는 얇은 금속판에 찍은 동판화다."
TRANSLATOR = "『비 내린 토요일』 번역자가 전지수라는 근거를 한 줄 따 줘."
TRANSLATED = "『비 내린 토요일』을 우리말로 옮긴 이는 전지수입니다."
STORY = "주인공은 우산을 잘못 가져가 소동을 벌인다."
FILLER = "한겨울을 지나 장마가 왔다. 매화꽃이 피고 동네 주민들은 장터에서 다시 만났다. " * 18


@pytest.mark.parametrize("cap", [500, 3500])
@pytest.mark.parametrize("query,statement,asked,other", [
    (DRAW, DRAWING, "마다은", "이지율"),
    (VENUE, PREMIERE, "솔잎", "바다"),
    (YEAR, EDITION, "2013", "2022"),
    (MEDIUM, ART, "동판화", "석판화"),
    (TRANSLATOR, TRANSLATED, "전지수", "한예름"),
])
async def test_against_the_same_long_revision(make, cap, query, statement, asked, other):
    actual = statement.replace(asked, other)
    body = f"# 기획 기록\n\n{FILLER}\n\n{STORY}\n\n{actual}\n\n{FILLER}"
    service = make([("catalogue", "기획 기록", body)])
    options = dict(urls=[url("catalogue")], max_chars_per_section=cap)
    rejected = await service.research_web(query, **options)
    page = rejected["pages"][0]
    assert page["status"] == "read" and page["total_chars"] > 500
    assert not rejected["sections"] and not rejected["unverified_excerpts"]
    assert not page["intent_alignment"]["eligible"]
    assert page["intent_alignment"]["reason"] in rejected["intent_diagnostics"]["caller_handoff"]["reasons"]
    accepted = await service.research_web(query.replace(asked, other), **options)
    assert accepted["pages"][0]["cached"] and len(service.fetcher.calls) == 1
    assert any(actual in row["text"] for row in accepted["sections"])
    assert not accepted["pages"][0]["intent_alignment"]["semantic_truth_verified"]
    assert not accepted["intent_diagnostics"]["caller_handoff"]["semantic_truth_verified"]
    exact_sections(accepted, service)


@pytest.mark.parametrize("query,source", [
    (VENUE, PREMIERE.replace("초연", "재연")),
    (VENUE, PREMIERE.replace("연극", "뮤지컬")),
    (VENUE, PREMIERE.replace("초연", "개막")),
    (VENUE, "연극 ‘첫 차와 막차’는 관객이 호평했다. " + PREMIERE.replace("첫 차와 막차", "별난 하루")),
    (YEAR, EDITION.replace("일본어판", "영어판")),
    (YEAR, EDITION.replace("밤톨출판사", "골목출판사")),
    (YEAR, EDITION.replace("처음 펴냈다", "재발행했다")),
    (YEAR, EDITION.replace("처음 펴냈다", "번역했다")),
    (DRAW, "『무늬 정류장』의 글은 마다은이 썼다. 『흐르는 물』의 그림은 마다은이 그렸다."),
    (TRANSLATOR, "『비 내린 토요일』의 글쓴이는 전지수다. 『새의 집』의 옮긴이는 전지수다."),
    (TRANSLATOR, "『비 내린 토요일』의 번역자는 미상이고 기증자는 전지수다."),
    (TRANSLATOR.replace("번역자", "영어판 번역자"), TRANSLATED),
    (MEDIUM, ART + " " + ART.replace("동판화", "석판화")),
    (MEDIUM, "〈낚싯배와 고양이〉의 포스터는 동판화다."),
    ("창작극단이 올린 " + VENUE, "솜털극단의 " + PREMIERE),
    ("정태현 화가의 " + MEDIUM, "진하라 화가의 " + ART),
])
def test_another_action_or_scope_does_not_prove_the_opposite(query, source):
    plan = build_query_plan(query)
    document = evaluate_document_alignment({"markdown": source}, plan)
    assert not document["eligible"] and document["reason"] == "work_condition_unbound"
    assert document["reason"] not in HARD_REJECT_REASONS
    assert work_evidence(query, source).conflict is None


@pytest.mark.parametrize("query,positive,negative", [
    (VENUE, PREMIERE, "연극 ‘첫 차와 막차’는 바다극장에서 초연됐고 〈주말〉은 솔잎극장에서 초연됐다."),
    ("오페라 《한여름 밤》의 초연 장소가 노을홀이라는 근거를 그대로 인용해 줘.",
     "오페라 《한여름 밤》은 노을홀에서 초연되었습니다.", "오페라 《한여름 밤》은 시민회관에서 초연되었습니다."),
    ("『창가의 연필』 한국어판의 첫 발행 연도는 2017년이라는 문장을 인용해 줘.",
     "『창가의 연필』 한국어판은 2017년 처음 출간됐다.", "『창가의 연필』 한국어판은 2016년 처음 출간됐다."),
    ("〈붉은 담장〉의 제작 기법은 목판화라는 걸 뒷받침하는 원문을 보여 주세요.",
     "〈붉은 담장〉은 먹으로 찍어 낸 목판화입니다.", "〈붉은 담장〉은 먹으로 찍어 낸 석판화입니다."),
    ("〈연꽃 두 송이〉가 목판화라는 근거를 원문에서 인용해 주세요.",
     "〈연꽃 두 송이〉는 목판화 기법으로 제작됐습니다.", "〈연꽃 두 송이〉는 석판화로 제작했습니다."),
    ("『차가운 손』이 단편소설이라는 근거를 인용해 줘.",
     "『차가운 손』은 단편이다.", "『차가운 손』은 장편소설이다."),
    ("『노랑 뱃지』를 처음 발행한 해는 1985년이라는 문장을 인용해 줘.",
     "『노랑 뱃지』는 1985년에 처음 발간됐습니다.", "『노랑 뱃지』는 1986년에 처음 발행됐다."),
])
def test_compatible_predicates_and_explicitly_different_values(query, positive, negative):
    for form in ("NFC", "NFD"):
        def local(value):
            return unicodedata.normalize(form, value)
        assert work_evidence(local(query), local(positive)).bound
        assert work_evidence(local(query), local(negative)).conflict == "quotation_attribute_mismatch"


@pytest.mark.parametrize("query,right,wrong", [
    (VENUE, PREMIERE, PREMIERE.replace("솔잎", "달빛")),
    (YEAR, EDITION, EDITION.replace("2013", "2018")),
    (DRAW, DRAWING, DRAWING.replace("마다은", "조영현")),
])
def test_a_withdrawn_statement_cannot_be_reused_after_subsequent_changes(query, right, wrong):
    cancelled = right + " 이 발표는 취소됐습니다."
    assert work_evidence(query, cancelled).bound is False
    revised = cancelled + " " + wrong + " 앞선 기록을 철회합니다. " + right
    assert work_evidence(query, revised).bound is True
    repeated = revised + " 위 내용을 정정합니다. " + wrong
    assert work_evidence(query, repeated).bound is False
    assert not work_evidence(query, right + " 이 발표는 취소되지 않았습니다.").conflict


def test_matching_and_mismatched_editions_cannot_supply_each_others_passages():
    wrong = EDITION.replace("일본어판", "영어판")
    body = wrong + "\n\n" + EDITION
    plan = build_query_plan(YEAR)
    doc = evaluate_document_alignment({"markdown": body}, plan)
    assert doc["eligible"]
    assert section_alignment(EDITION, [], plan, doc)["eligible"]
    assert not section_alignment(wrong, [], plan, doc)["eligible"]
    assert not section_alignment(EDITION.split("에 ")[1], [], plan, doc)["eligible"]
    assert not section_alignment(EDITION, [], plan, doc, protected=True)["eligible"]


@pytest.mark.parametrize("query,earlier,replacement", [
    (VENUE, PREMIERE, "연극 ‘첫 차와 막차’의 초연 장소는 솔잎극장이 아니라 아침극장이다."),
    (YEAR, EDITION, "밤톨출판사 『잡초의 날씨』 일본어판의 첫 발행 연도는 2013년이 아니라 2012년입니다."),
    (MEDIUM, ART, "〈낚싯배와 고양이〉는 동판화가 아니라 석판화다."),
    (MEDIUM, ART, "〈낚싯배와 고양이〉는 동판화가 아닙니다."),
    ("『빈 의자』의 글쓴이가 정태현이라는 근거를 인용해 줘.", "『빈 의자』의 글쓴이는 정태현이다.",
     "『빈 의자』의 글쓴이는 정태현이 아니다."),
    ("『빈 의자』의 글쓴이가 정태현이라는 근거를 인용해 줘.", "『빈 의자』의 글쓴이는 정태현이다.",
     "『빈 의자』의 글쓴이는 정태현이 아니라 문여진이다."),
])
def test_positive_sentence_before_explicit_correction_is_not_sufficient(query, earlier, replacement):
    assert work_evidence(query, earlier + " " + replacement).bound is False


def test_translating_the_book_is_not_releasing_that_edition():
    source = "밤톨출판사는 『잡초의 날씨』 일본어판을 2013년에 번역하고 2018년에 처음 발행했다."
    assert not evaluate_document_alignment({"markdown": source}, build_query_plan(YEAR))["eligible"]
    assert work_evidence(YEAR.replace("2013", "2018"), source).bound


@pytest.mark.parametrize("query,statement", [
    (DRAW, DRAWING + " 글쓴이를 정정합니다."),
    (DRAW, DRAWING + " 『들판』의 작가는 한예름이다. 이 기록은 취소됐다."),
    (DRAW, DRAWING + " 이 책의 초판 발행 연도를 정정합니다."),
    (MEDIUM, ART + " 판화 강좌는 취소됐습니다."),
    (VENUE, PREMIERE + " 출판사의 책 배포는 취소됐다."),
    (YEAR, EDITION + " 표지 문구를 정정합니다."),
])
def test_unrelated_corrections_do_not_erase_an_explicit_fact(query, statement):
    assert work_evidence(query, statement).bound


@pytest.mark.parametrize("query,source", [
    (MEDIUM, "〈낚싯배와 고양이〉는 작가의 초기 동판화다."),
    (VENUE, "연극 ‘첫 차와 막차’는 지난해 솔잎극장에서 초연됐다."),
    (VENUE, "연극 ‘첫 차와 막차’의 초연은 솔잎극장에서 열렸다."),
    (YEAR, EDITION.replace("2013년에", "2013년 9월에")),
    ("『문 밖의 꽃』은 중편소설이라는 근거를 인용해 줘.", "『문 밖의 꽃』은 성장 과정을 그린 중편소설이다."),
])
def test_additional_description_is_not_an_opposing_value(query, source):
    assert evaluate_document_alignment({"markdown": source}, build_query_plan(query))["eligible"]


def test_catalogue_heading_only_identifies_the_institution_not_the_work_fact():
    query = "도란미술관의 " + MEDIUM
    plan = build_query_plan(query)
    doc = evaluate_document_alignment({"markdown": "# 도란미술관 소장품\n\n" + ART}, plan)
    assert doc["eligible"]
    assert section_alignment(ART, ["도란미술관 소장품"], plan, doc)["eligible"]
    assert not section_alignment(ART, ["들판미술관 소장품"], plan, doc)["eligible"]
    assert not section_alignment("동판화다.", ["도란미술관 소장품", "〈낚싯배와 고양이〉"], plan, doc)["eligible"]


def test_selected_and_fallback_passages_must_have_the_requested_edition():
    plan = build_query_plan(YEAR)
    page = {
        "markdown": EDITION.replace("일본어판", "독일어판") + "\n\n" + FILLER * 3 + "\n\n" + EDITION,
        "url": url("book"), "devdocs": {"retrieved_at": "now", "content_sha256": "unused"},
    }
    doc = evaluate_document_alignment(page, plan)
    assert doc["eligible"] and doc["work_condition"]
    weak = dict(doc, support_level="weak_unverified", reason="partial_meaning_support")
    assert build_unverified_excerpt(page, weak, plan) is None
    assert build_unverified_excerpt(page, dict(weak, work_condition=False), plan) is not None


def test_model_support_cannot_reassign_a_different_edition():
    plan = build_query_plan(YEAR)
    page = {"markdown": EDITION.replace("일본어판", "영어판")}
    unbound = evaluate_document_alignment(page, plan)
    decision = {
        "choice": "same_sense_relevant", "score": 2.0, "choice_confidence": 1.0, "score_confidence": 1.0,
        "request_direction": "support_claim", "request_direction_confidence": 1.0,
        "claim_stance": "supports", "claim_stance_confidence": 1.0, "preview_complete": True,
    }
    judged = _apply_document_decision(unbound, decision, page, plan)
    assert not judged["eligible"] and judged["reason"] == "work_condition_unbound"
    assert not judged["semantic_truth_verified"]


def test_a_later_explicit_correction_can_resolve_disputed_credits():
    wrong = DRAWING.replace("마다은", "남지현")
    assert work_evidence(DRAW, wrong + " " + DRAWING).bound is False
    assert work_evidence(DRAW, wrong + " " + DRAWING + " 정정: " + DRAWING).bound


def test_other_roles_alone_cannot_answer_an_open_question():
    query = "도서관에서 소개한 『새벽 비』의 그린이가 누구인지 문장을 그대로 인용해 줘."
    plan = build_query_plan(query)
    author = "『새벽 비』의 글쓴이는 한예름입니다."
    rival = "『낮달』의 그린이는 정한별이다."
    for body in (author, author + " " + rival):
        doc = evaluate_document_alignment({"markdown": body}, plan)
        assert not doc["eligible"] and doc["reason"] == "work_condition_unbound"
    for answer in ("그린이는 미상입니다.", "책 속 그림은 오민희 작가의 작품입니다.",
                   "『새벽 비』의 그린이는 밝혀지지 않았다.", "『새벽 비』의 그린이는 오민희입니다."):
        doc = evaluate_document_alignment({"markdown": author + " " + answer + " " + rival}, plan)
        assert doc["eligible"]


@pytest.mark.parametrize("query,source,required", [
    ("『비 내린 토요일』의 옮긴이는 누구인지 한 문장을 인용해 줘.",
     "『비 내린 토요일』의 옮긴이는 미상입니다.", "미상"),
    ("〈낚싯배와 고양이〉가 동판화라는 주장을 반박할 원문을 인용해 줘.",
     "〈낚싯배와 고양이〉는 동판화가 아니라 목판화다.", "동판화가 아니라 목판화"),
    ("연극 ‘첫 차와 막차’가 솔잎극장에서 초연된 게 맞는지 확인하고 원문을 보여 줘.",
     PREMIERE.replace("솔잎", "새벽"), "새벽극장"),
    (MEDIUM, "〈낚싯배와 고양이〉는 석판화가 아니라 동판화다.", "석판화가 아니라 동판화"),
    ("〈길가의 풀〉은 석판화라는 근거를 원문으로 보여 줘.",
     "〈길가의 풀〉은 목판화가 아니라 석판화다.", "목판화가 아니라 석판화"),
    (MEDIUM, "〈낚싯배와 고양이〉는 동판화와 석판화를 결합한 작품이다.", "동판화와 석판화"),
])
async def test_preserve_questions_corrections_and_combined_media(make, query, source, required):
    service = make([("gallery", "작품 소개", "# 작품 소개\n\n" + source)])
    result = await service.research_web(query, urls=[url("gallery")])
    assert any(required in section["text"] for section in result["sections"])
    exact_sections(result, service)
