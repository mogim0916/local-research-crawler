"""A repeated value is not necessarily agreement about the requested action."""

from copy import deepcopy
from unicodedata import normalize

import pytest

from local_crawler import universal_research as research
from local_crawler.query_intent import _refutation_or_check_query, build_query_plan
from test_korean_prose_followup import PAD, pick
from test_research_intent import exact_sections, make as make, url


TOPIC = "달라래 바다축제 소묘 부문은 만 23세"
YES = TOPIC + "도 참가할 수 있다"
NO = TOPIC + "도 참가할 수 없다"
ALLOWED = TOPIC + "가 참가할 수 있습니다."
DENIED = TOPIC + "가 참가할 수 없습니다."


@pytest.mark.parametrize("verb", ["반박하는", "부정하는", "부인하는"])
@pytest.mark.parametrize("claim,source,same", [
    (YES, ALLOWED, True), (YES, DENIED, False), (NO, ALLOWED, False), (NO, DENIED, True),
    (YES.replace("참가할 수 있다", "입장이 가능하다"), TOPIC + "가 입장이 불가능합니다.", False),
    (NO.replace("참가할 수 없다", "관람하지 못한다"), TOPIC + "가 관람할 수 있습니다.", False),
])
def test_the_audience_does_not_determine_the_action_polarity(verb, claim, source, same):
    counter = claim + f"는 말을 {verb} 대목만 인용해 줘."
    support = claim + "는 말을 지지하는 근거만 보여 줘."
    assert _refutation_or_check_query(build_query_plan(counter))
    assert not pick(counter if same else support, source)
    for q in [support if same else counter, claim + "는 말이 맞나요?"]:
        row, = pick(q, source)
        assert row["text"] == source


@pytest.mark.parametrize("text", [
    "부정행위 방지 교육의 수강 조건을 알려 줘.",
    "『주장을 부정하는 법』의 저자가 누구인지 알려 줘.",
    YES + "는 주장을 부정하지 말고 지지하는 문장만 보여 줘.",
    YES + "는 말을 부정할 수 없는 근거만 보여 줘.",
    YES + "는 말을 부정하는 글이 아니라 지지하는 글을 원해.",
])
def test_a_noun_title_or_negated_request_is_not_a_rebuttal(text):
    assert not _refutation_or_check_query(build_query_plan(text))


@pytest.mark.parametrize("verb", ["부정", "반박"])
def test_an_explicitly_negated_counter_request_does_not_reverse_support(verb):
    q = YES + f"는 말을 {verb}하는 글이 아니라 지지하는 근거만 인용해 줘."
    assert not pick(q, DENIED)
    assert pick(q, ALLOWED)[0]["text"] == ALLOWED


@pytest.mark.parametrize("ages", ["23세 이하는", "24세 미만은", "22세 초과는", "23세 이상은"])
def test_an_age_inside_a_prohibited_range_is_not_permission(ages):
    denial = DENIED.replace("23세가", ages)
    assert not pick(YES + "는 근거만 보여 줘.", denial)
    assert pick(YES + "는 소식을 부정하는 구절만 인용해 줘.", denial)[0]["text"] == denial


@pytest.mark.parametrize("other", [
    DENIED.replace("23세", "32세"), DENIED.replace("참가", "관람"),
    DENIED.replace("바다축제", "바다축제 오후"),
])
@pytest.mark.parametrize("reverse", [False, True])
def test_a_different_audience_action_or_session_does_not_supply_a_refutation(other, reverse):
    claim, answer = YES, DENIED
    if "오후" in other:
        claim, answer = (s.replace("바다축제", "바다축제 오전") for s in (claim, answer))
    q = claim + "는 소식을 부정하는 문장만 인용해 줘."
    pair = [other, answer]
    row, = pick(q, "\n\n".join(pair[::-1] if reverse else pair))
    assert row["text"] == answer
    assert not pick(q, other)


@pytest.mark.parametrize("answer", [
    TOPIC + "가 참가할 수 없다는 말은 사실이 아닙니다.",
    TOPIC + "가 참가할 수 없는 것은 아닙니다.",
    TOPIC + "가 참가할 수 있지만 만 25세는 참가할 수 없습니다.",
    TOPIC + "가 참가할 수 있으며 보호자는 입장할 수 없습니다.",
    TOPIC + "가 대리인을 통해서만 참가할 수 있습니다.",
    DENIED + "\n\n다만 보호자와 함께 오면 참가할 수 있습니다.",
])
def test_compound_or_indirect_polarity_requires_the_complete_qualification(answer):
    for verb in ("부정", "지지"):
        q = YES + f"는 말을 {verb}하는 문장만 인용해 줘."
        for row in pick(q, answer + PAD):
            assert answer in row["text"] and row["intent_alignment"]["level"] == "weak"
    assert answer in pick(YES + "는 말이 맞나요?", answer + PAD)[0]["text"]


