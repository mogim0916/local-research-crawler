"""Single-article JATS full text through the documented PMC EFetch API.

Official API eligibility and format documentation, checked 2026-11-30:
https://pmc.ncbi.nlm.nih.gov/tools/oai/
https://pmc.ncbi.nlm.nih.gov/about/new-in-pmc/#2025-03-05
https://www.ncbi.nlm.nih.gov/books/NBK25499/#chapter4.EFetch

E-Utilities is an explicitly permitted machine-access service. The API may
return no body for an ineligible article. Availability through the API is not a
declaration that every article has the same open-access license.

Fallback routes when EFetch has no body (helpers only build URLs; callers fetch):

* Europe PMC ``fullTextXML`` (documented REST API; see ``service.is_official_api_scope``).
* The PMC Article Datasets on AWS, checked 2026-12-03 at
  https://pmc.ncbi.nlm.nih.gov/tools/pmcaws/ and the bucket's README.txt. The legacy PMC OA
  web service (``/pmc/utils/oa/oa.fcgi``) answers HTTP 404 and the FTP article datasets were
  removed in August 2026, so this bucket is the documented programmatic route to the OA subset
  and author-manuscript (TDM) full text: JATS XML and, where licenses permit, the PDF. The
  bucket has no robots.txt (HTTP 404), so the ordinary robots-respecting fetch applies.
* ``pmc.ncbi.nlm.nih.gov/articles/PMC.../`` article HTML, which that host's robots.txt allows
  (Crawl-delay 1). The old ``www.ncbi.nlm.nih.gov/pmc/articles/`` paths are disallowed and are
  never used.
"""

from __future__ import annotations

import hashlib
import re
from urllib.parse import parse_qsl, urlencode, urlsplit

from lxml import etree

from .errors import CrawlerError
from .jats import MAX_INPUT_BYTES, MAX_XML_DEPTH, MAX_XML_NODES, extract_jats

PMC_EFETCH_URL = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi"
_PMCID = re.compile(r"(?:PMC)?([1-9][0-9]{0,11})", re.IGNORECASE)
_ID_TYPES = {"pmc", "pmcaid", "pmcid"}


PMC_DATASET_BASE = "https://pmc-oa-opendata.s3.amazonaws.com/"
EUROPE_PMC_FULLTEXT_BASE = "https://www.ebi.ac.uk/europepmc/webservices/rest/"
_S3_NS = "{http://s3.amazonaws.com/doc/2006-03-01/}"
_DATASET_PREFIX = re.compile(r"PMC([1-9][0-9]{0,11})\.([1-9][0-9]{0,3})/")


class PmcFullTextError(CrawlerError):
    """A response is unavailable, unsafe, incomplete, or for a different work."""


def normalize_pmcid(value: str) -> str:
    if not isinstance(value, str):
        raise ValueError("Expected a PMCID such as PMC4383902.")
    value = value.strip()
    if value.lower().startswith("pmcid:"):
        value = value[6:].strip()
    match = _PMCID.fullmatch(value)
    if not match:
        raise ValueError("Expected a PMCID such as PMC4383902.")
    return "PMC" + match[1]


def pmc_fulltext_url(pmcid: str) -> str:
    """Construct an exact, single-record API request; callers cannot choose a host."""
    return PMC_EFETCH_URL + "?" + urlencode({
        "db": "pmc", "id": normalize_pmcid(pmcid), "rettype": "xml", "retmode": "xml",
    })


def pmcid_from_fulltext_url(url: str) -> str | None:
    """Recognize only this fixed endpoint and its complete, exact query contract."""
    if not isinstance(url, str) or len(url) > 1024 or any(ord(c) < 32 or ord(c) == 127 for c in url):
        return None
    try:
        parts = urlsplit(url)
        if (parts.scheme != "https" or parts.netloc != "eutils.ncbi.nlm.nih.gov"
                or parts.path != "/entrez/eutils/efetch.fcgi" or parts.fragment):
            return None
        pairs = parse_qsl(parts.query, keep_blank_values=True, strict_parsing=True)
        params = dict(pairs)
        if (len(pairs) != 4 or set(params) != {"db", "id", "rettype", "retmode"}
                or params["db"] != "pmc" or params["rettype"] != "xml" or params["retmode"] != "xml"
                or not _PMCID.fullmatch(params["id"])):
            return None
        return normalize_pmcid(params["id"])
    except (ValueError, TypeError):
        return None


