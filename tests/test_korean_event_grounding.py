"""Bind an asserted Korean notice to the same activity, condition and action."""

import unicodedata

import pytest

from local_crawler._korean_activity import activity_conflict, deadline_time_conflict
from local_crawler._korean_claim import eligibility_conflict
from local_crawler.query_intent import build_query_plan, can_excerpt_unverified
from local_crawler.universal_research import _apply_document_decision
from test_research_intent import exact_sections, make as make, response, url


DAY = "해울문화마당 가을 철새 탐방은 매주 수요일에 열린다고 알려 주려는데 공지에서 그 대목을 따 줘."
RAIN = "해울문화마당 숲속 낭독회에 비가 오면 실내로 옮긴다는 안내를 인용해 주실래요?"
ENTRY = "푸른회관에서 화요일 거리 음악회에 현장 입장이 가능하다고 했나요? 그런 안내가 있으면 그대로 인용해 주세요."
AGE = "숲 해설에 유아도 참여할 수 있다는 근거 문장을 인용해 줘."
LIMIT = "민화 수업 신청 마감이 오후 2시라고 적힌 문구를 복사해 줘."
HEADER = "# 해울문화마당 가을 안내\n\n"
OTHER_DAY = "가을 철새 탐방은 매주 월요일 저녁에 열립니다."
POSTPONED = "비가 오면 숲속 낭독회는 다음 주로 연기합니다."
NO_ENTRY = "화요일 거리 음악회는 현장 입장이 불가능합니다."
TOO_YOUNG = "숲 해설에는 유아도 참여할 수 없습니다."
LATE = "민화 수업 신청은 오후 5시에 마감합니다."
FILLER = "관람객께서는 개인 물품을 출입구 옆 보관함에 맡겨 주세요. " * 120


PAIRS = [
    (DAY, HEADER, OTHER_DAY, OTHER_DAY.replace("월요일", "수요일"), "activity_weekday_mismatch"),
    (RAIN, HEADER, POSTPONED, "비가 오면 숲속 낭독회는 실내 강당으로 자리를 옮깁니다.",
     "activity_topic_mismatch"),
    (ENTRY, "# 음악회 안내\n\n", NO_ENTRY, NO_ENTRY.replace("불가능", "가능"),
     "activity_eligibility_mismatch"),
    (AGE, "# 참여 기준\n\n나무 공예에는 유아도 참여할 수 있습니다.\n\n", TOO_YOUNG,
     TOO_YOUNG.replace("없습니다", "있습니다"), "activity_eligibility_mismatch"),
    (LIMIT, "# 신청 기간\n\n서예 수업 신청은 오후 2시에 마감합니다.\n\n", LATE,
     "민화 수업 신청은 오후 2시에 마감합니다.", "activity_time_mismatch"),
]
PAIR_IDS = ["weekday", "rain", "channel", "audience", "deadline"]


@pytest.mark.parametrize("cap", [500, 3500])
@pytest.mark.parametrize("query,intro,wrong,right,reason", PAIRS, ids=PAIR_IDS)
async def test_a_competing_assertion_cannot_be_promoted_or_quoted(make, cap, query, intro, wrong, right, reason):
    service = make([])
    for label, sentence in (("wrong", wrong), ("right", right)):
        link = url(label)
        body = f"{intro}{FILLER}\n\n{sentence}\n\n{FILLER}"
        assert len(body) > 2 * cap
        service.fetcher.routes[link] = response(label, body)
        result = await service.research_web(query, urls=[link], max_chars_per_section=cap)
        assert not result["failed_urls"]
        page, = result["pages"]
        alignment = page["intent_alignment"]
        assert not alignment["semantic_truth_verified"]
        assert service.archive.get(link, 3600)["markdown"] == body
        if label == "right":
            assert any(sentence in row["text"] for row in result["sections"])
            assert all(len(row["text"]) <= cap for row in result["sections"])
            exact_sections(result, service)
        else:
            assert alignment["reason"] == reason
            assert not result["sections"] and not result["unverified_excerpts"]
            assert not can_excerpt_unverified(alignment)
            decision = {"choice": "same_sense_relevant", "choice_confidence": 1, "score": 4,
                        "score_confidence": 1, "claim_stance": "supports", "claim_stance_confidence": 1}
            assert not _apply_document_decision(alignment, decision, page, build_query_plan(query))["eligible"]


def _conflict(query, body):
    return (activity_conflict(query, body) or eligibility_conflict(query, body)
            or deadline_time_conflict(query, body))


