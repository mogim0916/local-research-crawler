"""Compact archive-tool responses without changing saved pages or review evidence."""

from __future__ import annotations

import copy
import hashlib
import json
import re

from .corpus_review_overlay import REVIEWED_EXTRACTION_HOLD, has_reviewed_extraction_hold
from .document_formats import is_pdf_extraction
from .documents import PDF_EXTRACTED_UNVERIFIED, PDF_QUOTE_HOLD
from .html_encoding import HTML_ENCODING_HOLD, encoding_held
from .html_facts import MAX_DIRECTIVES, MAX_VALUE_CHARS, robots_directives


ARCHIVE_RESPONSE_MAX_BYTES = 48 * 1024
ARCHIVE_SHA256_PATTERN = r"^[0-9a-f]{64}$"
_HEAD_BYTES = 6 * 1024
_HEAD_CONTENT_BYTES = 5 * 1024
_CITATION_FIELDS = (
    "url", "title", "engine", "cached", "authors", "published_at", "year", "document_date",
    "identifiers", "capture_id",
)
_BODY_FIELDS = (
    "final_url", "canonical_url", "doi", "pmid", "pmcid", "publisher", "journal", "volume", "issue",
    "page_count", "chapter_count", "coverage", "page_window", "chapter_window", "next_pages", "next_chapters",
    "original", "fetched_at", "encoding", "reprocessed_at", "raw_sha256", "extraction_revision_sha256",
    "acquisition_source", "api_source_url", "identity_provenance", "source_provenance",
    "title_provenance", "author_provenance", "date_provenance", "date_precision", "access_provenance",
    "year_provenance", "bibliographic_source", "bibliographic_link", "bibliographic_conflicts",
    "bibliographic_identity", "bibliographic_provenance", "publication_date_provenance",
    "license", "license_url", "license_provenance", "permissions", "body_text_chars",
    "body_paragraph_count", "body_source_paragraph_count", "body_prose_segment_count", "body_hash",
    "body_prose_hash", "body_text_provenance", "body_paragraph_count_provenance",
)
_SIGNAL_FIELDS = (
    "full_text", "body_present", "body_usable", "metadata_only", "is_retracted", "retracted",
    "content_scope", "body_presence", "extraction_status", "extraction_scope", "retraction_status",
    "publication_status", "publication_role", "publication_type", "work_type", "article_type",
    "body_usable_reasons", "quote_eligible", "quote_omission_reason",
)
_QUALITY_PRIORITY = (
    "body_usable", "status", "source_reviewed", "model_reviewed",
    "full_text_body_present", "method", "visual_content_verified", "visual_content_preserved",
    "math_layout_verified", "bibliographic_metadata_verified", "body_usable_reasons",
)
_COLLECTION_COUNTS = {
    "authors": "author_count", "sections": "section_count", "references": "reference_count",
    "tables": "table_count", "figures": "figure_count", "math": "math_count", "images": "image_count",
    "resources": "resource_count", "links": "link_count", "source_links": "source_link_count",
    "source_assets": "source_asset_count", "warnings": "warnings_count",
    "publication_status_claims": "publication_status_claims_count",
    "publication_update_relations": "publication_update_relations_count",
}
_JSON = json.JSONEncoder(ensure_ascii=False, allow_nan=False, separators=(",", ":"))
_POINTER_ESCAPE = re.compile(r"~[01]")
_INVALID_POINTER_ESCAPE = re.compile(r"~(?![01])")
_ARRAY_INDEX = re.compile(r"0|[1-9][0-9]*")
_RETRACTION_LABELS = {
    "retraction", "retracted", "retraction_notice", "retracted publication", "retraction of publication",
    "partial_retraction", "retractionin", "retractionof", "withdrawal", "withdrawn",
}
_OTHER_PUBLICATION_LABELS = {
    "addendum", "clarification", "corrected", "correction", "correction_notice", "erratum",
    "expression-of-concern", "expression_of_concern", "expression of concern", "removal",
    "reinstatement", "update", "updated",
}


def _size(value: object) -> int:
    return len(_JSON.encode(value).encode("utf-8"))


def _put_if_fits(target: dict, key: str, value: object, budget: int) -> bool:
    if isinstance(value, (str, list, dict)) and len(value) > budget:
        return False
    if _size(target | {key: value}) > budget:
        return False
    target[key] = copy.deepcopy(value)
    return True


