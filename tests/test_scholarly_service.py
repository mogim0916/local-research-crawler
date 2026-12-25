"""Research workflows must distinguish metadata, access failures and actual bodies."""

from types import SimpleNamespace
import hashlib

import pytest
from fastmcp import Client
from fastapi.testclient import TestClient

from local_crawler.config import Settings
from local_crawler.network import FetchResult
from local_crawler.server import build_mcp, create_http_app
from local_crawler.service import CrawlerService
from local_crawler.pmc_fulltext import pmc_fulltext_url


API = "https://www.ebi.ac.uk/europepmc/webservices/rest/PMC12345/fullTextXML"
# read_paper accepts a PDF as the article only with real body evidence: >= 2 pages, >= 6,000 chars.
BODY = "The participants completed the task and their responses were recorded in sessions. " * 40


def body_pdf(marker: str) -> bytes:
    from test_documents import make_pdf
    return make_pdf(f"{marker} {BODY}", BODY)
TOKEN = "scholarly-test-token-with-at-least-32-characters"
JATS = b'''<?xml version="1.0"?><article><front><article-meta>
<article-id pub-id-type="doi">10.1000/test</article-id>
<title-group><article-title>Research fidelity experiment</article-title></title-group>
<abstract><p>This is an abstract, not the experiment body.</p></abstract>
</article-meta></front><body><sec><title>Results</title>
<p>Unique body observation: participants considered intentions and outcomes separately.
The measured contrast concerns judgments in this experiment, not moral character.</p>
</sec></body></article>'''


class Fetcher:
    def __init__(self):
        self.calls = []
        self.responses = {API: FetchResult(API, JATS, "application/xml", 200)}

    async def fetch(self, url, **kwargs):
        self.calls.append((url, kwargs))
        response = self.responses.get(url, ValueError("Document unavailable"))
        if isinstance(response, Exception):
            raise response
        return response

    async def aclose(self):
        pass


@pytest.fixture
def crawler(tmp_path):
    return CrawlerService(Settings(db_path=tmp_path / "archive.db", bearer_token=TOKEN),
                          fetcher=Fetcher())


async def test_official_jats_fulltext_is_stored_and_can_be_read_offline(crawler):
    result = await crawler.read_paper(API)
    assert result["status"] == "read"
    assert result["document"]["engine"] == "jats"
    assert "Unique body observation" in result["document"]["markdown"]
    assert crawler.fetcher.calls == [(API, {"respect_robots": False, "scope_prefix": API})]
    crawler.fetcher.responses.clear()
    again = await crawler.read_paper(API)
    assert again["document"]["cached"] is True
    assert len(crawler.fetcher.calls) == 1
    assert crawler.search_archive("intentions outcomes")[0]["url"] == API
    assert "Unique body observation" in crawler.read_archive(API)["markdown"]


async def test_abstract_only_xml_is_not_archived_as_a_paper(crawler):
    content = JATS.split(b"<body>")[0] + b"</article>"
    crawler.fetcher.responses[API] = FetchResult(API, content, "application/xml", 200)
    result = await crawler.read_paper(API)
    assert result["status"] == "unavailable"
    assert result["document"] is None
    assert "not a full article" in result["attempts"][0]["error"]
    assert crawler.search_archive("experiment") == []


async def test_generic_xml_does_not_receive_api_robots_exception(crawler):
    url = "https://publisher.example/article.xml"
    crawler.fetcher.responses[url] = FetchResult(url, JATS, "application/xml", 200)
    await crawler.scrape_url(url)
    assert crawler.fetcher.calls == [(url, {"scope_prefix": None})]


async def test_pmc_identifier_reads_exact_official_body_without_metadata_search(crawler):
    from test_pmc_fulltext import article, envelope
    url = pmc_fulltext_url("PMC4383902")
    crawler.fetcher.responses[url] = FetchResult(url, envelope(article()), "application/xml", 200)
    crawler.scholarly = SimpleNamespace()  # no discovery/index lookup needed
    result = await crawler.read_paper("https://pmc.ncbi.nlm.nih.gov/articles/PMC4383902/")
    assert result["status"] == "read"
    assert result["body_presence"] == "structured_article_body"
    assert result["document"]["url"] == url
    assert "Observed measurements" in result["document"]["markdown"]
    assert len(crawler.fetcher.calls) == 1
    assert crawler.fetcher.calls[0][1]["respect_robots"] is False


