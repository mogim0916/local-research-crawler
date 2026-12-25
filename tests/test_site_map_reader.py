import asyncio
import gzip
import time
from types import SimpleNamespace

import pytest

from local_crawler.site_map_reader import GUESSES, read_sitemaps

ROOT = "https://example.com"
NS = 'xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"'
A, B = f"{ROOT}/a", f"{ROOT}/b"


def urlset(*locs, extra=""):
    return f"<urlset {NS}>" + "".join(f"<url><loc>{u}</loc>{extra}</url>" for u in locs) + "</urlset>"


def index(*locs):
    return f"<sitemapindex {NS}>" + "".join(f"<sitemap><loc>{u}</loc></sitemap>" for u in locs) + "</sitemapindex>"


class Site:
    def __init__(self, pages):
        self.pages, self.calls = pages, []

    async def __call__(self, url):
        self.calls.append(url)
        body = self.pages.get(url.removeprefix(ROOT) if url.startswith(ROOT + "/") else url)
        if body is None:
            raise ValueError("404")
        if isinstance(body, BaseException):
            raise body
        if isinstance(body, str):
            body = body.encode()
        return SimpleNamespace(url=url, content=body, content_type="text/html")


def read(pages, **options):
    site = pages if isinstance(pages, Site) else Site(pages)
    return asyncio.run(read_sitemaps(site, ROOT + "/", **options))


def one(document, **options):
    return read({"/sitemap.xml": document}, **options)


def urls(listing):
    return [entry.url for entry in listing.entries]


DECL = '<?xml version="1.0" encoding="{}"?>'
KO = f"{ROOT}/%EB%AC%B8%EC%84%9C"
COMPLETE = {
    "plain": urlset(A, B),
    "no namespace": f"<urlset><url><loc>{A}</loc></url><url><loc>{B}</loc></url></urlset>",
    "prefixed": f'<s:urlset xmlns:s="x"><s:url><s:loc>{A}</s:loc></s:url><s:url><s:loc>{B}</s:loc></s:url></s:urlset>',
    "undeclared prefix": f"<s:urlset><s:url><s:loc>{A}</s:loc></s:url><s:url><s:loc>{B}</s:loc></s:url></s:urlset>",
    "google namespace": urlset(A, B).replace("sitemaps.org/schemas/sitemap/0.9", "google.com/schemas/sitemap/0.84"),
    "utf8 bom": b"\xef\xbb\xbf" + (DECL.format("UTF-8") + urlset(A, B)).encode(),
    "utf16": (DECL.format("UTF-16") + urlset(A, B)).encode("utf-16"),
    "utf16 no bom": (DECL.format("UTF-16") + urlset(A, B)).encode("utf-16-le"),
    "leading space": "\n\n   " + DECL.format("UTF-8") + urlset(A, B),
    "latin1 declared": (DECL.format("ISO-8859-1") + "<!--é-->" + urlset(A, B)).encode("latin-1"),
    "euc-kr declared": (DECL.format("EUC-KR") + "<!--한글-->" + urlset(A, B)).encode("cp949"),
    "slow codec declared": DECL.format("punycode") + urlset(A, B),
    "single quotes": "<?xml version='1.0' encoding='utf-8'?>" + urlset(A, B),
    "cdata": urlset(f"<![CDATA[{A}]]>", f"<![CDATA[{B}]]>"),
    "spaces in loc": urlset(f"\n  {A}\n  ", f" {B} "),
    "relative": urlset("/a", "/b"),
    "duplicates": urlset(A, B, A, A + "#top"),
    "tracking": urlset(A + "?utm_source=x", B),
    "image": urlset(A, B, extra="<image:image><image:loc>https://cdn.net/i.png</image:loc></image:image>"),
    "video": urlset(A, B, extra="<video:video><video:content_loc>https://cdn.net/v</video:content_loc></video:video>"),
    "news": urlset(A, B, extra="<news:news><news:title>제목</news:title></news:news>"),
    "image before loc": "".join(["<urlset>"] + [
        f"<url><image:loc>https://cdn.net/i</image:loc><loc>{u}</loc></url>" for u in (A, B)] + ["</urlset>"]),
    "extras": urlset(A, B, extra="<priority>0.5</priority><changefreq>daily</changefreq><x><loc>/no</loc></x>"),
    "empty url": urlset(A, B).replace("</urlset>", "<url/><url><loc/></url></urlset>"),
    "comments and pi": "<?xml-stylesheet href='s.xsl'?><!-- c -->" + urlset(A, B),
    "text": f"{A}\n{B}\n",
    "text crlf bom": f"\ufeff{A}\r\n\r\n{B}".encode(),
    "rss": f"<rss><channel><link>{ROOT}</link><item><link>{A}</link></item><item><link>{B}</link></item></channel></rss>",
    "rdf": f'<rdf:RDF><item><link>{A}</link></item><item><link>{B}</link></item></rdf:RDF>',
    "atom": f'<feed><link href="{ROOT}"/><entry><link href="{A}"/></entry>'
            f'<entry><link rel="self" href="/x"/><link rel="alternate" href="{B}"/></entry></feed>',
}


