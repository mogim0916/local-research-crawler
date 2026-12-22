"""The committed Stage 1 URL sample and the rules that build it. No network."""

import csv
import importlib.util
import io
import sys
import urllib.error
from collections import Counter
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("build_page_sample", ROOT / "scripts" / "build_page_sample.py")
sample = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = sample
spec.loader.exec_module(sample)

TSV = ROOT / "docs" / "benchmarks" / "stage1-page-reading" / "urls.tsv"
SOURCES = ("repo:", "rss:", "hn-api:", "github-raw:", "wikipedia-")


@pytest.fixture(scope="module")
def rows():
    text = TSV.read_text(encoding="utf-8")
    assert text.endswith("\n") and "\r" not in text
    lines = text[:-1].split("\n")
    assert lines[0] == "id\turl\tstratum\tlanguage\tsource"
    assert all(line.count("\t") == 4 for line in lines)
    return list(csv.DictReader(io.StringIO(text), delimiter="\t", quoting=csv.QUOTE_NONE))


def test_size_and_unique_ids_and_pages(rows):
    assert len(rows) >= 4000
    assert len({sample.host_key(r["url"]) for r in rows}) >= 2000
    assert len({r["id"] for r in rows}) == len(rows)
    assert len({r["url"] for r in rows}) == len(rows)
    assert len({sample.dedupe_key(r["url"]) for r in rows}) == len(rows)


def test_every_url_is_already_canonical_and_allowed(rows):
    bad = [r["url"] for r in rows if sample.normalise(r["url"]) != r["url"]]
    assert bad == []


def test_host_caps(rows):
    counts = Counter(sample.host_key(r["url"]) for r in rows)
    assert [(h, n) for h, n in counts.items() if n > sample.host_cap(h)] == []


def test_strata_languages_and_sources(rows):
    strata = Counter(r["stratum"] for r in rows)
    assert set(strata) <= set(sample.STRATA)
    assert strata["pdf_or_file"] <= sample.PDF_CAP
    assert [s for s in sample.STRATA if s != "pdf_or_file" and strata[s] < 150] == []
    languages = Counter(r["language"] for r in rows)
    assert languages["ko"] >= 0.30 * len(rows)
    assert sum(n for lang, n in languages.items() if lang not in ("ko", "en", "und")) >= 0.15 * len(rows)
    assert all(r["source"].startswith(SOURCES) for r in rows)


@pytest.mark.parametrize("url", [
    "ftp://a.com/x", "https://user:pw@a.com/x", "https://127.0.0.1/x", "http://[::1]/x", "https://10.0.0.1/",
    "http://localhost/x", "https://printer.local/", "https://a.com:8080/x", "https://bit.ly/abc",
    "https://www.facebook.com/someone", "https://x.com/someone", "https://web.archive.org/web/2020/http://a.com",
    "https://a.com/login", "https://a.com/cart", "https://a.com/newsletter/unsubscribe", "https://a.com/post/delete",
    "https://a.com/p?token=abc", "https://a.com/p?PHPSESSID=abc", "https://a.com/p?api_key=abc",
    "https://a.com/p;jsessionid=123", "https://a.com/p?next=https://b.com", "https://a.com/p?email=a%40b.com",
    "https://a.com/users/hong", "https://a.ac.kr/~hong/", "https://www.pornhub.com/x", "https://best-casino.com/",
    "https://a.com/torrent/file", "https://example.com/x", "https://a.com/x y", "https://a.com/<x>",
    "https://a.edu/directory/person/105", "https://a.edu/facultyprofiles/p.cfm?personID=1",
    "https://a.edu/vita/vita_abc.doc", "https://a.com/obituary/kim/", "https://profile.blog.naver.com/abc.do",
    "https://a.ac.kr/gyne/prime_professor/x.asp", "https://a.com/v?memberNo=1", "https://a.com/photo.JPG",
    "https://a.com/setup.exe", "https://a.ac.kr/stf/staffView.do?mi=1", "https://a.edu/viewStaff.action?id=1",
    "https://[bad/x", "https://a.com:99999/", "https://a.123/", "", "https://a.com/" + "a" * 700, None,
])
def test_excluded_urls(url):
    assert sample.normalise(url) is None


