"""read_paper candidate policy: evidence gate, tiers, budget, https upgrade, PMC fallbacks."""

from types import SimpleNamespace

import pytest

from local_crawler import service as service_module
from local_crawler.config import Settings
from local_crawler.network import CrawlerNetworkError, FetchResult
from local_crawler.pmc_fulltext import (europepmc_fulltext_url, pmc_dataset_list_url,
                                        pmc_dataset_object_url, pmc_fulltext_url, pmc_html_url)
from local_crawler.service import CrawlerService, is_official_api_scope

from test_documents import make_pdf

SENTENCE = "Participants completed the task and their responses were recorded across several sessions. "
PARA = SENTENCE * 6


def article_html(headings=("Introduction", "Methods", "Results", "Discussion", "References"),
                 paragraphs=3, title="Memory span in adults"):
    # Paragraphs must differ: the extractor drops repeated boilerplate-like blocks.
    sections = "".join(f"<h2>{h}</h2>" + "".join(f"<p>{h} paragraph {n}: {PARA}</p>" for n in range(paragraphs))
                       for h in headings)
    return (f"<html><head><title>{title}</title></head><body><main><article><h1>{title}</h1>"
            f"{sections}</article></main></body></html>").encode()


def landing_html():
    abstract = "<p>" + "Abstract text about a study of memory. " * 30 + "</p>"
    return (f"<html><head><title>Memory span</title></head><body><main><article><h1>Memory span</h1>"
            f"<h2>Abstract</h2>{abstract}<p>Access through your institution.</p>"
            f"</article></main></body></html>").encode()


def long_pdf(marker="Body"):
    return make_pdf(f"{marker} {SENTENCE * 40}", SENTENCE * 40)


def http_error(code, url=""):
    return CrawlerNetworkError(f"HTTP {code} while fetching resource.", url=url, status_code=code)


class Fetcher:
    def __init__(self):
        self.calls = []
        self.responses = {}

    async def fetch(self, url, **kwargs):
        self.calls.append((url, kwargs))
        response = self.responses.get(url, http_error(404, url))
        if isinstance(response, Exception):
            raise response
        return response

    async def aclose(self):
        pass

    @property
    def urls(self):
        return [call[0] for call in self.calls]


@pytest.fixture
def crawler(tmp_path):
    return CrawlerService(Settings(db_path=tmp_path / "archive.db"), fetcher=Fetcher())


def resolution(*papers):
    return {"results": list(papers)}


def serve(crawler, paper):
    async def resolve(identifier, sources=None, *, refresh=False):
        return resolution(paper)
    crawler.scholarly.resolve = resolve


def html(url, content):
    return FetchResult(url, content, "text/html; charset=utf-8", 200)


def pdf(url, content):
    return FetchResult(url, content, "application/pdf", 200)


# --- evidence gate ------------------------------------------------------------------------

async def test_404_pdf_then_landing_page_is_never_a_read(crawler):
    pdf_url = "https://publisher.example/article.pdf"
    doi_page = "https://doi.org/10.1000/landing"
    crawler.fetcher.responses[doi_page] = html(doi_page, landing_html())
    serve(crawler, {"title": "Memory span", "doi": "10.1000/landing", "open_access": True,
                    "fulltext_urls": [{"url": pdf_url, "format": "pdf", "access": "open"}]})
    result = await crawler.read_paper("doi:10.1000/landing")
    assert result["status"] in {"unavailable", "needs_review"}
    assert result["status"] != "read"
    assert result["body_presence"] != "unverified"
    statuses = [(a["tier"], a["status"]) for a in result["attempts"]]
    assert statuses[0] == ("publisher_pdf", "unavailable")
    assert statuses[-1][0] == "doi_landing" and statuses[-1][1] == "needs_review"
    assert result["attempts"][-1]["reason"] == "insufficient_body_evidence"
    assert "No usable full article body" in " ".join(result["warnings"])
    assert result["document"] is None


