"""Compact research_web view: findings and next steps first, diagnostics on request.

The full response stays the single source of truth. This projection only
selects, shortens and reorders fields that the full response already contains;
it never edits passage text, offsets or hashes. detail="full" returns every
diagnostic field (per-page quality, intent diagnostics, candidates, discovery).
"""
from __future__ import annotations

import json
import re

RESPONSE_BYTES = 48 * 1024
MAX_NOTES = 8
MAX_NEXT_CALLS = 6
MAX_FAILURES = 5
_INTENT_KEYS = ("context", "must_include", "exclude_terms", "entity_type")


def _size(value) -> int:
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


def _pdf_pages(section: dict) -> list[int]:
    found = []
    for value in [*section.get("heading_path", []), *re.findall(r"(?m)^#{1,6} Page \d+\s*$", section.get("text", ""))]:
        match = re.search(r"Page (\d+)", str(value))
        if match and int(match.group(1)) not in found:
            found.append(int(match.group(1)))
    return sorted(found)


def _page_range(numbers: list[int]) -> str:
    return f"{numbers[0]}-{numbers[-1]}" if len(numbers) > 1 else str(numbers[0])


def _intent_arguments(arguments: dict) -> dict:
    kept = {key: arguments[key] for key in _INTENT_KEYS if arguments.get(key) not in (None, [], "any")}
    return {"query": arguments["query"], **kept}


def _short(text, limit=240) -> str:
    text = re.sub(r"\s+", " ", str(text or "")).strip()
    return text if len(text) <= limit else text[:limit - 1] + "…"


