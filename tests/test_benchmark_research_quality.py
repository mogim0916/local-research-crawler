"""Tests for scripts/benchmark_research_quality.py with synthetic specs and fake services."""

from __future__ import annotations

import copy
import importlib.util
import json
import math
import sys
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace

import pytest

from local_crawler.archive import Archive

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/benchmark_research_quality.py"
_spec = importlib.util.spec_from_file_location("benchmark_research_quality", SCRIPT)
bench = importlib.util.module_from_spec(_spec)
sys.modules["benchmark_research_quality"] = bench
_spec.loader.exec_module(bench)

NOW = datetime(2026, 12, 3, 12, 0, tzinfo=timezone.utc)
LONG_BODY = "# Introduction\n\n" + "".join(f"Sentence number {i:04d} of the body. " for i in range(300))


# --------------------------------------------------------------------------- synthetic specs

def make_discipline(name: str) -> dict:
    queries = []
    for n in range(1, 6):
        queries.append({
            "id": f"{name}-q{n}", "query": f"{name} query {n}" if n < 5 else f"{name} 질의 {n}",
            "language": "en" if n < 5 else "ko", "intent": "find the thing",
            "relevance_rubric": {"2": "direct", "1": "related", "0": "off topic"},
            "landmarks": [
                {"title": f"Landmark {name} {n}", "first_author": "Smith", "year": 2010,
                 "doi": f"10.1000/{name}.lm{n}", "verified": True},
                {"title": "Gödel, Escher: Bach!", "first_author": "Hofstadter", "year": 1979,
                 "doi": None, "verified": False},
            ]})
    items = [{"id": f"{name}-f{n}", "doi": f"10.2000/{name}.f{n}", "title": f"Paper {n}",
              "year": 2019, "publisher": "P", "oa_status": "gold",
              "expected": "unavailable" if n in (3, 6) else "readable", "why": "test"}
             for n in range(1, 13)]
    pages = [{"id": f"{name}-p{n}", "url": f"https://example.org/{name}/{n}", "kind": "course page",
              "why": "test", "likely_js_rendered": False} for n in range(1, 4)]
    return {"discipline": name, "reviewer_notes": "x", "topic_queries": queries,
            "fulltext_items": items, "learning_pages": pages}


NEWS = {"outlets": [
    {"id": "n1", "name": "Open Science", "language": "en", "homepage": "https://news.example/",
     "feed_url": "https://news.example/feed.xml", "category": "science", "store_body": True,
     "terms_note": "open license", "sample_article_urls": ["https://news.example/sample"]},
    {"id": "n2", "name": "Closed Terms", "language": "en", "homepage": "https://terms.example/",
     "feed_url": "https://terms.example/feed.xml", "category": "science", "store_body": False,
     "terms_note": "no storage", "sample_article_urls": []},
    {"id": "n3", "name": "Broken Feed", "language": "ko", "homepage": "https://broken.example/",
     "feed_url": "https://broken.example/feed.xml", "category": "academia", "store_body": True,
     "terms_note": "ok", "sample_article_urls": []},
]}

