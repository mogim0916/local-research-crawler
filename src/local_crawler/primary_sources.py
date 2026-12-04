"""Primary sources and classic texts (v0.4 W4-2): Wikisource and Internet Archive.

Kept apart from ``search_literature``: these are editions, transcriptions and scans of a text,
not scholarship about it. Every record says where to read it (``read_url``, ``read_with``) or
why it cannot be read (``unavailable``). ``rights`` and ``license_url`` are passed through as
the source gives them; nothing here decides whether a text may be reused.

Policy checks (2026-12-04)
--------------------------
Wikisource (Wikimedia)
  * https://wikitech.wikimedia.org/wiki/Robot_policy. Its "API rules" set limits for the Action
    API (``/w/api.php``): unauthenticated clients make one request at a time, fewer than 5 per
    second, honour HTTP 429 and Retry-After, and "Avoid using the action API for HTML content of
    pages. Use the website". Website reads use ``/wiki/Title`` URLs without query parameters.
  * Every Wikisource robots.txt disallows ``/w/`` and ``/api/`` to ``User-agent: *`` (allowing
    only ``api.php?action=mobileview``). As with OSF in ``fulltext_sources``, the operator's own
    published API rules are what authorise programmatic API use. So only the search call
    (``action=query&list=search``) goes to ``https://<edition>/w/api.php``, with
    ``respect_robots=False`` bound to that exact prefix. Texts are read through ``/wiki/<Title>``
    by ``scrape_url`` with robots respected, never through ``action=parse``.
  * https://www.mediawiki.org/wiki/Wikimedia_APIs/Rate_limits (new in 2026). A User-Agent with
    contact information gets 200 requests per minute; unidentified clients get 10. The optional
    ``CRAWLER_CONTACT`` adds the operator's contact to the User-Agent for Wikimedia and
    archive.org hosts only (``network.CONTACT_HOST_SUFFIXES``); it is empty by default. From a
    shared cloud address the first search already answered 429 without a contact. A 429 starts a
    cooldown of 60 s, doubling up to 15 min. SafeFetcher asks for ``identity`` encoding to bound
    decompression, although the robot policy prefers gzip; one search is one small request.
  * The search API returns no rights or dates. Each page shows its own licence notice.

Internet Archive
  * https://archive.org/robots.txt disallows only ``/control/`` and ``/report/`` to
    ``User-agent: *``. The download data nodes (``dn*.ca.archive.org``) answered robots.txt 404,
    so every request here respects robots.txt.
  * https://archive.org/help/aboutsearch.htm calls ``advancedsearch.php`` "the traditional method
    for API access for search". https://archive.org/developers/bots.html asks automated clients
    to send a descriptive User-Agent (tool and version), honour 429/Retry-After and cache.
  * Items marked ``access-restricted-item``, or in the lending collections, are lent through
    archive.org. They are reported ``unavailable: "lending_only"`` and never downloaded.
  * Community uploads (``opensource`` collections) are not reviewed by the Archive; records say
    ``community_upload: true`` and keep the uploader's ``rights`` text as given.
  * With Han, kana or Hangul characters the general search is flooded by magazine scans whose
    metadata contains the characters (live: "狂人日記" matched 9,214 items). Such queries
    search the title and creator fields instead (2 items).

Not added
  * Project Gutenberg. www.gutenberg.org answered 503 "Temporarily Down for Maintenance" for
    its robots.txt, robot-access policy and offline-catalog pages on 2026-12-04, so its policy
    could not be confirmed. Recheck before adding a catalog-based source.
  * ctext.org. Its pages say automated downloading is prohibited, and its API needs an
    institutional subscription.
"""

from __future__ import annotations

import asyncio
import html
import json
import re
import time
from collections import OrderedDict
from urllib.parse import quote, urlencode

SOURCES = ("wikisource", "internet_archive")
MAX_LIMIT = 30
MAX_QUERY = 300
# Wikisource language editions (subdomains). "mul" is the multilingual wikisource.org.
WIKISOURCE_EDITIONS = frozenset({
    "ar", "az", "be", "bg", "bn", "br", "bs", "ca", "cs", "cy", "da", "de", "el", "en", "eo", "es",
    "et", "eu", "fa", "fi", "fo", "fr", "gl", "gu", "he", "hi", "hr", "hu", "hy", "id", "is", "it",
    "ja", "jv", "kn", "ko", "la", "li", "lt", "mk", "ml", "mr", "nl", "no", "pa", "pl", "pt", "ro",
    "ru", "sa", "sah", "sk", "sl", "sr", "sv", "ta", "te", "th", "tr", "uk", "vec", "vi", "yi", "zh",
    "mul",
})
_HANGUL = re.compile(r"[ᄀ-ᇿ㄰-㆏가-힯]")
_KANA = re.compile(r"[぀-ヿ]")
_HAN = re.compile(r"[㐀-䶿一-鿿豈-﫿]")
_LUCENE_SPECIAL = re.compile(r'[+\-&|!(){}\[\]^"~*?:\\/]')
_TAG = re.compile(r"<[^>]{0,200}>")
_IA_SEARCH = "https://archive.org/advancedsearch.php"
_IA_METADATA = "https://archive.org/metadata/"
_IA_FIELDS = ("identifier", "title", "creator", "date", "year", "language", "licenseurl", "rights",
              "collection", "format", "access-restricted-item")
