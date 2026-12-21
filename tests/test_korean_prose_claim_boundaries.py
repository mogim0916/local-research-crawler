"""Compare a complete quantity, an explicit state and the revision it belongs to."""

from decimal import Decimal
from unicodedata import normalize

import pytest

from local_crawler import _korean_passages as prose
from local_crawler.query_intent import build_query_plan, evaluate_document_alignment
from test_korean_prose_followup import PAD, pick


def ask(claim, verb="지지"):
    return f"‘{claim}’ 이 주장을 {verb}하는 근거만 인용해 줘."


@pytest.mark.parametrize("token", [
    "10m²", "10m³", "10m^2", "10m2", "10m/s", "5㎞²", "3개월", "10개국",
    "20세기", "2부작", "4장르", "24개소", "7명부", "1권역", "8종목", "12점대",
    "몇 개월", "몇 개국", "몇 세기", "1.2kgf", "9cm3", "12g/개",
])
def test_the_unit_must_end_before_a_particle_or_predicate(token):
    assert not prose._amounts(token)
    assert not prose._amounts(token + "입니다")


@pytest.mark.parametrize("token,unit,value", [
    ("3개이며", "개", "3"), ("6개를", "개", "6"), ("16세도", "세", "16"),
    ("만23세부터", "세", "23"), ("12부씩", "부", "12"), ("8장이었다", "매", "8"),
    ("31명이라는", "명", "31"), ("총1,150명으로", "명", "1150"), ("3통에", "통", "3"),
    ("8.75kg만", "g", "8750"), ("1.04킬로미터입니다", "cm", "104000"),
    ("−0.6cm였다", "cm", "-0.6"), ("+2.5%p", "%p", "2.5"), ("1.8%포인트가", "%p", "1.8"),
    ("0.5 L이다", "ml", "500"), ("230원인", "원", "230"),
])
def test_whole_measures_still_accept_korean_inflection(token, unit, value):
    assert prose._amounts(token) == {unit: {Decimal(value)}}


@pytest.mark.parametrize("claim,other", [
    ("체험 꾸러미의 구성품은 3개다", "체험 꾸러미 대여 기간은 3개월입니다."),
    ("행사장의 폭은 1,000cm다", "행사장의 면적은 10m²입니다."),
    ("포스터가 4장이다", "포스터가 4장르로 분류됐다."),
])
@pytest.mark.parametrize("verb", ["지지", "반박"])
def test_a_compound_containing_the_quantity_is_neither_support_nor_a_rebuttal(claim, other, verb):
    prefix = "2024년 온새미 도서관의 "
    assert not pick(ask(prefix + claim, verb), prefix + other)


def test_an_unrelated_duration_cannot_turn_a_specific_count_into_an_ambiguous_one():
    query = "2024년 세모 자료실 체험 상자 구성품이 5개라는 근거만 인용해 줘."
    source = "2024년 세모 자료실 체험 상자 대여 기간은 3개월이며 구성품은 5개입니다."
    doc = evaluate_document_alignment({"markdown": source}, build_query_plan(query))
    assert doc["eligible"] and not doc.get("passage_condition_unbound")
    assert pick(query, source)[0]["text"] == source
    assert not pick(query.replace("5개", "3개"), source)


@pytest.mark.parametrize("proposed,actual", [("3개월", "3개"), ("10m²", "10m"), ("20세기", "20세")])
def test_a_longer_requested_unit_cannot_borrow_a_shorter_measurement(proposed, actual):
    subject = "2024년 두레 공방 기획전의 기록은 "
    assert not pick(ask(subject + proposed + "이다"), subject + actual + "입니다.")


