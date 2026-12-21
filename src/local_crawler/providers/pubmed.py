"""Keyless PubMed and Europe PMC metadata providers.

Official interfaces (reviewed 2026-11-30):
https://eutilities.github.io/site/API_Key/usageandkey/
https://www.ncbi.nlm.nih.gov/books/NBK25499/?report=printable
https://github.com/EuropePMC/epmc-tools
https://dev.europepmc.org/downloads/openaccess
https://dtd.nlm.nih.gov/ncbi/pubmed/doc/out/250101/att-RefType-c.html

Only fixed, documented API routes bypass website robots policies. Transport
public-IP checks, bounded downloads and redirect scopes remain in force.
PMC identifiers alone never imply open access. Full-text candidates use the
official Europe PMC fullTextXML route only after its metadata confirms OA and
repository availability. Search never downloads full text.
"""

from __future__ import annotations

import asyncio
import calendar
import json
import math
import re
import threading
import time
import unicodedata
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urlencode

from defusedxml import ElementTree

EUTILS_BASE = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/"
EPMC_BASE = "https://www.ebi.ac.uk/europepmc/webservices/rest/"
_PMID = re.compile(r"[1-9][0-9]{0,8}")
_PMCID = re.compile(r"PMC[1-9][0-9]*")
_DOI = re.compile(r"10\.[0-9]{4,9}/[^\s<>\"]+", re.IGNORECASE)
_METADATA_MAX_BYTES = 5 * 1024 * 1024
_PUBLICATION_TYPE_CLAIMS = {
    "retracted publication": {"is_retracted": True},
    "retraction of publication": {"publication_role": "retraction_notice"},
    "retraction notice": {"publication_role": "retraction_notice"},
    "published erratum": {"publication_role": "correction_notice"},
}
_COMMENTS_CORRECTIONS_TYPES = {
    "AssociatedDataset", "AssociatedPublication", "Cites", "CommentIn", "CommentOn",
    "CorrectedandRepublishedFrom", "CorrectedandRepublishedIn", "ErratumFor", "ErratumIn",
    "ExpressionOfConcernFor", "ExpressionOfConcernIn", "OriginalReportIn", "ReprintIn",
    "ReprintOf", "RepublishedFrom", "RepublishedIn", "RetractedandRepublishedFrom",
    "RetractedandRepublishedIn", "RetractionIn", "RetractionOf", "SummaryForPatientsIn",
    "UpdateIn", "UpdateOf",
}


class PubMedProviderError(RuntimeError):
    """Sanitized upstream failure, with machine-readable retry information."""

    def __init__(self, provider: str, code: str, *, status_code: int | None = None,
                 retry_after_seconds: int | None = None):
        self.provider = provider
        self.code = code
        self.status_code = status_code
        self.retry_after_seconds = retry_after_seconds
        self.retryable = code in {"rate_limited", "upstream_unavailable", "network_error", "cooling_down"}
        super().__init__(f"{provider}: {code}" + (f" (HTTP {status_code})" if status_code else ""))

    def as_dict(self) -> dict:
        data = {"provider": self.provider, "code": self.code,
                "status_code": self.status_code, "retryable": self.retryable}
        if self.retry_after_seconds is not None:
            data["retry_after_seconds"] = self.retry_after_seconds
        return data


# Failures that suggest the upstream is hanging or overloaded. Rejections of our
# own request (4xx) and malformed bodies say nothing about upstream health.
_COOLDOWN_CODES = frozenset({"network_error", "upstream_unavailable", "rate_limited"})


class _GateCoolingDown(Exception):
    def __init__(self, remaining: float):
        self.remaining = remaining
        super().__init__("gate is cooling down")


class _RequestGate:
    """Process-global, cross-event-loop gate; no more than one active request.

    A nonzero ``cooldown`` lets callers mark the upstream as failing so that
    later requests fail fast instead of each waiting out another timeout.
    """

    def __init__(self, interval: float, *, cooldown: float = 0.0, clock=time.monotonic,
                 sleep=asyncio.sleep):
        self.interval = interval
        self.cooldown = cooldown
        self.clock = clock
        self.sleep = sleep
        self.lock = threading.Lock()
        self.next_allowed = 0.0
        self.cooling_until = 0.0

    def cooldown_remaining(self) -> float:
        # Adding the interval then subtracting the clock can overshoot by an
        # ulp. Bound it before rounding up to whole Retry-After seconds.
        return max(0.0, min(self.cooldown, self.cooling_until - self.clock()))

    def start_cooldown(self) -> None:
        if self.cooldown > 0:
            self.cooling_until = max(self.cooling_until, self.clock() + self.cooldown)

    def reset_cooldown(self) -> None:
        self.cooling_until = 0.0

    @asynccontextmanager
    async def turn(self, *, refuse_while_cooling: bool = False):
        while not self.lock.acquire(blocking=False):
            await self.sleep(0.02)
        requested = False
        try:
            # A request queued behind a failing one must not start another wait.
            if refuse_while_cooling and (left := self.cooldown_remaining()) > 0:
                raise _GateCoolingDown(left)
            requested = True
            while (remaining := self.next_allowed - self.clock()) > 0:
                await self.sleep(remaining)
            yield
        finally:
            # NCBI permits <=3 requests/s without a key. Waiting after completion
            # is conservative and also spaces failed attempts. Separate processes
            # must share one server or coordinate their IP-wide request budget.
            if requested:
                self.next_allowed = self.clock() + self.interval
            self.lock.release()