@pytest.mark.parametrize("query,intro,wrong,right,reason", PAIRS, ids=PAIR_IDS)
def test_another_event_can_neither_supply_nor_veto_the_claim(query, intro, wrong, right, reason):
    def check(text):
        return _conflict(*(unicodedata.normalize("NFD", s) for s in (query, intro + text)))

    assert check(wrong) == reason
    assert check(wrong + " " + right) is None
    assert check(right + "\n\n" + wrong) is None
    assert check("정정 전 안내입니다. " + wrong) is None
    assert check("~~~\n" + wrong + "\n~~~") is None


@pytest.mark.parametrize("query,body,reason", [
    (DAY, "수요일 사진 강좌는 강당에서 열립니다. " + OTHER_DAY, "activity_weekday_mismatch"),
    (DAY, "해울문화마당에서 " + OTHER_DAY, "activity_weekday_mismatch"),
    (RAIN, "비가 오면 꽃길 산책은 실내로 옮깁니다. " + POSTPONED, "activity_topic_mismatch"),
    (RAIN, "숲속 낭독회는 우천 시 취소됩니다.", "activity_topic_mismatch"),
    ("비가 오면 어린이 음악회는 실내에서 진행한다는 안내를 인용해 줘.",
     "비가 오면 어린이 음악회는 취소됩니다. 매점에서는 물을 판매하지 않습니다.",
     "activity_topic_mismatch"),
    ("우천 시 꽃길 산책이 취소된다는 근거를 인용해 줘.",
     "꽃길 산책은 비가 내리면 실내로 옮깁니다.", "activity_topic_mismatch"),
    (ENTRY, "토요일 거리 음악회는 현장 입장이 가능합니다. " + NO_ENTRY, "activity_eligibility_mismatch"),
    (ENTRY, "푸른회관에서 " + NO_ENTRY, "activity_eligibility_mismatch"),
    (ENTRY.replace("가능하다고", "불가능하다고"), NO_ENTRY.replace("불가능", "가능"),
     "activity_eligibility_mismatch"),
    (AGE, TOO_YOUNG + " 숲 해설에는 성인도 참여할 수 있습니다.", "activity_eligibility_mismatch"),
    ("숲 해설에 유아도 참여가 불가라는 문구를 발췌해 주세요.",
     "숲 해설에는 유아도 참여 가능", "activity_eligibility_mismatch"),
    (LIMIT, "서예 수업 신청은 14:00에 마감합니다. " + LATE, "activity_time_mismatch"),
    (LIMIT, "민화 수업 신청 마감은 오후 5시입니다.", "activity_time_mismatch"),
    (LIMIT, "민화 수업 신청 마감: 17:00", "activity_time_mismatch"),
    ("민화 수업 신청은 오후 2시에 마감된다는 근거를 인용해 줘.", LATE, "activity_time_mismatch"),
    ("민화 수업 신청 마감이 오후 2시라고 했나요? 해당 안내가 있다면 인용해 줘.",
     LATE, "activity_time_mismatch"),
])
def test_repeated_values_belong_to_their_own_subject(query, body, reason):
    assert _conflict(query, (HEADER if query in {DAY, RAIN} else "") + body) == reason


