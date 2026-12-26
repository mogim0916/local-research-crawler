import hashlib
import os
import random
import subprocess
import sys
import time
import tracemalloc
import zlib
from datetime import date
from pathlib import Path

import pytest

from local_crawler import crawl_dedupe as dedupe
from local_crawler.crawl_contract import PageRead
from local_crawler.crawl_dedupe import PageUrlPolicy

TODAY = date(2026, 12, 23)


def policy(**options):
    return PageUrlPolicy(today=TODAY, **options)


def _same_pairs():
    pairs = []
    hosts = ["example.com", "go.kr.example", "snu.ac.kr", "shop.co.kr"]
    for host in hosts:
        base = f"https://{host}"
        pairs += [
            (f"http://{host}/a", f"{base}/a"),
            (f"https://www.{host}/a", f"{base}/a"),
            (f"HTTPS://{host.upper()}/a", f"{base}/a"),
            (f"{base}:443/a", f"{base}/a"),
            (f"http://{host}:80/a", f"{base}/a"),
            (f"{base}/a#top", f"{base}/a"),
            (f"{base}/a/", f"{base}/a"),
            (f"{base}", f"{base}/"),
            (f"{base}/a/index.html", f"{base}/a"),
            (f"{base}/a/index.php", f"{base}/a/"),
            (f"{base}/default.asp", f"{base}/"),
            (f"{base}/a/./b/../c", f"{base}/a/c"),
            (f"{base}/%7Euser/%41", f"{base}/~user/A"),
            (f"{base}/a%2fb", f"{base}/a%2Fb"),
            (f"{base}/게시판/글", f"{base}/%EA%B2%8C%EC%8B%9C%ED%8C%90/%EA%B8%80"),
            (f"{base}/%ea%b8%80", f"{base}/글"),
            (f"{base}/s?q=한글", f"{base}/s?q=%ed%95%9c%ea%b8%80"),
            (f"{base}/a?utm_source=x&id=1", f"{base}/a?id=1"),
            (f"{base}/a?gclid=1&fbclid=2&msclkid=3&yclid=4", f"{base}/a"),
            (f"{base}/a?mc_cid=1&igshid=2&spm=3&_ga=4&ref_src=5", f"{base}/a"),
            (f"{base}/a;jsessionid=ABC123?x=1", f"{base}/a?x=1"),
            (f"{base}/a?PHPSESSID=deadbeef", f"{base}/a"),
            (f"{base}/a?sid=9f8a7b6c5d4e3f2a1b0c9d8e7f6a5b4c", f"{base}/a"),
            (f"{base}/a?b=2&a=1", f"{base}/a?a=1&b=2"),
            (f"{base}/a?b=2&t=x&t=y", f"{base}/a?t=x&b=2&t=y"),
            (f"{base}/a?", f"{base}/a"),
            (f"{base}/a?x=1&&", f"{base}/a?x=1"),
            (f"  {base}/a  ", f"{base}/a"),
            (f"{base}./a", f"{base}/a"),
        ]
    return pairs


def _different_pairs():
    pairs = []
    for host in ["example.com", "mois.go.kr", "kaist.ac.kr", "board.co.kr"]:
        b = f"https://{host}"
        for tail_a, tail_b in [
            ("/view?idx=1", "/view?idx=2"), ("/view?id=1", "/view?id=2"), ("/l?page=1", "/l?page=2"),
            ("/l?lang=ko", "/l?lang=en"), ("/l?no=1", "/l?no=01"), ("/l?seq=1", "/l?seq=2"),
            ("/l?mode=view", "/l?mode=list"), ("/a", "/b"), ("/a", "/A"), ("/a//b", "/a/b"),
            ("/a%2Fb", "/a/b"), ("/a?t=x&t=y", "/a?t=y&t=x"), ("/a?q=", "/a"), ("/a?q", "/a?q="),
            ("/a?sid=101", "/a?sid=102"), ("/a?sid=101", "/a"), ("/a?ref=main", "/a"), ("/a?source=x", "/a"),
            ("/#!/one", "/#!/two"), ("/#!/one", "/"), ("/index.html/x", "/x"), ("/myindex.html", "/"),
            ("/a?x=a+b", "/a?x=a%20b"), ("/a;v=1", "/a;v=2"), ("/%C7%D1", "/한"), ("/a?q=%26", "/a?q=&"),
        ]:
            pairs.append((b + tail_a, b + tail_b))
        pairs += [(f"{b}/a", f"https://m.{host}/a"), (f"{b}/a", f"{b}:8443/a"), (f"{b}/a", f"https://www2.{host}/a")]
    return pairs