async def fetch_pmc_fulltext(fetcher, url: str):
    """Fetch one official API record using the same keyless gate as PubMed.

    Shared gate serializes NCBI operations in this server process and waits at
    least 0.34 seconds after completion. All transport/size/TLS/IP protections
    remain the fetcher's responsibility. Redirects cannot leave the endpoint.
    """
    if pmcid_from_fulltext_url(url) is None:
        raise ValueError("Only a single-record, fixed PMC EFetch XML URL is supported.")
    # Providers may import the URL constructor while defining their records;
    # defer the shared gate import to avoid a circular module dependency.
    from .providers.pubmed import _NCBI_GATE

    async with _NCBI_GATE.turn():
        response = await fetcher.fetch(url, respect_robots=False, scope_prefix=PMC_EFETCH_URL)
    if pmcid_from_fulltext_url(response.url) != pmcid_from_fulltext_url(url):
        raise PmcFullTextError("PMC full-text API returned a different request URL.", code="unsupported")
    return response


def _local(node) -> str:
    return etree.QName(node).localname if isinstance(node.tag, str) else ""


def _children(node, name):
    return [child for child in node if _local(child) == name] if node is not None else []


def _child(node, name):
    return next(iter(_children(node, name)), None)


def _safe_envelope(content: bytes):
    if not isinstance(content, bytes) or not content or len(content) > MAX_INPUT_BYTES:
        raise PmcFullTextError("PMC XML must contain 1 byte to 10 MiB.", code="unsupported")
    # Reject declarations even in UTF-16/32 input; an external standard DTD can
    # remain inert, but no internal entity definitions are accepted.
    if b"<!ENTITY" in content.replace(b"\x00", b"").upper():
        raise PmcFullTextError("PMC XML entity declarations are not supported.", code="unsupported")
    parser = etree.XMLParser(resolve_entities=False, load_dtd=False, no_network=True,
                             recover=False, huge_tree=False)
    try:
        root = etree.fromstring(content, parser)
    except (etree.XMLSyntaxError, ValueError) as exc:
        raise PmcFullTextError("PMC API returned malformed XML.", code="unsupported") from exc
    stack, count = [(root, 1)], 0
    while stack:
        node, depth = stack.pop()
        count += 1
        if count > MAX_XML_NODES or depth > MAX_XML_DEPTH:
            raise PmcFullTextError("PMC XML exceeds node or nesting limits.", code="parser_limit")
        if isinstance(node, etree._Entity):
            raise PmcFullTextError("PMC XML contains an unresolved entity.", code="unsupported")
        stack.extend((child, depth + 1) for child in node)
    return root


