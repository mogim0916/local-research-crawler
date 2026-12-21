"""Korean source-local claims with competing values, roles and corrections."""

import copy
from hashlib import sha256
from unicodedata import normalize

import pytest

from local_crawler import universal_research as research
from local_crawler.devdocs import DevDocs
from local_crawler.query_intent import build_query_plan
from test_research_intent import exact_sections, make as make, url


BOOK = "《작은 마중》"
TRANSFER = f"{BOOK}의 한국어판 번역자가 누구야?"
ARTIST = f"{BOOK}을 영어로 번역한 이는 박초원이다."
KOREAN = f"{BOOK}의 우리말 번역은 홍지민이 맡았다."
LECTURE = "산바람 강당의 첫 강연은 오후 3시 25분에 시작한다"
CLOCK = "산바람 강당 첫 강연 시작 시각은 15:25입니다."
OTHER_TIME = "산바람 강당의 사전 설명회는 오후 3시 25분에 시작합니다."
COST = "2022년 유리강 자료실의 대출 실적은 1,640건이다"
OTHER_YEAR = "유리강 자료실의 2021년 대출 실적은 1,640건이다."
COUNT = "유리강 자료실에서 2022년에 대출한 자료는 총 1,640건이다."
ENROLL = "만 14세도 솔잎 공방 인쇄 교실에 신청할 수 있다는 근거만 보여 주세요."
OTHER_AGE = "솔잎 공방 인쇄 교실의 작품 발표회는 만 14세부터 관람 가능합니다."
AGE = "솔잎 공방 인쇄 교실은 만 14세 이상이면 신청할 수 있습니다."
DELIVERY = "봄내 소식지는 총 몇 부 배포했어요?"
QUANTITY = "봄내 소식지를 총 418부 배부했습니다."
NEIGHBOR = "봄내 소식지를 배포한 곳은 모두 18곳입니다."
FILL = "\n\n".join(f"보관 작업 제{n}단계에서는 종이의 상태를 살펴보고 묶음에 있는 원래 순서를 보존합니다."
                   for n in range(88))


def picked(query, text, cap):
    digest = sha256(text.encode()).hexdigest()
    page = {"url": url("records"), "title": "기록 열람", "markdown": text,
            "devdocs": {"content_sha256": digest}}
    result = DevDocs(None, registry=[]).select_sections(
        [page], query, plan=build_query_plan(query), max_chars_per_section=cap,
    )
    assert result["alignments"][0]["semantic_truth_verified"] is False
    for row in result["sections"]:
        left, right = row["char_range"]
        assert text[left:right] == row["text"] and 0 < right - left <= cap
        assert row["content_sha256"] == digest
    return result["sections"]


