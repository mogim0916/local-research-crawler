"""Bounded, text-only PDF, DOCX and EPUB extraction for the Lite profile.

This parser does not run OCR, macros, external links, or an office application.
PDF layout is intentionally kept as page-separated text rather than inferred tables.
"""

from __future__ import annotations

from io import BytesIO
from pathlib import PurePosixPath
import re
import unicodedata
from zipfile import BadZipFile, ZipFile

MAX_INPUT_BYTES = 10 * 1024 * 1024
# Whole-document page cap (operator setting CRAWLER_MAX_PDF_PAGES overrides it); a longer
# PDF is refused. Text is extracted one window of at most PDF_WINDOW_PAGES pages at a time.
MAX_PDF_PAGES = 2000
PDF_WINDOW_PAGES = 300
# Seconds one window may spend extracting; checked between pages (a page is never cut).
PDF_WINDOW_SECONDS = 120.0
# A window is flagged for review when this share of its pages failed or a long run failed.
_FAILED_PAGE_REVIEW_RATIO = 0.10
_FAILED_PAGE_REVIEW_RUN = 20
_PAGE_SPEC = re.compile(r"([1-9][0-9]{0,4})(-([1-9][0-9]{0,4})?)?")
# EPUB books are ZIP packages of XHTML chapters; these bound the package and its text.
MAX_EPUB_ENTRIES = 5000
MAX_EPUB_EXPANDED_BYTES = 200 * 1024 * 1024
MAX_EPUB_ENTRY_BYTES = 16 * 1024 * 1024
MAX_EPUB_COMPRESSION_RATIO = 100
MAX_EPUB_OUTPUT_CHARS = 8_000_000
# Font obfuscation is the only EPUB encryption that leaves text readable.
_EPUB_FONT_OBFUSCATION = {"http://www.idpf.org/2008/embedding", "http://ns.adobe.com/pdf/enc#RC"}
_EPUB_TEXT_TYPES = {"application/xhtml+xml", "text/html"}
MAX_PDF_PAGE_STREAM_BYTES = 8 * 1024 * 1024
MAX_PDF_TOTAL_STREAM_BYTES = 32 * 1024 * 1024
# pypdf's own safety defaults. Lower caps rejected common papers whose figures
# draw many small forms (attention maps, vector plots) as unreadable documents.
MAX_PDF_FORM_INVOCATIONS_PER_PAGE = 5000
MAX_PDF_STREAM_PARSE_TOKENS = 2_000_000
# pypdf parses a form again at every invocation, so per-page caps alone let a
# tiny PDF repeat one heavy form for hours. Bound parsed form bytes per document.
MAX_PDF_FORM_PARSE_BYTES = 32 * 1024 * 1024
MAX_DOCX_ENTRIES = 2000
MAX_DOCX_ENTRY_BYTES = 8 * 1024 * 1024
MAX_DOCX_EXPANDED_BYTES = 40 * 1024 * 1024
MAX_OUTPUT_CHARS = 2_000_000
_GLYPH_NAME_RUN = re.compile(r"(?:/[A-Z][A-Z0-9]{1,3}){3,}(?![A-Z0-9])")
# A compact formula may have one capital operand attached to the glyph name.
_PDF_MATH_GLYPH_END = r"(?=[A-Z]?(?:[^\w./\\-]|$))"
_PDF_MATH_GLYPH_LAYOUT = re.compile(
    r"(?P<brace_groups>/bracehtipupleft[ \t]{0,8}/bracehtipdownright"
    r"[ \t]{0,8}/bracehtipdownleft[ \t]{0,8}/bracehtipupright(?=$|[\s,.;)\]}]))"
    r"|(?P<bracket_pairs>(?<![\w./\\:~%\-])/llbracket[ \t]{0,8}"
    r"[^/\\\s\x60'\x22][^/\\\r\n\x60'\x22]{0,79}"
    rf"/rrbracket{_PDF_MATH_GLYPH_END})"
    rf"|(?P<variant_names>/(?:divides\.alt0|summation\.disp|paren(?:left|right)\.alt1){_PDF_MATH_GLYPH_END})"
)
_PDF_MATH_GLYPH_CONTEXT = re.compile(r"[¬∈∉∑⊆⊂∩∪≤≥≡≠∀∃→⇒↔⊥−]|[)}][ \t]{0,3}=(?!=)")
_PDF_GLYPH_LITERAL = re.compile(r"`[^`\r\n]+`|\"[^\"\r\n]+\"|(?<!\w)'[^'\r\n]+'(?!\w)")
_PDF_MATH_GLYPH_FIELDS = tuple("math_glyph_name_" + key for key in _PDF_MATH_GLYPH_LAYOUT.groupindex)
_PDF_MATH_GLYPH_MIN_MATCHES_PER_PAGE = 2
_PDF_STATISTICAL_GLYPH_LAYOUT = re.compile(
    r"(?<![\w./\\-])(?:"
    r"(?P<p_values>[Pp][ \t\r\n]{1,6}/H(?:11005|11021)[ \t\r\n]{1,6}"
    r"(?:0(?:\.[0-9]{1,18})?|1(?:\.0{1,18})?))"
    r"|(?P<numeric_pairs>[0-9]{1,18}(?:\.[0-9]{1,18})?[ \t\r\n]{0,6}/H11006"
    r"[ \t\r\n]{1,6}[0-9]{1,18}(?:\.[0-9]{1,18})?)"
    r"|(?P<micro_units>[0-9]{1,18}(?:\.[0-9]{1,18})?[ \t]{1,6}/H9262[mM])"
    r")(?![\w/\\-]|\.[\w])"
)
_PDF_STATISTICAL_GLYPH_FIELDS = tuple(
    "statistical_glyph_name_" + key for key in _PDF_STATISTICAL_GLYPH_LAYOUT.groupindex
)
_PDF_CODE_FENCE_LINE = re.compile(r"(?m)^[ \t]{0,3}(\x60{3,}|~{3,})([^\r\n]*)")
_DINGBAT_RUN = re.compile(r"[\u2700-\u27bf]+")
_DINGBAT_THRESHOLDS = {
    "minimum_dingbat_characters_document": 1000, "minimum_dingbat_ratio": 0.30,
    "minimum_mixed_runs": 32, "minimum_mixed_run_ratio": 0.05,
    "minimum_run_length": 4, "minimum_distinct_characters_per_run": 3,
}
_MC = "{http://schemas.openxmlformats.org/markup-compatibility/2006}"
_WORD_FILENAME_TITLE = re.compile(r"Microsoft Word\s+-\s+.+\.docx", re.IGNORECASE)
_DOCX_MATERIAL_TEXT_MIN_CHARS = 40


def _mib(size: int) -> str:
    mib = size / (1024 * 1024)
    return f"{mib:g} MiB" if mib >= 1 else f"{size} byte" + ("" if size == 1 else "s")


class DocumentParseError(ValueError):
    """The input cannot be safely converted by the lightweight parser."""


