"""Small reader-produced pairs. None of these fixtures needs a network or model."""

import unicodedata
from datetime import datetime, timezone
from time import perf_counter

import pytest

from local_crawler.page_changes import PageCopy, compare


def change(old, new, **options):
    return compare(PageCopy("https://example.org", old), PageCopy("https://example.org", new), **options)


@pytest.mark.parametrize(("old", "new"), [
    ("가격 12,300원", "가격 12,301원"),
    ("매진", "판매 중"),
    ("신청 마감 2026-11-01", "신청 마감 2026-11-02"),
    ("전화 02-1234-5678", "전화 02-1234-5679"),
    ("접수중", "마감"),
    ("応募受付中", "応募終了"),
    ("This is available.", "This is not available."),
    ("할인하지 않습니다", "할인합니다"),
    ("10일 전까지 환불 가능", "11일 전까지 환불 가능"),
    ("마감 12:03:11", "마감 12:03:12"),
    ("## Deadline\n09:30", "## Deadline\n10:30"),
    ("| A | 300 |\n| B | 400 |", "| A | 400 |\n| B | 300 |"),
    ("|商品|価格|\n|茶|1円|", "|商品|価格|\n|茶|2円|"),
    ("- A\n- A\n- B", "- A\n- B"),
    ("## 순위\n1. A\n2. B", "## 순위\n1. B\n2. A"),
    ("Ranking\n\nA\n\nB", "Ranking\n\nB\n\nA"),
    ("# Alice\nGold\n# Bob\nSilver", "# Alice\nSilver\n# Bob\nGold"),
    ("[link](/path?id=2&utm_medium=x)", "[link](/path?id=3&utm_medium=y)"),
    ("[link](/path#cost)", "[link](/path#terms)"),
    ("![새](a.png)", "![꽃](a.png)"),
    ("# 추천 기사\n- 가\n- 나", "# 추천 기사\n- 가\n- 다"),
    ("[광고] 신발\n가격 500원", "[광고] 가방\n가격 501원"),
    ("## 광고\n신발\n\n가격 500원", "## 광고\n가방\n\n가격 600원"),
    ("조회수 10 | 가격 430원", "조회수 20 | 가격 431원"),
    ("Views 5 $30", "Views 8 $31"),
    ("-25%", "-26%"),
])
def test_real_change(old, new):
    result = change(old, new, history=[PageCopy("", "가격 100원"), PageCopy("", "가격 200원")])
    assert result.status == "changed"
    assert result.text.startswith("--- previous\n+++ current\n@@")
    assert result.lines[0]["chunks"]


@pytest.mark.parametrize(("old", "new"), [
    ("“소식”  안내", '"소식" 안내'),
    ("a b\n c \td", "a b c d"),
    ("東京 한글 café", unicodedata.normalize("NFD", "東京 한글 café")),
    ("3분 전", "12분 전"),
    ("2 hours ago", "3 days ago"),
    ("投稿 3分前", "投稿 4時間前"),
    ("조회 3,121회 · 댓글 30개 · 좋아요 8", "조회 3,125회 · 댓글 32개 · 좋아요 9"),
    ("123 views | 12 likes | 3 comments", "124 views | 20 likes | 4 comments"),
    ("방문자 305명", "방문자 310명"),
    ("閲覧数：40回", "閲覧数：42回"),
    ("[누르기](/a?utm_source=share&id=3&token=abc)", "[누르기](/a?id=3&token=xyz)"),
    ("https://news.test/post?fbclid=x", "https://news.test/post?fbclid=y"),
    ("![본문](https://a/img-900x600.jpg?key=344)", "![본문](https://b/cache/img.webp?key=400)"),
    ("첫 번째 단락.\n\n두 번째 단락.", "두 번째 단락.\n\n첫 번째 단락."),
])
def test_discounted_edits_leave_evidence(old, new):
    result = change(old, new)
    assert result.status == "same", result
    assert not result.text and not result.lines and result.ignored
    assert all(note.reason and (note.previous or note.current) for note in result.ignored)


@pytest.mark.parametrize(("old", "new"), [
    ("12:30:02", "12:31:25"),
    ("Current time: 12:30 PM", "Current time: 12:31 PM"),
    ("## 추천 글\n- 가\n- 나", "## 추천 글\n- 나\n- 가"),
    ("Related articles\n1. One\n2. Two", "Related articles\n1. Two\n2. One"),
    ("[광고] 여름 행사", "[광고] 가을 행사"),
    ("## Sponsored\nShoes", "## Sponsored\nPants"),
    ("Rotating teaser: Cats", "Rotating teaser: Dogs"),
])
def test_repeat_confirms_rotation_not_caption(old, new):
    assert change(old, new).status == "changed"
    result = change(old, new, again=PageCopy("https://example.org", old))
    assert result.status == "same" and result.ignored and not result.text
    assert all(n.reason and (n.previous or n.current) for n in result.ignored)


def test_sparse_edits_with_movement_and_noise():
    a = "A paragraph.\n\nB paragraph.\n\n가격 1원\n조회수 105\n\n" + "before\n" * 30 + "다음 1"
    b = "B paragraph.\n\nA paragraph.\n\n가격 2원\n조회수 203\n\n" + "before\n" * 30 + "다음 2"
    result = change(a, b)
    assert result.status == "changed"
    assert "105" not in result.text and "203" not in result.text
    assert "-A paragraph." not in result.text and "-B paragraph." not in result.text
    assert len(result.lines[0]["chunks"]) == 2
    assert result.lines[0]["additions"] == result.lines[0]["deletions"] == 2
    assert {n.reason for n in result.ignored} == {"moved", "counter"}


