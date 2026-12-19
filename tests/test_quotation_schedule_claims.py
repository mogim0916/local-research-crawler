"""A stated schedule fact must belong to the same event in the authored prose."""

import unicodedata

import pytest

from local_crawler._korean_activity import activity_conflict
from test_research_intent import exact_sections, make as make, response, url


PLACE = "푸른생태원 일정에서 토요일의 새벽 관측이 옛 정자에서 시작한다는"
TOPIC = "금요일 주민 수업의 주제가 여름 과일이라고 적힌"
DAY = "물빛문화관에서 일요일에 유리 공예 체험을 연다는"
CLOCK = "목요일 시민 연주회가 오후 다섯 시에 시작된다고 안내한"
CASES = [
    (PLACE, "이번 주에는 새로 마련한 망원경을 씁니다.",
     "토요일 새벽 관측은 동산 아래에서 시작합니다.", "옛 정자", "동산 아래"),
    (TOPIC, "이번 주말에는 지역 먹거리에 관한 강의를 엽니다.",
     "금요일 주민 수업의 주제는 겨울 채소입니다. 토요일 주민 수업의 주제는 여름 과일입니다.",
     "금요일", "토요일"),
    (DAY, "공예 체험은 한 주에 한 번 진행합니다.",
     "유리 공예 체험은 매주 수요일에 엽니다.", "일요일", "수요일"),
    (CLOCK, "이번 주에는 야외 무대에서 단원들이 준비한 곡을 들려드립니다.",
     "18:30에 시작하는 목요일 시민 연주회는 중앙 광장에서 열립니다.", "다섯 시", "여섯 시 반"),
]


def quote(fact):
    return f"{fact} 원문 한 문장을 그대로 인용해 줘."


@pytest.mark.parametrize("fact,lead,notice,old,new", CASES)
async def test_reopen_the_unchanged_notice_for_the_correct_assignment(make, fact, lead, notice, old, new):
    service = make([])
    address = url("weekly")
    text = f"# 참여 안내\n\n{lead}\n\n{notice}"
    service.fetcher.routes[address] = response("weekly", text)
    held = await service.research_web(quote(fact), urls=[address])
    page, = held["pages"]
    expected = "activity_weekday_mismatch" if fact == DAY else "activity_topic_mismatch"
    assert page["intent_alignment"]["reason"] == expected
    assert page["archive_saved"] and not held["sections"] and not held["unverified_excerpts"]
    saved = service.archive.get(address, 3600)
    assert saved["markdown"] == text and service.originals.read(saved["original"]) == text.encode()
    found = await service.research_web(quote(fact.replace(old, new)), urls=[address])
    assert found["pages"][0]["cached"] and len(service.fetcher.calls) == 1
    assert any(notice in part["text"] for part in found["sections"])
    exact_sections(found, service)


async def test_another_session_in_the_same_notice_still_supplies_the_quote(make):
    service = make([])
    target = "오후 5시에 시작하는 목요일 시민 연주회는 야외 무대에서 열립니다."
    other = "오후 7시에 시작하는 목요일 시민 연주회는 소극장에서 열립니다."
    for name, body in (("both", other + " " + target), ("late", other)):
        service.fetcher.routes[url(name)] = response(name, "# 연주회 안내\n\n" + body)
    result = await service.research_web(quote(CLOCK), urls=[url("late"), url("both")])
    assert {section["url"] for section in result["sections"]} == {url("both")}
    assert any(target in section["text"] for section in result["sections"])
    assert not result["unverified_excerpts"]
    exact_sections(result, service)


