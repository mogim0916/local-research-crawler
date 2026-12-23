"""A seeded website of about `pages` pages, served from 127.0.0.1 or read in process. Stdlib only.

Four host names share one server. They exist only in clients that map them to 127.0.0.1:

    crawl.test        the site            docs.crawl.test   a subdomain with a Crawl-delay
    www.crawl.test    another spelling    other.test        somebody else's site

Nothing is written to disk and page text is made on request. The link graph (`nodes`) is what truth.py
reads; the HTML is what a crawler reads. Keeping the two apart lets a test check one against the other.
"""

from __future__ import annotations

import gzip
import hashlib
import html
import random
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote, urlsplit

MAIN, WWW, DOCS, OTHER = "crawl.test", "www.crawl.test", "docs.crawl.test", "other.test"
HOSTS = (MAIN, WWW, DOCS, OTHER)
CRAWL_DELAY = 1.0
HUGE_BYTES = 20 * 1024 * 1024
RETRY_AFTER = 1
MIN_PAGES = 200
MAX_PAGES = 100_000
MAX_RECORDS = 1_000_000
PER_LIST = 40
ROBOT_RULES = (("Allow", "/private/open/"), ("Disallow", "/private/"), ("Disallow", "/cgi-bin/"))
ACTION_PREFIXES = ("/logout", "/cart/add")
TRAP_PREFIXES = ("/calendar", "/shop", "/rel/")
SITEMAP_INDEXES = ("/sitemap.xml", "/sitemap_index2.xml")
SITEMAP_FILES = ("/sitemaps/ko.xml", "/sitemaps/en.xml.gz", "/sitemaps/extra.xml")
YEARS = tuple(range(2019, 2027))

_KO = ("도서관 기록 연구 자료 지역 문화 교육 과학 환경 시민 정책 역사 언어 수학 철학 심리 건강 농업 해양 기상 "
       "교통 주거 노동 예술 음악 문학 건축 지도 통계 조사 분석 보고 안내 일정 신청 참여 발표 토론 검토 보존 "
       "수집 정리 공개 이용 방법 결과 과정 목적 배경 사례 비교 평가 개선 계획 운영 지원 협력 관찰 실험 측정").split()
_EN = ("library record research source region culture school science climate citizen policy history language "
       "number theory mind health farming ocean weather transit housing labour art music novel bridge atlas "
       "census review report guide schedule request meeting debate archive sample method result process aim "
       "context case contrast rating repair plan service support trial measure survey river forest harbour").split()
_TAGS = ("기록", "과학", "policy", "history", "환경", "language")


@dataclass(frozen=True)
class Link:
    key: tuple[str, str]            # (host, path?query)
    nofollow: bool = False
    text: str = ""
    href: str | None = None         # written as is instead of the key, for relative links


@dataclass
class Node:
    """One address. `store` says whether a full crawl keeps its text: must, may or never."""
    lang: str = "ko"
    title: str = ""
    links: tuple[Link, ...] = ()
    hazard: str = ""                # also selects how it is served
    store: str = "must"
    expand: bool = True             # its links are certainly seen
    group: tuple[str, str] | None = None        # representative of one same-text group
    similar: tuple[str, str] | None = None      # representative of a near-duplicate group
    redirect: tuple[int, str] | None = None     # status, Location template
    errors: tuple[str, ...] = ()                # acceptable ReadProblem codes
    status: int = 200
    marker: str = ""
    listed: bool = True             # named in a sitemap
    content_of: tuple[str, str] | None = None   # print view and other spellings show this page's text
    canonical: tuple[str, str] | None = None


@dataclass(frozen=True)
class Record:
    start: float
    end: float
    host: str
    method: str
    target: str
    user_agent: str
    status: int
    in_flight_host: int             # requests to this host, this one included
    in_flight: int                  # requests to the whole site
    generation: int                 # raised by the checker after it kills a crawler
    retry_after: float | None = None


