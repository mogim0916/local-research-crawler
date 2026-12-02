"""Preserve Federal Register full-text HTML, including regulatory authority.

The official ``/documents/full_text/html/`` endpoint often returns a fragment
whose first heading is AGENCY, not the document title. Publication metadata may
be absent. Never promote a URL date, effective date, or filing date to publication
date, and never enrich from unrelated discovery results in this adapter.
"""

from __future__ import annotations

import copy
import re
from datetime import date, datetime
from urllib.parse import urlsplit


_SPACE = re.compile(r"\s+")
_PATH = re.compile(r"^/documents/full_text/html/\d{4}/\d{2}/\d{2}/(\d{4}-\d{4,6})\.html$")
_DOCUMENT = re.compile(r"\bFR\s+Doc\.\s+(\d{4}-\d{4,6})\b", re.I)
_FILED = re.compile(r"\bFiled\s+(\d{1,2})-(\d{1,2})-(\d{4}|\d{2})\b(?:;\s*([^\]]+))?", re.I)
_MONTHS = {name.casefold(): index for index, name in enumerate(
    ["January", "February", "March", "April", "May", "June", "July", "August",
     "September", "October", "November", "December"], 1)}
_ENGLISH_DATE = re.compile(r"\b(" + "|".join(_MONTHS) + r")\s+(\d{1,2})[,.]?\s+(\d{4})\b", re.I)
_SECTION_LABELS = {"AGENCY", "ACTION", "SUMMARY", "DATES", "ADDRESSES",
                   "FOR FURTHER INFORMATION CONTACT", "SUPPLEMENTARY INFORMATION"}


def _class(name: str) -> str:
    return f"contains(concat(' ',normalize-space(@class),' '),' {name} ')"


def _text(node) -> str:
    return _SPACE.sub(" ", "".join(node.itertext())).strip() if node is not None else ""


def _day(year: int, month: int, day: int) -> str | None:
    try:
        return date(year, month, day).isoformat()
    except ValueError:
        return None


def _explicit_day(raw: str) -> str | None:
    iso = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})(?:T\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:\d{2})?)?", raw)
    if iso:
        if "T" in raw:
            try:
                datetime.fromisoformat(raw.replace("Z", "+00:00"))
            except ValueError:
                return None
        return _day(*(int(value) for value in iso.groups()))
    match = _ENGLISH_DATE.fullmatch(raw.rstrip("."))
    return _day(int(match[3]), _MONTHS[match[1].casefold()], int(match[2])) if match else None


def _head_metadata(root) -> dict:
    titles, publications = [], []
    for node in root.xpath("//head/meta[@content]"):
        key = (node.get("name") or node.get("property") or "").casefold()
        raw = _SPACE.sub(" ", node.get("content", "")).strip()
        if not raw:
            continue
        if key in {"citation_title", "dc.title", "dcterms.title", "og:title"}:
            titles.append({"value": raw, "raw": raw, "source": "meta:" + key})
        if key in {"citation_publication_date", "article:published_time", "dc.date.issued", "dcterms.issued"}:
            publications.append({"value": _explicit_day(raw), "raw": raw,
                                 "source": "meta:" + key, "scope": "document publication metadata"})
    for node in root.xpath("//head/title"):
        if _text(node):
            titles.append({"value": _text(node), "raw": _text(node), "source": "head/title"})
    usable_titles = []
    for item in titles:
        value = re.sub(r"^Federal Register\s*::\s*|\s*[|–—-]\s*Federal Register$", "", item["value"]).strip()
        if value and value.upper().rstrip(":") not in _SECTION_LABELS and value.casefold() != "federal register":
            usable_titles.append({**item, "value": value})
    for item in publications:
        item["valid"] = item["value"] is not None
    values = {item["value"] for item in publications if item["valid"]}
    ambiguous = len(values) > 1
    publication = next((item for item in publications if item["valid"]), None) if not ambiguous else None
    return {
        "observed_title": usable_titles[0]["value"] if usable_titles else None,
        "title_provenance": usable_titles[0] if usable_titles else None,
        "title_observations": usable_titles,
        "title_metadata_conflict": len({item["value"] for item in usable_titles}) > 1,
        "published_at": publication["value"] if publication else None,
        "date_provenance": publication,
        "publication_date_observations": publications,
        "publication_date_ambiguous": ambiguous,
    }


def _filing_observation(raw: str, document_number: str) -> dict | None:
    match = _FILED.search(raw)
    if not match:
        return None
    year = int(match[3])
    if len(match[3]) == 2:
        # The explicit two-digit year is resolved only adjacent to the observed
        # document-number year. Do not use today's date or Python's 1969 pivot.
        document_year = int(document_number[:4])
        candidates = [value for value in range(document_year - 1, document_year + 2) if value % 100 == year]
        year = candidates[0] if len(candidates) == 1 else 0
    value = _day(year, int(match[1]), int(match[2]))
    return {"value": value, "valid": value is not None, "raw": match[0].strip(),
            "source": "p.frdoc", "scope": "filing date (not publication)",
            "time_raw": match[4].strip() if match[4] else None, "timezone": None}


