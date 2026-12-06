import importlib.util
import json
from pathlib import Path

import pytest

_spec = importlib.util.spec_from_file_location("collector_policy", Path(__file__).resolve().parents[1] / "scripts/collect_expansion_corpus.py")
c = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(c)


@pytest.fixture
def state(tmp_path, monkeypatch):
    data, docs = tmp_path / "data", tmp_path / "docs"
    (data / "incoming").mkdir(parents=True)
    docs.mkdir()
    monkeypatch.setattr(c, "DATA", data)
    monkeypatch.setattr(c, "DOCS", docs)
    value = c.State()
    yield value
    value.db.close()
    value.lock_file.close()


@pytest.mark.parametrize("flags", [
    {"full_text": False}, {"content_scope": "abstract_metadata_or_references"},
    {"content_scope": "cover_metadata_only"}, {"quality": {"body_usable": False}},
])
def test_explicit_unusable_or_nonbody_never_admitted(flags):
    page = {"title": "Research article", "markdown": "Substantive prose. " * 200, "engine": "html", **flags}
    assert c.admission(page, "https://university.example.edu/article/1", "text/html")[0] is False


def test_xhtml_is_html_and_nonarticle_xml_is_not_jats():
    assert c.document_type("https://example.edu/page.xhtml", "application/xhtml+xml", "html") == "html"
    assert c.document_type("https://example.edu/data.xml", "application/xml", "other") == "xml"
    assert c.document_type("https://example.edu/article.xml", "application/xml", "jats") == "jats_xml"


def test_seed_role_is_recomputed_for_actual_child_and_origin():
    rule = {"discovery_only": True, "count_as_main_text": False,
            "scopes": ["https://example.edu/book/"], "allowed_body_url_patterns": [r"/book/chapter/[0-9]+/$"]}
    assert not c.scoped_unit(rule, "https://example.edu/book/")
    assert c.scoped_unit(rule, "https://example.edu/book/chapter/1/")
    assert not c.scoped_unit(rule, "https://elsewhere.edu/book/chapter/1/")


def test_explicit_course_and_book_caps_cannot_expand():
    assert c.explicit_budget({"book_id": "book1", "book_max_documents": 200}) == ("book:book1", 20)
    assert c.explicit_budget({"course_id": "course1", "course_max_documents": 200}) == ("course1", 40)


def test_exact_declared_body_beats_tied_discovery_scope_and_group_survives_redirect(state):
    url = "https://example.edu/uploads/essay.pdf"
    records = [
        {"url": "https://example.edu/book/", "candidate_kind": "seed", "book_id": "b1", "scopes": [url], "discovery_only": True},
        {"url": url, "candidate_kind": "fulltext", "book_id": "b1", "scopes": [url]},
    ]
    (c.DATA / "incoming" / "rules.jsonl").write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")
    state.refresh_scope_rules()
    assert state.scope_rule(url)[0]["candidate_kind"] == "fulltext"
    assert state.budget_for("https://cdn.example.edu/redirected.pdf", {"book_id": "b1"}) == ("book:b1", 20)
    assert state.scope_rule("https://other.example.edu/none") is None
    assert state.scope_rule("https://other.example.edu/none") is None


def test_raw_navigation_links_are_discovered_even_when_extractor_omits_them():
    class Queue:
        def __init__(self): self.items = []
        def enqueue(self, item): self.items.append(item)
    state = Queue()
    seed = {"url": "https://example.edu/book/", "candidate_kind": "seed", "max_depth": 2,
            "scopes": ["https://example.edu/book/"], "allowed_body_url_patterns": ["/chapter/"]}
    response = c.FetchResult(seed["url"], b'<a href="chapter/1/">One</a><a href="chapter/2/">Two</a>', "text/html", 200)
    c.discover(state, seed, {"links": ["https://example.edu/book/chapter/1/"]}, response)
    assert {r["url"] for r in state.items} == {"https://example.edu/book/chapter/1/", "https://example.edu/book/chapter/2/"}
    assert all(not r["discovery_only"] for r in state.items)
    c.discover(state, seed, {"links": []}, response)
    assert len(state.items) == 2