async def test_wrong_pmc_work_is_not_archived(crawler):
    from test_pmc_fulltext import article, envelope
    url = pmc_fulltext_url("PMC4383902")
    crawler.fetcher.responses[url] = FetchResult(url, envelope(article("PMC11260570")), "application/xml", 200)
    result = await crawler.read_paper("pmcid:PMC4383902")
    assert result["status"] == "unavailable"
    assert result["body_presence"] == "not_read"
    assert crawler.search_archive("Observed") == []


async def test_identifier_resolves_then_tries_body_candidates_and_keeps_failures(crawler):
    blocked = "https://publisher.example/blocked.xml"
    record = {"title": "Source metadata", "doi": "10.1000/test",
              "fulltext_urls": [{"url": blocked, "format": "jats"},
                                {"url": API, "format": "jats"}]}

    async def resolve(identifier, sources=None, *, refresh=False):
        assert identifier == "doi:10.1000/test"
        return {"results": [record], "sources": [{"source": "fixture", "status": "ok"}]}

    crawler.scholarly.resolve = resolve
    result = await crawler.read_paper("doi:10.1000/test")
    assert result["status"] == "read"
    assert result["paper"]["title"] == "Source metadata"
    assert result["document"]["title"] == "Research fidelity experiment"
    assert [r["status"] for r in result["attempts"]] == ["unavailable", "read"]


async def test_metadata_without_fulltext_remains_unavailable(crawler):
    async def resolve(identifier, sources=None, *, refresh=False):
        return {"results": [{"title": "Only a citation", "abstract": "Metadata abstract"}]}

    crawler.scholarly.resolve = resolve
    result = await crawler.read_paper("doi:10.1000/test")
    assert result["status"] == "unavailable"
    assert result["document"] is None
    assert crawler.fetcher.calls == []


async def test_html_metadata_record_follows_only_validated_article_file(crawler):
    from test_scholarly_landing import KOREA, _korea
    from local_crawler.extraction import extract_html_page

    raw = _korea()
    pdf, = extract_html_page(raw, KOREA)["scholarly_landing"]["full_text_links"]
    crawler.fetcher.responses[KOREA] = FetchResult(KOREA, raw, "text/html", 200)
    crawler.fetcher.responses[pdf] = FetchResult(pdf, body_pdf("Actual article body observation"), "application/pdf", 200)
    result = await crawler.read_paper(KOREA)
    assert result["status"] == "read"
    assert [item["status"] for item in result["attempts"]] == ["metadata_only", "read"]
    assert result["document"]["url"] == pdf
    assert result["body_presence"] == "unverified"
    assert "Actual article body observation" in result["document"]["markdown"]
    assert crawler.read_archive(KOREA)["full_text"] is False
    assert [call[0] for call in crawler.fetcher.calls] == [KOREA, pdf]
    assert all(call[1] == {"scope_prefix": None} for call in crawler.fetcher.calls)


async def test_metadata_record_with_inaccessible_body_does_not_report_read(crawler):
    from test_scholarly_landing import KOREA, _korea

    crawler.fetcher.responses[KOREA] = FetchResult(KOREA, _korea(), "text/html", 200)
    result = await crawler.read_paper(KOREA)
    assert result["status"] == "unavailable"
    assert result["document"] is None
    assert result["body_presence"] == "not_read"
    assert [item["status"] for item in result["attempts"]] == ["metadata_only", "unavailable"]


async def test_landing_followups_are_unique_and_share_the_three_attempt_budget(crawler):
    urls = [f"https://publisher.example/article/{i}" for i in range(5)]
    calls = []

    async def scrape(url, mode, ttl_hours, **options):
        calls.append(url)
        return {"full_text": False, "engine": "fixture", "markdown": "Only metadata",
                "content_scope": "abstract_metadata_or_references",
                "scholarly_landing": {"full_text_links": [url, *urls[1:]]}}

    crawler._scrape = scrape
    result = await crawler.read_paper(urls[0])
    assert calls == urls[:3]
    assert len(result["attempts"]) == 3
    assert result["status"] == "unavailable"