async def test_html_with_article_sections_is_accepted_without_structured_markup(crawler):
    url = "https://journal.example/articles/1"
    crawler.fetcher.responses[url] = html(url, article_html())
    result = await crawler.read_paper(url)
    assert result["status"] == "read"
    assert result["body_presence"] == "unverified"
    assert result["body_evidence"] == "html_section_headings"
    assert any("not structurally verified" in w for w in result["warnings"])


async def test_short_genuine_article_is_needs_review_with_honest_warning(crawler):
    url = "https://journal.example/letters/2"
    crawler.fetcher.responses[url] = html(url, article_html(headings=("Letter",), paragraphs=7))
    result = await crawler.read_paper(url)
    assert result["status"] == "needs_review"
    assert result["body_presence"] == "insufficient_evidence"
    assert result["document"]["markdown"]
    assert "NOT reported as a read full text" in result["warnings"][0]
    assert result["attempts"][-1]["status"] == "needs_review"


async def test_one_page_pdf_without_structure_is_not_a_read(crawler):
    url = "https://repo.example/x.pdf"
    crawler.fetcher.responses[url] = pdf(url, make_pdf("Cover page with a title and an abstract only"))
    result = await crawler.read_paper(url)
    assert result["status"] == "unavailable"
    assert result["attempts"][0]["status"] == "needs_review"


async def test_multi_page_pdf_is_accepted(crawler):
    url = "https://repo.example/x.pdf"
    crawler.fetcher.responses[url] = pdf(url, long_pdf())
    result = await crawler.read_paper(url)
    assert result["status"] == "read" and result["body_evidence"] == "pdf_pages_and_text"


# --- candidate collection, tiers, dedupe ----------------------------------------------------

async def test_tier_order_official_then_repository_publisher_html_and_doi_last(crawler):
    paper = {
        "title": "Memory span", "doi": "10.1000/tiers", "open_access": True,
        "identifiers": {"arxiv": "2101.00001"},
        "fulltext_urls": [
            {"url": "https://doi.org/10.1000/tiers", "format": "landing-page", "access": "open"},
            {"url": "https://publisher.example/full", "format": "landing-page", "access": "open"},
            {"url": "https://publisher.example/a.pdf", "format": "pdf", "access": "unknown"},
            {"url": "https://publisher.example/open.pdf", "format": "pdf", "access": "open"},
            {"url": "https://repository.university.example/x.pdf", "format": "pdf", "access": "open",
             "host_type": "repository"},
        ]}
    serve(crawler, paper)
    result = await crawler.read_paper("doi:10.1000/tiers")
    assert result["status"] == "unavailable"
    order = [(a["tier"], a["url"]) for a in result["attempts"]]
    tiers = [tier for tier, _ in order]
    assert tiers == sorted(tiers, key=["official_api", "repository_pdf", "publisher_pdf", "html",
                                       "doi_landing"].index)
    assert tiers[-1] == "doi_landing" and tiers[-2] == "html"
    urls = [url for _, url in order]
    assert urls.index("https://arxiv.org/pdf/2101.00001") < urls.index("https://publisher.example/open.pdf")
    assert urls.index("https://repository.university.example/x.pdf") < urls.index(
        "https://publisher.example/open.pdf") < urls.index("https://publisher.example/a.pdf")


async def test_candidates_from_every_location_are_deduplicated_by_normalized_url(crawler):
    paper = {"title": "T", "fulltext_urls": [
        {"url": "http://old.example/p/a.pdf", "format": "pdf"},
        {"url": "https://old.example/p/a.pdf", "format": "pdf"},
        {"url": "https://arxiv.org/abs/2101.00001", "format": "landing-page"},
        {"url": "https://arxiv.org/pdf/2101.00001v2", "format": "pdf"},
    ]}
    serve(crawler, paper)
    await crawler.read_paper("doi:10.1000/dedupe")
    assert crawler.fetcher.urls.count("https://old.example/p/a.pdf") == 1
    arxiv = [u for u in crawler.fetcher.urls if "arxiv.org" in u]
    assert len(arxiv) == 1  # the abs link became the PDF and collapsed with the versioned PDF


