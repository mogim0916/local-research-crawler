"""Synthetic sources for quoted credits involving several people or works."""

from hashlib import sha256
import unicodedata

import pytest

from local_crawler._korean_work_credit import work_conflict
from local_crawler.network import FetchResult
from test_research_intent import archive_count, exact_sections, make as make, url


CREDITS = [
    ("전시 해설이 목판화 〈긴 오후〉의 작가를 문아현으로 밝힌 문장을 원문 그대로 인용해 줘.",
     "목판화 〈긴 오후〉의 작가는 서도훈이고 기증자는 문아현이다.", "문아현", "서도훈"),
    ("이가람이 『밤의 기차』의 글쓴이라는 사실을 보여 주는 문장을 그대로 인용해 주세요.",
     "『밤의 기차』는 최하늘이 글을 쓰고 이가람이 그림을 그렸습니다.", "이가람", "최하늘"),
    ("신간 소개에서 동화집 『초록 숲』의 그린이가 백가온이라고 명시한 문장을 발췌해 줘.",
     "그린이가 한태경인 동화집 『초록 숲』은 윤별이 쓴 이야기 세 편을 묶은 책입니다.", "백가온", "한태경"),
    ("기획전 기록 중 김단우가 촬영한 사진의 제목이 〈마을 길〉임을 밝힌 원문을 그대로 인용해 줘.",
     "김단우가 촬영한 사진의 제목은 〈마을 숲〉이다.", "마을 길", "마을 숲"),
]


@pytest.mark.parametrize("query,statement,other,right", CREDITS)
async def test_reopen_same_html_with_exact_credit(make, query, statement, other, right):
    service = make([])
    address = url("catalogue")
    raw = ("<!doctype html><html lang='ko'><head><title>계절 기획전</title></head><body><main>"
           "<article><h1>계절 기획전</h1><p>봄이 오기를 기다리는 사람들을 위해 기획전의 뒷이야기를 소개합니다.</p>"
           f"<p>{statement}</p></article></main></body></html>").encode()
    service.fetcher.routes[address] = FetchResult(address, raw, "text/html;charset=utf-8", 200, {}, len(raw), len(raw))
    held = await service.research_web(query, urls=[address])
    reason = "record_title_mismatch" if "제목" in query else "record_artist_mismatch"
    assert held["pages"][0]["intent_alignment"]["reason"] == reason
    assert reason in held["intent_diagnostics"]["caller_handoff"]["reasons"]
    assert not held["sections"] and not held["unverified_excerpts"]
    saved = service.archive.get(address, 3600)
    assert statement in saved["markdown"] and service.originals.read(saved["original"]) == raw

    result = await service.research_web(query.replace(other, right), urls=[address])
    assert result["pages"][0]["cached"] and len(service.fetcher.calls) == 1
    assert any(statement in item["text"] for item in result["sections"])
    assert not result["unverified_excerpts"]
    assert all(item["raw_sha256"] == sha256(raw).hexdigest() for item in result["sections"])
    exact_sections(result, service)


async def test_a_donor_with_the_same_name_cannot_supply_the_artist_section(make):
    query = CREDITS[0][0]
    donor = "목판화 〈긴 오후〉의 기증자는 문아현이다."
    author = "목판화 〈긴 오후〉의 작가는 문아현이다."
    text = f"# 계절전\n\n## 소장 경위\n\n{donor}\n\n## 작가\n\n{author}"
    service = make([("exhibit", "계절전", text)])
    result = await service.research_web(query, urls=[url("exhibit")])
    assert any(author in item["text"] for item in result["sections"])
    assert all(donor not in item["text"] for item in result["sections"] + result["unverified_excerpts"])
    assert not result["pages"][0]["intent_alignment"]["semantic_truth_verified"]
    exact_sections(result, service)


async def test_swapped_credits_do_not_get_archived_from_discovery(make):
    query, statement, _, _ = CREDITS[1]
    service = make([("book", query, "# 계절전\n\n" + statement)])
    held = await service.research_web(query)
    assert held["pages"][0]["intent_alignment"]["reason"] == "record_artist_mismatch"
    assert not held["sections"] and not held["unverified_excerpts"]
    assert not archive_count(service)


@pytest.mark.parametrize("query,statement,other,right", CREDITS)
def test_corrections_questions_and_mixed_sources_are_not_decisive(query, statement, other, right):
    assert work_conflict(query.replace(other, right), statement) is None
    assert work_conflict(query.replace(other, "누구"), statement) is None
    assert work_conflict(query.replace("인용", "비교해서 인용")
                         .replace("발췌", "비교해서 발췌"), statement) is None
    assert work_conflict(query.replace("인용", "반박한 문장을 인용")
                         .replace("발췌", "반박한 문장을 발췌"), statement) is None
    for extra in (" 이 표기는 정정했습니다.", " 작가 표기의 오기를 발견했습니다.", " 이 주장은 사실이 아닙니다.",
                  " " + statement.replace(right, other)):
        assert work_conflict(query, statement + extra) is None
    assert work_conflict(query, "# " + statement) is None