@pytest.mark.parametrize("name", COMPLETE)
@pytest.mark.parametrize("packed", [False, True], ids=["plain", "gzip"])
def test_complete_documents(name, packed):
    document = COMPLETE[name]
    if isinstance(document, str):
        document = document.encode()
    listing = one(gzip.compress(document) if packed else document)
    assert urls(listing) == [A, B], listing.warnings
    assert not listing.truncated, listing.warnings


BROKEN = {
    "cut mid tag": urlset(A, B)[:-20] ,
    "cut after entry": f"<urlset><url><loc>{A}</loc></url><url><lo",
    "mismatch": f"<urlset><url><loc>{A}</loc></url></wrong>",
    "junk after root": urlset(A) + "<urlset>",
    "too deep": f"<urlset><url><loc>{A}</loc></url>" + "<a>" * 100_000,
    "cut gzip": gzip.compress((urlset(A) + " " * 10 + "<!--" + "x" * 200_000).encode())[:-30],
    "corrupt gzip tail": gzip.compress(urlset(A).encode())[:-8] + b"\0\0\0\0\0\0\0\0",
    "expansion bomb": gzip.compress((f"<urlset><url><loc>{A}</loc></url>" + " " * 3_000_000).encode()),
}


@pytest.mark.parametrize("name", BROKEN)
def test_partial_documents_keep_what_was_read(name):
    listing = one(BROKEN[name], max_bytes=1_000_000)
    assert urls(listing) == [A], listing.warnings
    assert listing.truncated and listing.warnings


HOSTILE = {
    "xxe": f'<!DOCTYPE u [<!ENTITY e SYSTEM "file:///etc/passwd">]><urlset><url><loc>{ROOT}/&e;</loc></url></urlset>',
    "billion laughs": '<!DOCTYPE u [<!ENTITY a "aaaaaaaaaa"><!ENTITY b "&a;&a;&a;&a;&a;&a;">]><urlset>&b;</urlset>',
    "external dtd": f'<!DOCTYPE urlset SYSTEM "http://evil.net/x.dtd">{urlset(A)}',
    "html soft 404": f"<!DOCTYPE html><html><a href='{A}'>x</a></html>",
    "html no doctype": f"<html><body><url><loc>{A}</loc></url></body></html>",
    "json": '{"urls": ["' + A + '"]}',
    "robots": f"User-agent: *\nSitemap: {A}",
    "empty": b"",
    "blank": "   \n  ",
    "binary": bytes(range(256)) * 10,
    "gzip of nothing": gzip.compress(b""),
    "gzip garbage": b"\x1f\x8b" + b"garbage" * 10,
    "text one giant line": "x" * 200_000,
    "korean prose": "이 페이지는 없습니다.",
    "other xml": "<svg><url><loc>/a</loc></url></svg>",
}


@pytest.mark.parametrize("name", HOSTILE)
def test_hostile_or_foreign_documents_give_nothing(name):
    listing = one(HOSTILE[name])
    assert listing.entries == ()
    assert any("찾지 못" in warning for warning in listing.warnings)


DROPPED = {
    "other site": "https://evil.net/x", "suffix trick": "https://notexample.com/", "parent trick":
    "https://example.com.evil.net/", "other port": "https://example.com:8443/", "userinfo":
    "https://u:p@example.com/", "ftp": "ftp://example.com/x", "javascript": "javascript:alert(1)",
    "protocol relative": "//evil.net/x", "bare word": "page.html", "space": f"{ROOT}/a b",
    "bad port": "https://example.com:99999/", "bad ipv6": "http://[::1/", "huge": f"{ROOT}/" + "x" * 100_000,
}