def compact_research_response(full: dict, arguments: dict) -> dict:
    pages = {page["url"]: page for page in full.get("pages", [])}
    handoff = full.get("intent_diagnostics", {}).get("caller_handoff", {})
    findings, notes, next_calls, used = [], [], [], set()

    def note(text):
        text = _short(text, 260)
        if text and text not in notes:
            notes.append(text)

    def call(tool, args, why):
        entry = {"tool": tool, "arguments": args, "why": why}
        if entry not in next_calls:
            next_calls.append(entry)

    for index, section in enumerate(full.get("sections", []), 1):
        page = pages.get(section["url"], {})
        used.add(section["url"])
        finding = {"ref": f"F{index}", "text": section.get("text", ""),
                   "location": " > ".join(section.get("heading_path") or []) or None,
                   "source": {"title": section.get("title") or page.get("title"), "url": section["url"],
                              "retrieved_at": section.get("retrieved_at") or page.get("retrieved_at"),
                              "char_range": section.get("char_range"),
                              "content_sha256": section.get("content_sha256"),
                              "archive_saved": section.get("archive_saved", False)},
                   "support": (section.get("intent_alignment") or {}).get("level")}
        if section.get("final_url") and section.get("final_url") != section["url"]:
            finding["source"]["final_url"] = section["final_url"]
        if page.get("attachment_of"):
            finding["source"]["attachment_of"] = page["attachment_of"]["url"]
        numbers = _pdf_pages(section) if section.get("representation") == "document-extracted" else []
        if numbers:
            finding["pdf_pages"] = numbers
        findings.append(finding)
        if section.get("truncated") and section.get("archive_saved"):
            call("read_archive", {"url": section["url"], "offset": section["char_range"][1]},
                 f"{finding['ref']} was cut at max_chars_per_section; continue the saved text.")
        if numbers and section.get("archive_saved"):
            call("read_archive", {"url": section["url"], "pages": _page_range(numbers), "view": "tables"},
                 f"Check table titles, columns and row membership on PDF page(s) {_page_range(numbers)} "
                 "against the page geometry before relying on table values.")

    # What the caller must still check.
    if any(finding.get("pdf_pages") for finding in findings):
        note("PDF text keeps reading order only: table titles, columns and merged cells are not verified. "
             "Use read_archive view='tables' and the original page before citing table values.")
    if full.get("intent_diagnostics", {}).get("clarification_needed"):
        note("The query meaning is ambiguous; clarify it or add context/must_include/exclude_terms.")
    if handoff.get("verification_required"):
        reasons = ", ".join(handoff.get("reasons", [])[:4])
        note("Lexical matching only (" + reasons + "): read each finding and check it fits the question before citing."
             if reasons else "Lexical matching only: check each finding fits the question before citing.")
    if handoff.get("action_hint") and full.get("status") in {"needs_query_refinement", "no_aligned_candidates"}:
        note(handoff["action_hint"])
    for url in list(used) + [url for url in pages if url not in used]:
        page = pages[url]
        if page.get("full_text") is False:
            note(f"Limited text only for {page.get('title') or url} ({page.get('evidence_kind')}).")
        for warning in page.get("warnings", [])[:2] if url in used else []:
            note(warning)
    if full.get("truncated") or full.get("limits", {}).get("limits_reached"):
        reached = full.get("limits", {}).get("limits_reached", [])
        if reached:
            note("Limits reached: " + ", ".join(reached) + ".")
    if len(notes) > MAX_NOTES:
        omitted = len(notes) - MAX_NOTES + 1
        del notes[MAX_NOTES - 1:]
        notes.append(f"{omitted} more notes in detail='full'.")

    # Attachments that were listed but not read.
    unread_attachments = []
    for page in full.get("pages", []):
        for row in page.get("attachments", []):
            if row.get("status") in {"read", "cached"}:
                continue
            item = {"label": row.get("label"), "url": row.get("url"), "type": row.get("type"),
                    "status": row.get("status"), "attachment_of": page["url"]}
            unread_attachments.append(item)
            if row.get("url") and row.get("type") != "hwp" and row.get("status") != "unsupported_format":
                call("research_web", {**_intent_arguments(arguments), "urls": [row["url"]]},
                     f"Read the unread attachment '{_short(row.get('label'), 80)}' of {page.get('title') or page['url']}.")
    unread = [row for row in full.get("candidates", []) if not row.get("read_attempted")]
    if unread and not findings:
        call("research_web", {**_intent_arguments(arguments), "urls": [row["url"] for row in unread[:3]]},
             "Read the best unread search candidates.")
    if full.get("continue"):
        target = full["continue"]
        if target.get("reader") == "read_archive":
            call("read_archive", {"url": target["url"], "offset": target["offset"]},
                 "A section was dropped by the response size limit; continue it from the archive.")
    for page in full.get("pages", []):
        if page.get("archive_saved") and page["url"] not in used and page.get("intent_alignment", {}).get("eligible"):
            call("read_archive", {"url": page["url"], "offset": 0}, "Saved related source without a returned section.")

    sources = []
    for page in full.get("pages", []):
        alignment = page.get("intent_alignment", {})
        source = {"url": page["url"], "title": page.get("title"), "status": page.get("status"),
                  "in_findings": page["url"] in used, "support": alignment.get("support_level"),
                  "reason": alignment.get("reason"), "archive_saved": page.get("archive_saved"),
                  "retrieved_at": page.get("retrieved_at"), "evidence_kind": page.get("evidence_kind")}
        if alignment.get("missing_terms"):
            source["missing_terms"] = alignment["missing_terms"]
        if alignment.get("missing_must_include"):
            source["missing_must_include"] = alignment["missing_must_include"]
        if page.get("attachment_of"):
            source["attachment_of"] = page["attachment_of"]["url"]
        if alignment.get("context_inherited_from"):
            source["context_inherited_terms"] = alignment["context_inherited_from"].get("inherited_terms", [])
        sources.append(source)
    limits = full.get("limits", {})
    compact = {
        "status": full.get("status"), "detail": "compact", "content_trust": full.get("content_trust"),
        "trust_notice": full.get("trust_notice"), "query": full.get("query"),
        "findings": findings, "check_before_citing": notes,
        "unread_attachments": unread_attachments, "next_calls": next_calls[:MAX_NEXT_CALLS],
        "sources": sources,
        **({"unverified_excerpts": [{"url": row.get("url"), "text": row.get("text"),
                                     "note": "Lexical-gap fragment; read and check its meaning before citing."}
                                    for row in full["unverified_excerpts"]]} if full.get("unverified_excerpts") else {}),
        "failures": [{key: row[key] for key in ("url", "status", "stage", "error_code") if key in row}
                     for row in full.get("failed_urls", [])[:MAX_FAILURES]],
        "counts": {"pages_read": limits.get("pages_read"), "findings": len(findings),
                   "attachments_read": limits.get("attachments_read", 0),
                   "unread_attachments": len(unread_attachments),
                   "unread_candidates": len(unread), "failed_urls": limits.get("failed_urls_total"),
                   "rejected_pages": limits.get("rejected_pages_total"),
                   "elapsed_seconds": limits.get("elapsed_seconds")},
        "as_of": full.get("as_of"),
        "full_detail": "Repeat the same call with detail='full' for per-page quality, intent diagnostics, "
                       "candidates and discovery. Sources archived within ttl_hours are reused; discovery runs again.",
    }
    if len(next_calls) > MAX_NEXT_CALLS:
        compact["next_calls_omitted"] = len(next_calls) - MAX_NEXT_CALLS
    if full.get("truncated"):
        compact["truncated"] = True
    # Stay within the same response ceiling; drop the least essential parts first.
    while _size(compact) > RESPONSE_BYTES:
        compact["truncated"] = True
        if compact.get("unverified_excerpts"):
            compact["unverified_excerpts"].pop()
        elif any(not row["in_findings"] for row in compact["sources"]):
            compact["sources"].remove(next(row for row in reversed(compact["sources"]) if not row["in_findings"]))
        elif len(compact["findings"]) > 1:
            removed = compact["findings"].pop()
            if removed["source"]["archive_saved"]:
                compact["next_calls"].insert(0, {"tool": "read_archive", "arguments": {
                    "url": removed["source"]["url"], "offset": removed["source"]["char_range"][0]},
                    "why": f"{removed['ref']} was dropped by the response size limit."})
        elif compact["findings"] and len(compact["findings"][0]["text"]) > 200:
            finding = compact["findings"][0]
            finding["text"] = finding["text"][:max(200, len(finding["text"]) // 2)]
            finding["text_truncated"] = True
        elif compact["unread_attachments"]:
            compact["unread_attachments"].pop()
        elif len(compact["next_calls"]) > 1:
            compact["next_calls"].pop()
        else:
            raise ValueError("Compact research metadata exceeds the response budget.")
    return compact
