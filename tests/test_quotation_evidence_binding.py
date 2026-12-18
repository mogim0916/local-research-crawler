"""Literal Korean claims with one marked subject, in synthetic sources only."""

import unicodedata

import pytest

from local_crawler.query_intent import QUOTATION_CONFLICTS, build_query_plan, evaluate_document_alignment
from test_research_intent import archive_count, exact_sections, make as make, url


def quote(claim):
    return f"{claim} 구절을 원문 그대로 인용해 주세요."


CASES = [
    ("보고서 《달밤의 전파》는 이누리가 글을 썼다는", "보고서 『달밤의 전파』는 오하람이 글을 썼습니다.",
     "이누리가", "오하람이", "record_artist_mismatch"),
    ("〈북극점 관측〉의 통역을 송해솔이 맡았다는", "〈북극점 관측〉은 송해솔이 기록을 맡았습니다.",
     "통역", "기록", "quotation_attribute_mismatch"),
    ("홍시내가 〈골짜기 물길〉을 그렸다는", "홍시내가 그린 〈마을 물길〉은 한옥 뒤편의 샘을 담았습니다.",
     "골짜기", "마을", "record_title_mismatch"),
    ("《면직기 도면》을 복원한 사람이 조다경이라는", "《면직기 도면》을 복원한 사람은 차가람입니다.",
     "조다경", "차가람", "record_artist_mismatch"),
    ("겨울 학기에 ‘유리병 실험’이 매주 월요일에 열린다는", "겨울 학기 동안 ‘유리병 실험’은 매주 금요일에 열립니다.",
     "월요일", "금요일", "activity_weekday_mismatch"),
    ("‘배수 관측’ 장비 점검이 오후 여덟 시에 시작된다는", "‘배수 관측’ 장비 점검은 20:30에 시작합니다.",
     "여덟 시", "여덟 시 반", "activity_topic_mismatch"),
    ("‘나무병원’ 강의 장소가 북관 상담실이라고 적힌", "‘나무병원’ 강의는 남관 상담실에서 진행합니다.",
     "북관", "남관", "activity_topic_mismatch"),
    ("일요일 오후 세 시에 ‘별똥별 회의’가 열린다는", "‘안갯길 회의’는 일요일 오후 3시에 열립니다.",
     "별똥별", "안갯길", "activity_topic_mismatch"),
    ("최리원이 〈발굴 조사〉의 측량을 맡았다고 명시한", "〈발굴 조사〉의 촬영은 최리원이 맡았습니다.",
     "측량", "촬영", "quotation_attribute_mismatch"),
]


@pytest.mark.parametrize("claim,statement,old,new,reason", CASES)
async def test_reopen_unchanged_page_for_the_actual_fact(make, claim, statement, old, new, reason):
    body = f"# 시민 알림\n\n시민들이 지난달에 요청한 세부 내용을 공개합니다.\n\n{statement}"
    service = make([("notice", "시민 알림", body)])
    address = url("notice")
    query = quote(claim)
    held = await service.research_web(query, urls=[address])
    assert held["pages"][0]["intent_alignment"]["reason"] == reason
    assert reason in held["intent_diagnostics"]["caller_handoff"]["reasons"]
    assert held["intent_diagnostics"]["query_plan"]["raw_query"] == query
    assert not held["sections"] and not held["unverified_excerpts"]
    saved = service.archive.get(address, 3600)
    assert saved["markdown"] == body and service.originals.read(saved["original"]) == body.encode()

    found = await service.research_web(query.replace(old, new), urls=[address])
    assert found["pages"][0]["cached"] and len(service.fetcher.calls) == 1
    assert not found["pages"][0]["intent_alignment"]["semantic_truth_verified"]
    assert any(statement in part["text"] for part in found["sections"])
    exact_sections(found, service)


def reason_for(query, text, **hints):
    return evaluate_document_alignment({"markdown": text}, build_query_plan(query, **hints))["reason"]


@pytest.mark.parametrize("claim,statement,old,new,reason", CASES)
def test_an_additional_answer_or_correction_is_not_overruled(claim, statement, old, new, reason):
    query = quote(claim)
    assert reason_for(*(unicodedata.normalize("NFD", s) for s in (query, statement))) == reason
    alternative = (statement.replace("20:30", "20:00") if "20:30" in statement
                   else statement.replace(new, old))
    assert alternative != statement
    for body in (alternative + " " + statement, statement + "\n" + alternative,
                 statement + " 이 공지는 뒤에 정정되었습니다.", statement + " 위 내용은 사실이 아닙니다."):
        assert reason_for(query, body) not in QUOTATION_CONFLICTS


CLAIM, WRONG = CASES[1][:2]
RIGHT = WRONG.replace("기록", "통역")


async def test_discovery_only_saves_the_source_containing_the_requested_assignment(make):
    intro = "# 북극점 관측\n\n관측대의 활동과 참여자 명단을 공개합니다.\n\n"
    service = make([("one", "북극점 관측", intro + WRONG), ("two", "북극점 관측", intro + RIGHT)])
    result = await service.research_web(quote(CLAIM))
    assert not result["failed_urls"] and len(result["pages"]) == 2
    assert {part["url"] for part in result["sections"]} == {url("two")}
    assert not result["unverified_excerpts"] and archive_count(service) == 1
    exact_sections(result, service)