@pytest.mark.parametrize("name", DROPPED)
def test_bad_entries_are_dropped(name):
    listing = one(urlset(A, DROPPED[name], B))
    assert urls(listing) == [A, B]
    assert listing.warnings


def test_site_variants_are_flagged():
    listing = one(urlset("http://example.com/1", "https://www.example.com/2", "https://docs.example.com/3",
                         "https://EXAMPLE.com:443/4"))
    assert [e.flags for e in listing.entries] == [("scheme",), ("www",), ("subdomain",), ()]


def test_lastmod_alternates_and_korean():
    document = (f"<urlset><url><loc>{ROOT}/문서</loc><lastmod> 2026-01-02 </lastmod>"
                f'<xhtml:link rel="alternate" hreflang="en" href="{B}"/>'
                '<xhtml:link rel="alternate" hreflang="x" href="https://evil.net/"/></url></urlset>')
    for data in (document.encode(), (DECL.format("UTF-8") + document).encode("cp949")):
        listing = one(data)
        (entry,) = listing.entries
        assert entry.url == KO or entry.url == f"{ROOT}/문서"
        assert entry.lastmod == "2026-01-02" and entry.alternates == (("en", B),)


def test_feed_dates():
    listing = one(f"<feed><entry><link href='{A}'/><updated>2026-01-01T00:00:00Z</updated></entry></feed>")
    assert listing.entries[0].lastmod == "2026-01-01T00:00:00Z"


def test_declared_sitemaps_skip_guesses_and_allow_cdn_files():
    site = Site({"https://cdn.net/s.xml": urlset(A, "https://cdn.net/x")})
    listing = read(site, robots_sitemaps=["https://cdn.net/s.xml", "https://cdn.net/s.xml", "nonsense"])
    assert urls(listing) == [A]
    assert site.calls == ["https://cdn.net/s.xml"]


def test_nothing_is_guessed_when_robots_names_a_sitemap():
    site = Site({"/sitemap.xml": urlset(A), "/llms.txt": f"[b]({B})"})
    listing = read(site, robots_sitemaps=["/gone.xml"])
    assert site.calls == [f"{ROOT}/gone.xml", f"{ROOT}/llms.txt"]
    assert urls(listing) == [B] and listing.truncated and listing.from_llms
    assert listing.failures == ((f"{ROOT}/gone.xml", "unsupported"),)


def test_guesses_stop_at_first_success():
    site = Site({"/sitemap.xml": "<!DOCTYPE html><p>no", "/sitemap.xml.gz": gzip.compress(urlset(A).encode()),
                 "/sitemap.txt": B})
    listing = read(site)
    assert urls(listing) == [A] and not listing.truncated and not listing.warnings
    assert site.calls == [ROOT + path for path in GUESSES[:4]]


def test_index_nesting_loops_and_depth():
    pages = {"/sitemap.xml": index("/1.xml", "/sitemap.xml", "https://evil.net/s.xml"),
             "/1.xml": index("/2.xml", "/1.xml", "/sitemap.xml"), "/2.xml": index("/3.xml", "/u.xml"),
             "/3.xml": index("/4.xml"), "/u.xml": urlset(A), "/4.xml": urlset(B)}
    site = Site(pages)
    listing = read(site)
    assert urls(listing) == [A] and listing.truncated
    assert len(site.calls) == len(set(site.calls)) == 5     # 3.xml is read, its child is not


def test_missing_child_is_reported():
    listing = read({"/sitemap.xml": index("/gone.xml", "/u.xml"), "/u.xml": urlset(A)})
    assert urls(listing) == [A] and listing.truncated and "gone.xml" in listing.warnings[0]