@pytest.mark.parametrize("url", ["https://www.sapiens.org/culture/", "https://ocw.mit.edu/courses/18-01/pages/calendar/"])
def test_known_indexes_excluded_without_excluding_adjacent_articles(url):
    page = {"title": "Schedule and articles", "markdown": "Long content. " * 200, "engine": "html"}
    assert not c.admission(page, url, "text/html")[0]
    assert c.admission(page, url + "substantive-article/", "text/html")[0]


def _overlay(state, tmp_path, rows):
    manifest = tmp_path / "manifest.jsonl"
    manifest.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    (c.DOCS / "canonical-overlay.json").write_text(json.dumps({"manifest_path": str(manifest), "manifest_sha256": c.digest(manifest.read_bytes())}), encoding="utf-8")


def test_overlay_requires_raw_path_and_literal_identity(state, tmp_path):
    text = tmp_path / "text.md"
    text.write_bytes(b"actual complete body")
    row = {"id": "x", "fulltext_eligible": True, "raw_sha256": "1" * 64,
           "text_path": str(text), "text_sha256": c.digest(text.read_bytes()), "literal_body_sha256": c.digest(text.read_bytes())}
    _overlay(state, tmp_path, [row])
    with pytest.raises(ValueError, match="literal text"):
        state.load_canonical_overlay()


def test_overlay_rechecks_each_claimed_hash_for_a_shared_raw_path(state, tmp_path):
    raw = tmp_path / "raw.html"
    raw.write_bytes(b"source")
    _overlay(state, tmp_path, [{"id": "a", "fulltext_eligible": False, "raw_path": str(raw), "raw_sha256": c.digest(raw.read_bytes())},
                               {"id": "b", "fulltext_eligible": False, "raw_path": str(raw), "raw_sha256": "0" * 64}])
    with pytest.raises(ValueError, match="raw hash mismatch"):
        state.load_canonical_overlay()


@pytest.mark.parametrize("primary_fails", [False, True])
def test_mock_scheduler_same_work_serializes_and_falls_back(monkeypatch, primary_fails):
    import asyncio
    import sqlite3
    import tempfile
    from types import SimpleNamespace
    import local_crawler.service as service_module

    # A clean clone has no data directory; create only the scratch parent here.
    sandbox_data = c.ROOT / "data"
    sandbox_data.mkdir(exist_ok=True)
    # Validate the disposable test directory before its context-managed cleanup.
    with tempfile.TemporaryDirectory(prefix="collector-policy-test-", dir=sandbox_data) as directory:
        root = Path(directory).resolve()
        assert root.is_relative_to((c.ROOT / "data").resolve())
        data, docs = root / "data", root / "docs"
        (data / "incoming").mkdir(parents=True)
        docs.mkdir()
        metadata = data / "provider.json"
        metadata.write_text("{}", encoding="utf-8")
        primary = "https://documents.worldbank.org/curated/en/00123/pdf/primary.pdf"
        alternative = "https://documents.worldbank.org/curated/en/00123/text/alternative.txt"
        other = "https://documents.worldbank.org/curated/en/00456/pdf/other.pdf"
        items = []
        for url, identifier in [(primary, "10"), (alternative, "10"), (other, "20")]:
            items.append({"url": url, "discipline": "social_sciences", "provider": "worldbank",
                          "work_id": "worldbank:" + identifier, "identifiers": {"worldbank": identifier},
                          "doi": "10.1234/work" + identifier, "source_channel": "government",
                          "metadata_path": metadata.relative_to(c.ROOT).as_posix(), "candidate_kind": "fulltext",
                          "document_type": "pdf" if url.endswith(".pdf") else "text"})
        (data / "incoming" / "items.jsonl").write_text("".join(json.dumps(r) + "\n" for r in items), encoding="utf-8")
        calls, running = [], set()
        observed_concurrency = []

        class FakeFetcher:
            def __init__(self, **kwargs): pass
            async def fetch(self, url, **kwargs):
                calls.append(url)
                running.add(url)
                observed_concurrency.append(set(running))
                await asyncio.sleep(0.01)
                running.remove(url)
                return c.FetchResult(url, b"%PDF-mocked-scheduler-source", "application/pdf", 200)
            async def aclose(self): pass

        class FakeService:
            def __init__(self, *args, fetcher, **kwargs): self.fetcher = fetcher
            async def _scrape(self, url, *args):
                await self.fetcher.fetch(url)
                if primary_fails and url == primary:
                    raise ValueError("simulated primary parsing failure")
                return {"final_url": url, "title": "Mock complete report", "engine": "pypdf",
                        "markdown": "Complete substantive report prose. " * 100, "page_count": 1}
            async def aclose(self): await self.fetcher.aclose()

        monkeypatch.setattr(c, "DATA", data)
        monkeypatch.setattr(c, "DOCS", docs)
        monkeypatch.setattr(c, "SafeFetcher", FakeFetcher)
        monkeypatch.setattr(c, "shutil", SimpleNamespace(
            disk_usage=lambda path: SimpleNamespace(free=20_000_000_000)))
        monkeypatch.setattr(c.State, "baseline", lambda self: None)
        monkeypatch.setattr(service_module, "CrawlerService", FakeService)
        asyncio.run(c.run(SimpleNamespace(ingest_only=False, run_seconds=5, idle_seconds=0)))
        db = sqlite3.connect(data / "checkpoint.sqlite")
        states = dict(db.execute("SELECT url,status FROM tasks"))
        db.close()
        assert calls.count(primary) == 1 and calls.count(other) == 1
        assert any(primary in group and other in group for group in observed_concurrency)
        if primary_fails:
            assert calls.count(alternative) == 1
            assert states[primary] == "failed" and states[alternative] == "success"
            assert len(list((data / "raw").glob("*"))) == 3
        else:
            assert alternative not in calls
            assert states[alternative] == c.RENDITION_HOLD
            assert len(list((data / "raw").glob("*"))) == 2