def _executive_order_heading(root):
    headings = root.xpath('//body/h1[@id="h-1"]')
    if len(headings) != 1 or not _text(headings[0]):
        return None
    heading = headings[0]
    body = heading.getparent()
    sequence = heading.xpath('preceding-sibling::*[1][self::p]')
    if len(sequence) != 1:
        return None
    order = re.fullmatch(r"Executive Order ([0-9]+) of .+", _text(sequence[0]))
    if not order or sequence[0].xpath('./a/@href') != ["/executive-order/" + order[1]]:
        return None
    signatures = body.xpath('./div[' + _class("signature") + ']/p[' + _class("signature-place") + ']')
    if [_text(node) for node in signatures] != ["THE WHITE HOUSE,"] or not body.xpath('./p[@id="p-1" and @data-page]'):
        return None
    return heading


def select_federal_register(root, url: str):
    """Return ``(content_copy, metadata)`` or ``None`` for an unrecognized body.

    Qualifies only the official HTML full-text route plus one matching FR Doc
    marker in the source end matter. ``observed_title`` and ``published_at`` may
    be None; use ``fallback_title`` as a display label only. The supplied root is
    never mutated. Render returned content without article-density filtering;
    preserve HTML tables when row/column spans matter to regulatory text.
    """
    parsed = urlsplit(url)
    match = _PATH.fullmatch(parsed.path)
    if parsed.scheme != "https" or parsed.hostname not in {"www.federalregister.gov", "federalregister.gov"} or not match:
        return None
    preambles = root.xpath("descendant-or-self::*[" + _class("preamble") + "]")
    order_heading = _executive_order_heading(root) if not preambles else None
    if len(preambles) == 1:
        source = preambles[0].getparent()
    elif order_heading is not None:
        source = order_heading.getparent()
    else:
        return None
    if source is None:
        return None
    end_matter = source.xpath('./*[' + _class("end-matter") + ']')
    markers = [node for end in end_matter for node in end.xpath('.//p[' + _class("frdoc") + ']')]
    if len(markers) != 1:
        return None
    marker_text = _text(markers[0])
    identities = _DOCUMENT.findall(marker_text)
    if len(identities) != 1 or identities[0] != match[1]:
        return None
    document_number = identities[0]
    # Cross-check a document marker link when present; unlike regulatory
    # citations, this anchor purports to identify the document being rendered.
    links = markers[0].xpath('.//a[@href]')
    for link in links:
        target = urlsplit(link.get("href", ""))
        if target.netloc and target.hostname not in {"www.federalregister.gov", "federalregister.gov"}:
            return None
        if target.path != "/d/" + document_number:
            return None

    metadata = _head_metadata(root)
    if order_heading is not None:
        observed_title = _text(order_heading)
        observation = {"value": observed_title, "raw": observed_title, "source": "executive-order body h1#h-1"}
        metadata["title_observations"].insert(0, observation)
        metadata["observed_title"] = observed_title
        metadata["title_provenance"] = observation
        metadata["title_metadata_conflict"] = len({
            item["value"] for item in metadata["title_observations"]
        }) > 1
    filing = _filing_observation(marker_text, document_number)
    dates = source.xpath('.//*[@id="dates"]')
    effective = []
    for section in dates:
        for node in section.xpath('.//p'):
            text = _text(node)
            if not re.match(r"(?:Effective\s+date\s*:|(?:This\s+)?(?:interim\s+final\s+)?rule\s+is\s+effective\b)", text, re.I):
                continue
            # A single labelled paragraph can contain qualifications or multiple
            # dates. Preserve its wording and do not flatten it to one deadline.
            values = [_day(int(item[3]), _MONTHS[item[1].casefold()], int(item[2]))
                      for item in _ENGLISH_DATE.finditer(text)]
            effective.append({"values": values, "raw": text, "source": "#dates p",
                              "scope": "effective date (not publication)"})
    content = copy.deepcopy(source)
    removed = {"fr-seal-block", "printed-page-inline", "printed-page-details"}
    for node in list(content.iterdescendants()):
        if removed.intersection(node.get("class", "").split()) and node.getparent() is not None:
            node.drop_tree()
    # Do NOT remove the generic document-markup class: its .stars elements are
    # meaningful omissions in amended regulatory text, not navigation chrome.
    authorities = content.xpath('.//p[' + _class("authority") + ']')
    warnings = []
    if metadata["observed_title"] is None:
        warnings.append("Federal Register body fragment has no explicit document title; the document-number label is not a bibliographic title.")
    if metadata["published_at"] is None:
        warnings.append("Federal Register publication date is not established in this HTML; filing, effective, and URL dates are not substituted.")
    if metadata["publication_date_ambiguous"]:
        warnings.append("Federal Register explicit publication metadata conflicts; publication date remains unknown.")
    if metadata["title_metadata_conflict"]:
        warnings.append("Federal Register title metadata conflicts; all source observations are retained.")
    metadata.update({
        "document_number": document_number,
        "document_number_provenance": {"source": "p.frdoc", "raw": marker_text, "url_identity_matches": True},
        "fallback_title": "Federal Register document " + document_number,
        "publication_metadata_available": metadata["published_at"] is not None,
        "filing_date_observations": [filing] if filing else [],
        "effective_date_observations": effective,
        "dates_section_text": [_text(node) for node in dates],
        "issuing_agencies": [_text(node) for node in source.xpath('.//h6[' + _class("agency") + ' or ' + _class("sub-agency") + ']')],
        "signatories": [_text(node) for node in source.xpath('.//p[' + _class("signature-name") + ']')],
        "authority_paragraph_count": len(authorities),
        "warnings": warnings,
    })
    return content, metadata