def extract_pmc_efetch(content: bytes, url: str) -> dict:
    """Validate a single-record envelope and hand only its verified article to JATS.

    IDs are read from primary front/article-meta, never from reference lists or
    nested response/sub-article records. A matching ID and primary body prose
    are required; abstracts, captions and metadata alone are not full text.
    """
    expected = pmcid_from_fulltext_url(url)
    if expected is None:
        raise ValueError("Expected a fixed PMC EFetch full-text URL.")
    root = _safe_envelope(content)
    if _local(root) == "pmc-articleset":
        if _children(root, "error") or _children(root, "ERROR"):
            raise PmcFullTextError("PMC API reports that this full-text record is unavailable.", code="unsupported")
        articles = _children(root, "article")
    elif _local(root) == "article":
        articles = [root]
    else:
        raise PmcFullTextError("PMC API did not return an article-set or article.", code="unsupported")
    if len(articles) != 1:
        raise PmcFullTextError("PMC full-text response must contain exactly one primary article.", code="unsupported")
    article = articles[0]
    metadata = _child(_child(article, "front"), "article-meta")
    observed = []
    for identifier in _children(metadata, "article-id"):
        if identifier.get("pub-id-type", "").lower() in _ID_TYPES:
            value = "".join(identifier.itertext()).strip()
            try:
                observed.append(normalize_pmcid(value))
            except ValueError as exc:
                raise PmcFullTextError("PMC article has an invalid primary PMCID.", code="unsupported") from exc
    if not observed or set(observed) != {expected}:
        raise PmcFullTextError("PMC article identity does not match the requested PMCID.", code="unsupported")
    page = extract_jats(etree.tostring(article, encoding="utf-8", with_tail=False), url)
    if not page.get("full_text"):
        raise PmcFullTextError("PMC XML contains no full article body prose; it was not stored as full text.",
            code="empty")
    page.update(
        pmcid=expected,
        acquisition_source="pmc_eutils",
        api_source_url=url,
        raw_sha256=hashlib.sha256(content).hexdigest(),
        identity_provenance="PMC EFetch article/front/article-meta/article-id",
        access_provenance={
            "method": "documented_pmc_efetch_api",
            "body_returned": True,
            "license_assertion": "See source-provided licenses; API availability does not imply a common license.",
            "policy_url": "https://pmc.ncbi.nlm.nih.gov/tools/oai/",
        },
    )
    return page


class PmcFullText:
    """Convenience reader for one PMCID; this class does not save to an archive."""

    def __init__(self, fetcher):
        self.fetcher = fetcher

    async def read(self, pmcid: str) -> dict:
        url = pmc_fulltext_url(pmcid)
        response = await fetch_pmc_fulltext(self.fetcher, url)
        return extract_pmc_efetch(response.content, url)


def europepmc_fulltext_url(pmcid: str) -> str:
    """Europe PMC's documented full-text XML endpoint for one PMCID."""
    return f"{EUROPE_PMC_FULLTEXT_BASE}{normalize_pmcid(pmcid)}/fullTextXML"


def pmc_html_url(pmcid: str) -> str:
    """The article page on pmc.ncbi.nlm.nih.gov; robots.txt there allows /articles/."""
    return f"https://pmc.ncbi.nlm.nih.gov/articles/{normalize_pmcid(pmcid)}/"


def pmc_dataset_list_url(pmcid: str) -> str:
    """S3 ListObjectsV2 request for the versions of one PMCID (documented in the bucket README)."""
    return PMC_DATASET_BASE + "?" + urlencode({
        "list-type": "2", "prefix": normalize_pmcid(pmcid) + ".", "delimiter": "/"})


def pmc_dataset_versions(listing: bytes, pmcid: str, *, limit: int = 3) -> list[int]:
    """Version numbers (ascending) of ``pmcid`` named in a ListObjectsV2 XML response."""
    from defusedxml import ElementTree

    expected = normalize_pmcid(pmcid)
    try:
        root = ElementTree.fromstring(listing)
    except Exception as exc:  # defusedxml raises several parser/forbidden-entity types
        raise PmcFullTextError("PMC dataset listing was not valid XML.", code="unsupported") from exc
    versions = set()
    for node in root.iter(_S3_NS + "Prefix"):
        match = _DATASET_PREFIX.fullmatch((node.text or "").strip())
        if match and "PMC" + match[1] == expected:
            versions.add(int(match[2]))
    return sorted(versions)[:limit]


def pmc_dataset_object_url(pmcid: str, version: int, kind: str) -> str:
    """Object URL inside one dataset version; ``kind`` is ``xml`` or ``pdf``."""
    if kind not in {"xml", "pdf"} or isinstance(version, bool) or not isinstance(version, int) or version < 1:
        raise ValueError("Unsupported PMC dataset object.")
    name = f"{normalize_pmcid(pmcid)}.{version}"
    return f"{PMC_DATASET_BASE}{name}/{name}.{kind}"
