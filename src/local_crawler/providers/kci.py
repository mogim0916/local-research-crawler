"""Bounded Korean-article metadata search through the official KCI Open API.

KCI (Korea Citation Index) is run by the National Research Foundation of Korea
(NRF, 한국연구재단). Official documentation checked 2026-12-03:
https://open.kci.go.kr/  (KCI 데이터 제공 > OPEN API; spec pages
https://www.kci.go.kr/kciportal/po/openapi/openDataView.kci?datasetBean.dtstSeqNo=1
for 논문 기본 정보 (apiCode=articleSearch) and ...dtstSeqNo=21 for 논문 상세 정보
(apiCode=articleDetail)), the key request page
https://www.kci.go.kr/kciportal/po/openapi/openApiKeyRequest.kci?datasetBean.dtstTyCd=02,
and OAI-PMH https://www.kci.go.kr/kciportal/po/openapi/openDataOaiPmhView.kci.
The 공공데이터포털 listing for 논문정보 (https://www.data.go.kr/biz/dcat/metadata/3049042.do)
only points back to this same KCI portal API, so one service and one key are used.

Endpoint: GET https://open.kci.go.kr/po/openapi/openApiSearch.kci with ``key``
(free, from the KCI portal), ``apiCode``, and for articleSearch any of title,
author, journal, doi, institution, affiliation, keyword, abstract, dateFrom /
dateTo (YYYYMM), page, displayCount (max 100). Responses are XML
(MetaData/outputData/{result/total,record*}); validation and key errors come
back as HTTP 200 with ``result/resultMsg`` text, e.g. "등록되지 않은 key 입니다."
Searching accepts title OR keyword OR other conditions alone (title is not
mandatory despite the spec table). This provider searches ``title`` first and,
only when that returns no record, ``keyword`` (at most two requests per search;
KCI's abstract parameter is spelled ``abstract`` in the table but ``abs`` in its
own test form, so it is not used).
OAI-PMH (https://open.kci.go.kr/oai/request, no key) harvests metadata but has no
keyword search, so it is not used for queries.

Rate limits: none published for this API; requests are spaced one second apart,
and a failure pauses further calls for a cooldown. Terms (KCI data page):
저작자표시-출처표시 (attribution required) and 영리목적 사용불가 (no commercial use).
KCI's WAF answers HTTP 400 / an EUC-KR block page to generic client strings
(for example curl's); the product's own declared User-Agent is accepted.

The key travels only as the documented ``key`` URL parameter (the API offers no
header), so URLs are never rendered: provenance stores a key-free URL, and
errors expose only a sanitized code and HTTP status. Without a key the provider
returns ``status: "unconfigured"`` and makes no request.
"""

from __future__ import annotations

import asyncio
import re
import time
from datetime import UTC, datetime
from typing import Any
from urllib.parse import quote, unquote, urlencode, urlsplit

from defusedxml import ElementTree

SOURCE = "kci"
KCI_API_URL = "https://open.kci.go.kr/po/openapi/openApiSearch.kci"
KCI_KEY_URL = "https://open.kci.go.kr/ (OPEN API > OPEN API 키신청)"
KCI_ARTICLE_URL = "https://www.kci.go.kr/kciportal/ci/sereArticleSearch/ciSereArtiView.kci?sereArticleSearchBean.artiId="
UNCONFIGURED_HINT = (
    "KCI is not configured: set KCI_API_KEY (free key from the KCI Open API portal, "
    f"{KCI_KEY_URL}). No request was made."
)
ATTRIBUTION = ("Metadata from the Korea Citation Index (KCI), National Research Foundation of "
               "Korea; attribution required, no commercial use.")
_MAX_BYTES = 10 * 1024 * 1024
_MAX_AUTHORS = 20
_COOLDOWN_FAILURE = 30.0
_ARTICLE_ID = re.compile(r"ART[0-9]{6,12}")
_DOI = re.compile(r"10\.[0-9]{4,9}/\S+", re.IGNORECASE)
_ASCII_LOWER = str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz")
_DISPLAY_COUNTS = (10, 20, 50, 100)


def _clean(value: Any, limit: int = 2000) -> str | None:
    if not isinstance(value, str):
        return None
    value = " ".join(value.split())[:limit]
    return value or None


def _node_text(node: Any, limit: int = 2000) -> str | None:
    return _clean("".join(node.itertext()), limit) if node is not None else None


def is_article_id(value: str) -> bool:
    return _ARTICLE_ID.fullmatch(value.upper()) is not None


