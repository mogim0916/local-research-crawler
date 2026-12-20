"""Describe only the evidence delivered in this research response."""

from __future__ import annotations

from .corpus_review_overlay import REVIEWED_EXTRACTION_HOLD
from .discovery import KNOWN_SOURCE_ACTION
from .documents import PDF_QUOTE_HOLD
from .html_encoding import HTML_ENCODING_HOLD
from ._korean_table_lead import table_lead_index
from ._navigation_evidence import text_navigation_only


def add_read_hints(row, total_chars, *, excerpt=False):
    """Reopen the exact extraction at the first character, never at EOF.

    Short excerpts may return extra characters because read_archive has a
    100-character minimum. The exclusive end in char_range still applies.
    A continuation inside a selected section keeps its separate meaning.
    """
    start, end = row["char_range"]
    saved = row["archive_saved"]
    if saved:
        row["read_archive_hint"] = {
            "url": row["url"], "offset": start, "max_chars": max(100, end - start),
            "expected_content_sha256": row["content_sha256"],
        }
    else:
        row.pop("read_archive_hint", None)
    # The section selector supplies a continuation only within the same
    # section. Separate fallback excerpts have no such section boundary.
    if end < total_chars and (row.get("continue") or (excerpt and saved)):
        row["continue"] = {
            "url": row["url"], "offset": end, "reader": "read_archive" if saved else "source_url",
            **({"expected_content_sha256": row["content_sha256"]} if saved else {}),
        }
    elif "continue" in row:
        row["continue"] = None


def _section_kind(row, page):
    kind = row.get("evidence_kind")
    # A literal metadata observation is still metadata even with strong
    # lexical overlap. Records are also distinct from authored body text.
    if row.get("quote_omission_reason") in {"incomplete_sentence", "heading_only_match"}:
        return "weak_sections"
    if kind in {"metadata_observation", "structured_record"}:
        return kind
    alignment = row.get("intent_alignment", {})
    document = page.get("intent_alignment", {})
    if (kind in {"source_passages", "limited_text"}
            and document.get("support_level") in {"strong", "moderate"}
            and alignment.get("level") in {"strong", "medium"}
            and alignment.get("document_level") in {"strong", "medium"}
            and not row.get("unconfirmed_scope")):
        return kind
    return "weak_sections"


def _can_follow(row):
    return (row.get("url") and not row.get("read_attempted") and not row.get("fetched")
            and not row.get("followup_blocked_reason") and not row.get("snippet_omission_reason")
            and row.get("intent_alignment", {}).get("scope_fit") != "mismatch")


def _followup_index(result, handoff):
    if handoff.get("followup_candidates_count"):
        for index, row in enumerate(result["candidates"]):
            if _can_follow(row):
                return index
    return None


def _has_archive_cursor(result, handoff):
    cursor = result.get("continue") or {}
    return bool(cursor.get("reader") == "read_archive" and cursor.get("url")
                and cursor.get("offset") is not None and handoff.get("continue_content_sha256"))


def _project_tools(result, handoff, weak_lead):
    """Narrow the proposed tools as rows disappear. Keep pool totals and warnings intact."""
    tools = handoff.get("suggested_next_tools")
    if not tools:
        return
    pages = result["pages"]
    hidden = set()
    if not any(page.get("read_document_hint", {}).get("url_or_path") for page in pages):
        hidden.add("parse_document")
    # A hashed cursor can outlive its page when an entire passage is omitted.
    if not _has_archive_cursor(result, handoff) and not any(
            page.get("archive_saved") and page.get("read_archive_hint", {}).get("url") for page in pages):
        hidden.add("read_archive")
    # The weak-source fallback is only offered for a fully attempted pool.
    if _followup_index(result, handoff) is None and (handoff.get("unread_candidates_count") or not weak_lead):
        hidden.add("scrape_url")
        if not handoff.get("scope_retry") and "discovery_failed" not in handoff.get("reasons", ()):
            hidden.add("research_web")
    handoff["suggested_next_tools"] = [tool for tool in tools if tool not in hidden]


