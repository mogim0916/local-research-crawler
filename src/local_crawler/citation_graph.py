"""One-hop OpenAlex graph exploration with bounded requests and honest coverage.

API contracts checked 2026-12-06: https://help.openalex.org/api/paging/,
https://help.openalex.org/api/authentication/ and
https://developers.openalex.org/api-reference/authentication .
Cursor continuation requires a configured key; credentials stay in the existing
OpenAlex provider's Bearer header. No provider-supplied URL is fetched.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import math
import time
from datetime import UTC, datetime
from urllib.parse import quote, urlencode

from .providers.openalex import OPENALEX_WORKS_URL, OpenAlexProvider, _doi, _record, _SELECT, _work_id

_COVERAGE = "One-hop OpenAlex index metadata, dependent on deposited references; not exhaustive. Full texts have not been read."


class CitationGraphClient:
    def __init__(self, fetcher, api_key=""):
        self.provider = OpenAlexProvider(fetcher, api_key=api_key)
        self._lock = asyncio.Lock()
        self._cooling_until = 0.0

    async def _fetch(self, url, singleton=False):
        async with self._lock:
            if time.monotonic() < self._cooling_until:
                return None, {"status": "error", "error_code": "cooling_down",
                              "retry_after_seconds": math.ceil(self._cooling_until - time.monotonic()),
                              "warnings": ["OpenAlex is cooling down after HTTP 429."]}
            payload, error = await self.provider._fetch(url, singleton=singleton)
            if error and any("HTTP 429" in warning for warning in error.get("warnings", [])):
                self._cooling_until = time.monotonic() + 60
                error.update(error_code="rate_limited", retry_after_seconds=60)
            return payload, error

    async def explore(self, identifier, direction="both", limit=20, cursor=None, year_from=None, year_to=None):
        if direction not in {"both", "references", "cited_by"}:
            raise ValueError("direction must be both, references, or cited_by.")
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 50:
            raise ValueError("limit must be an integer from 1 to 50 per direction.")
        for year in (year_from, year_to):
            if year is not None and (isinstance(year, bool) or not isinstance(year, int) or not 1 <= year <= 9999):
                raise ValueError("year bounds must be integers from 1 to 9999.")
        if year_from is not None and year_to is not None and year_from > year_to:
            raise ValueError("year_from must not exceed year_to.")
        if not isinstance(identifier, str) or len(identifier) > 2048:
            raise ValueError("Expected a DOI or OpenAlex identifier.")
        candidate = identifier.removeprefix("openalex:")
        work, doi = _work_id(candidate), _doi(identifier)
        if not work and not doi:
            raise ValueError("Citation exploration requires a DOI or OpenAlex work ID.")
        target = work or "doi:" + doi
        context = hashlib.sha256(json.dumps([target, direction, year_from, year_to]).encode()).hexdigest()[:24]
        state = {"context": context, "offset": 0, "cited": "*"}
        if cursor is not None:
            if not isinstance(cursor, str) or len(cursor) > 8192:
                raise ValueError("Invalid citation cursor.")
            try:
                state = json.loads(base64.urlsafe_b64decode(cursor.encode("ascii")))
                offset, cited = state["offset"], state["cited"]
                if (state["context"] != context or isinstance(offset, bool) or not isinstance(offset, int)
                        or not 0 <= offset <= 100000 or (cited is not None and (
                            not isinstance(cited, str) or not 1 <= len(cited) <= 4096
                            or any(ord(c) < 32 or ord(c) > 126 for c in cited)))):
                    raise ValueError
            except (ValueError, TypeError, KeyError, UnicodeError):
                raise ValueError("Invalid citation cursor or cursor belongs to another query.") from None
        select = _SELECT + ",referenced_works,referenced_works_count"
        seed_url = OPENALEX_WORKS_URL + "/" + quote(target, safe="") + "?" + urlencode({"select": select})
        payload, error = await self._fetch(seed_url, singleton=True)
        result = {"status": "ok", "direction": direction, "limit_per_direction": limit,
                  "source_engine": "openalex", "auth_mode": self.provider.auth_mode,
                  "coverage": _COVERAGE, "warnings": [], "next_cursor": None}
        if error or not isinstance(payload, dict):
            result.update(status="error", error_code=(error or {}).get("error_code", "seed_unavailable"),
                          warnings=(error or {}).get("warnings", ["OpenAlex seed is unavailable."]))
            return result
        now = datetime.now(UTC).isoformat()
        seed = _record(payload, seed_url, now)
        if seed is None or (work and seed["identifiers"]["openalex"] != work):
            return dict(result, status="error", error_code="seed_identity_mismatch",
                        warnings=["OpenAlex returned invalid or different seed identity."])
        if doi:
            aliases = {seed.get("doi")}
            aliases.update(_doi(location.get("doi")) for location in payload.get("locations", [])
                           if isinstance(location, dict))
            if doi not in aliases:
                return dict(result, status="error", error_code="seed_identity_mismatch",
                            warnings=["OpenAlex seed does not confirm the requested DOI."])
            seed["identifier_aliases"] = {"doi": sorted(value for value in aliases if value)}
        result["seed"] = seed
        work = seed["identifiers"]["openalex"]
        filters = []
        if year_from is not None:
            filters.append(f"from_publication_date:{year_from:04d}-01-01")
        if year_to is not None:
            filters.append(f"to_publication_date:{year_to:04d}-12-31")

        def in_year(record):
            year = record.get("year")
            return not ((year_from is not None and (year is None or year < year_from))
                        or (year_to is not None and (year is None or year > year_to)))

        next_state = dict(state)
        if direction in {"references", "both"}:
            refs = payload.get("referenced_works")
            reported = payload.get("referenced_works_count")
            valid_reported = reported if isinstance(reported, int) and not isinstance(reported, bool) and reported >= 0 else None
            branch = {"results": [], "reported_count": valid_reported, "returned": 0,
                      "next_cursor": None, "status": "ok", "warnings": []}
            result["references"] = branch
            if not isinstance(refs, list) or len(refs) > 100000:
                branch.update(status="error", warnings=["OpenAlex reference list is missing or exceeds bounds."])
            else:
                branch["seed_reference_count"] = len(refs)
                if valid_reported is None:
                    branch["reported_count"] = len(refs)
                    branch["count_basis"] = "seed_referenced_works_length"
                offset = state["offset"]
                selected = refs[offset:offset + limit]
                ids = [_work_id(ref) for ref in selected]
                requested = list(dict.fromkeys(i for i in ids if i))
                found = {}
                if requested:
                    params = {"filter": ",".join(["openalex:" + "|".join(requested), *filters]),
                              "per_page": "50", "select": _SELECT}
                    url = OPENALEX_WORKS_URL + "?" + urlencode(params)
                    batch, batch_error = await self._fetch(url)
                    if batch_error or not isinstance(batch, dict) or not isinstance(batch.get("results"), list):
                        branch.update(status="error", warnings=(batch_error or {}).get("warnings", ["Invalid OpenAlex reference batch."]))
                    else:
                        for raw in batch["results"][:50]:
                            record = _record(raw, url, now)
                            if record and record["identifiers"]["openalex"] in requested and in_year(record):
                                found[record["identifiers"]["openalex"]] = record
                branch["results"] = [dict(found[i], reference_index=offset + n) for n, i in enumerate(ids) if i in found]
                branch["returned"] = len(branch["results"])
                branch["examined"] = len(selected)
                branch["unreturned_count"] = len(selected) - branch["returned"]
                if branch["unreturned_count"]:
                    branch["warnings"].append("Some references were invalid, absent, merged, or outside the year filter.")
                    if branch["status"] == "ok":
                        branch["status"] = "partial"
                # On a failed request keep the same offset so continuation can retry.
                next_state["offset"] = offset if branch["status"] == "error" else offset + len(selected)
                if next_state["offset"] < len(refs):
                    branch["next_cursor"] = next_state["offset"]
        if direction in {"cited_by", "both"}:
            branch = {"results": [], "reported_count": seed.get("cited_by"), "returned": 0,
                      "next_cursor": None, "status": "ok", "warnings": []}
            result["cited_by"] = branch
            upstream = state["cited"]
            if upstream is not None and upstream != "*" and self.provider.auth_mode != "api_key":
                branch.update(status="error", error_code="api_key_required",
                              warnings=["OpenAlex cursor continuation requires OPENALEX_API_KEY."])
            elif upstream is not None:
                params = {"filter": ",".join(["cites:" + work, *filters]), "per_page": str(limit),
                          "cursor": upstream, "select": _SELECT}
                url = OPENALEX_WORKS_URL + "?" + urlencode(params)
                page, page_error = await self._fetch(url)
                if page_error or not isinstance(page, dict) or not isinstance(page.get("results"), list):
                    branch.update(status="error", warnings=(page_error or {}).get("warnings", ["Invalid OpenAlex citing page."]))
                else:
                    branch["results"] = [record for raw in page["results"][:limit]
                                         if (record := _record(raw, url, now)) and in_year(record)]
                    branch["returned"] = len(branch["results"])
                    meta = page.get("meta")
                    meta = meta if isinstance(meta, dict) else {}
                    count = meta.get("count")
                    if isinstance(count, int) and not isinstance(count, bool) and count >= 0:
                        branch["reported_count"] = count
                    next_cursor = meta.get("next_cursor")
                    if (next_cursor is not None and (not isinstance(next_cursor, str)
                            or len(next_cursor) > 4096 or any(ord(c) < 32 or ord(c) > 126 for c in next_cursor))):
                        branch.update(status="error", warnings=["Invalid OpenAlex continuation cursor."])
                    elif next_cursor == upstream:
                        branch.update(status="error", warnings=["OpenAlex repeated the same cursor."])
                    else:
                        next_state["cited"] = next_cursor if page["results"] else None
                        branch["next_cursor"] = next_state["cited"]
        branches = [result[key] for key in ("references", "cited_by") if key in result]
        result["returned"] = sum(branch["returned"] for branch in branches)
        statuses = [branch["status"] for branch in branches]
        result["status"] = "error" if all(s == "error" for s in statuses) else "partial" if any(s != "ok" for s in statuses) else "ok"
        if any(branch.get("next_cursor") is not None for branch in branches):
            result["next_cursor"] = base64.urlsafe_b64encode(json.dumps(next_state, separators=(",", ":")).encode()).decode()
        return result
