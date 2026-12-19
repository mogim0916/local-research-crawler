"""A nearby class must neither supply nor veto a requested fact."""

import unicodedata

import pytest

from local_crawler._korean_activity import activity_conflict
from test_research_intent import exact_sections, make as make, response, url


def quote(fact):
    return f"{fact} 문장이 있다면 그대로 인용해 주세요."


VENUE = "가람문화센터의 목요일 목판 강좌가 중정에서 열린다는"
OTHER = "목요일 서예 강좌는 중정에서 열립니다."
THEME = "하늘빛교육원 공지에 금요일 저녁 관찰 모임의 주제가 ‘별의 탄생’이라고 적힌"
TIME = "물결천문관에서 수요일 별자리 교실이 오후 여섯 시에 시작된다는"
WHEN = "수요일 별자리 교실은 몇 시에 시작하나요? 해당 문장을 인용해 주세요."
SWAPPED = "월요일 별자리 교실은 오전 9시에 시작합니다. 수요일 지질 교실은 오후 1시에 시작합니다."


@pytest.mark.parametrize("fact,neighbour,local,correct,wrong", [
    (VENUE, OTHER, "목요일 목판 강좌는 중정에서 열립니다.", "중정", "별관"),
    (VENUE, OTHER, "가람문화센터에서 목판 강좌는 목요일에 중정에서 진행됩니다.", "중정", "별관"),
    (THEME, "금요일 사진 모임 주제는 별의 탄생입니다.",
     "금요일 저녁 관찰 모임의 주제는 “별의 탄생”입니다.", "탄생", "수명"),
    (TIME, "금요일 별자리 교실은 오후 여섯 시에 시작합니다.",
     "수요일 별자리 교실의 시작 시각은 18:00입니다.", "18:00", "18:30"),
])
async def test_another_listing_does_not_decide_the_claim(make, fact, neighbour, local, correct, wrong):
    service = make([])
    query = quote(fact)
    for i, expected in enumerate((local.replace(correct, wrong), local)):
        text = f"# 시민 참여 안내\n\n{neighbour} 신청 확인은 안내소에 문의하세요.\n\n{expected}"
        link = url(f"classes-{i}")
        service.fetcher.routes[link] = response(f"classes-{i}", text)
        result = await service.research_web(query, urls=[link])
        if expected == local:
            assert any(local in item["text"] for item in result["sections"])
            exact_sections(result, service)
        else:
            assert result["pages"][0]["intent_alignment"]["reason"] == "activity_topic_mismatch"
            assert not result["sections"] and not result["unverified_excerpts"]
        assert service.archive.get(link, 3600)["markdown"] == text


@pytest.mark.parametrize("fact,evidence,old,new", [
    (VENUE, "목요일 목판 강좌의 장소는 중정입니다.", "중정", "정문"),
    (VENUE, "목판 강좌는 목요일에 중정에서 개최됩니다.", "중정", "정문"),
    (VENUE, "목요일 목판 강좌의 진행 장소는 중정입니다.", "중정", "정문"),
    (VENUE, "목요일 목판 강좌는 ‘중정’에서 열립니다.", "중정", "정문"),
    (VENUE.replace("중정", "“중정”"), "목요일 목판 강좌는 중정에서 열립니다.", "중정", "정문"),
    (THEME, "금요일 저녁 관찰 모임 주제는 별의 탄생입니다.", "탄생", "진화"),
    (TIME, "수요일 별자리 교실은 오후 6시에 열립니다.", "6시", "7시"),
    (TIME, "수요일 별자리 교실은 오후 6시에 진행됩니다.", "6시", "7시"),
    (TIME, "수요일 별자리 교실은 ‘오후 여섯 시’에 시작합니다.", "여섯", "일곱"),
    (TIME, "물결천문관의 별자리 교실은 수요일 저녁 여섯 시에 시작합니다.", "여섯", "일곱"),
])
def test_a_compatible_statement_wins_in_either_order(fact, evidence, old, new):
    query = quote(fact)
    other = evidence.replace(old, new)
    assert activity_conflict(query, other) == "activity_topic_mismatch"
    for body in (other + " " + evidence, evidence + "\n" + other):
        assert activity_conflict(*(unicodedata.normalize("NFD", s) for s in (query, body))) is None


@pytest.mark.parametrize("fact,body", [
    (VENUE, "목요일 목판 강좌의 집결 장소는 남문입니다."),
    (VENUE, "다른빛문화센터의 목요일 목판 강좌는 별관에서 열립니다."),
    (VENUE, "목요일 목판 강좌의 장소는 미정입니다."),
    (VENUE, "목요일 목판 강좌의 장소는 미확인입니다."),
    (VENUE.replace("가람문화센터", "산내 마을 배움터"), OTHER + " 목요일 목판 강좌는 중정에서 열립니다."),
    (VENUE, OTHER + " 목요일 목판 강좌는 취소됐습니다."),
    (VENUE, "목요일 목판 강좌는 중정에서 열리지 않습니다."),
    (TIME, "수요일은 휴관입니다. 목요일 별자리 교실은 오후 2시에 시작합니다."),
    (TIME, "수요일 별자리 교실 접수는 오후 2시에 시작합니다."),
    (TIME, "수요일 별자리 교실은 오후 2시에 종료됩니다."),
    (THEME, "금요일 저녁 관찰 모임 주제는 ‘빛의 굴절’이 아닙니다."),
    (THEME, "금요일 저녁 관찰 모임 주제는 미공개입니다."),
    (THEME, "금요일 저녁 관찰 모임 주제는 ‘빛의 굴절”입니다."),
    (TIME, "수요일 별자리 교실은 ‘오후 세 시”에 시작합니다."),
    ("월요일 시민 공연에 현장 입장이 가능하다는", "월요일 시민 공연은 현장 입장이 불가능합니다."),
])
def test_keep_independent_fields_and_negative_information(fact, body):
    assert activity_conflict(quote(fact), body) is None
    assert activity_conflict(f"{fact} 자료를 찾아 줘.", body) is None


def test_do_not_join_a_weekday_to_another_class_start():
    assert activity_conflict(WHEN, SWAPPED) == "activity_weekday_mismatch"
    assert activity_conflict(WHEN.replace("수요일", "월요일"), SWAPPED) is None
    assert activity_conflict(WHEN.replace("별자리", "지질"), SWAPPED) is None
    assert activity_conflict(WHEN.replace("시작", "종료"), SWAPPED) is None
    assert activity_conflict("수요일 별자리 교실 시작 시각을 검색해 줘.", SWAPPED) is None


@pytest.mark.parametrize("body", [
    SWAPPED + " 수요일 별자리 교실은 오후 2시에 열립니다.",
    SWAPPED + " 수요일 별자리 교실은 취소됐습니다.",
    SWAPPED + " 단, 휴일에는 오후 3시입니다.",
    SWAPPED + " 별자리 교실은 저녁 여섯 시에 시작합니다.",
    SWAPPED.replace("지질", "어린이"),
    SWAPPED.replace("지질", "별자리관측"),
    SWAPPED.replace("월요일", "평일"),
    SWAPPED.replace("월요일", "일요일과 월요일"),
    SWAPPED.replace("지질 교실", "별자리 교실 접수"),
])
def test_leave_uncertain_or_independently_supported_schedules_visible(body):
    assert activity_conflict(WHEN, body) is None