def test_status_and_title():
    page = PageCopy("", "a", "A")
    gone = PageCopy("", "", state="gone")
    assert compare(None, page).status == "new"
    assert compare(page, gone).status == "removed"
    assert compare(gone, gone).status == "same"
    assert compare(gone, page).status == "new"
    assert compare(page, PageCopy("", "a", "B")).status == "changed"
    with pytest.raises(ValueError):
        compare(page, PageCopy("", "", state="error"))


def test_json_matches_named_rows_before_comparing_nested_fields():
    old = {"items": [{"name": "a", "가격": 3}, {"name": "b", "가격": 4}], "x/~": 1, "ok": True}
    new = {"items": [{"name": "b", "가격": 5}, {"name": "a", "가격": 3}], "x/~": 0, "ok": 1}
    result = compare(PageCopy("", "", data=old), PageCopy("", "", data=new))
    assert result.status == "changed"
    assert set(result.fields) == {"/items/0/가격", "/x~1~0", "/ok"}
    assert result.fields["/items/0/가격"] == {"previous": 4, "current": 5}
    old["items"].reverse()
    assert compare(PageCopy("", "", data=old), PageCopy("", "", data=old)).status == "same"
    same = dict(old, items=old["items"][::-1])
    assert compare(PageCopy("", "", data=old), PageCopy("", "", data=same)).status == "same"


def test_oversized_and_malformed():
    prefix = "a" * (4 * 1024 * 1024)
    assert change(prefix, prefix + "b").status == "changed"
    assert change("[x](" * 5000, "[x](" * 5000 + "9").status == "changed"
    data = []
    data.append(data)
    with pytest.raises(ValueError):
        compare(PageCopy("", "a"), PageCopy("", "a", data=data))


def test_calendar_header_requires_read_date():
    a = PageCopy("", "# 2026-01-01", taken_at=1767225600)
    b = PageCopy("", "# 2026-01-02", taken_at=1767312000)
    result = compare(a, b)
    assert result.status == "same" and result.ignored[0].reason == "clock"
    assert change("# 2026-01-01", "# 2026-01-02").status == "changed"
    assert compare(a, PageCopy("", "# 2026-02-02", taken_at=b.taken_at)).status == "changed"


def test_long_line_and_tiny_lines_keep_visible_edit():
    for prefix in ("abc" * 350000, "a\n" * 520000):
        result = change(prefix + "끝 7", prefix + "끝 8")
        assert "끝 8" in result.text and len(result.text) < 130000


def test_megabyte():
    text = ("family name | amount | 3,450 | 2026-02-15\n" * 26000)[:1048570]
    start = perf_counter()
    result = change(text + "234567", text + "234568")
    elapsed = perf_counter() - start
    print(f"1 MiB pair {elapsed:.3f}s")
    assert result.status == "changed" and "234568" in result.text
    assert elapsed < 2


@pytest.mark.parametrize(("old", "new"), [
    ("## 광고\n\n정가 20,000원", "## 광고\n\n정가 22,000원"),
    ("**広告**\n\n[応募締切 4月10日](/entry)", "**広告**\n\n[応募締切 4月12日](/entry)"),
    ("## Sponsored\n\n[Terms](/v1)", "## Sponsored\n\n[Terms](/v2)"),
    ("## 광고\n홍보\n접수 마감 5일", "## 광고\n홍보\n접수 마감 6일"),
    ("## 광고\n\n[공고](/x)\n\n마감 1일", "## 광고\n\n[공고](/y)\n\n마감 2일"),
    ("접수 마감 오늘 2026-04-01", "접수 마감 오늘 2026-04-02"),
    ("응모 조건은 행사 3일 전 신청", "응모 조건은 행사 5일 전 신청"),
    ("申込期限は開催の 3日前 です", "申込期限は開催の 5日前 です"),
    ("Must have applied 2 hours ago.", "Must have applied 4 hours ago."),
    ("# 배정\n\n철수\n\n10원\n\n영희\n\n20원", "# 배정\n\n철수\n\n20원\n\n영희\n\n10원"),
    ("# 반\n\n철수\n\n합격\n\n영희\n\n대기", "# 반\n\n철수\n\n대기\n\n영희\n\n합격"),
    ("## East\n\nEntry starts today.\n\n## West\n\nEntry starts tomorrow.",
     "## East\n\nEntry starts tomorrow.\n\n## West\n\nEntry starts today."),
    ("## Recommended stories\n- [a](/aa)\n- [b](/bb)", "## Recommended stories\n- [b](/bb)\n- [a](/ab)"),
    ("# おすすめ記事\n\n- 桃\n- 梨", "# おすすめ記事\n\n- 梨\n- 栗"),
    ("## 순위\n\n서울\n\n부산", "## 순위\n\n부산\n\n서울"),
])
def test_meaningful_context_survives_filters(old, new):
    assert change(old, new).status == "changed"