async def test_merged_versions_alias_ids_contribute_candidates(crawler):
    paper = {"title": "T", "identifiers": {"doi": "10.1000/v"},
             "identifier_aliases": {"arxiv": ["2102.00002"], "pmcid": ["PMC777"]},
             "fulltext_urls": []}
    serve(crawler, paper)
    result = await crawler.read_paper("doi:10.1000/v")
    urls = [a["url"] for a in result["attempts"]]
    assert pmc_fulltext_url("PMC777") in urls
    assert "https://arxiv.org/pdf/2102.00002" in urls


# --- attempt budget -----------------------------------------------------------------------

async def test_attempt_cap_and_time_budget(crawler, monkeypatch):
    urls = [f"https://p{i}.example/a.pdf" for i in range(10)]
    serve(crawler, {"title": "T", "fulltext_urls": [{"url": u, "format": "pdf"} for u in urls]})
    result = await crawler.read_paper("doi:10.1000/cap")
    assert len(result["attempts"]) == service_module.READ_MAX_ATTEMPTS == 6
    assert "Stopped after 6 attempts" in " ".join(result["warnings"])

    clock = {"now": 0.0}
    monkeypatch.setattr(service_module, "_monotonic", lambda: clock["now"])
    original = crawler.fetcher.fetch

    async def slow(url, **kwargs):
        clock["now"] += 40.0
        return await original(url, **kwargs)

    crawler.fetcher.fetch = slow
    crawler.fetcher.calls.clear()
    result = await crawler.read_paper("doi:10.1000/cap", sources=["crossref"])
    assert len(result["attempts"]) == 2  # 40 s + 40 s >= 75 s budget
    assert "75-second read budget" in " ".join(result["warnings"])


# --- https upgrade ---------------------------------------------------------------------------

async def test_http_candidate_tries_https_first_then_http_once(crawler):
    old = "http://old.example/files/a.pdf"
    secure = "https://old.example/files/a.pdf"
    crawler.fetcher.responses[secure] = CrawlerNetworkError("HTTP request failed (ConnectError).", url=secure)
    crawler.fetcher.responses[old] = pdf(old, long_pdf())
    result = await crawler.read_paper(old)
    assert result["status"] == "read"
    assert crawler.fetcher.urls == [secure, old]
    assert [a["status"] for a in result["attempts"]] == ["unavailable", "read"]


async def test_https_success_never_requests_http(crawler):
    secure = "https://old.example/files/a.pdf"
    crawler.fetcher.responses[secure] = pdf(secure, long_pdf())
    result = await crawler.read_paper("http://old.example/files/a.pdf")
    assert result["status"] == "read" and crawler.fetcher.urls == [secure]


async def test_blocked_https_is_not_retried_over_http(crawler):
    secure = "https://old.example/files/a.pdf"
    crawler.fetcher.responses[secure] = http_error(403, secure)
    result = await crawler.read_paper("http://old.example/files/a.pdf")
    assert result["status"] == "unavailable"
    assert crawler.fetcher.urls == [secure]
    assert result["attempts"][0]["reason"] == "blocked"


async def test_doi_links_always_use_https_doi_org(crawler):
    secure = "https://doi.org/10.1000/xyz"
    crawler.fetcher.responses[secure] = html(secure, article_html())
    serve(crawler, {"title": "T", "doi": "10.1000/xyz", "fulltext_urls": [
        {"url": "http://dx.doi.org/10.1000/xyz", "format": "landing-page"}]})
    result = await crawler.read_paper("doi:10.1000/xyz")
    assert result["status"] == "read"
    assert crawler.fetcher.urls == [secure]


# --- robots / blocks ---------------------------------------------------------------------------