_NCBI_GATE = _RequestGate(0.34, cooldown=30.0)
_EPMC_GATE = _RequestGate(1.0, cooldown=60.0)


class _PlainText(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []

    def handle_data(self, data):
        self.parts.append(data)

    def handle_starttag(self, tag, attrs):
        if tag in {"p", "br", "h1", "h2", "h3"}:
            self.parts.append(" ")


def _plain(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    parser = _PlainText()
    parser.feed(value)
    return " ".join("".join(parser.parts).split())


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _validate(query, limit, year_from, year_to, open_access_only):
    if not isinstance(query, str) or not 1 <= len(query.strip()) <= 1000:
        raise ValueError("query must contain 1 to 1000 characters.")
    if any(ord(char) < 32 and not char.isspace() for char in query):
        raise ValueError("query contains unsupported control characters.")
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100:
        raise ValueError("limit must be an integer between 1 and 100.")
    for year in (year_from, year_to):
        if year is not None and (isinstance(year, bool) or not isinstance(year, int) or not 1500 <= year <= 2100):
            raise ValueError("year filters must be integers between 1500 and 2100.")
    if year_from is not None and year_to is not None and year_from > year_to:
        raise ValueError("year_from must not exceed year_to.")
    if not isinstance(open_access_only, bool):
        raise ValueError("open_access_only must be a boolean.")
    return query.strip()


def _identifier(identifier: str) -> tuple[str, str] | None:
    if not isinstance(identifier, str) or not 1 <= len(identifier.strip()) <= 300:
        raise ValueError("identifier must contain 1 to 300 characters.")
    identifier = identifier.strip()
    kind, colon, value = identifier.partition(":")
    if colon and kind.lower() in {"pmid", "pmcid", "doi"}:
        kind = kind.lower()
    else:
        value = identifier
        kind = "pmcid" if value.upper().startswith("PMC") else "pmid" if value.isdecimal() else "doi"
    if kind == "pmid" and _PMID.fullmatch(value):
        return kind, value
    if kind == "pmcid" and _PMCID.fullmatch(value.upper()):
        return kind, value.upper()
    if kind == "doi" and _DOI.fullmatch(value):
        return kind, value.lower()
    return None


def _envelope(provider: str, results: list, warnings: list | None = None, **extra) -> dict:
    return {"results": results, "warnings": warnings or [], "source_engine": provider, **extra}


_QUERY_STOP_WORDS = frozenset({
    "a", "an", "and", "are", "as", "at", "be", "by", "for", "from", "in", "is",
    "it", "not", "of", "on", "or", "that", "the", "this", "to", "was", "were", "with",
})
_DATE_QUERY_CLAUSE = re.compile(
    r'"?\d{4}(?:/\d{1,2}){0,2}"?(?:\s*:\s*"?\d{4}(?:/\d{1,2}){0,2}"?)?'
    r'\s*\[(?:date - [a-z ]+|pdat|dp|edat|mhda|crdt)\]', re.IGNORECASE,
)
_RELATIVE_DATE_QUERY_CLAUSE = re.compile(
    r'"last\s+[0-9]+\s+(?:days|months|years)"\s*\[(?:dp|pdat|edat|crdt)\]'
    r'|"last\s+(?:[0-9]+\s+)?year"\s*\[(?:dp|pdat)\]', re.IGNORECASE,
)


def _query_words(value: str) -> list[str]:
    # Comparison only: retain the original query and returned translation. PubMed
    # may remove accents in phrasesnotfound (e.g. Arbeitsgedächtnistraining).
    value = _DATE_QUERY_CLAUSE.sub(" ", value)
    # Official relative-date clauses are filters, never missing topic words.
    # Help #searching-for-a-relative-date-range lists dp/edat/crdt; #dp also
    # documents pdat as a dp alias and the singular "last X year" form;
    # #filter-strategy-pubdate explicitly uses "last year"[dp].
    # Comparison only: preserve the user's query and upstream translation.
    value = _RELATIVE_DATE_QUERY_CLAUSE.sub(" ", value)
    value = re.sub(r'"pubmed pmc"\s*\[sb\]', " ", value, flags=re.IGNORECASE)
    value = re.sub(r"\[[^\]]*\]", " ", value)
    value = "".join(c for c in unicodedata.normalize("NFKD", value.casefold())
                    if not unicodedata.combining(c))
    return [word for word in re.findall(r"[^\W_]+", value) if word not in _QUERY_STOP_WORDS]


def _pubmed_query_structure(query: str) -> tuple[tuple | None, str | None]:
    """Bounded Boolean structure, without interpreting unsupported atoms.

    PubMed Help (checked 2026-12-06) specifies left-to-right Boolean evaluation,
    nested parentheses, uppercase operators and implicit AND between concepts:
    https://pubmed.ncbi.nlm.nih.gov/help/#combining-search-terms-with-boolean-operators-and-or-not
    Keep phrases/field tags opaque while finding operators. An untagged text
    span may be mapped as a multiword concept; comparison still honors ATM.
    """
    tokens: list[str] = []
    text: list[str] = []
    issue = None

    def flush():
        if value := "".join(text).strip():
            tokens.append(value)
        text.clear()

    index = 0
    while index < len(query):
        char = query[index]
        if char in {'"', '['}:
            end = query.find('"' if char == '"' else ']', index + 1)
            if end < 0 or (char == '[' and '[' in query[index + 1:end]):
                return None, "unbalanced_quote_or_field"
            text.append(query[index:end + 1])
            index = end + 1
            if char == '[':
                flush()  # Each field-qualified concept ends at its closing tag.
            continue
        if char == ']':
            return None, "unbalanced_quote_or_field"
        if char in '()&|':
            flush()
            tokens.append({'&': 'AND', '|': 'OR'}.get(char, char))
            index += 1
            continue
        # Operators must stand alone, outside quotes and field tags. A word
        # within a DOI, hyphenated term or ordinary lowercase prose is not one.
        operator = re.match(r"(?:AND|OR|NOT)(?=$|\s|[()&|])", query[index:])
        if operator and (index == 0 or query[index - 1].isspace()
                         or query[index - 1] in '()&|'):
            flush()
            tokens.append(operator.group())
            index += len(operator.group())
            continue
        text.append(char)
        index += 1
    flush()
    if len(tokens) > 512:
        return None, "token_limit"
    position = 0

    def operand(depth: int) -> tuple:
        nonlocal position, issue
        if depth > 64:
            raise ValueError("nesting_limit")
        if position >= len(tokens) or tokens[position] in {')', 'AND', 'OR', 'NOT'}:
            raise ValueError("invalid_boolean_structure")
        token = tokens[position]
        position += 1
        if token == '(':
            clause = expression(depth + 1)
            if position >= len(tokens) or tokens[position] != ')':
                raise ValueError("unbalanced_parentheses")
            position += 1
            if position < len(tokens) and tokens[position].startswith('['):
                position += 1
                issue = "unsupported_query_atom"
                return ('unknown',)  # Do not guess group-level field semantics.
            return clause
        # Group field qualifiers, History references, proximity, wildcard and
        # range atoms need semantics this guard does not implement. They prove
        # no loss, but cannot erase a separate, known AND constraint's loss.
        without_fields = re.sub(r"\[[^\]]*\]", "", token)
        doi = _DOI.fullmatch(without_fields.strip().strip('"'))
        if token.startswith('[') or (not doi and any(c in token for c in '#*~')):
            issue = "unsupported_query_atom"
            return ('unknown',)
        outside_quotes = re.sub(r'"[^"]*"', "", without_fields)
        if ':' in outside_quotes and not doi and not _DATE_QUERY_CLAUSE.fullmatch(token):
            issue = "unsupported_query_atom"
            return ('unknown',)
        return ('term', set(_query_words(token)))

    def expression(depth: int) -> tuple:
        nonlocal position
        clause = operand(depth)
        while position < len(tokens) and tokens[position] != ')':
            operator = tokens[position]
            if operator in {'AND', 'OR', 'NOT'}:
                position += 1
            else:
                operator = 'AND'  # Adjacent concepts/groups use implicit AND.
            other = operand(depth)
            clause = (operator, clause, other)
        return clause

    try:
        clause = expression(0)
        if position != len(tokens):
            raise ValueError("unbalanced_parentheses")
    except ValueError as exc:
        return None, str(exc)
    return clause, issue


def _query_clause_lost(clause: tuple | None, ignored: set[str], covered: set[str]) -> bool:
    """Prove loss only: preserved/unknown leaves cannot prove missing topics."""
    if clause is None or clause[0] == 'unknown':
        return False
    if clause[0] == 'term':
        return bool((clause[1] & ignored) - covered)
    left = _query_clause_lost(clause[1], ignored, covered)
    if clause[0] == 'NOT':
        return left  # Excluded concepts cannot satisfy a positive constraint.
    right = _query_clause_lost(clause[2], ignored, covered)
    if clause[0] == 'AND':
        return left or right
    return left and right


def _pubmed_query_diagnostics(query: str, result: dict) -> dict:
    """Quarantine demonstrated topic loss, without judging semantic relevance.

    A translation can legitimately use MeSH synonyms rather than the user's
    words. Only an explicit ignored-phrase signal or a filters-only translation
    triggers withholding. Unreported translations remain usable, but unverified.
    """
    translation = result.get("querytranslation")
    diagnostics = {
        "status": "unverified", "query_translation": None, "ignored_terms": [],
        "reason": "translation_not_reported", "followup_skipped": False,
    }
    structure, syntax_issue = _pubmed_query_structure(query)
    if syntax_issue:
        diagnostics.update(syntax_status="unverified", syntax_reason=syntax_issue)
    if not isinstance(translation, str):
        return diagnostics
    diagnostics.update(status="ok", query_translation=translation[:16000], reason=None)
    requested = set(_query_words(query))
    translated = set(_query_words(translation))
    if requested and not translated and _query_clause_lost(structure, requested, set()):
        # This includes a non-English query silently discarded without errorlist.
        diagnostics.update(status="query_degraded", ignored_terms=[query],
                           reason="filters_only_translation", followup_skipped=True)
        return diagnostics

    # Honor NCBI's own synonym/MeSH mappings when their target survived. Do not
    # require literal overlap between an original term and its translation.
    covered = set(translated)
    mappings = result.get("translationset", [])
    for mapping in mappings if isinstance(mappings, list) else []:
        if not isinstance(mapping, dict):
            continue
        source, target = mapping.get("from"), mapping.get("to")
        if isinstance(source, str) and isinstance(target, str):
            target_words = set(_query_words(target))
            if target_words and target_words <= translated:
                covered.update(_query_words(source))

    errors = result.get("errorlist")
    phrases = errors.get("phrasesnotfound", []) if isinstance(errors, dict) else []
    if isinstance(phrases, list):
        for phrase in phrases:
            if not isinstance(phrase, str):
                continue
            words = set(_query_words(phrase))
            # Anchor upstream strings to the request; never relay arbitrary
            # upstream error text as an ignored topic.
            if (words and words <= requested and not words <= covered
                    and phrase[:1000] not in diagnostics["ignored_terms"]):
                diagnostics["ignored_terms"].append(phrase[:1000])
    if diagnostics["ignored_terms"]:
        # AND needs both clauses; OR survives while one alternative has no
        # demonstrated loss. NOT's exclusions never substitute for positives.
        ignored = {word for phrase in diagnostics["ignored_terms"] for word in _query_words(phrase)}
        if _query_clause_lost(structure, ignored, covered):
            diagnostics.update(status="query_degraded", reason="topic_terms_ignored",
                               followup_skipped=True)
            return diagnostics
    if result.get("warninglist") or errors:
        diagnostics.update(status="warning", reason="upstream_query_warning")
    elif syntax_issue:
        diagnostics.update(status="warning", reason="query_syntax_unverified")
    return diagnostics


def _cooling_error(provider: str, remaining: float) -> PubMedProviderError:
    return PubMedProviderError(provider, "cooling_down", retry_after_seconds=max(1, math.ceil(remaining)))


def _classify(exc: Exception, provider: str) -> PubMedProviderError:
    status = getattr(exc, "status_code", None)
    code = ("rate_limited" if status == 429 else "upstream_unavailable" if status and status >= 500
            else "request_rejected" if status else "network_error")
    # Never propagate raw URLs, exception messages, upstream error strings,
    # contact addresses, or configured credentials through the public API.
    return PubMedProviderError(provider, code, status_code=status)


async def _fetch_checked(fetcher, url: str, base: str, provider: str) -> bytes:
    try:
        response = await fetcher.fetch(url, respect_robots=False, scope_prefix=base)
        status = getattr(response, "status_code", 200)
        if status == 429:
            raise PubMedProviderError(provider, "rate_limited", status_code=429)
        if status >= 400:
            raise PubMedProviderError(provider, "upstream_unavailable" if status >= 500 else "request_rejected", status_code=status)
        content = response.content
        if not isinstance(content, bytes) or len(content) > _METADATA_MAX_BYTES:
            raise PubMedProviderError(provider, "invalid_or_oversized_response")
        return content
    except PubMedProviderError:
        raise
    except Exception as exc:
        raise _classify(exc, provider) from None


async def _request(fetcher, url: str, base: str, provider: str, gate: _RequestGate) -> bytes:
    try:
        if (remaining := gate.cooldown_remaining()) > 0:
            raise _cooling_error(provider, remaining)
        try:
            async with gate.turn(refuse_while_cooling=True):
                try:
                    return await _fetch_checked(fetcher, url, base, provider)
                except PubMedProviderError as exc:
                    # Mark inside the turn so a queued request sees the cooldown.
                    if exc.code in _COOLDOWN_CODES:
                        gate.start_cooldown()
                    raise
        except _GateCoolingDown as cooling:
            raise _cooling_error(provider, cooling.remaining) from None
    except PubMedProviderError:
        raise
    except Exception as exc:
        raise _classify(exc, provider) from None


def _json(content: bytes, provider: str) -> dict:
    try:
        data = json.loads(content)
    except (ValueError, UnicodeError):
        raise PubMedProviderError(provider, "invalid_json_response") from None
    if not isinstance(data, dict):
        raise PubMedProviderError(provider, "invalid_json_response")
    if data.get("error") or data.get("errCode"):
        # Inspect for classification only; do not expose the upstream body.
        detail = str(data.get("error", "")).lower()
        code = "rate_limited" if "rate limit" in detail or str(data.get("errCode")) == "429" else "upstream_error"
        raise PubMedProviderError(provider, code)
    return data


def _date_parts(year: str, month: str = "", day: str = "") -> str | None:
    if not re.fullmatch(r"[12][0-9]{3}", year or ""):
        return None
    if not month:
        return year
    try:
        month_number = int(month) if month.isdecimal() else list(calendar.month_abbr).index(month[:3].title())
        if not 1 <= month_number <= 12:
            return year
    except ValueError:
        return year
    if not day or not day.isdecimal():
        return f"{year}-{month_number:02d}"
    try:
        return datetime(int(year), month_number, int(day)).date().isoformat()
    except ValueError:
        return f"{year}-{month_number:02d}"


def _epmc_record(item: dict) -> dict | None:
    title = _plain(item.get("title"))
    source = str(item.get("source", ""))
    identifier = str(item.get("id", ""))
    if not title or not re.fullmatch(r"[A-Z]{2,8}", source) or not re.fullmatch(r"[A-Za-z0-9._-]{1,80}", identifier):
        return None
    pmid = str(item.get("pmid", identifier if source == "MED" else ""))
    pmid = pmid if _PMID.fullmatch(pmid) else None
    pmcid = str(item.get("pmcid", "")).upper()
    pmcid = pmcid if _PMCID.fullmatch(pmcid) else None
    if source == "MED" and (not pmid or pmid != identifier):
        return None
    if source == "PMC" and pmcid and identifier.upper() != pmcid:
        return None
    doi = str(item.get("doi", "")).lower()
    doi = doi if _DOI.fullmatch(doi) else None
    published = item.get("firstPublicationDate")
    date_source = "firstPublicationDate"
    valid_date = False
    if isinstance(published, str) and re.fullmatch(r"[12]\d{3}(?:-\d{2}(?:-\d{2})?)?", published):
        parts = published.split("-")
        valid_date = _date_parts(*parts) == published
    if not valid_date:
        candidate_year = str(item.get("pubYear", ""))
        published = candidate_year if re.fullmatch(r"[12][0-9]{3}", candidate_year) else None
        date_source = "pubYear" if published else None
    pub_year = str(item.get("pubYear", ""))
    year = int(pub_year) if re.fullmatch(r"[12][0-9]{3}", pub_year) else int(published[:4]) if published else None
    authors = []
    author_list = item.get("authorList", {})
    author_items = author_list.get("author", []) if isinstance(author_list, dict) else []
    for author in author_items if isinstance(author_items, list) else []:
        if isinstance(author, dict):
            name_parts = [part for part in (author.get("firstName"), author.get("lastName")) if isinstance(part, str)]
            name = _plain(author.get("fullName") or author.get("collectiveName")
                          or " ".join(name_parts))
            if name:
                authors.append(name)
    is_oa = True if item.get("isOpenAccess") == "Y" else False if item.get("isOpenAccess") == "N" else None
    fulltext = []
    if pmcid and is_oa is True and item.get("inEPMC") == "Y":
        candidate = {"url": f"{EPMC_BASE}{pmcid}/fullTextXML", "format": "jats_xml",
                     "source": "europepmc", "access": "open"}
        if isinstance(item.get("license"), str) and item["license"].strip():
            candidate["license"] = item["license"].strip()
        fulltext.append(candidate)
    ids = {"europepmc": f"{source}:{identifier}"}
    ids.update({key: value for key, value in (("pmid", pmid), ("pmcid", pmcid), ("doi", doi)) if value})
    journal_info = item.get("journalInfo") if isinstance(item.get("journalInfo"), dict) else {}
    journal = journal_info.get("journal") if isinstance(journal_info.get("journal"), dict) else {}
    publisher = _plain(item.get("publisher") or journal.get("publisher")) or None
    cited = item.get("citedByCount")
    cited_by = cited if type(cited) is int and 0 <= cited < 10**9 else None
    journal_title = _plain(journal.get("title")) or None
    record = {
        "id": f"pmid:{pmid}" if pmid else f"pmcid:{pmcid}" if pmcid else f"europepmc:{source}:{identifier}",
        "title": title, "authors": authors, "abstract": _plain(item.get("abstractText")),
        "published_at": published, "year": year, "doi": doi, "identifiers": ids,
        "landing_url": f"https://europepmc.org/article/{source}/{identifier}",
        "fulltext_urls": fulltext, "open_access": is_oa, "source_engine": "europepmc",
        "publisher": publisher, "journal": _plain(journal.get("title")) or None,
        "provenance": {"provider": "europepmc", "metadata_endpoint": EPMC_BASE + "search",
                       "retrieved_at": _now(), "abstract_source": "Europe PMC abstractText",
                       "date_source": date_source, "year_source": "pubYear" if re.fullmatch(r"[12][0-9]{3}", pub_year) else date_source,
                       "publisher_source": "Europe PMC metadata" if publisher else None,
                       "fulltext_discovery": "isOpenAccess=Y and inEPMC=Y" if fulltext else None},
    }
    if cited_by is not None:
        record["cited_by"] = cited_by
    if journal_title:
        record["venue"] = journal_title
    return record


class EuropePMCProvider:
    supported_identifiers = {"doi", "pmid", "pmcid"}

    def __init__(self, fetcher):
        self.fetcher = fetcher

    async def _query(self, query: str, limit: int, *, cursor_mark: str = "*") -> dict:
        if not isinstance(cursor_mark, str) or not 1 <= len(cursor_mark) <= 2048 or any(c.isspace() or ord(c) < 32 for c in cursor_mark):
            raise ValueError("cursor_mark must be a nonempty opaque cursor without whitespace.")
        url = EPMC_BASE + "search?" + urlencode({"query": query, "format": "json", "resultType": "core", "pageSize": limit, "cursorMark": cursor_mark})
        data = _json(await _request(self.fetcher, url, EPMC_BASE, "europepmc", _EPMC_GATE), "europepmc")
        result_list = data.get("resultList")
        if not isinstance(result_list, dict) or not isinstance(result_list.get("result", []), list):
            raise PubMedProviderError("europepmc", "invalid_result_shape")
        results, warnings = [], []
        seen = set()
        for item in result_list.get("result", [])[:limit]:
            record = _epmc_record(item) if isinstance(item, dict) else None
            if record is None:
                warnings.append("Skipped an invalid Europe PMC metadata record.")
            elif record["id"] not in seen:
                seen.add(record["id"])
                results.append(record)
        next_cursor = data.get("nextCursorMark")
        if not isinstance(next_cursor, str) or len(next_cursor) > 2048:
            next_cursor = None
        return _envelope("europepmc", results, warnings, hit_count=data.get("hitCount"),
                         cursor_mark=cursor_mark, next_cursor_mark=next_cursor,
                         has_more=bool(result_list.get("result") and next_cursor and next_cursor != cursor_mark))

    async def search(self, query, limit=10, year_from=None, year_to=None, open_access_only=False, *, cursor_mark="*"):
        query = _validate(query, limit, year_from, year_to, open_access_only)
        terms = [f"({query})"]
        if year_from is not None or year_to is not None:
            terms.append(f"PUB_YEAR:[{year_from or 1500} TO {year_to or 2100}]")
        if open_access_only:
            terms.append("OPEN_ACCESS:Y")
        result = await self._query(" AND ".join(terms), limit, cursor_mark=cursor_mark)
        if open_access_only:
            result["results"] = [record for record in result["results"] if record["open_access"] is True]
        return result

    async def resolve(self, identifier: str):
        parsed = _identifier(identifier)
        if parsed is None:
            return _envelope("europepmc", [], ["Unsupported identifier; use DOI, PMID or PMCID."])
        kind, value = parsed
        escaped = value.replace("\\", "\\\\").replace('"', '\\"')
        query = f'EXT_ID:{value} AND SRC:MED' if kind == "pmid" else f'PMCID:{value}' if kind == "pmcid" else f'DOI:"{escaped}"'
        result = await self._query(query, 10)
        result["results"] = [record for record in result["results"] if record["identifiers"].get(kind, "").lower() == value.lower()]
        return result


def _xml_text(node, path: str) -> str:
    found = node.find(path)
    return " ".join("".join(found.itertext()).split()) if found is not None else ""


def _publication_evidence(item, article, pmid, retrieved_at):
    provenance = {"provider": "pubmed", "record_id": f"pmid:{pmid}",
                  "metadata_endpoint": EUTILS_BASE + "efetch.fcgi", "retrieved_at": retrieved_at}
    claims, relations = [], []
    for node in article.findall("./PublicationTypeList/PublicationType")[:100]:
        value = _xml_text(node, ".")
        if claim := _PUBLICATION_TYPE_CLAIMS.get(value.casefold()):
            evidence = provenance | {
                "field": "MedlineCitation/Article/PublicationTypeList/PublicationType", "value": value,
            } | claim
            mesh_ui = node.get("UI", "")
            if re.fullmatch(r"D[0-9]{6,9}", mesh_ui):
                evidence["mesh_ui"] = mesh_ui
            claims.append(evidence)

    for node in item.findall("./MedlineCitation/CommentsCorrectionsList/CommentsCorrections")[:100]:
        ref_type = node.get("RefType")
        cited_pmid = _xml_text(node, "./PMID")
        citation = _xml_text(node, "./RefSource")[:2000]
        if ref_type not in _COMMENTS_CORRECTIONS_TYPES or cited_pmid == pmid:
            continue
        target = {"pmid": cited_pmid} if _PMID.fullmatch(cited_pmid) else {}
        if not target and not citation:
            continue
        evidence = provenance | {
            "field": "MedlineCitation/CommentsCorrectionsList/CommentsCorrections/@RefType",
            "type": ref_type, "source_identifiers": {"pmid": pmid}, "target_identifiers": target,
        }
        if citation:
            evidence["target_citation"] = citation
        note = _xml_text(node, "./Note")[:2000]
        if note:
            evidence["note"] = note
        relations.append(evidence)
        # In links originate at the affected article. Of links originate
        # at the notice and do not assert that the notice itself was retracted.
        if ref_type == "RetractionIn":
            claims.append(evidence | {"value": ref_type, "is_retracted": True})

    record_fields = {}
    if claims:
        record_fields["publication_status_claims"] = claims
    if relations:
        record_fields["publication_update_relations"] = relations
    return record_fields


def _pubmed_records(content: bytes) -> tuple[list[dict], list[str]]:
    try:
        # PubMed legitimately declares an external DTD. DefusedXML does not
        # load it; all entity declarations and external entity references fail.
        root = ElementTree.fromstring(content, forbid_entities=True, forbid_external=True)
    except Exception:
        raise PubMedProviderError("pubmed", "invalid_or_unsafe_xml") from None
    if root.tag != "PubmedArticleSet":
        raise PubMedProviderError("pubmed", "invalid_xml_response")
    results, warnings = [], []
    for item in root:
        if item.tag != "PubmedArticle":
            warnings.append("Skipped a non-journal PubMed record; book parsing is not implemented.")
            continue
        pmid = _xml_text(item, "./MedlineCitation/PMID")
        article = item.find("./MedlineCitation/Article")
        if not _PMID.fullmatch(pmid) or article is None:
            warnings.append("Skipped an invalid PubMed record.")
            continue
        title = _xml_text(article, "./ArticleTitle")
        if not title:
            warnings.append("Skipped a PubMed record without a title.")
            continue
        ids = {"pmid": pmid}
        for node in item.findall("./PubmedData/ArticleIdList/ArticleId"):
            value = (node.text or "").strip()
            kind = node.attrib.get("IdType", "")
            if kind == "doi" and _DOI.fullmatch(value):
                ids["doi"] = value.lower()
            elif kind == "pmc" and _PMCID.fullmatch(value.upper()):
                ids["pmcid"] = value.upper()
        if "doi" not in ids:
            for node in article.findall("./ELocationID"):
                value = (node.text or "").strip()
                if node.attrib.get("EIdType") == "doi" and node.attrib.get("ValidYN", "Y") == "Y" and _DOI.fullmatch(value):
                    ids["doi"] = value.lower()
                    break
        authors = []
        for author in article.findall("./AuthorList/Author"):
            name = _xml_text(author, "./CollectiveName")
            if not name:
                name = " ".join(filter(None, [_xml_text(author, "./ForeName") or _xml_text(author, "./Initials"),
                                               _xml_text(author, "./LastName"), _xml_text(author, "./Suffix")]))
            if name:
                authors.append(name)
        abstracts = []
        for node in article.findall("./Abstract/AbstractText"):
            text = " ".join("".join(node.itertext()).split())
            label = node.attrib.get("Label")
            if text:
                abstracts.append((f"{label}: " if label else "") + text)
        date_node = article.find("./Journal/JournalIssue/PubDate")
        date_source = "JournalIssue/PubDate"
        if date_node is None:
            date_node = article.find("./ArticleDate")
            date_source = "ArticleDate"
        published = None
        if date_node is not None:
            published = _date_parts(_xml_text(date_node, "./Year"), _xml_text(date_node, "./Month"), _xml_text(date_node, "./Day"))
            if published is None:
                medline = _xml_text(date_node, "./MedlineDate")
                found = re.search(r"\b([12][0-9]{3})\b", medline)
                published = found[1] if found else None
        retrieved_at = _now()
        results.append({
            "id": f"pmid:{pmid}", "title": title, "authors": authors,
            "abstract": "\n\n".join(abstracts), "published_at": published,
            "year": int(published[:4]) if published else None,
            "doi": ids.get("doi"), "identifiers": ids,
            "landing_url": f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/",
            "fulltext_urls": [], "open_access": None, "source_engine": "pubmed",
            "provenance": {"provider": "pubmed", "metadata_endpoint": EUTILS_BASE + "efetch.fcgi",
                           "retrieved_at": retrieved_at, "abstract_source": "PubMed Article/Abstract",
                           "date_source": date_source if published else None,
                           "fulltext_discovery": None},
        } | _publication_evidence(item, article, pmid, retrieved_at))
    return results, warnings


class PubMedProvider:
    supported_identifiers = {"doi", "pmid", "pmcid"}

    def __init__(self, fetcher, api_key: str = "", email: str = ""):
        if api_key:
            raise ValueError("PubMed API keys are unsupported in this keyless client; omit the key.")
        if not isinstance(email, str) or len(email) > 254 or any(ord(c) < 32 for c in email):
            raise ValueError("Invalid contact email configuration.")
        self.fetcher = fetcher
        self.email = email.strip()
        self.europepmc = EuropePMCProvider(fetcher)

    async def _api(self, utility: str, params: dict) -> bytes:
        if utility not in {"esearch.fcgi", "efetch.fcgi"}:
            raise ValueError("Unsupported PubMed API utility.")
        params = dict(params, tool="LocalResearchCrawler")
        if self.email:
            params["email"] = self.email
        url = EUTILS_BASE + utility + "?" + urlencode(params)
        return await _request(self.fetcher, url, EUTILS_BASE, "pubmed", _NCBI_GATE)

    async def _records(self, ids: list[str]) -> dict:
        if not ids:
            return _envelope("pubmed", [])
        content = await self._api("efetch.fcgi", {"db": "pubmed", "id": ",".join(ids), "retmode": "xml"})
        records, warnings = _pubmed_records(content)
        wanted = set(ids)
        matching = [record for record in records if record["identifiers"]["pmid"] in wanted]
        if not matching:
            if records:
                warnings.append("PubMed EFetch returned no records matching the requested PMIDs.")
            return _envelope("pubmed", [], warnings)
        records = matching
        try:
            oa_query = "(" + " OR ".join(f"EXT_ID:{value}" for value in ids) + ") AND SRC:MED"
            availability = await self.europepmc._query(oa_query, len(ids))
            by_id = {record["identifiers"].get("pmid"): record for record in availability["results"]}
            warnings.extend(availability["warnings"])
            for record in records:
                if match := by_id.get(record["identifiers"]["pmid"]):
                    shared = {"doi", "pmcid"} & record["identifiers"].keys() & match["identifiers"].keys()
                    if any(record["identifiers"][key].lower() != match["identifiers"][key].lower() for key in shared):
                        warnings.append("PubMed and Europe PMC identifiers conflict; open-access enrichment was withheld.")
                        continue
                    record["fulltext_urls"] = match["fulltext_urls"]
                    record["open_access"] = match["open_access"]
                    record["identifiers"].update({k: v for k, v in match["identifiers"].items() if k not in record["identifiers"]})
                    record["doi"] = record["doi"] or record["identifiers"].get("doi")
                    record["provenance"]["fulltext_discovery"] = match["provenance"]
        except PubMedProviderError as exc:
            warnings.append(f"Open-access availability could not be verified ({exc.provider}: {exc.code}).")
            return _envelope("pubmed", records, warnings, errors=[exc.as_dict()])
        return _envelope("pubmed", records, warnings)

    async def search(self, query, limit=10, year_from=None, year_to=None, open_access_only=False):
        query = _validate(query, limit, year_from, year_to, open_access_only)
        term = f"({query})"
        if open_access_only:
            # PMC membership narrows candidates but is NOT proof of OA. The
            # Europe PMC metadata check below makes the final OA decision.
            term += ' AND "pubmed pmc"[sb]'
        params = {"db": "pubmed", "term": term, "retmode": "json", "retmax": min(100, limit * 3) if open_access_only else limit}
        if year_from is not None or year_to is not None:
            params.update(datetype="pdat", mindate=str(year_from or 1500), maxdate=str(year_to or 2100))
        data = _json(await self._api("esearch.fcgi", params), "pubmed")
        result = data.get("esearchresult")
        if not isinstance(result, dict) or not isinstance(result.get("idlist"), list):
            raise PubMedProviderError("pubmed", "invalid_result_shape")
        if result.get("ERROR"):
            raise PubMedProviderError("pubmed", "upstream_error")
        diagnostics = _pubmed_query_diagnostics(query, result)
        if diagnostics["followup_skipped"]:
            # EFetch and OA enrichment would otherwise turn a broad date/transfer
            # search into apparently ordinary candidates for cross-source fusion.
            return _envelope(
                "pubmed", [],
                ["PubMed dropped requested topic terms; candidates were withheld. "
                 "Try a separate English query or explicit PubMed terms."],
                hit_count=result.get("count"),
                hit_count_scope="PubMed translated query; candidates withheld",
                query_diagnostics=diagnostics,
            )
        ids = list(dict.fromkeys(str(value) for value in result["idlist"] if _PMID.fullmatch(str(value))))[:100]
        envelope = await self._records(ids)
        if open_access_only:
            envelope["results"] = [record for record in envelope["results"] if record["open_access"] is True]
        envelope["results"] = envelope["results"][:limit]
        if result.get("warninglist") or result.get("errorlist"):
            envelope["warnings"].append("PubMed reported query warnings; some terms may not have matched.")
        envelope["hit_count"] = result.get("count")
        envelope["query_diagnostics"] = diagnostics
        if open_access_only:
            envelope["hit_count_scope"] = "PubMed candidates before open-access verification"
        return envelope

    async def resolve(self, identifier: str):
        parsed = _identifier(identifier)
        if parsed is None:
            return _envelope("pubmed", [], ["Unsupported identifier; use DOI, PMID or PMCID."])
        kind, value = parsed
        if kind == "pmid":
            return await self._records([value])
        if kind == "pmcid":
            mapped = await self.europepmc.resolve(f"pmcid:{value}")
            ids = [record["identifiers"]["pmid"] for record in mapped["results"] if record["identifiers"].get("pmid")]
            return await self._records(list(dict.fromkeys(ids)))
        # Restrict resolution to the exact DOI identifier after searching.
        escaped = value.replace("\\", "\\\\").replace('"', '\\"')
        envelope = await self.search(f'"{escaped}"[doi]', limit=10)
        envelope["results"] = [record for record in envelope["results"] if record.get("doi") == value]
        return envelope