def _doi(value: Any) -> str | None:
    if not isinstance(value, str) or len(value) > 1024:
        return None
    raw = value.strip()
    if raw.lower().startswith("doi:"):
        raw = raw[4:].strip()
    if raw.lower().startswith(("https://", "http://")):
        try:
            parts = urlsplit(raw)
            if (parts.hostname or "").lower() not in {"doi.org", "dx.doi.org", "www.doi.org"}:
                return None
            if (parts.username or parts.password or parts.port is not None or parts.query
                    or parts.fragment or re.search(r"%(?![0-9A-Fa-f]{2})", parts.path)):
                return None
            raw = unquote(parts.path.lstrip("/"))
        except ValueError:
            return None
    if (not _DOI.fullmatch(raw) or any(ord(c) < 32 or ord(c) == 127 for c in raw)
            or any(part in {".", ".."} for part in raw.replace("\\", "/").split("/"))):
        return None
    return raw.translate(_ASCII_LOWER)


def _by_lang(nodes: list, *order: str) -> str | None:
    """First non-empty text by preferred ``lang`` attribute order; else the first node."""
    found = {}
    for node in nodes:
        text = _node_text(node, 30000)
        if text:
            found.setdefault(node.get("lang", ""), text)
    for lang in order:
        if lang in found:
            return found[lang]
    return next(iter(found.values()), None)


def _author_name(node: Any) -> str | None:
    child = node.find("name")
    text = _node_text(child if child is not None else node, 300)
    if not text:
        return None
    if child is None and text.endswith(")") and "(" in text:
        # articleSearch renders "name(affiliation)"; the affiliation is not part of the name.
        text = text[: text.rindex("(")].strip()
    return text or None


def _year_month(info: Any) -> tuple[int | None, str | None]:
    year_text = _node_text(info.find("pub-year") if info is not None else None, 10)
    month_text = _node_text(info.find("pub-mon") if info is not None else None, 10)
    year = int(year_text) if year_text and re.fullmatch(r"[0-9]{4}", year_text) else None
    if year and month_text and re.fullmatch(r"(0?[1-9]|1[0-2])", month_text):
        return year, f"{year:04d}-{int(month_text):02d}"
    return year, (f"{year:04d}" if year else None)


def _record(node: Any, api_url: str, retrieved_at: str) -> dict | None:
    article = node.find("articleInfo")
    if article is None:
        return None
    article_id = (article.get("article-id") or "").strip()
    if not _ARTICLE_ID.fullmatch(article_id):
        return None
    title = _by_lang(article.findall("./title-group/article-title"), "original", "english", "foreign")
    english = _by_lang(article.findall("./title-group/article-title"), "english")
    if not title:
        return None
    journal = node.find("journalInfo")
    authors, truncated = [], False
    nodes = article.findall("./author-group/author")
    for author in nodes[:_MAX_AUTHORS]:
        name = _author_name(author)
        if name:
            authors.append(name)
    truncated = len(nodes) > _MAX_AUTHORS
    abstract = _by_lang(article.findall("./abstract-group/abstract") + article.findall("./abstract"),
                        "original", "english")
    year, published = _year_month(journal)
    doi = _doi(_node_text(article.find("doi"), 1100))
    identifiers = {"kci": article_id}
    if doi:
        identifiers["doi"] = doi
    keywords = [t for t in (_node_text(k, 200) for k in article.findall("./keyword-group/keyword")[:15]) if t]
    cited = article.find("citation-count")
    cited_text = _node_text(cited, 20)
    record = {
        "id": f"{SOURCE}:{article_id}",
        "title": title,
        "work_type": "journal-article",
        "authors": authors,
        "authors_truncated": truncated,
        "abstract": abstract,
        "published_at": published,
        "year": year,
        "doi": doi,
        "identifiers": identifiers,
        "landing_url": KCI_ARTICLE_URL + article_id,
        "fulltext_urls": [],
        "open_access": None,
        "venue": _node_text(journal.find("journal-name") if journal is not None else None, 500),
        "publisher": _node_text(journal.find("publisher-name") if journal is not None else None, 300),
        "source_engine": SOURCE,
        "provenance": [{
            "source_engine": SOURCE,
            "record_id": article_id,
            "api_url": api_url,
            "retrieved_at": retrieved_at,
            "access_basis": "KCI metadata only; orte-open-yn is KCI's public-original flag, not a verified full-text link",
            "license_basis": "KCI terms: attribution required, no commercial use",
        }],
    }
    if english and english != title:
        record["title_english"] = english
    if keywords:
        record["keywords"] = keywords
    if cited_text and cited_text.isdecimal():
        record["citation_count"] = int(cited_text)
        record["citation_count_source"] = "kci"
    open_flag = _node_text(article.find("orte-open-yn"), 5)
    if open_flag in {"Y", "N"}:
        record["kci_original_open"] = open_flag == "Y"
    return record