def parse_page_spec(pages: str | None) -> tuple[int, int | None] | None:
    """Validate a 1-based inclusive page range: "301-600", "301" or "301-" (open end).

    Returns (start, end) with end None for an open range, or None when no range was given.
    """
    if pages is None:
        return None
    if not isinstance(pages, str):
        raise ValueError('pages must be a string such as "301-600", "301" or "301-".')
    match = _PAGE_SPEC.fullmatch(pages.strip())
    if not match:
        raise ValueError('pages must look like "301-600", "301" or "301-" (pages start at 1).')
    start = int(match.group(1))
    if match.group(2) is None:
        return start, start
    end = int(match.group(3)) if match.group(3) else None
    if end is not None and end < start:
        raise ValueError("pages range must not end before it starts.")
    return start, end


def resolve_page_window(spec: tuple[int, int | None] | None, page_count: int,
                        window_pages: int = PDF_WINDOW_PAGES) -> tuple[int, int]:
    """Clamp a parsed page range to the document and to one window (next_pages continues)."""
    start, end = spec if spec is not None else (1, None)
    if start > page_count:
        raise DocumentParseError(f"pages starts at {start}, but this PDF has {page_count} pages.")
    last = min(page_count, start + window_pages - 1)
    return start, last if end is None else min(end, last)


def parse_document_bytes(content: bytes, suffix: str, *, max_input_bytes: int = MAX_INPUT_BYTES,
                         pages: str | None = None, window_pages: int | None = None,
                         max_pages: int | None = None, window_seconds: float | None = None,
                         clock=None, ocr: dict | None = None) -> dict:
    """Extract a PDF/DOCX into Markdown and explicit extraction metadata.

    ``suffix`` is an extension, for example ``.pdf``. Empty or image-only
    documents raise rather than returning an apparent successful empty result.
    ``max_input_bytes`` is the operator-configured size limit. A PDF is read one page
    window at a time (``pages``, default the first window); the result's ``next_pages``
    names the following window. ``window_pages``, ``max_pages`` and ``window_seconds``
    default to the module limits; the stream, output and form budgets apply per window.
    ``ocr`` ({"engine", "langs", "max_pages", "dpi"}) recognizes text-layer-empty PDF pages
    with an OcrEngine; OCR shares the window's time budget and its text is never corrected.
    """
    suffix = suffix.lower().strip()
    if suffix not in {".pdf", ".docx", ".epub"}:
        raise DocumentParseError("Only .pdf, .docx and .epub documents are supported in Lite mode.")
    if not isinstance(content, bytes) or not content:
        raise DocumentParseError("Document is empty or is not a byte string.")
    if len(content) > max_input_bytes:
        raise DocumentParseError(f"Document exceeds the {_mib(max_input_bytes)} input limit.")
    spec = parse_page_spec(pages)
    if spec is not None and suffix != ".pdf":
        raise DocumentParseError("pages applies only to PDF documents.")
    window = {"spec": spec, "window_pages": window_pages or PDF_WINDOW_PAGES,
              "max_pages": max_pages or MAX_PDF_PAGES,
              "window_seconds": PDF_WINDOW_SECONDS if window_seconds is None else window_seconds,
              "clock": clock, "ocr": ocr}
    try:
        result = (_parse_pdf(content, max_input_bytes, window) if suffix == ".pdf"
                  else _parse_epub(content) if suffix == ".epub" else _parse_docx(content))
        try:
            for value in [result["markdown"], result.get("title", ""), *result.get("authors", [])]:
                value.encode("utf-8")
        except UnicodeEncodeError as exc:
            raise DocumentParseError(
                "Document text contains undecodable Unicode from its font or metadata. "
                "No partial document was saved; consult the original document."
            ) from exc
        return result
    except DocumentParseError:
        raise
    except Exception as exc:
        raise DocumentParseError(f"Could not parse {suffix} document: {type(exc).__name__}.") from exc


def _parse_pdf(content: bytes, max_input_bytes: int = MAX_INPUT_BYTES, window: dict | None = None) -> dict:
    from pypdf import apply_configuration

    window = window or {}
    max_pages = window.get("max_pages") or MAX_PDF_PAGES

    # pypdf >= 6.21.4 provides ContextVar-scoped limits. They are restored on
    # exit (including errors), so concurrent parses never alter global limits.
    with apply_configuration(
        maximum_declared_stream_length=max_input_bytes,
        array_based_stream_maximum_output_length=MAX_PDF_PAGE_STREAM_BYTES,
        zlib_maximum_output_length=MAX_PDF_PAGE_STREAM_BYTES,
        lzw_maximum_output_length=MAX_PDF_PAGE_STREAM_BYTES,
        run_length_maximum_output_length=MAX_PDF_PAGE_STREAM_BYTES,
        brotli_maximum_output_length=MAX_PDF_PAGE_STREAM_BYTES,
        jbig2_maximum_output_length=MAX_PDF_PAGE_STREAM_BYTES,
        image_maximum_buffer_size=MAX_PDF_PAGE_STREAM_BYTES,
        stream_decoding_work_maximum_length=MAX_PDF_TOTAL_STREAM_BYTES,
        stream_parsing_work_maximum_count=MAX_PDF_STREAM_PARSE_TOKENS,
        page_tree_maximum_entries=max(3000, 2 * max_pages),
        page_tree_maximum_page_entries=max(30_000, 15 * max_pages),
        xform_maximum_invocations_per_extraction=MAX_PDF_FORM_INVOCATIONS_PER_PAGE,
        jbig2dec_binary=None,
    ):
        return _extract_pdf(content, window)


