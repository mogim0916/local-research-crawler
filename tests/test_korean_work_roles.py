"""Offline checks for a directly quoted work, its creator and their role."""

import pytest

from local_crawler._korean_work_credit import work_conflict
from local_crawler.network import FetchResult
from test_research_intent import exact_sections, make as make

DRAW = "상설전 안내에서 나지우가 그린 〈축제〉는 무슨 색이야? 문장을 인용해 줘."
PRINT = "도록에 나온 백여름의 판화 《문》의 주제를 원문 그대로 보여 줘."
BOOK = "도서관 자료를 보고 『바람』에서 나지우가 삽화를 그린 장면을 발췌해 줘."
OTHER = "백여름의 수채화 〈축제〉는 연두색으로 빛난다."
OMITTED = "백여름의 판화 《문 너머》는 자유를 주제로 한다. 《문》은 도록에서 제외됐다."
ROLES = "『바람』에서 나지우는 글을 쓰고, 백여름은 아이들이 웃는 장면을 그렸다."


@pytest.mark.parametrize("query,paragraph,corrected,reason", [
    (DRAW, OTHER + " 나지우는 서문을 썼다.", DRAW.replace("나지우가", "백여름이"), "record_artist_mismatch"),
    (PRINT, OMITTED, PRINT.replace("《문》", "《문 너머》"), "record_title_mismatch"),
    (BOOK, ROLES, BOOK.replace("나지우가", "백여름이"), "record_artist_mismatch"),
])
async def test_article_quote_is_checked_against_the_work(make, query, paragraph, corrected, reason):
    service = make([])
    url = "https://arts.example.test/read"
    raw = ("<html><title>지역 문화 소식</title><main><h1>작품 안내</h1>"
           "<p>마을에서 개최된 기획전의 자료를 모았다. 자료실에서 음식물을 먹을 수 없습니다.</p>"
           f"<p>{paragraph}</p></main></html>").encode()
    service.fetcher.routes[url] = FetchResult(url, raw, "text/html;charset=utf-8", 200, {}, len(raw), len(raw))
    held = await service.research_web(query, urls=[url])
    assert held["pages"][0]["intent_alignment"]["reason"] == reason
    assert not held["sections"] and not held["unverified_excerpts"]
    matched = await service.research_web(corrected, urls=[url])
    assert matched["pages"][0]["cached"] and len(service.fetcher.calls) == 1
    assert paragraph in matched["sections"][0]["text"]
    exact_sections(matched, service)


@pytest.mark.parametrize("query,text,reason", [
    (DRAW, "작품 해설이다. 백여름이 그린 〈축제〉는 붉은색이다.", "record_artist_mismatch"),
    (DRAW, "자료는 별도로 제공하지 않는다.\n\n" + OTHER, "record_artist_mismatch"),
    (DRAW, OTHER + " 나지우는 전시 서문을 썼습니다.", "record_artist_mismatch"),
    (PRINT, OMITTED, "record_title_mismatch"),
    (PRINT, OMITTED.replace("도록에서 제외됐다", "작품 목록에서 제외되었습니다"), "record_title_mismatch"),
    (BOOK, ROLES, "record_artist_mismatch"),
    (BOOK, ROLES.replace("그렸다", "그렸습니다"), "record_artist_mismatch"),
    (BOOK, ROLES.replace("쓰고,", "썼고"), "record_artist_mismatch"),
    (BOOK, ROLES.replace("아이들이 웃는 장면", "나뭇가지에 매달리는 원숭이의 모습"), "record_artist_mismatch"),
    (BOOK, "『바람』에서 백여름은 가을 풍경을 그렸고 나지우는 글을 썼다.", "record_artist_mismatch"),
    ("『바람』에서 나지우가 글을 쓴 부분을 인용해 줘.",
     "『바람』에서 백여름은 글을 썼으며 나지우는 삽화를 그렸다.", "record_artist_mismatch"),
])
def test_explicit_credit_conflict(query, text, reason):
    assert work_conflict(query, text) == reason


