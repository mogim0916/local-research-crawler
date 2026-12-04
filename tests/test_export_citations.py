"""export_citations (v0.4 W4-3): DOI content negotiation first, local CSL-JSON as the fallback."""

import json
from types import SimpleNamespace

import httpx
import pytest
from test_network import make_fetcher

from local_crawler.citations_export import (CitationExporter, bibtex_key, csl_from_record, person,
                                            plain_bibliography, rekey_bibtex, to_apa, to_bibtex, to_ris)
from local_crawler.network import CITATION_ACCEPT, CrawlerNetworkError

APA = "LeCun, Y., Bengio, Y., & Hinton, G. (2015). Deep learning. Nature, 521(7553), 436–444. https://doi.org/10.1038/nature14539"
BIBTEX = "@article{LeCun_2015, title={Deep learning}, DOI={10.1038/nature14539}, journal={Nature}, year={2015}}"


# ------------------------------------------------------------------ network route


async def test_content_negotiation_follows_the_doi_redirect_with_the_fixed_accept_header():
    seen = []

    def handler(request):
        seen.append((str(request.url), request.headers["host"], request.headers["accept"]))
        if request.headers["host"] == "doi.org":
            return httpx.Response(302, headers={"location": "https://api.crossref.org/v1/works/10.1038%2Fnature14539/transform"})
        return httpx.Response(200, headers={"content-type": "text/x-bibliography"}, text=APA)

    async with make_fetcher(handler) as fetcher:
        result = await fetcher.fetch_doi_citation("10.1038/nature14539", CITATION_ACCEPT["apa"])
    assert result.content.decode() == APA
    assert [(host, accept) for _, host, accept in seen] == [("doi.org", "text/x-bibliography; style=apa"),
                                                           ("api.crossref.org", "text/x-bibliography; style=apa")]
    assert all("authorization" not in url.lower() for url, _, _ in seen)


@pytest.mark.parametrize("location", ["https://evil.example/steal", "http://api.crossref.org/v1/works/x",
                                      "https://api.crossref.org:8443/x"])
async def test_redirects_outside_the_registration_agencies_are_refused(location):
    def handler(request):
        return httpx.Response(302, headers={"location": location})

    async with make_fetcher(handler) as fetcher:
        with pytest.raises(CrawlerNetworkError, match="registration-agency hosts"):
            await fetcher.fetch_doi_citation("10.1038/nature14539", CITATION_ACCEPT["bibtex"])


@pytest.mark.parametrize(("doi", "accept"), [("not-a-doi", CITATION_ACCEPT["bibtex"]),
                                             ("10.1038/nature14539", "text/html"),
                                             ("10.1038/a\nb", CITATION_ACCEPT["ris"])])
async def test_bad_doi_or_accept_is_refused_without_requests(doi, accept):
    calls = []
    async with make_fetcher(lambda request: calls.append(request)) as fetcher:
        with pytest.raises(CrawlerNetworkError):
            await fetcher.fetch_doi_citation(doi, accept)
    assert calls == []


async def test_agency_errors_keep_their_status_code():
    async with make_fetcher(lambda request: httpx.Response(429)) as fetcher:
        with pytest.raises(CrawlerNetworkError) as error:
            await fetcher.fetch_doi_citation("10.1038/nature14539", CITATION_ACCEPT["csl-json"])
    assert error.value.status_code == 429


# ------------------------------------------------------------------ local formatting


RECORD = {"title": "Deep learning", "authors": ["Yann LeCun", "Bengio, Yoshua", "Geoffrey Hinton"],
          "published_at": "2015-05-27", "year": 2015, "venue": "Nature", "page_range": "436-444",
          "work_type": "journal-article", "doi": "10.1038/nature14539"}


def test_names_and_csl_fields():
    assert person("Yann LeCun") == {"family": "LeCun", "given": "Yann"}
    assert person("Bengio, Yoshua") == {"family": "Bengio", "given": "Yoshua"}
    assert person("김연구") == {"literal": "김연구"} and person("Plato") == {"literal": "Plato"}
    csl = csl_from_record(RECORD, identifier="10.1038/nature14539")
    assert csl["type"] == "article-journal" and csl["issued"] == {"date-parts": [[2015, 5, 27]]}
    assert csl["container-title"] == "Nature" and csl["page"] == "436-444" and "URL" not in csl