async def test_metadata_candidate_does_not_stop_other_resolved_bodies(crawler):
    landing = "https://publisher.example/article"
    body = "https://publisher.example/article-full"

    async def resolve(identifier, sources=None, *, refresh=False):
        return {"results": [{"fulltext_urls": [{"url": landing, "format": "html"},
                                                {"url": body, "format": "html"}]}]}

    async def scrape(url, mode, ttl_hours, **options):
        if url == landing:
            return {"full_text": False, "content_scope": "abstract_metadata_or_references"}
        return {"engine": "trafilatura", "markdown": "Observed body. " * 700, "url": url}

    crawler.scholarly.resolve = resolve
    crawler._scrape = scrape
    result = await crawler.read_paper("doi:10.1000/test")
    assert [item["status"] for item in result["attempts"]] == ["metadata_only", "read"]
    assert result["document"]["url"] == body


async def test_known_unusable_extraction_is_not_successfully_read(crawler):
    async def scrape(url, mode, ttl_hours, **options):
        return {"engine": "pypdf", "markdown": "/GX/GX/GX", "full_text": False,
                "content_scope": "suspect_text_extraction",
                "quality": {"body_usable": False, "body_usable_reasons": ["glyph_name_runs"]}}

    crawler._scrape = scrape
    result = await crawler.read_paper("https://publisher.example/paper.pdf")
    assert result["status"] == "unavailable"
    assert result["document"] is None
    assert result["attempts"][0]["status"] == "needs_review"
    assert result["attempts"][0]["body_usable_reasons"] == ["glyph_name_runs"]


async def test_fresh_read_exposes_exact_review_warning_before_cache_reuse(crawler, monkeypatch):
    first = await crawler._scrape(API, "static", 0)
    decision = {"capture_id": "review-fixture", "decision": "annotate_extraction",
                "applies_to": "extraction_revision", "reason": "Verified extraction limitation.",
                "evidence": {"source_url": API},
                "markdown_sha256": hashlib.sha256(first["markdown"].encode()).hexdigest()}
    monkeypatch.setattr("local_crawler.review_registry._evidence", lambda: {"decisions": [decision]})
    read = await crawler.read_paper(API, ttl_hours=0)
    assert decision["reason"] in read["document"]["warnings"]
    assert read["document"]["quality"]["reviewed_extraction_findings"] == [decision]
    assert read["document"]["markdown"] == first["markdown"]


async def test_reviewed_body_hold_reaches_fresh_read_and_archive_reuse(crawler, monkeypatch):
    first = await crawler._scrape(API, "static", 0)
    decision = {"capture_id": "reviewed-unusable-fixture", "decision": "hold_extraction",
                "applies_to": "literal_markdown", "raw_sha256": "a" * 64,
                "reason": "Original-source comparison found missing body text.",
                "evidence": {"source_url": API},
                "markdown_sha256": hashlib.sha256(first["markdown"].encode()).hexdigest()}
    monkeypatch.setattr("local_crawler.review_registry._evidence", lambda: {"decisions": [decision]})
    for ttl in (0, 24):
        result = await crawler.read_paper(API, ttl_hours=ttl)
        assert result["status"] == "unavailable"
        assert result["attempts"][0]["status"] == "needs_review"
        assert "reviewed_extraction_hold" in result["attempts"][0]["body_usable_reasons"]
        assert decision["reason"] in result["attempts"][0]["warnings"]
    archived = crawler.read_archive(API)
    assert archived["full_text"] is False
    assert archived["markdown"] == first["markdown"]


async def test_new_mcp_tools_forward_search_options_and_read_fulltext(crawler):
    async def search(query, **kwargs):
        assert query == "moral judgment"
        assert kwargs["sources"] == ["pubmed", "crossref"]
        assert kwargs["year_from"] == 2000
        assert kwargs["refresh"] is True
        return {"results": [], "sources": [{"source": "pubmed", "status": "error"}],
                "warnings": ["Fixture upstream unavailable"]}

    crawler.scholarly.search = search
    async with Client(build_mcp(crawler)) as client:
        search_result = await client.call_tool("search_literature", {
            "query": "moral judgment", "sources": ["pubmed", "crossref"], "year_from": 2000,
            "refresh": True,
        })
        assert search_result.data["sources"][0]["status"] == "error"
        read_result = await client.call_tool("read_paper", {"identifier": API})
        assert read_result.data["status"] == "read"
        assert read_result.data["document"]["full_text"] is True