RSS = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel><title>t</title>
<item><title>Old</title><link>https://news.example/old</link>
<pubDate>Mon, 30 Nov 2026 08:00:00 GMT</pubDate></item>
<item><title>Newest</title><link>https://news.example/newest</link>
<pubDate>Wed, 02 Dec 2026 12:00:00 GMT</pubDate></item>
<item><title>Middle</title><link>https://news.example/middle</link>
<pubDate>Tue, 01 Dec 2026 12:00:00 GMT</pubDate></item>
</channel></rss>"""


def write_spec(root: Path, names=("alpha",), news=True) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    for name in names:
        (root / f"{name}.json").write_text(json.dumps(make_discipline(name)), encoding="utf-8")
    if news:
        (root / "news.json").write_text(json.dumps(NEWS), encoding="utf-8")
    return root


def rec(title, doi=None, year=2010, abstract="An abstract.", authors=("A One", "B Two", "C Three", "D Four")):
    out = {"title": title, "year": year, "authors": list(authors), "abstract": abstract,
           "sources": ["openalex"], "identifiers": {}, "open_access": False, "fulltext_urls": []}
    if doi:
        out["doi"] = doi
        out["identifiers"] = {"doi": doi}
    return out


TITLES = {"a": "Neural plasticity in adult songbirds", "b": "Fiscal multipliers during recessions",
          "c": "Medieval manuscript illumination techniques",
          "d": "Graph coloring heuristics for scheduling"}


class FakeFetcher:
    def __init__(self):
        self.calls = []

    async def fetch(self, url, **kwargs):
        self.calls.append(url)
        if "broken" in url:
            raise ValueError("robots.txt disallows this URL.")
        return SimpleNamespace(content=RSS.encode("utf-8"), url=url, status_code=200,
                               content_type="application/rss+xml")


class FakeService:
    def __init__(self, variant="A", fail_search=(), responses=None):
        self.variant = variant
        self.fail_search = set(fail_search)
        self.responses = responses or {}
        self.calls = []
        self.fetcher = FakeFetcher()

    async def search_literature(self, query, limit=10, **kwargs):
        self.calls.append(("search", query))
        if query in self.fail_search:
            raise RuntimeError("provider exploded " + "x" * 800)
        if query in self.responses:
            results = self.responses[query]
        elif self.variant == "A":
            results = [rec(TITLES["a"], f"10.5/{query[-1]}a"), rec(TITLES["b"], f"10.5/{query[-1]}b"),
                       rec(TITLES["c"], f"10.5/{query[-1]}c")]
        else:
            results = [rec(TITLES["c"], f"10.5/{query[-1]}C"), rec(TITLES["d"], f"10.5/{query[-1]}d"),
                       rec(TITLES["a"], f"10.5/{query[-1]}a")]
        return {"results": results, "status": "partial",
                "sources": [{"source": "openalex", "status": "ok", "result_count": 3},
                            {"source": "europepmc", "status": "error", "error": "HTTP 500"},
                            {"source": "arxiv", "status": "partial"}],
                "warnings": ["w"], "routing": {"selected_sources": ["openalex"]}}

    async def read_paper(self, identifier, sources=None, ttl_hours=24, refresh=False):
        self.calls.append(("read", identifier, ttl_hours))
        key = identifier.rsplit(".f", 1)[1]
        if key == "4":
            raise ValueError("boom")
        if key == "3":
            return {"status": "unavailable", "paper": None, "document": None, "body_presence": "not_read",
                    "attempts": [{"url": "https://pub.example/x", "status": "unavailable",
                                  "error": "HTTP 403 while fetching resource."}],
                    "warnings": ["No usable full article body was read."]}
        if key == "5":
            return {"status": "unavailable", "paper": None, "document": None, "body_presence": "not_read",
                    "attempts": [], "warnings": []}
        structured = key not in {"2", "6"}
        return {"status": "read", "paper": {"title": "Resolved", "doi": identifier, "year": 2019},
                "document": {"markdown": LONG_BODY[:60000], "content_chars": len(LONG_BODY),
                             "engine": "jats" if structured else "pypdf", "title": "Doc",
                             "content_scope": "full_text"},
                "attempts": [{"url": "https://x.example/p", "status": "read", "engine": "pypdf"}],
                "body_presence": "structured_article_body" if structured else "unverified",
                "warnings": []}

    async def scrape_url(self, url, mode="auto", ttl_hours=24):
        self.calls.append(("scrape", url, ttl_hours))
        if url.endswith("/alpha/2"):
            raise ValueError("robots.txt disallows this URL.")
        if url.endswith("/alpha/3"):
            return {"markdown": "# Tiny\n\nshort", "content_chars": 13, "title": "Tiny",
                    "engine": "trafilatura", "warnings": ["JavaScript required"]}
        body = LONG_BODY + "\nSubscribe to our newsletter\nshort\nshort\n"
        return {"markdown": body, "content_chars": len(body), "title": "Page",
                "engine": "trafilatura", "published_at": "2026-12-02", "warnings": []}


def run_dir_for(tmp_path, label="run1"):
    return tmp_path / "out" / label


async def run_all(tmp_path, service=None, label="run1", **kwargs):
    specs, news = bench.load_specs(write_spec(tmp_path / "spec"))
    run_dir = run_dir_for(tmp_path, label)
    counts = await bench.run_tasks(service or FakeService(), specs, news, run_dir,
                                   phases=list(bench.PHASES), disciplines=["alpha"], now=NOW,
                                   **kwargs)
    return run_dir, counts


# --------------------------------------------------------------------------- spec validation

def test_valid_spec_loads(tmp_path):
    specs, news = bench.load_specs(write_spec(tmp_path / "spec", names=("alpha", "beta")))
    assert sorted(specs) == ["alpha", "beta"]
    assert [o["id"] for o in news["outlets"]] == ["n1", "n2", "n3"]


def _load_error(tmp_path, mutate, **kwargs):
    spec_dir = write_spec(tmp_path / "spec", news=kwargs.pop("news", True))
    data = copy.deepcopy(make_discipline("alpha"))
    mutate(data)
    (spec_dir / "alpha.json").write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(bench.BenchmarkError) as caught:
        bench.load_specs(spec_dir, **kwargs)
    return str(caught.value)


def test_validation_reports_every_problem(tmp_path):
    def mutate(data):
        data["topic_queries"][0]["id"] = "bad/id"
        data["topic_queries"][1]["id"] = data["topic_queries"][2]["id"]
        del data["topic_queries"][3]["intent"]
        data["topic_queries"][4]["landmarks"] = data["topic_queries"][4]["landmarks"][:1]
        data["fulltext_items"][0]["doi"] = "not-a-doi"
        data["fulltext_items"][1]["expected"] = "maybe"
        data["learning_pages"][0]["url"] = "ftp://x"

    message = _load_error(tmp_path, mutate)
    for fragment in ("bad/id", "duplicate id", "'intent'", "2 to 4 works", "not-a-doi",
                     "'expected'", "'url' must be an http(s) URL"):
        assert fragment in message


def test_validation_counts_and_discipline_name(tmp_path):
    assert "expected 12 fulltext_items, got 11" in _load_error(
        tmp_path, lambda d: d["fulltext_items"].pop())
    assert "expected 4 'en' and 1 'ko'" in _load_error(
        tmp_path / "b", lambda d: d["topic_queries"][0].update(language="ko"))
    assert "expected 'alpha'" in _load_error(tmp_path / "c", lambda d: d.update(discipline="zeta"))
    # Lenient mode only relaxes counts, not content checks.
    spec_dir = write_spec(tmp_path / "d")
    data = make_discipline("alpha")
    data["fulltext_items"].pop()
    (spec_dir / "alpha.json").write_text(json.dumps(data), encoding="utf-8")
    assert bench.load_specs(spec_dir, strict_counts=False)[0]["alpha"]


def test_validation_cross_file_duplicates_and_news(tmp_path):
    spec_dir = write_spec(tmp_path / "spec", names=("alpha", "beta"))
    data = make_discipline("beta")
    data["learning_pages"][0]["id"] = "alpha-p1"
    (spec_dir / "beta.json").write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(bench.BenchmarkError, match="duplicate id 'alpha-p1'"):
        bench.load_specs(spec_dir)
    news = copy.deepcopy(NEWS)
    news["outlets"][0]["store_body"] = "yes"
    news["outlets"][1]["feed_url"] = "feed.xml"
    (spec_dir / "beta.json").write_text(json.dumps(make_discipline("beta")), encoding="utf-8")
    (spec_dir / "news.json").write_text(json.dumps(news), encoding="utf-8")
    with pytest.raises(bench.BenchmarkError) as caught:
        bench.load_specs(spec_dir)
    assert "'store_body' must be true or false" in str(caught.value)
    assert "'feed_url' must be an http(s) URL" in str(caught.value)
    with pytest.raises(bench.BenchmarkError, match="not found"):
        bench.load_specs(tmp_path / "missing")


@pytest.mark.parametrize("language", ["zh", "ja", "de", "fr"])
def test_lenient_counts_accepts_other_iso_639_1_languages(language):
    data = make_discipline("alpha")
    data["topic_queries"][0]["language"] = language
    assert not bench.validate_discipline_spec(data, "alpha", {}, strict_counts=False)
    assert "expected 4 'en' and 1 'ko'" in " ".join(bench.validate_discipline_spec(data, "alpha", {}))


@pytest.mark.parametrize("language", ["ZH", "zho", "xx", None, []])
def test_lenient_counts_rejects_invalid_language(language):
    data = make_discipline("alpha")
    data["topic_queries"][0]["language"] = language
    errors = bench.validate_discipline_spec(data, "alpha", {}, strict_counts=False)
    assert any("lowercase ISO 639-1" in error for error in errors)


def test_frozen_benchmark_specs_validate():
    root = SCRIPT.parents[1] / "docs/benchmarks"
    v1, news = bench.load_specs(root / "research-quality-v1/spec")
    assert len(v1) == 8 and len(news["outlets"]) == 30
    assert sum(len(spec["topic_queries"]) for spec in v1.values()) == 40
    supplement = root / "research-quality-v2-supplement/spec"
    specs, news = bench.load_specs(supplement, strict_counts=False)
    assert list(specs) == ["history"] and news is None
    assert len(specs["history"]["topic_queries"]) == 5
    assert specs["history"]["topic_queries"][1]["language"] == "zh"
    recorded_hash = (supplement / "SHA256SUMS").read_text(encoding="utf-8").split()[0]
    assert sha256((supplement / "history.json").read_bytes()).hexdigest() == recorded_hash


# --------------------------------------------------------------------------- matching metrics

def test_landmark_matching_rules():
    doi_landmark = {"title": "Whatever", "year": 2013, "doi": "10.1073/PNAS.1103"}
    assert bench.landmark_matches(doi_landmark, {"title": "Other title", "doi": "10.1073/pnas.1103",
                                                  "year": 1990})
    assert bench.landmark_matches(doi_landmark, {"title": "x", "identifiers": {"doi": "https://doi.org/10.1073/pnas.1103"}})
    title_landmark = {"title": "Gödel, Escher: Bach!", "year": 1979, "doi": None,
                      "first_author": "Hofstadter"}
    book = {"title": "Godel Escher Bach", "authors": ["Douglas Hofstadter"]}
    assert bench.landmark_matches(title_landmark, dict(book, year=1980))
    assert bench.landmark_matches(title_landmark, dict(book, title="GÖDEL ESCHER BACH?", year=None))
    assert not bench.landmark_matches(title_landmark, dict(book, year=1982))
    assert not bench.landmark_matches(title_landmark, dict(book, title="Goedel and the others", year=1979))
    # a different DOI does not veto a title match (preprint vs. journal version)
    assert bench.landmark_matches({"title": "Deep learning", "year": 2015, "doi": "10.1/a",
                                   "first_author": "LeCun"},
                                  {"title": "Deep Learning", "year": 2015, "doi": "10.1/b",
                                   "authors": ["Yann LeCun"]})
    recall = bench.landmark_recall([title_landmark, doi_landmark],
                                   [{"title": "noise"}, dict(book, year=1979)])
    assert recall["recall"] == 0.5
    assert recall["landmarks"][0]["rank"] == 2 and recall["landmarks"][1]["rank"] is None


def test_landmarks_beyond_top_ten_do_not_count():
    records = [{"title": f"filler {i}"} for i in range(10)]
    records.append({"title": "Target Work", "authors": ["A. Baker"]})
    landmarks = [{"title": "Target Work", "first_author": "Baker"}]
    assert bench.landmark_recall(landmarks, records)["recall"] == 0.0
    assert bench.landmark_recall(landmarks, records, top=11)["recall"] == 1.0


def test_landmark_rejects_same_title_book_review_and_missing_author():
    landmark = {"title": "Imagined Communities", "first_author": "Anderson", "year": 1983}
    review = {"title": landmark["title"], "authors": ["Anthony Reid"], "year": 1983}
    assert not bench.landmark_matches(landmark, review)
    assert not bench.landmark_matches(landmark, dict(review, authors=[]))
    assert not bench.landmark_matches(landmark, dict(review, authors=["Anderson Reid"]))
    assert bench.landmark_matches(landmark, dict(review, authors=["Benedict Anderson"]))


@pytest.mark.parametrize("authors", [
    "A. Smith; BéNÉDICT ANDERSON et al.",
    ["Anderson, Benedict"],
    [{"given": "Benedict", "family": "Anderson"}],
])
def test_landmark_matches_surname_in_multiple_author_formats(authors):
    landmark = {"title": "Imagined Communities", "first_author": "Andersón"}
    assert bench.landmark_matches(landmark, {"title": landmark["title"], "authors": authors})


def test_landmark_matches_transliterated_author_alias():
    landmark = {"title": "A Chinese study", "first_author": "汪晖", "author_aliases": ["Wang Hui"]}
    assert bench.landmark_matches(landmark, {"title": landmark["title"], "authors": ["WANG HUI"]})
    assert not bench.landmark_matches(landmark, {"title": landmark["title"], "authors": ["Wang Rui"]})


def test_duplicate_clustering():
    records = [
        {"title": "The Incompleteness Theorems", "doi": "10.1/ABC"},
        {"title": "Something else entirely", "doi": "10.1/abc"},        # same DOI, new title
        {"title": "Godel's Incompleteness Theorems: a Review", "doi": "10.2/x"},
        {"title": "Gödel's incompleteness theorems - a review", "doi": "10.3/y"},  # near-identical
        {"title": "Unrelated topic", "doi": None},
    ]
    assert bench.duplicate_count(records) == 2
    assert bench.cluster_works(records)[0] == bench.cluster_works(records)[1]
    assert bench.duplicate_count([]) == 0
    assert bench.duplicate_count([{"title": "Alpha beta gamma delta"}, {"title": "Alpha beta gamma epsilon"}]) == 0


def test_token_estimator():
    assert bench.estimate_tokens("안녕하세요") == 5
    assert bench.estimate_tokens("abcdefgh") == 2
    assert bench.estimate_tokens("abcdefghi") == 3
    assert bench.estimate_tokens("안녕 abcd") == 2 + math.ceil(5 / 4)
    assert bench.estimate_tokens("深度学習 ニューラル") == 9 + math.ceil(1 / 4)
    assert bench.estimate_tokens("") == 0


# --------------------------------------------------------------------------- run phases

async def test_longdoc_phase_records_each_window_and_last_page_marker(tmp_path):
    calls = []

    class WindowReader:
        archive = Archive(tmp_path / "bench.db")

        async def read_paper(self, identifier, *, pages, ttl_hours):
            calls.append((identifier, pages, ttl_hours))
            last_page = 3 if pages == "1-3" else 330
            page = {"url": identifier, "title": "Test book", "engine": "pypdf",
                    "page_count": 6, "page_window": pages, "markdown": f"## Page {last_page}\n\nText."}
            self.archive.save(page)
            return {"status": "read", "document": dict(page, truncated=False)}

    spec = make_discipline("alpha")
    spec["longdoc_items"] = [{"id": "alpha-l1", "url": "https://example.org/thesis.pdf",
                              "expected_pages": 6, "windows": ["1-3", "4-"]}]
    assert not bench.validate_discipline_spec(spec, "alpha", {})
    counts = await bench.run_tasks(WindowReader(), {"alpha": spec}, None, tmp_path,
                                   phases=["longdoc"], disciplines=["alpha"])
    assert counts == {"done": 2}
    assert calls == [("https://example.org/thesis.pdf", "1-3", 0),
                     ("https://example.org/thesis.pdf", "4-", 0)]
    first, second = bench.load_results(tmp_path, "longdoc")
    assert first["status"] == "read" and first["requested_pages"] == first["page_window"] == "1-3"
    assert first["page_count"] == first["expected_pages"] == 6
    assert first["elapsed_seconds"] >= 0 and first["content_chars"] == len("## Page 3\n\nText.")
    assert first["last_page_marker_present"] is True
    assert first["response_truncated"] is False
    assert second["expected_last_page"] == 6 and second["last_page_marker_present"] is False
    card = bench.write_scorecard(tmp_path)
    assert card["overall"]["longdoc"] == {"windows": 2, "task_errors": 0, "skipped_synthetic": 0, "read": 2,
                                         "last_page_markers": 1}
    assert "Long document windows" in (tmp_path / "scorecard.md").read_text(encoding="utf-8")


async def test_longdoc_checks_marker_beyond_truncated_response_in_archive(tmp_path):
    url = "https://archive.example/thesis.pdf"
    markdown = "## Page 301\n\n" + "Body paragraph.\n\n" * 4800 + "## Page 336\n\nLast page."
    response_markdown = markdown[:60000]
    page = {"url": url, "title": "Test thesis", "engine": "pypdf",
            "page_count": 336, "page_window": "301-336", "markdown": markdown}

    class WindowReader:
        def __init__(self):
            self.archive = Archive(tmp_path / "bench.db")
            self.archive.save(page)

        async def read_paper(self, identifier, *, pages, ttl_hours):
            assert identifier == "10.1000/thesis" and pages == "301-336" and ttl_hours == 0
            return {"status": "read", "document": dict(
                page, markdown=response_markdown, content_chars=len(markdown), truncated=True)}

    service = WindowReader()
    window = {"item_id": "alpha-l1", "identifier": "10.1000/thesis", "requested_pages": "301-336",
              "expected_pages": 336, "expected_last_page": 336}
    assert len(markdown) > len(response_markdown) and "## Page 336" not in response_markdown
    row = await bench.task_longdoc(service, window, "alpha-l1.w1", "alpha")
    assert row["last_page_marker_present"] is True
    assert row["response_truncated"] is True and row["content_chars"] == len(markdown)


async def test_longdoc_reports_marker_as_unknown_without_archived_record(tmp_path):
    class WindowReader:
        archive = Archive(tmp_path / "bench.db")

        async def read_paper(self, identifier, *, pages, ttl_hours):
            return {"status": "read", "document": {"url": identifier, "markdown": "## Page 6\n",
                                                    "truncated": False}}

    window = {"identifier": "https://archive.example/unarchived.pdf", "requested_pages": "6",
              "expected_last_page": 6}
    row = await bench.task_longdoc(WindowReader(), window, "alpha-l1.w1", "alpha")
    assert row["last_page_marker_present"] is None
    assert row["response_truncated"] is False


async def test_longdoc_phase_preserves_failures_before_pages_support(tmp_path):
    spec = make_discipline("alpha")
    spec["longdoc_items"] = [
        {"id": "alpha-l1", "doi": "10.1000/book", "expected_pages": 40, "windows": ["1", "2-40"]},
        {"id": "alpha-l2", "synthetic_pages": 900, "windows": ["1-300"]},
    ]
    assert not bench.validate_discipline_spec(spec, "alpha", {})
    service = FakeService()
    counts = await bench.run_tasks(service, {"alpha": spec}, None, tmp_path,
                                   phases=["longdoc"], disciplines=["alpha"])
    assert counts == {"failed": 2, "skipped": 1} and not service.calls
    rows = bench.load_results(tmp_path, "longdoc")
    assert [row["requested_pages"] for row in rows] == ["1", "2-40", "1-300"]
    assert rows[0]["error"]["type"] == "TypeError" and "'pages'" in rows[0]["error"]["message"]
    assert rows[0]["last_page_marker_present"] is None and rows[0]["page_count"] is None
    assert rows[0]["status"] == "exception" and rows[0]["expected_last_page"] == 1
    assert rows[2]["status"] == "skipped_synthetic" and "error" not in rows[2]
    assert rows[2]["last_page_marker_present"] is None and rows[2]["response_truncated"] is None
    summary = bench.summarize_longdoc(rows)
    assert summary["task_errors"] == 2 and summary["skipped_synthetic"] == 1


def test_longdoc_spec_reports_invalid_windows_targets_and_author_aliases():
    spec = make_discipline("alpha")
    spec["topic_queries"][0]["landmarks"][0]["author_aliases"] = "A. Smith"
    spec["longdoc_items"] = [
        {"id": "alpha-q1", "doi": "not-a-doi", "url": "file:///book.pdf",
         "expected_pages": 6, "windows": ["invalid", "4-3", "3-9"]},
        {"id": "short", "synthetic_pages": True, "windows": []},
    ]
    errors = " ".join(bench.validate_discipline_spec(spec, "alpha", {}))
    for fragment in ("author_aliases", "duplicate id", "exactly one", "must be a DOI", "must be an http(s) URL",
                     "invalid page window", "outside the expected page count", "positive integer",
                     "'windows' must be a non-empty list"):
        assert fragment in errors


async def test_search_task_metrics(tmp_path):
    query = make_discipline("alpha")["topic_queries"][0]
    service = FakeService(responses={query["query"]: [
        rec("Intro", "10.9/a"),
        rec("Landmark alpha 1", "10.1000/ALPHA.LM1"),
        rec("Godel Escher Bach", None, year=1980, authors=["Douglas Hofstadter"]),
        rec("Duplicate of intro", "10.9/A"),
    ]})
    result = await bench.task_search(service, query, "alpha")
    metrics = result["metrics"]
    assert metrics["landmark_recall_at_10"] == 1.0
    assert metrics["duplicate_count"] == 1 and metrics["duplicate_rate"] == 0.25
    assert result["provider_failures"] == [{"source": "europepmc", "status": "error"}]
    assert result["provider_partial"] == ["arxiv"]
    assert len(result["top10"][0]["authors"]) == 3 and result["top10"][0]["n_authors"] == 4
    assert result["top10"][1]["rank"] == 2
    assert result["response_json_bytes"] >= result["response_chars"] > 0
    assert result["token_estimate"] == bench.estimate_tokens(bench.compact_json(result["raw"]))
    assert result["raw"]["status"] == "partial"
    assert service.calls == [("search", query["query"])]


async def test_search_task_scores_the_foundational_list_separately():
    query = make_discipline("alpha")["topic_queries"][0]
    landmark = query["landmarks"][0]

    class WithFoundational(FakeService):
        async def search_literature(self, query, limit=10, **kwargs):
            response = await super().search_literature(query, limit, **kwargs)
            response["foundational_status"] = "ok"
            response["foundational"] = [rec(landmark["title"], landmark.get("doi"))]
            return response

    service = WithFoundational(responses={query["query"]: [rec("Intro", "10.9/a")]})
    metrics = (await bench.task_search(service, query, "alpha"))["metrics"]
    assert metrics["landmark_recall_at_10"] == 0.0
    assert metrics["landmark_recall_with_foundational"] > 0
    assert metrics["foundational_status"] == "ok" and metrics["foundational_count"] == 1
    summary = bench.summarize_search([{"ok": True, "metrics": metrics, "token_estimate": 1,
                                       "response_json_bytes": 1, "elapsed_seconds": 1.0}])
    assert summary["mean_landmark_recall_with_foundational"] > summary["mean_landmark_recall_at_10"]
    assert summary["queries_with_foundational"] == 1


def test_compact_authors_accept_string_list_and_dicts():
    base = rec("T", "10.1/x")
    base["authors"] = "Ana Souza; Bo Li; Chloé Martin et al."
    out = bench.compact_result(base, 1)
    assert out["authors"] == ["Ana Souza", "Bo Li", "Chloé Martin"]
    assert out["n_authors"] >= 4  # "et al." means more than the three shown
    base["authors"] = "Ana Souza; Bo Li"
    out = bench.compact_result(base, 1)
    assert out["authors"] == ["Ana Souza", "Bo Li"] and out["n_authors"] == 2
    base["authors"] = [{"name": "Ana Souza"}, "Bo Li", {"family": "Chen"}, ""]
    out = bench.compact_result(base, 1)
    assert out["authors"] == ["Ana Souza", "Bo Li", "Chen"] and out["n_authors"] == 3
    base["authors"] = None
    assert bench.compact_result(base, 1)["authors"] == []


def test_abstract_snippet_is_bounded():
    compact = bench.compact_result(rec("T", abstract="word " * 500), 1)
    assert len(compact["abstract"]) <= 400


async def test_full_run_writes_results_and_scorecard(tmp_path):
    service = FakeService()
    run_dir, counts = await run_all(tmp_path, service)
    assert counts == {"done": 5 + 12 + 3 + 3 - 2, "failed": 2}  # fulltext f4 and page p2 raise
    assert len(list((run_dir / "search").glob("*.json"))) == 5
    assert len(list((run_dir / "news").glob("*.json"))) == 3
    assert all(c[2] == 0 for c in service.calls if c[0] in {"read", "scrape"})
    card = bench.write_scorecard(run_dir)
    assert (run_dir / "scorecard.json").exists()
    assert "Scorecard" in (run_dir / "scorecard.md").read_text(encoding="utf-8")
    search = card["overall"]["search"]
    assert search["tasks"] == 5 and search["provider_failures"] == {"europepmc": 5}
    assert search["mean_landmark_recall_at_10"] == 0.0
    full = card["overall"]["fulltext"]
    assert full["read"] == 9 and full["read_rate"] == 0.75
    assert full["by_expected"]["readable"]["read_rate"] == 0.8
    assert full["by_expected"]["unavailable"] == {"tasks": 2, "read": 1, "read_rate": 0.5}
    assert full["false_read_on_expected_unavailable"] == 1
    assert full["structured_article_body"] == 7
    assert full["failure_categories"] == {"http_403": 1, "no_candidate": 1, "other": 1}
    pages = card["overall"]["pages"]
    assert pages["success"] == 2 and pages["success_rate"] == round(2 / 3, 4)
    news = card["overall"]["news"]
    assert news["feeds_ok"] == 2 and news["outlets"] == 3
    assert news["median_newest_item_age_hours"] == 24.0
    assert news["bodies_attempted"] == 2 and news["bodies_skipped_by_terms"] == 2
    assert news["body_success_rate"] == 1.0
    assert card["disciplines"]["alpha"]["fulltext"]["tasks"] == 12


async def test_news_task_details(tmp_path):
    service = FakeService()
    result = await bench.task_news(service, NEWS["outlets"][0], NOW)
    assert [i["url"] for i in result["items"]] == ["https://news.example/newest",
                                                    "https://news.example/middle"]
    assert result["feed"]["item_count"] == 3 and result["feed"]["newest_item_age_hours"] == 24.0
    first = result["items"][0]
    assert first["success"] and first["boilerplate"]["keyword_lines"] == 1
    assert 0 < first["boilerplate"]["short_line_share"] < 1
    terms = await bench.task_news(service, NEWS["outlets"][1], NOW)
    assert all(i["body_skipped"] for i in terms["items"]) and len(terms["items"]) == 2
    assert not [c for c in service.calls if c[0] == "scrape" and "terms" in c[1]]
    broken = await bench.task_news(service, NEWS["outlets"][2], NOW)
    assert broken["feed"]["ok"] is False and "robots" in broken["feed"]["error"]["message"]
    assert broken["items"] == []


async def test_news_classifies_attempted_body_failures():
    class FailingBodies(FakeService):
        async def scrape_url(self, url, **kwargs):
            if url.endswith("/newest"):
                raise ValueError("robots.txt disallows this URL.")
            raise ValueError("HTTP 403 while fetching resource.")

    row = await bench.task_news(FailingBodies(), NEWS["outlets"][0], NOW)
    assert [item["failure_category"] for item in row["items"]] == ["robots", "http_403"]
    legacy_row = {"feed": {}, "items": [
        {"success": False, "error": {"type": "ExtractionError", "message": "본문 없음"}},
        {"body_skipped": True},
    ]}
    report = bench.summarize_news([row, legacy_row])
    assert report["bodies_attempted"] == 3
    assert report["body_failures_by_category"] == {"extraction_failed": 1, "http_403": 1, "robots": 1}


async def test_news_bodies_all_reads_closed_outlets_for_evaluation_only(tmp_path):
    service = FakeService()
    result = await bench.task_news(service, NEWS["outlets"][1], NOW, news_bodies="all")
    assert len(result["items"]) == 2
    for item in result["items"]:
        assert item["success"] and item["evaluation_only"] is True
        assert item["store_body_policy"] is False
        assert LONG_BODY[300:420] not in json.dumps(item)
    open_item = (await bench.task_news(service, NEWS["outlets"][0], NOW, news_bodies="all"))["items"][0]
    assert open_item["store_body_policy"] is True and "evaluation_only" not in open_item
    default = await bench.task_news(FakeService(), NEWS["outlets"][1], NOW)
    assert all(i["body_skipped"] and i["store_body_policy"] is False for i in default["items"])
    # end to end: scorecard counts and the note
    specs, news = bench.load_specs(write_spec(tmp_path / "spec"))
    run_dir = tmp_path / "out" / "all"
    await bench.run_tasks(service, specs, news, run_dir, phases=["news"], disciplines=["alpha"],
                          now=NOW, news_bodies="all")
    card = bench.write_scorecard(run_dir)
    assert card["overall"]["news"]["bodies_attempted"] == 4
    assert card["overall"]["news"]["bodies_evaluation_only"] == 2
    assert "read for evaluation only" in (run_dir / "scorecard.md").read_text(encoding="utf-8")


async def test_exception_isolation_and_error_record(tmp_path):
    service = FakeService(fail_search={"alpha query 2"})
    run_dir, counts = await run_all(tmp_path, service)
    assert counts["failed"] == 3
    failed = json.loads((run_dir / "search" / "alpha-q2.json").read_text(encoding="utf-8"))
    assert failed["ok"] is False and failed["error"]["type"] == "RuntimeError"
    assert len(failed["error"]["message"]) <= 500
    assert json.loads((run_dir / "search" / "alpha-q3.json").read_text(encoding="utf-8"))["ok"]
    full = json.loads((run_dir / "fulltext" / "alpha-f4.json").read_text(encoding="utf-8"))
    assert full["ok"] is False and full["status"] == "exception" and full["failure_category"] == "other"
    card = bench.write_scorecard(run_dir)
    assert card["overall"]["search"]["task_errors"] == 1
    assert card["overall"]["search"]["mean_landmark_recall_at_10"] == 0.0  # failed counts as zero


async def test_resume_skips_existing_results(tmp_path):
    first = FakeService()
    run_dir, _ = await run_all(tmp_path, first)
    before = (run_dir / "search" / "alpha-q1.json").read_text(encoding="utf-8")
    (run_dir / "search" / "alpha-q3.json").unlink()
    second = FakeService(variant="B")
    specs, news = bench.load_specs(tmp_path / "spec")
    counts = await bench.run_tasks(second, specs, news, run_dir, phases=["search"],
                                   disciplines=["alpha"], resume=True)
    assert counts == {"done": 1, "skipped": 4}
    assert second.calls == [("search", "alpha query 3")]
    assert (run_dir / "search" / "alpha-q1.json").read_text(encoding="utf-8") == before
    # failed tasks are skipped by --resume but re-run by --retry-failed
    third = FakeService()
    counts = await bench.run_tasks(third, specs, news, run_dir, phases=["fulltext"],
                                   disciplines=["alpha"], resume=True)
    assert counts == {"skipped": 12}
    counts = await bench.run_tasks(third, specs, news, run_dir, phases=["fulltext"],
                                   disciplines=["alpha"], retry_failed=True)
    assert counts == {"failed": 1, "skipped": 11}


async def test_results_never_hold_article_markdown_beyond_300_chars(tmp_path):
    run_dir, _ = await run_all(tmp_path)
    tail = LONG_BODY[300:420]
    assert tail not in LONG_BODY[:300]
    for phase in ("fulltext", "pages", "news"):
        for path in (run_dir / phase).glob("*.json"):
            text = path.read_text(encoding="utf-8")
            assert tail not in text, path
            assert "Sentence number 0100" not in text, path
    full = json.loads((run_dir / "fulltext" / "alpha-f1.json").read_text(encoding="utf-8"))
    assert full["document"]["first_300"] == LONG_BODY[:300]
    assert full["document"]["headings"] == ["# Introduction"]
    assert full["document"]["content_chars"] == len(LONG_BODY)
    assert "markdown" not in full["document"]
    page = json.loads((run_dir / "pages" / "alpha-p1.json").read_text(encoding="utf-8"))
    assert len(page["first_300"]) == 300 and page["js_suspected"] is False
    tiny = json.loads((run_dir / "pages" / "alpha-p3.json").read_text(encoding="utf-8"))
    assert tiny["js_suspected"] is True


def test_failure_classification():
    cases = {
        "robots.txt disallows this URL.": "robots",
        "HTTP 403 while fetching resource.": "http_403",
        "HTTP 404 while fetching resource.": "http_4xx",
        "HTTP 503 while fetching resource.": "http_5xx",
        "Request exceeded its total time limit.": "timeout",
        "PDF exceeds the 60-page Lite limit.": "parser_limit",
        "Unsupported content type: application/zip": "unsupported_type",
        "Blocked non-public destination.": "network_error",
        "This XML contains metadata or an abstract, not a full article body.": "metadata_only",
        "something odd": "other",
    }
    for text, expected in cases.items():
        assert bench.classify_attempt({"status": "unavailable", "error": text}) == expected, text
    assert bench.classify_attempt({"status": "metadata_only"}) == "metadata_only"
    assert bench.classify_attempt({"status": "needs_review"}) == "needs_review"
    assert bench.classify_attempts([]) == "no_candidate"
    assert bench.classify_attempts([{"status": "metadata_only"},
                                    {"status": "unavailable", "error": "HTTP 403 while fetching resource."}]) == "http_403"


# --------------------------------------------------------------------------- packets and scoring

def write_runs(tmp_path):
    """Two run directories with all five alpha queries searched, overlapping in content."""
    import asyncio

    specs, news = bench.load_specs(write_spec(tmp_path / "spec"))
    for variant, root, label in (("A", "outA", "before"), ("B", "outB", "after")):
        asyncio.run(bench.run_tasks(FakeService(variant=variant), specs, news,
                                    tmp_path / root / label, phases=["search"],
                                    disciplines=["alpha"]))
    return f"{tmp_path / 'outA'}:before,{tmp_path / 'outB'}:after"


def read_tree(root: Path) -> dict:
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


def test_packets_are_blind_deterministic_and_deduplicated(tmp_path, capsys):
    runs = write_runs(tmp_path)
    spec = str(tmp_path / "spec")
    assert bench.main(["packets", "--spec", spec, "--runs", runs, "--out", str(tmp_path / "p1")]) == 0
    assert bench.main(["packets", "--spec", spec, "--runs", runs, "--out", str(tmp_path / "p2")]) == 0
    reversed_runs = ",".join(reversed(runs.split(",")))
    assert bench.main(["packets", "--spec", spec, "--runs", reversed_runs,
                       "--out", str(tmp_path / "p3")]) == 0
    first, second, third = (read_tree(tmp_path / f"p{i}") for i in (1, 2, 3))
    assert first == second                       # deterministic
    for name in ("alpha.json", "alpha.md", "judgment_templates/alpha.json"):
        assert first[name] == third[name]        # independent of the order of --runs
    for name, data in first.items():
        if name == "mapping.json":
            continue
        text = data.decode("utf-8").lower()
        assert "before" not in text and "after" not in text and "rank" not in text, name
        assert "mapping" not in text and "openalex" not in text, name
    packet = json.loads(first["alpha.json"])
    mapping = json.loads(first["mapping.json"])
    assert [r["label"] for r in mapping["runs"]] == ["before", "after"]
    query = packet["queries"][0]
    ids = [i["id"] for i in query["items"]]
    assert len(ids) == len(set(ids)) == 4          # alpha, beta, gamma, delta; gamma/alpha shared
    assert all(i.startswith("r") for i in ids)
    template = json.loads(first["judgment_templates/alpha.json"])
    assert template[query["id"]] == {i: None for i in ids}
    entries = mapping["queries"][query["id"]]["items"]
    shared = [e for e in entries.values() if len(e["appearances"]) == 2]
    assert len(shared) == 2                        # gamma (DOI differs only by case) and alpha
    assert {a["run"] for e in shared for a in e["appearances"]} == {"before", "after"}
    assert "rank" not in json.dumps(packet)


def test_packet_items_hide_sources_unless_requested(tmp_path):
    runs = write_runs(tmp_path)
    spec = str(tmp_path / "spec")
    bench.main(["packets", "--spec", spec, "--runs", runs, "--out", str(tmp_path / "p1")])
    bench.main(["packets", "--spec", spec, "--runs", runs, "--out", str(tmp_path / "p2"),
                "--include-sources"])
    default_packet = json.loads((tmp_path / "p1/alpha.json").read_text(encoding="utf-8"))
    sourced_packet = json.loads((tmp_path / "p2/alpha.json").read_text(encoding="utf-8"))
    assert "sources" not in default_packet["queries"][0]["items"][0]
    assert sourced_packet["queries"][0]["items"][0]["sources"] == ["openalex"]


def test_ranking_metrics_hand_checked():
    # grades: A=2 B=1 C=0 D=2 -> ideal order 2,2,1,0
    grades = {"A": 2, "B": 1, "C": 0, "D": 2}
    ideal = list(grades.values())
    idcg = 2 / math.log2(2) + 2 / math.log2(3) + 1 / math.log2(4)
    run_x = bench.ranking_metrics({1: "A", 2: "B", 3: "C"}, grades, ideal)
    dcg_x = 2 / math.log2(2) + 1 / math.log2(3)
    assert run_x["p_at_10"] == pytest.approx(0.2)
    assert run_x["ndcg_at_10"] == pytest.approx(dcg_x / idcg) == pytest.approx(0.6994, abs=1e-4)
    assert run_x["mean_grade"] == pytest.approx(1.0)
    run_y = bench.ranking_metrics({1: "D", 2: "C"}, grades, ideal)
    assert run_y["p_at_10"] == pytest.approx(0.1)
    assert run_y["ndcg_at_10"] == pytest.approx(2 / idcg) == pytest.approx(0.5316, abs=1e-4)
    # a work repeated within one run is credited once
    repeated = bench.ranking_metrics({1: "A", 2: "A"}, grades, ideal)
    assert repeated["p_at_10"] == pytest.approx(0.1)
    assert repeated["ndcg_at_10"] == pytest.approx(2 / idcg)
    assert bench.ranking_metrics({}, grades, ideal)["ndcg_at_10"] == 0.0
    assert bench.ranking_metrics({1: "C"}, {"C": 0}, [0])["ndcg_at_10"] is None


def make_search_file(run_dir: Path, query_id: str, records: list[dict], recall=0.5, dup=0.0):
    path = bench.result_path(run_dir, "search", query_id)
    bench.write_json(path, {
        "task_id": query_id, "ok": True, "token_estimate": 100, "elapsed_seconds": 2.0,
        "top10": [bench.compact_result(r, i + 1) for i, r in enumerate(records)],
        "metrics": {"landmark_recall_at_10": recall, "duplicate_rate": dup}})


def test_score_end_to_end_hand_checked(tmp_path, capsys):
    spec = write_spec(tmp_path / "spec")
    work = {n: rec(f"Distinct work about {topic}", f"10.7/{n}") for n, topic in
            {"A": "quantum chromodynamics", "B": "medieval pottery glazes",
             "C": "tropical soil fungi", "D": "monetary policy shocks"}.items()}
    run_x, run_y = tmp_path / "outX" / "base", tmp_path / "outY" / "new"
    make_search_file(run_x, "alpha-q1", [work["A"], work["B"], work["C"]], recall=0.5, dup=0.0)
    make_search_file(run_y, "alpha-q1", [work["D"], work["C"]], recall=1.0, dup=0.5)
    runs = f"{tmp_path / 'outX'}:base,{tmp_path / 'outY'}:new"
    packets = tmp_path / "packets"
    assert bench.main(["packets", "--spec", str(spec), "--runs", runs, "--out", str(packets)]) == 0
    packet = json.loads((packets / "alpha.json").read_text(encoding="utf-8"))
    assert [q["id"] for q in packet["queries"]] == ["alpha-q1"]
    by_title = {i["title"]: i["id"] for i in packet["queries"][0]["items"]}
    grade_by_topic = {"quantum": 2, "medieval": 1, "tropical": 0, "monetary": 2}
    filled = {"alpha-q1": {oid: next(g for k, g in grade_by_topic.items() if k in title)
                           for title, oid in by_title.items()}}
    judgments = tmp_path / "judgments"
    bench.write_json(judgments / "alpha.json", filled)
    out = tmp_path / "scores"
    assert bench.main(["score", "--packets", str(packets), "--judgments", str(judgments),
                       "--out", str(out)]) == 0
    card = json.loads((out / "comparison.json").read_text(encoding="utf-8"))
    base, new = card["runs"]["base"]["overall"], card["runs"]["new"]["overall"]
    assert card["baseline"] == "base"
    assert base["p_at_10"] == pytest.approx(0.2) and new["p_at_10"] == pytest.approx(0.1)
    assert base["ndcg_at_10"] == pytest.approx(0.6994, abs=1e-4)
    assert new["ndcg_at_10"] == pytest.approx(0.5316, abs=1e-4)
    assert base["mean_grade"] == pytest.approx(1.0) and new["mean_grade"] == pytest.approx(1.0)
    assert base["landmark_recall_at_10"] == 0.5 and new["landmark_recall_at_10"] == 1.0
    assert new["duplicate_rate"] == 0.5
    assert card["deltas_vs_baseline"]["new"]["overall"]["p_at_10"] == pytest.approx(-0.1)
    assert card["deltas_vs_baseline"]["new"]["disciplines"]["alpha"]["landmark_recall_at_10"] == 0.5
    assert "| p_at_10 |" in (out / "comparison.md").read_text(encoding="utf-8")


def test_score_rejects_incomplete_or_invalid_judgments(tmp_path, capsys):
    runs = write_runs(tmp_path)
    packets = tmp_path / "packets"
    bench.main(["packets", "--spec", str(tmp_path / "spec"), "--runs", runs, "--out", str(packets)])
    template = json.loads((packets / "judgment_templates/alpha.json").read_text(encoding="utf-8"))
    judgments = tmp_path / "judgments"
    bench.write_json(judgments / "alpha.json", template)  # all null
    capsys.readouterr()
    assert bench.main(["score", "--packets", str(packets), "--judgments", str(judgments),
                       "--out", str(tmp_path / "o")]) == 2
    assert "is not graded" in capsys.readouterr().err
    first_query = next(iter(template))
    for oid in template[first_query]:
        template[first_query][oid] = 3
    template["unknown-q"] = {}
    bench.write_json(judgments / "alpha.json", template)
    assert bench.main(["score", "--packets", str(packets), "--judgments", str(judgments),
                       "--out", str(tmp_path / "o")]) == 2
    err = capsys.readouterr().err
    assert "invalid grade 3" in err and "unknown query id 'unknown-q'" in err
    (judgments / "alpha.json").unlink()
    assert bench.main(["score", "--packets", str(packets), "--judgments", str(judgments),
                       "--out", str(tmp_path / "o")]) == 2
    assert "judgments file is missing" in capsys.readouterr().err


# --------------------------------------------------------------------------- CLI / factory

FACTORY_SOURCE = '''
import pathlib

class Svc:
    fetcher = None
    async def search_literature(self, query, limit=10):
        return {"results": [{"title": "T " + query, "doi": "10.1/x", "year": 2020,
                             "authors": ["A B"], "abstract": "abs"}],
                "sources": [{"source": "fake", "status": "ok"}], "status": "ok"}

def build():
    return Svc(), None

async def abuild():
    marker = pathlib.Path(%r)
    async def closer():
        marker.write_text("closed", encoding="utf-8")
    return Svc(), closer

def broken():
    return Svc()
'''


def test_service_factory_loading(tmp_path, capsys):
    marker = tmp_path / "closed.txt"
    factory = tmp_path / "factory.py"
    factory.write_text(FACTORY_SOURCE % str(marker), encoding="utf-8")
    spec = str(write_spec(tmp_path / "spec"))
    base = ["run", "--spec", spec, "--phases", "search", "--disciplines", "alpha"]
    assert bench.main(base + ["--out", str(tmp_path / "o1"), "--label", "sync",
                              "--service-factory", f"{factory}:build"]) == 0
    assert not marker.exists()
    assert bench.main(base + ["--out", str(tmp_path / "o2"), "--label", "async",
                              "--service-factory", f"{factory}:abuild"]) == 0
    assert marker.read_text(encoding="utf-8") == "closed"
    run_dir = tmp_path / "o2" / "async"
    assert len(list((run_dir / "search").glob("*.json"))) == 5
    assert bench.main(base + ["--out", str(tmp_path / "o5"), "--label", "nb", "--news-bodies", "all",
                              "--service-factory", f"{factory}:build"]) == 0
    news_run = json.loads((tmp_path / "o5/nb/run.json").read_text(encoding="utf-8"))
    assert news_run["sessions"][0]["news_bodies"] == "all"
    card = json.loads((run_dir / "scorecard.json").read_text(encoding="utf-8"))
    assert card["overall"]["search"]["tasks"] == 5
    meta = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))
    session = meta["sessions"][0]
    assert session["python"] and session["started_at"] and session["finished_at"]
    assert session["local_crawler_file"] and session["package_sha256"]
    # an existing label needs --resume
    capsys.readouterr()
    assert bench.main(base + ["--out", str(tmp_path / "o2"), "--label", "async",
                              "--service-factory", f"{factory}:build"]) == 2
    assert "--resume" in capsys.readouterr().err
    assert bench.main(base + ["--out", str(tmp_path / "o2"), "--label", "async", "--resume",
                              "--service-factory", f"{factory}:build"]) == 0
    assert len(json.loads((run_dir / "run.json").read_text(encoding="utf-8"))["sessions"]) == 2
    for bad in (f"{factory}:broken", f"{factory}:missing", "no-colon.py", f"{tmp_path}/none.py:build"):
        assert bench.main(base + ["--out", str(tmp_path / "o3"), "--label", "bad",
                                  "--service-factory", bad]) == 2
    assert bench.main(base + ["--out", str(tmp_path / "o4"), "--label", "x/y",
                              "--service-factory", f"{factory}:build"]) == 2


def test_unknown_phase_and_discipline_are_reported(tmp_path, capsys):
    spec = str(write_spec(tmp_path / "spec"))
    common = ["run", "--spec", spec, "--out", str(tmp_path / "o"), "--label", "l"]
    assert bench.main(common + ["--phases", "search,bogus"]) == 2
    assert "unknown phase" in capsys.readouterr().err
    assert bench.main(common + ["--disciplines", "nope"]) == 2
    assert "unknown discipline" in capsys.readouterr().err