@pytest.mark.parametrize("heading", ["## Recommended stories", "**おすすめ記事**", "## 추천 기사"])
def test_recommendation_order_only(heading):
    intro = heading + "\n\n"
    a, b = "- [A](/one)", "- [B](/two)"
    old, new = intro + a + "\n" + b, intro + b + "\n" + a
    assert change(old, new).status == "changed"
    delta = change(old, new, again=PageCopy("https://example.org", old))
    assert delta.status == "same" and delta.ignored
    assert change(intro + a + "\n" + b, intro + b + "\n" + a + "\n- C").status == "changed"


def test_duplicate_counter_does_not_leak_into_edit():
    a = "Views 2\nViews 2\n\n접수 마감 오늘 2026-04-01"
    b = a.replace("Views 2\n\n", "Views 3\n\n")
    assert change(a, b).status == "same"
    delta = change(a, b.replace("04-01", "04-02"))
    assert delta.status == "changed" and "04-02" in delta.text
    assert "Views 3" not in delta.text and "counter" in {i.reason for i in delta.ignored}


def test_prose_moves_near_independent_rankings():
    head = "## Ranking\n\n1. Seoul\n2. Tokyo\n\n## 설명\n\n"
    a, b = "이것은 첫 문단입니다.", "こちらは次の段落です。"
    body = "\n\n중간 문장은 바뀌지 않습니다.\n\n"
    old, new = head + a + body + b, head + b + body + a
    result = change(old, new)
    assert result.status == "same" and "moved" in {item.reason for item in result.ignored}
    assert change(old, new.replace("Seoul", "Busan")).status == "changed"


@pytest.mark.parametrize(("title", "x", "y"), [
    ("## 신청 마감", "오늘 2026-05-01", "오늘 2026-05-02"),
    ("## Deadline", "Today 2026-05-01", "Today 2026-05-02"),
    ("## 応募期限", "3日前", "5日前"),
])
def test_time_in_named_conditions(title, x, y):
    assert change(title + "\n\n" + x, title + "\n\n" + y).status == "changed"


def test_relative_metadata_and_a_real_change_on_one_line():
    delta = change("상태 접수중 · 게시 3분 전 | 조회수 25", "상태 마감 · 게시 4분 전 | 조회수 29")
    assert delta.status == "changed" and "마감" in delta.text
    assert "3분 전" not in delta.text and "29" not in delta.text
    assert {note.reason for note in delta.ignored} == {"relative_time", "counter"}


def test_repeated_counter_keeps_evidence_after_many_rows():
    prefix = "Views 2\n" * 300
    delta = change(prefix + "Views 2", prefix + "Views 7")
    assert delta.status == "same"
    assert any(n.reason == "counter" and "7" in n.current for n in delta.ignored)


@pytest.mark.parametrize(("heading", "first", "second"), [
    ("## 추천 기사", "- [첫 기사](/a)\n  작성자 김", "- [다음 기사](/b)\n  작성자 이"),
    ("**おすすめ記事**", "[海](/sea)", "[山](/hill)"),
    ("## Recommended stories", "* Story A", "* Story B"),
])
def test_loose_recommendation_list(heading, first, second):
    a = f"{heading}\n\n{first}\n\n{second}\n\n## Next\n\nunchanged"
    b = f"{heading}\n\n{second}\n\n{first}\n\n## Next\n\nunchanged"
    assert change(a, b).status == "changed"
    delta = change(a, b, again=PageCopy("https://example.org", a))
    assert delta.status == "same" and delta.ignored


def test_recommendation_order_cannot_detach_sources():
    title = "## Recommended stories\n"
    old = title + "- [First](/one)\n  Source A\n- [Second](/two)\n  Source B"
    switched = title + "- [First](/one)\n  Source B\n- [Second](/two)\n  Source A"
    reordered = title + "- [Second](/two)\n  Source B\n- [First](/one)\n  Source A"
    assert change(old, switched).status == "changed"
    assert change(old, reordered).status == "changed"
    assert change(old, reordered, again=PageCopy("https://example.org", old)).status == "same"


@pytest.mark.parametrize("slot", ["**Featured today**", "**本日の特集**", "**오늘의 추천**", "**광고**"])
def test_promoted_link_rotation_with_independent_labels(slot):
    # The same two captions alternate, with different destinations. A call to action
    # can be a slogan. Real amounts, conditions and changes to the same link still matter.
    def card(title, link):
        return PageCopy("https://club.example/", f"# 안내\n\n{slot}\n\n[{title}](/{link})\n\n모임 안내입니다.")

    old, new = card("숲 체험 참가 신청", "spring"), card("공방을 둘러보세요", "autumn")
    history = [card("공방을 둘러보세요", "winter"), card("숲 체험 참가 신청", "summer")]
    assert compare(old, new, history=history).status == "changed"
    result = compare(old, new, history=history, again=old)
    assert result.status == "same" and result.ignored[0].reason == "volatile"
    assert compare(old, new).status == "changed"  # Without history keep possible registration changes.
    assert compare(old, card("숲 체험 참가 신청", "destination")).status == "changed"
    for title in ("숲 체험 신청 마감", "가격 3만원", "Registration closes 10/13", "応募締切 6月15日"):
        edit = card(title, "fall")
        assert compare(old, edit, history=[edit, old]).status == "changed"