async def test_search_literature_is_compact_by_default_and_full_detail_is_opt_in(crawler):
    seen = []

    async def search(query, **kwargs):
        seen.append(kwargs["detail"])
        return {"results": [], "sources": [], "warnings": []}

    crawler.scholarly.search = search
    await crawler.search_literature("moral judgment")
    await crawler.search_literature("moral judgment", detail="full")
    # The service keeps full metadata for selected-URL citation handoff before projection.
    assert seen == ["full", "full"]
    async with Client(build_mcp(crawler)) as client:
        await client.call_tool("search_literature", {"query": "moral judgment"})
        await client.call_tool("search_literature", {"query": "moral judgment", "detail": "full"})
        with pytest.raises(Exception):
            await client.call_tool("search_literature", {"query": "moral judgment", "detail": "verbose"})
    assert seen == ["full", "full", "full", "full"]


def test_rest_and_cli_expose_detail(crawler, monkeypatch, tmp_path, capsys):
    seen = []

    async def search(query, **kwargs):
        seen.append(kwargs["detail"])
        return {"results": [], "sources": [], "warnings": []}

    crawler.scholarly.search = search
    auth = {"Authorization": f"Bearer {TOKEN}"}
    with TestClient(create_http_app(crawler.settings, crawler)) as client:
        assert client.post("/api/literature/search", headers=auth, json={"query": "topic"}).status_code == 200
        assert client.post("/api/literature/search", headers=auth,
                           json={"query": "topic", "detail": "full"}).status_code == 200
        assert client.post("/api/literature/search", headers=auth,
                           json={"query": "topic", "detail": "huge"}).status_code == 422
    assert seen == ["full", "full"]

    from local_crawler import server
    forwarded = {}

    class Stub:
        def __init__(self, settings):
            pass

        async def search_literature(self, **kwargs):
            forwarded.update(kwargs)
            return {"results": []}

        async def aclose(self):
            pass

    monkeypatch.setattr(server, "CrawlerService", Stub)
    monkeypatch.chdir(tmp_path)
    for flags, expected in (([], "compact"), (["--detail", "full"], "full")):
        monkeypatch.setattr("sys.argv", ["local-crawler", "--project-dir", str(tmp_path), "literature",
                                         "topic", *flags])
        server.main()
        assert forwarded["detail"] == expected
    capsys.readouterr()


def test_rest_resolve_and_read_forward_metadata_refresh(crawler):
    calls = []

    async def resolve(identifier, sources=None, *, refresh=False):
        calls.append((identifier, sources, refresh))
        return {"results": [], "sources": [], "warnings": []}

    crawler.scholarly.resolve = resolve
    auth = {"Authorization": f"Bearer {TOKEN}"}
    with TestClient(create_http_app(crawler.settings, crawler)) as client:
        for route in ("resolve", "read"):
            response = client.post(f"/api/literature/{route}", headers=auth, json={
                "identifier": "doi:10.1000/test", "sources": ["crossref"], "refresh": True,
            })
            assert response.status_code == 200
    assert calls == [("doi:10.1000/test", ["crossref"], True)] * 2


async def test_public_document_search_retains_results_when_one_provider_fails(crawler):
    async def working(query, **kwargs):
        return {"status": "ok", "results": [{"id": "official-1", "title": "Education report",
                "landing_url": "https://institution.example/report", "metadata_only": True}],
                "total_reported": 1, "warnings": []}

    async def failing(query, **kwargs):
        return {"status": "error", "results": [], "warnings": ["HTTP unavailable"],
                "errors": [{"code": "network_error"}]}

    crawler.public_documents = {"worldbank": SimpleNamespace(search=working),
                                "federalregister": SimpleNamespace(search=failing)}
    async with Client(build_mcp(crawler)) as client:
        result = await client.call_tool("search_public_documents", {"query": "education"})
        assert result.data["status"] == "partial"
        assert result.data["results"][0]["id"] == "official-1"
        assert result.data["metadata_only"] is True
        assert result.data["full_text_read"] is False
        assert result.data["sources"][1]["errors"][0]["code"] == "network_error"
    assert crawler.search_archive("Education") == []