@pytest.mark.parametrize("query,body", [
    (DAY, "가을 철새 탐방은 매주 월요일과 수요일에 열립니다."),
    (DAY, "가을 철새 탐방은 수·금요일에 열립니다. " + OTHER_DAY),
    (DAY, "가을 철새 탐방과 사진 강좌는 수요일에 열립니다. " + OTHER_DAY),
    (DAY, OTHER_DAY + " 단, 방학 중에는 수요일에도 열립니다."),
    (DAY, "## 주말 운영\n\n" + OTHER_DAY.replace("월요일", "토요일")),
    (DAY, "## 작년 일정\n\n" + OTHER_DAY),
    (DAY, OTHER_DAY + " 여름에는 수·금에 따로 만납니다."),
    (DAY, "가을 철새 탐방 접수는 매주 월요일에 시작합니다."),
    (DAY, "가을 철새 탐방은 매주 월요일에 열리지 않습니다."),
    (DAY, "가을 철새 탐방은 매주 월요일에 열립니다. 이 안내는 무효입니다."),
    (RAIN, "비가 오면 숲속 낭독회와 음악회는 실내로 옮깁니다. " + POSTPONED),
    (RAIN, POSTPONED + " 우천 시 숲속 낭독회는 실내 강당으로 자리를 옮깁니다."),
    (RAIN, POSTPONED + " 비가 오면 실내로 옮깁니다."),
    (RAIN, POSTPONED + " 단, 약한 비에는 강당에서 진행합니다."),
    (RAIN, POSTPONED + " 위 안내는 사실과 다릅니다."),
    (RAIN, "비가 오면 국악 공연은 다음 주로 연기합니다. 숲속 낭독회는 토요일입니다."),
    (RAIN, "폭우가 내리면 숲속 낭독회는 취소합니다."),
    (RAIN, "비가 오면 숲속 낭독회는 취소하지 않습니다."),
    (RAIN, "비가 오면 숲속 낭독회는 연기될 수 있습니다."),
    (ENTRY, NO_ENTRY + " 단, 사전 등록자는 현장 입장이 가능합니다."),
    (ENTRY, NO_ENTRY.replace("현장 입장", "현장 신청")),
    (ENTRY, NO_ENTRY.replace("현장", "온라인")),
    (ENTRY, NO_ENTRY.replace("화요일", "수요일")),
    (ENTRY, "## 다른회관 공지\n\n" + NO_ENTRY),
    (ENTRY, NO_ENTRY + " 정정합니다. 화요일 거리 음악회는 현장 입장이 가능합니다."),
    (ENTRY, NO_ENTRY.replace("불가능합니다", "불가능하지 않습니다")),
    (AGE, TOO_YOUNG + "\n\n보호자와 함께라면 참여할 수 있습니다."),
    (AGE, TOO_YOUNG + " 이번 토요일에는 유아도 참여할 수 있습니다."),
    (AGE, TOO_YOUNG + " 사전 예약자에게는 유아도 참여할 수 있습니다."),
    (AGE, TOO_YOUNG + " 모든 행사에는 유아도 참여할 수 있습니다."),
    (AGE, TOO_YOUNG + " 이번 주에는 유아도 참여할 수 있습니다."),
    (AGE, "숲 해설에는 유아도 참여할 수 있지만 심화반에는 참여할 수 없습니다."),
    (LIMIT, "서예 수업 신청은 오후 5시에 마감합니다. 민화 수업은 매일 엽니다."),
    (LIMIT, "서예 수업 신청은 오후 2시에 마감합니다. 민화 수업 신청은 14:00에 마감합니다."),
    (LIMIT, "민화 수업과 서예 수업 신청은 오후 2시에 마감합니다. " + LATE),
    (LIMIT, LATE + " 단, 주말에는 오후 2시에 마감합니다."),
    (LIMIT, "주말 민화 수업 신청은 오후 2시에 마감합니다. " + LATE),
    (LIMIT, "야간반: " + LATE),
    (LIMIT, "청소년반, " + LATE),
    (LIMIT, "### 야간반\n\n" + LATE),
    (LIMIT, "민화 수업 신청은 오후 5시에 마감하지 않습니다."),
    ("낮 연극은 무료라는 근거를 그대로 인용해 줘.",
     "낮 연극은 오전 11시에 시작합니다. 밤 연극은 무료가 아니라 2천 원입니다."),
])
def test_do_not_infer_a_contradiction_from_a_partial_or_qualified_notice(query, body):
    assert _conflict(query, (HEADER if query in {DAY, RAIN} else "") + body) is None


@pytest.mark.parametrize("query,body", [
    ("화요일 거리 음악회는 현장 입장이 가능한가요? 안내를 그대로 인용해 주세요.", NO_ENTRY),
    ("화요일 거리 음악회에 현장 입장이 가능하다고 했나요? 안내를 그대로 인용해 주세요.", NO_ENTRY),
    ("화요일 거리 음악회는 현장 입장이 가능하다는 주장을 반박하는 문장을 인용해 주세요.", NO_ENTRY),
    ("숲 해설에 유아도 참여할 수 있다는 말이 사실인지 확인하고 문장을 인용해 줘.", TOO_YOUNG),
    ("민화 수업 신청 마감이 오후 2시인지 근거를 인용해 줘.", LATE),
    ("민화 수업 신청 마감이 오후 2시라는 주장의 반례를 인용해 줘.", LATE),
    ("숲속 낭독회가 우천 시 실내로 옮겨진다는 주장을 반박할 안내를 인용해 줘.", POSTPONED),
    ("가을 철새 탐방은 매주 수요일에 열린다는 말을 반박하는 공지를 인용해 줘.", OTHER_DAY),
    ("화요일 거리 음악회는 몇 시에 열리나요? 안내 문장을 인용해 줘.", "화요일은 휴관입니다."),
    ("화요일 거리 음악회가 열리나요? 해당 문장을 인용해 줘.", "화요일 거리 음악회는 취소됐습니다."),
    ("수요일 나무 공예 수업 장소는 어디인가요? 문장을 인용해 줘.", "수요일 나무 공예 수업 장소는 미정입니다."),
])
async def test_keep_useful_negative_statements_for_open_checks_and_refutations(make, query, body):
    assert _conflict(query, body) is None
    service = make([])
    link = url("information")
    service.fetcher.routes[link] = response("information", "# 행사 안내\n\n" + body)
    result = await service.research_web(query, urls=[link], max_chars_per_section=500)
    assert any(body in section["text"] for section in result["sections"])
    exact_sections(result, service)