def test_local_bibtex_ris_and_apa():
    csl = csl_from_record(RECORD, identifier="x")
    bib = to_bibtex(csl, "LeCun2015deep")
    assert bib.startswith("@article{LeCun2015deep,") and "author = {LeCun, Yann and Bengio, Yoshua and Hinton, Geoffrey}" in bib
    assert "pages = {436--444}" in bib and "journal = {Nature}" in bib
    ris = to_ris(csl)
    assert ris.splitlines()[0] == "TY  - JOUR" and "SP  - 436" in ris and "EP  - 444" in ris and ris.endswith("ER  - ")
    assert to_apa(csl) == ("LeCun, Y., Bengio, Y., & Hinton, G. (2015). Deep learning. Nature, 436–444. "
                           "https://doi.org/10.1038/nature14539")
    assert "R\\&D" in to_bibtex(dict(csl, title="R&D"), "k")


def test_bibtex_keys_never_repeat():
    used: set[str] = set()
    csl = csl_from_record(RECORD, identifier="x")
    assert [bibtex_key(csl, used) for _ in range(3)] == ["LeCun2015deep", "LeCun2015deepa", "LeCun2015deepb"]
    assert rekey_bibtex(BIBTEX, used).startswith("@article{LeCun_2015,")
    assert rekey_bibtex(BIBTEX, used).startswith("@article{LeCun_2015a,")


def test_agency_keys_that_are_not_plain_words_are_replaced():
    used: set[str] = set()
    url_key = "@misc{https://doi.org/10.48550/arxiv.1706.03762,\n  title = {Attention}\n}"
    assert rekey_bibtex(url_key, used, "Vaswani2017attention").startswith("@misc{Vaswani2017attention,")
    assert rekey_bibtex("@article{1983, volume={42}}", used, "anon1983errata").startswith("@article{anon1983errata,")
    assert rekey_bibtex("@article{Miller_1994, volume={101}}", used, "x").startswith("@article{Miller_1994,")


def test_html_in_formatted_references_becomes_plain_text():
    datacite = "Vaswani, A., Kaiser, L., &amp; Polosukhin, I. (2017). <i>Attention Is All You Need</i> (Version 7). arXiv."
    assert plain_bibliography(datacite) == ("Vaswani, A., Kaiser, L., & Polosukhin, I. (2017). Attention Is All You "
                                            "Need (Version 7). arXiv.")
    assert plain_bibliography("Wolf, P. (2001). 2 < 3 in R&D. Nature.") == "Wolf, P. (2001). 2 < 3 in R&D. Nature."
    assert plain_bibliography(APA) == APA


# ------------------------------------------------------------------ orchestration


class CitationFetcher:
    def __init__(self, answers):
        self.answers, self.calls = answers, []

    async def fetch_doi_citation(self, doi, accept):
        self.calls.append((doi, accept))
        answer = self.answers.get(doi)
        if isinstance(answer, Exception) or answer is None:
            raise answer or CrawlerNetworkError("not found", status_code=404)
        return SimpleNamespace(content=answer.encode(), content_type=accept.split(";")[0])


class Scholarly:
    def __init__(self, records=None, openalex=None):
        self.records = records or {}
        self.providers = {"openalex": openalex} if openalex else {}

    async def resolve(self, identifier):
        record = self.records.get(identifier)
        return {"results": [record] if record else []}


class OpenAlexBatch:
    def __init__(self, records):
        self.records, self.calls = records, []

    async def works_by_dois(self, dois):
        self.calls.append(list(dois))
        return {"results": self.records}


class Archive:
    def __init__(self, pages):
        self.pages = pages

    def get_record(self, url):
        page = self.pages.get(url)
        return (page, "digest", 1_764_806_400.0) if page else None


def exporter(answers=None, *, records=None, openalex=None, pages=None):
    fetcher = CitationFetcher(answers or {})
    return CitationExporter(fetcher, Scholarly(records, openalex), Archive(pages or {})), fetcher


async def test_dois_use_content_negotiation_and_duplicate_bibtex_keys_are_renamed():
    tool, fetcher = exporter({"10.1038/nature14539": BIBTEX, "10.1038/other": BIBTEX.replace("nature14539", "other")})
    result = await tool.export(["10.1038/nature14539", "https://doi.org/10.1038/other", "10.1038/nature14539"],
                               "bibtex")
    assert result["status"] == "ok" and len(result["entries"]) == 2  # repeated identifier listed once
    assert [e["source"] for e in result["entries"]] == ["doi_content_negotiation"] * 2
    keys = [e["text"].split("{", 1)[1].split(",", 1)[0] for e in result["entries"]]
    assert keys == ["LeCun_2015", "LeCun_2015a"]
    assert result["combined_text"].count("@article{") == 2
    assert fetcher.calls[0] == ("10.1038/nature14539", "application/x-bibtex")