def _extract_pdf(content: bytes, window: dict | None = None) -> dict:
    import time

    from pypdf import PdfReader
    from pypdf.errors import LimitReachedError

    window = window or {}
    window_pages = window.get("window_pages") or PDF_WINDOW_PAGES
    max_pages = window.get("max_pages") or MAX_PDF_PAGES
    seconds = window.get("window_seconds", PDF_WINDOW_SECONDS)
    clock = window.get("clock") or time.monotonic

    if b"%PDF-" not in content[:1024]:
        raise DocumentParseError("Input is not a PDF document.")
    reader = PdfReader(BytesIO(content), strict=False)
    if reader.is_encrypted:
        raise DocumentParseError("Encrypted PDF is unsupported; provide an unlocked copy.")
    page_count = len(reader.pages)
    if not page_count:
        raise DocumentParseError("PDF contains no pages.")
    if page_count > max_pages:
        raise DocumentParseError(f"PDF exceeds the {max_pages}-page Lite limit.")
    start, end = resolve_page_window(window.get("spec"), page_count, window_pages)
    # A document that fits in one default window keeps the strict whole-document contract:
    # any page failure or budget overrun rejects it and nothing partial is returned. Longer
    # documents (or an explicit page range) are read window by window; a page that fails is
    # listed in failed_pages, and a spent budget ends the window early with next_pages set.
    strict = window.get("spec") is None and page_count <= window_pages

    parts: list[str] = []
    texts: dict[int, str] = {}
    page_offsets: list[list[int]] = []
    empty_pages: list[int] = []
    failed_pages: list[dict] = []
    page_metrics: list[dict] = []
    first_page_text = ""
    total_stream_bytes = 0
    output_chars = 0
    markdown_chars = 0
    form_budget = _FormParseBudget()
    started = clock()
    last_done = start - 1
    stopped = None
    first_failure: DocumentParseError | None = None
    for number in range(start, end + 1):
        if not strict and number > start and seconds is not None and clock() - started > seconds:
            stopped = "time_budget"
            break
        page = reader.pages[number - 1]
        # Check aggregate content as well as the per-decoder limits above.
        # Parsing still occurs in-process; these bounds are not a substitute
        # for an isolated parser with a hard memory/time limit for hostile files.
        try:
            stream = page.get_contents()
            stream_size = len(stream.get_data()) if stream is not None else 0
            if stream_size > MAX_PDF_PAGE_STREAM_BYTES:
                raise DocumentParseError("PDF content streams exceed the Lite parsing limit.")
            if total_stream_bytes + stream_size > MAX_PDF_TOTAL_STREAM_BYTES:
                if strict or number == start:
                    raise DocumentParseError("PDF content streams exceed the Lite parsing limit.")
                stopped = "stream_budget"
                break
            total_stream_bytes += stream_size
            page_text = _extract_pdf_page(page, number, form_budget)
        except LimitReachedError as exc:
            error = DocumentParseError(
                f"PDF parser_limit_reached on page {number}: {str(exc)[:250]} "
                "No partial document was saved. The original PDF may still be valid.")
            if strict:
                raise error from exc
            first_failure = first_failure or error
            failed_pages.append({"page": number, "code": "parser_limit_reached"})
            last_done = number
            continue
        except DocumentParseError as exc:
            if strict:
                raise
            if form_budget.exceeded and number > start:
                # The window's form budget ran out on this page; the next window retries it.
                stopped = "form_budget"
                break
            first_failure = first_failure or exc
            failed_pages.append({"page": number, "code": "page_parse_limit"})
            last_done = number
            if form_budget.exceeded:
                stopped = "form_budget"
                break
            continue
        if output_chars + len(page_text) > MAX_OUTPUT_CHARS:
            if strict or number == start:
                raise DocumentParseError("Extracted text exceeds the 2,000,000-character limit.")
            stopped = "output_limit"
            break
        output_chars += len(page_text)
        last_done = number
        if number == 1:
            first_page_text = page_text
        metrics = _pdf_text_metrics(page_text)
        metrics.update(page_number=number, signal_codes=_pdf_quality_signals(metrics, per_page=True))
        page_metrics.append(metrics)
        if not page_text:
            empty_pages.append(number)
            continue
        texts[number] = page_text

    ocr = window.get("ocr")
    ocr_pages: list[dict] = []
    ocr_skipped: list[int] = []
    if ocr and empty_pages:
        ocr_pages, ocr_skipped, ocr_chars = _ocr_empty_pages(
            content, empty_pages, ocr, texts, page_metrics, started, clock, seconds,
            MAX_OUTPUT_CHARS - output_chars)
        output_chars += ocr_chars
        done = {item["page"] for item in ocr_pages}
        empty_pages = [number for number in empty_pages if number not in done]
    for number in sorted(texts):
        page_offsets.append([number, markdown_chars + (2 if parts else 0)])
        parts.append(f"## Page {number}\n\n{texts[number]}")
        markdown_chars += len(parts[-1]) + (2 if len(parts) > 1 else 0)

    if not parts:
        if first_failure is not None:
            raise first_failure
        if ocr:
            raise DocumentParseError("PDF has no extractable text, and OCR recognized none on the pages it tried.")
        raise DocumentParseError("PDF has no extractable text; it may be scanned and require OCR.")
    processed = last_done - start + 1
    next_pages = (f"{last_done + 1}-{min(last_done + window_pages, page_count)}"
                  if last_done < page_count else None)
    warnings = ["PDF text extraction does not reconstruct complex tables, mathematical layout or figures"
                + (". Verify equations and diagrams against the original PDF." if ocr_pages else
                   ", and does not perform OCR. Verify equations and diagrams against the original PDF.")]
    if ocr_pages:
        warnings.append(
            f"PDF pages {_page_list([item['page'] for item in ocr_pages])} were read by OCR "
            f"({getattr(ocr['engine'], 'name', 'ocr')}, languages {ocr['langs']}). OCR text is not corrected: "
            "letters, numbers, negations and formulas may be misread. Compare with the page images.")
    if ocr_skipped:
        warnings.append(f"OCR stopped before PDF pages {_page_list(ocr_skipped)} (page or time limit); "
                        "they remain without text.")
    if empty_pages:
        warnings.append("No text found on PDF pages: " + ", ".join(map(str, empty_pages)) + ".")
    if failed_pages:
        warnings.append("Text could not be extracted safely from PDF pages "
                        + ", ".join(str(item["page"]) for item in failed_pages)
                        + "; they are omitted from this window, not repaired.")
    if not strict:
        shown = f"{start}-{last_done}" if last_done > start else str(start)
        warnings.append(f"This result covers PDF pages {shown} of {page_count}"
                        + (f"; read pages {next_pages} next." if next_pages else "."))
    metadata = reader.metadata
    title = metadata.title if metadata is not None else None
    author = metadata.author if metadata is not None else None
    if title or author:
        warnings.append("PDF title/author come from embedded document properties, which can be stale or incorrect; "
                        "they have not been verified against the visible title page.")
    markdown = "\n\n".join(parts)
    replacement_count = markdown.count("\ufffd")
    control_count = sum(ord(char) < 32 and char not in "\t\r\n" for char in markdown)
    if replacement_count:
        warnings.append(f"Detected {replacement_count} replacement characters; some glyphs were not decoded.")
    if control_count:
        warnings.append(f"Detected {control_count} non-whitespace control characters in PDF text; "
                        "symbols or punctuation may be misdecoded. Original characters are retained for review.")
    quality_metrics = {
        key: sum(page[key] for page in page_metrics)
        for key in ("text_characters", "replacement_characters", "control_characters",
                    "glyph_name_characters", "glyph_name_runs", "unassigned_codepoints",
                    "dingbat_characters", "mixed_dingbat_run_characters", "mixed_dingbat_runs",
                    *_PDF_MATH_GLYPH_FIELDS, *_PDF_STATISTICAL_GLYPH_FIELDS)
    }
    quality_metrics.update({key.removesuffix("s") + "_ratio":
                            round(quality_metrics[key] / max(quality_metrics["text_characters"], 1), 6)
                            for key in ("replacement_characters", "control_characters", "glyph_name_characters",
                                        "dingbat_characters", "mixed_dingbat_run_characters")})
    reasons = _pdf_quality_signals(quality_metrics, per_page=False)
    if ocr_pages and len(ocr_pages) * 2 >= len(parts):
        reasons.append("ocr_text")
    if failed_pages and (len(failed_pages) >= _FAILED_PAGE_REVIEW_RATIO * processed
                         or _longest_run([item["page"] for item in failed_pages]) >= _FAILED_PAGE_REVIEW_RUN):
        reasons.append("many_failed_pages")
    for page in page_metrics:
        for reason in page["signal_codes"]:
            if reason not in reasons:
                reasons.append(reason)
    math_glyph_diagnostic = _pdf_math_glyph_diagnostic(page_metrics)
    if math_glyph_diagnostic:
        pages = ", ".join(map(str, math_glyph_diagnostic["pages"]))
        warnings.append(f"Possible glyph-name substitution in formulas on PDF pages {pages}. "
                        "Compare the formulas with the original PDF.")
    statistical_glyph_diagnostic = _pdf_statistical_glyph_diagnostic(page_metrics)
    if statistical_glyph_diagnostic:
        pages = ", ".join(map(str, statistical_glyph_diagnostic["pages"]))
        warnings.append(f"Possible font glyph names in statistical expressions on PDF pages {pages}. "
                        "Compare operators and units with the original PDF.")
    normalized_cover = re.sub(r"\s+", " ", first_page_text).casefold()
    cover_only = (processed > 1 and len(parts) == 1 and bool(first_page_text)
                  and re.search(r"\bhal\s+id\s*:", normalized_cover) is not None
                  and "to cite this version" in normalized_cover)
    if cover_only:
        reasons.insert(0, "cover_metadata_only")
        warnings.append("Only a HAL repository cover page yielded text; later pages yielded no text. "
                        "This extraction does not establish collection of the article body. OCR was not performed.")
    if any(reason.startswith("severe_") for reason in reasons):
        warnings.append("Strong character-quality signals require review of the rendered PDF before this "
                        "extraction is used as full text. Extracted characters are retained without guessed repairs.")
    if "severe_mixed_dingbat_runs" in reasons:
        warnings.append("Dense mixed Dingbat sequences suggest possible glyph substitution. "
                        "Compare the affected pages with the original PDF.")
    if quality_metrics["glyph_name_characters"]:
        warnings.append("Slash-delimited glyph-name-like runs are present; their counts and ratios are diagnostic, "
                        "not proof that every matching token is corrupt.")
    if quality_metrics["unassigned_codepoints"]:
        warnings.append("The extracted text contains codepoints unassigned in this Python Unicode database; "
                        "the count is a diagnostic and is not a language-based corruption rule.")
    warnings.append("Character fidelity has not been checked against rendered pages; transliteration or symbols "
                    "may be wrong even when automatic text-quality signals are absent.")
    blocked = bool(reasons)
    return {
        "markdown": markdown,
        "engine": "pypdf",
        "title": str(title).strip() if title else "",
        "title_provenance": "PDF metadata /Title" if title else None,
        "authors": [str(author).strip()] if author else [],
        "author_provenance": "PDF metadata /Author" if author else None,
        "published_at": None,
        "date_provenance": None,
        "page_count": page_count,
        "page_window": {"start": start, "end": last_done, "size": window_pages},
        "next_pages": next_pages,
        "windows_total": -(-page_count // window_pages),
        "complete": stopped is None,
        **({"truncated_reason": stopped} if stopped else {}),
        "failed_pages": failed_pages,
        **({"ocr_pages": ocr_pages, "extraction_method": "text_layer+ocr"} if ocr_pages else {}),
        "page_offsets": page_offsets,
        "elapsed_ms": round((clock() - started) * 1000),
        "page_text_metrics": page_metrics,
        "content_scope": "cover_metadata_only" if cover_only else (
            "suspect_text_extraction" if blocked else "pdf_text_unverified"),
        **({"full_text": False} if blocked else {}),
        "quality": {"status": "needs_review", "method": "heuristic", "model_reviewed": False,
                    "bibliographic_metadata_verified": False,
                    "replacement_characters": replacement_count, "visual_content_preserved": False,
                    "control_characters": control_count,
                    "math_layout_verified": False, "text_fidelity_verified": False,
                    "body_usable": False if blocked else None, "body_usable_reasons": reasons,
                    "text_page_count": len(parts), "empty_text_pages": empty_pages,
                    "text_page_coverage_ratio": round(len(parts) / processed, 6),
                    "page_coverage_verified": False,
                    "coverage_basis": "pages processed in this window",
                    "coverage_status": ("pages_without_extracted_text" if empty_pages or failed_pages
                                        else "text_on_every_page_unverified"),
                    "text_metrics": quality_metrics,
                    "metrics_basis": "extracted page text before generated Markdown headings; whitespace included",
                    "unicode_database_version": unicodedata.unidata_version,
                    "glyph_name_pattern": _GLYPH_NAME_RUN.pattern,
                    "signal_policy": "pdf-text-quality-v2",
                    **({"math_glyph_name_diagnostic": math_glyph_diagnostic} if math_glyph_diagnostic else {}),
                    **({"statistical_glyph_name_diagnostic": statistical_glyph_diagnostic}
                       if statistical_glyph_diagnostic else {}),
                    "signal_thresholds": {
                        "severe_control_characters": {"minimum_characters": 50, "minimum_ratio": 0.05},
                        "severe_replacement_characters": {"minimum_characters": 50, "minimum_ratio": 0.10},
                        "severe_glyph_name_runs": {"minimum_characters_per_page": 500,
                                                   "minimum_characters_document": 1000,
                                                   "minimum_ratio": 0.50, "minimum_runs": 20},
                        "severe_mixed_dingbat_runs": {
                            "unicode_block": "U+2700–U+27BF", **_DINGBAT_THRESHOLDS,
                        },
                    }},
        "warnings": warnings,
    }


def _page_list(numbers: list[int]) -> str:
    shown = ", ".join(map(str, numbers[:20]))
    return shown + (f" and {len(numbers) - 20} more" if len(numbers) > 20 else "")


def _ocr_empty_pages(content, empty_pages, ocr, texts, page_metrics, started, clock, seconds, room):
    """Recognize text-layer-empty pages, within the OCR page cap and the window's time budget."""
    candidates = list(empty_pages)[: ocr.get("max_pages") or 50]
    skipped = list(empty_pages)[len(candidates):]
    recognized, used = [], 0
    metrics_by_page = {item.get("page_number"): item for item in page_metrics}
    pages = iter(ocr["engine"].iter_pages(content, candidates, dpi=ocr.get("dpi") or 300,
                                          langs=ocr.get("langs") or "eng"))
    for index, number in enumerate(candidates):
        if seconds is not None and clock() - started > seconds:
            skipped = candidates[index:] + skipped
            break
        try:
            got, text, confidence = next(pages)
        except StopIteration:
            skipped = candidates[index:] + skipped
            break
        text = (text or "").strip()
        if got != number or not text:
            continue
        if used + len(text) > room:
            skipped = candidates[index:] + skipped
            break
        used += len(text)
        texts[number] = text
        recognized.append({"page": number, "confidence": confidence})
        metrics = _pdf_text_metrics(text)
        metrics.update(page_number=number, signal_codes=_pdf_quality_signals(metrics, per_page=True),
                       extraction_method="ocr", ocr_confidence=confidence)
        if number in metrics_by_page:
            page_metrics[page_metrics.index(metrics_by_page[number])] = metrics
    return recognized, sorted(skipped), used


def _longest_run(numbers: list[int]) -> int:
    best = run = 0
    previous = None
    for number in numbers:
        run = run + 1 if previous is not None and number == previous + 1 else 1
        best, previous = max(best, run), number
    return best


def _pdf_text_metrics(text: str) -> dict:
    """Language-independent observations, not character repairs or fidelity proof."""
    run_count = matched_characters = 0
    for match in _GLYPH_NAME_RUN.finditer(text):
        run_count += 1
        matched_characters += match.end() - match.start()
    dingbat_characters = mixed_dingbat_runs = mixed_dingbat_characters = 0
    for match in _DINGBAT_RUN.finditer(text):
        length = match.end() - match.start()
        dingbat_characters += length
        if (length >= _DINGBAT_THRESHOLDS["minimum_run_length"]
                and len(set(match[0])) >= _DINGBAT_THRESHOLDS["minimum_distinct_characters_per_run"]):
            mixed_dingbat_runs += 1
            mixed_dingbat_characters += length
    counts = {
        "text_characters": len(text),
        "replacement_characters": text.count("\ufffd"),
        "control_characters": sum(ord(char) < 32 and char not in "\t\r\n" for char in text),
        "glyph_name_characters": matched_characters,
        "glyph_name_runs": run_count,
        "unassigned_codepoints": sum(unicodedata.category(char) == "Cn" for char in text),
        "dingbat_characters": dingbat_characters,
        "mixed_dingbat_run_characters": mixed_dingbat_characters,
        "mixed_dingbat_runs": mixed_dingbat_runs,
        **_pdf_math_glyph_counts(text),
        **_pdf_statistical_glyph_counts(text),
    }
    counts.update({key.removesuffix("s") + "_ratio": round(counts[key] / max(len(text), 1), 6)
                   for key in ("replacement_characters", "control_characters", "glyph_name_characters",
                               "dingbat_characters", "mixed_dingbat_run_characters")})
    return counts


def _pdf_math_glyph_counts(text: str) -> dict:
    """Count the observed layout patterns near formula syntax."""
    counts = dict.fromkeys(_PDF_MATH_GLYPH_FIELDS, 0)
    for match in _PDF_MATH_GLYPH_LAYOUT.finditer(text):
        start, end = match.span()
        left = text[max(0, start - 48):start]
        right = text[end:end + 48]
        prefix = re.search(r"\S*$", left)[0]
        # A path component may contain a name also used by a font.
        if "/" in prefix or "\\" in prefix or prefix.casefold() in {".", "..", "font", "fonts"}:
            continue
        layout = match.lastgroup
        neighborhood = left + match[0] + right
        if not (_PDF_MATH_GLYPH_CONTEXT.search(neighborhood)
                or (layout == "bracket_pairs" and re.match(r"[A-Z]?[ \t]{0,3}=(?!=)", right))):
            continue
        if any(literal.start() <= len(left) and literal.end() >= len(left) + len(match[0])
               for literal in _PDF_GLYPH_LITERAL.finditer(neighborhood)):
            continue
        counts["math_glyph_name_" + layout] += 1
    return counts


def _pdf_math_glyph_diagnostic(page_metrics: list[dict]) -> dict | None:
    pages = [page["page_number"] for page in page_metrics
             if sum(page[key] for key in _PDF_MATH_GLYPH_FIELDS) >= _PDF_MATH_GLYPH_MIN_MATCHES_PER_PAGE]
    if pages:
        return {"policy": "pdf-math-glyph-names-v2", "pages": pages,
                "minimum_contextual_matches_per_page": _PDF_MATH_GLYPH_MIN_MATCHES_PER_PAGE}
    return None


def _pdf_code_fence_spans(text: str):
    opener = None
    for line in _PDF_CODE_FENCE_LINE.finditer(text):
        if opener is None:
            opener = line
        elif line[1][0] == opener[1][0] and len(line[1]) >= len(opener[1]) and not line[2].strip():
            yield opener.start(), line.end()
            opener = None
    if opener is not None:
        yield opener.start(), len(text)


def _pdf_statistical_glyph_counts(text: str) -> dict:
    """Count exact glyph names in bounded numeric contexts outside code literals."""
    counts = dict.fromkeys(_PDF_STATISTICAL_GLYPH_FIELDS, 0)
    if "/H" not in text:
        return counts
    fences = iter(_pdf_code_fence_spans(text))
    fence = next(fences, None)
    for match in _PDF_STATISTICAL_GLYPH_LAYOUT.finditer(text):
        start, end = match.span()
        while fence and fence[1] <= start:
            fence = next(fences, None)
        if fence and fence[0] < end:
            continue
        window_start = max(0, start - 48)
        neighborhood = text[window_start:end + 48]
        if any(literal.start() <= start - window_start and literal.end() >= end - window_start
               for literal in _PDF_GLYPH_LITERAL.finditer(neighborhood)):
            continue
        counts["statistical_glyph_name_" + match.lastgroup] += 1
    return counts


def _pdf_statistical_glyph_diagnostic(page_metrics: list[dict]) -> dict | None:
    corroborating = [page["page_number"] for page in page_metrics
                     if page["statistical_glyph_name_p_values"] >= 2 and page["statistical_glyph_name_numeric_pairs"]]
    if corroborating:
        return {"policy": "pdf-statistical-glyph-names-v1", "corroborating_pages": corroborating,
                "pages": [page["page_number"] for page in page_metrics
                          if any(page[key] for key in _PDF_STATISTICAL_GLYPH_FIELDS)]}
    return None


def _pdf_quality_signals(metrics: dict, *, per_page: bool) -> list[str]:
    """Conservative review gates require both substantial counts and prevalence."""
    total = max(metrics["text_characters"], 1)
    signals = []
    if metrics["control_characters"] >= 50 and metrics["control_characters"] / total >= 0.05:
        signals.append("severe_control_characters")
    if metrics["replacement_characters"] >= 50 and metrics["replacement_characters"] / total >= 0.10:
        signals.append("severe_replacement_characters")
    if (metrics["glyph_name_characters"] >= (500 if per_page else 1000)
            and metrics["glyph_name_characters"] / total >= 0.50 and metrics["glyph_name_runs"] >= 20):
        signals.append("severe_glyph_name_runs")
    # Require document-wide density and numerous mixed runs for a review hold.
    if (not per_page and metrics["dingbat_characters"] >= _DINGBAT_THRESHOLDS["minimum_dingbat_characters_document"]
            and metrics["dingbat_characters"] / total >= _DINGBAT_THRESHOLDS["minimum_dingbat_ratio"]
            and metrics["mixed_dingbat_runs"] >= _DINGBAT_THRESHOLDS["minimum_mixed_runs"]
            and metrics["mixed_dingbat_run_characters"] / total >= _DINGBAT_THRESHOLDS["minimum_mixed_run_ratio"]):
        signals.append("severe_mixed_dingbat_runs")
    return signals


class _FormParseBudget:
    """Decoded form bytes that pypdf has been allowed to parse in one document."""

    def __init__(self):
        self.parsed_bytes = 0
        self.exceeded = False


def _extract_pdf_page(page, number: int, form_budget: _FormParseBudget | None = None) -> str:
    """Detect pypdf form skips even if the embedding app disables logging.

    The public wrapper logs and returns partial text for the form invocation
    cap and catches nested decoder errors. Observe its traversal and record
    nested failures on this privately owned PageObject only. No global parser
    method, logger, configuration or other consumer's page is changed. The
    supported pypdf 6.21.4+ internal contract has real PDF regression coverage.
    Every form that pypdf would parse counts against the document's budget;
    once it is spent, remaining forms are skipped unparsed and the page fails.
    """
    from pypdf._page import _TraversalState

    budget = form_budget or _FormParseBudget()
    traversal = _TraversalState()
    failures = []
    original = page._extract_text__xform

    def checked_form(**kwargs):
        if budget.exceeded:
            return ""
        try:
            form = kwargs["resources_dict"]["/XObject"][kwargs["operands"][0]]
            if form.get("/Subtype") != "/Image":
                if id(form) in kwargs["known_ids"]:
                    failures.append("cyclic form XObject reference")
                elif traversal.entry_count < MAX_PDF_FORM_INVOCATIONS_PER_PAGE:
                    # Decoding is cached on the form; parsing is repeated per call.
                    budget.parsed_bytes += len(form.get_data())
                    if budget.parsed_bytes > MAX_PDF_FORM_PARSE_BYTES:
                        budget.exceeded = True
                        return ""
            return original(**kwargs)
        except Exception as exc:
            # The caller catches even nested decoder limits and discards the
            # form. Save only a type; source-controlled error text is unnecessary.
            failures.append(type(exc).__name__)
            raise

    page._extract_text__xform = checked_form
    try:
        text = (page._extract_text(
            page, page.pdf, (0, 90, 180, 270), 200.0, "/Contents",
            traversal_state=traversal,
        ) or "").strip()
    finally:
        del page._extract_text__xform
    if budget.exceeded:
        raise DocumentParseError(
            f"PDF parser_limit_reached on page {number}: form XObject content exceeds the "
            f"{MAX_PDF_FORM_PARSE_BYTES // (1024 * 1024)} MiB per-document parsing limit. "
            "No partial document was saved. The original PDF may still be valid."
        )
    if traversal.has_logged or failures:
        reason = "form XObject limit" if traversal.has_logged else failures[0]
        raise DocumentParseError(
            f"PDF parser_limit_reached or incomplete form on page {number}: {reason} "
            "skipped document content. No partial document was saved. "
            "The original PDF may still be valid."
        )
    return text


def _validate_docx_zip(content: bytes) -> None:
    try:
        with ZipFile(BytesIO(content)) as archive:
            infos = archive.infolist()
            if len(infos) > MAX_DOCX_ENTRIES:
                raise DocumentParseError("DOCX contains too many ZIP entries.")
            names: set[str] = set()
            expanded_size = 0
            for info in infos:
                name = info.filename
                if name in names:
                    raise DocumentParseError("DOCX contains duplicate ZIP entries.")
                names.add(name)
                path = PurePosixPath(name)
                if path.is_absolute() or ".." in path.parts or "\\" in name:
                    raise DocumentParseError("DOCX contains an invalid package path.")
                if info.flag_bits & 1:
                    raise DocumentParseError("Encrypted DOCX package is unsupported.")
                expanded_size += info.file_size
                if info.file_size > MAX_DOCX_ENTRY_BYTES or expanded_size > MAX_DOCX_EXPANDED_BYTES:
                    raise DocumentParseError("DOCX expanded ZIP content exceeds the Lite size limit.")
            if not {"[Content_Types].xml", "word/document.xml"}.issubset(names):
                raise DocumentParseError("Input is not a DOCX document package.")
            # Validate XML bytes before python-docx opens the package. No DTDs
            # or entity declarations are needed for standard Office XML.
            for info in infos:
                if info.filename.lower().endswith((".xml", ".rels")):
                    with archive.open(info) as entry:
                        data = entry.read(MAX_DOCX_ENTRY_BYTES + 1)
                    if len(data) > MAX_DOCX_ENTRY_BYTES:
                        raise DocumentParseError("DOCX XML part exceeds the Lite size limit.")
                    # Removing NUL also detects UTF-16/32 markup spellings.
                    xml_upper = data.replace(b"\x00", b"").upper()
                    if b"<!DOCTYPE" in xml_upper or b"<!ENTITY" in xml_upper:
                        raise DocumentParseError("DOCX XML contains unsupported DTD/entity declarations.")
    except BadZipFile as exc:
        raise DocumentParseError("Input is not a valid DOCX ZIP package.") from exc


def _epub_member(base: str, href: str) -> str:
    """Resolve a package-relative href to a ZIP member name without leaving the package."""
    from posixpath import normpath
    from urllib.parse import unquote, urlsplit

    target = unquote(urlsplit(href).path)
    joined = normpath(f"{base}/{target}" if base else target)
    if not target or joined.startswith(("../", "/")) or joined == ".." or "\\" in joined:
        raise DocumentParseError("EPUB contains an invalid package path.")
    return joined


def _epub_xml(archive: ZipFile, name: str):
    from defusedxml import ElementTree

    data = _epub_read(archive, name)
    try:
        return ElementTree.fromstring(data, forbid_dtd=True)
    except Exception as exc:
        raise DocumentParseError(f"EPUB package file {name} is not valid XML without DTDs.") from exc


def _epub_read(archive: ZipFile, name: str) -> bytes:
    try:
        with archive.open(name) as entry:
            data = entry.read(MAX_EPUB_ENTRY_BYTES + 1)
    except KeyError as exc:
        raise DocumentParseError(f"EPUB is missing {name}.") from exc
    if len(data) > MAX_EPUB_ENTRY_BYTES:
        raise DocumentParseError("EPUB part exceeds the Lite size limit.")
    return data


def _validate_epub_zip(archive: ZipFile) -> None:
    infos = archive.infolist()
    if len(infos) > MAX_EPUB_ENTRIES:
        raise DocumentParseError("EPUB contains too many ZIP entries.")
    names: set[str] = set()
    expanded = 0
    for info in infos:
        name = info.filename
        path = PurePosixPath(name)
        if name in names:
            raise DocumentParseError("EPUB contains duplicate ZIP entries.")
        names.add(name)
        if path.is_absolute() or ".." in path.parts or "\\" in name:
            raise DocumentParseError("EPUB contains an invalid package path.")
        if info.flag_bits & 1:
            raise DocumentParseError("Encrypted EPUB package entries are unsupported.")
        expanded += info.file_size
        if info.file_size > MAX_EPUB_ENTRY_BYTES or expanded > MAX_EPUB_EXPANDED_BYTES:
            raise DocumentParseError("EPUB expanded ZIP content exceeds the Lite size limit.")
        if (info.file_size > 1024 * 1024
                and info.file_size > MAX_EPUB_COMPRESSION_RATIO * max(info.compress_size, 1)):
            raise DocumentParseError("EPUB entry compression ratio exceeds the Lite limit.")
    if "META-INF/container.xml" not in names:
        raise DocumentParseError("Input is not an EPUB package (META-INF/container.xml is missing).")
    if "META-INF/encryption.xml" in names:
        root = _epub_xml(archive, "META-INF/encryption.xml")
        algorithms = {element.get("Algorithm") for element in root.iter()
                      if element.tag.endswith("EncryptionMethod")}
        if algorithms - _EPUB_FONT_OBFUSCATION:
            raise DocumentParseError("DRM-protected or encrypted EPUB content is unsupported.")


def _epub_chapter_markdown(data: bytes) -> tuple[str, str]:
    """Convert one XHTML chapter to Markdown; return (Markdown, chapter heading text)."""
    import lxml.html

    from .extraction import _SourceMarkdownConverter

    upper = data.replace(b"\x00", b"").upper()
    if b"<!ENTITY" in upper:
        raise DocumentParseError("EPUB chapter contains unsupported entity declarations.")
    try:
        root = lxml.html.fromstring(data, parser=lxml.html.HTMLParser(
            recover=True, no_network=True, remove_comments=True, remove_pis=True))
    except Exception:
        return "", ""
    for node in root.xpath("//script|//style|//head|//nav"):
        node.drop_tree()
    body = root.find(".//body")
    body = body if body is not None else root
    heading = ""
    for node in body.iter("h1", "h2", "h3"):
        heading = " ".join(node.text_content().split())
        if heading:
            break
    serialized = lxml.html.tostring(body, encoding="unicode", method="html")
    markdown = _SourceMarkdownConverter(heading_style="ATX", bullets="-", wrap=False, autolinks=False,
                                        keep_inline_images_in=[], table_infer_header=False).convert(serialized)
    markdown = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", markdown)  # images are not rendered
    return re.sub(r"\n{3,}", "\n\n", markdown).strip(), heading[:200]


def _parse_epub(content: bytes) -> dict:
    """Read an EPUB's spine chapters in reading order as Markdown.

    The ZIP package is checked before any part is parsed (entry count, expanded size,
    compression ratio, paths, encryption). DRM-protected books are refused. Package XML
    is parsed without DTDs. Chapters become `## Chapter N: <heading>` sections; images,
    styling and footnote placement are not rendered. The whole book is read at once
    (pages applies only to PDF), up to MAX_EPUB_OUTPUT_CHARS characters.
    """
    try:
        archive = ZipFile(BytesIO(content))
    except BadZipFile as exc:
        raise DocumentParseError("Input is not a valid EPUB ZIP package.") from exc
    with archive:
        _validate_epub_zip(archive)
        container = _epub_xml(archive, "META-INF/container.xml")
        rootfile = next((element.get("full-path") for element in container.iter()
                         if element.tag.endswith("rootfile") and element.get("full-path")), None)
        if not rootfile:
            raise DocumentParseError("EPUB container names no package document.")
        opf_name = _epub_member("", rootfile)
        opf = _epub_xml(archive, opf_name)
        base = opf_name.rsplit("/", 1)[0] if "/" in opf_name else ""

        def local(element) -> str:
            return element.tag.rsplit("}", 1)[-1]

        titles = [" ".join((element.text or "").split()) for element in opf.iter() if local(element) == "title"]
        creators = [" ".join((element.text or "").split()) for element in opf.iter() if local(element) == "creator"]
        languages = [(element.text or "").strip() for element in opf.iter() if local(element) == "language"]
        dates = [(element.text or "").strip() for element in opf.iter() if local(element) == "date"]
        manifest = {element.get("id"): element for element in opf.iter()
                    if local(element) == "item" and element.get("id")}
        spine = [element for element in opf.iter() if local(element) == "itemref"]
        parts: list[str] = []
        skipped = 0
        output_chars = 0
        number = 0
        for itemref in spine:
            item = manifest.get(itemref.get("idref"))
            if item is None or (itemref.get("linear") or "yes").lower() == "no":
                skipped += 1
                continue
            if (item.get("media-type") or "").lower() not in _EPUB_TEXT_TYPES:
                skipped += 1
                continue
            markdown, heading = _epub_chapter_markdown(_epub_read(archive, _epub_member(base, item.get("href", ""))))
            if not markdown:
                continue
            number += 1
            section = f"## Chapter {number}" + (f": {heading}" if heading else "") + "\n\n" + markdown
            output_chars += len(section)
            if output_chars > MAX_EPUB_OUTPUT_CHARS:
                raise DocumentParseError(
                    f"Extracted EPUB text exceeds the {MAX_EPUB_OUTPUT_CHARS:,}-character limit.")
            parts.append(section)
    if not parts:
        raise DocumentParseError("EPUB has no readable chapter text in its spine.")
    title = next((value for value in titles if value), "")
    warnings = ["EPUB extraction reads spine chapters in order; images, styling, footnote placement and "
                "page numbers are not rendered. Chapter numbers count chapters with text, not the book's own numbering."]
    if skipped:
        warnings.append(f"{skipped} spine item(s) were non-linear or not XHTML and were skipped.")
    return {
        "markdown": "\n\n".join(parts), "engine": "epub",
        "title": title, "title_provenance": "EPUB package dc:title" if title else None,
        "authors": [value for value in creators if value][:20],
        "author_provenance": "EPUB package dc:creator" if any(creators) else None,
        "published_at": None, "date_provenance": None,
        "epub_package_dates": [value for value in dates if value][:5],
        "language": next((value for value in languages if value), None),
        "chapter_count": len(parts),
        "quality": {"status": "needs_review", "method": "heuristic", "text_fidelity_verified": False,
                    "bibliographic_metadata_verified": False, "body_usable": None, "body_usable_reasons": []},
        "warnings": warnings,
    }


def _table_markdown(table) -> str:
    rows = []
    for row in table.rows:
        cells = [cell.text.replace("\\", "\\\\").replace("|", "\\|").replace("\n", "<br>").strip() for cell in row.cells]
        rows.append(cells)
    if not rows or not any(cell.strip() for row in rows for cell in row):
        return ""
    columns = max(map(len, rows))
    if columns == 0:
        return ""
    # A blank Markdown header preserves all source rows as data instead of
    # pretending the document's first row was necessarily a header.
    lines = ["| " + " | ".join([""] * columns) + " |", "| " + " | ".join(["---"] * columns) + " |"]
    for row in rows:
        lines.append("| " + " | ".join(row + [""] * (columns - len(row))) + " |")
    return "\n".join(lines)


def _docx_text_box_quality(document, markdown: str) -> dict | None:
    """Check substantive text in standalone boxes and equivalent alternatives."""
    from docx.oxml.ns import qn
    from docx.text.paragraph import Paragraph

    text_box_tag = qn("w:txbxContent")
    paragraph_tag, hidden_tag = qn("w:p"), qn("w:vanish")
    ignored_ancestors = {qn("w:del"), qn("w:moveFrom"), text_box_tag}
    alternate_tag = _MC + "AlternateContent"
    groups: dict = {}
    confirmed: list[tuple[str, ...]] = []
    ambiguous = set()
    for box in document.element.body.iter(text_box_tag):
        ancestors = list(box.iterancestors())
        if any(parent.tag in ignored_ancestors for parent in ancestors):
            continue
        paragraphs = []
        for paragraph in box.iterchildren(paragraph_tag):
            if any(node.get(qn("w:val")) not in {"0", "false", "off"} for node in paragraph.iter(hidden_tag)):
                continue
            if text := " ".join(Paragraph(paragraph, None).text.split()):
                paragraphs.append(text)
        if not paragraphs:
            continue
        alternates = [index for index, parent in enumerate(ancestors) if parent.tag == alternate_tag]
        if not alternates:
            confirmed.append(tuple(paragraphs))
        elif len(alternates) == 1:
            index = alternates[0]
            branch = ancestors[index - 1] if index else box
            groups.setdefault(ancestors[index], {}).setdefault(branch, []).append(tuple(paragraphs))
        else:
            ambiguous.add(ancestors[alternates[-1]])

    equivalent = 0
    for alternate, contents in groups.items():
        branches = list(alternate)
        tags = {branch.tag for branch in branches}
        sequences = [contents.get(branch, []) for branch in branches]
        if (alternate not in ambiguous and tags == {_MC + "Choice", _MC + "Fallback"}
                and sum(branch.tag == _MC + "Fallback" for branch in branches) == 1
                and all(sequence == sequences[0] for sequence in sequences)):
            confirmed.extend(sequences[0])
            equivalent += 1
        else:
            ambiguous.add(alternate)
    if not confirmed and not ambiguous:
        return None

    # The existing Markdown conversion escapes literal table separators
    # and represents table cell line breaks with <br>.
    plain = " ".join(markdown.replace("\\|", "|").replace("<br>", " ").casefold().split())
    missing = sum(len(text) >= _DOCX_MATERIAL_TEXT_MIN_CHARS and any(c.isalnum() for c in text)
                  and text.casefold() not in plain for box in confirmed for text in box)
    return {"source_part": str(document.part.partname), "logical_nonempty_boxes": len(confirmed),
            "equivalent_alternate_content_groups": equivalent, "ambiguous_alternate_content_groups": len(ambiguous),
            "missing_material_paragraphs": missing, "material_paragraph_min_chars": _DOCX_MATERIAL_TEXT_MIN_CHARS}


def _docx_display_title(paragraph) -> str:
    from docx.enum.text import WD_ALIGN_PARAGRAPH

    if paragraph is None:
        return ""
    value = paragraph.text.strip()
    if not (5 <= len(value) <= 120) or "\n" in value or "\t" in value:
        return ""
    if paragraph.style.name == "Title":
        return value
    visible = [run for run in paragraph.runs if run.text.strip()]
    if (paragraph.alignment == WD_ALIGN_PARAGRAPH.RIGHT and visible
            and "".join(run.text for run in paragraph.runs).strip() == value
            and all(run.font.size is not None and run.font.size.pt >= 20 and run.font.hidden is not True
                    for run in visible)):
        return value
    return ""


def _parse_docx(content: bytes) -> dict:
    from docx import Document
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    _validate_docx_zip(content)
    document = Document(BytesIO(content))
    parts: list[str] = []
    output_chars = 0
    first_heading = ""
    leading_paragraph = None
    for block in document.iter_inner_content():
        text = ""
        if isinstance(block, Paragraph):
            text = block.text.strip()
            if not text:
                continue
            if not parts:
                leading_paragraph = block
            style_name = block.style.name if block.style is not None else ""
            match = re.fullmatch(r"Heading ([1-9])", style_name or "")
            if style_name == "Title" or match:
                if not first_heading:
                    first_heading = text
                level = min(int(match[1]), 6) if match else 1
                text = "#" * level + " " + text
        elif isinstance(block, Table):
            text = _table_markdown(block)
        if text:
            output_chars += len(text)
            if output_chars > MAX_OUTPUT_CHARS:
                raise DocumentParseError("Extracted text exceeds the 2,000,000-character limit.")
            parts.append(text)
    if not parts:
        raise DocumentParseError("DOCX has no extractable body text or tables.")
    markdown = "\n\n".join(parts)
    raw_core_title = document.core_properties.title
    core_title = raw_core_title.strip()
    title = core_title or first_heading
    provenance = "DOCX core properties dc:title" if core_title else "DOCX styled body heading" if first_heading else None
    warnings = ["DOCX extraction includes body paragraphs and simple tables; images, headers, footers, comments, nested tables, and tracked changes are not rendered."]
    if _WORD_FILENAME_TITLE.fullmatch(core_title) and (display_title := _docx_display_title(leading_paragraph)):
        title, provenance = display_title, "DOCX leading display title"
        warnings.append("The embedded title is a Microsoft Word filename. The displayed title comes from the opening body paragraph.")
    box_quality = _docx_text_box_quality(document, markdown)
    reasons = []
    if box_quality:
        warnings.append("DOCX body text boxes have source layout and positioning that are unavailable in the Markdown.")
        if box_quality["missing_material_paragraphs"]:
            reasons.append("docx_body_text_box_omission")
            warnings.append("Body text boxes contain material absent from the extracted text. Review the original DOCX.")
        if box_quality["ambiguous_alternate_content_groups"]:
            warnings.append("DOCX text box compatibility branches vary. Review their content in the original DOCX.")
    return {
        "markdown": markdown,
        "engine": "python-docx",
        "title": title, "title_provenance": provenance,
        "docx_core_title": raw_core_title,
        **({"quality": {"status": "needs_review", "method": "heuristic", "text_fidelity_verified": False,
                        "body_usable": False if reasons else None, "body_usable_reasons": reasons,
                        "docx_text_boxes": box_quality}} if box_quality else {}),
        **({"full_text": False, "content_scope": "suspect_text_extraction"} if reasons else {}),
        "warnings": warnings,
    }