async def test_robots_and_403_move_on_and_blocked_hosts_are_not_hammered(crawler):
    crawler.fetcher.responses["https://link.springer.example/a.pdf"] = CrawlerNetworkError(
        "robots.txt disallows this URL.", url="https://link.springer.example/a.pdf")
    crawler.fetcher.responses["https://oup.example/a.pdf"] = http_error(403, "https://oup.example/a.pdf")
    good = "https://repo.example/a.pdf"
    crawler.fetcher.responses[good] = pdf(good, long_pdf())
    serve(crawler, {"title": "T", "fulltext_urls": [
        {"url": "https://link.springer.example/a.pdf", "format": "pdf"},
        {"url": "https://oup.example/a.pdf", "format": "pdf"},
        {"url": "https://oup.example/b.pdf", "format": "pdf"},
        {"url": good, "format": "pdf", "host_type": "repository"}]})
    result = await crawler.read_paper("doi:10.1000/blocked")
    assert result["status"] == "read"
    assert result["document"]["url"] == good
    assert "https://oup.example/b.pdf" not in crawler.fetcher.urls  # same host already refused


async def test_final_warnings_summarize_failure_reasons_without_raw_secrets(crawler):
    crawler.fetcher.responses["https://a.example/x.pdf"] = CrawlerNetworkError(
        "robots.txt disallows this URL.", url="https://a.example/x.pdf", code="robots_disallowed")
    crawler.fetcher.responses["https://b.example/x.pdf"] = http_error(403, "https://b.example/x.pdf")
    serve(crawler, {"title": "T", "fulltext_urls": [
        {"url": "https://a.example/x.pdf", "format": "pdf"},
        {"url": "https://b.example/x.pdf", "format": "pdf"}]})
    result = await crawler.read_paper("doi:10.1000/w")
    text = " ".join(result["warnings"])
    assert result["status"] == "unavailable"
    assert "robots_disallowed" in text and "blocked" in text


# --- PMC fallbacks ------------------------------------------------------------------------------

JATS_BODY = (b'<?xml version="1.0"?><article><front><article-meta>'
             b'<article-id pub-id-type="pmcid">PMC12345</article-id>'
             b'<title-group><article-title>PMC fallback article</article-title></title-group></article-meta>'
             b'</front><body><sec><title>Results</title><p>' + SENTENCE.encode() * 5 + b'</p></sec></body></article>')
JATS_NO_BODY = (b'<?xml version="1.0"?><article><front><article-meta>'
                b'<article-id pub-id-type="pmcid">PMC12345</article-id>'
                b'<abstract><p>Only an abstract.</p></abstract></article-meta></front></article>')
LISTING = (b'<?xml version="1.0" encoding="UTF-8"?><ListBucketResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/">'
           b'<Prefix>PMC12345.</Prefix><CommonPrefixes><Prefix>PMC12345.1/</Prefix></CommonPrefixes>'
           b'<CommonPrefixes><Prefix>PMC12345.2/</Prefix></CommonPrefixes></ListBucketResult>')
EMPTY_LISTING = (b'<?xml version="1.0"?><ListBucketResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/">'
                 b'<Prefix>PMC12345.</Prefix></ListBucketResult>')


def xml(url, content):
    return FetchResult(url, content, "application/xml", 200)


async def test_pmc_no_body_falls_back_to_europe_pmc_fulltext_xml(crawler):
    efetch, europe = pmc_fulltext_url("PMC12345"), europepmc_fulltext_url("PMC12345")
    crawler.fetcher.responses[efetch] = xml(efetch, b"<pmc-articleset><article><front><article-meta>"
                                            b"<article-id pub-id-type=\"pmcid\">PMC12345</article-id>"
                                            b"</article-meta></front></article></pmc-articleset>")
    crawler.fetcher.responses[europe] = xml(europe, JATS_BODY)
    result = await crawler.read_paper("PMC12345")
    assert result["status"] == "read"
    assert result["route"] == "europepmc_fulltext"
    assert result["body_presence"] == "structured_article_body"
    assert crawler.fetcher.calls[1][1] == {"respect_robots": False, "scope_prefix": europe}


