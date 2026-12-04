"""Citation export helpers (v0.4 W4-3).

DOIs are formatted by their registration agency through DOI content negotiation
(``SafeFetcher.fetch_doi_citation``). Records without a DOI, or whose agency could not answer,
are written here from stored metadata as CSL-JSON and converted to BibTeX, RIS or a simple APA
7 reference. Locally generated text is marked ``generated_locally`` and needs checking: it uses
only the fields the metadata has (no volume or issue unless known) and does not apply sentence
case to titles.
"""

from __future__ import annotations

import asyncio
import re
import unicodedata
from typing import Any

FORMATS = ("bibtex", "ris", "csl-json", "apa")
MAX_IDENTIFIERS = 50

_CSL_TYPES = {
    "journal-article": "article-journal", "article": "article-journal", "journal article": "article-journal",
    "review": "article-journal", "letter": "article-journal", "editorial": "article-journal",
    "book-review": "review-book", "book": "book", "monograph": "book", "edited-book": "book",
    "reference-book": "book", "book-chapter": "chapter", "book-section": "chapter", "book-part": "chapter",
    "proceedings-article": "paper-conference", "posted-content": "article", "preprint": "article",
    "dissertation": "thesis", "report": "report", "dataset": "dataset", "webpage": "webpage",
}
_BIBTEX_TYPES = {"article-journal": "article", "review-book": "article", "book": "book",
                 "chapter": "incollection", "paper-conference": "inproceedings", "thesis": "phdthesis",
                 "report": "techreport", "article": "misc", "dataset": "misc", "webpage": "misc"}
_RIS_TYPES = {"article-journal": "JOUR", "review-book": "JOUR", "book": "BOOK", "chapter": "CHAP",
              "paper-conference": "CPAPER", "thesis": "THES", "report": "RPRT", "article": "JOUR",
              "dataset": "DATA", "webpage": "ELEC"}
_CJK = re.compile(r"[ᄀ-ᇿ぀-ヿ㄰-㆏㐀-䶿一-鿿가-힣]")
_DATE = re.compile(r"^(\d{4})(?:-(\d{2})(?:-(\d{2}))?)?")
_PAGES = re.compile(r"^\s*([A-Za-z]?\d+)\s*(?:[-–—]\s*([A-Za-z]?\d+))?\s*$")


def person(name: str) -> dict:
    """CSL name: "Family, Given" or "Given Family"; CJK or single-word names stay literal."""
    name = " ".join(str(name).split())
    if "," in name:
        family, given = (part.strip() for part in name.split(",", 1))
        return {"family": family, "given": given} if family and given else {"literal": name}
    parts = name.split(" ")
    if len(parts) < 2 or _CJK.search(name):
        return {"literal": name}
    return {"family": parts[-1], "given": " ".join(parts[:-1])}


def csl_from_record(record: dict, *, identifier: str, accessed: str | None = None) -> dict:
    """CSL-JSON from a normalized scholarly record or an archived page."""
    kind = str(record.get("work_type") or "").lower()
    csl: dict[str, Any] = {"id": identifier, "type": _CSL_TYPES.get(kind, "webpage" if record.get("_archived")
                                                                     else "article-journal")}
    if record.get("title"):
        csl["title"] = " ".join(str(record["title"]).split())
    authors = [a for a in record.get("authors") or [] if isinstance(a, str) and a.strip()]
    if authors:
        csl["author"] = [person(a) for a in authors[:100]]
    date = _DATE.match(str(record.get("published_at") or ""))
    if date:
        csl["issued"] = {"date-parts": [[int(part) for part in date.groups() if part]]}
    elif isinstance(record.get("year"), int):
        csl["issued"] = {"date-parts": [[record["year"]]]}
    venue = record.get("venue") or record.get("site_name")
    if venue:
        csl["container-title"] = " ".join(str(venue).split())
    if record.get("page_range"):
        csl["page"] = str(record["page_range"]).replace("--", "-")
    if record.get("doi"):
        csl["DOI"] = record["doi"]
    url = record.get("landing_url") or record.get("url")
    if url and not record.get("doi"):
        csl["URL"] = url
    if accessed and csl["type"] == "webpage":
        accessed_date = _DATE.match(accessed)
        if accessed_date:
            csl["accessed"] = {"date-parts": [[int(part) for part in accessed_date.groups() if part]]}
    return csl


def _year(csl: dict) -> str:
    parts = (csl.get("issued") or {}).get("date-parts") or [[]]
    return str(parts[0][0]) if parts and parts[0] else "n.d."


def _ascii_word(text: str) -> str:
    folded = unicodedata.normalize("NFKD", text)
    return "".join(ch for ch in folded if ch.isascii() and ch.isalnum())