@pytest.mark.parametrize("cap", [500, 3500])
@pytest.mark.parametrize("query,other,needed", [
    (TRANSFER, ARTIST, KOREAN),
    (f"{BOOK} 작사가를 알려 주는 문장이 있나요?", f"{BOOK}의 작곡은 박초원이 맡았다.",
     f"{BOOK}의 노랫말을 지은 사람은 아직 알려지지 않았다."),
    ("조각 〈소낙비〉를 청동으로 만들었는지 궁금해요.", "조각 〈소낙비〉의 받침대는 청동으로 만들었다.",
     "조각 〈소낙비〉는 청동 대신 철로 제작했다."),
    ("‘솔잎 광장의 월요일 연장 개방은 없다’는 말을 바로잡을 원문을 보여 줘.",
     "솔잎 광장의 화요일 연장 개방은 없습니다.", "솔잎 광장은 월요일 야간에도 개방합니다."),
    ("표본실의 금요일 저녁 개방 여부를 알려 줘.", "표본실의 토요일 저녁 연장 개방은 없습니다.",
     "표본실은 금요일 야간에 문을 열지 않습니다."),
    ("비 오는 날에 골목 합주단은 어떻게 되나요?", "비 오는 날 골목 합창단은 온라인으로 전환합니다.",
     "골목 합주단은 우천 시 강당에서 연주합니다."),
    (DELIVERY, NEIGHBOR, QUANTITY),
    ("해송제과에서 화요일에 설탕 반 톤을 쓴 게 맞나요?",
     "해송제과는 수요일에 설탕 반 톤을 썼다.", "해송제과의 화요일 설탕 사용량은 미집계 상태다."),
    ("푸른창고의 4월 말 재고는 3월 말보다 몇 권 달라졌나요?",
     "푸른창고의 3월 말 재고는 2월 말보다 19권 늘어났다.",
     "푸른창고는 4월 말과 3월 말 재고의 차이를 아직 파악하지 못했다."),
    ("산바람 강당에서 마지막 입장은 몇 시까지 가능할까요?",
     "산바람 강당의 기념품 판매는 오후 7시까지 가능합니다.",
     "산바람 강당의 마지막 입장 시각은 아직 발표하지 않았습니다."),
    ("오솔길 전시실 야간 해설은 몇 시에 시작해?",
     "오솔길 전시실 야간 상영은 오후 9시에 시작합니다.", "오솔길 전시실은 야간 해설을 중단했습니다."),
    (f"“{LECTURE}” 이 말을 뒷받침하는 자료만 뽑아 주세요.", OTHER_TIME, CLOCK),
    (f"기록에서 다음 주장에 반대되는 근거를 찾아 줘.\n{COST}.", OTHER_YEAR,
     "유리강 자료실의 2022년 대출 실적은 총 1,460건이었다."),
    (f"“{COST}”에 맞는 구절만 인용해 줘.", OTHER_YEAR, COUNT),
    (ENROLL, OTHER_AGE, AGE),
])
def test_nearby_value_does_not_outweigh_the_requested_scope(query, other, needed, cap):
    body = f"# 기록 열람\n\n{other}\n\n{FILL}\n\n{needed}\n\n{FILL}"
    assert len(body) > 2 * cap
    rows = picked(query, body, cap)
    assert any(needed in row["text"] for row in rows)
    assert not any(other in row["text"] for row in rows)


@pytest.mark.parametrize("cap", [500, 3500])
@pytest.mark.parametrize("query,other,genuine,contrary", [
    (f"“{LECTURE}”라는 내용을 지지하는 기록만 골라 줘.", OTHER_TIME, CLOCK,
     "산바람 강당의 첫 강연은 오후 3시 52분에 시작합니다."),
    (f"“{COST}” 이 내용이 사실이라고 적힌 대목만 찾아주세요.", OTHER_YEAR, COUNT,
     "유리강 자료실의 2022년 대출 실적은 총 1,460건이었다."),
    (ENROLL, OTHER_AGE, AGE, "솔잎 공방 인쇄 교실은 만 14세를 초과해야 신청 가능합니다."),
    (ENROLL, OTHER_AGE, AGE, "솔잎 공방 인쇄 교실은 만 15세 이상만 신청 가능합니다."),
])
async def test_claim_needs_the_matching_answer_after_projection(
        make, monkeypatch, query, other, genuine, contrary, cap):
    service = make([
        ("right", "일정", f"# 일정\n\n{other}\n\n{FILL}\n\n{genuine}"),
        ("wrong", "일정", f"# 일정\n\n{other}\n\n{FILL}\n\n{contrary}"),
    ])
    for name in ("right", "wrong"):
        result = await service.research_web(query, urls=[url(name)], max_chars_per_section=cap)
        assert not result["failed_urls"] and not result["unverified_excerpts"]
        exact_sections(result, service)
        if name == "right":
            assert any(genuine in row["text"] for row in result["sections"])
        else:
            assert not result["intent_diagnostics"]["caller_handoff"]["evidence_counts"]["source_passages"]
        assert all(other not in row["text"] for row in result["sections"])
        if result["sections"]:
            with monkeypatch.context() as patch:
                patch.setattr(research, "RESPONSE_BYTES", research._size(result) - 128)
                projected = research._bounded(copy.deepcopy(result))
            exact_sections(projected, service)
            handoff = projected["intent_diagnostics"]["caller_handoff"]
            assert handoff["semantic_truth_verified"] is False
            quotas = handoff["evidence_counts"]
            assert quotas["weak_sections"] + quotas["source_passages"] == len(projected["sections"])
            assert all(row in result["sections"] for row in projected["sections"])


