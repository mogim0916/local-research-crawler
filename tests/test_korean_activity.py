"""Single-activity quotation requests on synthetic public notices."""

from hashlib import sha256
import unicodedata

import pytest

from local_crawler._korean_activity import activity_conflict
from local_crawler.decision_rerank import HARD_REJECT_REASONS
from local_crawler.extraction import extract_html_page
from local_crawler.query_intent import build_query_plan, can_excerpt_unverified, evaluate_document_alignment
from local_crawler.universal_research import _apply_document_decision
from test_research_intent import archive_count, exact_sections, make as make, response, url


CASES = [
    ("목요일 바다 생물 강연은 몇 시에 시작하나요? 해당 문장을 인용해 줘.",
     "매주 화요일 바다 생물 강연은 저녁 6시 15분에 시작합니다.", "화요일", "목요일"),
    ("해빛도서관의 금요일 인형극 공연 운영 시간을 원문으로 알려주세요.",
     "월요일 인형극 공연 운영시간은 14:30부터 16:10까지입니다.", "월요일", "금요일"),
    ("목공 교실은 어디서 모이나요? 모임 장소를 안내한 문장 그대로 보여줘.",
     "도예 교실의 모임 장소는 강당 앞입니다.", "도예", "목공"),
    ("습지 산책에 챙길 준비물을 원문에서 발췌해 줘.",
     "해변 산책 준비물은 장화와 손전등입니다.", "해변", "습지"),
]


def notice(sentence):
    return ("# 프로그램 안내\n\n## 이용 수칙\n\n강당 좌석에서는 음식을 드실 수 없습니다."
            "\n\n## 참여 안내\n\n" + sentence + " 신청 확인 문자를 보여 주세요.")


@pytest.mark.parametrize("query, sentence, observed, expected", CASES)
async def test_direct_capture_can_be_reopened_for_the_right_activity(make, query, sentence, observed, expected):
    service = make([])
    link = url("event")
    text = notice(sentence)
    service.fetcher.routes[link] = response("event", text)
    held = await service.research_web(query, urls=[link])
    page, = held["pages"]
    assert page["archive_saved"] and archive_count(service) == 1
    assert not held["sections"] and not held["unverified_excerpts"]
    alignment = page["intent_alignment"]
    reason = "activity_weekday_mismatch" if "요일" in observed else "activity_topic_mismatch"
    assert not alignment["eligible"] and alignment["reason"] == reason
    assert reason in HARD_REJECT_REASONS and not can_excerpt_unverified(alignment)
    assert reason in held["intent_diagnostics"]["caller_handoff"]["reasons"]
    promotion = {"choice": "same_sense_relevant", "choice_confidence": 1, "score": 4, "score_confidence": 1}
    assert not _apply_document_decision(alignment, promotion, page, build_query_plan(query))["eligible"]
    matched = await service.research_web(query.replace(expected, observed), urls=[link])
    assert matched["pages"][0]["cached"] and len(service.fetcher.calls) == 1
    assert any(sentence in section["text"] for section in matched["sections"])
    assert matched["pages"][0]["content_sha256"] == page["content_sha256"] == sha256(text.encode()).hexdigest()
    exact_sections(matched, service)


@pytest.mark.parametrize("query, sentence, observed, expected", CASES)
async def test_discovery_does_not_auto_save_the_wrong_activity(make, query, sentence, observed, expected):
    service = make([("notice", query, notice(sentence))])
    result = await service.research_web(query)
    assert result["pages"] and not result["sections"] and not result["unverified_excerpts"]
    assert not result["pages"][0]["archive_saved"] and not archive_count(service)


@pytest.mark.parametrize("query, sentence, observed, expected", CASES)
def test_match_is_not_lost_to_another_program(query, sentence, observed, expected):
    plan = build_query_plan(unicodedata.normalize("NFD", query))
    assert not evaluate_document_alignment({"markdown": notice(sentence)}, plan)["eligible"]
    same = sentence.replace(observed, expected)
    for body in [notice(same), notice(sentence) + "\n\n## 추가 공지\n\n" + same]:
        assert evaluate_document_alignment({"markdown": body}, plan)["eligible"]


DAY, OTHER_DAY, _, _ = CASES[0]
TOPIC, OTHER_TOPIC, _, _ = CASES[2]


@pytest.mark.parametrize("query, body", [
    (DAY, "바다 생물 강연은 금요일 오후 3시에 시작합니다."),
    ("해솔과학관에서 매주 일요일 곤충 관찰은 몇 시인지 안내 문장을 발췌해 줘.",
     "해솔과학관의 화요일 곤충 관찰은 9시에 시작합니다."),
    ("화요일 특강 수업 시간표를 원문으로 보여줘.", "수요일 특강 수업 시간표: 09:00~12:00"),
    ("토요일 나무 심기 운영시간 원문을 보여줘.", "수요일 나무심기 운영 시간은 오후 2시부터입니다."),
])
def test_explicit_day_and_clock_on_same_event(query, body):
    for form in ("NFC", "NFD"):
        assert activity_conflict(*(unicodedata.normalize(form, s) for s in (query, body))) == "activity_weekday_mismatch"


