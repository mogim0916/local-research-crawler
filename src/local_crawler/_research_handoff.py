"""Describe only the evidence delivered in this research response."""

from __future__ import annotations

import re
from unicodedata import normalize
from urllib.parse import unquote, urlsplit

from ._korean_institution import _CAUTION, _GENERIC, _SEPARATOR, _SOURCE, _mentions
from ._query_scope import scope_labels
from ._preserved_table import MEASUREMENT_QUESTION
from .query_formulation import _KOREAN_REQUEST, _QUOTES
from .corpus_review_overlay import REVIEWED_EXTRACTION_HOLD
from .discovery import KNOWN_SOURCE_ACTION
from .documents import PDF_QUOTE_HOLD
from .html_encoding import HTML_ENCODING_HOLD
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


_MEASUREMENT_PREFIX = re.compile(
    r"([가-힣]+) 자료에서 ([가-힣]{2,20})의 ([가-힣]{2,20}) ([가-힣]{2,20})[은는이가]"
)


def _labels(row):
    return [part.strip() for part in _SEPARATOR.split(normalize("NFC", row.get("title") or ""))]


def _conflicting_title(text, name):
    return (_CAUTION.search(text) or _QUOTES.search(text)
            or any((other := _SOURCE.match(w)) and other[1] != name for w in re.findall("[가-힣]+", text)))


def _weak_measurement(result):
    diagnostics = result["intent_diagnostics"]
    handoff = diagnostics["caller_handoff"]
    if (handoff["evidence_counts"]["weak_sections"] != 1 or len(result["sections"]) != 1
            or len(result["pages"]) != 1 or handoff.get("omitted") or handoff.get("recovery")
            or set(handoff.get("reasons", ())) - {"partial_term_coverage"}
            or result.get("warnings") or result.get("rejected_pages") or result.get("unverified_excerpts")
            or result["limits"].get("limits_reached") != ["page_selection_limit"]):
        return None
    # Explicit context, constraints, source scopes and quotes change plan
    # clarity. Category filters also change the provider's effective query.
    plan = diagnostics.get("query_plan", {})
    route = result["routing"]
    discovery = result["discovery"]
    attempts = discovery.get("attempts", [])
    query = _KOREAN_REQUEST.sub("", result["query"]).strip()
    if (plan.get("clarity") != "multi_term" or plan.get("profile_aliases") or result.get("decision_api")
            or route["mode"] != "web_discovery" or route["sources_requested"] != ["web"] or route["scope"]
            or (route["language_hint"] or "ko").lower() not in {"ko", "ko-kr"}
            or discovery.get("completeness") != "complete" or len(attempts) != 1
            or attempts[0].get("outcome") != "ok" or attempts[0].get("retry_after_s")
            or attempts[0].get("effective_query") != query):
        return None
    query = normalize("NFC", query)
    measurement = MEASUREMENT_QUESTION.fullmatch(query)
    request = measurement and _MEASUREMENT_PREFIX.fullmatch(measurement[1])
    if (not request or not _SOURCE.fullmatch(request[1]) or _CAUTION.search(query)
            or any(scope_labels(query)) or any(_SOURCE.match(w) for w in request.groups()[1:])):
        return None
    return request.groups()


def _related_table(row, origin, labels, text):
    url = urlsplit(row["url"])
    if (url.scheme != origin.scheme or url.netloc != origin.netloc or url.query
            or url.path in ("/", origin.path) or "//" in unquote(url.path)):
        return False
    heading, *trail = _labels(row)
    caption = normalize("NFC", row["snippet"])
    shared = set(trail) & labels
    # A common site footer is insufficient. A shared category must reappear
    # in the caption and the group being tabulated in both heading and prose.
    if (len(shared) < 2 or not shared.intersection(caption.split())
            or not heading.endswith(("량", "값", "수치", "측정치", "통계", "지표", "제원"))):
        return False
    groups = set(re.findall(r"(?<!\w)([가-힣]{2,20}) +표[Ⅰ-Ⅻ0-9]*(?!\w)", caption))
    if len(groups) != 1:
        return False
    group, = groups
    return (group not in _GENERIC and group not in shared and _mentions(text, group)
            and re.search(rf"(?<!\w){group}(?:들)?의?(?!\w)", heading))


def table_lead_index(result, home):
    """Only replace a homepage suggestion after one weak, unscoped web read."""
    if not (request := _weak_measurement(result)):
        return None
    name, subject, topic, field = request
    page, section = result["pages"][0], result["sections"][0]
    origin = urlsplit(page["url"])
    if any(f["status"] != "http_404" or urlsplit(f["url"]).netloc == origin.netloc
           for f in result["failed_urls"]):
        return None
    # The exact homepage name and institutional namespace constrain the lead.
    # They do not certify ownership, and sibling hosts cannot supply the table.
    domain = re.fullmatch(r"(?:[a-z0-9-]+\.)?([a-z0-9-]+\.(?:go|ac|re)\.kr)", origin.netloc)
    if (not domain or origin.scheme != "https" or page["requested_url"] != page["url"]
            or page["url"] != page["final_url"]
            or home["url"] not in {f"https://{domain[1]}/", f"https://www.{domain[1]}/"}
            or set(_labels(home)) not in ({name}, {name, domain[1].split(".")[0].upper()})
            or not _mentions(normalize("NFC", home["snippet"]), name)):
        return None
    text = normalize("NFC", section["text"])
    heading, *trail = _labels(page)
    labels = set(trail) - _GENERIC - {""}
    if (subject not in labels or not _mentions(heading, subject) or _conflicting_title(" ".join([heading, *trail]), name)
            or section["evidence_kind"] != "source_passages"
            or section.get("quote_omission_reason") or section.get("unconfirmed_scope") or section.get("truncated")
            or not {subject + "의", topic} <= set(page["intent_alignment"].get("positive_body_terms", ()))
            or not re.search(rf"(?<!\w){subject}의 (?:[^.!?\n]{{1,100}} )?{topic} ?{field}[은는이가과와라]?(?!\w)", text)):
        return None
    found = [i for i, row in enumerate(result["candidates"])
             if not row.get("read_attempted") and _related_table(row, origin, labels, text)]
    if len(found) != 1:
        return None
    for row in (home, result["candidates"][found[0]]):
        meta = normalize("NFC", row["title"] + "\n" + row["snippet"])
        alignment = row["intent_alignment"]
        if (row.get("title_generated") or row["source_engine"] not in {"ddgs", "searxng"}
                or _conflicting_title(meta, name)
                or not alignment["eligible"] or alignment["denied_only_terms"] or alignment["contrastive_mention"]):
            return None
    return found[0]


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