@pytest.mark.parametrize("caption", ["**Entries closed**", "**접수중**", "# 夏のキャンプ受付"])
def test_clock_beside_status_is_still_a_clock(caption):
    def page(minute):
        return f"{caption}\n\n안내서입니다.\n\n현재 시각 11:{minute}\n\n{minute}분 전\n\n오늘 날짜 2026-07-{minute}"
    old = PageCopy("", page(15), taken_at=1784073600)
    now = PageCopy("", page(16), taken_at=1784160000)
    again = PageCopy("", page(16).replace("11:16", "11:17"))
    assert compare(old, now, again=again).status == "same"
    changed = PageCopy("", page(16).replace(caption, "**대기**"), taken_at=now.taken_at)
    assert compare(old, changed, again=PageCopy("", again.markdown.replace(caption, "**대기**"))).status == "changed"


def test_prose_around_a_complete_list_can_move_across_sections():
    first, second = "밤에는 기온이 떨어집니다.", "내일은 맑은 하늘을 볼 수 있습니다."
    for heading in ("# 주간 소식", "# 이번 주 순위"):
        def report(a, b):
            return (f"{heading}\n\n{a}\n\n이 자료는 매주 발간합니다.\n\n### 순위\n\n"
                    "1. 사과\n2. 토마토\n\n다음 주에 다시 뵙겠습니다.\n\n" + b)

        old, new = report(first, second), report(second, first)
        assert change(old, new).status == "same"
        assert change(old, new.replace("1. 사과", "1. 배")).status == "changed"
    assert change("지난달 순위 요약\n\n" + first + "\n\n" + second,
                  "지난달 순위 요약\n\n" + second + "\n\n" + first).status == "same"


def test_prose_movement_must_not_hide_swaps():
    def compare_roles(a, b):
        return change(f"# East\n\n{a}\n\n# West\n\n{b}", f"# East\n\n{b}\n\n# West\n\n{a}")

    assert compare_roles("The service has started.", "Service is unavailable.").status == "changed"
    assert compare_roles("등록금은 100원입니다.", "등록금은 120원입니다.").status == "changed"
    assert change("## Ranking\n\nA long title!\n\nAnother long title!",
                  "## Ranking\n\nAnother long title!\n\nA long title!").status == "changed"


def test_recommendations_following_an_article_are_outside_the_main_list():
    def make(intro, outro):
        return (f"# 오늘의 소식\n\n{intro}\n\n준비물은 아래와 같습니다.\n\n"
                "## 준비물\n\n- 연필\n- 공책\n\n모임 장소는 실내입니다.\n\n" + outro +
                "\n\n### 추천 기사\n\n- [뉴스](/news)\n- [소식](/current)")
    a, b = "오늘은 화창합니다.", "우리 동네에 오신 것을 환영합니다."
    delta = change(make(a, b), make(b, a))
    assert delta.status == "same" and "moved" in {item.reason for item in delta.ignored}


@pytest.mark.parametrize("between", ["", "[자세히](/details)\n\n"])
def test_paragraphs_behind_a_list_change_places(between):
    # The paragraph right behind the link and the one behind that paragraph are told apart by what stands before them.
    first, second = "소나무 — 공방에서 전해 온 소식입니다.", "쪽빛 — 기록을 읽을 묶음을 고르세요."
    head = "# 안내\n\n## 자료\n\n- [가](/a)\n- [나](/b)\n- [다](/c)\n- [라](/d)\n\n묶음을 고르세요.\n\n" + between
    result = change(f"{head}{first}\n\n{second}", f"{head}{second}\n\n{first}")
    assert result.status == "same" and {item.reason for item in result.ignored} == {"moved"}
    assert change(f"{head}{first}\n\n{second}", f"{head}{second}\n\n{first.replace('소식', '공지')}").status == "changed"


def test_list_elsewhere_never_detaches_values_from_their_headings():
    def report(a, b):
        return f"## East\n\n{a}\n\n## Notes\n\n- A\n- B\n\n## West\n\n{b}"
    old = report("The meeting is open.", "Meeting cancelled.")
    new = report("Meeting cancelled.", "The meeting is open.")
    assert change(old, new).status == "changed"


def test_intervening_list_preserves_meaningful_ranking_order():
    def report(a, b):
        return f"# News\n\n- Summary\n- Results\n\n## Today's ranking\n\n{a}\n\n{b}"
    old = report("A good day.", "The second story.")
    new = report("The second story.", "A good day.")
    assert change(old, new).status == "changed"


def repeat(old, now, extra):
    return change(old, now, again=PageCopy("https://example.org", extra))


@pytest.mark.parametrize("before,after", [
    ("누적 조회 수 2,431회", "누적 조회 수 2,460회"),
    ("Total number of comments: 12", "Total number of comments: 45"),
    ("120 件のコメント", "125 件のコメント"),
    ("阅读量：2431", "阅读量：2460"),
    ("Anzahl der Aufrufe: 40", "Anzahl der Aufrufe: 45"),
    ("1 234 vues", "1 238 vues"),
    ("Número de visitas: 234", "Número de visitas: 238"),
])
def test_attention_nouns(before, after):
    result = change(before, after)
    assert result.status == "same" and result.ignored[0].reason == "counter"
    assert change(before + " · 재고 24", after + " · 재고 23").status == "changed"


