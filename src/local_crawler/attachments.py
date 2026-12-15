"""Bounded notice → attachment follow-up for research_web.

Many institutional notices say only "see the attached file": the requested
department, table or figure lives in a PDF/HWPX/DOCX attachment. These helpers
choose which literal attachment links of an already-read HTML page are worth a
bounded follow-up read. They never evaluate scripts, assemble URLs, widen the
read scope or certify that an attachment is the latest or correct edition.
"""
from __future__ import annotations

import re

from .query_intent import evaluate_document_alignment

# Formats with a parser. Legacy HWP is listed but never fetched.
READABLE_TYPES = ("pdf", "hwpx", "docx", "epub", "download")
ATTACHMENT_TYPES = (*READABLE_TYPES, "hwp")
MAX_LISTED = 12
SHORT_NOTICE_CHARS = 1500
# Rejections that a related attachment cannot overturn by inheriting context.
_HARD_REASONS = {"excluded_by_intent", "topical_denial_conflict", "missing_must_include"}
_SOFT_REASONS = {"partial_term_only", "metadata_only_match", "unverified_bare_context"}
_LEVEL_RANK = {"mismatch": 0, "weak": 1, "medium": 2, "strong": 3}
# "The details are in the attached/downloadable file" in the languages a notice is often in.
_ATTACHMENT_CUE = re.compile(
    r"첨부|붙임|별첨|내려받|다운로드|attach|download|appendix|annex|enclos|supplementa|"
    r"添付|附件|附檔|下载|下載|ダウンロード|anhang|herunterlad|pièce jointe|télécharg|adjunt|descarg",
    re.I)


def _fold(value: str) -> str:
    return re.sub(r"\s+", "", str(value or "")).casefold()


def attachment_candidates(page: dict) -> list[dict]:
    """Literal attachment links of one HTML capture, in document order."""
    if not str(page.get("representation") or "").startswith("html"):
        return []
    rows, seen = [], set()
    for resource in page.get("resources") or []:
        kind = resource.get("type")
        url = resource.get("url")
        if kind not in ATTACHMENT_TYPES or not isinstance(url, str):
            continue
        url = url.split("#", 1)[0]
        if url in seen:
            continue
        seen.add(url)
        row = {"url": url, "label": str(resource.get("label") or "")[:300], "type": kind,
               "format_verified": False}
        if kind == "hwp":
            row["status"] = "unsupported_format"
        rows.append(row)
    for item in page.get("download_links") or []:
        url = str(item.get("url") or "").split("#", 1)[0]
        if url and url not in seen:
            seen.add(url)
            rows.append({"url": url, "label": str(item.get("label") or "")[:300], "type": "download",
                         "format_verified": False})
    for item in page.get("unresolved_resources") or []:
        rows.append({"url": None, "label": str(item.get("label") or "")[:300], "type": "script_link",
                     "status": "script_link_unresolved", "format_verified": False})
    return rows[:MAX_LISTED]


def _terms(plan) -> list[str]:
    return list(dict.fromkeys([*plan.core_terms, *plan.must_include, *plan.context_terms]))


def label_terms(row: dict, plan) -> list[str]:
    label = _fold(row.get("label"))
    return [term for term in _terms(plan) if _fold(term) and _fold(term) in label]


def rank_attachments(rows: list[dict], plan) -> list[dict]:
    """Label term overlap first, then readable formats, then document order."""
    order = {kind: index for index, kind in enumerate(("pdf", "hwpx", "docx", "epub", "download"))}
    indexed = list(enumerate(rows))
    indexed.sort(key=lambda item: (-len(label_terms(item[1], plan)), order.get(item[1]["type"], 9), item[0]))
    return [row for _, row in indexed]


def follow_reason(page: dict, alignment: dict, rows: list[dict], plan) -> str | None:
    """Why the attachments of a partially matching notice should be read, or None."""
    readable = [row for row in rows if row["type"] in READABLE_TYPES and row.get("url") and not row.get("status")]
    if not readable or alignment.get("reason") in {"excluded_by_intent", "topical_denial_conflict"}:
        return None
    matched = alignment.get("matched_terms") or alignment.get("positive_context_terms")
    if not matched:
        return None
    if alignment.get("missing_must_include"):
        return "notice_missing_must_include"
    if alignment.get("missing_terms"):
        return "notice_missing_terms"
    body = str(page.get("markdown") or "")
    if len(body) <= SHORT_NOTICE_CHARS and (_ATTACHMENT_CUE.search(body)
                                            or any(label_terms(row, plan) for row in readable)):
        return "short_notice_with_attachment"
    return None


def record_alignment(record: dict, plan, evaluate=evaluate_document_alignment) -> dict:
    """Evaluate an attachment with its notice's title as disclosed inherited context.

    The attachment's own alignment wins unless it lacks only topic context that
    the linking notice supplies. Essential terms (must_include) and exclusions
    are always judged on the attachment's own text.
    """
    page = record["page"]
    own = evaluate(page, plan)
    parent = record.get("attachment_of")
    if not parent or own["reason"] in _HARD_REASONS or own["missing_must_include"]:
        return own
    if own["eligible"] and own["level"] == "strong":
        return own
    view = dict(page)
    view["title"] = " — ".join(filter(None, [parent.get("title"), parent.get("label"), page.get("title")]))
    inherited = evaluate(view, plan)
    if (not inherited["eligible"] or inherited["reason"] in _HARD_REASONS or inherited["missing_must_include"]
            or (_LEVEL_RANK[inherited["level"]], len(inherited["matched_terms"]))
            <= (_LEVEL_RANK[own["level"]], len(own["matched_terms"]))
            or (not own["eligible"] and own["reason"] not in _SOFT_REASONS)):
        return own
    inherited["context_inherited_from"] = {
        "url": parent["url"], "basis": "attachment_of_notice",
        "inherited_terms": [term for term in inherited["matched_terms"] if term not in own["matched_terms"]],
        "own_level": own["level"], "own_reason": own["reason"],
        "note": "Topic terms came from the linking notice's title; the attachment's own text was not changed."}
    return inherited
