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
MAX_PREVIEW_TABLES = 4
MAX_PREVIEW_ROWS = 6
_INTENT_KEYS = ("context", "must_include", "exclude_terms", "entity_type")
# A parent page rejected for these reasons is off-topic, so its unread attachments are not
# suggested; a notice missing only a must_include term is exactly where attachments matter.
_OFF_TOPIC_REASONS = {"decision_off_sense", "decision_unrelated", "decision_topical_denial",
                      "excluded_by_intent", "topical_denial_conflict"}
_SHORT_BODY_WARNING = "본문이 짧습니다."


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


def _page_ranges(numbers: list[int], window: int = 10) -> list[str]:
    """Group page numbers into ranges spanning at most window pages (one tables view each)."""
    groups: list[list[int]] = []
    for number in sorted(set(numbers)):
        if groups and number - groups[-1][0] < window:
            groups[-1].append(number)
        else:
            groups.append([number])
    return [_page_range([group[0], group[-1]] if len(group) > 1 else group) for group in groups]


def _query_terms(full: dict) -> list[str]:
    """Query terms and adjacent-term phrases; a phrase keeps a one-letter label ("group b")."""
    plan = full.get("intent_diagnostics", {}).get("query_plan") or {}
    terms = [*plan.get("must_include", []), *plan.get("core_terms", []), *plan.get("core_phrases", [])]
    return [term for term in dict.fromkeys(str(term).strip() for term in terms) if len(term) >= 2]


def _term_pattern(term: str) -> re.Pattern:
    # Case-insensitive; Latin letters and digits need a word edge (rank is not in Frankfurt,
    # 2026 is not in 20261) and may take a plural s; Hangul matches inside compounds
    # (청년 in 청년가구); spaces in a phrase may be absent or doubled.
    parts = [re.escape(part) for part in term.casefold().split()]
    body = r"[\s\-_·]*".join(parts)
    head = r"(?<![0-9a-z])" if re.match(r"[0-9a-z]", parts[0]) else ""
    tail = r"(?:e?s)?(?![0-9a-z])" if re.search(r"[0-9a-z]\Z", parts[-1]) else ""
    return re.compile(head + body + tail)


def _has(text: str, pattern: re.Pattern) -> bool:
    return bool(pattern.search(str(text).casefold()))


def _support(section: dict) -> dict:
    alignment = section.get("intent_alignment") or {}
    lexical = alignment.get("level")
    probability = alignment.get("decision_probability")
    if type(probability) not in (int, float):
        return {"support": lexical, "support_basis": "lexical"}
    level = "strong" if probability >= 0.8 else "medium" if probability >= 0.5 else "weak"
    result = {"support": level, "support_basis": "decisions_api", "semantic_probability": probability}
    if lexical != level:
        result["lexical_support"] = lexical
    return result


def table_preview(layout: dict, numbers: list[int], terms: list[str]) -> list[dict]:
    """Tables on a finding's PDF pages, with rows that name a query term.

    The layout is read_archive(view='tables') output. Tables are listed with their
    caption candidates and column labels so each row keeps its table. Only terms that
    single a table out count: a term in every table's nearest caption (a page title, the
    year) or in rows of every table (청년 in 청년가구, the quarter label) does not. The
    tables whose nearest caption names the most distinctive terms show their first rows;
    others show rows with a distinctive term. When no caption singles a table out and no row term does
    either, rows naming any term are shown, so tables the query cannot tell apart all show.
    """
    tables = [table for page in layout.get("layout_pages", []) if page.get("page") in numbers
              for table in page.get("tables", [])]
    patterns = {term: _term_pattern(term) for term in terms}
    nearest = [(table.get("caption_candidates") or [{}])[0].get("text", "") for table in tables]
    row_text = ["\n".join(str(cell) for row in table.get("rows", []) for cell in row) for table in tables]

    def distinctive(texts):
        return [term for term in terms
                if len(texts) == 1 or not all(_has(text, patterns[term]) for text in texts)]

    caption_terms, row_terms = distinctive(nearest), distinctive(row_text)
    # The tables whose caption names the most distinctive terms win ("group b" over "group").
    caption_scores = [sum(_has(near, patterns[term]) for term in caption_terms) for near in nearest]
    best = max(caption_scores, default=0)
    caption_hits = [best > 0 and score == best for score in caption_scores]

    def matching(rows, chosen):
        return [row for row in rows if any(_has(cell, patterns[term]) for cell in row for term in chosen)]

    row_hits = [matching(table.get("rows", []), row_terms) for table in tables]
    if not any(caption_hits) and not any(row_hits):
        row_hits = [matching(table.get("rows", []), terms) for table in tables]
    previews = []
    for table, captioned, hits in zip(tables, caption_hits, row_hits):
        captions = [row.get("text", "") for row in table.get("caption_candidates", [])][:2]
        rows = table.get("rows", [])
        shown, basis = (rows, "first_rows_caption_match") if captioned else (hits, "query_term_rows")
        previews.append({"table_id": table.get("table_id"), "page": table.get("page"),
                         "caption_candidates": [_short(text, 80) for text in captions],
                         "columns": [_short(column, 60) for column in table.get("columns", [])],
                         "row_count": len(rows),
                         "rows": [[_short(cell, 60) for cell in row] for row in shown[:MAX_PREVIEW_ROWS]],
                         "rows_shown": basis if shown else "none_matched"})
    # Tables that name the query come first; the rest stay listed so row membership is visible.
    previews.sort(key=lambda row: row["rows_shown"] == "none_matched")
    return previews[:MAX_PREVIEW_TABLES]