def test_rest_new_workflow_and_strict_parameters(crawler):
    auth = {"Authorization": f"Bearer {TOKEN}"}
    with TestClient(create_http_app(crawler.settings, crawler)) as client:
        assert client.post("/api/literature/read", json={"identifier": API}).status_code == 401
        read = client.post("/api/literature/read", headers=auth, json={"identifier": API})
        assert read.status_code == 200
        assert read.json()["document"]["engine"] == "jats"
        invalid = client.post("/api/literature/search", headers=auth,
                              json={"query": "topic", "sources": ["arxiv"] * 10})
        assert invalid.status_code == 422


def test_optional_scholarly_secrets_not_exposed_in_config_repr():
    settings = Settings(openalex_api_key="private-key", scholarly_contact_email="private@example.test",
                        sec_contact_email="sec-private@example.test")
    assert "private-key" not in repr(settings)
    assert "private@example.test" not in repr(settings)
    assert "sec-private@example.test" not in repr(settings)


def _titleless_pdf(text, title=""):
    from io import BytesIO
    from pypdf import PdfReader, PdfWriter
    writer = PdfWriter(clone_from=PdfReader(BytesIO(body_pdf(text))))
    writer.add_metadata({"/Title": title})
    buffer = BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


async def _read_resolved_pdf(crawler, pdf_bytes, url="https://arxiv.org/pdf/1706.03762v7"):
    record = {"title": "Attention Is All You Need", "sources": ["arxiv", "crossref"],
              "fulltext_urls": [{"url": url, "format": "pdf"}]}

    async def resolve(identifier, sources=None, *, refresh=False):
        return {"results": [record]}

    crawler.scholarly.resolve = resolve
    crawler.fetcher.responses[url] = FetchResult(url, pdf_bytes, "application/pdf", 200)
    return await crawler.read_paper("arXiv:1706.03762"), url


async def test_titleless_pdf_is_archived_with_resolved_paper_title(crawler):
    result, url = await _read_resolved_pdf(crawler, _titleless_pdf("Scaled attention body text"))
    assert result["status"] == "read"
    assert result["document"]["title"] == "Attention Is All You Need"
    assert result["document"]["title_provenance"]["description"] == "Resolved scholarly metadata (arxiv, crossref)"
    assert result["document"]["title_provenance"]["basis"] == "resolved_identifier"
    assert result["document"]["title_provenance"]["verified"] is False
    assert crawler.archive.get(url, 3600)["title"] == "Attention Is All You Need"
    assert crawler.search_archive("attention")[0]["title"] == "Attention Is All You Need"


async def test_embedded_pdf_title_is_not_replaced_by_resolved_title(crawler):
    result, _ = await _read_resolved_pdf(crawler, _titleless_pdf("Embedded title body", "Embedded PDF Title"))
    assert result["document"]["title"] == "Embedded PDF Title"
    assert result["document"]["title_provenance"] == "PDF metadata /Title"


async def test_direct_pdf_url_without_metadata_keeps_file_name_title(crawler):
    url = "https://publisher.example/files/1706.03762v7"
    crawler.fetcher.responses[url] = FetchResult(url, _titleless_pdf("Direct read body"), "application/pdf", 200)
    result = await crawler.read_paper(url)
    assert result["status"] == "read"
    assert result["document"]["title"] == "1706.03762v7"
    assert result["document"]["title_provenance"] == "url_filename_fallback"


PMC_JATS = pmc_fulltext_url("PMC3953898")
LETTER_PDF = "https://pmc.example/articles/PMC3953898/letter.pdf"


def _fallback_crawler(crawler, results, calls):
    from test_pmc_fulltext import article, envelope

    async def resolve(identifier, sources=None, *, refresh=False):
        calls.append((identifier, sources, refresh))
        if isinstance(results, Exception):
            raise results
        return results

    crawler.scholarly.resolve = resolve
    return article, envelope