@pytest.mark.parametrize("encoding", ["NFC", "NFD"])
def test_exception_belongs_to_the_open_answer_even_across_line_breaks(encoding):
    query = "수요일 밤에 강당을 빌릴 수 있나요? 대관 조건을 확인해 줘."
    right = "강당은 저녁 대관을 받습니다.\r\n다만, 수요일 밤에는 대관하지 않습니다."
    other = "강당은 수요일 낮에도 대관이 가능합니다."
    text = normalize(encoding, f"# 대관 공지\r\n\r\n{other}\r\n\r\n{FILL}\r\n\r\n{right}")
    rows = picked(normalize(encoding, query), text, 500)
    assert any(normalize(encoding, right) in row["text"] for row in rows)


@pytest.mark.parametrize("query,rival,answer", [
    ("느티 사무국 심사 안내는 언제 접수해? 현장 서류 접수 시간을 보고 싶어.",
     "느티 사무국 사전 서류 접수는 오후 2시부터 받습니다.",
     "느티 사무국 현장 서류 접수 시각은 오후 4시입니다."),
    ("합창 캠프의 숙소 이용료는 전원 무료라는 말이 맞나요?",
     "합창 캠프 안내 책자는 전원 무료입니다.", "합창 캠프의 숙소 이용료는 일부 참가자만 면제합니다."),
    ("음악 캠프 현장 발권은 오후 5시라고 적혀 있나요?",
     "음악 캠프의 인터넷 예매는 오후 5시에 끝납니다.", "음악 캠프는 현장 발권을 중단했습니다."),
    ("여름 연구소가 보낸 견본의 총중량을 알려 주세요.",
     "여름 연구소가 보낸 견본은 네 상자로 나눠 담았다.", "여름 연구소가 보낸 견본의 무게는 72kg이었다."),
    ("흰새벽 월간지의 3월 대출 건수가 작년보다 3.1% 증가했다는 말을 반박하는 대목만 보고 싶어.",
     "흰새벽 월간지의 2월 대출 건수는 작년보다 3.1% 증가했다.",
     "흰새벽 월간지의 3월 대출 건수는 지난해와 비교해 3.1% 줄었다."),
    ("‘동부 수로의 오전 7시 수위는 기준보다 2.8cm 낮았다’는 설명을 뒷받침하는 문장만 인용해 줘.",
     "동부 수로의 오후 7시 수위는 기준보다 2.8cm 낮았다.", "동부 수로의 오전 7시 수위는 기준 대비 −2.8cm였다."),
    ("매화 생태 교실은 초등학생도 참여할 수 있나요?",
     "은행 생태 교실은 초등학생도 참여할 수 있습니다.", "매화 생태 교실은 초등학생을 받지 않습니다."),
    ("물빛 기념관 자전거를 가지고 들어갈 수 있나요?",
     "물빛 기념관에 유모차를 가지고 들어갈 수 있습니다.", "물빛 기념관은 자전거 반입을 금지합니다."),
])
def test_a_copied_answer_can_change_scope_without_changing_the_figure(query, rival, answer):
    body = f"# 행사 안내\n\n{rival}\n\n{FILL}\n\n{answer}"
    rows = picked(query, body, 500)
    assert any(answer in row["text"] for row in rows)


@pytest.mark.parametrize("query,other", [
    ("은빛 작가촌의 목요일 셔틀 출발은 언제야?", "은빛 작가촌의 금요일 셔틀은 오후 1시에 출발합니다."),
    ("솔빛 강당 본행사 시작 시간이 몇 시야?", "솔빛 강당 본행사 시작 시간은 18:76입니다."),
    ("봄뜰 수족관의 수조 용량은 얼마야?", "봄뜰 수족관 수조의 무게는 27킬로그램입니다."),
    ("가을 소풍 차량에 자전거를 실을 수 있나요?", "가을 소풍 차량에 손수레를 실을 수 있습니다."),
    ("푸른 기념관은 출입증을 다시 발급해 주나요?", "푸른 기념관은 주차권을 재발급해 드립니다."),
    ("바다 캠프의 현장 신청 장소가 대강당이라는 안내가 맞아?", "바다 캠프의 사전 신청 장소는 대강당입니다."),
    (f"“{LECTURE}” 이 주장을 지지하는 대목만 찾아 줘.", OTHER_TIME + "\n\n~~~\n" + CLOCK + "\n~~~"),
    (ENROLL, OTHER_AGE + "\n\n~~" + AGE + "~~"),
])
def test_another_record_or_a_protected_example_alone_cannot_be_promoted(query, other):
    rows = picked(query, "# 기록 열람\n\n" + other, 500)
    assert all(row["intent_alignment"]["level"] == "weak" for row in rows)


