"""Bounded PMC identity checks prevent wrong-work and abstract-only false success."""

import asyncio
from contextlib import asynccontextmanager
from hashlib import sha256

import pytest

import local_crawler.pmc_fulltext as pmc
import local_crawler.providers.pubmed as pubmed
from local_crawler.network import FetchResult


def article(identifier="PMC4383902", *, body=True, id_kind="pmcid", extra=""):
    return (f'<article><front><article-meta><article-id pub-id-type="{id_kind}">{identifier}</article-id>'
            '<article-id pub-id-type="doi">10.1000/example</article-id>'
            '<title-group><article-title>Observed research</article-title></title-group>'
            '<abstract><p>This is only the summary.</p></abstract>'
            '<permissions><license license-type="open-access"><license-p>CC BY 4.0</license-p></license></permissions>'
            '</article-meta></front>'
            + ('<body><sec><title>Results</title><p>Observed measurements stay in the full body.</p>'
               '<disp-formula><tex-math>x^2+y^2</tex-math></disp-formula></sec></body>' if body else '')
            + extra + '</article>').encode()


def envelope(content=None):
    return b'<pmc-articleset>' + (content if content is not None else article()) + b'</pmc-articleset>'


URL = pmc.pmc_fulltext_url("PMC4383902")


@pytest.mark.parametrize("identifier", ["PMC4383902", "4383902", "pmc4383902", "pmcid:PMC4383902"])
def test_constructs_fixed_single_record_url(identifier):
    assert pmc.pmc_fulltext_url(identifier) == URL
    assert pmc.pmcid_from_fulltext_url(URL) == "PMC4383902"


@pytest.mark.parametrize("identifier", [None, "", "PMC0", "PMC123.2", "PMC1,PMC2", "1&db=pubmed", "../PMC1"])
def test_invalid_identifiers_are_rejected(identifier):
    with pytest.raises(ValueError):
        pmc.pmc_fulltext_url(identifier)


@pytest.mark.parametrize("url", [
    URL.replace("https:", "http:"), URL.replace("eutils.ncbi.nlm.nih.gov", "evil.example"),
    URL.replace("eutils.ncbi.nlm.nih.gov", "u:p@eutils.ncbi.nlm.nih.gov"),
    URL.replace("/efetch.fcgi", "/efetch.fcgi/other"), URL + "&api_key=secret", URL + "&id=PMC2",
    URL.replace("db=pmc", "db=pubmed"), URL.replace("rettype=xml", "rettype=medline"),
    URL + "#fragment", URL.replace("&retmode=xml", ""), URL + "\n",
    URL.replace("id=PMC4383902", "id=PMC4383902%0A"),
    URL.replace("id=PMC4383902", "id=pmcid%3APMC4383902"),
])
def test_url_policy_exception_is_strict(url):
    assert pmc.pmcid_from_fulltext_url(url) is None


def test_valid_body_preserves_primary_identity_math_and_provenance():
    raw = envelope()
    result = pmc.extract_pmc_efetch(raw, URL)
    assert result["full_text"] is True
    assert result["pmcid"] == "PMC4383902"
    assert result["engine"] == "jats"
    assert result["acquisition_source"] == "pmc_eutils"
    assert result["raw_sha256"] == sha256(raw).hexdigest()
    assert "Observed measurements" in result["markdown"]
    assert "x^2+y^2" in result["markdown"]
    assert result["permissions"]["licenses"]
    assert "open_access" not in result  # API access never invents a blanket OA assertion.


@pytest.mark.parametrize("kind,value", [("pmcaid", "4383902"), ("pmc", "4383902"), ("pmcid", "PMC4383902")])
def test_old_and_new_primary_identifier_forms(kind, value):
    assert pmc.extract_pmc_efetch(envelope(article(value, id_kind=kind)), URL)["pmcid"] == "PMC4383902"


def test_inert_external_dtd_is_not_fetched():
    raw = b'<!DOCTYPE pmc-articleset SYSTEM "http://127.0.0.1/private.dtd">' + envelope()
    assert pmc.extract_pmc_efetch(raw, URL)["full_text"]


@pytest.mark.parametrize("raw", [
    b'<!DOCTYPE pmc-articleset [<!ENTITY x "payload">]>' + envelope(),
    b'<!DOCTYPE pmc-articleset SYSTEM "https://example.com/dtd"><pmc-articleset>&missing;</pmc-articleset>',
    b'<pmc-articleset><article>', b'<html><body>Login</body></html>',
])
def test_unsafe_or_nonarticle_responses_rejected(raw):
    with pytest.raises(pmc.PmcFullTextError):
        pmc.extract_pmc_efetch(raw, URL)


def test_utf16_entity_declaration_is_rejected_before_parse():
    xml = '<!DOCTYPE pmc-articleset [<!ENTITY x "payload">]><pmc-articleset/>'
    with pytest.raises(pmc.PmcFullTextError, match="entity declarations"):
        pmc.extract_pmc_efetch(xml.encode("utf-16"), URL)


@pytest.mark.parametrize("raw", [envelope(article(body=False)), envelope(b""),
                                  envelope(article() + article()), envelope(b'<error>No text</error>')])
