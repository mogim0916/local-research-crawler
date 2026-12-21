"""Named credits in conditional requests to quote an existing source."""

import unicodedata

import pytest

from local_crawler._korean_work_credit import work_conflict
from local_crawler.query_intent import build_query_plan, evaluate_document_alignment, section_alignment
from test_research_intent import exact_sections, make as make, url


BOOK = "『오래된 우물』의 글쓴이가 하도현이라고 나와 있나요? 맞으면 그 문장을 인용해 주세요."
PRINT = "판화 〈눈구름〉의 작가도 최푸름이라고 했어? 그렇게 쓴 문장이 있으면 그대로 인용해 줘."
LABEL = "소장품전 안내에 〈물방울〉의 작가가 안소담이라고 적혀 있으면 해당 대목을 그대로 인용해 줘."
RIGHT = "〈물방울〉의 작가는 안소담입니다."


@pytest.mark.parametrize("query,other,requested,correct", [
    (BOOK, "『오래된 우물』의 글쓴이는 장아름이고 그린이는 하도현입니다.", "하도현", "장아름"),
    (PRINT, "사진 〈눈구름〉의 작가는 최푸름이다. 판화 〈눈구름〉의 작가는 유하경이다.", "최푸름", "유하경"),
    (LABEL, RIGHT.replace("안소담", "한서진"), "안소담", "한서진"),
])
async def test_named_role_is_required_even_in_a_followup(make, query, other, requested, correct):
    body = "# 전시실\n\n전시장에는 겨울에 공개한 신작이 놓였습니다.\n\n" + other
    service = make([("catalogue", "전시실", body)])
    address = url("catalogue")
    result = await service.research_web(query, urls=[address])
    assert result["pages"][0]["intent_alignment"]["reason"] == "record_artist_mismatch"
    assert not result["sections"] and not result["unverified_excerpts"]
    found = await service.research_web(query.replace(requested, correct), urls=[address])
    assert found["pages"][0]["cached"] and len(service.fetcher.calls) == 1
    assert any(other in section["text"] for section in found["sections"])
    exact_sections(found, service)


@pytest.mark.parametrize("role", ["글쓴이", "소장자"])
async def test_another_role_cannot_supply_the_section_for_a_confirmed_credit(make, role):
    other = f"판화 〈눈구름〉의 {role}는 구가람입니다."
    right = "판화 〈눈구름〉의 작가는 최푸름입니다."
    body = f"# 작품전\n\n## 첫 전시실\n\n{other}\n\n## 다음 전시실\n\n{right}"
    service = make([("show", "작품전", body)])
    result = await service.research_web(PRINT, urls=[url("show")])
    assert any(right in section["text"] for section in result["sections"])
    assert all(other not in section["text"] for section in result["sections"])
    exact_sections(result, service)


def test_only_a_local_exact_credit_supports_the_inflected_label():
    plan = build_query_plan(unicodedata.normalize("NFD", LABEL))
    document = evaluate_document_alignment({"markdown": RIGHT}, plan)
    assert document["eligible"] and "작가가" in document["positive_body_terms"]
    assert not document["semantic_truth_verified"]
    assert "작가가" in section_alignment(RIGHT, [], plan, document)["matched_terms"]
    assert "작가가" not in section_alignment(RIGHT, [], plan, document, protected=True)["matched_terms"]
    for text in ["〈물방울〉의 소장자는 안소담입니다.", "〈물방울〉의 작가는 미상입니다.",
                 "〈별빛〉의 작가는 안소담입니다.", "# " + RIGHT]:
        assert "작가가" not in section_alignment(text, [], plan, document)["matched_terms"]


@pytest.mark.parametrize("body", [
    "    " + RIGHT, "```text\n" + RIGHT + "\n```", "# " + RIGHT, "예시 " + RIGHT,
    RIGHT + " 작가 표기는 추정이다.", RIGHT + " 작가에 관한 논쟁이 이어졌다.",
    RIGHT + " 이 설명은 사실이 아니다.", RIGHT + " " + RIGHT.replace("안소담", "안소담이"),
])
def test_do_not_supply_an_inflection_from_uncertain_or_protected_text(body):
    document = evaluate_document_alignment({"markdown": body}, build_query_plan(LABEL))
    assert "작가가" not in document["positive_body_terms"]


@pytest.mark.parametrize("answer", ["작가는 미상입니다.", "작가는 밝혀지지 않았습니다."])
async def test_unknown_can_answer_an_open_question(make, answer):
    query = "도예관의 〈겨울 하늘〉의 작가는 누구야? 작가가 나온 부분을 인용해 줘."
    body = "# 전시실\n\n〈겨울 하늘〉의 " + answer
    service = make([("catalogue", "전시실", body)])
    result = await service.research_web(query, urls=[url("catalogue")])
    assert any(answer in section["text"] for section in result["sections"])
    exact_sections(result, service)


@pytest.mark.parametrize("text", [
    "사진 〈눈구름〉의 작가는 유하경이다.",
    "판화 〈눈구름〉의 작가는 미상이다.",
    "판화 〈눈구름〉의 작가는 유하경이 아니다.",
    "판화 〈눈구름〉의 작가는 유하경이다. 다만 작가 귀속에 이견이 있다.",
    "판화 〈눈구름〉의 작가는 유하경이다. 판화 〈눈구름〉의 작가는 최푸름이다.",
    "〈눈구름〉의 작가는 최푸름이다. 판화 〈가을〉의 작가는 최푸름이다.",
])
def test_irrelevant_uncertain_or_conflicting_sources_are_not_decisive(text):
    assert work_conflict(PRINT, text) is None


@pytest.mark.parametrize("query", [
    BOOK.split("?")[0] + "? 그림의 색깔을 그대로 인용해 주세요.",
    BOOK.split("?")[0] + "? 그 배경을 그대로 인용해 주세요.",
    BOOK.replace("인용해 주세요", "인용한 기사를 찾아 주세요"),
    BOOK.replace("맞으면", "비교해서"),
    BOOK.replace("하도현이라고", "누구라고"),
])
def test_a_different_question_or_a_search_is_not_a_requested_credit(query):
    assert work_conflict(query, "『오래된 우물』의 글쓴이는 장아름입니다.") is None