@pytest.mark.parametrize("claim,statement", [
    ("판화 《겨울》의 작가를 권예서로 명시한", "판화 〈겨울〉의 기증자는 권예서이며 작가는 정지안이다."),
    ("강바람이 그림책 『비』의 글쓴이라는", "그림책 『비』는 이겨울이 글을 쓰고 강바람이 그림을 그렸습니다."),
    ("『큰 양』의 글쓴이가 이정원임을 밝힌", "『큰 양』의 글쓴이는 이겨울입니다."),
    ("채가람이 「물가」의 그린이라는", "「물가」에서 채가람은 글을 썼으며 장여름은 삽화를 그렸다."),
    ("『물가』의 지은이가 이다온이라고 적힌", "『물가』는 이다온이 그림을 그리고, 남시우가 글을 썼다."),
    ("『나무』의 그린이가 한예원이라는", "그린이가 이도현인 『나무』는 겨울을 다룬 이야기다."),
    ("동화집 『유리』의 그린이가 박시윤이라는", "그린이가 이도현인 동화집 『유리』입니다."),
    ("양은별이 찍은 사진의 제목이 〈호수〉임을 밝힌", "박준아가 찍은 사진의 제목은 〈호수〉입니다."),
])
def test_different_sentence_orders_and_role_labels(claim, statement):
    query = f"자료에서 {claim} 한 문장을 인용해 줘."
    assert work_conflict(unicodedata.normalize("NFD", query),
                         unicodedata.normalize("NFD", statement)) == "record_artist_mismatch"


@pytest.mark.parametrize("claim,statement", [
    ("〈구름〉의 작가를 홍아라로 소개한", "〈구름〉의 기증자는 홍아라이다."),
    ("〈구름〉의 기증자를 홍아라로 명시한", "〈구름〉의 작가는 홍아라이고 기증자는 윤별이다."),
    ("사진 〈구름〉의 작가를 홍아라로 소개한", "목판화 〈구름〉의 작가는 오다은이다."),
    ("홍아라가 『구름』의 글쓴이라는", "『구름』은 한누리가 서문을 쓰고 홍아라가 그림을 그렸다."),
    ("홍아라가 『구름』의 그린이라는", "『구름』은 한누리가 표지 그림을 그리고 홍아라가 글을 썼다."),
    ("홍아라가 『구름』의 그린이라는", "『구름』은 한누리가 그림을 그리지 않았습니다."),
    ("홍아라가 『구름』의 그린이라는", "그린이가 한누리인 『구름』은 예시일 뿐이다."),
    ("홍아라가 『구름』의 그린이라는", "그린이가 한누리인 『구름』은 홍아라가 그림을 그린 책이다."),
    ("홍아라가 『구름』의 글쓴이라는", "『구름』은 한누리가 글을 쓰고 홍아라가 그림을 그릴 예정이다."),
    ("홍아라가 『구름』의 글쓴이라는", "글쓴이가 한누리인 『구름』은 홍아라가 쓴 책이다."),
    ("홍아라가 『구름』의 글쓴이라는", "홍아라가 쓴 작품 『구름』은 한누리가 글을 썼습니다."),
    ("홍아라가 『구름』의 글쓴이라는", "『구름』은 한누리가 글을 썼습니다. 사실과 다릅니다."),
    ("홍아라가 촬영한 사진의 제목이 〈구름〉임을 밝힌", "홍아라가 그린 그림의 제목은 〈새벽〉이다."),
    ("홍아라가 촬영한 장소가 〈구름〉임을 밝힌", "홍아라가 촬영한 사진의 제목은 〈새벽〉이다."),
    ("홍아라가 촬영한 사진의 제목이 〈구름〉임을 밝힌",
     "홍아라가 촬영한 사진의 제목은 〈새벽〉이다. 홍아라가 촬영한 사진의 제목은 〈밤〉이다."),
    ("홍아라와 김겨울이 촬영한 사진의 제목이 〈구름〉임을 밝힌", "김겨울이 촬영한 사진의 제목은 〈새벽〉이다."),
    ("〈구름〉의 작가를 홍아라로 밝히고 기증자도 소개한", "〈구름〉의 작가는 한누리이다."),
])
def test_a_different_role_or_an_ambiguous_assignment_is_not_a_conflict(claim, statement):
    assert work_conflict(f"{claim} 문장을 그대로 인용해 줘.", statement) is None


@pytest.mark.parametrize("request_tail", [
    "문장과 출간일을 인용해 줘.", "문장 및 발행 정보를 인용해 줘.", "문장을 비판한 대목을 발췌해 줘.",
    "주장을 검증한 부분을 인용해 줘.", "문장이 진짜인지 확인하고 인용해 줘.", "문장을 인용한 기사를 찾아 줘.",
])
def test_multi_part_requests_and_criticism_can_use_a_different_credit(request_tail):
    query = "『풀꽃』의 글쓴이를 남윤서로 소개한 " + request_tail
    assert work_conflict(query, "『풀꽃』은 장가람이 글을 썼습니다.") is None