async def test_pmcid_without_xml_body_falls_back_to_resolved_candidates(crawler):
    calls = []
    resolution = {"results": [{"title": "A letter", "identifiers": {"pmcid": "PMC3953898"},
                               "fulltext_urls": [{"url": LETTER_PDF, "format": "pdf"},
                                                 {"url": PMC_JATS, "format": "jats"}]}]}
    _fallback_crawler(crawler, resolution, calls)
    crawler.fetcher.responses[PMC_JATS] = ValueError("PMC XML has no body.")
    crawler.fetcher.responses[LETTER_PDF] = FetchResult(
        LETTER_PDF, _titleless_pdf("Letter body observation"), "application/pdf", 200)
    result = await crawler.read_paper("PMC3953898", sources=["europepmc"], refresh=True)
    assert result["status"] == "read"
    assert result["document"]["url"] == LETTER_PDF
    assert result["document"]["title"] == "A letter"
    # Official PMC routes first (EFetch, Europe PMC, PMC dataset listing), then the resolved PDF.
    attempts = [(a["url"], a["status"]) for a in result["attempts"]]
    assert attempts[0] == (PMC_JATS, "unavailable")
    assert attempts[-1] == (LETTER_PDF, "read")
    assert result["resolution"] is resolution
    assert calls == [("PMC3953898", ["europepmc"], True)]
    # The JATS URL from the resolution was deduplicated, not fetched twice.
    assert [call[0] for call in crawler.fetcher.calls].count(PMC_JATS) == 1


async def test_pmcid_resolution_failure_keeps_honest_unavailable(crawler):
    calls = []
    _fallback_crawler(crawler, RuntimeError("secret upstream detail"), calls)
    crawler.fetcher.responses[PMC_JATS] = ValueError("PMC XML has no body.")
    result = await crawler.read_paper("PMC3953898")
    assert result["status"] == "unavailable"
    assert result["document"] is None
    assert all(a["status"] == "unavailable" for a in result["attempts"])
    assert result["attempts"][0]["url"] == PMC_JATS
    assert result["resolution"] is None
    assert "RuntimeError" in " ".join(result["warnings"])
    assert "secret upstream detail" not in repr(result)
    assert len(calls) == 1


async def test_pmcid_empty_resolution_stays_unavailable_with_resolution_reported(crawler):
    calls = []
    _fallback_crawler(crawler, {"results": []}, calls)
    crawler.fetcher.responses[PMC_JATS] = ValueError("PMC XML has no body.")
    result = await crawler.read_paper("PMC3953898")
    assert result["status"] == "unavailable"
    assert result["resolution"] == {"results": []}
    assert len(calls) == 1
    assert [a["route"] for a in result["attempts"]][:3] == ["pmc_efetch", "europepmc_fulltext", "pmc_dataset"]


async def test_successful_pmc_xml_does_not_trigger_resolution(crawler):
    calls = []
    article, envelope = _fallback_crawler(crawler, {"results": []}, calls)
    url = pmc_fulltext_url("PMC4383902")
    crawler.fetcher.responses[url] = FetchResult(url, envelope(article()), "application/xml", 200)
    result = await crawler.read_paper("PMC4383902")
    assert result["status"] == "read"
    assert calls == []
    assert result["resolution"] is None


async def test_pmcid_fallback_respects_six_attempt_cap(crawler):
    calls = []
    urls = [f"https://pmc.example/alt/{i}.pdf" for i in range(6)]
    _fallback_crawler(crawler, {"results": [{"fulltext_urls": [{"url": u, "format": "pdf"} for u in urls]}]}, calls)
    crawler.fetcher.responses[PMC_JATS] = ValueError("PMC XML has no body.")
    result = await crawler.read_paper("PMC3953898")
    assert result["status"] == "unavailable"
    assert len(result["attempts"]) == 6
    # EFetch, Europe PMC and the PMC dataset listing come first, then resolved candidates.
    assert [a["url"] for a in result["attempts"]][3:] == urls[:3]
    assert "Stopped after 6 attempts" in " ".join(result["warnings"])