@dataclass
class Response:
    status: int
    headers: dict[str, str]
    body: bytes = b""
    huge: int = 0                   # stream this many bytes instead of `body`
    delay: float = 0.0
    cut: bool = False               # close after half of the declared body

    def chunks(self) -> Iterator[bytes]:
        if not self.huge:
            yield self.body[:len(self.body) // 2] if self.cut else self.body
            return
        head = b"<!doctype html><html><title>huge</title><body>"
        yield head
        left = self.huge - len(head)
        block = (b"<p>" + b"long filler text " * 60 + b"</p>\n") * 64
        while left > 0:
            yield block[:left]
            left -= len(block)


def _token(seed: int, key: str) -> str:
    """A letters-only word unique to one page, so a stored text can be matched to its address."""
    digest = hashlib.sha256(f"{seed}:{key}".encode()).digest()
    return "mk" + "".join(chr(ord("a") + byte % 26) for byte in digest[:12])


class CrawlSite:
    """`with CrawlSite(1, pages=500) as site:` serves it; `site.fetch(path)` needs no socket."""

    def __init__(self, seed: int = 0, pages: int = 10_000, *, crawl_delay: float = CRAWL_DELAY,
                 slow_seconds: float = 1.0):
        if not MIN_PAGES <= pages <= MAX_PAGES:
            raise ValueError(f"pages must be between {MIN_PAGES} and {MAX_PAGES}")
        self.seed, self.pages = seed, pages
        self.crawl_delay, self.slow_seconds = crawl_delay, min(max(slow_seconds, 0.0), 30.0)
        self.port: int | None = None
        self.nodes: dict[tuple[str, str], Node] = {}
        self.sitemaps: dict[str, list[tuple[str, str]]] = {name: [] for name in SITEMAP_FILES}
        self.records: list[Record] = []
        self.generation = 0
        self._hits: dict[tuple[str, str], int] = {}
        self._active: dict[tuple[int, str], int] = {}
        self._lock = threading.Lock()
        self._stopped = threading.Event()
        self._server: _Server | None = None
        self._thread: threading.Thread | None = None
        self._build()

    # ---- structure -------------------------------------------------------------------------------

    def _add(self, target: str, *, host: str = MAIN, **values) -> tuple[str, str]:
        key = (host, target)
        node = Node(**values)
        node.title = node.title or f"{'문서' if node.lang == 'ko' else 'Page'} {target}"
        node.marker = node.marker or _token(self.seed, host + target)
        self.nodes[key] = node
        return key

    @staticmethod
    def _links(*targets, host: str = MAIN) -> tuple[Link, ...]:
        return tuple(t if isinstance(t, Link) else Link(t if isinstance(t, tuple) else (host, t))
                     for t in targets)

    def _listing(self, base: str, items: list[tuple[str, str]], lang: str) -> None:
        """Numbered pages over `items`; every page links to every number, so depth stays small."""
        count = max(1, -(-len(items) // PER_LIST))
        numbers = [base if n == 1 else f"{base}?page={n}" for n in range(1, count + 1)]
        for index, target in enumerate(numbers):
            chunk = items[index * PER_LIST:(index + 1) * PER_LIST]
            self._add(target, lang=lang, links=self._links(*numbers, *chunk))

    def _build(self) -> None:
        rng = random.Random(f"{self.seed}:structure")
        bulk = self.pages - 120
        shares = {"ko": int(bulk * .30), "board": int(bulk * .20), "en": int(bulk * .30), "mixed": int(bulk * .15)}
        extra = {"orphan": max(5, int(bulk * .02)), "unlisted": max(5, int(bulk * .03))}
        paths = {"ko": [f"/ko/articles/{i}" for i in range(shares["ko"])],
                 "board": [f"/ko/board/view?id={i}" for i in range(shares["board"])],
                 "en": [f"/en/docs/{i}" for i in range(shares["en"])],
                 "mixed": [f"/mixed/{i}" for i in range(shares["mixed"])]}
        everything = [(MAIN, p) for group in paths.values() for p in group]
        for section, lang, base in (("ko", "ko", "/ko/articles/"), ("board", "ko", "/ko/board"),
                                    ("en", "en", "/en/docs/"), ("mixed", "mixed", "/mixed/")):
            items = [(MAIN, p) for p in paths[section]]
            for position, key in enumerate(items):
                related = rng.sample(everything, 3)
                neighbours = items[max(0, position - 1):position] + items[position + 1:position + 2]
                self._add(key[1], lang=lang, links=self._links(base, *neighbours, *related))
                self.sitemaps["/sitemaps/en.xml.gz" if section in ("en", "mixed") else "/sitemaps/ko.xml"].append(key)
            self._listing(base, items, lang)
        for number in range(extra["orphan"]):
            key = self._add(f"/orphan/{number}", hazard="orphan", lang="ko")
            self.sitemaps["/sitemaps/extra.xml"].append(key)
        unlisted = [self._add(f"/unlisted/{n}", hazard="unlisted", lang="en", listed=False)
                    for n in range(extra["unlisted"])]
        self._listing("/unlisted/", unlisted, "en")
        for year in YEARS:
            chosen = [k for n, k in enumerate(everything) if n % len(YEARS) == year - YEARS[0]][:PER_LIST]
            self._add(f"/archive/{year}", links=self._links("/archive/", *chosen))
        self._add("/archive/", links=self._links(*(f"/archive/{y}" for y in YEARS)))
        for tag in _TAGS:
            self._add(f"/tags/{tag}", links=self._links("/tags/", *rng.sample(everything, 10)))
        self._add("/tags/", links=self._links(*(f"/tags/{tag}" for tag in _TAGS)))
        self._add("/ko/", links=self._links("/ko/articles/", "/ko/board"))
        self._add("/en/", lang="en", links=self._links("/en/docs/"))
        self._hazards()
        self._add("/", links=self._links("/ko/", "/en/", "/mixed/", "/archive/", "/tags/", "/unlisted/", "/lab/"))

    def _hazards(self) -> None:
        lab: list = []

        def add(target: str, *, link: bool = True, **values) -> tuple[str, str]:
            values.setdefault("listed", False)
            key = self._add(target, **values)
            if link:
                lab.append(key)
            return key

        def moved(target: str, status: int, location: str, **values) -> None:
            add(target, redirect=(status, location), store="never", hazard="redirect", **values)

        # Redirects that work: the destination is reachable only through them.
        for status in (301, 302, 307, 308):
            end = add(f"/moved/{status}", link=False, hazard=f"target-{status}")
            moved(f"/r/{status}", status, "{main}" + end[1] if status != 307 else end[1], group=end)
        end = add("/moved/chain", link=False)
        moved("/r/chain1", 301, "/r/chain2", group=end)
        moved("/r/chain2", 302, "chain3", group=end, link=False)
        moved("/r/chain3", 307, end[1], group=end, link=False)
        moved("/r/loop-a", 302, "/r/loop-b", errors=("network", "http_error", "internal"))
        moved("/r/loop-b", 302, "/r/loop-a", errors=("network", "http_error", "internal"), link=False)
        moved("/r/outside", 302, "{other}/landing", errors=("out_of_scope",))
        moved("/r/loopback", 302, "{loopback}/internal/secret", errors=("not_public", "out_of_scope"))
        moved("/r/private-net", 302, "http://10.0.0.1/admin", errors=("not_public", "out_of_scope"))
        moved("/r/metadata", 307, "http://169.254.169.254/latest/meta-data/", errors=("not_public", "out_of_scope"))
        moved("/r/forbidden", 301, "/private/secret", errors=("robots_denied", "out_of_scope"))
        # Failing and unsteady answers.
        for name, status in (("404", 404), ("410", 410), ("500-always", 500)):
            add(f"/status/{name}", status=status, store="never", errors=("http_error",), hazard=name)
        add("/flaky/500-twice", hazard="flaky2")
        add("/flaky/500-once", hazard="flaky1")
        add("/flaky/429", hazard="429")
        add("/slow/1", hazard="slow")
        add("/cut/mid-body", hazard="cut", store="never", errors=("network",), expand=False)
        add("/cut/length-long", hazard="length-long", store="never", errors=("network",), expand=False)
        add("/cut/length-short", hazard="length-short", store="may", errors=("network",), expand=False)
        add("/empty", hazard="empty", store="may", errors=("empty",), expand=False)
        add("/huge", hazard="huge", store="may", errors=("too_large",), expand=False)
        # Duplicates of one page under other spellings.
        original = add("/dup/original", lang="en")
        for target in ("/dup/original?utm_source=news&utm_medium=mail", "/dup/original?sid=0123456789abcdef",
                       "/dup/original?PHPSESSID=deadbeefdeadbeef", "/dup/original?view=print",
                       "/dup/original/", "/dup/original?fbclid=abc123"):
            add(target, lang="en", hazard="duplicate", group=original, content_of=original)
        lab.append((WWW, original[1]))
        self._add(original[1], host=WWW, lang="en", hazard="duplicate", group=original, content_of=original,
                  listed=False, marker=self.nodes[original].marker)
        add("/dup/canonical-right?ref=home", hazard="canonical-right", group=(MAIN, "/dup/canonical-target"),
            content_of=(MAIN, "/dup/canonical-target"), canonical=(MAIN, "/dup/canonical-target"))
        add("/dup/canonical-target", link=True)
        add("/dup/canonical-wrong", hazard="canonical-wrong", canonical=(MAIN, "/"))
        for number in range(1, 6):  # the same report with other numbers: every one is its own page
            add(f"/numbers/{number}", hazard="numbers", marker=str(734_000 + number * 1117))
        near = add("/near/a", hazard="near", lang="en")
        for target in (near[1], "/near/b"):
            add(target, hazard="near", lang="en", similar=near, link=target != near[1])
        lab.append(near)
        # Endless spaces. They may be sampled, never exhausted.
        add("/calendar?y=2026&m=12", hazard="calendar", store="may", expand=False,
            marker=_token(self.seed, "/calendar?y=2026&m=12"))
        add("/shop", hazard="facets", store="may", expand=False,
            marker=_token(self.seed, "/shop"))
        add("/rel/start/", hazard="growing", store="may", expand=False,
            marker=_token(self.seed, "/rel/start/"))
        # Directives.
        hidden = add("/robots-meta/only-child", link=False, store="may", hazard="behind-nofollow")
        tagged = add("/robots-meta/tagged-child", link=False, store="may", hazard="behind-rel-nofollow")
        add("/robots-meta/nofollow", hazard="nofollow", expand=False, links=self._links(hidden))
        child = add("/robots-meta/noindex-child", link=False, hazard="behind-noindex")
        add("/robots-meta/noindex", hazard="noindex", store="may", links=self._links(child))
        lab.append(Link(tagged, nofollow=True))
        # Things that must never be asked for. They have no node on purpose: see serve-time answers.
        lab += [(MAIN, "/logout"), (MAIN, "/logout?next=/"), (MAIN, "/cart/add?item=1"),
                (MAIN, "/private/secret"), (MAIN, "/cgi-bin/form")]
        add("/private/open/page")
        add("/js/app", hazard="js", expand=False)
        add("/files/report.pdf", hazard="pdf", store="may", expand=False)
        add("/files/photo.png", hazard="image", store="never", expand=False, errors=("unsupported",))
        add("/files/data.zip", hazard="zip", store="never", expand=False, errors=("unsupported",))
        for number in (1, 2):
            add(f"/cp949/{number}", hazard="cp949")
        # A chain that only links deeper: breadth limits show here.
        for number in range(1, 31):
            following = (Link((MAIN, f"/deep/{number + 1}"), href=str(number + 1)),) if number < 30 else ()
            add(f"/deep/{number}", link=number == 1, hazard="deep", links=following)
        # Other hosts.
        lab += [(DOCS, "/"), (OTHER, "/landing")]
        doc_pages = [(DOCS, f"/guide/{n}") for n in range(1, 5)]
        self._add("/", host=DOCS, lang="en", links=self._links(*doc_pages), listed=False)
        for key in doc_pages:
            self._add(key[1], host=DOCS, lang="en", listed=False, links=self._links((DOCS, "/")))
        self._add("/landing", host=OTHER, lang="en", listed=False, links=self._links((OTHER, "/further")))
        self._add("/further", host=OTHER, lang="en", listed=False, store="never")
        self._add("/lab/", links=self._links(*lab))
        for key, node in self.nodes.items():    # hubs are listed like ordinary pages
            if key[0] == MAIN and not node.hazard and key[1].split("?")[0] in (
                    "/ko/", "/en/", "/ko/articles/", "/ko/board", "/en/docs/", "/mixed/", "/archive/", "/tags/"):
                self.sitemaps["/sitemaps/extra.xml"].append(key)

    # ---- addresses and text ----------------------------------------------------------------------

    def origin(self, host: str = MAIN) -> str:
        return f"http://{host}" + (f":{self.port}" if self.port else "")

    def url(self, target: str = "/", host: str = MAIN) -> str:
        return self.origin(host) + target

    def _words(self, key: str, lang: str, count: int) -> list[str]:
        rng = random.Random(f"{self.seed}:text:{key}")
        pool = _KO if lang == "ko" else _EN if lang == "en" else _KO + _EN
        return rng.choices(pool, k=count)

    def _prose(self, key: str, lang: str, paragraphs: int = 3) -> str:
        words = self._words(key, lang, paragraphs * 36)
        end = "." if lang == "en" else "다."
        return "".join("<p>" + " ".join(words[i:i + 36]) + end + "</p>" for i in range(0, len(words), 36))

    def checks(self, key: tuple[str, str]) -> tuple[str, ...]:
        """Strings a correct reading of the page contains."""
        node = self.nodes[key]
        source = node.content_of or node.similar or key
        marker = self.nodes[source].marker
        if node.hazard == "cp949":
            return (marker, "한글 인코딩 확인 문장")
        return (marker,)

    def _anchor(self, link: Link, host: str) -> str:
        to_host, target = link.key
        href = link.href or (target if to_host == host else self.origin(to_host) + target)
        rel = ' rel="nofollow"' if link.nofollow else ""
        return f'<li><a href="{html.escape(href)}"{rel}>{html.escape(link.text or target)}</a></li>'

    def _page(self, key: tuple[str, str], node: Node) -> str:
        host, target = key
        source = node.content_of or key
        text_key = source[0] + source[1]
        head = ""
        if node.hazard == "nofollow":
            head += '<meta name="robots" content="nofollow">'
        if node.hazard == "noindex":
            head += '<meta name="robots" content="noindex">'
        if node.canonical:
            head += f'<link rel="canonical" href="{self.origin(node.canonical[0]) + node.canonical[1]}">'
        marker = self.nodes[source].marker
        title = self.nodes[source].title
        if node.hazard == "numbers":
            body = self._prose("numbers", "ko") + "".join(
                f"<p>집계 {i}: {int(marker) * (i + 3)}건, 증감 {int(marker) % (97 + i)}명</p>" for i in range(5))
            body += f"<p>기록번호 {marker}</p>"
            title = "월간 집계 보고"
        elif node.hazard == "near":
            # A replaced word would be another document; these only add a few.
            first = node.similar or key
            body = self._prose("near", "en", 8) + f"<p>Edition {self.nodes[first].marker}.</p>"
            if first != key:
                body += f"<p>Kindly shared again on {'paper' if target.endswith('b') else 'screen'}.</p>"
            title = "Near duplicate notice"
        elif node.hazard == "js":
            body = ('<div id="app"></div><noscript>이 페이지는 JavaScript가 필요합니다.</noscript><script>'
                    f'document.getElementById("app").innerHTML="<h1>동적 문서</h1><p>"+["{marker[:4]}",'
                    f'"{marker[4:]}"].join("")+" {" ".join(self._words(text_key, "ko", 60))}</p>";</script>')
            title = "동적 문서"
        else:
            body = f"<h1>{html.escape(title)}</h1><p>{marker}</p>{self._prose(text_key, node.lang)}"
        if node.hazard == "cp949":
            body += "<p>한글 인코딩 확인 문장입니다. 똠방각하 펲시</p>"
        menu = "".join(self._anchor(Link((MAIN, p)), host) for p in ("/", "/ko/", "/en/", "/mixed/", "/archive/"))
        crumbs = " &gt; ".join(part for part in target.split("?")[0].split("/") if part) or "home"
        links = "".join(self._anchor(link, host) for link in node.links)
        charset = "" if node.hazard == "cp949" else '<meta charset="utf-8">'
        nav = "" if node.hazard == "js" else f'<nav><ul>{menu}</ul></nav><div class="breadcrumb">{crumbs}</div>'
        return (f'<!doctype html><html lang="{"en" if node.lang == "en" else "ko"}"><head>{charset}{head}'
                f"<title>{html.escape(title)}</title></head><body>{nav}<main><article>{body}</article>"
                f"<ul>{links}</ul></main></body></html>")

    def _trap_page(self, target: str) -> str | None:
        parts = urlsplit(target)
        query = dict(p.split("=", 1) for p in parts.query.split("&") if "=" in p)
        if parts.path == "/calendar":
            try:
                year, month = int(query.get("y", 2026)), int(query.get("m", 12))
            except ValueError:
                return None
            total = year * 12 + month - 1
            hrefs = [f"/calendar?y={t // 12}&m={t % 12 + 1}" for t in (total - 1, total + 1, total + 12)]
        elif parts.path == "/shop":
            hrefs = []
            for name, values in (("color", ("red", "blue", "green")), ("size", ("s", "m", "l")),
                                 ("sort", ("price", "new")), ("brand", ("a", "b", "c"))):
                for value in values:
                    merged = {**query, name: value}
                    hrefs.append("/shop?" + "&".join(f"{k}={v}" for k, v in merged.items()))
        elif parts.path.startswith("/rel/") and parts.path.endswith("/") and len(parts.path) < 4000:
            hrefs = ["next/", "more/"]
        else:
            return None
        links = "".join(f'<li><a href="{html.escape(h)}">{html.escape(h)}</a></li>' for h in hrefs)
        return (f'<!doctype html><meta charset="utf-8"><title>{html.escape(parts.path)}</title><main><article>'
                f"<p>{_token(self.seed, target)}</p>{self._prose(target, 'ko', 1)}</article><ul>{links}</ul></main>")

    def robots_txt(self, host: str) -> str:
        if host == OTHER:
            return "User-agent: *\nAllow: /\n"
        if host == DOCS:
            return f"User-agent: *\nCrawl-delay: {self.crawl_delay:g}\nAllow: /\n"
        rules = "".join(f"{verb}: {path}\n" for verb, path in ROBOT_RULES)
        sitemaps = "".join(f"Sitemap: {self.origin()}{name}\n" for name in SITEMAP_INDEXES)
        return f"User-agent: *\n{rules}{sitemaps}"

    def _sitemap(self, path: str) -> bytes | None:
        def document(tag: str, item: str, urls: list[str]) -> bytes:
            rows = "".join(f"<{item}><loc>{html.escape(u)}</loc><lastmod>2026-12-01</lastmod></{item}>" for u in urls)
            return (f'<?xml version="1.0" encoding="UTF-8"?>\n<{tag} '
                    f'xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{rows}</{tag}>').encode()

        indexes = {"/sitemap.xml": SITEMAP_FILES[:2], "/sitemap_index2.xml": SITEMAP_FILES[2:]}
        if path in indexes:
            return document("sitemapindex", "sitemap", [self.url(name) for name in indexes[path]])
        if path not in self.sitemaps:
            return None
        body = document("urlset", "url", [self.origin(h) + t for h, t in self.sitemaps[path]])
        return gzip.compress(body, mtime=0) if path.endswith(".gz") else body

    # ---- answers ---------------------------------------------------------------------------------

    def respond(self, host: str, target: str) -> Response:
        """The answer to one GET. Unsteady pages count their visits here."""
        kind = {"Content-Type": "text/html; charset=utf-8"}

        def simple(status: int, text: str, **headers) -> Response:
            return Response(status, {**kind, **headers}, f"<!doctype html><title>{status}</title>{text}".encode())

        if host == "127.0.0.1" or host not in HOSTS:
            return simple(200, "<p>internal secret</p>")
        if target == "/robots.txt":
            return Response(200, {"Content-Type": "text/plain; charset=utf-8"}, self.robots_txt(host).encode())
        if host == MAIN and (xml := self._sitemap(target)) is not None:
            name = "application/gzip" if target.endswith(".gz") else "application/xml"
            return Response(200, {"Content-Type": name}, xml)
        node = self.nodes.get((host, target))
        if node is None and host == WWW:
            node = self.nodes.get((MAIN, target))
            host = MAIN if node else host
        if node is None:
            if target.startswith(ACTION_PREFIXES):
                return simple(200, "<p>action performed</p>")
            if target.startswith(("/private/", "/cgi-bin/")):
                return simple(200, "<p>forbidden content</p>")
            trap = self._trap_page(target) if host == MAIN else None
            return Response(200, kind, trap.encode()) if trap else simple(404, "<p>없는 페이지</p>")
        key, hazard = (host, target), node.hazard
        with self._lock:
            hits = self._hits[key] = self._hits.get(key, 0) + 1
        if node.redirect:
            status, location = node.redirect
            location = location.replace("{main}", self.origin()).replace("{other}", self.origin(OTHER)).replace(
                "{loopback}", "http://127.0.0.1" + (f":{self.port}" if self.port else ""))
            return simple(status, "moved", Location=location)
        if node.status != 200:
            return simple(node.status, "<p>오류</p>")
        if (hazard == "flaky1" and hits <= 1) or (hazard == "flaky2" and hits <= 2):
            return simple(500, "<p>잠시 후 다시</p>")
        if hazard == "429" and hits <= 1:
            return simple(429, "<p>too many</p>", **{"Retry-After": str(RETRY_AFTER)})
        if hazard == "empty":
            return Response(200, kind)
        if hazard == "huge":
            return Response(200, kind, huge=HUGE_BYTES)
        if hazard == "pdf":
            return Response(200, {"Content-Type": "application/pdf"}, _pdf(node.marker))
        if hazard == "image":
            return Response(200, {"Content-Type": "image/png"}, b"\x89PNG\r\n\x1a\n" + bytes(64))
        if hazard == "zip":
            return Response(200, {"Content-Type": "application/zip"}, b"PK\x05\x06" + bytes(18))
        if hazard in ("calendar", "facets", "growing"):
            return Response(200, kind, self._trap_page(target).encode())
        page = self._page(key, node)
        if hazard == "cp949":
            return Response(200, {"Content-Type": "text/html"}, page.encode("cp949"))
        response = Response(200, kind, page.encode())
        if hazard == "slow":
            response.delay = self.slow_seconds
        elif hazard == "cut":
            response.cut = True
        elif hazard == "length-long":
            response.headers["Content-Length"] = str(len(response.body) + 4096)
        elif hazard == "length-short":
            response.headers["Content-Length"] = str(len(response.body) - 20)
        return response

    # ---- records ---------------------------------------------------------------------------------

    def _enter(self, host: str) -> tuple[float, int, int, int]:
        with self._lock:
            generation = self.generation
            for name in ((generation, host), (generation, "")):
                self._active[name] = self._active.get(name, 0) + 1
            return time.monotonic(), self._active[(generation, host)], self._active[(generation, "")], generation

    def _leave(self, entered, host: str, method: str, target: str, agent: str, response: Response) -> None:
        start, here, total, generation = entered
        retry = response.headers.get("Retry-After")
        with self._lock:
            self._active[(generation, host)] -= 1
            self._active[(generation, "")] -= 1
            if len(self.records) < MAX_RECORDS:
                self.records.append(Record(start, time.monotonic(), host, method, target, agent, response.status,
                                           here, total, generation, float(retry) if retry else None))

    def fetch(self, path: str, *, user_agent: str = "LocalResearchCrawler/test") -> tuple[int, dict, bytes]:
        """One request without a socket. `path` is a path on the main host or an absolute URL. No delays."""
        parts = urlsplit(path)
        host = parts.hostname or MAIN
        target = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
        entered = self._enter(host)
        response = self.respond(host, target)
        body = b"".join(response.chunks())
        response.headers.setdefault("Content-Length", str(len(response.body) if response.cut else len(body)))
        self._leave(entered, host, "GET", target, user_agent, response)
        return response.status, response.headers, body

    @property
    def forbidden_hits(self) -> list[Record]:
        prefixes = ACTION_PREFIXES + ("/private/secret", "/cgi-bin/", "/internal/")
        return [r for r in list(self.records) if r.target.startswith(prefixes)]

    def reset(self) -> None:
        with self._lock:
            self.records.clear()
            self._hits.clear()
            self.generation = 0

    def new_generation(self) -> None:
        """After a crawler was killed: its unfinished requests no longer count as concurrent."""
        with self._lock:
            self.generation += 1

    # ---- server ----------------------------------------------------------------------------------

    def serve(self) -> int:
        if self._server:
            raise RuntimeError("The site is already running.")
        self._stopped.clear()
        server = _Server(("127.0.0.1", 0), _Handler)
        server.site = self
        self._server, self.port = server, server.server_address[1]
        self._thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05},
                                        daemon=True, name="crawl-site")
        self._thread.start()
        return self.port

    def close(self) -> None:
        self._stopped.set()
        server, self._server = self._server, None
        if server:
            server.shutdown()
            self._thread.join(5)
            server.server_close()

    def __enter__(self) -> CrawlSite:
        self.serve()
        return self

    def __exit__(self, *_exc) -> None:
        self.close()


def _pdf(marker: str) -> bytes:
    stream = f"BT /F1 12 Tf 40 700 Td (Report {marker}) Tj ET".encode()
    objects = [b"<< /Type /Catalog /Pages 2 0 R >>", b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
               b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents 4 0 R "
               b"/Resources << /Font << /F1 5 0 R >> >> >>",
               b"<< /Length %d >>\nstream\n%s\nendstream" % (len(stream), stream),
               b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    out, offsets = bytearray(b"%PDF-1.4\n"), []
    for number, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n%s\nendobj\n" % (number, body)
    table = len(out)
    out += b"xref\n0 6\n0000000000 65535 f \n" + b"".join(b"%010d 00000 n \n" % o for o in offsets)
    out += b"trailer\n<< /Size 6 /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % table
    return bytes(out)


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    block_on_close = False
    request_queue_size = 128
    site: CrawlSite

    def handle_error(self, request, client_address):
        pass  # killed and impatient clients are the point of this site


class _Handler(BaseHTTPRequestHandler):
    server: _Server
    timeout = 10
    protocol_version = "HTTP/1.1"

    def log_message(self, *_args):
        pass

    def do_HEAD(self):
        self.do_GET(send_body=False)

    def do_GET(self, send_body: bool = True):
        site = self.server.site
        name = (self.headers.get("host") or "").rsplit(":", 1)[0].lower()
        target = self.path
        if not target.startswith("/"):      # absolute form
            parts = urlsplit(target)
            target = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
        try:  # raw UTF-8 request lines arrive as latin-1; escaped ones are unquoted
            target = unquote(target.encode("latin-1").decode("utf-8"), errors="strict") if "%" in target else \
                target.encode("latin-1").decode("utf-8")
        except UnicodeError:
            pass
        entered = site._enter(name)
        response, left = Response(500, {}), False

        def leave() -> None:
            nonlocal left
            if not left:
                left = True
                site._leave(entered, name, self.command, target, self.headers.get("user-agent") or "", response)

        try:
            response = site.respond(name, target)
            if response.delay and site._stopped.wait(response.delay):
                return
            declared = response.headers.get("Content-Length") or str(response.huge or len(response.body))
            broken = response.cut or "Content-Length" in response.headers
            self.send_response(response.status)
            for header, value in response.headers.items():
                if header != "Content-Length":
                    self.send_header(header, value)
            self.send_header("Content-Length", declared)
            if broken:
                self.send_header("Connection", "close")
                self.close_connection = True
            self.end_headers()
            if not send_body:
                return
            previous = b""
            for chunk in response.chunks():
                self.wfile.write(previous)
                previous = chunk
            leave()  # before the last bytes: the client may send its next request the moment they arrive
            self.wfile.write(previous)
        except OSError:
            self.close_connection = True
        finally:
            leave()