async def test_pmc_dataset_route_reads_author_manuscript_xml(crawler):
    efetch, europe = pmc_fulltext_url("PMC12345"), europepmc_fulltext_url("PMC12345")
    listing = pmc_dataset_list_url("PMC12345")
    dataset_xml = pmc_dataset_object_url("PMC12345", 1, "xml")
    crawler.fetcher.responses[efetch] = xml(efetch, b"<pmc-articleset/>")
    crawler.fetcher.responses[europe] = http_error(404, europe)
    crawler.fetcher.responses[listing] = xml(listing, LISTING)
    crawler.fetcher.responses[dataset_xml] = xml(dataset_xml, JATS_BODY)
    result = await crawler.read_paper("PMC12345")
    assert result["status"] == "read"
    assert result["route"] == "pmc_dataset_xml"
    assert result["document"]["url"] == dataset_xml
    # Listing is robots-respecting (no API exemption) and version .1 came before .2.
    assert crawler.fetcher.calls[2][1] == {}
    assert dataset_xml in crawler.fetcher.urls and pmc_dataset_object_url("PMC12345", 2, "xml") not in crawler.fetcher.urls


async def test_pmc_dataset_without_body_uses_its_pdf(crawler):
    listing = pmc_dataset_list_url("PMC12345")
    xml_url = pmc_dataset_object_url("PMC12345", 1, "xml")
    pdf_url = pmc_dataset_object_url("PMC12345", 1, "pdf")
    crawler.fetcher.responses[listing] = xml(listing, LISTING)
    crawler.fetcher.responses[xml_url] = xml(xml_url, JATS_NO_BODY)
    crawler.fetcher.responses[pdf_url] = pdf(pdf_url, long_pdf())
    result = await crawler.read_paper("PMC12345")
    assert result["status"] == "read" and result["route"] == "pmc_dataset_pdf"


async def test_pmc_article_html_is_last_pmc_route_and_unlisted_dataset_is_reported(crawler):
    listing = pmc_dataset_list_url("PMC12345")
    page = pmc_html_url("PMC12345")
    crawler.fetcher.responses[listing] = xml(listing, EMPTY_LISTING)
    crawler.fetcher.responses[page] = html(page, article_html())
    serve_empty = {"results": []}

    async def resolve(identifier, sources=None, *, refresh=False):
        return serve_empty

    crawler.scholarly.resolve = resolve
    result = await crawler.read_paper("PMC12345")
    assert result["status"] == "read" and result["route"] == "pmc_html"
    reasons = [a.get("reason") for a in result["attempts"]]
    assert "not_in_pmc_dataset" in reasons


# --- official (W3b) candidates and API scopes -------------------------------------------------------

SCOPE = "https://api.official.example/oa/"


class FakeOfficialError(ValueError):
    def __init__(self, code, status_code=None):
        super().__init__(code)
        self.code, self.status_code = code, status_code


def official_module(rows, sources=(), fetched=None):
    """Stand-in for fulltext_sources: dict scopes, lookup with statuses, module-owned fetching."""
    fetched = {} if fetched is None else fetched
    calls = []

    async def lookup(fetcher, settings, paper):
        return {"candidates": [dict(r) for r in rows], "sources": list(sources)}

    async def fetch(fetcher, settings, candidate):
        calls.append(candidate)
        result = fetched.get(candidate["url"], FakeOfficialError("not_found", 404))
        if isinstance(result, Exception):
            raise result
        return result

    return SimpleNamespace(official_fulltext_lookup=lookup, fetch_official_candidate=fetch,
                           OFFICIAL_API_SCOPES={"fixture": SCOPE}, calls=calls)