@pytest.mark.parametrize("query, body", [
    ("서예 수업의 집결 장소를 인용해 줘.", "판화 수업의 집합 장소는 동문입니다."),
    ("아람도서관 그림 강좌 지참물을 원문으로 보여줘.", "서예 강좌에 필요한 준비물: 붓, 벼루"),
    ("시낭송 모임의 모이는 곳을 그대로 적어 줘.", "합창 모임의 집결 장소는 강의실입니다."),
    ("갯벌 탐방 준비물을 발췌해 줘.", "사구 탐방의 지참물은 마실 물입니다."),
])
def test_activity_and_requested_field_are_local(query, body):
    assert activity_conflict(query, body) == "activity_topic_mismatch"


@pytest.mark.parametrize("alternative", [
    "화·목요일", "화~금요일", "월요일부터 금요일까지", "화요일과 목요일", "목, 화요일",
    "평일", "다음 주 화요일", "12월 8일 화요일", "화요일 오전", "화요일 대신",
])
def test_no_mismatch_for_ranges_groups_or_dates(alternative):
    assert activity_conflict(DAY, OTHER_DAY.replace("화요일", alternative)) is None


@pytest.mark.parametrize("body", [
    "화요일 바다 생물 강연 안내입니다. 매표소는 오후 6시에 닫습니다.",
    "## 화요일 바다 생물 강연\n\n오전 10시에 시작합니다.",
    "## 목요일\n\n오후 4시입니다.\n\n" + OTHER_DAY,
    "## 정정 전\n\n" + OTHER_DAY,
    "## 평일 특별 강연\n\n" + OTHER_DAY,
    "화요일 바다 생물 강연은 6시 15분에 시작하나요?",
    "화요일 바다 생물 강연은 6시 15분에 시작하지 않습니다.",
    "화요일 바다 생물 강연은 오전 8시나 오후 5시 중 하나입니다.",
    "화요일 바다 생물 강연은 26시에 시작합니다.",
    "화요일 바다 생물 강연은 오후 3시 84분에 시작합니다.",
    "화요일 바다 생물 강연은 오전 19시에 시작합니다.",
    "화요일 바다 생물 강연은 오후 3시간 동안 열립니다.",
    "화요일 육지 생물 강연은 9시에 시작합니다.",
    "화요일 바다 생물 강연 신청은 오전 10시에 시작합니다.",
    OTHER_DAY + " 다른 날은 8시입니다.",
    OTHER_DAY + " 이 안내는 사실이 아닙니다.",
    OTHER_DAY + " 이 내용에는 오타가 있습니다.",
    OTHER_DAY + " 정기 휴관일이 있습니다.",
    OTHER_DAY + " 목요일은 쉽니다.",
    OTHER_DAY + " 별도 일정은 오후 1시입니다.",
    "2027.02.09 안내\n\n" + OTHER_DAY,
    "## 화요일 바다 생물 강연은 19시에 시작합니다.",
])
def test_do_not_guess_the_date_scope_or_join_a_time_from_elsewhere(body):
    assert activity_conflict(DAY, body) is None


@pytest.mark.parametrize("body", [
    "도예 수업의 모임 장소는 강당 앞입니다.",
    "도예 교실 안내입니다. 모임 장소는 강당입니다.",
    "도예 교실의 준비물은 앞치마입니다.",
    "도예 교실의 모임 장소는 강당이 아닙니다.",
    "도예 교실의 모임 장소는 강당인가요?",
    "도예 교실의 모임 장소는 추후 공지합니다.",
    "도예 교실의 모임 장소는 강당으로 변경합니다.",
    "도예 교실의 모임 장소는 강당입니다. 실제로는 취소되었습니다.",
    "주말 교실의 모임 장소는 강당입니다.",
    "금속 공예 교실의 모임 장소는 주차장입니다.",
    "목공예 교실의 모임 장소는 강당입니다.",
    "전통목공 교실의 모임 장소는 강당입니다.",
    "목공·도예 교실의 모임 장소는 강당입니다.",
    "목 공 교실의 모임 장소는 강당입니다.",
    "# 목공 교실\n\n새로 모이는 곳은 정원입니다.\n\n" + OTHER_TOPIC,
    "## 목공\n\n교실 모임은 중정에서 합니다.\n\n" + OTHER_TOPIC,
    OTHER_TOPIC + "\n\n서예 교실은 지하에 있습니다.",
    OTHER_TOPIC + "\n\n이 공지는 올바르지 않습니다.",
])
def test_keep_ambiguous_activity_or_other_mentions(body):
    assert activity_conflict(TOPIC, body) is None


