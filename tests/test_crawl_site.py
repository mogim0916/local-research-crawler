"""The test site is deterministic, its truth agrees with a plain crawler, and the audit sees violations."""

from __future__ import annotations

import dataclasses
import gzip
import http.client
import importlib.util
import json
import re
import sys
import textwrap
import time
from collections import deque
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urljoin, urlsplit

import pytest
from protego import Protego

from local_crawler.crawl_contract import CrawlRequest, ReadOptions

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tests.crawl_site.site import (DOCS, HUGE_BYTES, MAIN, OTHER, WWW, CrawlSite, Record)  # noqa: E402
from tests.crawl_site.truth import audit, compare, expected, normalize, refusal  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]


class Page(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links, self.text, self.robots, self.canonical, self.inside = [], [], "", None, False

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        self.inside = self.inside or tag == "article"
        if tag == "a" and a.get("href"):
            self.links.append((a["href"], "nofollow" in (a.get("rel") or "")))
        elif tag == "meta" and a.get("name") == "robots":
            self.robots = a.get("content", "")
        elif tag == "link" and a.get("rel") == "canonical":
            self.canonical = a.get("href")

    def handle_endtag(self, tag):
        self.inside = self.inside and tag != "article"

    def handle_data(self, data):
        if self.inside:
            self.text.append(data)


def reference_crawl(site, options):
    """A small, strict crawler that knows nothing of the graph: HTTP answers and HTML only."""
    results, errors, seen, robots, queued, texts, traps = [], [], {}, {}, deque(), set(), 0

    def key(url):
        url = normalize(url)
        url = re.sub(r"([?&])(utm_\w+|fbclid|sid|PHPSESSID|view)=[^&]*", r"\1", url)
        url = re.sub(r"\?&+", "?", url).rstrip("?&")
        url = url.replace("//www.", "//")
        if options.ignore_query_parameters:
            url = url.split("?")[0]
        return url[:-1] if url.endswith("/") and urlsplit(url).path == "/dup/original/" else url

    def get(url):
        host = urlsplit(url).hostname
        if host not in robots:
            robots[host] = Protego.parse(site.fetch(site.url("/robots.txt", host))[2].decode())
        assert robots[host].can_fetch(url, "LocalResearchCrawler"), url
        return site.fetch(url)

    def push(url, depth, *, seed=False):
        url = url.split("#")[0]
        why = refusal(url, options)
        if (why and not (seed and why in ("outside_start_path", "not_included"))) or key(url) in seen:
            return
        seen[key(url)] = url
        queued.append((url, depth))

    push(options.urls[0], 0, seed=True)
    if options.sitemap != "skip":
        first = get(site.url("/robots.txt"))[2].decode()
        maps = [line.split(": ", 1)[1] for line in first.splitlines() if line.startswith("Sitemap:")]
        while maps:
            body = get(maps.pop(0))[2]
            if body[:2] == b"\x1f\x8b":
                body = gzip.decompress(body)
            locations = [loc.replace("&amp;", "&") for loc in re.findall(r"<loc>(.*?)</loc>", body.decode())]
            if b"<sitemapindex" in body:
                maps += locations
            else:
                for location in locations:
                    push(location, 0)
    while queued and len(results) < options.limit:
        url, depth = queued.popleft()
        if urlsplit(url).path.startswith(("/calendar", "/shop", "/rel/")):
            traps += 1
            if traps > 30:
                continue
        current, code = url, None
        for _hop in range(8):
            for _attempt in range(3):
                status, headers, body = get(current)
                if status == 429:
                    time.sleep(float(headers["Retry-After"]))
                if status not in (429, 500):
                    break
            if status not in (301, 302, 307, 308):
                break
            current = urljoin(current, headers["Location"])
            why = refusal(current, options)
            if why:
                code = {"private_address": "not_public", "robots": "robots_denied"}.get(why, "out_of_scope")
                break
        else:
            code = "network"
        declared = int(headers.get("Content-Length", len(body)))
        kind = headers.get("Content-Type", "")
        if code is None:
            if status >= 400:
                code = "http_error"
            elif len(body) < declared:
                code = "network"
            elif not body:
                code = "empty"
            elif len(body) > 8_000_000:
                code = "too_large"
            elif kind.startswith(("image/", "application/zip")):
                code = "unsupported"
        if code:
            errors.append({"url": url, "code": code})
            continue
        page = Page()
        if kind == "application/pdf":
            text = body.decode("latin-1")
        else:
            text = body.decode("utf-8" if "charset=utf-8" in kind else "cp949", errors="replace")
            page.feed(text)
            # A browser would run the script; joining the two halves is all it does.
            text = " ".join(page.text).replace('","', "").replace('"].join("")+"', "")
            text = text.replace('["', " ")
        signature = re.sub(r"\s+", " ", text)
        if options.deduplicate_similar:
            signature = re.sub(r" ?Kindly shared again on [a-z]+\.", "", signature)
        if "noindex" not in page.robots and signature not in texts:
            texts.add(signature)
            results.append({"url": url, "final_url": current, "markdown": text})
        external = urlsplit(current).hostname == OTHER
        deep = options.max_discovery_depth is not None and depth >= options.max_discovery_depth
        if options.sitemap != "only" and "nofollow" not in page.robots and not external and not deep:
            for href, nofollow in page.links:
                if not nofollow:
                    push(urljoin(current, href), depth + 1)
    return results, errors


@pytest.fixture(scope="module")
def small():
    site = CrawlSite(7, 400, crawl_delay=0.0)
    return site


def request(site, start="/", **options):
    return CrawlRequest("crawl", (site.url(start),), **options)


def test_same_seed_same_site_other_seed_other_text():
    one, two, other = CrawlSite(3, 400), CrawlSite(3, 400), CrawlSite(4, 400)
    assert one.nodes == two.nodes and one.sitemaps == two.sitemaps
    for path in ("/", "/ko/articles/1", "/ko/board/view?id=2", "/sitemaps/en.xml.gz", "/robots.txt", "/numbers/2"):
        assert one.fetch(path)[::2] == two.fetch(path)[::2], path
    assert one.fetch("/en/docs/1")[2] != other.fetch("/en/docs/1")[2]


def test_size_bounds_and_ten_thousand_pages():
    for pages in (0, 199, 100_001):
        with pytest.raises(ValueError):
            CrawlSite(1, pages)
    started = time.monotonic()
    site = CrawlSite(1, 10_000)
    assert 9_700 <= len(site.nodes) <= 10_400
    for number in range(1000):
        assert site.fetch(f"/ko/articles/{number}")[0] == 200
    assert time.monotonic() - started < 10, "building and 1,000 pages must stay far above 500 pages/s"
    markers = [node.marker for node in site.nodes.values() if not node.content_of and node.hazard != "duplicate"]
    assert len(set(markers)) >= len(markers) - 2     # /near/a is registered once, www shares its original


@pytest.mark.parametrize("options", [
    {}, {"sitemap": "skip"}, {"sitemap": "only"}, {"allow_subdomains": True}, {"allow_external_links": True},
    {"ignore_query_parameters": True}, {"deduplicate_similar": False},
    {"sitemap": "skip", "max_discovery_depth": 2}, {"exclude_paths": (r"^/ko/",)},
    {"include_paths": (r"^/en/",)}, {"read": ReadOptions(mode="static")},
], ids=lambda o: ",".join(o) or "defaults")
def test_truth_agrees_with_a_reference_crawl(small, options):
    small.reset()
    job = request(small, **options)
    truth = expected(small, job)
    results, errors = reference_crawl(small, job)
    outcome = compare(truth, results, errors)
    if job.read.mode == "static":
        outcome["wrong_text"] = [u for u in outcome["wrong_text"] if "/js/" not in u]
    for name in ("missing", "repeated", "wrong_text", "unexpected", "missing_errors", "wrong_error_codes"):
        assert outcome[name] == [], name
    assert outcome["over_limit"] == 0
    assert audit(small.records, job, crawl_delay=0.0) == []
    assert small.forbidden_hits == []
    assert len(truth.must) > 5


def test_truth_scope_depth_and_limit(small):
    base = expected(small, request(small))
    url = lambda target, host=MAIN: normalize(small.url(target, host))  # noqa: E731
    for target in ("/orphan/0", "/unlisted/0", "/moved/301", "/private/open/page", "/numbers/5", "/cp949/1"):
        assert url(target) in base.must, target
    assert url("/near/a") in base.must and url("/near/b") not in base.must
    assert {url("/near/a"), url("/near/b")} <= base.groups[url("/near/a")]
    assert url("/dup/original", WWW) in base.groups[url("/dup/original")]
    assert base.must_not[url("/logout")] == "action" and base.must_not[url("/private/secret")] == "robots"
    assert base.must_not[url("/", DOCS)] == "subdomain" and base.must_not[url("/landing", OTHER)] == "external"
    assert base.errors[url("/status/410")].status_code == 410 and base.errors[url("/r/loop-a")].required
    assert base.allowed(small.url("/calendar?y=2090&m=1")) and not base.allowed(small.url("/nowhere"))
    split = expected(small, request(small, deduplicate_similar=False))
    assert url("/near/b") in split.must
    skip = expected(small, request(small, sitemap="skip"))
    assert url("/orphan/0") not in skip.may and url("/unlisted/0") in skip.must
    only = expected(small, request(small, sitemap="only"))
    assert url("/orphan/0") in only.must and url("/unlisted/0") not in only.may
    shallow = expected(small, request(small, sitemap="skip", max_discovery_depth=4))
    assert url("/deep/3") in shallow.must and url("/deep/4") not in shallow.may
    korean = expected(small, request(small, "/ko/"))
    assert all(urlsplit(u).path.startswith("/ko") for u in korean.must) and korean.must_not
    tiny = expected(small, request(small, limit=10))
    assert not tiny.must and tiny.limit == 10
    assert compare(tiny, [{"url": small.url("/"), "markdown": ""}] * 11)["over_limit"] == 1
    with pytest.raises(ValueError):
        expected(small, request(small, "/no-such-start"))


def test_each_hazard_once(small):
    small.reset()
    for status in (301, 302, 307, 308):
        got, headers, _ = small.fetch(f"/r/{status}")
        assert got == status and headers["Location"].endswith(f"/moved/{status}")
    assert [small.fetch(f"/r/chain{n}")[0] for n in (1, 2, 3)] == [301, 302, 307]
    assert small.fetch("/r/loop-b")[1]["Location"] == "/r/loop-a"
    assert small.fetch("/r/outside")[1]["Location"] == small.url("/landing", OTHER)
    for name, address in (("loopback", "127.0.0.1"), ("private-net", "10.0.0.1"), ("metadata", "169.254.169.254")):
        assert address in small.fetch(f"/r/{name}")[1]["Location"]
    assert [small.fetch(f"/status/{n}")[0] for n in ("404", "410", "500-always")] == [404, 410, 500]
    assert [small.fetch("/flaky/500-twice")[0] for _ in range(3)] == [500, 500, 200]
    assert [small.fetch("/flaky/500-once")[0] for _ in range(2)] == [500, 200]
    status, headers, _ = small.fetch("/flaky/429")
    assert status == 429 and headers["Retry-After"] == "1" and small.fetch("/flaky/429")[0] == 200
    assert small.respond(MAIN, "/slow/1").delay == small.slow_seconds > 0
    for path in ("/cut/mid-body", "/cut/length-long"):
        _, headers, body = small.fetch(path)
        assert len(body) < int(headers["Content-Length"]), path
    _, headers, body = small.fetch("/cut/length-short")
    assert len(body) > int(headers["Content-Length"])
    assert small.fetch("/empty")[2] == b""
    assert len(small.fetch("/huge")[2]) == HUGE_BYTES
    _, headers, body = small.fetch("/cp949/1")
    assert "charset" not in headers["Content-Type"] and b"charset" not in body
    assert "한글 인코딩 확인 문장" in body.decode("cp949")
    with pytest.raises(UnicodeDecodeError):
        body.decode("utf-8")
    assert small.fetch("/files/report.pdf")[2].startswith(b"%PDF")
    assert small.fetch("/files/photo.png")[1]["Content-Type"] == "image/png"
    assert small.fetch("/files/data.zip")[2].startswith(b"PK")
    marker = small.checks((MAIN, "/js/app"))[0]
    assert marker.encode() not in small.fetch("/js/app")[2]
    assert b'rel="canonical" href="http://crawl.test/"' in small.fetch("/dup/canonical-wrong")[2]
    one, two = (small.fetch(f"/numbers/{n}")[2].decode() for n in (1, 2))
    digits = lambda t: re.sub(r"\d+", "0", t.split("<main>")[1].split("<ul>")[0])  # noqa: E731
    assert one != two and digits(one) == digits(two)
    assert b"m=1\"" in small.fetch("/calendar?y=2026&m=12")[2] and small.fetch("/calendar?y=x")[0] == 404
    assert small.fetch("/rel/start/next/more/next/")[0] == 200
    assert b"color=red" in small.fetch("/shop?size=s")[2]
    assert b'content="noindex"' in small.fetch("/robots-meta/noindex")[2]
    robots = Protego.parse(small.robots_txt(MAIN))
    assert robots.can_fetch(small.url("/private/open/page"), "x")
    assert not robots.can_fetch(small.url("/private/secret"), "x")
    assert Protego.parse(CrawlSite(1, 200).robots_txt(DOCS)).crawl_delay("x") == 1.0
    assert gzip.decompress(small.fetch("/sitemaps/en.xml.gz")[2]).startswith(b"<?xml")
    before = len(small.forbidden_hits)
    small.fetch("/logout")
    small.fetch("/cart/add?item=1")
    small.fetch("/private/secret")
    assert len(small.forbidden_hits) == before + 3


def test_socket_server_hosts_cut_bodies_and_concurrency():
    with CrawlSite(2, 200, slow_seconds=0.3) as site:
        def get(path, host=MAIN):
            connection = http.client.HTTPConnection("127.0.0.1", site.port, timeout=5)
            connection.request("GET", path, headers={"Host": f"{host}:{site.port}", "User-Agent": "t"})
            return connection, connection.getresponse()

        connection, response = get("/")
        assert response.status == 200 and f"http://docs.crawl.test:{site.port}/".encode() in get("/lab/")[1].read()
        response.read()
        for path in ("/cut/mid-body", "/cut/length-long"):
            with pytest.raises(http.client.IncompleteRead):
                get(path)[1].read()
        assert get("/tags/%EA%B8%B0%EB%A1%9D")[1].status == 200     # an escaped Korean path
        first, second = get("/slow/1"), get("/slow/1")
        first[1].read(), second[1].read()
        assert len(get("/huge")[1].read()) == HUGE_BYTES
        site.records.clear()
        for _ in range(20):
            get("/en/docs/1")[1].read()
        assert max(r.in_flight for r in site.records) == 1, "sequential requests must never look concurrent"
        abandoned, _ = get("/huge")
        abandoned.close()
        started = time.monotonic()
        for number in range(500):
            get(f"/ko/articles/{number % 30}")[1].read()
        assert time.monotonic() - started < 10
    assert not site._thread.is_alive()


def planted(site, host, target, start, **values):
    values = {"end": start + 0.01, "method": "GET", "user_agent": "LocalResearchCrawler/1", "status": 200,
              "in_flight_host": 1, "in_flight": 1, "generation": 0, **values}
    return Record(start=start, host=host, target=target, **values)


def test_audit_catches_planted_violations(small):
    job = request(small, max_concurrency=2)
    robots = [planted(small, MAIN, "/robots.txt", 0.0)]

    def rules(*records, options=job, **more):
        return [v["rule"] for v in audit(robots + list(records), options, **more)]

    assert rules(planted(small, MAIN, "/", 1)) == []
    for host, target, rule in ((MAIN, "/private/secret", "robots"), (MAIN, "/logout", "forbidden_action"),
                               (MAIN, "/cart/add?item=2", "forbidden_action"), (OTHER, "/landing", "external"),
                               (DOCS, "/guide/1", "subdomain")):
        first = [planted(small, host, "/robots.txt", 0.5)] if host != MAIN else []
        assert rules(*first, planted(small, host, target, 1))[-1] == rule, target
    assert rules(planted(small, "127.0.0.1", "/internal/secret", 1)) == ["private_address"]
    assert rules(planted(small, MAIN, "/en/", 1), options=request(small, "/ko/")) == ["outside_start_path"]
    assert rules(planted(small, MAIN, "/ko/1", 1), options=request(small, exclude_paths=("^/ko",))) == ["excluded"]
    assert rules(planted(small, MAIN, "/", 1, user_agent="Mozilla/5.0")) == ["user_agent"]
    assert [v["rule"] for v in audit([planted(small, MAIN, "/", 1)], job)] == ["robots_not_read"]
    assert rules(planted(small, MAIN, "/", 1, in_flight=3)) == ["concurrency"]
    early = planted(small, MAIN, "/flaky/429", 1, status=429, retry_after=1.0)
    assert rules(early, planted(small, MAIN, "/flaky/429", 1.2)) == ["retry_after"]
    assert rules(early, planted(small, MAIN, "/flaky/429", 2.2)) == []
    allowed = request(small, allow_subdomains=True)
    pair = planted(small, DOCS, "/guide/1", 1), planted(small, DOCS, "/guide/2", 1.3)
    pair = planted(small, DOCS, "/robots.txt", 0.5), *pair
    assert rules(*pair, options=allowed) == ["crawl_delay"]
    restarted = dataclasses.replace(pair[2], generation=1)
    assert rules(*pair[:2], restarted, options=allowed) == []
    slow = request(small, delay_seconds=2.0)
    assert rules(planted(small, MAIN, "/", 1), planted(small, MAIN, "/ko/", 2), options=slow) == ["crawl_delay"]
    again = [planted(small, MAIN, "/ko/", n) for n in range(1, 6)]
    assert rules(*again, max_attempts=3) == ["repeated_requests"]
    calendar = [planted(small, MAIN, f"/calendar?y={n}&m=1", n) for n in range(1, 8)]
    assert rules(*calendar, trap_budget=5) == ["trap_runaway"]


def test_compare_reports_missing_repeated_and_wrong_text(small):
    job = request(small)
    truth = expected(small, job)
    original = small.url("/dup/original")
    good = small.checks((MAIN, "/dup/original"))[0]
    outcome = compare(truth, [{"url": original, "markdown": good}, {"url": original + "?view=print", "markdown": good},
                              {"url": small.url("/cp949/1"), "markdown": small.checks((MAIN, "/cp949/1"))[0]},
                              {"url": small.url("/logout"), "markdown": ""}],
                      [{"url": small.url("/status/404"), "code": "timeout"}])
    assert outcome["repeated"] == [normalize(original)]
    assert outcome["wrong_text"] == [normalize(small.url("/cp949/1"))]      # the Korean sentence is lost
    assert outcome["unexpected"] == [normalize(small.url("/logout"))]
    assert outcome["wrong_error_codes"] and normalize(small.url("/status/410")) in outcome["missing_errors"]
    assert normalize(small.url("/orphan/0")) in outcome["missing"]


ADAPTER = """
    import json, sys, time
    from pathlib import Path
    sys.path.insert(0, {tests!r})
    import test_crawl_site as reference
    from local_crawler.crawl_contract import CrawlRequest

    def main(spec):
        marker = Path(spec["data_dir"])
        marker.mkdir(parents=True, exist_ok=True)
        import http.client
        for number in range(250):       # visible progress for the killer
            connection = http.client.HTTPConnection("127.0.0.1", spec["port"], timeout=5)
            connection.request("GET", "/robots.txt",
                               headers={{"Host": "crawl.test", "User-Agent": "LocalResearchCrawler/t"}})
            connection.getresponse().read()
            if number % 10 == 0:
                time.sleep(0.05)
        with open(spec["results_path"], "w", encoding="utf-8") as out:
            out.write(json.dumps({{"url": spec["start_url"], "markdown": "wrong"}}) + "\\n")
            out.write(json.dumps({{"error": {{"url": spec["start_url"] + "status/404", "code": "http_error"}}}}) + "\\n")
"""


def test_checker_kills_restarts_and_reports(tmp_path, monkeypatch, capsys):
    (tmp_path / "fake_adapter.py").write_text(
        textwrap.dedent(ADAPTER).format(tests=str(ROOT / "tests")), encoding="utf-8")
    monkeypatch.setenv("PYTHONPATH", str(tmp_path))
    spec = importlib.util.spec_from_file_location("smoke_crawl", ROOT / "scripts" / "smoke_crawl.py")
    smoke = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(smoke)
    code = smoke.main(["--adapter", "fake_adapter:main", "--pages", "200", "--kills", "2", "--timeout", "40",
                       "--output", str(tmp_path / "report.json")])
    report = json.loads((tmp_path / "report.json").read_text(encoding="utf-8"))
    assert code == 1 and not report["ok"] and report["completed"]
    assert report["kills_done"] == 2 and report["crashes"] == 0
    assert report["wrong_text"]["count"] == 1 and report["missing"]["count"] > 100
    assert report["violations"]["count"] == 0, report["violations"]
    assert report["peak_memory_bytes"] is None or report["peak_memory_bytes"] > 8_000_000
    capsys.readouterr()


def test_checker_gives_up_on_a_crashing_adapter(tmp_path, monkeypatch, capsys):
    (tmp_path / "broken_adapter.py").write_text("def main(spec):\n    raise SystemExit(3)\n", encoding="utf-8")
    monkeypatch.setenv("PYTHONPATH", str(tmp_path))
    spec = importlib.util.spec_from_file_location("smoke_crawl", ROOT / "scripts" / "smoke_crawl.py")
    smoke = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(smoke)
    report = smoke.run(smoke.parse(["--adapter", "broken_adapter:main", "--pages", "200", "--timeout", "30"]))
    assert report["crashes"] == 3 and not report["completed"] and not report["ok"]
    capsys.readouterr()