def test_limits():
    many = urlset(*(f"{ROOT}/{i}" for i in range(20_000)))
    listing = one(many, limit=10)
    assert len(listing.entries) == 10 and listing.truncated
    assert not one(urlset(A, B), limit=2).truncated
    children = {f"/{i}.xml": urlset(f"{ROOT}/p{i}") for i in range(50)}
    site = Site({"/sitemap.xml": index(*children), **children})
    listing = read(site, max_files=7)
    assert len(site.calls) == 7 and len(listing.entries) == 6 and listing.truncated
    site = Site({"/sitemap.xml": index(*children), **children})
    listing = read(site, max_total_bytes=3000)
    assert 0 < len(listing.entries) < 50 and listing.truncated


def test_large_document_is_complete():
    listing = one(urlset(*(f"{ROOT}/{i}" for i in range(30_000))))
    assert len(listing.entries) == 30_000 and not listing.truncated


def test_scope():
    scope = SimpleNamespace(reason=lambda url: None if url.endswith("/a") else "path")
    listing = one(urlset(A, B), scope=scope)
    assert urls(listing) == [A] and "범위 밖" in listing.warnings[0] and not listing.truncated


def test_errors_and_bad_responses_are_warnings():
    async def broken(url):
        return SimpleNamespace(url=url, content=None, content_type="")

    assert asyncio.run(read_sitemaps(broken, ROOT)).entries == ()
    assert read({"/sitemap.xml": RuntimeError("boom"), "/sitemap.txt": A}).entries[0].url == A


def test_bad_start_url():
    with pytest.raises(ValueError, match="시작 주소"):
        asyncio.run(read_sitemaps(Site({}), "file:///etc/passwd"))


def test_timeout_keeps_finished_files_and_cancels_the_rest():
    cancelled = []

    async def fetch(url):
        if url.endswith("slow.xml"):
            try:
                await asyncio.sleep(30)
            finally:
                cancelled.append(url)
        body = index("/u.xml", "/slow.xml") if url.endswith("sitemap.xml") else urlset(A)
        return SimpleNamespace(url=url, content=body.encode(), content_type="")

    listing = asyncio.run(read_sitemaps(fetch, ROOT, timeout_seconds=0.5))
    assert urls(listing) == [A] and listing.truncated and cancelled


def test_slow_parsing_stops_soon_after_the_time_limit(monkeypatch):
    from local_crawler import site_map_reader

    parse, files = site_map_reader._parse, [f"/{i}.xml" for i in range(4)]

    def slow(content, *rest):
        time.sleep(0.3)
        return parse(content, *rest)

    monkeypatch.setattr(site_map_reader, "_parse", slow)
    pages = {"/sitemap.xml": index(*files), **{path: urlset(f"{ROOT}{path[:2]}") for path in files}}
    started = time.monotonic()
    listing = read(pages, timeout_seconds=0.7)
    assert urls(listing) == [f"{ROOT}/0", f"{ROOT}/1"] and listing.truncated
    assert time.monotonic() - started < 1.2 and any("시간 상한" in warning for warning in listing.warnings)


def test_cancellation_stops_fetches():
    async def main():
        started, stopped = asyncio.Event(), []

        async def fetch(url):
            started.set()
            try:
                await asyncio.sleep(30)
            finally:
                stopped.append(url)

        task = asyncio.create_task(read_sitemaps(fetch, ROOT))
        await started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert stopped == [ROOT + "/sitemap.xml"]

    asyncio.run(main())


def test_concurrency_is_bounded():
    active = peak = 0

    async def fetch(url):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(0.01)
        active -= 1
        body = index(*(f"/{i}.xml" for i in range(9))) if url.endswith("sitemap.xml") else urlset(url + "p")
        return SimpleNamespace(url=url, content=body.encode(), content_type="")

    listing = asyncio.run(read_sitemaps(fetch, ROOT, concurrency=3))
    assert peak == 3 and len(listing.entries) == 9


def test_endless_gzip_members_are_cut_off():
    listing = one(gzip.compress(urlset(A).encode()) + gzip.compress(b" ") * 5000)
    assert urls(listing) == [A] and listing.truncated


# --- slips of hand-made files ---