def key_base(csl: dict) -> str:
    author = (csl.get("author") or [{}])[0]
    family = _ascii_word(author.get("family") or author.get("literal") or "") or "anon"
    words = [w for w in re.split(r"\W+", csl.get("title") or "") if len(w) > 3]
    word = _ascii_word(words[0]).lower() if words else ""
    return f"{family}{_year(csl).replace('n.d.', 'nd')}{word}"


def bibtex_key(csl: dict, used: set[str]) -> str:
    return unique_key(key_base(csl), used)


def unique_key(base: str, used: set[str]) -> str:
    key, suffix = base, 0
    while key in used:
        suffix += 1
        key = base + ("abcdefghijklmnopqrstuvwxyz"[suffix - 1] if suffix <= 26 else str(suffix))
    used.add(key)
    return key


_SAFE_KEY = re.compile(r"[A-Za-z][A-Za-z0-9_:.\-]{0,63}")


def rekey_bibtex(text: str, used: set[str], fallback: str = "ref") -> str:
    """Give a fetched BibTeX entry a key not used earlier in this export.

    Agency keys such as ``https://doi.org/10.48550/arxiv.1706.03762`` or ``1983`` break some
    LaTeX setups, so a key that is not a plain word is replaced by ``fallback``.
    """
    match = re.match(r"\s*(@\w+\s*\{\s*)([^,\s]+)\s*,", text)
    if not match:
        return text
    base = match.group(2) if _SAFE_KEY.fullmatch(match.group(2)) else fallback
    key = unique_key(base, used)
    return text[:match.start(2)] + key + text[match.end(2):]


_INLINE_TAG = re.compile(r"</?(?:i|b|em|strong|sup|sub|span|scp)(?:\s[^<>]*)?>", re.IGNORECASE)


def plain_bibliography(text: str) -> str:
    """Formatted references from some agencies (DataCite) carry HTML italics and entities."""
    import html

    if "<" not in text and "&" not in text:
        return text
    return html.unescape(_INLINE_TAG.sub("", text))


def _bib_value(value: str) -> str:
    value = value.replace("\\", "\\textbackslash{}")
    for char in "{}&%$#_":
        value = value.replace(char, "\\" + char)
    return "{" + value + "}"


def _name(author: dict, *, initials: bool = False) -> str:
    if "literal" in author:
        return author["literal"]
    given = author.get("given", "")
    if initials:
        given = " ".join(part[0] + "." for part in re.split(r"[\s.]+", given) if part)
    return f"{author.get('family', '')}, {given}".strip(", ")


def to_bibtex(csl: dict, key: str) -> str:
    kind = _BIBTEX_TYPES.get(csl.get("type"), "misc")
    fields = []
    if csl.get("author"):
        fields.append(("author", " and ".join(_name(a) for a in csl["author"])))
    if csl.get("title"):
        fields.append(("title", csl["title"]))
    if csl.get("container-title"):
        name = {"article": "journal", "incollection": "booktitle", "inproceedings": "booktitle"}.get(
            kind, "howpublished")
        fields.append((name, csl["container-title"]))
    if _year(csl) != "n.d.":
        fields.append(("year", _year(csl)))
    if csl.get("page"):
        fields.append(("pages", csl["page"].replace("-", "--")))
    if csl.get("DOI"):
        fields.append(("doi", csl["DOI"]))
    if csl.get("URL"):
        fields.append(("url", csl["URL"]))
    body = ",\n".join(f"  {name} = {_bib_value(str(value))}" for name, value in fields)
    return f"@{kind}{{{key},\n{body}\n}}"


def to_ris(csl: dict) -> str:
    lines = [f"TY  - {_RIS_TYPES.get(csl.get('type'), 'GEN')}"]
    for author in csl.get("author") or []:
        lines.append(f"AU  - {_name(author)}")
    if csl.get("title"):
        lines.append(f"TI  - {csl['title']}")
    if csl.get("container-title"):
        lines.append(f"T2  - {csl['container-title']}")
    if _year(csl) != "n.d.":
        lines.append(f"PY  - {_year(csl)}")
    pages = _PAGES.match(csl.get("page") or "")
    if pages:
        lines.append(f"SP  - {pages.group(1)}")
        if pages.group(2):
            lines.append(f"EP  - {pages.group(2)}")
    if csl.get("DOI"):
        lines.append(f"DO  - {csl['DOI']}")
    if csl.get("URL"):
        lines.append(f"UR  - {csl['URL']}")
    lines.append("ER  - ")
    return "\n".join(lines)