_IA_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}")
_IA_DETAILS = re.compile(r"^https?://(?:www\.)?archive\.org/details/([A-Za-z0-9][A-Za-z0-9._-]{0,99})/?$")
_LENDING_COLLECTIONS = frozenset({"inlibrary", "printdisabled", "lendinglibrary"})
_TEXT_FORMATS = ("Text", "Text PDF", "EPUB", "DjVuTXT", "Additional Text PDF")
_MAX_JSON = 8 * 1024 * 1024
_COOLDOWN_429 = 60.0
_COOLDOWN_429_MAX = 900.0
_COOLDOWN_FAILURE = 60.0
_TARGET_TTL = 3600.0


def guess_language(query: str) -> str:
    """Wikisource edition from the query's script: Hangul ko, kana ja, Han zh, otherwise en."""
    if _HANGUL.search(query):
        return "ko"
    if _KANA.search(query):
        return "ja"
    if _HAN.search(query):
        return "zh"
    return "en"


def _east_asian(text: str) -> bool:
    return bool(_HANGUL.search(text) or _KANA.search(text) or _HAN.search(text))


def wikisource_host(edition: str) -> str:
    return "wikisource.org" if edition == "mul" else f"{edition}.wikisource.org"


def wikisource_page_url(edition: str, title: str) -> str:
    return f"https://{wikisource_host(edition)}/wiki/" + quote(title.replace(" ", "_"), safe="/:(),'!_-.~")


def internet_archive_item(url: str) -> str | None:
    """The identifier of an ``archive.org/details/<id>`` URL, else None."""
    match = _IA_DETAILS.match(url.strip()) if isinstance(url, str) else None
    return match.group(1) if match else None


def ia_query(query: str, year_from: int | None, year_to: int | None) -> str:
    """An advancedsearch query for texts. Lucene syntax in the user's text is neutralised."""
    phrases = [" ".join(_LUCENE_SPECIAL.sub(" ", p).split()) for p in re.findall(r'"([^"]+)"', query)]
    rest = re.sub(r'"[^"]*"', " ", query)
    words = [w for w in _LUCENE_SPECIAL.sub(" ", rest).split() if w.upper() not in {"AND", "OR", "NOT", "TO"}]
    terms = [f'"{p}"' for p in phrases if p] + words
    if not terms:
        raise ValueError("query needs at least one word.")
    if _east_asian(query):
        quoted = [t if t.startswith('"') else f'"{t}"' for t in terms]
        body = " AND ".join(f"(title:({t}) OR creator:({t}))" for t in quoted)
    else:
        body = " ".join(terms)
    q = f"({body}) AND mediatype:(texts)"
    if year_from is not None or year_to is not None:
        q += f" AND year:[{year_from if year_from is not None else '*'} TO {year_to if year_to is not None else '*'}]"
    return q


def _plain(snippet) -> str:
    return " ".join(html.unescape(_TAG.sub("", snippet)).split()) if isinstance(snippet, str) else ""


def _strings(value, limit: int = 8) -> list[str]:
    values = value if isinstance(value, list) else [value]
    return [" ".join(str(v).split())[:300] for v in values if isinstance(v, (str, int)) and str(v).strip()][:limit]


def _restricted(metadata: dict) -> bool:
    flag = metadata.get("access-restricted-item")
    if isinstance(flag, list):
        flag = flag[0] if flag else ""
    collections = {c.lower() for c in _strings(metadata.get("collection"), 50)}
    return str(flag).strip().lower() == "true" or bool(collections & _LENDING_COLLECTIONS)