def test_missing_or_ambiguous_primary_body_is_not_fulltext(raw):
    with pytest.raises(pmc.PmcFullTextError):
        pmc.extract_pmc_efetch(raw, URL)


def test_wrong_primary_id_cannot_be_repaired_by_a_matching_reference_id():
    extra = '<back><ref-list><ref><article-id pub-id-type="pmcid">PMC4383902</article-id></ref></ref-list></back>'
    with pytest.raises(pmc.PmcFullTextError, match="identity"):
        pmc.extract_pmc_efetch(envelope(article("PMC2", extra=extra)), URL)


def test_conflicting_primary_ids_are_rejected():
    raw = article().replace(b'<article-id pub-id-type="doi">',
                            b'<article-id pub-id-type="pmcaid">2</article-id><article-id pub-id-type="doi">')
    with pytest.raises(pmc.PmcFullTextError, match="identity"):
        pmc.extract_pmc_efetch(envelope(raw), URL)


def test_captions_without_body_prose_do_not_count():
    raw = article(body=False).replace(b'</article>', b'<body><fig><caption><p>Only a caption.</p></caption></fig></body></article>')
    with pytest.raises(pmc.PmcFullTextError, match="no full article body"):
        pmc.extract_pmc_efetch(envelope(raw), URL)


@pytest.mark.parametrize("setting,value", [("MAX_INPUT_BYTES", 10), ("MAX_XML_NODES", 3), ("MAX_XML_DEPTH", 3)])
def test_input_node_and_depth_limits(monkeypatch, setting, value):
    monkeypatch.setattr(pmc, setting, value)
    with pytest.raises(pmc.PmcFullTextError):
        pmc.extract_pmc_efetch(envelope(), URL)


class Gate:
    def __init__(self):
        self.active = False
        self.turns = 0

    @asynccontextmanager
    async def turn(self):
        assert not self.active
        self.active = True
        self.turns += 1
        try:
            yield
        finally:
            self.active = False


class Fetcher:
    def __init__(self, gate, *, final_url=URL):
        self.gate = gate
        self.final_url = final_url
        self.calls = []

    async def fetch(self, url, **kwargs):
        assert self.gate.active
        self.calls.append((url, kwargs))
        await asyncio.sleep(0)
        return FetchResult(self.final_url, envelope(), "text/xml", 200)


async def test_fetch_uses_shared_gate_and_exact_endpoint_scope(monkeypatch):
    gate = Gate()
    monkeypatch.setattr(pubmed, "_NCBI_GATE", gate)
    fetcher = Fetcher(gate)
    result = await pmc.PmcFullText(fetcher).read("PMC4383902")
    assert result["full_text"]
    assert gate.turns == 1
    assert fetcher.calls == [(URL, {"respect_robots": False, "scope_prefix": pmc.PMC_EFETCH_URL})]


async def test_fetch_refuses_arbitrary_url_without_network(monkeypatch):
    gate = Gate()
    monkeypatch.setattr(pubmed, "_NCBI_GATE", gate)
    fetcher = Fetcher(gate)
    with pytest.raises(ValueError):
        await pmc.fetch_pmc_fulltext(fetcher, "https://example.com/article.xml")
    assert fetcher.calls == []
    assert gate.turns == 0


async def test_changed_identifier_redirect_is_rejected(monkeypatch):
    gate = Gate()
    monkeypatch.setattr(pubmed, "_NCBI_GATE", gate)
    with pytest.raises(pmc.PmcFullTextError, match="different request URL"):
        await pmc.fetch_pmc_fulltext(Fetcher(gate, final_url=pmc.pmc_fulltext_url("PMC2")), URL)


def test_pmc_fallback_urls_and_dataset_listing_parser():
    from local_crawler import pmc_fulltext as pmc
    assert pmc.europepmc_fulltext_url("pmcid:PMC12345") == \
        "https://www.ebi.ac.uk/europepmc/webservices/rest/PMC12345/fullTextXML"
    assert pmc.pmc_html_url("12345") == "https://pmc.ncbi.nlm.nih.gov/articles/PMC12345/"
    assert pmc.pmc_dataset_list_url("PMC12345").startswith("https://pmc-oa-opendata.s3.amazonaws.com/?list-type=2")
    assert pmc.pmc_dataset_object_url("PMC12345", 2, "pdf") == \
        "https://pmc-oa-opendata.s3.amazonaws.com/PMC12345.2/PMC12345.2.pdf"
    with pytest.raises(ValueError):
        pmc.pmc_dataset_object_url("PMC12345", 1, "zip")
    listing = (b'<ListBucketResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/"><Prefix>PMC12345.</Prefix>'
               b'<CommonPrefixes><Prefix>PMC12345.2/</Prefix></CommonPrefixes>'
               b'<CommonPrefixes><Prefix>PMC12345.1/</Prefix></CommonPrefixes>'
               b'<CommonPrefixes><Prefix>PMC123456.1/</Prefix></CommonPrefixes></ListBucketResult>')
    assert pmc.pmc_dataset_versions(listing, "PMC12345") == [1, 2]
    with pytest.raises(pmc.PmcFullTextError):
        pmc.pmc_dataset_versions(b"<!DOCTYPE x [<!ENTITY a 'b'>]><x>&a;</x>", "PMC12345")