REPAIRED = {
    "bare ampersand": (f"{B}?x=1&y=2", f"{B}?x=1&y=2", 1),
    "at the end": (f"{B}?x=1&", f"{B}?x=1&", 1),
    "mixed": (f"{B}?x=1&amp;y=2&z=3&#38;w=4", f"{B}?x=1&y=2&z=3&w=4", 1),
    "undefined entity": (f"{B}?x=1&copy;=2", f"{B}?x=1&copy;=2", 1),
    "control character": (f"{B}\x01?x=1\x0b", f"{B}?x=1", 2),
    "reference to a control character": (f"{B}&#0;&#x1F;&#xFFFF;?x=1", f"{B}?x=1", 3),
    "too large reference": (f"{B}?x=&#9999999;", f"{B}?x=", 1),
    "cdata stays literal": (f"<![CDATA[{B}?x=1&amp;y=2&z=3]]>", f"{B}?x=1&amp;y=2&z=3", 0),
    "after cdata": (f"<![CDATA[{B}?x=1&y=2]]>&z=3", f"{B}?x=1&y=2&z=3", 1),
    "korean": (f"{ROOT}/문서?가=1&나=2", f"{KO}?%EA%B0%80=1&%EB%82%98=2", 1),
}


@pytest.mark.parametrize("name", REPAIRED)
@pytest.mark.parametrize("chunk", [7, 64 * 1024])
def test_slips_do_not_end_the_reading(name, chunk, monkeypatch):
    from local_crawler import site_map_reader

    monkeypatch.setattr(site_map_reader, "_CHUNK", chunk)       # tokens are cut at every place
    written, meant, count = REPAIRED[name]
    listing = one("<!-- " + "x" * 700 + " -->" + urlset(A, written, f"{ROOT}/last"))
    assert urls(listing) == [A, meant, f"{ROOT}/last"] and not listing.truncated
    assert [warning.split(": ")[-1] for warning in listing.warnings] == (
        [f"잘못 쓴 XML 문자 {count}개를 고쳐 읽었습니다."] if count else [])


def test_slips_between_entries_and_in_an_index():
    listing = read({"/sitemap.xml": index("/a.xml?x=1&y=2").replace("</sitemapindex>", "&nbsp;\x02</sitemapindex>"),
                    "/a.xml?x=1&y=2": urlset(A)})
    assert urls(listing) == [A] and not listing.truncated


@pytest.mark.parametrize("doctype", [
    '<!DOCTYPE u [<!ENTITY e SYSTEM "file:///etc/passwd">]>', '<!DOCTYPE u SYSTEM "http://evil.net/x.dtd">',
    '<!DOCTYPE u [<!ENTITY e "aaaaaaaaaa"><!ENTITY f "&e;&e;&e;&e;">]>'])
def test_repair_gives_no_entity_a_meaning(doctype):
    listing = one(doctype + urlset(A, f"{ROOT}/&e;&f; &copy"))
    assert listing.entries == () and any("찾지 못" in warning for warning in listing.warnings)