@pytest.mark.parametrize("query", [
    f"{CLAIM} 이야기를 반박하는 문장을 그대로 인용해 줘.",
    f"{CLAIM} 주장에 대한 반례를 인용해 줘.",
    f"{CLAIM} 보도를 검증한 대목을 인용해 줘.",
    f"{CLAIM} 게 맞아? 원문을 인용해 줘.",
    f"{CLAIM} 게 맞는지 확인하고 원문을 보여 줘.",
    f"{CLAIM} 내용의 정정문을 그대로 인용해 줘.",
    f"{CLAIM} 구절을 인용하고 참여자도 소개해 줘.",
    f"{CLAIM} 기사를 찾아 줘.",
    f"{CLAIM} 문장을 그대로 인용한 기사를 검색해 줘.",
    f"{CLAIM} 문장을 인용하면 될까요?",
    "〈북극점 관측〉에서 송해솔이 맡은 역할이 무엇인지 원문 그대로 인용해 줘.",
    "〈북극점 관측〉의 통역을 송해솔이 맡지 않았다는 근거를 그대로 인용해 줘.",
])
def test_one_affirmative_claim_is_required(query):
    assert reason_for(query, WRONG) not in QUOTATION_CONFLICTS


@pytest.mark.parametrize("body", [
    "# " + WRONG, "    " + WRONG, "\x60\x60\x60text\n" + WRONG + "\n\x60\x60\x60",
    "[[" + WRONG + "]]", "{{예문|" + WRONG + "}}", "<pre>" + WRONG + "</pre>", "예시 " + WRONG,
    WRONG.replace("〈", "“"), WRONG.replace("기록을", "기록과 통역을"),
    WRONG.replace("송해솔", "하나림"), WRONG.replace("북극점", "남극점"),
    WRONG + " 송해솔은 통역도 맡았습니다.", WRONG + " 이 기록에는 오류가 있습니다.",
    WRONG + " 역할이 바뀌었습니다.", WRONG + " 담당자 이름을 바로잡습니다.",
    WRONG + " " + RIGHT.replace("〈", "").replace("〉", ""),
])
def test_ambiguous_sources_and_markup_are_not_decisive(body):
    assert reason_for(quote(CLAIM), body) not in QUOTATION_CONFLICTS


def test_do_not_discard_constraints_or_guess_the_publisher():
    query = quote(CLAIM)
    assert reason_for(query, WRONG, must_include=["송해솔"]) not in QUOTATION_CONFLICTS
    assert reason_for(query, WRONG, must_include=["통역"]) == "missing_must_include"
    assert reason_for(query, WRONG, context="기록") not in QUOTATION_CONFLICTS
    assert reason_for(query, WRONG, aliases={"통역": ["기록"]}) not in QUOTATION_CONFLICTS
    assert reason_for("겨울연구소 자료에서 " + query, "# 여름연구소\n" + WRONG) not in QUOTATION_CONFLICTS
    mixed = "# 겨울연구소\n여름연구소 " + WRONG
    assert reason_for("겨울연구소 자료에서 " + query, mixed) not in QUOTATION_CONFLICTS


@pytest.mark.parametrize("claim,other", [
    ("〈한지 복원〉의 그림을 한누리가 맡았다는", "〈한지 복원〉은 한누리가 삽화를 맡았습니다."),
    ("〈바람길〉의 연출을 한누리가 맡았다는", "〈바람길〉의 감독은 한누리가 맡았습니다."),
    (CLAIM.replace("송해솔이", "누군가"), RIGHT),
    (CLAIM.replace("송해솔이", "연구원이"), RIGHT),
    ("〈바람길〉의 제작을 유다봄이 맡았다는", "〈바람길〉의 제작은 유다봄이가 맡았습니다."),
    ("홍시내가 〈물길〉을 그렸다는", "홍시내가 그린 〈마을 물길〉은 한옥을 담았습니다."),
    (CASES[3][0], "《면직기 도면》을 수집한 사람은 차가람입니다."),
    (CASES[4][0], "여름 학기 동안 ‘유리병 실험’은 금요일에 열립니다."),
    (CASES[5][0], "‘배수관측’ 장비 점검은 20:00에 시작합니다."),
    (CASES[5][0], "‘배수 관측’ 장비 점검은 8시에 시작합니다."),
    (CASES[5][0], "‘배수 관측’ 장비 점검은 오후 9시에 종료됩니다."),
    (CASES[5][0], "‘배수 관측’ 장비 점검 신청은 오후 9시에 시작합니다."),
    (CASES[5][0], "‘배수 관측’ 장비 점검은 20:30에 시작합니다. 앞 조는 저녁 여덟 시에 시작합니다."),
    (CASES[6][0], "‘나무병원’ 강의는 상담실에서 진행합니다."),
    (CASES[6][0], "‘나무병원’ 강의는 남관 강의실에서 진행합니다."),
    (CASES[7][0], "일요일 오후 네 시에는 ‘안갯길 회의’가 열립니다."),
])
def test_partial_matching_equivalent_values_and_separate_predicates(claim, other):
    assert reason_for(quote(claim), other) not in QUOTATION_CONFLICTS