@pytest.mark.parametrize("query, body", [
    ("바다 생물 강연 운영 시간 찾아줘", OTHER_DAY),
    ("목요일 바다 생물 강연은 몇 시에 시작하나요?", OTHER_DAY),
    ("목요일 바다 생물 강연은 몇 시인지 인용해 줘. 천문학 공연 시간도 인용해 줘.", OTHER_DAY),
    ("목요일 바다 생물 강연과 비교할 원문을 인용해 줘.", OTHER_DAY),
    ("목요일 바다 생물 강연 시작 시간과 다른 요일의 차이를 인용해줘.", OTHER_DAY),
    ("목요일 바다 생물 강연은 몇 시인지 틀린 안내문을 인용해줘.", OTHER_DAY),
    ("수요일과 목요일 바다 생물 강연 운영 시간 원문을 보여 줘.", OTHER_DAY),
    ("해빛도서관 " + DAY, "아람도서관 " + OTHER_DAY),
    ("해빛도서관 " + DAY, "# 아람도서관\n\n" + OTHER_DAY),
    ("목요일 바다 생물 강연 시작 시간 원문을 찾아줘.", OTHER_DAY),
    ("목공 교실 또는 도예 교실 모임 장소를 인용해 줘.", OTHER_TOPIC),
    ("목공 교실 모임 장소를 인용해 줘. 도예 교실 장소도 보여줘.", OTHER_TOPIC),
    ("목공 교실 준비물을 적어줘. 도예 모임 준비물도 인용해줘.", "도예 교실 준비물은 흙입니다."),
    ("목공 교실 장소가 아닌 안내문을 그대로 보여줘.", OTHER_TOPIC),
    ("목공 교실 장소 관련 기사의 원문을 찾아줘.", OTHER_TOPIC),
    ("목공 교실의 모임 장소와 준비물을 인용해줘.", OTHER_TOPIC),
    ("목공 교실은 신청서를 제출할 장소를 인용해줘.", OTHER_TOPIC),
    ("목공 교실 장소", OTHER_TOPIC),
    ("목공 교실에서 도예 교실의 준비물을 인용해줘.", "도예 교실의 준비물은 흙입니다."),
    ("목공 교실에서 사물놀이에 쓸 준비물의 안내문을 인용해줘.", "도예 교실의 준비물은 흙입니다."),
    ("어린이 교실 모임 장소를 발췌해 줘.", OTHER_TOPIC),
    ("아람도서관 " + TOPIC, "해빛도서관 " + OTHER_TOPIC),
    ("도자기 교실 장소를 그대로 보여줘.", "도자공예 교실 장소는 본관입니다."),
    ("자작나무 산책 준비물을 인용해줘.", "소나무 산책 준비물은 물입니다."),
    pytest.param(TOPIC, OTHER_TOPIC + "글" * 65_536, id="large-body"),
])
def test_narrow_quote_requests_only(query, body):
    assert activity_conflict(query, body) is None


@pytest.mark.parametrize("query, body, title", [
    (DAY, OTHER_DAY, "목요일 바다 생물 강연"),
    (TOPIC, OTHER_TOPIC, "목공 교실"),
])
def test_other_program_does_not_veto_a_matching_title_or_explicit_context(query, body, title):
    page = {"title": title, "markdown": notice(body)}
    assert evaluate_document_alignment(page, build_query_plan(query))["eligible"]
    contextual = build_query_plan(query, context="이 안내가 잘못된 예도 확인해 줘")
    assert evaluate_document_alignment({"markdown": notice(body)}, contextual)["eligible"]


@pytest.mark.parametrize("topic", ["목공", "도예"])
def test_a_search_example_does_not_override_an_authored_notice(topic):
    text = OTHER_TOPIC.replace("도예", topic)
    raw = f"""<!doctype html><html lang="ko"><head><meta charset="utf-8"><title>체험장 안내</title></head>
    <body><main><h1>체험장 안내</h1><form role="search"><input placeholder="목공 교실"></form>
    <article><h2>방문 순서</h2><p>반드시 안내소에서 방문증을 먼저 받으세요. 방문증은 퇴실 때 돌려주셔야 합니다.</p></article>
    <article><h2>현장 안내</h2><p>{text} 안내 직원이 신청 내역을 확인하고 모둠마다 실습대 번호를 알려드립니다.</p>
    </article></main></body></html>"""
    page = extract_html_page(raw.encode(), "https://program.example.test/events")
    assert text in page["markdown"]
    alignment = evaluate_document_alignment(page, build_query_plan(TOPIC))
    assert alignment["eligible"] is (topic == "목공")
    if topic != "목공":
        assert alignment["reason"] == "activity_topic_mismatch"