async def test_negotiated_apa_html_is_unescaped_and_url_keys_fall_back_to_metadata():
    html_apa = "Vaswani, A., &amp; Shazeer, N. (2017). <i>Attention Is All You Need</i>. arXiv."
    tool, _ = exporter({"10.48550/arxiv.1706.03762": html_apa})
    result = await tool.export(["arXiv:1706.03762"], "apa")
    assert result["entries"][0]["text"] == "Vaswani, A., & Shazeer, N. (2017). Attention Is All You Need. arXiv."
    tool, _ = exporter({"10.48550/arxiv.1706.03762": "@misc{https://doi.org/10.48550/arxiv.1706.03762, year={2017}}"})
    result = await tool.export(["arXiv:1706.03762"], "bibtex")
    assert result["entries"][0]["text"].startswith("@misc{doi1048550arxiv170603762,")


async def test_arxiv_uses_its_datacite_doi_and_csl_json_is_trimmed():
    csl = json.dumps({"type": "article", "title": "Attention Is All You Need", "abstract": "long text",
                      "reference": [{"key": "1"}], "DOI": "10.48550/arXiv.1706.03762"})
    tool, fetcher = exporter({"10.48550/arxiv.1706.03762": csl})
    result = await tool.export(["arXiv:1706.03762v5"], "csl-json")
    assert fetcher.calls[0][0] == "10.48550/arxiv.1706.03762"
    entry = json.loads(result["entries"][0]["text"])
    assert entry["title"] == "Attention Is All You Need" and entry["id"] == "arXiv:1706.03762v5"
    assert "abstract" not in entry and "reference" not in entry
    assert json.loads(result["combined_text"])[0]["title"] == "Attention Is All You Need"


async def test_failed_negotiation_falls_back_to_openalex_metadata_and_says_so():
    record = {"id": "https://openalex.org/W1", "title": "Deep learning", "type": "article",
              "doi": "https://doi.org/10.1038/nature14539", "publication_year": 2015,
              "authorships": [{"author": {"display_name": "Yann LeCun"}}],
              "biblio": {"first_page": "436", "last_page": "444"}}
    from local_crawler.providers.openalex import _record

    raw = _record(record, "https://api.openalex.org/works", "now")
    batch = OpenAlexBatch([raw])
    tool, _ = exporter({"10.1038/nature14539": CrawlerNetworkError("busy", status_code=429)}, openalex=batch)
    result = await tool.export(["10.1038/nature14539"], "apa")
    entry = result["entries"][0]
    assert entry["status"] == "generated_locally" and entry["generated_locally"] is True
    assert entry["warnings"] == ["DOI content negotiation failed (HTTP 429)."]
    assert entry["text"].startswith("LeCun, Y. (2015). Deep learning.")
    assert result["counts"] == {"requested": 1, "content_negotiation": 0, "generated_locally": 1, "failed": 0}
    assert any("generated locally" in warning for warning in result["warnings"])
    assert batch.calls == [["10.1038/nature14539"]]


async def test_archived_url_and_unknown_inputs():
    url = "https://example.org/essay"
    pages = {url: {"title": "On reading slowly", "authors": ["Ada Example"], "published_at": "2024-02-01"}}
    tool, _ = exporter(pages=pages)
    result = await tool.export([url, "https://example.org/missing", "no identifier here"], "ris")
    first, missing, unknown = result["entries"]
    assert first["status"] == "generated_locally" and "TY  - ELEC" in first["text"]
    assert "UR  - https://example.org/essay" in first["text"]
    assert missing["status"] == "error" and "scrape_url" in missing["error"]
    assert unknown["status"] == "error" and result["status"] == "partial"


async def test_book_review_metadata_adds_a_warning():
    review = {"title": "Imagined Communities", "work_type": "book-review", "authors": ["Anthony Reid"],
              "doi": "10.2307/2055596", "identifiers": {"doi": "10.2307/2055596"},
              "identifier_aliases": {"doi": ["10.2307/2055596"]}}
    tool, _ = exporter({"10.2307/2055596": APA}, records={"pmid:123": review})
    result = await tool.export(["PMID:123"], "apa")
    assert any("book review" in warning for warning in result["entries"][0]["warnings"])


@pytest.mark.parametrize(("identifiers", "fmt"), [([], "bibtex"), (["x"] * 51, "bibtex"), ("10.1/x", "bibtex"),
                                                  (["10.1038/x"], "mla")])
async def test_input_limits(identifiers, fmt):
    tool, fetcher = exporter()
    with pytest.raises(ValueError):
        await tool.export(identifiers, fmt)
    assert fetcher.calls == []