@pytest.mark.parametrize("claim,statement", [
    ("2024년 한울 도서관 방문객은 아직 미집계 상태다", "2024년 한울 도서관 방문객은 아직 미집계 상태입니다."),
    ("이듬해 독서반 등록 인원은 미확정이다", "이듬해 독서반 등록 인원은 확정되지 않았습니다."),
    ("이듬해 독서반 등록 인원은 미정이다", "이듬해 독서반 등록 인원은 미정입니다."),
    ("모레 공방의 성인반 신청 일정은 검토 중이다", "모레 공방의 성인반 신청 일정은 검토 중입니다."),
    ("2027년 시립 미술관의 관람객 수는 확정 전이다", "2027년 시립 미술관의 관람객 수는 확정 전입니다."),
    ("토요일에 실개천 기념관이 휴무다", "토요일에 실개천 기념관은 휴무입니다."),
    ("목요일에 햇살 수영장이 휴장한다", "목요일에 햇살 수영장은 휴장합니다."),
    ("4월 18일 과학 강연이 연기됐다", "4월 18일 과학 강연은 연기되었습니다."),
    ("생활 체육 특강은 연기됐다", "생활 체육 특강은 연기됐습니다."),
    ("3월 12일 저녁 강연이 취소됐다", "3월 12일 저녁 강연은 취소됐습니다."),
])
def test_status_is_a_proposition_in_its_own_right(claim, statement):
    row, = pick(ask(claim), statement)
    assert row["text"] == statement
    assert not pick(ask(claim, "반박"), statement)
    assert pick(f"‘{claim}’ 이게 맞는지 원문을 보여 줘.", statement)


@pytest.mark.parametrize("claim,opposite", [
    ("토요일 새물결 기념관은 휴무다", "토요일 새물결 기념관은 휴무가 아닙니다."),
    ("3월 21일 합창단 공연이 연기됐다", "3월 21일 합창단 공연은 연기되지 않았습니다."),
    ("3월 21일 합창단 공연이 연기되지 않았다", "3월 21일 합창단 공연은 연기됐습니다."),
    ("2025년 은하 문고의 이용자 수는 미집계다", "2025년 은하 문고의 이용자 수는 250명으로 집계됐습니다."),
])
def test_a_direct_denial_of_the_requested_status_can_only_refute_it(claim, opposite):
    assert not pick(ask(claim), opposite)
    assert pick(ask(claim, "반박"), opposite)[0]["text"] == opposite


@pytest.mark.parametrize("verb", ["지지", "반박"])
@pytest.mark.parametrize("claim,other", [
    ("2024년 한울 도서관 방문객은 미집계다", "2024년 한울 도서관 방문객은 미확정입니다."),
    ("2024년 한울 도서관 방문객은 미집계다", "2024년 한울 도서관의 대출 건수는 미집계입니다."),
    ("토요일 새물결 기념관은 휴무다", "토요일 새물결 기념관의 매점은 휴무입니다."),
    ("3월 21일 합창단 공연이 연기됐다", "3월 21일 합창단 공연은 취소됐습니다."),
    ("3월 21일 합창단 공연이 연기됐다", "3월 22일 합창단 공연은 연기됐습니다."),
    ("3월 21일 오전 10시 합창단 공연이 연기됐다", "3월 21일 오전 11시 합창단 공연은 연기됐습니다."),
    ("2024년 한울 도서관 방문객은 300명이다", "2024년 한울 도서관 방문객은 아직 미집계입니다."),
    ("2024년 한울 도서관 방문객은 300명이다", "2024년 한울 도서관 방문객은 300명으로 추정되지만 아직 미확정입니다."),
])
def test_another_subject_status_or_missing_number_does_not_decide_the_claim(claim, other, verb):
    assert not pick(ask(claim, verb), other)


def test_an_explicit_absence_keeps_the_complete_source_as_a_weak_lead_only():
    subject = "2026년 단풍 자료실의 방문객 수는 "
    q = subject + "자료가 없다는 근거만 인용해 줘."
    source = subject + "자료가 없습니다."
    row, = pick(q, source)
    assert row["text"] == source and row["intent_alignment"]["level"] == "weak"
    assert not pick(q, source.replace("방문객 수", "대출 건수"))
    assert not pick(q.replace("근거만", "주장을 반박하는 근거만"), source)