def to_apa(csl: dict) -> str:
    """A plain-text APA 7 reference from the available fields (no italics, no sentence-casing)."""
    authors = [_name(a, initials=True) for a in csl.get("author") or []]
    if len(authors) > 20:
        names = ", ".join(authors[:19]) + ", . . . " + authors[-1]
    elif len(authors) > 1:
        names = ", ".join(authors[:-1]) + ", & " + authors[-1]
    else:
        names = authors[0] if authors else ""
    title = (csl.get("title") or "Untitled").rstrip(".")
    parts = [f"{names} ({_year(csl)}). {title}." if names else f"{title}. ({_year(csl)})."]
    if csl.get("container-title"):
        parts.append(f"{csl['container-title']}" + (f", {csl['page'].replace('-', '–')}." if csl.get("page") else "."))
    if csl.get("DOI"):
        parts.append(f"https://doi.org/{csl['DOI']}")
    elif csl.get("URL"):
        parts.append(csl["URL"])
    return " ".join(parts)


def render(csl: dict, fmt: str, used_keys: set[str]) -> str:
    if fmt == "bibtex":
        return to_bibtex(csl, bibtex_key(csl, used_keys))
    if fmt == "ris":
        return to_ris(csl)
    if fmt == "apa":
        return to_apa(csl)
    import json

    return json.dumps(csl, ensure_ascii=False, indent=2)


def combine(texts: list[str], fmt: str) -> str:
    if fmt == "csl-json":
        import json

        return json.dumps([json.loads(text) for text in texts], ensure_ascii=False, indent=2)
    return ("\n\n" if fmt != "ris" else "\n").join(text.strip() for text in texts)


# ---------------------------------------------------------------- orchestration

_CSL_KEYS = ("type", "title", "author", "editor", "issued", "container-title", "volume", "issue", "page",
             "DOI", "URL", "ISSN", "ISBN", "publisher", "publisher-place", "language", "edition")
_CONCURRENCY = 4


def _clean_csl(text: str, identifier: str) -> str:
    """Keep the standard bibliographic CSL fields of a fetched record (no abstracts or reference lists)."""
    import json

    value = json.loads(text)
    if not isinstance(value, dict):
        raise ValueError("CSL-JSON must be one object.")
    kept = {"id": identifier, **{key: value[key] for key in _CSL_KEYS if key in value}}
    return json.dumps(kept, ensure_ascii=False, indent=2)