def test_unimplemented_article_rights_guards_fail_closed():
    assert not c.seed_guards_supported({"required_item_filters": ["Republish required"], "allowed_body_url_patterns": ["/article/"]})
    assert not c.seed_guards_supported({"requires_discovery_guards": True, "discovery_only": True})
    assert c.seed_guards_supported({"requires_discovery_guards": True, "allowed_body_url_patterns": ["/chapter/"]})


def test_verified_canonical_overlay_changes_counts_and_ignores_stale_doi_owner(state, tmp_path):
    raw = tmp_path / "source.html"
    raw.write_bytes(b"archived source")
    text = tmp_path / "body.md"
    text.write_bytes(b"literal scholarly body")
    row = {"id": "canonical-x", "status": "success", "discipline": "writing_language",
           "source_family": "test_family", "original_url": "https://example.edu/book/chapter/1/",
           "canonical_url": "https://cdn.example.edu/final", "book_id": "stable-book",
           "doi": "10.1234/example", "raw_path": str(raw), "raw_sha256": c.digest(raw.read_bytes()),
           "text_path": str(text), "text_sha256": c.digest(text.read_bytes()),
           "literal_body_sha256": c.digest(text.read_bytes()), "fulltext_eligible": True}
    state.inventory(row | {"fulltext_eligible": False})
    state.remember("doi", "10.1234/example", "stale-nonbody-record", "test")
    _overlay(state, tmp_path, [row])
    state.load_canonical_overlay()
    assert state.counts()["total"] == 1
    assert state.counts()["course"]["book:stable-book"] == 1
    assert state.admitted_doi_owner("10.1234/example") == "canonical-x"


def test_explicit_extra_review_and_contains_roots_are_applied(state, tmp_path):
    rows = []
    for identifier in ["whole", "chapter", "landing"]:
        raw = tmp_path / (identifier + ".raw")
        raw.write_bytes(identifier.encode())
        text = tmp_path / (identifier + ".md")
        text.write_bytes((identifier + " literal body").encode())
        row = {"id": identifier, "status": "success", "discipline": "writing_language", "source_family": "fixture",
               "original_url": "https://example.edu/" + identifier, "fulltext_eligible": True,
               "raw_path": str(raw), "raw_sha256": c.digest(raw.read_bytes()), "text_path": str(text),
               "literal_body_sha256": c.digest(text.read_bytes()), "text_sha256": c.digest(text.read_bytes())}
        state.inventory(row)
        rows.append(row)
    _overlay(state, tmp_path, rows)
    review = tmp_path / "additional-review.json"
    review.write_text(json.dumps({"schema_version": "expansion-corpus-review-decisions-1", "decisions": [
        {"capture_id": "landing", "raw_sha256": rows[2]["raw_sha256"], "decision": "exclude_main_text",
         "applies_to": "source_identity", "content_role": "landing_page", "reason": "Reviewed source landing wrapper",
         "evidence": {"locator": "saved source article metadata"}}]}), encoding="utf-8")
    work = tmp_path / "additional-work.json"
    work.write_text(json.dumps({"schema_version": "expansion-work-evidence-1", "reviewed_relationships": [
        {"id": "whole-contains-chapter", "relationship": "contains",
         "left": {"capture_id": "whole", "raw_sha256": rows[0]["raw_sha256"]},
         "right": {"capture_id": "chapter", "raw_sha256": rows[1]["raw_sha256"]},
         "evidence": {"basis": "Reviewed whole work includes the complete source-defined chapter"}}]}), encoding="utf-8")
    config_path = c.DOCS / "canonical-overlay.json"
    config = json.loads(config_path.read_text(encoding="utf-8"))
    config.update(review_roots=[{"path": str(review), "sha256": c.digest(review.read_bytes())}],
                  work_roots=[{"path": str(work), "sha256": c.digest(work.read_bytes())}])
    config_path.write_text(json.dumps(config), encoding="utf-8")
    state.load_canonical_overlay()
    assert state.counts()["total"] == 1
    assert not state._materialized_by_id["landing"]["fulltext_eligible"]
    assert state._materialized_by_id["whole"]["counted_as_independent_work"]
    assert not state._materialized_by_id["chapter"]["counted_as_independent_work"]