@pytest.mark.parametrize("fact,wrong,right", [
    (PLACE, "토요일 새벽 관측은 운동장에서 시작합니다.", "새벽 관측은 토요일에 옛 정자에서 시작합니다."),
    (TOPIC, "금요일 주민 수업 주제는 흙입니다.", "금요일 주민 수업 주제는 ‘여름 과일’입니다."),
    (DAY, "화요일에 유리 공예 체험을 진행합니다.", "일요일 유리 공예 체험은 중정에서 열립니다."),
    (DAY, "유리 공예 체험은 매주 목요일에 열립니다.", "일요일에 유리 공예 체험을 엽니다."),
    (DAY, "유리 공예 체험은 화요일에만 엽니다.", "유리 공예 체험은 일요일에만 엽니다."),
    (CLOCK, "오후 2시에 열리는 목요일 시민 연주회는 강당에서 진행합니다.",
     "오후 5시에 열리는 목요일 시민 연주회는 강당에서 진행합니다."),
    (CLOCK, "목요일 오후 4시에 시작되는 시민 연주회는 광장에서 열립니다.",
     "오후 다섯 시에 시작하는 목요일 시민 연주회는 대강당에서 열립니다."),
])
def test_supported_notice_wins_in_either_order(fact, wrong, right):
    query = quote(fact)
    assert activity_conflict(query, wrong) == (
        "activity_weekday_mismatch" if fact == DAY else "activity_topic_mismatch")
    for body in (right, wrong + " " + right, right + "\n" + wrong):
        assert activity_conflict(*(unicodedata.normalize("NFD", s) for s in (query, body))) is None


@pytest.mark.parametrize("fact,body", [
    (PLACE, "토요일 새벽 관측은 운동장에서 시작하지 않습니다."),
    (PLACE, "토요일 새벽 관측은 운동장에서 시작합니다. 이 안내는 사실이 아닙니다."),
    (TOPIC, "금요일 주민 수업의 주제는 색채가 아닙니다."),
    (DAY, "유리 공예 체험은 매주 수요일에 열리지 않습니다."),
    (DAY, "유리 공예 체험 접수는 매주 수요일에 엽니다."),
    (DAY, "유리 공예 체험은 매주 수요일과 일요일에 열립니다."),
    (DAY, "유리 공예 체험은 매주 수요일에 엽니다. 일요일에도 진행합니다."),
    (DAY, "유리 공예 체험은 수요일에 엽니다. 일요일에는 어린이 유리 공예 체험을 엽니다."),
    (DAY, "유리 공예 체험은 수요일에 엽니다. 유리 공예 체험 기초반은 일요일에 엽니다."),
    (DAY, "일요일 종이 공예 체험을 엽니다."),
    (CLOCK, "오후 6시에 시작하는 목요일 시민 연주회 접수는 로비에서 진행합니다."),
    (CLOCK, "오후 6시에 종료되는 목요일 시민 연주회는 정원에서 열립니다."),
    (CLOCK, "오후 6시에 시작하는 목요일 어린이 음악회는 정원에서 열립니다."),
    (CLOCK, "신청이 오후 6시에 시작하는 목요일 시민 연주회는 정원에서 열립니다."),
    (CLOCK, "목요일 시민 연주회는 오후 여섯 시에 시작합니다. 이전 공지는 철회합니다."),
    (CLOCK, "목요일 시민 연주회는 오후 여섯 시에 시작합니다. 당초 일정입니다."),
    (CLOCK, "목요일 시민 연주회는 오후 여섯 시에 시작합니다. 지금은 오후 다섯 시에 시작합니다."),
    (CLOCK, "목요일 시민 연주회는 오후 여섯 시에 시작합니다. 첫 회는 오후 다섯 시에 시작합니다."),
    (CLOCK, "목요일 시민 연주회는 오후 여섯 시에 시작합니다. 이 문장은 사실이 아닙니다."),
    (CLOCK, "목요일 시민 연주회는 오후 여섯 시에 시작합니다. 실제 시각은 다섯 시로 정정합니다."),
    (CLOCK, "목요일 시민 연주회는 오후 여섯 시에 시작합니다. 이 주장을 반박합니다."),
])
def test_keep_other_fields_and_uncertain_or_disputed_statements(fact, body):
    assert activity_conflict(quote(fact), body) is None


@pytest.mark.parametrize("task", [
    "주장을 반박하는 원문을 인용해 줘.", "내용이 맞는지 확인하고 인용해 줘.",
    "기존 안내와 비교해서 인용해 줘.", "사실을 다룬 자료를 찾아 줘.",
    "구절을 인용한 기사를 검색해 줘.", "일정의 정정 문구를 인용해 줘.",
    "이전 공지를 인용해 줘.", "내용을 인용하고 금요일 일정도 인용해 줘.",
])
def test_only_a_single_affirmative_quotation_target(task):
    assert activity_conflict(f"{CLOCK} {task}", "목요일 시민 연주회는 오후 6시에 시작합니다.") is None