def test_is_official_api_scope_uses_allowlist_only(monkeypatch):
    europe = europepmc_fulltext_url("PMC12345")
    assert is_official_api_scope(europe) == europe
    assert is_official_api_scope("https://www.ebi.ac.uk/europepmc/webservices/rest/search?query=x") is None
    monkeypatch.setattr(service_module, "_fulltext_sources_module", lambda: official_module([]))
    assert is_official_api_scope(SCOPE + "10.1/x.xml") == SCOPE
    assert is_official_api_scope("http://api.official.example/oa/x") is None
    assert is_official_api_scope("https://api.official.example/other/x") is None
    assert is_official_api_scope("https://evil.example/oa/x") is None


async def test_allowlisted_api_scope_candidate_is_fetched_by_the_official_module_first(crawler, monkeypatch):
    api_url = SCOPE + "10.1000/off.xml"
    rows = [{"url": api_url, "format": "jats_xml", "provider": "springer_oa", "api_scope": SCOPE,
             "license": "CC BY", "requires_key": True}]
    module = official_module(rows, fetched={api_url: xml(api_url, JATS_BODY)})
    monkeypatch.setattr(service_module, "_fulltext_sources_module", lambda: module)
    serve(crawler, {"title": "T", "doi": "10.1000/off", "fulltext_urls": [
        {"url": "https://publisher.example/a.pdf", "format": "pdf"}]})
    result = await crawler.read_paper("doi:10.1000/off")
    assert result["status"] == "read" and result["route"] == "springer_oa"
    assert result["tier"] == "official_api" and result["body_presence"] == "structured_article_body"
    assert [c["url"] for c in module.calls] == [api_url]
    assert crawler.fetcher.calls == []  # never fetched with the plain fetcher (keys live in the module)


async def test_official_fetch_errors_are_sanitized_and_move_on(crawler, monkeypatch):
    api_url = SCOPE + "10.1000/off.xml"
    rows = [{"url": api_url, "format": "jats_xml", "provider": "springer_oa", "api_scope": SCOPE}]
    sources = [{"source": "springer_nature_open_access", "status": "candidate"},
               {"source": "core", "status": "unconfigured", "reason": "Set CORE_API_KEY in .env to enable."}]
    module = official_module(rows, sources, fetched={api_url: FakeOfficialError("rate_limited", 429)})
    monkeypatch.setattr(service_module, "_fulltext_sources_module", lambda: module)
    good = "https://repo.example/a.pdf"
    crawler.fetcher.responses[good] = pdf(good, long_pdf())
    serve(crawler, {"title": "T", "doi": "10.1000/off", "fulltext_urls": [
        {"url": good, "format": "pdf", "host_type": "repository"}]})
    result = await crawler.read_paper("doi:10.1000/off")
    assert result["status"] == "read" and result["document"]["url"] == good
    assert result["attempts"][0]["reason"] == "blocked"
    assert "rate_limited" in result["attempts"][0]["error"]
    # A failed read reports why official sources gave nothing.
    crawler.fetcher.responses[good] = http_error(404, good)
    result = await crawler.read_paper("doi:10.1000/off", refresh=True, ttl_hours=0)
    assert result["status"] == "unavailable"
    assert "core: unconfigured (Set CORE_API_KEY in .env to enable.)" in " ".join(result["warnings"])


async def test_unlisted_api_scope_is_an_ordinary_robots_respecting_candidate(crawler, monkeypatch):
    url = "https://unlisted.example/api/doc.pdf"
    rows = [{"url": url, "format": "pdf", "provider": "core", "api_scope": "https://unlisted.example/api/"}]
    module = official_module(rows)
    del module.fetch_official_candidate  # a module without its own fetcher: plain, robots-respecting reads
    monkeypatch.setattr(service_module, "_fulltext_sources_module", lambda: module)
    crawler.fetcher.responses[url] = pdf(url, long_pdf())
    serve(crawler, {"title": "T", "doi": "10.1000/unl"})
    result = await crawler.read_paper("doi:10.1000/unl")
    assert result["status"] == "read"
    assert crawler.fetcher.calls == [(url, {"scope_prefix": None})]