SAME, DIFFERENT = _same_pairs(), _different_pairs()


def test_pair_table_is_large_enough():
    assert len(SAME) + len(DIFFERENT) >= 150


@pytest.mark.parametrize("first,second", SAME)
def test_same_page(first, second):
    assert policy().key(first) == policy().key(second)


@pytest.mark.parametrize("first,second", DIFFERENT)
def test_different_page(first, second):
    assert policy().key(first) != policy().key(second)


def test_options_and_hostile_urls():
    assert policy(ignore_query_parameters=True).key("https://a.kr/v?id=1") == policy().key("https://a.kr/v")
    for bad in ["", "ftp://a/b", "javascript:alert(1)", "http://u:p@host/", "http://[bad", "a" * 100_000,
                "http://x.com/\x00", "http://x.com:99999/", "http://x.com/\udcff"]:
        assert policy().key(bad) == policy().key(bad)
        assert policy().trap(bad, 0) in {"invalid_url", "url_too_long", None}
    assert policy().key("ftp://a/b") != policy().key("ftp://a/c")
    assert policy().key("https://한글.kr/a") == policy().key("https://xn--bj0bj06e.kr/a")


TRAPS = (
    [(f"https://a.kr/{p}", "repeating_path") for p in [
        "a/b/a/b/a/b", "x/x/x", "ko/about/ko/about/ko/about", "img/en/a/en/b/en/c/en", "p/q/r/p/q/r/p/q/r",
        "board/list/board/list/board/list"]]
    + [(f"https://a.kr/{p}", "binary_file") for p in [
        "a.jpg", "b.JPEG", "c.png", "d.gif", "e.mp4", "f.zip", "g.exe", "h.7z", "i.apk", "j.mp3", "k.css",
        "%EC%82%AC%EC%A7%84.jpg", "l.tar.gz", "m.alz", "n.woff2"]]
    + [(f"https://a.kr/{p}", "action_link") for p in [
        "logout", "member/logout.do", "uat/uia/actionLogout.do", "bbs/logout.php", "signout", "board/delete.do?idx=1",
        "bbs/delete.php?wr_id=3", "cart/add-to-cart?item=1", "cart/add?item=1", "wishlist/insert.php", "shop?add-to-cart=55", "b.php?mode=delete&no=1",
        "x?action=logout", "x.asp?act=del", "wish?add_to_wishlist=1", "cart?remove_item=ab", "a?cmd=addtocart"]]
    + [(f"https://a.kr/{p}", "calendar_range") for p in [
        "calendar?year=2040&month=1", "calendar?year=1970&month=1", "schedule/list.do?date=2099-01-01",
        "calendar/events/2050/01", "cal.php?ym=203501", "diary?date=19990101", "board.do?year=2100&month=12",
        "%EC%9D%BC%EC%A0%95?year=2035", "event/calendar.do?searchYear=1980"]]
    + [(f"https://a.kr/{p}", "duplicate_view") for p in [
        "post?replytocom=5", "a?print=1", "a?print=Y", "a?view=print", "a?mode=print&idx=3", "a?share=facebook",
        "a?share=kakaotalk", "a?output=print", "a?printable=true"]]
    + [("https://a.kr/" + "/".join(f"s{i}" for i in range(25)), "path_too_deep"),
       ("https://a.kr/a?" + "&".join(f"p{i}=1" for i in range(40)), "too_many_parameters"),
       ("https://a.kr/a?x=1&x=1&x=1&x=1", "repeating_query"),
       ("https://a.kr/" + "가" * 300, "url_too_long"),
       ("https://a.kr/?q=" + "z" * 3000, "url_too_long"),
       ("https://a.kr/?q=" + "z" * 100_000, "url_too_long")]
)