@pytest.mark.parametrize("before, after", [
    ("| **작성일** 2004-12-07 | **조회수** 39639 |", "| **작성일** 2004-12-07 | **조회수** 39641 |"),
    ("**Views:** 87,331,685", "**Views:** 87,331,732"),
    ("Sammanlagt **4 232** gäster online.", "Sammanlagt **5 138** gäster online."),
    ("コメント（4,368）", "コメント（4,397）"), ("閲覧数【12】", "閲覧数【15】"),
    ("Jetzt 35 Gäste online", "Jetzt 41 Gäste online"),
    ("1 comment on the lamps", "2 comments on the lamps"), ("1 Kommentar", "2 Kommentare"), ("1 reply | 재고 3", "2 replies | 재고 3"), ("12 views the last week", "15 views the last week"),
    ("1.2K views", "1.3K views"), ("2.100 Aufrufe", "2.104 Aufrufe"),
    ("2,894 comments:", "2,923 comments:"), ("**1 comment:**", "**2 comments:**"), ("### 3 commentaires :", "### 4 commentaires :"),
    ("- (62)", "- (63)"), ("오늘 3 전체 14,074", "오늘 5 전체 14,077"), ("TODAY 12 | TOTAL 4567", "TODAY 15 | TOTAL 4570"),
    ("| 제목 | **조회수** |\n| --- | --- |\n| 안내 | **12** |", "| 제목 | **조회수** |\n| --- | --- |\n| 안내 | **15** |"),
])
def test_counters_in_the_notations_of_real_pages(before, after):
    result = change(before, after)
    assert result.status == "same" and {item.reason for item in result.ignored} == {"counter"}


@pytest.mark.parametrize("before, after", [
    ("오늘 1,380.5 전체 1,379.2", "오늘 1,381.5 전체 1,379.2"),       # a rate, no visitors
    ("오늘 3,000원 누적 9,000원", "오늘 4,000원 누적 9,000원"),
    ("**Price:** 87,331", "**Price:** 87,332"), ("정원（30）", "정원（25）"),
    ("[문서](/files?ref=v2.1)", "[문서](/files?ref=v2.2)"), ("[문서](/files?ref=main)", "[문서](/files?ref=release)"),
    ("[상세](/view?ref=1201)", "[상세](/view?ref=1202)"),
    ("#### 2.1 Install the SDK", "#### 2.2 Install the SDK"), ("## 3.1 Vistas", "## 3.2 Vistas"),       # a chapter, a step
    ("3 View your results", "4 View your results"), ("**2** Read the notes", "**3** Read the notes"),
    ("2 reviews: 4.5 of 5", "2 reviews: 3.5 of 5"), ("12 votes: Kim", "12 votes: Lee"),
])
def test_what_only_looks_like_a_counter_or_a_referrer(before, after):
    assert change(before, after).status == "changed"


@pytest.mark.parametrize("before, after, reason", [
    ("[자세히](/a?id=7&ref=d18cabc)", "[자세히](/a?id=7&ref=d18cbbc)", "tracking"),
    ("[Read on](/a?id=7&ref=footer)", "[Read on](/a?id=7&ref=home_top)", "tracking"),
    ("[소개](https://example.org/about)", "[소개](https://example.org/about/)", "tracking"),
    ("- [2027년 단원 모집 NEW](/n/12)", "- [2027년 단원 모집](/n/12)", "badge"),
])
def test_links_that_lead_to_the_same_place(before, after, reason):
    result = change(before, after)
    assert result.status == "same" and {item.reason for item in result.ignored} == {reason}


def test_an_encrypted_address_is_new_with_every_reading():
    def page(code, name="Full Text"):
        return f"Decisions of the court.\n\n[{name}](https://files.example.org/get.do?path={code})"

    old, new, again = (page(code) for code in (
        "5VbTJIEcN06jHp/8ScG1dJu8bgBJoMz7/B1cw76sDOQGvM0fwE1RsuR+Bjx0wy6==",
        "Jz0ZcOcQTfXbjh7EtJsfotokmRHZFEjZRl5FMnB5RZDchV8YCq/cuJNiTORozl==",
        "qJoqH/9jbHjM5rksRQ1AjGt3iKHpHLthL6ZbSQTFoXSMpnfXjZxc69OdlpCxFI=="))
    assert repeat(old, new, again).status == "same"
    assert repeat(old, new.replace("Full Text", "Summary"), again.replace("Full Text", "Summary")).status == "changed"
    assert repeat(old, new, new).status == "changed"


@pytest.mark.parametrize("before,after", [
    ("방금", "한 시간 전"), ("an hour ago", "2 days ago"), ("たった今", "3か月前"),
    ("刚刚", "2小时前"), ("vor einer Stunde", "vor 3 Tagen"), ("il y a une heure", "il y a 2 jours"),
    ("hace un mes", "hace 3 años"),
])
def test_relative_times(before, after):
    result = change(before, after)
    assert result.status == "same" and result.ignored[0].reason == "relative_time"


@pytest.mark.parametrize("label", ["재고", "기한", "잔여 좌석", "stock", "시청료", "points", "剩余", "価格", "guests", "sessions",
                                   "users", "shares"])
def test_quantity_needs_attention_noun(label):
    assert change(label + " 2,431", label + " 2,460").status == "changed"
    assert change("2,431 " + label, "2,460 " + label).status == "changed"