@pytest.mark.parametrize("cap", [500, 3500])
@pytest.mark.parametrize("form", ["NFC", "NFD"])
def test_a_contrary_count_keeps_the_body_sentence_even_next_to_a_matching_heading(cap, form):
    sentence = "별울림 소식지는 월간 부록을 123부 인쇄했다."
    body = normalize(form, "# 별울림 소식지 월간 부록\n\n" + sentence + PAD)
    for ending in ["는 정보가 틀렸음을 알릴 원문만 줘.", "는 말을 부정하는 구절만 인용해 줘."]:
        q = sentence[:-1] + ending
        assert not pick(normalize(form, q), body, cap)
        row, = pick(normalize(form, q.replace("123", "132")), body, cap)
        assert row["text"] == normalize(form, sentence)
        assert row.get("quote_eligible", True) and row["intent_alignment"]["level"] == "weak"


def test_the_same_number_can_be_part_of_an_explicit_denial():
    claim = "은가람 안내소는 설문지를 17장 인쇄했다는 "
    denial = "은가람 안내소는 설문지를 17장 인쇄하지 않았습니다."
    assert not pick(claim + "문장만 인용해 줘.", denial)
    assert pick(claim + "말을 반박해 줘.", denial)[0]["text"] == denial


@pytest.mark.parametrize("amount", ["대략 17장", "17장 미만", "17장 이상", "최대 17장", "17장 내외"])
def test_a_qualified_count_is_not_a_literal_equality(amount):
    claim = "은가람 안내소는 설문지를 17장 인쇄했다는 "
    answer = f"은가람 안내소는 설문지를 {amount} 인쇄했다."
    for ending in ["근거만 찾아 줘.", "말을 부정하는 구절만 인용해 줘."]:
        row, = pick(claim + ending, answer)
        assert row["text"] == answer and row["intent_alignment"]["level"] == "weak"


@pytest.mark.parametrize("cap", [500, 3500])
def test_expired_rule_and_current_conditions_travel_together(cap):
    former = "효력 만료. 밝은누리 교육관 참가자는 준비 과정을 생략해도 수강할 수 있습니다."
    current = "현행 방침. 밝은누리 교육관 참가자는 준비 과정을 먼저 마쳐야 합니다."
    pair = former + "\n\n" + current
    claim = "밝은누리 교육관 참가자는 준비 과정을 생략해도 수강할 수 있다는 "
    assert not pick(claim + "문장만 인용해 줘.", former, cap)
    for ending in ["소식을 부정하는 대목만 인용해.", "말이 맞나요?"]:
        q = claim + ending
        row, = pick(q, pair + PAD, cap)
        assert row["text"] == pair and row["intent_alignment"]["level"] == "weak"
        rival = pair.replace("현행 방침. 밝은누리 교육관", "현행 방침. 노을 도서관")
        assert all("노을 도서관" not in r["text"] for r in pick(q, rival + PAD, cap))


@pytest.mark.parametrize("cap", [500, 3500])
async def test_a_weekday_denial_survives_archive_reread_and_projection(make, cap, monkeypatch):
    old = "이전 공고는 솔샘 다락 사진전이 수요일에 열린다고 했습니다."
    no = "솔샘 다락 사진전은 수요일에 열리지 않았습니다."
    note = old + "\n\n정정합니다. " + no
    claim = "솔샘 다락 사진전이 수요일에 열렸다는 "
    support = claim + "문장만 인용해 줘."
    assert not pick(support, no, cap)
    service = make([("notice", "사진전 소식", "# 사진전 소식\n\n" + note + PAD)])
    for ending in ["소식을 부정하는 대목만 인용해.", "소식을 반박하는 대목만 인용해.", "말이 맞나요?"]:
        result = await service.research_web(claim + ending, urls=[url("notice")], max_chars_per_section=cap)
        assert not result["failed_urls"] and not result["unverified_excerpts"]
        row, = result["sections"]
        assert row["text"] == note and service.read_archive(**row["read_archive_hint"])["markdown"].startswith(note)
        with monkeypatch.context() as patch:
            patch.setattr(research, "RESPONSE_BYTES", research._size(result) - 128)
            projected = research._bounded(deepcopy(result))
        for response in [result, projected]:
            exact_sections(response, service)
            handoff = response["intent_diagnostics"]["caller_handoff"]
            assert handoff["verification_required"] and not handoff["semantic_truth_verified"]
            assert handoff["evidence_counts"]["source_passages"] == 0 and response["sections"] == [row]
    held = await service.research_web(support, urls=[url("notice")], max_chars_per_section=cap)
    assert len(service.fetcher.calls) == 1 and held["pages"][0]["cached"]
    assert not held["sections"] and not held["unverified_excerpts"]