GOOD = [f"https://{u}" for u in [
    "www.mois.go.kr/frt/bbs/type010/commonSelectBoardList.do?bbsId=BBSMSTR_000000000008",
    "www.mois.go.kr/frt/bbs/type010/commonSelectBoardArticle.do?bbsId=BBSMSTR_8&nttId=114000",
    "www.moe.go.kr/boardCnts/viewRenew.do?boardID=294&boardSeq=97000&lev=0&searchType=null&statusYN=W&page=1&m=020402",
    "www.korea.kr/briefing/pressReleaseView.do?newsId=156600000", "www.law.go.kr/lsInfoP.do?lsiSeq=1&efYd=20200101",
    "www.kostat.go.kr/board.es?mid=a10301010000&bid=241&act=view&list_no=433", "www.gov.kr/portal/service/1",
    "www.snu.ac.kr/snunow/notice/genernal?md=v&bbsidx=140000", "www.kaist.ac.kr/kr/html/kaist/01.html",
    "www.yonsei.ac.kr/sc/notice.do?mode=view&articleNo=1000&article.offset=0", "cse.snu.ac.kr/community/notice?page=12",
    "www.korea.ac.kr/bbs/ko/566/1000/artclView.do", "library.ac.kr/search/detail/CATTOT000000000001",
    "www.univ.ac.kr/schedule?year=2026&month=3", "www.univ.ac.kr/calendar/2027/01", "a.ac.kr/haksa/2019/2019/2019.pdf",
    "gall.dcinside.com/board/view/?id=programming&no=100", "cafe.naver.com/ArticleRead.nhn?clubid=1&articleid=2",
    "www.clien.net/service/board/park/18000000", "www.82cook.com/entiz/read.php?bn=15&num=3",
    "site.kr/bbs/board.php?bo_table=free&wr_id=10&page=2", "site.kr/index.php?document_srl=12345&mid=board",
    "shop.co.kr/product/detail.html?product_no=10&cate_no=24&display_group=1", "shop.co.kr/goods/view?no=5",
    "www.coupang.com/vp/products/1?itemId=2&vendorItemId=3", "shop.kr/shop/goods/goods_view.php?goodsno=100&category=001",
    "shop.kr/category/%EC%9D%98%EB%A5%98/24/?page=3", "shop.kr/list?sort=price", "news.kr/article/2001/11/11/11",
    "news.kr/2024/01/05/title", "news.kr/a?date=19990101", "stats.kr/table?year=1990", "a.kr/history/1900/01",
    "a.kr/board/1/1/1", "a.kr/docs/sql/delete", "a.kr/docs/delete.html", "a.kr/help/logout.html",
    "a.kr/manual/ds-map.delete.php", "en.wikipedia.org/wiki/File:Seoul.jpg", "github.com/a/b/blob/main/logo.png",
    "a.kr/files/report.pdf", "a.kr/files/report.hwp", "a.kr/files/report.hwpx", "a.kr/down.do?file=a.jpg",
    "a.kr/a?mode=list", "a.kr/a?print=0", "a.kr/a?share=12", "a.kr/print/guide", "a.kr/a/b/a/b",
    "a.kr/ko/support/ko/manual", "a.kr/%EC%95%88%EB%82%B4/%EC%86%8C%EA%B0%9C", "a.kr/v1.2/api", "a.kr/node.js/guide",
    "a.kr/logout-policy", "a.kr/delete-account-guide", "a.kr/event/view.do?no=3&date=2005",
    "a.kr/q?type=a&type=b&type=c", "a.kr/#!/route", "a.kr/sports/schedule/2025", "a.kr/eventual?date=1990",
    "a.kr/add?mode=write", "a.kr/removal", "a.kr/cal/view?year=2026&month=12&day=31"]]


def test_trap_tables_are_large_enough():
    assert len(TRAPS) >= 60 and len(GOOD) >= 60


@pytest.mark.parametrize("url,reason", TRAPS, ids=[f"{i}-{r}" for i, (_, r) in enumerate(TRAPS)])
def test_trap(url, reason):
    assert policy().trap(url, 1) == reason


@pytest.mark.parametrize("url", GOOD)
def test_not_a_trap(url):
    assert policy().trap(url, 3) is None


def test_depth_limit():
    assert policy().trap("https://a.kr/", 100) is None
    assert policy().trap("https://a.kr/", 101) == "depth_limit"