@pytest.mark.parametrize("before, after, status", [
    ("The clip reached 3 million views within a single day of its release.",
     "The clip reached 5 million views within a single day of its release.", "changed"),
    ("이 영상은 공개한 지 하루 만에 누적 조회수 300만을 넘어섰다고 제작사가 밝혔습니다.",
     "이 영상은 공개한 지 하루 만에 누적 조회수 500만을 넘어섰다고 제작사가 밝혔습니다.", "changed"),
    ("This video has 1,204 views.", "This video has 1,260 views.", "same"),
    ("A short walk along the river, with photos of birds. 1,204 views", "A short walk along the river, with photos of birds. 1,260 views", "same"),
    ("강을 따라 걸으며 만난 새들의 사진을 모았습니다. | 조회 1,204", "강을 따라 걸으며 만난 새들의 사진을 모았습니다. | 조회 1,260", "same"),
])
def test_a_figure_reported_in_a_sentence_is_no_counter(before, after, status):
    assert change(before, after).status == status


def test_an_identifier_of_the_visit_in_every_link_is_no_news():
    def page(path_id, value, first="172"):
        return "\n\n".join([
            f"[자세히](https://a.test/guide/main.do;jsessionid={path_id}.node10 \"안내\")",
            f"- [공고 제35호](https://a.test/notice/view.do;jsessionid={path_id}.node10?idx=389)",
            f"메일: [주소 보기](/cdn-cgi/l/email-protection#{value}2a4b6c1d9e8f7a3b)",
            *(f"[주문](https://a.test/order/{k}?uniqueEventId={value})" for k in (first, "180", "181"))])

    old = page("ElltIDekjtHhnT6fsGSsq5pL", "1753807f2a9c4e1b")
    assert change(old, page("gVESo4pE9wM+eJXDopCeIDno", "344b8021c7d95ea6")).status == "same"
    assert change(old, page("gVESo4pE9wM+eJXDopCeIDno", "344b8021c7d95ea6", "173")).status == "changed"


def test_a_random_identifier_of_one_target_counts():
    old = "[신청서](https://files.test/open?id=1aB9xK2mQ7vT4zR8wL5n) [안내](https://files.test/help)"
    assert change(old, old.replace("1aB9xK2mQ7vT4zR8wL5n", "9zY8wV7uT6sR5qP4oN3m")).status == "changed"


@pytest.mark.parametrize("line", ["26.12.{d} 04:{m} Updated", "Updated: Dec {d}, 2026, 4:{m} p.m.", "Stand: {d}.12.2026, 16:{m} Uhr",
                                  "2026年12月{d}日 {m}:15 更新", "12월 {d}일 오후 4:{m} 기준", "Sunday, December {d}"])
def test_the_day_of_the_reading_in_any_notation(line):
    today = datetime(2026, 12, 27, 4, tzinfo=timezone.utc).timestamp()

    def status(before=today - 86400, lead=""):
        old, new = (PageCopy("https://example.org", f"본문입니다.\n\n{lead}{line.format(d=d, m=m)}", taken_at=at)
                    for d, m, at in ((26, 11, before), (27, 14, today)))
        return compare(old, new).status

    assert status() == "same"
    assert status(before=today - 9 * 86400) == "changed"
    assert status(lead="마감: ") == "changed"


def test_calendar_requires_same_day_offset_and_same_surroundings():
    def check(left, right):
        return compare(PageCopy("", left, taken_at=1767225600), PageCopy("", right, taken_at=1767312000))

    a, b = "기록 2026년 1월 2일 01:04", "기록 2026년 1월 3일 06:00"
    assert check(a, b).status == "same"
    assert check(a, b.replace("3일", "2일")).status == "changed"
    assert check(a, b.replace("기록", "발표")).status == "changed"
    assert check("마감 " + a, "마감 " + b).status == "changed"
    assert check("## Deadline\n" + a, "## Deadline\n" + b).status == "changed"
    assert check("제출 2026-01-01", "제출 2026-02-31").status == "changed"


def test_repeat_localizes_one_part_and_one_run():
    a = "재고 32 | 방문 103X\n고정\n봄 꽃\n여름 해\n끝"
    b = "재고 32 | 방문 140X\n고정\n겨울 눈\n끝"
    c = "재고 32 | 방문 159X\n고정\n바다\n산\n들\n끝"
    result = repeat(a, b, c)
    assert result.status == "same" and not result.unstable
    assert {"volatile"} == {x.reason for x in result.ignored}
    assert any("103X" in x.previous and "140X" in x.current for x in result.ignored)
    mixed = repeat(a.replace("32", "25"), b, c)
    assert mixed.status == "changed" and "재고 32" in mixed.text and "103X" not in mixed.text


def test_repeat_preserves_fixed_words_and_changed_entry_in_a_shuffle():
    assert repeat("예약 가능 | 142", "예약 불가 | 156", "예약 불가 | 195").status == "changed"
    a, b, c = "- 하나\n- 둘\n- 셋", "- 둘\n- 셋\n- 하나", "- 셋\n- 하나\n- 둘"
    assert repeat(a, b, c).status == "same"
    assert repeat(a, b + "\n- 넷", c + "\n- 넷").status == "changed"