@pytest.mark.parametrize("filler", ["&", "<![CDATA[", "&#", "&amp", "]]>", "\x01", "&#x0;"])
def test_repair_takes_linear_time(filler):
    from local_crawler.site_map_reader import _Repair

    def seconds(size):
        text, repair, started = filler * (size // len(filler)), _Repair(), time.perf_counter()
        for at in range(0, len(text), 64 * 1024):
            repair.feed(text[at:at + 64 * 1024])
        repair.feed("", final=True)
        return time.perf_counter() - started

    assert min(seconds(1_200_000) for _ in range(2)) < 12 * max(0.02, min(seconds(300_000) for _ in range(2)))


def test_endless_slips_end_the_reading():
    started = time.monotonic()
    listing = one(f"<urlset><url><loc>{A}</loc></url>" + "&" * 20_000_000)
    assert urls(listing) == [A] and listing.truncated and time.monotonic() - started < 10


# --- /llms.txt ---

LLMS = f"""\ufeff# 우리 문서
> 소개 글

- [시작하기](/docs/시작.md): 처음 읽는 글
- [상대 주소](guide/a_(b).md) 와 [둘째]({A}): 설명
* [전체 본문](/llms-full.txt)
- [다른 곳](https://evil.net/x)
- [메일](mailto:a@example.com) ![그림](/logo.png) [여기](#top) [끊긴](/cut
"""


def test_llms_txt_stands_in_for_a_missing_sitemap():
    site = Site({"/llms.txt": LLMS})
    listing = read(site)
    assert [(e.url, e.title, e.description) for e in listing.entries] == [
        (f"{ROOT}/docs/%EC%8B%9C%EC%9E%91.md", "시작하기", "처음 읽는 글"),
        (f"{ROOT}/guide/a_(b).md", "상대 주소", ""), (A, "둘째", "설명"), (f"{ROOT}/llms-full.txt", "전체 본문", "")]
    assert listing.from_llms and any("llms.txt" in warning for warning in listing.warnings)
    assert any("다른 사이트" in warning for warning in listing.warnings)
    assert site.calls == [ROOT + path for path in (*GUESSES, "/llms.txt")]      # the full text is never fetched


def test_llms_txt_is_not_asked_for_beside_a_sitemap():
    site = Site({"/sitemap.xml": urlset(A), "/llms.txt": LLMS})
    assert urls(read(site)) == [A] and f"{ROOT}/llms.txt" not in site.calls


@pytest.mark.parametrize("body", [f"<!DOCTYPE html><p>[a]({A})</p>", f"\n <html>[a]({A})", b"", "링크가 없는 글",
                                  b"\x89PNG\x00" + f"[a]({A})".encode(), RuntimeError("boom")])
def test_an_answer_that_is_no_llms_txt_gives_nothing(body):
    listing = read({"/llms.txt": body})
    assert listing.entries == () and not listing.from_llms and listing.warnings == ("사이트맵을 찾지 못했습니다.",)


def test_a_huge_llms_txt_is_cut_and_the_limits_hold():
    line = f"- [글]({ROOT}/{{}}): 설명\n"
    listing = read({"/llms.txt": "".join(line.format(i) for i in range(60_000))})
    assert 1000 < len(listing.entries) < 60_000 and listing.truncated and "bytes" in listing.limits
    listing = read({"/llms.txt": "".join(line.format(i) for i in range(20))}, limit=5)
    assert len(listing.entries) == 5 and listing.from_llms and "addresses" in listing.limits
    seen = []
    listing = read({"/llms.txt": LLMS}, enough=lambda url: seen.append(url) or len(seen) == 2)
    assert len(listing.entries) == 2


@pytest.mark.parametrize("filler", ["[", "[a](", "[a](x(", "[a](/b): ", "(" * 50 + "[a", "[a](/" + "b" * 2500])
def test_llms_links_take_bounded_time(filler):
    from local_crawler.site_map_reader import llms_links

    started = time.perf_counter()
    list(llms_links((filler * (1_000_000 // len(filler))).encode(), ROOT + "/llms.txt"))
    assert time.perf_counter() - started < 10


# --- looking for files nobody announced ---

def test_a_slow_pace_leaves_no_time_to_guess():
    site = Site({"/sitemap.xml": urlset(A), "/llms.txt": LLMS})
    listing = read(site, delay=15.0, timeout_seconds=51.0)
    assert site.calls == [] and listing.truncated
    assert all(path in listing.warnings[0] for path in GUESSES) and "/llms.txt" in listing.warnings[1]
    # What robots.txt names is no guess: it is read at any pace.
    assert urls(read(site, delay=15.0, timeout_seconds=51.0, robots_sitemaps=["/sitemap.xml"])) == [A]


def test_a_hanging_guess_costs_only_the_allowance():
    asked = []

    async def fetch(url):
        asked.append(url.removeprefix(ROOT))
        if url.endswith("-index.xml"):
            await asyncio.sleep(30)
        if url.endswith("llms.txt"):
            return SimpleNamespace(url=url, content=LLMS.encode(), content_type="")
        raise ValueError("404")

    started = time.monotonic()
    listing = asyncio.run(read_sitemaps(fetch, ROOT, timeout_seconds=5.0))
    assert time.monotonic() - started < 3 and asked == [*GUESSES[:3], "/llms.txt"] and listing.from_llms
    assert listing.warnings[0].endswith(", ".join(GUESSES[2:]))


def test_the_files_of_a_guessed_index_have_the_whole_time():
    async def fetch(url):
        if url.endswith("/u.xml"):
            await asyncio.sleep(0.8)
        body = index("/u.xml") if url.endswith("/sitemap.xml") else urlset(A)
        return SimpleNamespace(url=url, content=body.encode(), content_type="")

    assert urls(asyncio.run(read_sitemaps(fetch, ROOT, timeout_seconds=3.0))) == [A]