def test_facets_are_bounded_but_paging_and_ids_are_not():
    p = policy()
    results = [p.trap(f"https://a.kr/list?color=c{i}&size=s", 1) for i in range(300)]
    assert results.count(None) == dedupe.MAX_QUERY_COMBINATIONS
    assert results[-1] == "too_many_query_combinations"
    assert p.trap("https://a.kr/list?size=s&color=c0", 1) is None          # already admitted
    assert p.trap("https://a.kr/list?color=c0&size=s&page=9", 1) is None
    assert p.trap("https://a.kr/other?color=c999", 1) is None
    assert all(p.trap(f"https://a.kr/view?idx={i}&page={i}&nttId={i}", 1) is None for i in range(1000))
    many = [p.trap(f"https://a.kr/f?aNo={i}&bNo={i}&cNo=1&dNo={i}", 1) for i in range(300)]
    assert "too_many_query_combinations" in many
    assert all(policy(ignore_query_parameters=True).trap(f"https://a.kr/l?c={i}", 1) is None for i in range(300))


def test_sort_orders_are_bounded_per_path():
    p = policy()
    got = [p.trap(f"https://a.kr/l?sort=k{i}", 1) for i in range(5)]
    assert got == [None] * 3 + ["too_many_sort_orders"] * 2
    assert p.trap("https://a.kr/l?sort=k0&page=2", 1) is None


def test_tracking_tables_stay_bounded(monkeypatch):
    monkeypatch.setattr(dedupe, "MAX_TRACKED_PATHS", 10)
    monkeypatch.setattr(dedupe, "MAX_TRACKED_COMBINATIONS", 15)
    p = policy()
    for i in range(100):
        assert p.trap(f"https://a.kr/p{i}?c=1", 1) is None
        assert p.trap(f"https://a.kr/p0?c={i}", 1) is None
    assert len(p._facets) <= 10 and sum(map(len, p._facets.values())) <= 15


def page(url, markdown, title="", canonical=None, **extra):
    return PageRead(url=url, final_url=url, status_code=200, markdown=markdown, title=title, canonical_url=canonical,
                    content_sha256=hashlib.sha256(markdown.encode("utf-8", "replace")).hexdigest(), **extra)


EN = ("The city library opens a new reading room for students this spring. Visitors may borrow books, "
      "join weekly workshops and use quiet desks near the large windows. Staff members explain how the "
      "catalogue works and help people find local history materials in the basement archive. The garden "
      "behind the building remains open whenever the weather is pleasant and families often gather there "
      "to read together before the evening lectures begin in the main hall. ") * 1
KO = ("시립도서관은 올해 봄 학생들을 위한 새로운 열람실을 연다. 방문객은 책을 빌리고 주간 강좌에 참여하며 "
      "큰 창가 옆의 조용한 책상을 이용할 수 있다. 직원들은 목록 검색 방법을 안내하고 지하 자료실에서 지역 역사 "
      "자료를 찾도록 돕는다. 건물 뒤편의 정원은 날씨가 좋으면 언제나 열려 있으며 가족들은 저녁 강연이 시작되기 "
      "전에 그곳에 모여 함께 책을 읽는다. ")
JA = "市立図書館は今年の春に学生のための新しい閲覧室を開きます。利用者は本を借りて毎週の講座に参加し、大きな窓のそばの静かな机を使うことができます。"
ZH = "市图书馆今年春天为学生开设新的阅览室。读者可以借书，参加每周讲座，并使用大窗户旁边安静的书桌。工作人员会介绍目录的使用方法。"


@pytest.mark.parametrize("text,extra", [
    (EN, " Print this page"), (EN, " [Share](https://a.kr/s?x=abc)"), (KO, " 인쇄하기"), (KO, " 목록으로 이동"),
    (KO * 2, " 공유 버튼"), (JA, " 印刷"), (ZH, " 打印"), (EN * 3, " Back to the list")])
def test_near_duplicates_merge(text, extra):
    p = policy()
    assert p.duplicate_of(page("https://a.kr/1", text)) is None
    assert p.duplicate_of(page("https://a.kr/2", text + extra)) == "https://a.kr/1"
    off = policy(deduplicate_similar=False)
    assert off.duplicate_of(page("https://a.kr/1", text)) is None
    assert off.duplicate_of(page("https://a.kr/2", text + extra)) is None