@pytest.mark.parametrize("query,text", [
    (DRAW, OTHER.replace("백여름", "나지우")),
    (DRAW, OTHER.replace("백여름", "작자미상")),
    (DRAW, OTHER.replace("수채화 ", "")),
    (DRAW, OTHER.replace("축제", "정원")),
    (DRAW, OTHER + " 이 작품은 공동 작업이다."),
    (DRAW, OTHER + " 두 화가가 함께 그렸다."),
    (DRAW, OTHER + " 기록이 확실하지 않다."),
    (DRAW, OTHER + "\n\n출처 미확인."),
    (DRAW, OTHER + " 나 지 우 작가도 참여했다."),
    (DRAW, OTHER + "\n\n위 설명은 사실이 아니다."),
    (DRAW, OTHER + "\n\n작가 미상으로 기록했다."),
    (DRAW, OTHER + " 나지우는 밑그림을 그렸다."),
    (DRAW, "나지우와 " + OTHER),
    (DRAW.replace("나지우가", "문서연과 나지우가"), OTHER),
    ("나지우가 그린 〈인용〉에 관해 알려 줘.", OTHER.replace("축제", "인용")),
    (DRAW, OTHER + "\n\n작가 표기는 아직 미확인이다."),
    (DRAW, OTHER + " 나지우도 그림을 그렸다."),
    (DRAW, OTHER + "\n\n나지우가 그린 〈축제〉는 보랏빛이다."),
    (DRAW, "백여름이 그린 〈축제〉가 아니다."),
    (DRAW, "백여름이 그린 〈축제〉는 아니라고 정정했다."),
    (DRAW, "# " + OTHER + "\n\n전시 기간은 하루다."),
    (DRAW.replace("인용", "비교해서 인용"), OTHER),
    (DRAW.replace("인용해 줘", "인용하지 마세요"), OTHER),
    (DRAW.replace("문장을 인용해 줘.", ""), OTHER),
    (DRAW.replace("축제〉", "축제〉와 〈정원〉"), OTHER),
    (PRINT, OMITTED.replace("제외됐다", "제외되지 않았다")),
    (PRINT, OMITTED.replace("도록에서", "제외 목록에서")),
    (PRINT, OMITTED.replace("제외됐다", "가장 먼저 소개됐다")),
    (PRINT, OMITTED.replace("《문 너머》", "《문》")),
    (PRINT, OMITTED.replace("백여름", "나지우")),
    (PRINT, OMITTED.replace("제외됐다", "제외될 예정이다")),
    (PRINT, OMITTED.replace(". 《문》", ".\n\n《문》")),
    (PRINT, OMITTED + " 《문》도 같은 주제를 다룬다."),
    (PRINT, OMITTED + "\n\n백여름의 판화 《문》의 주제는 시간이다."),
    (BOOK, "『바람』에서 나지우는 글을 썼고 나지우는 그림을 그렸다."),
    (BOOK, ROLES.replace("나지우", "최한나")),
    (BOOK, ROLES.replace("백여름", "작자미상")),
    (BOOK, ROLES.replace("그렸다", "그리지 않았다")),
    (BOOK, ROLES.replace("아이들이 웃는 장면을", "김하늘이 삽화를")),
    (BOOK, ROLES.replace("쓰고,", "썼다.\n\n")),
    (BOOK, ROLES.replace("바람", "구름")),
    (BOOK, ROLES + " 그림 작가는 추정일 뿐이다."),
    (BOOK, "『바람』에서 나지우는 글을 썼다."),
    (BOOK, "『바람』에서 백여름은 글을 썼다."),
    (BOOK, "『바람』에서 나지우는 연을 날리는 장면을 그렸다."),
])
def test_do_not_assign_an_uncertain_or_unrelated_credit(query, text):
    assert work_conflict(query, text) is None