def wikisource_record(item: dict, edition: str, rank: int) -> dict | None:
    title = item.get("title")
    if not isinstance(title, str) or not title.strip():
        return None
    record = {"kind": "primary_source", "source": "wikisource", "rank": rank, "title": title,
              "creator": None, "date": None, "language": edition, "rights": None,
              "snippet": _plain(item.get("snippet"))[:500] or None,
              "read_url": wikisource_page_url(edition, title), "read_with": "scrape_url"}
    if isinstance(item.get("wordcount"), int):
        record["words"] = item["wordcount"]
    if isinstance(item.get("timestamp"), str):
        record["last_edited"] = item["timestamp"]
    return record


def internet_archive_record(doc: dict, rank: int) -> dict | None:
    identifier = doc.get("identifier")
    if not isinstance(identifier, str) or not _IA_ID.fullmatch(identifier):
        return None
    collections = _strings(doc.get("collection"), 50)
    formats = _strings(doc.get("format"), 60)
    date = doc.get("date")
    date = str(date)[:10] if isinstance(date, str) and date.strip() else None
    if date is None and isinstance(doc.get("year"), (int, str)) and str(doc["year"]).strip():
        date = str(doc["year"])[:4]
    rights = doc.get("rights")
    record = {"kind": "primary_source", "source": "internet_archive", "rank": rank, "id": identifier,
              "title": (_strings(doc.get("title"), 1) or [identifier])[0],
              "creator": "; ".join(_strings(doc.get("creator"))) or None, "date": date,
              "language": _strings(doc.get("language")) or None,
              "rights": (rights if isinstance(rights, str) else _strings(rights) or None),
              "license_url": (_strings(doc.get("licenseurl"), 1) or [None])[0],
              "collections": collections[:8], "item_url": f"https://archive.org/details/{identifier}",
              "read_url": None, "read_with": None}
    if any(c.lower().startswith("opensource") for c in collections):
        record["community_upload"] = True
    text_formats = [f for f in _TEXT_FORMATS if f in formats]
    if _restricted(doc):
        record["unavailable"] = "lending_only"
    elif not text_formats:
        record["unavailable"] = "no_text_file"
    else:
        record.update(read_url=record["item_url"], read_with="scrape_url", text_formats=text_formats)
        if text_formats == ["DjVuTXT"] or set(text_formats) <= {"DjVuTXT", "Additional Text PDF"}:
            record["text_note"] = "Text derived by the Archive, usually uncorrected OCR."
    return record


def choose_archive_file(files: list, *, prefer_pdf: bool = False) -> dict | None:
    """The best readable file of an item: the uploader's own text first, then derived OCR text."""
    order = {("Text", True): 0, ("Text PDF", True): 1, ("EPUB", True): 2, ("DjVuTXT", False): 3,
             ("Text PDF", False): 4, ("Additional Text PDF", False): 5, ("EPUB", False): 6}
    best = None
    for item in files if isinstance(files, list) else []:
        if not isinstance(item, dict):
            continue
        name, fmt = item.get("name"), item.get("format")
        if not isinstance(name, str) or not isinstance(fmt, str) or str(item.get("private", "")).lower() == "true":
            continue
        if (not name or len(name) > 400 or name.startswith("/") or any(ord(c) < 32 for c in name)
                or any(part in {"", ".", ".."} for part in name.split("/"))):
            continue
        if fmt == "Text" and not name.lower().endswith(".txt"):
            continue
        rank = order.get((fmt, item.get("source") == "original"))
        if rank is None:
            continue
        if prefer_pdf and fmt.endswith("PDF"):
            rank -= 10
        if best is None or rank < best[0]:
            best = (rank, item)
    if best is None:
        return None
    item = best[1]
    return {"name": item["name"], "format": item["format"], "derived": item.get("source") != "original"}