@pytest.mark.parametrize("first,second", [
    (EN + "Total visitors in 2023: 4100", EN + "Total visitors in 2024: 4100"),
    (EN + "Total: 10 then 20", EN + "Total: 20 then 10"),
    (EN + "Price 12,000 won", EN + "Price 13,000 won"),
    (EN + "Colour: crimson", EN + "Colour: azure"),
    (KO + "담당자: 김민수", KO + "담당자: 이서연"),
    (KO + "접수 마감 12월 1일", KO + "접수 마감 12월 2일"),
    (KO + "색상: 빨강 (선택 가능: 빨강, 파랑)", KO + "색상: 파랑 (선택 가능: 빨강, 파랑)"),
    (KO + "주차가 가능합니다", KO + "주차가 불가합니다"),
    (EN + "Parking is allowed.", EN + "Parking is not allowed."),
    (ZH + "地点：北京", ZH + "地点：上海"),
    (EN, KO),
    (EN, EN + " ".join(f"word{chr(97 + i)}" for i in range(20))),
])
def test_variants_are_not_merged(first, second):
    p = policy()
    assert p.duplicate_of(page("https://a.kr/1", first)) is None
    assert p.duplicate_of(page("https://a.kr/2", second)) is None


def test_title_variant_is_not_merged():
    p = policy()
    assert p.duplicate_of(page("https://a.kr/1", EN, title="Chair oak")) is None
    assert p.duplicate_of(page("https://a.kr/2", EN + " Print", title="Chair walnut")) is None


def test_board_posts_from_one_template_are_kept():
    p = policy()
    frame = "공지사항 게시판입니다. 작성자 관리자. 첨부파일을 확인하시기 바랍니다. 문의는 총무팀으로 연락하세요. " * 3
    topics = ["수강신청", "장학금", "기숙사", "도서관", "셔틀버스", "동아리", "취업특강", "건강검진"]
    for index, topic in enumerate(topics):
        assert p.duplicate_of(page(f"https://a.kr/v?idx={index}", f"# {topic} 안내\n{frame}{topic} 일정을 알립니다.")) is None


def test_exact_retry_short_and_unmodified_pages():
    p = policy()
    text = "동일한 본문입니다. " * 8
    assert p.duplicate_of(page("https://a.kr/1", text)) is None
    assert p.duplicate_of(page("https://a.kr/1", text)) is None                      # retry
    assert p.duplicate_of(page("http://www.a.kr/1/", text)) is None                  # same key
    assert p.duplicate_of(page("https://a.kr/2", text)) == "https://a.kr/1"
    assert p.duplicate_of(page("https://a.kr/1", text + " 수정")) is None             # re-read with new text
    assert p.duplicate_of(page("https://a.kr/3", "짧음")) is None
    assert p.duplicate_of(page("https://a.kr/4", "짧음")) is None
    assert p.duplicate_of(page("https://a.kr/5", "")) is None
    assert p.duplicate_of(page("https://a.kr/6", text, not_modified=True)) is None


def test_extraction_uses_the_same_identity_after_replaying_stored_pages():
    from local_crawler.crawl_engine import _stored_page

    first = "https://example.org/one"
    digest = hashlib.sha256(b"first source").hexdigest()
    replay = _stored_page({"markdown": EN, "metadata": {
        "url": first, "sourceURL": first, "localCrawler": {"extractionSourceSha256": digest}}})
    policy = PageUrlPolicy()
    assert policy.duplicate_of(replay) is None
    assert policy.duplicate_of(page("https://example.org/two", EN, canonical=first,
                                    extraction_source_sha256="a" * 64)) is None
    assert policy.duplicate_of(page("https://example.org/three", EN, extraction_source_sha256=digest)) == first


def test_canonical_is_only_a_hint():
    base = EN * 2
    changed = base + " Extra note for printing copies of this page today please"
    for canonical, expected in [("https://a.kr/1", "https://a.kr/1"), ("https://other.kr/1", None),
                                ("https://a.kr/missing", None), ("::bad::", None)]:
        p = policy()
        assert p.duplicate_of(page("https://a.kr/1", base)) is None
        got = p.duplicate_of(page("https://a.kr/1?view=2", changed, canonical=canonical))
        if expected:
            assert got == expected
        else:
            assert got in (None, "https://a.kr/1")          # near match may still apply on its own
    p = policy()
    p.duplicate_of(page("https://a.kr/1", base))
    assert p.duplicate_of(page("https://a.kr/9", KO, canonical="https://a.kr/1")) is None


def test_huge_and_hostile_text():
    p = policy()
    big = "가나다라마바사 " * 100_000
    started = time.perf_counter()
    assert p.duplicate_of(page("https://a.kr/big", big)) is None
    assert p.duplicate_of(page("https://a.kr/big2", big)) == "https://a.kr/big"
    assert p.duplicate_of(page("https://a.kr/x", "](" * 50_000 + "\udcff" * 100)) is None
    assert p.duplicate_of(page("https://a.kr/y", "http://" + "(" * 100_000)) is None
    assert time.perf_counter() - started < 20