def _put_if_fits_sized(target: dict, key: str, value: object, budget: int, cur_size: int) -> int | None:
    if isinstance(value, (str, list, dict)) and len(value) > budget:
        return None
    if key in target:
        new_size = _size(target | {key: value})
    else:
        val_bytes = _size(value)
        if val_bytes > budget:
            return None
        key_bytes = _size(key)
        new_size = cur_size + (0 if not target else 1) + key_bytes + 1 + val_bytes
    if new_size > budget:
        return None
    target[key] = copy.deepcopy(value)
    return new_size


def _pointer_token(key: str) -> str:
    return key.replace("~", "~0").replace("/", "~1")


def _field_value(page: dict, field: str) -> object:
    if not field:
        return page  # The empty JSON Pointer selects the complete stored object.
    if field.startswith("/"):
        if _INVALID_POINTER_ESCAPE.search(field):
            raise ValueError("Invalid archive field pointer. Escape '~' as ~0 and '/' within keys as ~1.")
        tokens = [_POINTER_ESCAPE.sub(lambda match: "~" if match[0] == "~0" else "/", token)
                  for token in field[1:].split("/")]
    else:
        tokens = [field]
    value: object = page
    for token in tokens:
        if isinstance(value, dict) and token in value:
            value = value[token]
        elif (isinstance(value, list) and _ARRAY_INDEX.fullmatch(token)
              and len(token) <= len(str(len(value))) and int(token) < len(value)):
            value = value[int(token)]
        else:
            raise ValueError(f"Archive field does not exist: {field!r}")
    return value


def _publication_signals(page: dict) -> dict:
    claims = page.get("publication_status_claims") or []
    records = [item for key in ("publication_status_claims", "publication_update_relations", "publication_dates")
               for item in (page.get(key) or []) if isinstance(item, dict)]
    sources = [page, page.get("source_provenance") or {}, *records]
    labels = {value.casefold() for source in sources if isinstance(source, dict)
              for key in ("type", "article_type", "publication_role", "publication_status", "date_type", "value")
              if isinstance(value := source.get(key), str)}
    signals = {}
    if retraction_labels := labels & _RETRACTION_LABELS:
        # A notice or an update relation does not by itself establish article status.
        signals["retraction_related_labels"] = sorted(retraction_labels)
    if other_labels := labels & _OTHER_PUBLICATION_LABELS:
        signals["other_update_labels"] = sorted(other_labels)
    for value, key in ((True, "retraction_claim_present"), (False, "non_retraction_claim_present")):
        if any(isinstance(claim, dict) and claim.get("is_retracted") is value for claim in claims):
            signals[key] = True
    return signals


def text_quote_hold(page: dict) -> str | None:
    """Return an explicit text hold. Metadata-only records and warnings can still be useful."""
    if encoding_held(page):
        return HTML_ENCODING_HOLD
    if has_reviewed_extraction_hold(page):
        return REVIEWED_EXTRACTION_HOLD
    return None


def _archive_robots(values: object) -> set[str]:
    """A truncated or malformed declaration cannot grant permission to quote."""
    if values is None:
        return set()
    if isinstance(values, str):
        values = (values,)
    if not isinstance(values, (list, tuple, set, frozenset)) or len(values) > MAX_DIRECTIVES:
        return {"nosnippet"}
    rules: set[str] = set()
    for raw in values:
        if not isinstance(raw, str) or len(raw) >= MAX_VALUE_CHARS:
            return {"nosnippet"}
        rules.update(robots_directives([raw], for_quote=True))
        rules.update(re.split(r"[,\s]+", raw.strip().lower()))
        if len(rules) > MAX_DIRECTIVES:
            return {"nosnippet"}
    return rules