def compact_research_response(full: dict, arguments: dict, *, table_layouts: dict | None = None) -> dict:
    """table_layouts maps a PDF URL to read_archive(view='tables') output for its finding pages."""
    pages = {page["url"]: page for page in full.get("pages", [])}
    handoff = full.get("intent_diagnostics", {}).get("caller_handoff", {})
    findings, notes, next_calls, used = [], [], [], set()
    table_layouts = table_layouts or {}
    terms = _query_terms(full)
    table_pages: dict[str, list[int]] = {}
    continuations, seen_text, shown_tables = [], {}, {}

    def note(text):
        text = _short(text, 260)
        if text and text not in notes:
            notes.append(text)

    def call(tool, args, why):
        entry = {"tool": tool, "arguments": args, "why": why}
        if entry not in next_calls:
            next_calls.append(entry)

    for section in full.get("sections", []):
        page = pages.get(section["url"], {})
        used.add(section["url"])
        # The same passage repeated on a page (print and screen copies) is shown once.
        key = (section["url"], re.sub(r"\s+", " ", section.get("text", "")).strip())
        if key in seen_text:
            seen_text[key].setdefault("same_text_also_at", []).append(section.get("char_range"))
            continue
        finding = {"ref": f"F{len(findings) + 1}", "text": section.get("text", ""),
                   "location": " > ".join(section.get("heading_path") or []) or None,
                   "source": {"title": section.get("title") or page.get("title"), "url": section["url"],
                              "retrieved_at": section.get("retrieved_at") or page.get("retrieved_at"),
                              "char_range": section.get("char_range"),
                              "content_sha256": section.get("content_sha256"),
                              "archive_saved": section.get("archive_saved", False)},
                   **_support(section)}
        seen_text[key] = finding
        if section.get("final_url") and section.get("final_url") != section["url"]:
            finding["source"]["final_url"] = section["final_url"]
        if page.get("attachment_of"):
            finding["source"]["attachment_of"] = page["attachment_of"]["url"]
        numbers = _pdf_pages(section) if section.get("representation") == "document-extracted" else []
        if numbers:
            finding["pdf_pages"] = numbers
            preview = table_preview(table_layouts[section["url"]], numbers, terms) \
                if section["url"] in table_layouts else []
            # Each table is shown once per PDF; later findings point to the first one.
            fresh = [row for row in preview if (section["url"], row["table_id"]) not in shown_tables]
            if fresh:
                finding["tables"] = fresh
            if len(fresh) < len(preview):
                finding["tables_shown_in"] = sorted({shown_tables[(section["url"], row["table_id"])]
                                                     for row in preview if row not in fresh})
            shown_tables.update({(section["url"], row["table_id"]): finding["ref"] for row in fresh})
        findings.append(finding)
        if section.get("truncated") and section.get("archive_saved"):
            continuations.append((section["url"], section["char_range"][1], finding["ref"]))
        if numbers and section.get("archive_saved"):
            table_pages.setdefault(section["url"], []).extend(numbers)
    # One table view per PDF, covering every finding page (at most 10 pages per call).
    for url, numbers in table_pages.items():
        for pages_arg in _page_ranges(numbers):
            call("read_archive", {"url": url, "pages": pages_arg, "view": "tables"},
                 f"Full table view with original page links for PDF page(s) {pages_arg}: check table titles, "
                 "columns and row membership before relying on table values.")
    for url, offset, ref in continuations:
        call("read_archive", {"url": url, "offset": offset}, f"{ref} was cut at max_chars_per_section; continue the saved text.")

    # What the caller must still check.
    if any(finding.get("tables") for finding in findings):
        note("findings[].tables is a derived layout view from ruling lines (captions, columns, rows inferred, "
             "not verified); the finding text keeps PDF reading order. Compare with the original page before citing.")
    elif any(finding.get("pdf_pages") for finding in findings):
        note("PDF text keeps reading order only: table titles, columns and merged cells are not verified. "
             "Use read_archive view='tables' and the original page before citing table values.")
    if full.get("intent_diagnostics", {}).get("clarification_needed"):
        note("The query meaning is ambiguous; clarify it or add context/must_include/exclude_terms.")
    if handoff.get("verification_required"):
        reasons = ", ".join(handoff.get("reasons", [])[:4])
        basis = ("Ranked with the Decisions API (model judgment, not verification)"
                 if (full.get("decision_api") or {}).get("used") else "Lexical matching only")
        note(basis + (" (" + reasons + ")" if reasons else "")
             + ": read each finding and check it fits the question before citing.")
    if handoff.get("action_hint") and full.get("status") in {"needs_query_refinement", "no_aligned_candidates"}:
        note(handoff["action_hint"])
    for url in list(used) + [url for url in pages if url not in used]:
        page = pages[url]
        if page.get("full_text") is False:
            note(f"Limited text only for {page.get('title') or url} ({page.get('evidence_kind')}).")
        attachments_read = any(row.get("status") in {"read", "cached"} for row in page.get("attachments", []))
        for warning in page.get("warnings", [])[:2] if url in used else []:
            # A short notice body is expected when its attachments were read.
            if not (attachments_read and warning.startswith(_SHORT_BODY_WARNING)):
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
    for page in sorted(full.get("pages", []),
                       key=lambda page: page.get("intent_alignment", {}).get("reason") in _OFF_TOPIC_REASONS):
        parent_reason = page.get("intent_alignment", {}).get("reason")
        for row in page.get("attachments", []):
            if row.get("status") in {"read", "cached"}:
                continue
            item = {"label": row.get("label"), "url": row.get("url"), "type": row.get("type"),
                    "status": row.get("status"), "attachment_of": page["url"]}
            if parent_reason in _OFF_TOPIC_REASONS:
                item["parent_rejected"] = parent_reason
            unread_attachments.append(item)
            if (row.get("url") and row.get("type") != "hwp" and row.get("status") != "unsupported_format"
                    and parent_reason not in _OFF_TOPIC_REASONS):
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
    # A dead end caused by the caller's own scope gets one way out: the same question without it.
    given = arguments.get("urls") or []
    scope = [f"domains {', '.join(arguments['domains'])}"] if arguments.get("domains") else []
    if arguments.get("category") not in (None, "all"):
        scope.append(f"category {arguments['category']}")
    if not findings and given and not full.get("pages"):
        statuses = sorted({row["status"] for row in full.get("failed_urls", [])
                           if row.get("url") in given and row.get("status")})
        call("research_web", _intent_arguments(arguments),
             "None of the given URLs could be read" + (f" ({', '.join(statuses[:3])})" if statuses else "")
             + "; search for the question instead of guessing addresses.")
    elif not findings and (strict := [page for page in full.get("pages", [])
                                      if page.get("intent_alignment", {}).get("missing_must_include")]):
        missing = list(dict.fromkeys(term for page in strict
                                     for term in page["intent_alignment"]["missing_must_include"]))
        kept = [term for term in arguments.get("must_include") or [] if term not in missing]
        retry = {key: value for key, value in _intent_arguments(arguments).items() if key != "must_include"}
        call("research_web", {**retry, **({"must_include": kept} if kept else {}),
                              "urls": [page["url"] for page in strict[:3]]},
             f"Pages were read but lack the must_include wording {', '.join(missing[:4])} (matched as written); "
             "re-read them without it if that exact wording is not essential.")
    elif not findings and scope and not given:
        restriction = " and ".join(scope)
        notes.insert(0, f"Nothing usable was found inside {restriction}.")
        call("research_web", _intent_arguments(arguments),
             f"Nothing usable was found inside {restriction}; repeat across the whole web "
             "and check each source's publisher.")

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
    if full.get("continue"):
        compact["truncated"] = True  # a section was dropped by the full response budget
    # Stay within the same response ceiling; drop the least essential parts first.
    while _size(compact) > RESPONSE_BYTES:
        compact["truncated"] = True
        with_tables = [finding for finding in compact["findings"] if finding.get("tables")]
        if compact.get("unverified_excerpts"):
            compact["unverified_excerpts"].pop()
        elif with_tables:
            with_tables[-1].pop("tables")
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
