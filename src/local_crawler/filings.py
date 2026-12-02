"""Bounded company filing discovery using SEC's official, keyless JSON APIs.

This searches issuer metadata, not the words inside all EDGAR filings. Years
refer to filing dates, not financial reporting periods. Original documents are
returned as links and are never downloaded automatically.

Official specifications and access policy:
https://www.sec.gov/search-filings/edgar-application-programming-interfaces
https://www.sec.gov/about/webmaster-frequently-asked-questions
https://www.sec.gov/search-filings/edgar-search-assistance/accessing-edgar-data
"""

from __future__ import annotations

import asyncio
import json
import re
import threading
import time
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime
from urllib.parse import quote, unquote

from .network import CrawlerNetworkError, sec_user_agent

SEC_TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"
SEC_SUBMISSIONS_BASE = "https://data.sec.gov/submissions/"
MAX_OLDER_FILES = 3
MAX_ROWS_PER_FILE = 25000
_ACCESSION = re.compile(r"[0-9]{10}-[0-9]{2}-[0-9]{6}")


class SecFilingsError(RuntimeError):
    """An official SEC response is unavailable or malformed."""


class _Gate:
    """Serialize SEC metadata calls across both official hosts in this process."""

    def __init__(self):
        self.lock = threading.Lock()
        self.next_at = 0.0

    @asynccontextmanager
    async def turn(self):
        while not self.lock.acquire(blocking=False):
            await asyncio.sleep(0.05)
        try:
            await asyncio.sleep(max(0.0, self.next_at - time.monotonic()))
            yield
        finally:
            self.next_at = time.monotonic() + 1.0
            self.lock.release()


_SEC_GATE = _Gate()


def _cik(value) -> str | None:
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        return None
    text = str(value).strip()
    match = re.fullmatch(r"(?:CIK\s*:?\s*)?([0-9]{1,10})", text, re.IGNORECASE)
    if not match or int(match[1]) == 0:
        return None
    return match[1].zfill(10)


def _text(value, length=300) -> str:
    return " ".join(value.split())[:length] if isinstance(value, str) else ""


def _date(value) -> str | None:
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        return None
    try:
        return date.fromisoformat(value).isoformat()
    except ValueError:
        return None


def _document_url(cik: str, accession: str, primary_document) -> str | None:
    if not isinstance(primary_document, str) or not 1 <= len(primary_document) <= 1024:
        return None
    raw = primary_document
    if re.search(r"%(?![0-9A-Fa-f]{2})", raw):
        return None
    for _ in range(5):
        decoded = unquote(raw)
        if decoded == raw:
            break
        raw = decoded
    else:
        return None
    if (raw.startswith("/") or any(char in raw for char in "\\:?#")
            or any(ord(char) < 32 or ord(char) == 127 for char in raw)
            or any(part in {"", ".", ".."} for part in raw.split("/"))):
        return None
    return (f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/"
            f"{accession.replace('-', '')}/{quote(raw, safe='/-._~')}")


def _rows(columns, cik, company_name, source_url, warnings) -> list[dict]:
    if not isinstance(columns, dict) or not isinstance(columns.get("accessionNumber"), list):
        raise SecFilingsError("SEC submissions response is missing filing arrays.")
    accessions = columns["accessionNumber"]
    if len(accessions) > MAX_ROWS_PER_FILE:
        warnings.append(f"A submissions file exceeded {MAX_ROWS_PER_FILE} rows; remaining rows were not inspected.")
    required = ("filingDate", "form")
    if any(not isinstance(columns.get(key), list) for key in required):
        raise SecFilingsError("SEC submissions response has invalid filing arrays.")
    if any(len(columns[key]) != len(accessions) for key in required):
        warnings.append("SEC filing arrays have inconsistent lengths; incomplete rows were skipped.")

    def field(name, index):
        values = columns.get(name)
        return values[index] if isinstance(values, list) and index < len(values) else None

    results, invalid = [], 0
    for index, accession in enumerate(accessions[:MAX_ROWS_PER_FILE]):
        filed = _date(field("filingDate", index))
        form = _text(field("form", index), 40)
        if not isinstance(accession, str) or not _ACCESSION.fullmatch(accession) or not filed or not form:
            invalid += 1
            continue
        primary = _document_url(cik, accession, field("primaryDocument", index))
        folder = f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{accession.replace('-', '')}"
        record_warnings = []
        if not primary:
            record_warnings.append("A usable primary document URL is unavailable; inspect the filing index.")
        results.append({
            "id": f"sec:{cik}:{accession}", "cik": cik, "company_name": company_name,
            "accession_number": accession, "form": form, "filing_date": filed,
            "report_date": _date(field("reportDate", index)),
            "acceptance_datetime": _text(field("acceptanceDateTime", index), 50) or None,
            "primary_document_url": primary,
            "filing_index_url": f"{folder}/{accession}-index.html",
            "document_description": _text(field("primaryDocDescription", index), 500) or None,
            "is_inline_xbrl": field("isInlineXBRL", index) in (1, "1", True),
            "content_scope": "filing_metadata_only", "full_text_fetched": False,
            "source_engine": "sec_edgar", "source_url": source_url,
            "provenance": {"filing_date": "SEC filingDate", "report_date": "SEC reportDate",
                           "primary_document_url": "SEC issuer CIK + accessionNumber + primaryDocument"},
            "warnings": record_warnings,
        })
    if invalid:
        warnings.append(f"Skipped {invalid} invalid or incomplete SEC filing rows.")
    return results


