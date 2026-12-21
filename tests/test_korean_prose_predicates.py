"""Preserve the qualification of an event or measurement, in either direction."""

from unicodedata import normalize

import pytest

from local_crawler import _korean_passages as p
from local_crawler.query_intent import build_query_plan, evaluate_document_alignment
from test_korean_prose_claim_boundaries import ask
from test_korean_prose_followup import PAD, pick


EVENT = "한울 도서관 북토크가 오전 10시에 시작한다"
ANNOUNCEMENT = "한울 도서관 북토크가 오전 10시에 시작합니다."


@pytest.mark.parametrize("note", [
    "이 행사는 한울 도서관 사정으로 취소됐습니다.",
    "한울 도서관의 모든 일정이 취소됐습니다.",
    "한울 도서관 행사는 취소됐습니다.",
    "해당 프로그램은 한울 도서관 사정으로 중단됐습니다.",
    "한울 도서관의 전체 프로그램이 중단되었습니다.",
    "한울 도서관의 모든 일정이 전면 취소됐습니다.",
    "한울 도서관에서는 이번 일정을 취소했습니다.",
])
@pytest.mark.parametrize("sep", [" ", "\n\n"])
def test_an_event_reference_and_a_blanket_closure_qualify_the_same_schedule(note, sep):
    pair = ANNOUNCEMENT + sep + note
    assert not pick(ask(EVENT), pair + PAD)
    row, = pick(ask(EVENT, "반박"), pair + PAD)
    assert row["text"] == pair and row["intent_alignment"]["level"] == "weak"


@pytest.mark.parametrize("lead", ["그러나", "하지만", "그렇지만", "이번", "기존", "이전", "그러나,"])
@pytest.mark.parametrize("site", ["도서관", "박물관", "공방"])
def test_a_transition_is_not_a_facility_name(lead, site):
    claim = f"{site} 북토크가 오전 10시에 시작한다"
    pair = claim + f".\r\n\r\n{lead} {site} 북토크가 취소되어 열리지 않는다."
    assert not pick(ask(claim), pair)
    row, = pick(ask(claim, "반박"), pair)
    assert row["text"] == pair and row["intent_alignment"]["level"] == "weak"


@pytest.mark.parametrize("other", [
    "한울 도서관 독서회는 취소됐습니다.",
    "이전 한울 도서관 독서회 행사는 취소됐습니다.",
    "하지만 한울 도서관의 어린이 프로그램은 전면 중단됐습니다.",
    "그러나 푸른 도서관의 모든 일정이 취소됐습니다.",
    "그러나 한울 도서관의 오후 독서회가 열리지 않습니다.",
    "이 시간표는 취소되지 않았습니다.",
])
def test_the_same_facility_does_not_make_a_different_event_a_retraction(other):
    row, = pick(ask(EVENT), ANNOUNCEMENT + "\n\n" + other + PAD)
    assert ANNOUNCEMENT in row["text"]
    if "취소되지 않았습니다" not in other:
        assert other not in row["text"]


@pytest.mark.parametrize("claim,source", [
    ("2024년 세모 자료실 체험 상자 대여 기간은 3개월이다",
     "2024년 세모 자료실 체험 상자 대여 기간은 3개월이며 구성품은 5개입니다."),
    ("2024년 두레 공방 행사장 면적은 10m²이다",
     "2024년 두레 공방 행사장 면적은 10m²이며 수용 인원은 50명입니다."),
    ("2024년 세모 자료실 체험 상자 구성품은 5개다",
     "2024년 세모 자료실 체험 상자 구성품은 5개인데 대여 기간은 3개월입니다."),
    ("2027년 노을 전시관의 전시장 면적은 10m²다",
     "2027년 노을 전시관의 통로 길이는 18m이고 전시장 면적은 10m^2입니다."),
    ("2027년 노을 전시관의 수조 부피는 14m³이다",
     "2027년 노을 전시관의 수조 부피는 14m³이며 전체 높이는 7m입니다."),
    ("2027년 노을 전시관의 수조 부피는 14세제곱미터이다",
     "2027년 노을 전시관의 수조 부피는 14㎥이며 전체 높이는 7m입니다."),
    ("2028년 구립 미술관의 전시장 면적은 200제곱미터다",
     "2028년 구립 미술관의 전시장 면적은 200㎡이고 작품은 43점입니다."),
    ("2027년 해양 연구소의 시범 기간은 6개월이다",
     "2027년 해양 연구소의 시범 기간은 6개월간 지속되며 참여자는 17명입니다."),
    ("2028년 해양 연구소 참여국은 9개국이다",
     "2028년 해양 연구소 창구는 12개이고 참여국은 9개국입니다."),
])
@pytest.mark.parametrize("form", ["NFC", "NFD"])
def test_the_requested_measure_can_coexist_with_another_dimension(claim, source, form):
    claim, source = (normalize(form, t) for t in (claim, source))
    row, = pick(ask(claim), source)
    assert row["text"] == source
    assert not pick(ask(claim, "반박"), source)


@pytest.mark.parametrize("claim,source", [
    ("2024년 세모 자료실 체험 상자 대여 기간은 6개월이다",
     "2024년 세모 자료실 체험 상자 대여 기간은 3개월이며 구성품은 6개입니다."),
    ("2024년 솔숲 공방의 전시실 면적은 15m²이다",
     "2024년 솔숲 공방의 전시실 면적은 18m²이고 통로 길이는 15m입니다."),
])
def test_an_unrelated_dimension_cannot_veto_a_disagreement(claim, source):
    assert not pick(ask(claim), source)
    assert pick(ask(claim, "반박"), source)[0]["text"] == source


@pytest.mark.parametrize("ending", [
    "이었으나", "이었지만", "이었는데", "인데", "이므로", "이라", "이라서", "뿐이다",
])
def test_case_and_copular_endings_preserve_the_observation(ending):
    claim = "2024년 방문객 수는 65명이다"
    statement = "2024년 방문객 수는 65명" + ending + ("." if ending == "뿐이다" else " 대부분 지역 주민이었다.")
    assert pick(ask(claim), statement)[0]["text"] == statement
    assert not pick(ask(claim, "반박"), statement)


@pytest.mark.parametrize("ending", ["이었지만", "이었는데", "이었으나", "인데", "이었더라도"])
def test_an_unresolved_second_year_does_not_reverse_the_first_count(ending):
    statement = f"2024년 방문객 수는 65명{ending} 2023년 방문객 수는 80명이었다."
    claim = "2024년 방문객 수는 65명이다"
    assert p._value_conflict(claim, statement[:-1]) == "uncertain"
    for verb in ("지지", "반박"):
        row, = pick(ask(claim, verb), statement + PAD)
        assert row["text"] == statement and row["intent_alignment"]["level"] == "weak"


@pytest.mark.parametrize("predicate", [
    "65명쯤으로 추정됩니다", "65명밖에 없습니다", "65명이면 충분합니다", "65명이었더라도 바뀔 수 있습니다",
])
def test_unclear_or_conditional_mention_remains_a_lead(predicate):
    claim = "2024년 새소리 공방의 등록 인원은 65명이다"
    statement = "2024년 새소리 공방의 등록 인원은 " + predicate + "."
    for verb in ("지지", "반박"):
        query = ask(claim, verb)
        doc = evaluate_document_alignment({"markdown": statement}, build_query_plan(query))
        assert doc["eligible"] and doc["level"] == "weak"
        row, = pick(query, statement)
        assert row["text"] == statement and row["intent_alignment"]["level"] == "weak"