@pytest.mark.parametrize("url", ["https://www.propublica.org/article/a", "https://features.propublica.org/a"])
def test_propublica_future_html_is_source_policy_held(state, url):
    state.enqueue({"url": url, "discipline": "social_sciences", "source_channel": "news", "candidate_kind": "fulltext"})
    assert state.db.execute("SELECT status FROM tasks WHERE url=?", (url,)).fetchone()[0] == "source_policy_hold"


@pytest.mark.parametrize("pattern", [
    r"^https://journals.example.edu/article/download/",
    r"^/article/download/",
])
def test_full_url_and_path_selectors_preserve_exact_origin_guard(pattern):
    rule = {"url": "https://journals.example.edu/issue/archive", "discovery_only": True,
            "scopes": ["https://journals.example.edu/"], "allowed_body_url_patterns": [pattern]}
    assert c.scoped_unit(rule, "https://journals.example.edu/article/download/10/20")
    assert not c.scoped_unit(rule, "https://other.example.edu/article/download/10/20")
    assert not c.scoped_unit(rule, "https://journals.example.edu/issue/archive")
    assert not c.scoped_unit(rule, "https://journals.example.edu/issue/archive?next=https://journals.example.edu/article/download/10/20")


@pytest.mark.parametrize("url,scope", [
    ("https://ojs.ub.uni-konstanz.de/sub/index.php/sub/article/download/1328/1278/2166", "https://ojs.ub.uni-konstanz.de/sub/index.php/sub/"),
    ("https://journals.linguisticsociety.org/proceedings/index.php/SALT/article/download/35.019/Ye-SALT35/14189", "https://journals.linguisticsociety.org/proceedings/index.php/SALT/"),
    ("https://semprag.org/index.php/sp/article/download/sp.19.1/3127/14605", "https://semprag.org/index.php/sp/"),
])
def test_actual_ojs_download_links_pass_discover_but_generic_query_foreign_zip_do_not(url, scope):
    import re
    class Queue:
        def __init__(self): self.items = []
        def enqueue(self, item): self.items.append(item)
    queue = Queue()
    prefix = scope + "article/download/"
    seed = {"url": scope + "issue/archive", "candidate_kind": "seed", "discovery_only": True,
            "max_depth": 3, "scopes": [scope], "allowed_body_url_patterns": ["^" + re.escape(prefix)]}
    links = [url, url + "?download=1", "https://foreign.example.edu/article/download/1/2/3",
             scope + "download/generic.pdf", prefix + "bundle.zip", scope + "search/article/download/file.pdf"]
    raw = "".join('<a href="' + link + '">resource</a>' for link in links).encode()
    c.discover(queue, seed, {"links": []}, c.FetchResult(seed["url"], raw, "text/html", 200))
    assert [item["url"] for item in queue.items] == [url]
    assert queue.items[0]["count_as_main_text"] is True
    generic = Queue()
    c.discover(generic, {"url": seed["url"], "candidate_kind": "seed", "scopes": [scope], "max_depth": 3},
               {"links": [url]}, None)
    assert generic.items == []