OLD = "이전 공지에서는 도서관 북토크가 오전 10시에 시작한다."
NO = "실제로는 도서관 북토크가 취소되어 열리지 않는다."
CLAIM = "도서관 북토크가 오전 10시에 시작한다"


@pytest.mark.parametrize("opening", ["다만", "단,", "예외로"])
@pytest.mark.parametrize("form,join", [("NFC", "\n\n"), ("NFD", "\r\n\r\n")])
def test_a_qualification_does_not_replace_the_cancellation(opening, form, join):
    note = opening + " 도서관 북토크 사전 신청자는 자료집을 받을 수 있다."
    source = normalize(form, join.join([OLD, NO, note]))
    assert not pick(normalize(form, CLAIM + "는 근거만 인용해 줘."), source)
    for query in (ask(CLAIM, "반박"), CLAIM + "는 말이 맞는지 확인해 줘."):
        row, = pick(normalize(form, query), source + PAD)
        assert row["text"] == source and row["intent_alignment"]["level"] == "weak"


@pytest.mark.parametrize("correction", [
    "실제 한울 독서회 북토크는 취소됐습니다.",
    "위 공지는 철회됐습니다.",
    "이 안내는 사실이 아닙니다.",
    "실제 한울 독서회 북토크는 오후 5시에 시작합니다.",
])
def test_the_latest_revision_and_the_exception_have_different_scopes(correction):
    claim = "한울 독서회 북토크가 오후 2시에 시작한다"
    previous = "옛 공고에는 한울 독서회 북토크가 오후 2시에 시작한다고 적혀 있습니다."
    note = "다만 한울 독서회 북토크 자료집은 오후 2시에 배포합니다."
    span = "\n\n".join([previous, correction, note])
    assert not pick(ask(claim), span)
    row, = pick(ask(claim, "반박"), span + PAD)
    assert row["text"] == span and row["intent_alignment"]["level"] == "weak"


def test_a_long_history_can_drop_only_the_superseded_part():
    claim = "솔바람 문화원 여름 강연은 오후 2시에 시작한다"
    previous = "이전 공지에서는 솔바람 문화원 여름 강연은 " + "실무진 논의에 따라 " * 70 + "오후 2시에 시작합니다."
    replacement = "실제 솔바람 문화원 여름 강연은 취소됐습니다."
    note = "다만 솔바람 문화원 여름 강연 초대권은 환불합니다."
    revised = replacement + "\n\n" + note
    span = previous + "\n\n" + revised
    for cap, expected in [(500, revised), (3500, span)]:
        assert not pick(ask(claim), span, cap)
        row, = pick(ask(claim, "반박"), span, cap)
        assert row["text"] == expected


def test_an_explicit_replacement_is_compared_before_the_qualified_count():
    claim = "세모 공방의 신청 인원은 32명이다"
    span = ("이전 공지에서 세모 공방의 신청 인원은 32명입니다.\n\n"
            "정정: 세모 공방의 신청 인원은 23명입니다.\n\n다만 현장 신청자 9명은 별도입니다.")
    assert not pick(ask(claim), span)
    assert pick(ask(claim, "반박"), span)[0]["text"] == span
    assert pick(ask(claim.replace("32", "23")), span)[0]["text"] == span


def test_a_limited_exception_or_another_events_cancellation_does_not_retract_a_schedule():
    claim = "한울 도서관 북토크가 오전 10시에 시작한다"
    qualified = claim + ".\n\n단, 방학 중에는 행사가 열리지 않습니다."
    row, = pick(ask(claim), qualified)
    assert row["text"] == qualified and row["intent_alignment"]["level"] == "weak"
    other = "실제로는 한울 도서관 심포지엄은 취소됐습니다."
    row, = pick(ask(claim), claim + ".\n\n" + other + PAD)
    assert row["text"] == claim + "."