def source_quote_restricted(page: dict) -> bool:
    """Check source restrictions on the full record before reducing it to a compact view."""
    rules: set[str] = set()
    for record in (page, page.get("crawl_read", {})):
        if not isinstance(record, dict):
            return True
        for info in (record, record.get("quality", {}), record.get("metadata", {}), record.get("source_limits", {})):
            if not isinstance(info, dict):
                return True
            if (any(info.get(key) for key in ("metadata_only", "restricted", "blocked", "hidden", "stale",
                                              "paywall", "paywalled", "challenge", "login_required", "ocr", "quote_hold",
                                              "navigation_only", "quote_omission_reason", "historical_source"))
                    or any(info.get(key, True) is not True for key in ("full_text", "body_usable", "quote_eligible"))
                    or info.get("content_kind") in {"metadata_observation", "metadata_only", "collection_record"}):
                return True
            # crawl_read uses 'robots'. Older records may store a list or a combined string.
            for field in ("robots", "robots_directives"):
                if field not in info:
                    continue
                rules.update(_archive_robots(info[field]))
                if len(rules) > MAX_DIRECTIVES or "nosnippet" in rules:
                    return True
    return False


def _quality_summary(quality: dict) -> dict:
    summary: dict = {}
    cur_size = 2
    findings = quality.get("reviewed_extraction_findings") or []
    if (REVIEWED_EXTRACTION_HOLD in (quality.get("body_usable_reasons") or [])
            or any(isinstance(finding, dict) and finding.get("decision") == "hold_extraction"
                   for finding in findings)):
        summary["reviewed_extraction_hold_present"] = True
        cur_size = _size(summary)
    for key in dict.fromkeys((*_QUALITY_PRIORITY, *quality)):
        if key not in quality:
            continue
        value = quality[key]
        if isinstance(value, (dict, list)) and key != "body_usable_reasons":
            new_size = _put_if_fits_sized(summary, f"{key}_count", len(value), 1536, cur_size)
        else:
            new_size = _put_if_fits_sized(summary, key, value, 1536, cur_size)
        if new_size is not None:
            cur_size = new_size
    return summary


def _warning_excerpt(warnings: list, quality: object) -> list:
    findings = (quality.get("reviewed_extraction_findings") or []) if isinstance(quality, dict) else []
    review_reasons = {reason for finding in findings if isinstance(finding, dict)
                      and isinstance(reason := finding.get("reason"), str)}
    order = sorted(range(len(warnings)), key=lambda index: not (
        isinstance(warnings[index], str) and warnings[index] in review_reasons))
    indices = []
    excerpt: list = []
    cur_size = 2
    for index in order:
        warning = warnings[index]
        if isinstance(warning, str) and len(warning) > 1024:
            continue
        item_bytes = _size(warning)
        new_size = cur_size + (item_bytes if not excerpt else 1 + item_bytes)
        if new_size <= 1024:
            excerpt.append(warning)
            indices.append(index)
            cur_size = new_size
    return [warnings[index] for index in sorted(indices)]


def archive_body_metadata(page: dict) -> tuple[dict, list[str]]:
    """Build the bounded citation and warning metadata without hashing the body."""
    try:
        return _body_metadata(page)
    except (TypeError, ValueError, AttributeError, KeyError, RecursionError, OverflowError):
        # Corrupt stored data must fail as an ordinary unreadable archive view.
        # Do not expose raw metadata or silently omit publication/quality holds.
        raise ValueError("보관한 자료의 인용 정보나 품질 경고를 읽을 수 없습니다.") from None