class CitationExporter:
    """Formats identifiers: DOI content negotiation first, stored metadata as the fallback."""

    def __init__(self, fetcher, scholarly, archive):
        self.fetcher, self.scholarly, self.archive = fetcher, scholarly, archive

    async def export(self, identifiers: list[str], fmt: str) -> dict:
        from .book_reviews import annotate_book_reviews
        from .network import CITATION_ACCEPT
        from .scholarly import normalize_identifier

        if fmt not in FORMATS:
            raise ValueError("format must be bibtex, ris, csl-json or apa.")
        if (isinstance(identifiers, (str, bytes)) or not isinstance(identifiers, list)
                or not 1 <= len(identifiers) <= MAX_IDENTIFIERS):
            raise ValueError(f"identifiers must be a list of 1 to {MAX_IDENTIFIERS} items.")
        items = []
        for raw in identifiers:
            if not isinstance(raw, str) or not 1 <= len(raw.strip()) <= 4096 or any(ord(c) < 32 for c in raw):
                raise ValueError("Each identifier must be 1 to 4096 characters without control characters.")
            if raw.strip() not in items:
                items.append(raw.strip())
        plans = []
        for identifier in items:
            try:
                kind, value = normalize_identifier(identifier).split(":", 1)
            except ValueError:
                kind, value = ("url", identifier) if identifier.startswith(("http://", "https://")) else (None, None)
            if kind == "arxiv":  # arXiv DOIs (DataCite) name the work without a version
                kind, value = "doi", "10.48550/arxiv." + re.sub(r"v[1-9]\d*$", "", value).lower()
            plans.append({"identifier": identifier, "kind": kind, "value": value})
        metadata = await self._openalex_by_doi([p["value"] for p in plans if p["kind"] == "doi"])
        semaphore = asyncio.Semaphore(_CONCURRENCY)

        async def one(plan):
            async with semaphore:
                return await self._entry(plan, fmt, CITATION_ACCEPT[fmt], metadata)

        entries = await asyncio.gather(*(one(plan) for plan in plans))
        records = [e.pop("_record") for e in entries if e.get("_record")]
        annotate_book_reviews(records)
        for entry, plan in zip(entries, plans):
            record = plan.get("record")
            if record is not None and record.get("likely_book_review"):
                entry.setdefault("warnings", []).append(
                    "Metadata looks like a book review (" + ", ".join(record.get("review_signals", []))
                    + "); check that you mean the review, not the reviewed book.")
        used: set[str] = set()
        texts = []
        for entry, plan in zip(entries, plans):
            if entry["status"] == "error":
                continue
            if fmt == "bibtex" and entry["source"] == "doi_content_negotiation":
                record = plan.get("record")
                fallback = (key_base(csl_from_record(record, identifier=plan["identifier"])) if record
                            else "doi" + _ascii_word(plan["value"] or ""))
                entry["text"] = rekey_bibtex(entry["text"], used, fallback)
            elif fmt == "bibtex":
                entry["text"] = render(entry.pop("_csl"), fmt, used)
            elif "_csl" in entry:
                entry["text"] = render(entry.pop("_csl"), fmt, used)
            texts.append(entry["text"])
            entry.pop("_csl", None)
        failed = sum(1 for e in entries if e["status"] == "error")
        local = sum(1 for e in entries if e["status"] == "generated_locally")
        warnings = []
        if local:
            warnings.append(f"{local} citation(s) were generated locally from stored metadata; check volume, "
                            "issue, pages and capitalization against the source.")
        return {"format": fmt, "status": "error" if failed == len(entries) else "partial" if failed else "ok",
                "entries": entries, "combined_text": combine(texts, fmt) if texts else "",
                "counts": {"requested": len(entries), "content_negotiation": len(entries) - failed - local,
                           "generated_locally": local, "failed": failed},
                "warnings": warnings}

    async def _openalex_by_doi(self, dois: list[str]) -> dict[str, dict]:
        """One OpenAlex batch request for book-review checks and local fallback metadata."""
        from .scholarly import _normalize_record

        provider = getattr(self.scholarly, "providers", {}).get("openalex")
        if not dois or provider is None or not hasattr(provider, "works_by_dois"):
            return {}
        try:
            response = await asyncio.wait_for(provider.works_by_dois(dois), timeout=20)
        except Exception:  # metadata is optional here; content negotiation still runs
            return {}
        found = {}
        for raw in response.get("results") or []:
            try:
                record = _normalize_record(raw, "openalex")
            except (ValueError, TypeError, AttributeError):
                continue
            for doi in record["identifier_aliases"].get("doi", []) + ([record["doi"]] if record.get("doi") else []):
                found.setdefault(doi.lower(), record)
        return found

    async def _entry(self, plan: dict, fmt: str, accept: str, metadata: dict) -> dict:
        identifier, kind, value = plan["identifier"], plan["kind"], plan["value"]
        entry: dict[str, Any] = {"identifier": identifier}
        if kind is None:
            return entry | {"status": "error", "error": "Not a DOI, arXiv, PMID, PMCID, OpenAlex id or URL."}
        if kind == "url":
            stored = self.archive.get_record(identifier)
            if stored is None:
                return entry | {"status": "error",
                                "error": "This URL is not in the archive; read it with scrape_url first."}
            page, _, fetched_at = stored
            from datetime import datetime, timezone
            from urllib.parse import urlsplit

            record = {"title": page.get("title"), "authors": page.get("authors") or [],
                      "published_at": page.get("published_at"), "url": identifier, "_archived": True,
                      "site_name": urlsplit(identifier).hostname}
            accessed = datetime.fromtimestamp(fetched_at, timezone.utc).date().isoformat()
            return entry | self._local(record, identifier, accessed=accessed)
        record = None
        if kind == "doi":
            record = metadata.get(value.lower())
        else:
            resolved = await self.scholarly.resolve(f"{kind}:{value}")
            record = next(iter(resolved.get("results") or []), None)
            if record is None:
                return entry | {"status": "error", "error": "The identifier could not be resolved."}
            if record.get("doi"):
                kind, value = "doi", record["doi"]
        plan["record"] = record
        if record is not None:
            entry["_record"] = record
        if kind == "doi":
            try:
                result = await self.fetcher.fetch_doi_citation(value, accept)
                text = result.content.decode("utf-8", errors="replace").strip()
                if not text or result.content_type.lower().startswith("text/html"):
                    raise ValueError("The registration agency returned no citation text.")
                if fmt == "csl-json":
                    text = _clean_csl(text, identifier)
                elif fmt == "apa":
                    text = plain_bibliography(text)
                return entry | {"status": "ok", "source": "doi_content_negotiation", "text": text}
            except Exception as exc:  # fall back to stored metadata below
                code = getattr(exc, "status_code", None)
                reason = f"HTTP {code}" if isinstance(code, int) else type(exc).__name__
                entry["warnings"] = [f"DOI content negotiation failed ({reason})."]
                if record is None:
                    return entry | {"status": "error",
                                    "error": f"DOI content negotiation failed ({reason}) and no metadata was found."}
        return entry | self._local(record, identifier)

    @staticmethod
    def _local(record: dict, identifier: str, *, accessed: str | None = None) -> dict:
        csl = csl_from_record(record, identifier=identifier, accessed=accessed)
        return {"status": "generated_locally", "source": "local_metadata", "generated_locally": True,
                "_csl": csl, "text": ""}
