"""Keep source-local corrections and identity when a competing sentence scores higher."""

from copy import deepcopy
from unicodedata import normalize

import pytest

from local_crawler import universal_research as research
from test_korean_prose_followup import PAD, pick
from test_research_intent import exact_sections, make as make, url


OLDER = "푸른빛 공방의 2021년 졸업생은 89명이다."
CLAIM = "푸른빛 공방의 2022년 졸업생은 98명이다."
COUNT = "푸른빛 공방의 2022년 졸업생은 몇 명인가요?"


def ask(label, claim=CLAIM):
    return f"‘{claim[:-1]}’ 이 주장을 {label}하는 구절만 인용해 주세요."


@pytest.mark.parametrize("label", [
    "다음 주장은 틀렸습니다.", "아래 수치는 사실이 아님.", "다음 설명은 사실과 다릅니다.", "아래는 거짓입니다.",
])
@pytest.mark.parametrize("sep", [" ", "\n", "\n\n"])
def test_a_verdict_about_what_follows_has_only_one_target(label, sep):
    pair = label + sep + CLAIM
    source = OLDER + "\n\n" + pair
    assert not pick(ask("지지"), source)
    assert pick(ask("지지", OLDER), source)[0]["text"] == OLDER
    for q in [ask("반박"), ask("부정"), COUNT]:
        row, = pick(q, source)
        assert row["text"] == pair and row["intent_alignment"]["level"] == "weak"


@pytest.mark.parametrize("label", ["위 수치는 사실이 아닙니다.", "앞의 주장은 틀렸습니다."])
def test_a_backward_verdict_does_not_retract_the_next_statement(label):
    pair = OLDER + " " + label
    source = pair + " " + CLAIM
    assert pick(ask("지지"), source)[0]["text"] == CLAIM
    assert pick(ask("반박", OLDER), source)[0]["text"] == pair


def test_a_confirming_label_an_example_and_a_historical_heading_are_distinct():
    assert pick(ask("지지"), OLDER + "\n\n다음 주장은 사실입니다. " + CLAIM)[0]["text"] == CLAIM
    assert not pick(ask("지지"), OLDER + "\n\n다음 설명은 예시입니다. " + CLAIM)
    other = "초안의 잘못된 표기. " + OLDER
    assert pick(COUNT, CLAIM + "\n\n" + other)[0]["text"] == CLAIM


@pytest.mark.parametrize("lead", [
    "- 다음 주장은 거짓입니다.\n- ", "**아래 수치는 사실이 아닙니다.**\n\n",
    "## 아래 내용은 틀렸습니다\n\n", "※ 다음 기록은 사실과 다릅니다. ",
])
def test_formatting_does_not_detach_a_forward_verdict(lead):
    report = lead + CLAIM
    source = OLDER + "\n\n" + report
    assert not pick(ask("지지"), source)
    row, = pick(ask("반박"), source)
    assert row["text"] == report and row["intent_alignment"]["level"] == "weak"


@pytest.mark.parametrize("source", [
    "다음은 글쓰기 예시입니다.\n\n" + CLAIM,
    "「다음은 예시입니다. " + CLAIM + " 이 주장은 거짓입니다.」",
    "『이 문장은 허구입니다. " + CLAIM + " 이 말은 사실이 아닙니다.』",
])
def test_a_marked_example_cannot_lend_its_inner_sentence(source):
    assert not pick(ask("지지"), OLDER + "\n\n" + source)


@pytest.mark.parametrize("cap", [500, 3500])
@pytest.mark.parametrize("before,sep,correction", [
    (CLAIM, " ", "98명은 잘못된 수치입니다. 실제 졸업생은 88명입니다."),
    ("- " + CLAIM, "\n  - ", "98명은 오기입니다. 정확한 수치는 88명입니다."),
    ("**" + CLAIM + "**", "\n\n", "98명이라는 표기는 오류입니다. 실제로는 88명입니다."),
])
def test_the_previous_value_may_be_the_topic_of_the_correction(before, sep, correction, cap):
    pair = before + sep + correction
    source = OLDER + "\n\n" + pair + PAD
    for q in [COUNT, ask("반박")]:
        row, = pick(q, source, cap)
        assert row["text"] == pair and row["intent_alignment"]["level"] == "weak"
    assert all(r["intent_alignment"]["level"] == "weak" for r in pick(ask("지지"), source, cap))


@pytest.mark.parametrize("ending", ["저자는 김별입니다.", "실제 글쓴이는 김별입니다."])
def test_a_repeated_personal_name_in_a_correction_stays_with_the_original_work(ending):
    q = "『밤의 무늬』의 글쓴이는 누구야? 원문을 인용해 줘."
    pair = "『밤의 무늬』의 글쓴이는 박소라입니다. 박소라는 오기입니다. " + ending
    row, = pick(q, pair + " 『봄 무늬』의 저자는 임주원입니다.")
    assert row["text"] == pair and row["intent_alignment"]["level"] == "weak"


def test_a_repeated_number_can_introduce_a_limitation_instead_of_a_replacement():
    source = CLAIM + " 98명은 유료 과정 참여자만 집계한 수치입니다."
    row, = pick(COUNT, OLDER + "\n\n" + source + PAD)
    assert row["text"] == source and row["intent_alignment"]["level"] == "weak"