def test_record_limit(monkeypatch):
    monkeypatch.setattr(dedupe, "MAX_RECORDS", 2)
    p = policy()
    for i in range(5):
        p.duplicate_of(page(f"https://a.kr/{i}", f"서로 다른 본문 {i} " * 20))
    assert len(p._records) == 2


def test_snapshot_round_trip_and_junk():
    p = policy()
    p.duplicate_of(page("https://a.kr/글", KO))
    for i in range(3):
        p.trap(f"https://a.kr/l?sort={i}", 1)
    state = p.snapshot()
    q = policy()
    q.restore(state)
    assert q.duplicate_of(page("https://a.kr/2", KO + " 인쇄하기")) == "https://a.kr/글"
    assert q.trap("https://a.kr/l?sort=9", 1) == "too_many_sort_orders"
    assert q.snapshot() == state
    body = zlib.decompress(state[36:])
    hostile = [b"", b"PUP1", b"junk" * 20, state[:-3], state + b"x", state[:36] + b"\0" * 20,
               state[:4] + bytes(32) + state[36:], None, "text"]
    for forged in [b"\xff\xff\xff\xff", body[:-1], body + b"\0", b"\0\0\0\0\xff\xff\xff\xff"]:
        hostile.append(b"PUP1" + hashlib.sha256(forged).digest() + zlib.compress(forged))
    for junk in hostile:
        with pytest.raises(ValueError):
            q.restore(junk)
    assert q.snapshot() == state          # a failed restore changes nothing


def test_snapshot_bomb_is_bounded(monkeypatch):
    monkeypatch.setattr(dedupe, "MAX_SNAPSHOT_BYTES", 100_000)
    body = bytes(10_000_000)
    with pytest.raises(ValueError):
        policy().restore(b"PUP1" + hashlib.sha256(body).digest() + zlib.compress(body))


def test_deterministic_across_processes():
    code = (
        "import hashlib\nfrom local_crawler.crawl_dedupe import PageUrlPolicy\n"
        "from local_crawler.crawl_contract import PageRead\np=PageUrlPolicy()\n"
        "u='https://www.a.kr/게시판?b=2&a=1'\nt='도서관 새 열람실 안내 reading room for all students '*10\n"
        "p.trap(u,1)\np.duplicate_of(PageRead(url=u,final_url=u,status_code=200,markdown=t))\n"
        "print(p.key(u).encode().hex(), hashlib.sha256(p.snapshot()).hexdigest())\n")
    source = str(Path(dedupe.__file__).parents[1])
    seen = set()
    for seed in ("0", "1", "4242"):
        env = {**os.environ, "PYTHONHASHSEED": seed, "PYTHONPATH": source, "PYTHONUTF8": "1"}
        env.pop("OPENAI_API_KEY", None)
        seen.add(subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True,
                                check=True, timeout=30).stdout)
    assert len(seen) == 1


def test_hundred_thousand_pages_stay_fast_and_small():
    """Index 100,000 synthetic records directly, then time real lookups against the full tables."""
    rng = random.Random(7)
    profile = dedupe._analyse("", EN).profile
    tracemalloc.start()
    p = policy()
    for i in range(dedupe.MAX_RECORDS - 1):
        text = dedupe._Text(rng.getrandbits(64), rng.randbytes(8) if i % 2 else bytes(8), profile, 90, 90)
        p._record(f"https://a.kr/board/view?idx={i}", rng.randbytes(16), rng.randbytes(8), text)
    used = tracemalloc.get_traced_memory()[0]
    tracemalloc.stop()
    assert used < 160 * 1024 * 1024
    assert p.duplicate_of(page("https://a.kr/new", KO)) is None and len(p._records) == dedupe.MAX_RECORDS
    started = time.perf_counter()
    for i in range(100):
        assert p.duplicate_of(page(f"https://a.kr/q{i}", KO + " 추가" * (i % 3 + 1))) == "https://a.kr/new"
    assert (time.perf_counter() - started) / 100 < 0.05
    started = time.perf_counter()
    state = p.snapshot()
    policy().restore(state)
    assert len(state) < 40 * 1024 * 1024 and time.perf_counter() - started < 10