def _body_metadata(page: dict) -> tuple[dict, list[str]]:
    header: dict = {"view": "body"}
    partial_paths: list[str] = []
    if signals := _publication_signals(page):
        header["publication_signals"] = signals
    cur_size = _size(header)
    for key in _SIGNAL_FIELDS:
        if key in page:
            new_size = _put_if_fits_sized(header, key, page[key], 1536, cur_size)
            if new_size is not None:
                cur_size = new_size
    if is_pdf_extraction(page):
        header.update(extraction_status=PDF_EXTRACTED_UNVERIFIED, quote_eligible=False,
                      quote_omission_reason=PDF_QUOTE_HOLD)
        cur_size = _size(header)
    elif hold := text_quote_hold(page):
        header.update(quote_eligible=False, quote_omission_reason=hold)
        cur_size = _size(header)
    elif source_quote_restricted(page):
        # The same text digest can outlive its permission to quote. Never trim this signal.
        header["quote_eligible"] = False
        header.setdefault("quote_omission_reason", "source_quote_hold")
        cur_size = _size(header)
    if isinstance(page.get("quality"), dict):
        quality = _quality_summary(page["quality"])
        new_size = _put_if_fits_sized(header, "quality", quality, _HEAD_CONTENT_BYTES, cur_size)
        if new_size is not None:
            cur_size = new_size
        if quality != page["quality"]:
            partial_paths.extend(f"/quality/{_pointer_token(key)}" for key, value in page["quality"].items()
                                 if key not in quality or quality[key] != value)
    warnings = page.get("warnings")
    if isinstance(warnings, list):
        excerpt = _warning_excerpt(warnings, page.get("quality"))
        new_size = _put_if_fits_sized(header, "warnings", excerpt, _HEAD_CONTENT_BYTES, cur_size)
        if new_size is not None:
            cur_size = new_size
        if excerpt != warnings:
            partial_paths.append("/warnings")
        if len(excerpt) < len(warnings):
            header["warnings_truncated"] = True
            cur_size = _size(header)
    for key in _CITATION_FIELDS:
        if key in page:
            new_size = _put_if_fits_sized(header, key, page[key], _HEAD_CONTENT_BYTES, cur_size)
            if new_size is not None:
                cur_size = new_size
    for field, count_key in _COLLECTION_COUNTS.items():
        value = page.get(field)
        count = page.get(count_key, len(value) if isinstance(value, list) else None)
        if type(count) is int:
            new_size = _put_if_fits_sized(header, count_key, count, _HEAD_CONTENT_BYTES, cur_size)
            if new_size is not None:
                cur_size = new_size
        truncated_key = f"{field}_truncated"
        if type(page.get(truncated_key)) is bool and truncated_key not in header:
            new_size = _put_if_fits_sized(header, truncated_key, page[truncated_key], _HEAD_CONTENT_BYTES, cur_size)
            if new_size is not None:
                cur_size = new_size
    for key in _BODY_FIELDS:
        if key in page:
            new_size = _put_if_fits_sized(header, key, page[key], _HEAD_CONTENT_BYTES, cur_size)
            if new_size is not None:
                cur_size = new_size

    return header, partial_paths


def _body_header(page: dict, expected_content_sha256: str | None = None) -> dict:
    # Verify the same snapshot we slice, before inspecting any requested field
    # or unit. Stored digests may refer to a raw capture or an older extraction.
    if expected_content_sha256 is not None and (
        not isinstance(expected_content_sha256, str)
        or not re.fullmatch(ARCHIVE_SHA256_PATTERN, expected_content_sha256)
    ):
        raise ValueError("expected_content_sha256 must be 64 lowercase hexadecimal characters.")
    digest = hashlib.sha256(page["markdown"].encode("utf-8")).hexdigest()
    if expected_content_sha256 is not None and digest != expected_content_sha256:
        raise ValueError("보관한 추출문의 content_sha256이 요청한 값과 달라 해당 구간을 열지 않았습니다.")
    header, partial_paths = archive_body_metadata(page)
    paths = list(dict.fromkeys((*partial_paths, *(f"/{_pointer_token(key)}" for key in page
                                                 if key not in header and key != "markdown"))))
    header.update(metadata_omitted=bool(paths), metadata_field_count=len(paths),
                  metadata_fields=[], metadata_fields_truncated=bool(paths))
    header["content_sha256"] = digest
    header_bytes = _size(header)
    fields = header["metadata_fields"]
    for path in paths:
        item_bytes = _size(path)
        delta = item_bytes if not fields else 1 + item_bytes
        # The JSON literal false costs one more byte than true on the last path.
        if header_bytes + delta + int(len(fields) + 1 == len(paths)) > _HEAD_BYTES:
            break
        fields.append(path)
        header_bytes += delta
    header["metadata_fields_truncated"] = len(fields) < len(paths)
    return header


def _slice_response(header: dict, key: str, text: str, offset: int, max_chars: int) -> dict:
    total = len(text)

    def response(end: int) -> dict:
        return header | {key: text[offset:end], "content_chars": total, "offset": offset,
                         "next_offset": end if end < total else None, "truncated": end < total}

    end = min(total, offset + max_chars)
    result = response(end)
    if _size(result) <= ARCHIVE_RESPONSE_MAX_BYTES:
        return result
    low, high = offset, end - 1
    while low < high:
        middle = (low + high + 1) // 2
        if _size(response(middle)) <= ARCHIVE_RESPONSE_MAX_BYTES:
            low = middle
        else:
            high = middle - 1
    return response(low)


