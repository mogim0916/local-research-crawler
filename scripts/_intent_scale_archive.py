"""Verify the actual read path of links in one disposable scale-evaluation archive."""
from __future__ import annotations

from collections import Counter
from hashlib import sha256
import json


def versions(conn):
    """A damaged JSON row must not discard the entire case or another document."""
    result = {}
    for url, markdown, payload in conn.execute("SELECT url, markdown, payload FROM archive_pages"):
        try:
            result[url] = (sha256(markdown.encode()).hexdigest(), json.loads(payload)["devdocs"]["raw_sha256"])
        except (AttributeError, TypeError, KeyError, ValueError, RecursionError):
            result[url] = (None, None)
    return result


def _original(service, stored, digest):
    try:
        original = stored["original"]
        return (original["stored"] is True and original["sha256"] == digest
                and sha256(service.originals.read(original)).hexdigest() == digest)
    except Exception:
        return False


def _check_storage(service, doc, page, capture):
    """Test edition metadata separately from read_archive's Markdown-only guarantee."""
    problems = []
    try:
        stored = service.archive.get_stored(doc["normalized_url"], 10**12)
        if not stored:
            return ["missing_archive_payload"]
        if (stored["url"] != page["url"] or stored.get("final_url") != page["final_url"]
                or stored.get("fetched_at") != page["retrieved_at"]
                or stored["markdown"] != capture["markdown"]
                or not isinstance(stored.get("engine"), str)):
            problems.append("stored_edition")
        if not _original(service, stored, doc["raw_sha256"]):
            problems.append("stored_original")
    except Exception:
        problems.append("unreadable_archive_payload")
    return problems


def _open(service, hint, page, body, end):
    """Read the first page window or all cited characters, respecting shorter pages."""
    if (not isinstance(hint, dict) or set(hint) - {"url", "offset", "max_chars", "expected_content_sha256"}
            or hint.get("url") != page["url"] or hint.get("expected_content_sha256") != page["content_sha256"]
            or type(hint.get("offset")) is not int or type(hint.get("max_chars", 12000)) is not int):
        return "invalid_hint"
    start = hint["offset"]
    if not 0 <= start < len(body):
        return "invalid_hint"
    while True:
        try:
            part = service.read_archive(**hint)
        except Exception as exc:
            return "read_" + type(exc).__name__
        text = part.get("markdown")
        if (part.get("url") != page["url"] or part.get("final_url") != page["final_url"]
                or part.get("fetched_at") != page["retrieved_at"]
                or part.get("content_sha256") != page["content_sha256"]
                or part.get("content_chars") != len(body) or part.get("offset") != start
                or not isinstance(text, str) or not text or text != body[start:start + len(text)]):
            return "wrong_archive_view"
        start += len(text)
        if end is None or start >= end:
            return None
        if part.get("next_offset") != start:
            return "short_archive_view"
        hint = {**hint, "offset": start}


def check_links(service, result, captures):
    """Only inspect this case's known synthetic URLs. Never execute an arbitrary tool hint."""
    cap = {row["url"]: row for row in captures}
    pages = {row["url"]: row for row in result["pages"]}
    checks = {}
    for name in ("pages", "sections", "unverified_excerpts"):
        for index, row in enumerate(result[name]):
            url = row["url"]
            hint = row.get("read_archive_hint")
            if hint is None:
                continue
            span = row.get("char_range")
            end = span[1] if isinstance(span, list) and len(span) == 2 and type(span[1]) is int else None
            checks[name, index] = (
                _open(service, hint, pages[url], cap[url]["markdown"], end)
                if url in pages and url in cap else "unknown_archive_url"
            )
    return checks


def check_cursor(service, result, captures):
    cursor = result.get("continue") or {}
    handoff = result["intent_diagnostics"]["caller_handoff"]
    digest = handoff.get("continue_content_sha256")
    pages = {p["url"]: p for p in result["pages"]}
    if cursor.get("reader") != "read_archive":
        return "stale_archive_cursor" if digest is not None else None
    url = cursor.get("url")
    pg = pages.get(url)
    body = next((p["markdown"] for p in captures if p["url"] == url), None)
    if (not pg or not pg.get("archive_saved") or not body or pg["content_sha256"] != digest
            or type(cursor.get("offset")) is not int or not 0 <= cursor["offset"] < len(body)):
        return "invalid_archive_cursor"
    if service is not None:
        hint = dict(url=url, offset=cursor["offset"], expected_content_sha256=digest)
        return _open(service, hint, pg, body, None)
    return None


def inspect(service, result, captures, docs, checks):
    """A write can have succeeded even when the service safely withdrew a link."""
    by_url = {d["normalized_url"]: d for d in docs}
    pages = {row["url"]: row for row in result["pages"]}
    cap = {row["url"]: row for row in captures}
    stats = Counter(stored_documents=sum(d["normalized"]["archived"] for d in docs),
                    hints_checked=len(checks), hints_failed=sum(bool(err) for err in checks.values()),
                    write_acknowledged=0, withdrawn_documents=0, withdrawn_pages_and_passages=0,
                    invalid_storage_documents=0, additional_false_claims=0, cursor_errors=0)
    old_lengths = {url: len(doc["problems"]) for url, doc in by_url.items()}
    for name in ("pages", "sections", "unverified_excerpts"):
        for index, row in enumerate(result[name]):
            doc = by_url.get(row["url"])
            if doc is not None and (problem := checks.get((name, index))):
                doc["problems"].append(problem)
            cursor = row.get("continue") or {}
            if service is not None and cursor.get("reader") == "read_archive":
                url = row["url"]
                hint = {k: cursor.get(k) for k in ("url", "offset", "expected_content_sha256")}
                if (url not in pages or url not in cap
                        or _open(service, hint, pages[url], cap[url]["markdown"], None)):
                    stats["cursor_errors"] += 1
    for url, doc in by_url.items():
        pg = pages.get(url, {})
        stored = doc["normalized"]["archived"]
        doc["archive"] = {
            "stored": stored, "advertised": pg.get("archive_saved", False),
            "write_acknowledged": pg.get("archive_write_acknowledged", False),
            "withdrawn": doc.pop("_withdrawn"),
            "reason": pg.get("archive_link_reason"),
        }
        if doc["archive"]["withdrawn"]:
            stats["withdrawn_documents"] += 1
            stats["withdrawn_pages_and_passages"] += 1 + sum(
                row["url"] == url for row in result["sections"] + result["unverified_excerpts"]
            )
            if doc["normalized"]["section"]:
                stats["withdrawn_" + doc["label"] + "_with_section"] += 1
        if pg.get("archive_write_acknowledged") is True:
            stats["write_acknowledged"] += 1
        if service is not None and url in cap and pg:
            if stored:
                doc["problems"].extend(_check_storage(service, doc, pg, cap[url]))
            if pg.get("raw_original_stored") is not stored:
                doc["problems"].append("raw_storage_claim")
        if len(doc["problems"]) > old_lengths[url]:
            stats["invalid_storage_documents"] += 1
            if not any(issue in {"archive_version", "archive_claim"} for issue in doc["problems"]):
                stats["additional_false_claims"] += 1
            for mode in ("normalized", "legacy_exact"):
                doc[mode].update(section=False, unverified_excerpt=False)
    cursor_error = check_cursor(service, result, captures)
    if cursor_error:
        stats["cursor_errors"] += 1
    if ("read_archive" in result["intent_diagnostics"]["caller_handoff"].get("suggested_next_tools", [])
            and not any(pg.get("archive_saved") for pg in pages.values())):
        stats["cursor_errors"] += 1
    return stats