@pytest.mark.parametrize("label", ["€{}", "{}원", "{}%", "{} km", "{}점", "{}:2", "USD {}", "{} kg", "가격 {}", "Score: {}"])
def test_ticking_amounts(label):
    assert repeat(*(label.format(x) for x in (1, 2, 3))).status == "changed"


def test_unstable_and_structured_fields_are_independent():
    old, now, other = (PageCopy("", line, data={"n": n}) for n, line in enumerate(
        ["안개\n아침\n흐림", "눈\n오후\n맑음", "비\n밤\n추움"]))
    result = compare(old, now, again=other)
    assert result.unstable and not result.text and result.status == "changed"
    assert result.fields == {"/n": {"previous": 0, "current": 1}}


@pytest.mark.parametrize("bad", [
    PageCopy("", "로그인이 필요합니다."), PageCopy("", "", state="gone"), PageCopy("", "다름", state="error"),
    PageCopy("https://other.example", "다름"), PageCopy("", "a" * (4 * 1024 * 1024 + 1)),
])
def test_bad_repeat_cannot_hide_change(bad):
    assert compare(PageCopy("", "전"), PageCopy("", "후"), again=bad).status == "changed"


def test_counter_in_a_table_column_cannot_hide_changes_to_other_columns():
    def board(views, left):
        return f"| 강좌 | 조회수 | 잔여 |\n| --- | --- | --- |\n| 재즈 | {views} | {left} |"

    delta = change(board(207, 5), board(209, 5))
    assert delta.status == "same" and delta.ignored[0].reason == "counter"
    assert change(board(207, 5), board(209, 4)).status == "changed"
    assert change(board(207, 5) + "\n\n| A | 42 | 9 |", board(209, 5) + "\n\n| A | 43 | 9 |").status == "changed"


@pytest.mark.parametrize("before,after", [
    ("[약관](/a) [부록](/b)", "[약관](/z) [부록](/b)"),
    ("[보고서](/a.zip)", "[분석](/a.zip)"),
    ("[데이터](/report%2ecsv?download=1)", "[상품](/b)"),
    ("By [Mary](/author)", "By [Sara](/writer)"),
    ("[표지](/a)\n[표지](/a)", "[표지](/a)\n[표지](/new)"),
])
def test_content_beside_free_standing_links(before, after):
    article = "오늘의 행사를 소개합니다.\n\n첫 공연은 네 시에 시작합니다.\n\n"
    assert change(article + before, article + after).status == "changed"


def test_repeating_token_in_link_does_not_hide_stable_destination_change():
    def sample(path, key):
        return f"문의 [담당자](/contact/{path}#{key})"

    a, b, c = (sample(1, token) for token in ("ff41a332ae514", "3a333cb998310", "3398efaf32aa2"))
    assert repeat(a, b, c).status == "same"
    assert repeat(a.replace("/1#", "/2#"), b, c).status == "changed"


def test_catalog_descriptions_do_not_turn_products_into_side_links():
    rows = [f"[제품 {i}](/{i})\n제품마다 서로 다른 쓰임이 있습니다." for i in range(14)]
    page = "\n".join(rows)
    assert change(page, page.replace("[제품 1]", "[상품 1]")).status == "changed"
    assert change(page, page.replace(rows[0], "")).status == "changed"


def test_repeated_run_cannot_erase_an_amount_or_a_neighboring_deletion():
    assert repeat("시작", "₩200\n부산", "₩201\n서울").status == "changed"
    assert repeat("안내\n기존 조건\n여름\n끝", "안내\n가을\n끝", "안내\n겨울\n끝").status == "changed"


def test_shuffling_cards_keeps_their_details_attached():
    a, b, c = "### [별](/a)\n#### 해금", "### [달](/b)\n#### 해금", "### [눈](/c)\n#### 가야금"
    old, new, again = ("\n".join(order) for order in ((a, b, c), (b, c, a), (c, a, b)))
    result = repeat(old, new, again)
    assert result.status == "same" and result.ignored[0].reason == "order"
    assert repeat(old.replace("가야금", "대금"), new, again).status == "changed"
    assert repeat(old + "\n### [봄](/d)\n#### 해금", new, again).status == "changed"


TEXT = "이 페이지에서는 사업 관련 문서를 안내합니다.\n\n문의는 담당 부서로 해 주시기 바랍니다."


def entries(base, *numbers, state=""):
    return "\n".join(f"- [{'첫둘셋넷'[n % 10 - 1]}째 문서]({base}{n}){state}" for n in numbers)


