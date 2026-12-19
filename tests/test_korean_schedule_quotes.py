"""Do not combine a weekday and a different event's time, place or route."""

import unicodedata

import pytest

from local_crawler._korean_activity import activity_conflict
from test_research_intent import exact_sections, make as make, response, url


WHEN = "들꽃시 과학마당 자료에서 목요일에 물 로켓 실습은 몇 시에 시작해? 안내 문장을 그대로 인용해 줘."
OTHER_TIME = "금요일 물 로켓 실습은 오후 두 시 반에 시작합니다."
CLOSED = "목요일에는 물 로켓 실습을 진행하지 않습니다."
WHERE = "숲 체험장 자료에서 화요일 천연 염색은 어디서 해? 장소를 안내한 문장을 발췌해 줘."
OTHER_PLACE = "화요일 짚풀 공예는 전시실에서 열립니다. 천연 염색은 목요일에만 마당에서 진행합니다."
TRIP = "산들교통공사 자료에서 매주 월요일에 오름항 가는 첫차가 언제 떠나? 출발 시각을 그대로 인용해 줘."
REVERSE = "월요일 오름항에서 출발하는 첫차는 오전 7시 30분에 출발합니다."


@pytest.mark.parametrize("query, body, reason, corrected, evidence", [
    (WHEN, "수요일 토론은 열리지 않습니다. " + OTHER_TIME + " " + CLOSED,
     "activity_weekday_mismatch", WHEN.replace("목요일", "금요일"), OTHER_TIME),
    (WHERE, OTHER_PLACE, "activity_weekday_mismatch", WHERE.replace("화요일", "목요일"), "마당에서 진행"),
    (TRIP, REVERSE, "activity_topic_mismatch", TRIP.replace("오름항 가는", "오름항에서 출발하는"), REVERSE),
])
async def test_neighbouring_facts_do_not_supply_a_requested_quote(make, query, body, reason, corrected, evidence):
    service = make([])
    link = url("timetable")
    text = "# 주간 안내\n\n참여 전에 안내소에서 일정을 확인해 주세요. 현장 접수는 받지 않습니다.\n\n" + body
    service.fetcher.routes[link] = response("timetable", text)
    result = await service.research_web(query, urls=[link])
    page, = result["pages"]
    assert page["archive_saved"] and service.archive.get(link, 3600)["markdown"] == text
    assert not result["sections"] and not result["unverified_excerpts"]
    assert page["intent_alignment"]["reason"] == reason
    reopened = await service.research_web(corrected, urls=[link])
    assert reopened["pages"][0]["cached"] and len(service.fetcher.calls) == 1
    assert any(evidence in section["text"] for section in reopened["sections"])
    exact_sections(reopened, service)


async def test_standalone_closure_keeps_the_complete_negative_statement(make):
    service = make([])
    link = url("notice")
    text = "# 주간 안내\n\n참여 전에 안내소에서 일정을 확인해 주세요. 현장 접수는 받지 않습니다.\n\n" + CLOSED
    service.fetcher.routes[link] = response("notice", text)
    result = await service.research_web(WHEN, urls=[link])
    assert any(CLOSED in section["text"] for section in result["sections"])
    exact_sections(result, service)


@pytest.mark.parametrize("query, body", [
    (WHEN, CLOSED + " 물 로켓 실습은 매주 수요일 오전 9시에 시작합니다."),
    ("화요일 천연 염색은 어디서 해? 문장을 인용해 줘.", "목요일만 천연염색은 광장에서 열립니다."),
    ("수요일에 노을역으로 가는 막차는 몇 시에 출발하나요? 출처 문장을 인용해 줘.",
     "수요일 노을역에서 나오는 막차는 20:10에 출발합니다."),
    ("월요일 오름항에서 나오는 첫차는 언제 출발해? 문장을 발췌해 줘.",
     "월요일 오름항으로 가는 첫차는 오전 8시에 출발합니다."),
])
def test_an_explicit_conflict_survives_spacing_and_normalization(query, body):
    assert activity_conflict(*(unicodedata.normalize("NFD", s) for s in (query, body)))


@pytest.mark.parametrize("query, body", [
    (WHEN, CLOSED),
    (WHEN, OTHER_TIME + " 목요일에는 준비물을 제공하지 않습니다."),
    (WHEN, OTHER_TIME + " " + CLOSED + " 목요일 물 로켓 실습은 5시에 시작합니다."),
    (WHEN, OTHER_TIME + " " + CLOSED + " 이 공지는 사실이 아닙니다."),
    (WHEN, OTHER_TIME + " " + CLOSED + " 단, 방학에는 수업합니다."),
    (WHEN, OTHER_TIME + " " + CLOSED + " 다만 방학에는 저녁 아홉 시에 시작합니다."),
    (WHEN, "금요일 물 로켓 실습은 3시에 시작합니다. 목요일 물 로켓 실습은 1회만 진행하지 않습니다."),
    (WHERE, "천연 염색은 목요일에만 마당에서 진행합니다. 화요일 천연 염색은 전시실에서 열립니다."),
    (WHERE, "천연 염색은 목요일에만 마당에서 진행합니다. 화요일에는 강당에서 진행합니다."),
    (WHERE, "화요일 안내입니다. 천연 염색은 목요일에만 마당에서 진행하지 않습니다."),
    (WHERE, "화요일 천연 염색은 전시실에서, 목요일에만 마당에서 진행합니다."),
    (WHERE, "천연 염색은 화요일과 목요일에만 마당에서 진행합니다."),
    (WHERE, "천연 염색은 목요일에만 현장 접수를 받습니다."),
    (WHERE, "천연 염색은 목요일에만 현장 접수를 마당에서 진행합니다."),
    (WHERE.replace("발췌", "비교해서 발췌"), OTHER_PLACE),
    (TRIP, "월요일 오름항으로 가는 첫차는 오전 8시에 출발합니다. " + REVERSE),
    (TRIP, REVERSE + " 돌아가는 차는 오전 9시입니다."),
    (TRIP, REVERSE + " 항구 쪽 첫차는 여기서 30분 뒤 출발합니다."),
    (TRIP, REVERSE + " 이 노선은 왕복으로 운행합니다."),
    (TRIP, REVERSE.replace("월요일", "월·화요일")),
    (TRIP, REVERSE.replace("첫차", "막차")),
    (TRIP, REVERSE.replace("오름항", "오름항역")),
    (TRIP, REVERSE.replace("출발합니다", "출발하지 않습니다")),
    (TRIP.replace("그대로 인용", "안내"), REVERSE),
])
def test_keep_ambiguous_or_independently_supported_statements(query, body):
    assert activity_conflict(query, body) is None