def _next_step(result, diagnostics, handoff):
    """Choose at most one usable lead, never interpolate source-supplied text."""
    if diagnostics.get("clarification_needed") or diagnostics.get("context_needed"):
        return "clarify", "ask which source conditions or meaning the user intends."
    for index, row in enumerate(result["sections"]):
        if row.get("sentence_char_range") and row.get("read_archive_hint"):
            start, end = row["sentence_char_range"]
            size = min(40000, max(100, end - start))
            return "read_archive", (
                "check the whole sentence with read_archive using url and expected_content_sha256 "
                f"from sections[{index}].read_archive_hint, offset={start} and max_chars={size}. "
                "Keep the hash and follow next_offset until sentence_char_range is covered. "
                "Use only the characters within that range.")
    if _has_archive_cursor(result, handoff):
        return "read_archive", (
            "read the omitted passage once with read_archive at continue.url and continue.offset "
            "using continue_content_sha256 as expected_content_sha256.")
    for field in ("sections", "unverified_excerpts"):
        for index, row in enumerate(result.get(field, ())):
            if (row.get("continue") or {}).get("reader") == "read_archive":
                return "read_archive", ("use read_archive once with url, offset and expected_content_sha256 "
                                        f"from {field}[{index}].continue.")
    for index, page in enumerate(result.get("pages", ())):
        if (page.get("read_document_hint") or {}).get("url_or_path"):
            # Held PDF text was captured but withheld from automatic quotes.
            return "parse_document", (f"use parse_document once with pages[{index}].read_document_hint, "
                                      "then compare its text with the rendered PDF before citing.")
    if (index := _followup_index(result, handoff)) is not None:
        table = table_lead_index(result, result["candidates"][index])
        if table is not None and _can_follow(result["candidates"][table]):
            no_save = "" if result["pages"][0]["archive_saved"] else ", save_to_archive=False"
            return "research_web", (
                "if another read is allowed, use research_web once with the original query, "
                f"urls=[candidates[{table}].url], max_pages=1{no_save}. "
                "Verify the publisher, row, column and unit in the source.")
        return "scrape_url", f"use scrape_url once on candidates[{index}].url."
    if "discovery_failed" in handoff.get("reasons", ()):
        return "research_web", KNOWN_SOURCE_ACTION
    if handoff.get("scope_retry") and not result.get("sections") and not result.get("candidates"):
        return "research_web", ("retry research_web once with category='all' and without domains, "
                                "unless the user asked for that scope.")
    for index, page in enumerate(result.get("pages", ())):
        for position, link in enumerate(page.get("document_links", ())):
            if link.get("content_read") is False and link.get("url"):
                return "parse_document", (
                    "if relevant and saving is allowed, use parse_document once with url_or_path from "
                    f"pages[{index}].document_links[{position}].url. The link is unread. Verify the document first.")
    return "disclose_limits", "state the gaps and stop without repeating the request."


def update_action(result):
    diagnostics = result["intent_diagnostics"]
    handoff = diagnostics["caller_handoff"]
    if diagnostics.get("query_refinement_required"):
        # Provider-specific advice is already present. No query was sent.
        handoff["next_if_needed"] = "refine_query"
        return
    step, instruction = _next_step(result, diagnostics, handoff)
    handoff["next_if_needed"] = step
    if step in {"parse_document", "research_web"} and step not in handoff["suggested_next_tools"]:
        handoff["suggested_next_tools"] = [*handoff["suggested_next_tools"], step]
    counts = handoff["evidence_counts"]
    notices = []
    if PDF_QUOTE_HOLD in result["warnings"]:
        notices.append("PDF quotes require checking the rendered original.")
    if HTML_ENCODING_HOLD in result["warnings"]:
        notices.append("Withhold quotes with uncertain decoding.")
    if REVIEWED_EXTRACTION_HOLD in result["warnings"]:
        notices.append("Do not quote text withheld after source review.")
    if any(row.get("quote_omission_reason") == "incomplete_sentence" for row in result["sections"]):
        notices.append("Do not draw conclusions from an incomplete sentence.")
    if counts["weak_sections"] or counts["unverified_excerpts"]:
        notices.append("Treat weak sections and unverified excerpts as leads only.")
    if "navigation_only" in handoff.get("reasons", ()):
        notices.append("Navigation labels describe the index only. They cannot verify linked content.")
    if counts["structured_record"] or counts["metadata_observation"]:
        notices.append("Label records and metadata as such.")
    if counts["limited_text"]:
        notices.append("Disclose partial text coverage.")
    if "decision_section_filter" in handoff.get("reasons", ()):
        notices.append("Candidate passages were withheld by relevance verification.")
    if "decision_unassessed" in handoff.get("reasons", ()):
        notices.append("Merged page content changed after relevance verification; re-check the returned passage directly.")
    if counts["candidate_metadata"]:
        notices.append("Candidates are metadata only.")
    visible = {(row["content_sha256"], row["url"]) for row in result["sections"]}
    if len(visible) > len({digest for digest, _ in visible}):
        notices.append("Do not count URLs with identical extracted text as independent sources.")
    if step == "clarify":
        notices.append("Before citing, " + instruction)
    elif counts["metadata_observation"] and all(row.get("navigation_only") for row in result["sections"]):
        notices.append("If the visible labels answer the navigation request, give their source URL and stop."
                       " Otherwise " + instruction)
    elif len(result["sections"]) > counts["weak_sections"]:
        # Keep follow-up instructions and all evidence-specific notices intact.
        if (step == "disclose_limits" and "response_byte_limit" in result["warnings"]
                and any(page.get("read_archive_hint", {}).get("expected_content_sha256")
                        for page in result["pages"])):
            notices.append("Check scope/limits. Cite supporting section URLs or note gaps. Stop.")
        else:
            notices.append("Check scope and limits. If supported by returned sections, cite their URLs and stop."
                           " Otherwise " + instruction)
    elif result["sections"]:
        notices.append(instruction[0].upper() + instruction[1:])
    else:
        notices.append("No sections delivered. " + instruction[0].upper() + instruction[1:])
    handoff["action_hint"] = " ".join(notices)


