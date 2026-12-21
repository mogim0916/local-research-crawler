"""Korean requests to quote a *given* fact from a source, using synthetic prose."""

import unicodedata

import pytest

from local_crawler._korean_activity import activity_conflict
from local_crawler._korean_work_credit import work_conflict
from test_research_intent import archive_count, exact_sections, make as make, response, url


CREDITS = [
    ("『산골의 긴 겨울』의 작가가 배한결이라고 기록된", "장편 『산골의 긴 겨울』의 작가는 명수다.",
     "배한결", "명수", "record_artist_mismatch"),
    ("《강 건너》의 글쓴이가 류하라고 적힌", "《강 위》의 글쓴이는 류하입니다.",
     "강 건너", "강 위", "record_title_mismatch"),
    ("〈긴 강의 끝〉의 그린이가 주서림이라고 설명한", "〈긴 강의 끝〉의 글쓴이는 주서림이며 그린이는 마은별이다.",
     "주서림", "마은별", "record_artist_mismatch"),
    ("시인 고여진이 쓴 작품이 「바람」이라고 밝힌", "시인 백한결은 「바람」을, 시인 고여진은 「무지개」를 썼다.",
     "고여진", "백한결", "record_artist_mismatch"),
    ("화가 문결이 그린 그림이 〈구름〉이라는", "화가 문결은 〈아침 바다〉를, 화가 배세주는 〈구름〉을 그렸다.",
     "구름", "아침 바다", "record_artist_mismatch"),
]
ACTIVITIES = [
    ("달빛 도보 여행이 월요일 아침 여덟 시에 시작된다는", "금요일 달빛 도보 여행은 오전 8시에 시작됩니다.",
     "월요일", "금요일", "activity_weekday_mismatch"),
    ("수요일 노을 관측이 오후 6시 30분에 시작된다는", "노을 관측은 수요일 오후 일곱 시에 시작합니다.",
     "오후 6시 30분", "오후 일곱 시", "activity_topic_mismatch"),
    ("금요일 새벽 소풍 때 나무 다리 옆에 모인다는", "금요일 새벽 소풍 참가자는 수차 옆에 모입니다.",
     "나무 다리", "수차", "activity_topic_mismatch"),
    ("토요일 무늬 탐구에서 초급반이 남문 앞에 모인다는", "토요일 무늬 탐구 고급반은 남문 앞에, 초급반은 북쪽 길목에 모입니다.",
     "초급반", "고급반", "activity_topic_mismatch"),
    ("목요일 조형 강연 주제가 빗물의 여행이라는", "목요일 조형 강연 주제는 숲의 색이고 일요일 조형 강연 주제는 빗물의 여행입니다.",
     "목요일", "일요일", "activity_topic_mismatch"),
]


def quotation(fact):
    return f"안내 자료에서 {fact} 구절을 그대로 인용해 주세요."


@pytest.mark.parametrize("fact,text,old,new,reason", CREDITS + ACTIVITIES)
async def test_reopen_the_saved_original_for_the_fact_actually_stated(make, fact, text, old, new, reason):
    service = make([])
    address = url("source")
    body = (f"# 관람 안내\n\n관람객은 서로 다른 그림을 비교합니다. "
            f"자세한 내용은 안내소에 문의하세요.\n\n{text}")
    service.fetcher.routes[address] = response("source", body)
    held = await service.research_web(quotation(fact), urls=[address])
    assert held["pages"][0]["intent_alignment"]["reason"] == reason
    assert not held["sections"] and not held["unverified_excerpts"]
    saved = service.archive.get(address, 3600)
    assert saved["markdown"] == body and service.originals.read(saved["original"]) == body.encode()
    found = await service.research_web(quotation(fact.replace(old, new)), urls=[address])
    assert found["pages"][0]["cached"] and len(service.fetcher.calls) == 1
    assert any(text in item["text"] for item in found["sections"])
    exact_sections(found, service)