def test_normalise_keeps_page_identity():
    assert sample.normalise("HTTPS://WWW.Essex.AC.UK:443/a?utm_source=x&id=3&fbclid=1#top") == (
        "https://www.essex.ac.uk/a?id=3")
    assert sample.normalise("//ko.wikipedia.org/wiki/서울") == "https://ko.wikipedia.org/wiki/서울"
    assert sample.normalise("http://한글.kr") == "http://한글.kr/"
    assert sample.normalise("https://a.co.kr/company_profile.jsp") == "https://a.co.kr/company_profile.jsp"
    assert sample.dedupe_key("http://www.a.com/x/") == sample.dedupe_key("https://a.com/x")


@pytest.mark.parametrize("url,hint,stratum", [
    ("https://a.go.kr/file.hwp", None, "pdf_or_file"),
    ("https://news.naver.com/a", None, "korean_portal"),
    ("https://github.com/a/b", "js_app", "code_hosting"),
    ("https://www.law.go.kr/x", None, "law_policy"),
    ("https://kosis.kr/x", None, "statistics_tables"),
    ("https://www.moe.go.kr/x", None, "government"),
    ("https://www.snu.ac.kr/x", None, "university"),
    ("https://arxiv.org/abs/1", None, "academic"),
    ("https://docs.python.org/3/", None, "documentation"),
    ("https://a.tistory.com/1", None, "blog"),
    ("https://a.com/news/2020/1", None, "news"),
    ("https://a.com/", "games", "games"),
    ("https://a.com/b/c/d/e", "games", None),
    ("https://a.com/", None, None),
])
def test_classify(url, hint, stratum):
    assert sample.classify(url, hint) == stratum


def test_language_rules():
    assert sample.language("https://a.co.kr/x", None) == "ko"
    assert sample.language("https://a.com/ko/x", None) == "ko"
    assert sample.language("https://a.de/x", "en") == "de"
    assert sample.language("https://a.com/x", None) == "und"


def test_select_is_deterministic_and_capped():
    rows = [{"url": f"https://h{n % 7}.com/p/{n}", "stratum": "news", "language": "en", "source": "s"}
            for n in range(200)]
    rows += [{"url": f"https://f{n}.com/a.pdf", "stratum": "pdf_or_file", "language": "ko", "source": "s"}
             for n in range(300)]
    first = sample.select(rows, target=1000)
    assert first == sample.select(list(reversed(rows)), target=1000)
    assert Counter(r["stratum"] for r in first) == {"news": 28, "pdf_or_file": sample.PDF_CAP}


def test_fetcher_stops_a_service_after_429_and_caches(tmp_path, monkeypatch):
    monkeypatch.setattr(sample, "CACHE", tmp_path)
    calls = []

    def refuse(request, timeout):
        calls.append(request.full_url)
        raise urllib.error.HTTPError(request.full_url, 429, "slow down", {}, None)

    monkeypatch.setattr(sample.urllib.request, "urlopen", refuse)
    fetch = sample.Fetcher()
    assert fetch.get("https://ko.wikipedia.org/w/api.php?a") is None
    assert fetch.get("https://en.wikipedia.org/w/api.php?b") is None  # same operator, same stop
    assert len(calls) == 1 and fetch.stopped == {"wikimedia"}
    monkeypatch.setattr(sample.urllib.request, "urlopen", lambda request, timeout: io.BytesIO(b'{"a":1}'))
    assert fetch.json("https://other.org/x") == {"a": 1}
    assert sample.Fetcher(offline=True).json("https://other.org/x") == {"a": 1}
    assert sample.Fetcher(offline=True).get("https://other.org/missing") is None
    assert not list(tmp_path.glob("*missing*"))


def test_feed_with_dtd_is_ignored(monkeypatch):
    class Feed:
        def get(self, url):
            return b'<!DOCTYPE r [<!ENTITY a "x">]><rss><item><link>https://a.com/1</link></item></rss>'

    assert sample.from_feeds(Feed()) == []