@pytest.mark.parametrize("question,other,answer", [
    ("‘미화란이 《두꺼운 장갑》의 삽화를 그렸다’는 주장과 일치하는 구절만 줘.",
     "《두꺼운 장갑》에서 미화란은 글을 썼다.", "그림책 《두꺼운 장갑》을 그린 이는 미화란이다."),
    ("《붉은 다리》 3권의 만화를 오은결이 그렸다는 근거만 보여 줘.",
     "《붉은 다리》 1권의 만화를 그린 이는 오은결이다.", "《붉은 다리》 세 번째 권의 작화는 오은결이 맡았다."),
    ("남창 창고에 보관한 옛 사진은 정확히 몇 장인가요?", "남창 창고에 보관한 도면은 총 120장입니다.",
     "남창 창고에 보관한 옛 사진은 정확히 120장이 아니라 122장입니다."),
    ("고운 생태원에 심은 참나무 수가 정확히 몇 그루인가요?", "고운 생태원에 심은 감나무는 45그루다.",
     "고운 생태원에는 참나무를 정확히 45그루가 아닌 54그루 심었다."),
    ("붉은 등대 개관 기념식의 요일이 궁금합니다.",
     "붉은 등대는 장비를 일요일에 옮깁니다.", "붉은 등대 개관 기념식은 수요일로 미뤘습니다."),
])
def test_keep_the_subject_when_the_same_name_or_old_value_is_repeated(question, other, answer):
    rows = picked(question, f"# 공지\n\n{other}\n\n{FILL}\n\n{answer}", 500)
    assert any(answer in row["text"] for row in rows)


def test_an_ordinary_disclaimer_is_still_not_a_correction():
    question = "고운 생태원에 심은 참나무 수가 정확히 몇 그루인가요?"
    text = "이 글에서는 고운 생태원에 심은 참나무 수를 다루지 않습니다."
    assert not picked(question, text, 500)


@pytest.mark.parametrize("query,answer", [
    ("참빛 복지관의 방문자는 몇 명이야? 한 문장만 인용해 줘.", "참빛 복지관의 방문자 수는 아직 미정입니다."),
    ("참빛 복지관의 방문자가 125명이 맞나요? 근거만 알려 줘.", "참빛 복지관의 방문자는 총 152명입니다."),
    ("새봄 독서회에 만 15세도 신청할 수 있나요? 근거 문장만 보여 줘.",
     "새봄 독서회는 만 16세 이상만 신청 가능합니다."),
    ("《여름나무》 그린이가 누구야? 관련 문장만 찾아 줘.", "《여름나무》의 그린이는 미상입니다."),
    ("강변 광장의 마지막 입장이 오후 5시 20분이 맞아? 문장만 골라 줘.",
     "강변 광장의 마지막 입장은 17:02입니다."),
    ("새별 산책로가 2km라는 주장을 지지하는 원문만 찾아 줘.", "새별 산책로는 총 2,000m다."),
])
def test_asking_for_one_sentence_does_not_exclude_a_negative_answer(query, answer):
    assert any(answer in r["text"] for r in picked(query, answer, 500))


@pytest.mark.parametrize("claim,negative", [
    ("가을 공연 첫 입장은 오전 11시다", "가을 공연 첫 입장은 오전 11시가 아닙니다."),
    ("찬솔 도서관의 대출은 730건이다", "찬솔 도서관의 대출은 730건이 아닙니다."),
    ("찬솔 도서관의 순회버스는 오후 3시에 출발한다", "찬솔 도서관의 순회버스는 15:00에 출발하지 않습니다."),
])
def test_negative_reading_of_the_same_value_is_not_corroboration(claim, negative):
    assert not picked(f"“{claim}” 이 내용을 지지하는 기록만 찾아 줘.", negative, 500)
    assert any(negative in r["text"] for r in picked(f"“{claim}” 반박할 문장만 뽑아 줘.", negative, 500))