@pytest.mark.parametrize("url, before, after", [
    ("/notice/list", entries("/d/", 1001, 1002), entries("/d/", 1003, 1001, 1002)),
    ("/notice/list", entries("/d/", 1001, 1002), entries("/d/", 1001, 1002, 1003)),
    ("/notice/list", entries("/d/", 1001, 1002), entries("/d/", 1003, 1002)),
    ("/notice/list", "## 자료실\n\n" + entries("/d/", 1001), "## 자료실\n\n" + entries("/d/", 1002, 1001)),
    ("/notice/view/2231", entries("/down?file=", 1001), entries("/down?file=", 1002, 1001)),
    ("/notice/2231", entries("/files/", 1001), entries("/files/", 1002, 1001)),
    ("/category/5", entries("/post/", 1001), entries("/post/", 1002, 1001)),
    ("/board.php?table=notice", entries("/board.php?table=notice&id=", 1001), entries("/board.php?table=notice&id=", 1002, 1001)),
    ("/event/1000", entries("/event/", 1001, state=" 접수중"), entries("/event/", 1001, state=" 마감")),
    ("/event/1000", entries("/event/", 1001) + " 3만원", entries("/event/", 1002) + " 5만원"),
    ("/wiki/List_of_things", "- [Foo](/wiki/Foo)", "- [Bar](/wiki/Bar)\n- [Foo](/wiki/Foo)"),
    ("/news/2231", "자세한 내용은 [공고](/news/1001)를 확인하세요.", "자세한 내용은 [공고](/news/1009)를 확인하세요."),
    ("/news/2231", "[접수중](/topic/a) [다른 글](/news/7)", "[마감](/topic/a) [다른 글](/news/8)"),
    ("/news", "- [Crew wins the first race](/news/crew-wins-the-first-race)", "- [Harbour opens on Friday](/news/harbour-opens-on-friday-night)"),
    ("/news/a-lamp-for-every-dock", "- [자료](/files/list-of-all-lamps-2026.pdf)", "- [자료](/files/list-of-all-lamps-2027.pdf)"),
    ("/news/a-lamp-for-every-dock", "- [Terms](/terms)", "- [Rules](/rules)"),
    ("", "[공지](/a)", "[공지](/b)"),
    # What the page says of itself, and sentences of its own that name another entry.
    ("/news/a-lamp-for-every-dock/", "[2 June 2020](https://example.org/news/a-lamp-for-every-dock/) by [Kim](/writer/kim)",
     "[3 June 2020](https://example.org/news/a-lamp-for-every-dock/) by [Kim](/writer/kim)"),
    ("/news/2231?from=front", "[인쇄](/news/2231)", "[저장](/news/2231)"),
    ("/news/2231", "먼저 [이 글](/news/1001).", "먼저 [이 글](/news/1009)."),
    ("/news/2231", "Weigh them all. Then [plan the night](/news/1001).", "Weigh them all. Then [plan the night](/news/1009)."),
    ("/news/2231", "- [Kim](/news/1001), the founder of a small dock", "- [Lee](/news/1009), the owner of a large lamp shop"),
])
def test_a_new_document_in_a_list_beside_a_text_is_news(url, before, after):
    url = "https://example.org" + url
    for old, new in ((f"{TEXT}\n\n{before}", f"{TEXT}\n\n{after}"), (f"{before}\n\n{TEXT}", f"{after}\n\n{TEXT}")):
        assert compare(PageCopy(url, old), PageCopy(url, new)).status == "changed"


ROW = "| {0} | [{0}호](https://example.org/b/view?id={0}) | 2026-12-20 |"


@pytest.mark.parametrize("url, before, after", [
    ("/news/2231", "### 많이 본 뉴스\n\n" + entries("/news/", 1001, 1002), "### 많이 본 뉴스\n\n" + entries("/news/", 1003, 1001)),
    ("/news/2231", "**광고**\n\n[어느 글](/news/7)", "**광고**\n\n[다른 글](/news/8)"),
    ("/view.php?key=224314", entries("/view.php?key=", 224301), entries("/view.php?key=", 224303, 224302)),
    ("/life/2026/12/20/9912", entries("/life/2026/12/19/", 9801), entries("/economy/2026/12/27/", 9984)),
    ("/view/130517/밀리-서재-제휴", "- [가](/view/173107/소장의-즐거움)", "- [나](/view/173065/격변-2026-소설-전성시대)"),
    ("/news/a-lamp-for-every-dock", "### NEWS[Crew wins](/sports/crew-wins-the-first-race)", "### NEWS[Open](/town/harbour-opens-on-friday-4711)"),
    ("/tech/2231", "[#docks](/topic/docks) [어느 글](/tech/7) 2026-12-20", "[#boats](/topic/boats) [다른 글](/tech/8) 2026-12-27"),
    ("/article/20251126", "- [가](https://www.example.org/article/20261222)", "- [나](https://view.example.org/article/20261226)"),
    ("/news/2231/", "- [What is a dock?](/news/1001/), by Kim Haneul in Town", "- [Lamps](/news/1009/), by Lee Bada in Town"),
    ("/b/view?id=1001", "| 번호 | 제목 | 날짜 |\n| --- | --- | --- |\n" + ROW.format(1012),
     "| 번호 | 제목 | 날짜 |\n| --- | --- | --- |\n" + ROW.format(1013) + "\n" + ROW.format(1012)),
])
def test_other_entries_beside_an_entry_are_no_news(url, before, after):
    url = "https://example.org" + url
    old, new = f"{TEXT}\n\n{before}", f"{TEXT}\n\n{after}"
    result = compare(PageCopy(url, old), PageCopy(url, new))
    assert result.status == "same" and {item.reason for item in result.ignored} == {"links"}
    result = compare(PageCopy(url, old), PageCopy(url, new.replace("담당 부서", "총괄 부서")))
    assert result.status == "changed" and "총괄 부서" in result.text and "](" not in result.text
    # A list without a text of its own is what the page is about.
    assert compare(PageCopy(url, before), PageCopy(url, after)).status == "changed"