class KciProvider:
    def __init__(self, fetcher: Any, api_key: str = "", *, min_interval: float = 1.0,
                 clock=time.monotonic, sleep=asyncio.sleep) -> None:
        if (not isinstance(api_key, str) or len(api_key) > 512
                or any(ord(c) < 33 or ord(c) > 126 for c in api_key)):
            raise ValueError("KCI API key must be an ASCII token without whitespace.")
        self.fetcher = fetcher
        self._api_key = api_key
        self._min_interval = float(min_interval)
        self._clock = clock
        self._sleep = sleep
        self._lock = asyncio.Lock()
        self._next_allowed = 0.0
        self._cooling_until = 0.0

    @property
    def auth_mode(self) -> str:
        return "api_key" if self._api_key else "unconfigured"

    def _envelope(self, results=None, warnings=None, status="ok", **extra) -> dict:
        return {"results": results or [], "warnings": warnings or [], "source_engine": SOURCE,
                "status": status, "auth_mode": self.auth_mode, "attribution": ATTRIBUTION, **extra}

    def _unconfigured(self) -> dict:
        return self._envelope(warnings=[UNCONFIGURED_HINT], status="unconfigured",
                              error=UNCONFIGURED_HINT,
                              errors=[{"provider": SOURCE, "code": "unconfigured",
                                       "status_code": None, "retryable": False,
                                       "hint": UNCONFIGURED_HINT}])

    def _error(self, code: str, *, status_code: int | None = None,
               retry_after: int | None = None) -> dict:
        retryable = code in {"rate_limited", "upstream_unavailable", "network_error", "cooling_down"}
        detail = {"provider": SOURCE, "code": code, "status_code": status_code,
                  "retryable": retryable}
        if retry_after is not None:
            detail["retry_after_seconds"] = retry_after
        message = f"KCI request failed: {code}" + (f" (HTTP {status_code})" if status_code else "") + "."
        if code == "invalid_key":
            message = "KCI rejected the configured KCI_API_KEY (unregistered or expired)."
            detail["hint"] = message
        return self._envelope(warnings=[message], status="error", errors=[detail], error=message)

    async def _fetch(self, params: dict[str, str]) -> tuple[Any, dict | None, str]:
        """Return (XML root, error envelope, key-free URL)."""
        public_url = f"{KCI_API_URL}?{urlencode(params)}"
        if (left := self._cooling_until - self._clock()) > 0:
            return None, self._error("cooling_down", retry_after=max(1, int(left + 0.999))), public_url
        url = f"{KCI_API_URL}?{urlencode({'key': self._api_key, **params}, quote_via=quote)}"
        try:
            async with self._lock:
                wait = self._next_allowed - self._clock()
                if wait > 0:
                    await self._sleep(wait)
                try:
                    response = await self.fetcher.fetch(url, respect_robots=False,
                                                        scope_prefix=KCI_API_URL)
                finally:
                    self._next_allowed = self._clock() + self._min_interval
            content = response.content
        except Exception as exc:  # noqa: BLE001 - classified below; text/URL never rendered
            code = getattr(exc, "status_code", None)
            if code == 429:
                self._cooling_until = self._clock() + 60.0
                return None, self._error("rate_limited", status_code=429), public_url
            if isinstance(code, int) and code >= 500:
                self._cooling_until = self._clock() + _COOLDOWN_FAILURE
                return None, self._error("upstream_unavailable", status_code=code), public_url
            if isinstance(code, int):
                return None, self._error("request_rejected", status_code=code), public_url
            self._cooling_until = self._clock() + _COOLDOWN_FAILURE
            return None, self._error("network_error"), public_url
        if not isinstance(content, bytes) or len(content) > _MAX_BYTES:
            return None, self._error("invalid_or_oversized_response"), public_url
        try:
            root = ElementTree.fromstring(content)
        except Exception:  # noqa: BLE001 - malformed XML, DTD/entity bombs, WAF block pages
            return None, self._error("invalid_response"), public_url
        if root.tag != "MetaData":
            return None, self._error("invalid_response"), public_url
        return root, None, public_url

    def _result(self, root: Any, public_url: str, limit: int) -> dict:
        records = root.findall("./outputData/record")
        messages = [m for m in (_node_text(n, 300) for n in root.findall("./outputData/result/resultMsg")) if m]
        total_text = _node_text(root.find("./outputData/result/total"), 20)
        total = int(total_text) if total_text and total_text.isdecimal() else None
        if not records and messages:
            joined = " ".join(messages)
            if "등록되지 않은 key" in joined or "사용기간" in joined:
                return self._error("invalid_key")
            # Empty searches can omit total and return only this exact message.
            # Do not turn unknown/mixed messages or conflicting totals into no hits.
            if messages == ["No Data"] and (total_text is None or total == 0):
                total = 0
            else:
                return self._error("request_rejected")
        retrieved_at = datetime.now(UTC).isoformat()
        results, skipped, seen = [], 0, set()
        for node in records[:limit]:
            record = _record(node, public_url, retrieved_at)
            if record is None:
                skipped += 1
            elif record["id"] not in seen:
                seen.add(record["id"])
                results.append(record)
        warnings = [f"KCI omitted {skipped} malformed records."] if skipped else []
        return self._envelope(results, warnings, **({"total_matches": total} if total is not None else {}))

    async def search(
        self,
        query: str,
        limit: int = 10,
        year_from: int | None = None,
        year_to: int | None = None,
        open_access_only: bool = False,
    ) -> dict:
        if (not isinstance(query, str) or not 1 <= len(query.strip()) <= 500
                or any(ord(c) < 32 for c in query)):
            raise ValueError("query must contain 1 to 500 characters without control characters.")
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 50:
            raise ValueError("limit must be an integer from 1 to 50.")
        for year in (year_from, year_to):
            if year is not None and (isinstance(year, bool) or not isinstance(year, int)
                                     or not 1000 <= year <= 9999):
                raise ValueError("year bounds must be integers from 1000 to 9999.")
        if year_from is not None and year_to is not None and year_from > year_to:
            raise ValueError("year_from must not exceed year_to.")
        if not isinstance(open_access_only, bool):
            raise ValueError("open_access_only must be a boolean.")
        if not self._api_key:
            return self._unconfigured()
        if open_access_only:
            # KCI exposes no verified open-access or full-text link, so none can qualify.
            return self._envelope(warnings=[
                "KCI records carry no verified open-access evidence; open_access_only returned nothing."])
        base = {"apiCode": "articleSearch", "page": "1",
                "displayCount": str(next(n for n in _DISPLAY_COUNTS if n >= limit))}
        if year_from is not None:
            base["dateFrom"] = f"{year_from:04d}01"
        if year_to is not None:
            base["dateTo"] = f"{year_to:04d}12"
        text = query.strip()
        warnings: list[str] = []
        for field in ("title", "keyword"):
            root, error, public_url = await self._fetch({**base, field: text})
            if error is not None:
                return error
            result = self._result(root, public_url, limit)
            if result["status"] != "ok":
                return result
            kept = [r for r in result["results"]
                    if not ((year_from is not None and (r["year"] is None or r["year"] < year_from))
                            or (year_to is not None and (r["year"] is None or r["year"] > year_to)))]
            dropped = len(result["results"]) - len(kept)
            if dropped:
                result["warnings"].append(f"KCI omitted {dropped} filter-mismatched records.")
            result["results"] = kept
            if kept or field == "keyword":
                if kept and field == "keyword":
                    warnings.append("KCI title search found nothing; these records matched the keyword field.")
                result["warnings"] = warnings + result["warnings"]
                result["matched_field"] = field
                return result
        raise AssertionError("unreachable")

    async def resolve(self, identifier: str) -> dict:
        if not isinstance(identifier, str) or not 1 <= len(identifier.strip()) <= 1100:
            raise ValueError("identifier must contain 1 to 1100 characters.")
        value = identifier.strip()
        kind, colon, rest = value.partition(":")
        if colon and kind.lower() in {"kci", "doi"}:
            kind, value = kind.lower(), rest.strip()
        else:
            kind = "kci" if is_article_id(value) else "doi"
        if kind == "kci" and is_article_id(value):
            target = value.upper()
            params = {"apiCode": "articleDetail", "id": target}
        elif (doi := _doi(value)) is not None:
            target = doi
            params = {"apiCode": "articleSearch", "doi": doi, "page": "1", "displayCount": "10"}
        else:
            raise ValueError("KCI resolves a KCI article ID (ART...) or a DOI.")
        if not self._api_key:
            return self._unconfigured()
        root, error, public_url = await self._fetch(params)
        if error is not None:
            return error
        result = self._result(root, public_url, 10)
        if result["status"] != "ok":
            return result
        if kind == "doi":
            result["results"] = [r for r in result["results"] if r["doi"] == target]
        else:
            result["results"] = [r for r in result["results"] if r["identifiers"]["kci"] == target]
        for record in result["results"]:
            record["provenance"][0]["resolved_identifier"] = f"{kind}:{target}"
        return result

    async def aclose(self) -> None:
        return None