@pytest.mark.parametrize("other,wanted", [
    ("1차", "2차"), ("제1회", "제2회"), ("1회차", "2회차"), ("첫 번째", "두 번째"),
    ("05.12", "05.13"), ("05/12", "05/13"), ("5월 12일", "5월 13일"),
])
@pytest.mark.parametrize("form,reverse", [("NFC", False), ("NFD", True)])
def test_a_requested_session_cannot_lose_to_the_wrong_time_label(other, wanted, form, reverse):
    q = f"고운 마을 {wanted} 과학 강연의 시작 시각은 언제인가요?"
    target = f"고운 마을 {wanted} 과학 강연은 18시에 열립니다."
    neighbour = f"고운 마을 {other} 과학 강연의 시작 시각은 11시입니다."
    pair = [neighbour, target]
    source = " ".join(pair[::-1] if reverse else pair) + PAD
    row, = pick(normalize(form, q), normalize(form, source))
    assert row["text"] == normalize(form, target)


@pytest.mark.parametrize("spacing", [" ", ""])
@pytest.mark.parametrize("reverse", [False, True])
def test_a_matching_subject_overrides_a_competing_predicate_and_the_same_title(spacing, reverse):
    for q, right, other in [
        ("2022년 여물 식물원의 이용자는 몇 명입니까?",
         f"여물{spacing}식물원은 2022년에 총 42명이 이용했습니다.", f"2022년 아람{spacing}식물원의 이용자는 총 24명입니다."),
        ("미리내 인쇄소가 발행한 『세 마음』의 초판은 언제 처음 출간했나요?",
         f"미리내{spacing}인쇄소는 『세 마음』 초판을 1997년에 발행했습니다.",
         f"나라빛{spacing}인쇄소가 발행한 『세 마음』의 초판은 2009년에 처음 출간했습니다."),
        ("초록 극단이 연극 『새벽길』을 초연한 극장은 어디인가요?",
         f"초록{spacing}극단은 연극 『새벽길』을 구름극장에서 처음 공연했다.",
         f"가을{spacing}극단이 연극 『새벽길』을 초연한 극장은 솜극장입니다."),
    ]:
        pair = [right, other]
        row, = pick(q, " ".join(pair[::-1] if reverse else pair) + PAD)
        assert row["text"] == right


def test_a_matching_publisher_without_the_requested_edition_is_only_a_lead():
    q = "미리내 인쇄소가 발행한 『세 마음』의 초판은 언제 출간했나요?"
    first = "미리내 인쇄소는 『세 마음』을 1997년에 펴냈습니다."
    other = "여름 인쇄소가 발행한 『세 마음』의 초판은 2009년에 출간했습니다."
    row, = pick(q, first + " " + other + PAD)
    assert row["text"] == first and row["intent_alignment"]["level"] == "weak"


def test_a_question_about_the_publisher_does_not_supply_a_publisher_name():
    q = "『가벼운 책』은 어느 출판사가 발행했나요?"
    source = "『가벼운 책』은 서원 출판사가 발행했습니다."
    row, = pick(q, source)
    assert row["text"] == source and row["intent_alignment"]["level"] in {"medium", "strong"}


@pytest.mark.parametrize("space", ["", " "])
def test_the_same_troupe_may_attend_different_events(space):
    q = "여물 공연단이 『가벼운 책』을 이른봄대회에서 공연한 날짜는 언제인가요?"
    correct = f"여물{space}공연단은 이른봄대회에서 『가벼운 책』을 2023년 3월 7일 상연했다."
    other = f"여물{space}공연단이 『가벼운 책』을 한여름대회에서 공연한 날짜는 2022년 11월 2일입니다."
    row, = pick(q, other + " " + correct + PAD)
    assert row["text"] == correct


@pytest.mark.parametrize("amount", ["98명[1]", "98명 < 120명", "| 98명 |"])
def test_an_inline_condition_cannot_become_independent_support(amount):
    assert not pick(ask("지지"), CLAIM.replace("98명", amount))


@pytest.mark.parametrize("cap", [500, 3500])
@pytest.mark.parametrize("tail", ["문의 | 안내", "면적 기준은 20㎡ < 30㎡입니다.", "문의처 > 시설 이용"])
async def test_an_unrelated_footer_preserves_both_support_and_contradiction(make, cap, tail, monkeypatch):
    q = "2022년 성인 관람객 수가 48명이라는 근거만"
    source = "# 고운 마을 안내\n\n2022년 성인 관람객 수가 48명입니다.\n\n" + tail
    service = make([("good", "안내", source), ("wrong", "안내", source.replace("48명", "84명"))])
    for key in ["good", "wrong"]:
        result = await service.research_web(q, urls=[url(key)], max_chars_per_section=cap)
        assert not result["failed_urls"] and not result["unverified_excerpts"]
        with monkeypatch.context() as patch:
            patch.setattr(research, "RESPONSE_BYTES", research._size(result) - 128)
            reduced = research._bounded(deepcopy(result))
        for reply in (result, reduced):
            exact_sections(reply, service)
            handoff = reply["intent_diagnostics"]["caller_handoff"]
            assert handoff["verification_required"] and not handoff["semantic_truth_verified"]
            if key == "wrong":
                assert not reply["sections"] and reply["pages"][0]["intent_alignment"]["passage_condition_unbound"]
            else:
                assert handoff["evidence_counts"]["source_passages"] == 1
                assert "48명" in reply["sections"][0]["text"]