@pytest.mark.parametrize("fact,text,old,new,reason", [CREDITS[2], ACTIVITIES[3]])
async def test_discovery_does_not_promote_or_save_a_swapped_assignment(make, fact, text, old, new, reason):
    query = quotation(fact)
    service = make([("source", query, "# 현장 해설\n\n" + text)])
    result = await service.research_web(query)
    assert result["pages"][0]["intent_alignment"]["reason"] == reason
    assert not result["sections"] and not result["unverified_excerpts"]
    assert not archive_count(service)


@pytest.mark.parametrize("fact,text,old,new,reason", CREDITS + ACTIVITIES)
def test_only_an_explicit_unambiguous_contradiction(fact, text, old, new, reason):
    conflict = work_conflict if reason.startswith("record_") else activity_conflict
    query = quotation(fact)
    assert conflict(unicodedata.normalize("NFD", query), unicodedata.normalize("NFD", text)) == reason
    assert conflict(quotation(fact.replace(old, new)), text) is None
    assert conflict(query, text + " 이 내용은 잘못 적혀 정정했습니다.") is None
    assert conflict(query, text + " " + text.replace(new, old)) is None
    assert conflict(query, "# " + text) is None
    assert conflict(f"{fact} 관련 자료를 찾아 줘.", text) is None
    assert conflict(f"{fact} 구절을 그대로 인용한 기사를 찾아 줘.", text) is None
    assert conflict(query.replace("그대로", "비교해서"), text) is None
    assert conflict(query.replace("구절을", "것이 맞는지 확인하고 구절을"), text) is None


@pytest.mark.parametrize("claim,text,old,new", [
    ("〈장마〉의 그린이가 강별이라는", "〈장마〉는 초여름이 그렸고 〈소나기〉는 강별이 그렸다.", "강별", "초여름"),
    ("강별 작가가 그린 작품이 〈장마〉라는", "〈소나기〉는 강별이, 〈장마〉는 초여름이 그렸다.", "장마", "소나기"),
    ("『긴 마을』의 글쓴이가 초여름이라는", "『긴 마을』의 글은 이우가, 그림은 초여름이 맡았다.", "초여름", "이우"),
    ("‘긴 마을’의 글쓴이가 초여름이라는", "“긴 마을”의 글쓴이는 이우고 그린이는 초여름입니다.", "초여름", "이우"),
    ("『워낭』의 작가가 이우였다고 적힌", "『워낭』의 작가는 강별이었다.", "이우였", "강별이었"),
])
def test_the_verb_only_belongs_to_the_specified_subject_and_object(claim, text, old, new):
    assert work_conflict(quotation(claim), text) == "record_artist_mismatch"
    assert work_conflict(quotation(claim.replace(old, new)), text) is None


@pytest.mark.parametrize("claim,text,old,new", [
    ("목요일 하천 탐사 시작 시각이 오후 여섯 시라고 적힌", "목요일 하천 탐사는 오후 8시에 시작합니다.",
     "여섯", "여덟"),
    ("목요일 하천 탐사가 저녁 여섯 시에 시작한다는", "목요일 하천 탐사의 시작 시간은 20시입니다.",
     "여섯", "여덟"),
    ("목요일 하천 탐사가 저녁 여섯 시에 시작한다는",
     "수요일 하천 탐사는 오후 여섯 시에 시작하고 목요일 하천 탐사는 아침 일곱 시에 시작합니다.",
     "목요일", "수요일"),
    ("목요일 하천 탐사 주제가 해양 쓰레기라는", "수요일 하천 탐사 주제는 해양 쓰레기이고 목요일은 물살입니다.",
     "목요일", "수요일"),
    ("목요일 하천 탐사 때 서쪽 바위 앞에 모인다는", "목요일 하천 탐사 집결 장소는 동문 앞입니다.",
     "서쪽 바위", "동문"),
    ("목요일 하천 탐사 때 서쪽 바위 앞에 모인다는",
     "목요일 하천 탐사 때 안내소에 모이고 수요일 하천 탐사 때 서쪽 바위 앞에 모입니다.",
     "목요일", "수요일"),
    ("목요일 하천 탐사가 물억새 숲에서 열린다는", "목요일 하천 탐사는 느티나무 길에서 열립니다.",
     "물억새 숲", "느티나무 길"),
    ("수요일 천체 교실이 낮 두 시에 시작한다는", "수요일 기상 교실은 낮 두 시에 시작합니다.",
     "천체", "기상"),
    ("토요일 도예 모임이 낮 두 시에 시작한다는", "토요일 도예 모임은 낮 2시 반에 시작합니다.",
     "두 시", "두 시 반"),
])
def test_labels_and_shared_predicates_agree_on_the_same_notice(claim, text, old, new):
    assert activity_conflict(quotation(claim), text) == "activity_topic_mismatch"
    assert activity_conflict(quotation(claim.replace(old, new)), text) is None