@pytest.mark.parametrize("tail", ["위 내용은 무효입니다.", "이 시간표는 취소됐습니다."])
def test_immediate_retraction_does_not_license_a_quote(tail):
    text = f"{OTHER_TIME}\n\n{FILL}\n\n{CLOCK} {tail}"
    assert not picked(f"“{LECTURE}” 이 주장에 일치하는 대목만 인용해 줘.", text, 500)
    reissued = "산바람 강당의 첫 강연은 오후 3시 25분에 시작합니다."
    rows = picked(f"“{LECTURE}” 이 주장을 지지하는 대목만 인용해 줘.", text + "\n\n" + reissued, 500)
    assert any(reissued in r["text"] for r in rows)
    assert not any(tail in r["text"] for r in rows)


@pytest.mark.parametrize("cap", [500, 3500])
def test_unusually_long_exception_cannot_be_presented_as_a_complete_answer(cap):
    warning = "다만, " + "사전 등록한 수강생 가운데 " * 320 + "등록을 마친 경우에만 적용합니다."
    text = f"{OTHER_TIME}\n\n{CLOCK} {warning}"
    row, = picked(f"“{LECTURE}” 이 주장을 지지하는 대목만 인용해 줘.", text, cap)
    assert CLOCK in row["text"] and not row["quote_eligible"]
    assert text[slice(*row["sentence_char_range"])] == CLOCK + " " + warning


@pytest.mark.parametrize("title,field,question", [
    ("〈긴 여름밤〉", "첫 공연 장소", "어디야?"),
    ("《너른 물길》", "초판 발행처", "어디인가요?"),
    ("〈붉은 돌〉", "제작 시기", "언제인가요?"),
])
def test_explicit_absence_of_a_record_can_answer_only_the_open_question(title, field, question):
    missing = f"{title}의 {field}를 확인할 기록이 없습니다."
    other = f"{title}의 전시 설명회는 열린 극장에서 진행합니다."
    no_source = f"{title}의 {field}를 확인해 줄 자료가 없다."
    for source in (missing, f"# 작품 기록\n\n{other}\n\n{FILL}\n\n{missing}", no_source):
        rows = picked(f"{title}의 {field}는 {question}", source, 500)
        row, = rows
        assert (missing in row["text"] or no_source in row["text"]) and other not in row["text"]
        assert row["intent_alignment"]["level"] == "weak"
        label, = row["scope_evidence"]
        assert source[slice(*label["char_range"])] == title == label["value"]
        assert sha256(title.encode()).hexdigest() == label["text_sha256"]
    assert not picked(f"{title}의 {field}가 열린 극장이라는 근거만 인용해 줘.", missing, 500)


def test_unrelated_audience_permission_is_not_an_enrolment_record():
    question = "참새 교실에서 청소년이 들을 수 있는 과정은 무엇인가요?"
    audience = "참새 교실 발표회에는 청소년도 관람할 수 있습니다."
    limited = "참새 교실은 입문 과정에서 청소년 참여를 허용합니다."
    rows = picked(question, f"# 과정 안내\n\n{audience}\n\n{limited}", 500)
    row, = rows
    assert limited in row["text"] and audience not in row["text"]


@pytest.mark.parametrize("query,nearby,target", [
    ("2025년 강변 학당 여름 강좌 수는 모두 몇 개인가요?",
     "강변 학당 여름 강좌는 2023년에 17개였다.", "2025년 강변 학당에서 개설한 여름 강좌는 15개였다."),
    ("해금 연습 성인반은 월요일 수업이 없다던데 사실인가요?",
     "해금 연습 어린이반은 월요일 수업이 없습니다.", "해금 연습 성인반의 월요일 수업 여부는 미정입니다."),
])
def test_count_question_and_weekday_are_not_distinct_class_names(query, nearby, target):
    row, = picked(query, nearby + "\n\n" + target, 500)
    assert target in row["text"]
    assert row["intent_alignment"]["document_level"] != "weak"


def test_refuting_a_different_age_does_not_justify_the_neighbouring_workshop():
    question = "초등학생이 대나무 공예 수업을 신청할 수 있다는 안내가 맞을까?"
    competing = "한지 공예 교실은 초등학생만 신청할 수 있습니다."
    different_age = "대나무 공예 교실에는 고등학생도 신청할 수 있습니다."
    rows = picked(question, f"{competing}\n\n{FILL}\n\n{different_age}", 500)
    assert all(r["intent_alignment"]["level"] == "weak" for r in rows)