class SecFilings:
    """Company -> filing metadata with explicit access and coverage outcomes.

    A real operator contact is required by SEC's declared-automation policy.
    The API is keyless. Company names and tickers are looked up in SEC's current
    company index, which does not cover every historical/private filer; a known
    CIK works independently of that index. Ambiguous names return candidates.
    """

    def __init__(self, fetcher, contact_email: str = ""):
        self.fetcher = fetcher
        self._contact_email = contact_email
        self._companies: list[dict] | None = None
        self._companies_expiry = 0.0
        self._company_lock = asyncio.Lock()

    async def _json(self, url: str):
        async with _SEC_GATE.turn():
            response = await self.fetcher.fetch_sec_api(url, contact_email=self._contact_email)
        try:
            value = json.loads(response.content)
        except (ValueError, TypeError, UnicodeError) as exc:
            raise SecFilingsError("SEC API returned invalid JSON.") from exc
        if not isinstance(value, dict):
            raise SecFilingsError("SEC API returned an unexpected JSON structure.")
        return value

    async def _company_candidates(self, query: str) -> list[dict]:
        async with self._company_lock:
            if self._companies is None or self._companies_expiry <= time.monotonic():
                payload = await self._json(SEC_TICKERS_URL)
                grouped: dict[str, dict] = {}
                for item in list(payload.values())[:50000]:
                    if not isinstance(item, dict) or not (cik := _cik(item.get("cik_str"))):
                        continue
                    title, ticker = _text(item.get("title")), _text(item.get("ticker"), 30)
                    if not title or not ticker:
                        continue
                    record = grouped.setdefault(cik, {"cik": cik, "name": title, "tickers": []})
                    if ticker not in record["tickers"]:
                        record["tickers"].append(ticker)
                if payload and not grouped:
                    raise SecFilingsError("SEC company index contains no usable issuer records.")
                self._companies = list(grouped.values())
                self._companies_expiry = time.monotonic() + 6 * 3600
        query_folded = query.casefold()
        exact_ticker = [item for item in self._companies
                        if query_folded in {ticker.casefold() for ticker in item["tickers"]}]
        if exact_ticker:
            return exact_ticker
        exact_name = [item for item in self._companies if item["name"].casefold() == query_folded]
        if exact_name:
            return exact_name
        return [item for item in self._companies if query_folded in item["name"].casefold()]

    async def search(self, company: str, forms: list[str] | None = None, limit: int = 10,
                     year_from: int | None = None, year_to: int | None = None) -> dict:
        """Find filings by exact CIK/ticker or company name; years filter filingDate.

        At most three older submissions files are examined after the current
        file. This is not EDGAR's global full-text or topic search. Select a
        returned primary_document_url and read it separately with scrape_url.
        """
        if (not isinstance(company, str) or not 1 <= len(company.strip()) <= 200
                or any(ord(char) < 32 or ord(char) == 127 for char in company)):
            raise ValueError("company must contain 1 to 200 characters without control characters.")
        company = company.strip()
        if type(limit) is not int or not 1 <= limit <= 50:
            raise ValueError("limit must be an integer between 1 and 50.")
        for year in (year_from, year_to):
            if year is not None and (type(year) is not int or not 1900 <= year <= 9999):
                raise ValueError("Filing years must be integers between 1900 and 9999.")
        if year_from is not None and year_to is not None and year_from > year_to:
            raise ValueError("year_from must not exceed year_to.")
        selected_forms = None
        if forms is not None:
            if (not isinstance(forms, list) or not 1 <= len(forms) <= 20
                    or any(not isinstance(value, str) or not re.fullmatch(
                        r"[A-Za-z0-9][A-Za-z0-9 /.-]{0,29}", value.strip(),
                    ) for value in forms)):
                raise ValueError("forms must contain 1 to 20 SEC form names, such as 10-K or 10-K/A.")
            selected_forms = {value.strip().upper() for value in forms}
        result = {
            "query": company, "results": [], "warnings": [], "source_engine": "sec_edgar",
            "search_scope": "company_filing_metadata", "full_text_fetched": False,
            "year_filter_field": "filingDate", "forms": sorted(selected_forms) if selected_forms else None,
            "queried_at": datetime.now(UTC).isoformat(), "source_url": SEC_SUBMISSIONS_BASE,
            "company": None, "company_candidates": [], "status": "ok",
            "coverage": {"current_file_checked": False, "older_files_available": 0,
                         "history_descriptors_available": False,
                         "older_files_matching_period": 0, "older_files_checked": [],
                         "older_file_limit": MAX_OLDER_FILES, "requested_period_exhausted": False},
        }
        warnings = result["warnings"]
        try:
            sec_user_agent(self._contact_email)
        except CrawlerNetworkError:
            result.update(status="configuration_required", configuration_key="SEC_CONTACT_EMAIL")
            warnings.append("SEC automated requests require a real operator contact email in SEC_CONTACT_EMAIL.")
            return result
        try:
            cik = _cik(company)
            if cik is None:
                candidates = await self._company_candidates(company)
                result["company_candidates"] = candidates[:10]
                if len(candidates) != 1:
                    result["status"] = "company_ambiguous" if candidates else "company_not_found"
                    result["company_candidates_truncated"] = len(candidates) > 10
                    warnings.append("Specify an exact ticker or CIK. SEC's current ticker index does not cover every filer.")
                    return result
                cik = candidates[0]["cik"]
            current_url = f"{SEC_SUBMISSIONS_BASE}CIK{cik}.json"
            payload = await self._json(current_url)
            if _cik(payload.get("cik")) != cik:
                raise SecFilingsError("SEC response does not match the requested issuer CIK.")
            company_name = _text(payload.get("name"))
            result["company"] = {"cik": cik, "name": company_name,
                                 "tickers": payload.get("tickers") if isinstance(payload.get("tickers"), list) else []}
            filing_data = payload.get("filings")
            if not isinstance(filing_data, dict):
                raise SecFilingsError("SEC response does not contain filing history.")
            all_rows = _rows(filing_data.get("recent"), cik, company_name, current_url, warnings)
            coverage = result["coverage"]
            coverage["current_file_checked"] = True

            def matching(records):
                unique = {}
                for record in records:
                    year = int(record["filing_date"][:4])
                    if ((year_from is None or year >= year_from) and (year_to is None or year <= year_to)
                            and (selected_forms is None or record["form"].upper() in selected_forms)):
                        unique.setdefault(record["accession_number"], record)
                return sorted(unique.values(), key=lambda item: (item["filing_date"], item["accession_number"]), reverse=True)

            files = filing_data.get("files")
            history_known = isinstance(files, list)
            coverage["history_descriptors_available"] = history_known
            if not history_known:
                warnings.append("The SEC historical file list is missing or malformed; history coverage is unknown.")
                files = []
            coverage["older_files_available"] = len(files)
            eligible, invalid_history = [], False
            seen_files = set()
            for entry in files[:1000]:
                if not isinstance(entry, dict) or not isinstance(entry.get("name"), str) or not re.fullmatch(
                    rf"CIK{cik}-submissions-[0-9]{{3}}\.json", entry["name"],
                ):
                    invalid_history = True
                    continue
                start, end = _date(entry.get("filingFrom")), _date(entry.get("filingTo"))
                if start and end and start > end:
                    start, end = None, None
                if ((year_from is not None and end and int(end[:4]) < year_from)
                        or (year_to is not None and start and int(start[:4]) > year_to)):
                    continue
                if entry["name"] not in seen_files:
                    eligible.append({"name": entry["name"], "end": end or "9999-12-31"})
                    seen_files.add(entry["name"])
            eligible.sort(key=lambda item: item["end"], reverse=True)
            if invalid_history or len(files) > 1000:
                warnings.append("Some historical file descriptors were invalid or beyond the inspection bound.")
            coverage["older_files_matching_period"] = len(eligible)
            failed_history = False
            for entry in eligible[:MAX_OLDER_FILES]:
                current_matches = matching(all_rows)
                if len(current_matches) >= limit and entry["end"] < current_matches[limit - 1]["filing_date"]:
                    break
                historical_url = SEC_SUBMISSIONS_BASE + entry["name"]
                try:
                    historical = await self._json(historical_url)
                    older_rows = _rows(historical, cik, company_name, historical_url, warnings)
                    all_rows.extend(older_rows)
                    coverage["older_files_checked"].append(entry["name"])
                except (CrawlerNetworkError, SecFilingsError):
                    failed_history = True
                    warnings.append(f"Historical submissions file {entry['name']} was unavailable; coverage is incomplete.")
            coverage["requested_period_exhausted"] = (
                len(coverage["older_files_checked"]) == len(eligible)
                and history_known and not invalid_history and len(files) <= 1000 and not failed_history
                and not any("rows" in warning for warning in warnings)
            )
            matches = matching(all_rows)
            result["results"] = matches[:limit]
            coverage["matching_rows_examined"] = len(matches)
            coverage["returned_limit_reached"] = len(matches) >= limit
            if not coverage["requested_period_exhausted"]:
                result["status"] = "partial"
                warnings.append("Only the stated submissions files were examined; this result is not exhaustive filing history.")
        except CrawlerNetworkError as exc:
            result["status"] = "access_error"
            result["upstream_status_code"] = exc.status_code
            warnings.append("SEC API access failed. Its access policy or availability may limit this request; no bypass was attempted.")
        except SecFilingsError as exc:
            result["status"] = "invalid_response"
            warnings.append(str(exc))
        return result