@pytest.mark.parametrize("query,text", [
    ("『강』의 작가가 누구라고 적혀 있는지 인용해 줘.", "『강』의 작가는 이동윤이다."),
    ("『강』의 그린이가 최이안이라는", "『강』의 글쓴이는 이희다."),
    ("『강』의 글쓴이가 서단이라는", "『비』의 글쓴이는 양유진이다."),
    ("『강』의 작가가 서단이라는", "『강』의 작가는 미상이다."),
    ("『강』의 작가가 서단이라는", "『강』의 작가는 강하나가 아니다."),
    ("『강』의 작가가 서단이라는", "『강』의 작가는 강하나와 서단이다."),
    ("『강』의 작가가 서단이라는", "『강』의 작가는 강하나다. 서단도 함께 썼다."),
    ("『강』의 작가가 이별이라는", "『강』의 작가는 이별이입니다."),
    ("『강』의 작가가 이슬이라는", "『강』의 작가는 이슬이었다."),
])
def test_do_not_guess_missing_or_negated_authorship(query, text):
    assert work_conflict(quotation(query), text) is None


@pytest.mark.parametrize("query,text", [
    ("월요일 독서 교실 주제가 무엇이라는", "월요일 독서 교실 주제는 얼음입니다."),
    ("월요일 독서 교실 주제가 숲이라는", "월요일 독서 교실은 열리지 않습니다."),
    ("월요일 독서 교실 주제가 숲이라는", "목요일 기초 모임 주제는 산입니다."),
    ("월요일 독서 교실이 오후 두 시에 시작된다는", "월요일 독서 교실 접수는 오전 9시에 시작합니다."),
    ("월요일 독서 교실이 오후 두 시에 시작된다는", "월요일 독서 교실은 오후 3시에 끝납니다."),
    ("월요일 독서 교실이 오후 두 시에 시작된다는", "월요일 독서 교실은 14:00에 시작합니다."),
    ("월요일 독서 교실이 19시에 시작된다는", "월요일 독서 교실은 오후 일곱 시에 시작합니다."),
    ("월요일 독서 교실이 오후 두 시에 시작된다는", "월요일 독서 교실은 두 시에 시작합니다."),
    ("월요일 독서 교실 때 현관에 모인다는", "월요일 독서 교실 참가자는 현관 앞에 모입니다."),
    ("월요일 독서 교실 때 현관에 모인다는", "화요일 독서 교실은 정문에 모이지 않습니다."),
    ("월요일 독서 교실이 오후 두 시에 시작된다는", "월요일 독서논술 교실은 14시에 시작합니다."),
    ("월요일 독서 교실이 오후 두 시에 시작된다는", "월요일 어린이 교실은 14시에 시작합니다."),
    ("월요일 독서 교실이 밤 열두 시에 시작된다는", "월요일 독서 교실은 00:00에 시작합니다."),
])
def test_do_not_join_unrelated_or_ambiguous_notice_fragments(query, text):
    assert activity_conflict(quotation(query), text) is None