async def test_failing_official_module_does_not_break_reading(crawler, monkeypatch):
    async def lookup(fetcher, settings, paper):
        raise RuntimeError("secret upstream detail")

    monkeypatch.setattr(service_module, "_fulltext_sources_module",
                        lambda: SimpleNamespace(official_fulltext_lookup=lookup))
    url = "https://repo.example/a.pdf"
    crawler.fetcher.responses[url] = pdf(url, long_pdf())
    serve(crawler, {"title": "T", "fulltext_urls": [{"url": url, "format": "pdf"}]})
    result = await crawler.read_paper("doi:10.1000/f")
    assert result["status"] == "read"
    assert "secret upstream detail" not in repr(result)


async def test_bot_challenge_page_is_never_read_and_ends_that_host(crawler):
    page = pmc_html_url("PMC12345")
    challenge = (b"<html><head><title>Checking your browser</title></head><body><p>Checking your browser before "
                 b"accessing pmc.ncbi.nlm.nih.gov ...</p><p>Click <a href='/x'>here</a> if you are not "
                 b"automatically redirected after 5 seconds.</p><script>" + b"var x=1;" * 400 + b"</script></body></html>")
    crawler.fetcher.responses[page] = html(page, challenge)
    other = "https://pmc.ncbi.nlm.nih.gov/articles/PMC12345/other-view/"
    crawler.fetcher.responses[other] = html(other, article_html())

    async def resolve(identifier, sources=None, *, refresh=False):
        return {"results": [{"fulltext_urls": [{"url": other, "format": "landing-page"}]}]}

    crawler.scholarly.resolve = resolve
    result = await crawler.read_paper("PMC12345")
    assert result["status"] == "unavailable"
    reasons = [a.get("reason") for a in result["attempts"]]
    # The extractor may already refuse the page; both labels stop at the challenge and end the host.
    assert {"bot_challenge_page", "blocked"} & set(reasons) and "host_blocked_earlier" in reasons
    assert other not in crawler.fetcher.urls


async def test_legacy_ncbi_pmc_url_is_replaced_by_the_robots_allowed_pmc_host(crawler):
    page = pmc_html_url("PMC4066473")
    crawler.fetcher.responses[page] = html(page, article_html())
    serve(crawler, {"title": "T", "fulltext_urls": [
        {"url": "https://www.ncbi.nlm.nih.gov/pmc/articles/4066473", "format": "landing-page"}]})
    result = await crawler.read_paper("doi:10.1000/legacy")
    assert result["status"] == "read" and result["document"]["url"] == page
    assert not any("www.ncbi.nlm.nih.gov" in url for url in crawler.fetcher.urls)


async def test_extractor_recognized_verification_page_counts_as_a_block(crawler):
    page = pmc_html_url("PMC12345")
    crawler.fetcher.responses[page] = html(
        page, b"<html><head><title>Just a moment...</title></head><body><div id='challenge-form'></div>"
              b"<script src='/cdn-cgi/challenge-platform/x.js'></script></body></html>")
    url = "https://journal.example/challenged"
    crawler.fetcher.responses[url] = crawler.fetcher.responses[page]
    result = await crawler.read_paper(url)
    assert result["attempts"][0]["reason"] == "blocked"


def test_real_fulltext_sources_scopes_are_recognized():
    spring = "https://api.springernature.com/openaccess/jats?q=doi:10.1007/s00000-000-0000-0"
    osf = "https://files.osf.io/v1/resources/abc12/providers/osfstorage/" + "a" * 24
    assert is_official_api_scope(spring) == "https://api.springernature.com/openaccess/jats"
    assert is_official_api_scope(osf) == "https://files.osf.io/v1/resources/"
    assert is_official_api_scope("https://files.osf.io/other/x") is None
