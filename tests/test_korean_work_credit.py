from hashlib import sha256

import pytest

from local_crawler._korean_work_credit import work_conflict
from local_crawler.network import FetchResult
from test_research_intent import exact_sections, make as make

ART = "한누리 작가의 〈파란 밤〉에 쓰인 안료 설명을 그대로 보여 줘."
BOOK = "김가을의 시집 『겨울의 창』에 담긴 마지막 시 제목을 밝힌 문장을 인용해 줘."
PAINT = "한누리 작가의 〈파란 밤〉에 쓰인 안료는 청금석 가루다."
POEMS = "김가을의 시집 『겨울의 창』에 담긴 마지막 시 제목은 「달무리」다."


@pytest.mark.parametrize("query,text,original,other,reason", [
    (ART, PAINT, "한누리", "유아름", "record_artist_mismatch"),
    (BOOK, POEMS, "겨울의 창", "겨울의 문", "record_title_mismatch"),
])
async def test_prose_credit_is_rechecked_on_cached_read(make, query, text, original, other, reason):
    service = make([])
    url = "https://gallery.example.test/essay"
    raw = (f"<html><title>자료 해설</title><main><h1>자료 해설</h1><p>{text}</p>"
           "<p>지난달 문을 연 자료실에서 작업 과정도 살펴볼 수 있다. "
           "가을에는 어린이들이 참여하는 별도 행사도 준비 중이다.</p></main></html>").encode()
    service.fetcher.routes[url] = FetchResult(url, raw, "text/html;charset=utf-8", 200, {}, len(raw), len(raw))
    held = await service.research_web(query.replace(original, other), urls=[url])
    assert held["pages"][0]["intent_alignment"]["reason"] == reason
    assert not held["sections"] and not held["unverified_excerpts"]
    assert reason in held["intent_diagnostics"]["caller_handoff"]["reasons"]
    matched = await service.research_web(query, urls=[url])
    assert matched["pages"][0]["cached"] and len(service.fetcher.calls) == 1
    assert matched["sections"][0]["raw_sha256"] == sha256(raw).hexdigest()
    exact_sections(matched, service)

@pytest.mark.parametrize("query,text", [
    (ART, PAINT),
    (ART, PAINT.replace("한누리", "박다온") + " 작가가 맞는지 조사 중이다."),
    (ART, "청금석 가루로 빛깔을 냈다."),
    (ART, "안료에 관한 글이다. " + PAINT.replace("한누리", "박다온")),
    (ART, PAINT.replace("한누리", "박다온") + " 한누리 작가도 참여했다."),
    (ART, PAINT.replace("한누리", "박다온") + " " + PAINT),
    (ART, PAINT.replace("한누리", "박다온") + " 이 작품의 귀속에는 논란이 있다."),
    (ART.replace("그대로", "비교해서 그대로"), PAINT.replace("한누리", "박다온")),
    (ART.replace("안료 설명", "작가 오표기 사례"), PAINT.replace("한누리", "박다온")),
    (ART.replace("그대로", ""), PAINT.replace("한누리", "박다온")),
    (ART, PAINT.replace("한누리", "작자미상")),
    (BOOK, POEMS.replace("겨울의 창", "겨울의창")),
    (BOOK, POEMS.replace("겨울의 창", "가을의 꿈") + " 후속편은 《겨울의 창》이다."),
    (BOOK, POEMS.replace("겨울의 창", "가을의 꿈") + " 후속편은 『봄』이다."),
    (BOOK, POEMS.replace("겨울의 창", "가을의 꿈").replace("시집", "소설집")),
    (BOOK, POEMS.replace("겨울의 창", "가을의 꿈").replace("김가을", "이봄빛")),
])
def test_no_conflict_without_an_unambiguous_pair(query, text):
    assert work_conflict(query, text) is None


def test_other_facts_do_not_override_explicit_credit():
    assert work_conflict(ART, PAINT.replace("한누리", "박다온") + " 가루는 고운 입자다.") == "record_artist_mismatch"
    assert work_conflict(BOOK, POEMS.replace("겨울의 창", "봄의 문")) == "record_title_mismatch"