def _classify_navigation(result, pages, handoff):
    """Project source roles once, before the response budget measures row bytes."""
    for page in pages.values():
        if page.get("intent_alignment", {}).get("navigation_only"):
            page["evidence_kind"] = "metadata_observation"
    if result.get("status") == "ok" and pages and all(
            page.get("evidence_kind") == "metadata_observation" for page in pages.values()):
        result["status"] = "metadata_only"
    for row in result["sections"]:
        page = pages[row["url"], row["content_sha256"]]
        # An explicit directory request can return an index from an otherwise
        # substantive document. Keep those labels distinct from its prose.
        if page.get("intent_alignment", {}).get("navigation_only") or (
                row.get("evidence_kind") in {"source_passages", "limited_text"}
                and not row.get("table_count") and not row.get("code_count")
                and text_navigation_only(row.get("text", ""), heading=(row.get("heading_path") or [""])[-1])):
            row.update(evidence_kind="metadata_observation", navigation_only=True)
            reasons = handoff.setdefault("reasons", [])
            if "navigation_only" not in reasons:
                reasons.append("navigation_only")


def project_handoff(result, *, weak_lead=False):
    """Keep section classes exclusive and visible rows separate from totals."""
    diagnostics = result["intent_diagnostics"]
    handoff = diagnostics["caller_handoff"]
    pages = {(page["url"], page["content_sha256"]): page for page in result["pages"]}
    if not handoff.get("evidence_counts"):
        _classify_navigation(result, pages, handoff)
    if result.get("status") in {"ok", "metadata_only"} and result["sections"] and all(
            row.get("quote_omission_reason") in {"incomplete_sentence", "heading_only_match"}
            for row in result["sections"]):
        result["status"] = "partial"
    counts = dict.fromkeys(("source_passages", "limited_text", "structured_record",
                           "metadata_observation", "weak_sections"), 0)
    for row in result["sections"]:
        counts[_section_kind(row, pages[row["url"], row["content_sha256"]])] += 1
    counts.update(
        unverified_excerpts=len(result.get("unverified_excerpts", ())),
        held_pages=sum(page.get("section_omission_reason") in {PDF_QUOTE_HOLD, HTML_ENCODING_HOLD, REVIEWED_EXTRACTION_HOLD}
                       for page in result["pages"]),
        candidate_metadata=len(result["candidates"]),
        unread_candidates=sum(not row.get("read_attempted") for row in result["candidates"]),
        failed_urls=len(result["failed_urls"]),
    )
    handoff["evidence_counts"] = counts
    limits = result["limits"]
    omitted = {key: count for key, count in (
        ("sections", limits["sections_total"] - len(result["sections"])),
        ("pages", limits.get("pages_total", len(result["pages"])) - len(result["pages"])),
        ("candidates", diagnostics.get("candidate_filter", {}).get("total", len(result["candidates"]))
         - counts["candidate_metadata"]),
        ("failed_urls", limits.get("failed_urls_total", counts["failed_urls"]) - counts["failed_urls"]),
        ("rejected_pages", limits.get("rejected_pages_total", len(result["rejected_pages"]))
         - len(result["rejected_pages"])),
        ("unverified_excerpts", limits["unverified_excerpts_omitted_count"]),
    ) if count}
    if omitted:
        handoff["omitted"] = omitted
    else:
        handoff.pop("omitted", None)
    _project_tools(result, handoff, weak_lead)
    update_action(result)