class PrimarySources:
    """search_primary_sources and the Internet Archive read route for scrape_url."""

    def __init__(self, fetcher, settings, *, clock=time.monotonic):
        self.fetcher, self.settings, self._clock = fetcher, settings, clock
        self._cooling: dict[str, float] = {}
        self._strikes: dict[str, int] = {}
        self._targets: OrderedDict[str, tuple[float, dict]] = OrderedDict()

    @property
    def _timeout(self) -> float:
        return float(getattr(self.settings, "provider_timeout_seconds", 20) or 20)

    async def search(self, query: str, sources: list[str] | None = None, language: str | None = None,
                     year_from: int | None = None, year_to: int | None = None, limit: int = 10) -> dict:
        if not isinstance(query, str) or not 1 <= len(query.strip()) <= MAX_QUERY:
            raise ValueError(f"query must be 1 to {MAX_QUERY} characters.")
        query = " ".join(query.split())
        if sources is None:
            chosen = list(SOURCES)
        elif not isinstance(sources, list) or not sources or any(s not in SOURCES for s in sources):
            raise ValueError("sources must name wikisource and/or internet_archive.")
        else:
            chosen = [s for s in SOURCES if s in sources]
        if type(limit) is not int or not 1 <= limit <= MAX_LIMIT:
            raise ValueError(f"limit must be 1 to {MAX_LIMIT}.")
        for name, year in (("year_from", year_from), ("year_to", year_to)):
            if year is not None and (type(year) is not int or not 1000 <= year <= 2100):
                raise ValueError(f"{name} must be a year from 1000 to 2100.")
        if year_from is not None and year_to is not None and year_from > year_to:
            raise ValueError("year_from must not be after year_to.")
        notes = []
        if language is None:
            edition = guess_language(query)
            if "wikisource" in chosen:
                notes.append(f"Wikisource edition '{edition}' was chosen from the query's script; "
                             "pass language to search another edition.")
        else:
            edition = str(language).strip().lower()
            if edition not in WIKISOURCE_EDITIONS:
                raise ValueError("language must be a Wikisource edition code such as zh, en, ko, ja, de, fr or mul.")
        if (year_from is not None or year_to is not None) and "wikisource" in chosen:
            notes.append("Year filters apply to Internet Archive only; Wikisource search has no dates.")
        if _HAN.search(query):
            notes.append("Chinese titles may differ in simplified and traditional characters; "
                         "search both forms if results are few.")
        tasks = {}
        if "wikisource" in chosen:
            tasks["wikisource"] = self._wikisource(query, edition, limit)
        if "internet_archive" in chosen:
            tasks["internet_archive"] = self._internet_archive(query, year_from, year_to, limit)
        outcomes = await asyncio.gather(*tasks.values())
        results, status = [], {}
        for name, (records, state) in zip(tasks, outcomes):
            results.extend(records)
            status[name] = state
        if any(r.get("unavailable") == "lending_only" for r in results):
            notes.append("lending_only items are lent through archive.org and are not downloaded here.")
        if any(r.get("community_upload") for r in results):
            notes.append("community_upload items were uploaded by users and not reviewed by the Archive; "
                         "rights are shown as the uploader gave them.")
        if any(r.get("source") == "internet_archive" and r.get("read_url") for r in results):
            notes.append("Internet Archive text is often uncorrected OCR; check quotations against the scan.")
        warnings = [f"{name}: {state['status']}" for name, state in status.items()
                    if state["status"] not in {"ok", "no_results"}]
        return {"query": query, "sources": chosen, "language": edition if "wikisource" in chosen else None,
                "language_guessed": language is None and "wikisource" in chosen,
                "results": results, "source_status": status, "notes": notes, "warnings": warnings}

    # ------------------------------------------------------------------ network

    def _cooldown_left(self, key: str) -> float:
        return self._cooling.get(key, 0.0) - self._clock()

    async def _json(self, key: str, url: str, *, api_scope: str | None = None):
        """(payload, status dict). Never renders exception text."""
        left = self._cooldown_left(key)
        if left > 0:
            return None, {"status": "cooling_down", "retry_after_seconds": max(1, int(left + 0.999))}
        started = self._clock()
        try:
            async with asyncio.timeout(self._timeout):
                if api_scope is not None:
                    response = await self.fetcher.fetch(url, respect_robots=False, scope_prefix=api_scope)
                else:
                    response = await self.fetcher.fetch(url)
        except TimeoutError:
            return None, {"status": "timeout"}
        except Exception as exc:  # noqa: BLE001 - reduced to a fixed code below
            code = getattr(exc, "status_code", None)
            if code == 429:
                strikes = self._strikes.get(key, 0)
                pause = min(_COOLDOWN_429 * 2 ** strikes, _COOLDOWN_429_MAX)
                self._strikes[key] = strikes + 1
                self._cooling[key] = self._clock() + pause
                return None, {"status": "rate_limited", "status_code": 429, "retry_after_seconds": int(pause)}
            if isinstance(code, int) and code >= 500:
                self._cooling[key] = self._clock() + _COOLDOWN_FAILURE
                return None, {"status": "upstream_unavailable", "status_code": code}
            if isinstance(code, int):
                return None, {"status": "request_rejected", "status_code": code}
            if "robots.txt" in str(exc):
                return None, {"status": "robots_disallowed"}
            return None, {"status": "network_error"}
        self._strikes.pop(key, None)
        elapsed = int((self._clock() - started) * 1000)
        content = getattr(response, "content", b"")
        if not isinstance(content, bytes) or len(content) > _MAX_JSON:
            return None, {"status": "invalid_response", "elapsed_ms": elapsed}
        try:
            return json.loads(content), {"status": "ok", "elapsed_ms": elapsed}
        except (ValueError, UnicodeError, RecursionError):
            return None, {"status": "invalid_response", "elapsed_ms": elapsed}

    async def _wikisource(self, query: str, edition: str, limit: int):
        api = f"https://{wikisource_host(edition)}/w/api.php"
        # CirrusSearch regex (insource:/.../) is expensive; the robot policy asks to avoid such calls.
        text = re.sub(r"(?i)\binsource:", " ", query)
        params = {"action": "query", "list": "search", "srsearch": text, "srnamespace": "0",
                  "srlimit": str(limit), "srprop": "snippet|wordcount|timestamp", "format": "json",
                  "formatversion": "2", "utf8": "1"}
        payload, state = await self._json("wikimedia", api + "?" + urlencode(params, quote_via=quote),
                                          api_scope=api)
        state = {"edition": edition, **state}
        if payload is None:
            return [], state
        hits = (payload.get("query") or {}).get("search") if isinstance(payload, dict) else None
        if not isinstance(hits, list):
            return [], {**state, "status": "invalid_response"}
        records = [r for r in (wikisource_record(h, edition, i) for i, h in enumerate(hits[:limit], 1)
                               if isinstance(h, dict)) if r]
        total = ((payload.get("query") or {}).get("searchinfo") or {}).get("totalhits")
        state.update(count=len(records), status="ok" if records else "no_results")
        if isinstance(total, int):
            state["total"] = total
        return records, state

    async def _internet_archive(self, query: str, year_from, year_to, limit: int):
        q = ia_query(query, year_from, year_to)
        params = [("q", q), *[("fl[]", f) for f in _IA_FIELDS], ("rows", str(limit)), ("page", "1"),
                  ("output", "json")]
        payload, state = await self._json("internet_archive", _IA_SEARCH + "?" + urlencode(params, quote_via=quote))
        if payload is None:
            return [], state
        response = payload.get("response") if isinstance(payload, dict) else None
        docs = response.get("docs") if isinstance(response, dict) else None
        if not isinstance(docs, list):
            return [], {**state, "status": "invalid_response"}
        records = [r for r in (internet_archive_record(d, i) for i, d in enumerate(docs[:limit], 1)
                               if isinstance(d, dict)) if r]
        state.update(count=len(records), status="ok" if records else "no_results")
        if isinstance(response.get("numFound"), int):
            state["total"] = response["numFound"]
        if _east_asian(query):
            state["fields"] = "title, creator"
        return records, state

    async def archive_read_target(self, identifier: str, *, prefer_pdf: bool = False) -> dict:
        """The download URL of an item's best readable file (one metadata request, cached 1 h)."""
        if not _IA_ID.fullmatch(identifier or ""):
            raise ValueError("Invalid Internet Archive identifier.")
        key = f"{identifier}|{prefer_pdf}"
        cached = self._targets.get(key)
        if cached and cached[0] > self._clock():
            self._targets.move_to_end(key)
            return cached[1]
        payload, state = await self._json("internet_archive", _IA_METADATA + identifier)
        if payload is None:
            detail = state["status"] + (f", retry after {state['retry_after_seconds']} s"
                                        if "retry_after_seconds" in state else "")
            raise ValueError(f"Internet Archive metadata unavailable ({detail}).")
        if not isinstance(payload, dict) or not isinstance(payload.get("metadata"), dict):
            raise ValueError("This Internet Archive item was not found.")
        if payload.get("is_dark"):
            raise ValueError("This Internet Archive item is not publicly available.")
        metadata = payload["metadata"]
        if _restricted(metadata):
            raise ValueError("This Internet Archive item is lending-only (borrowed on archive.org); "
                             "its text is not openly downloadable.")
        chosen = choose_archive_file(payload.get("files"), prefer_pdf=prefer_pdf)
        if chosen is None:
            raise ValueError("This Internet Archive item has no openly readable text, PDF or EPUB file.")
        target = {**chosen, "item_url": f"https://archive.org/details/{identifier}",
                  "title": (_strings(metadata.get("title"), 1) or [identifier])[0],
                  "url": f"https://archive.org/download/{identifier}/" + quote(chosen["name"], safe="/")}
        rights = metadata.get("rights")
        if rights:
            target["rights"] = rights if isinstance(rights, str) else _strings(rights)
        if metadata.get("licenseurl"):
            target["license_url"] = (_strings(metadata.get("licenseurl"), 1) or [None])[0]
        self._targets[key] = (self._clock() + _TARGET_TTL, target)
        while len(self._targets) > 64:
            self._targets.popitem(last=False)
        return target