def project_archive_response(page: dict, offset: int = 0, max_chars: int = 12_000,
                             *, field: str | None = None, pages: str | None = None,
                             chapters: str | None = None, expected_content_sha256: str | None = None,
                             pdf_view: dict | None = None) -> dict:
    """Return an excerpt with a 48 KiB ceiling on compact UTF-8 structured JSON.

    Offsets count characters in the chosen representation. Default excerpts
    slice Markdown. Field excerpts are compact JSON text and can be joined then
    parsed to recover the exact stored value, including arrays and large strings.
    The digest always covers the full UTF-8 Markdown, including for fields and windows.
    Transport wrappers may encode the structured result more than once.
    """
    if type(offset) is not int or offset < 0 or type(max_chars) is not int or not 100 <= max_chars <= 40_000:
        raise ValueError("offset must be >=0; max_chars must be between 100 and 40000.")
    if pages is not None or chapters is not None:
        if field is not None or (pages is not None and chapters is not None):
            raise ValueError("Choose one of field, pages, or chapters.")
        return project_document_window(page, pages=pages, chapters=chapters, offset=offset, max_chars=max_chars,
                                       expected_content_sha256=expected_content_sha256, pdf_view=pdf_view)
    header = _body_header(page, expected_content_sha256)
    if pdf_view:
        header.update(pdf_view)
    if field is None:
        return _slice_response(header, "markdown", page["markdown"], offset, max_chars)
    if not isinstance(field, str) or len(field) > 4096:
        raise ValueError("field must be an archive key or a JSON Pointer of at most 4096 characters.")
    value = _field_value(page, field)
    header.update(view="field", field=field, encoding="json")
    return _slice_response(header, "value_json", _JSON.encode(value), offset, max_chars)


def project_document_window(page: dict, *, pages: str | None = None, chapters: str | None = None,
                            offset: int = 0, max_chars: int = 12_000,
                            expected_content_sha256: str | None = None, pdf_view: dict | None = None) -> dict:
    """Read stored units only; extraction and network access are caller operations."""
    from .documents import document_index, parse_range

    if (pages is None) == (chapters is None):
        raise ValueError("Choose exactly one of pages or chapters.")
    if type(offset) is not int or offset < 0 or type(max_chars) is not int or not 100 <= max_chars <= 40_000:
        raise ValueError("offset must be >=0; max_chars must be between 100 and 40000.")
    header = _body_header(page, expected_content_sha256)
    if pdf_view:
        header.update(pdf_view)
    kind = "pages" if pages is not None else "chapters"
    count_key = "page_count" if kind == "pages" else "chapter_count"
    total = page.get(count_key)
    if type(total) is not int or not document_index(page, chapters=kind == "chapters"):
        raise ValueError("Stored document has no unit index; parse_document with a range to create one.")
    first, last, normalized, clipped = parse_range(pages if pages is not None else chapters, total)
    index, text = document_index(page, chapters=kind == "chapters"), page["markdown"]
    returned, missing, pieces, spans, position = [], [], [], [], 0
    for number in range(first, last + 1):
        if str(number) not in index:
            missing.append(number)
            continue
        start, end = index[str(number)]
        block = text[start:end]
        returned.append(number)
        spans.append((number, position, position + len(block)))
        pieces.append(block)
        position += len(block) + 2
    selected = "\n\n".join(pieces)
    header.update({kind[:-1] + "_window": normalized, kind + "_returned": returned, "missing_" + kind: missing,
                   "next_" + kind: "3000-3000", "range_clipped": clipped})
    if missing:
        header["extraction_required"] = "Use parse_document or read_paper with the requested range; archive reads do not extract."
    result = _slice_response(header, "markdown", selected, offset, max_chars)
    end = result["next_offset"] if result["next_offset"] is not None else len(selected)
    result[kind + "_returned"] = [number for number, start, stop in spans
                                  if (stop > offset and start < end)
                                  or (start == stop and offset <= start <= end)]
    pending = [number for number, start, stop in spans if stop > end]
    result["next_" + kind] = (str(pending[0]) if pending[0] == last else f"{pending[0]}-{last}") if pending else None
    return result
