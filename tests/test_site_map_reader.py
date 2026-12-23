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
    "bare ampersand": f"<urlset><url><loc>{A}</loc></url><url><loc>{B}?x=1&y=2</loc></url></urlset>",
    "unknown entity": f"<urlset><url><loc>{A}</loc></url>&nbsp;</urlset>",
    "control char": f"<urlset><url><loc>{A}</loc></url>\x01</urlset>",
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


def test_failed_declared_sitemap_falls_back():
    listing = read({"/sitemap.xml": urlset(A)}, robots_sitemaps=["/gone.xml"])
    assert urls(listing) == [A] and listing.truncated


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
