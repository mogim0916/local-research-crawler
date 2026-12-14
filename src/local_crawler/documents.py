"""Bounded, text-only PDF and DOCX extraction for the Lite profile.

This parser does not run OCR, macros, external links, or an office application.
PDF layout is intentionally kept as page-separated text rather than inferred tables.
"""

from __future__ import annotations

from io import BytesIO
import re
import unicodedata
from zipfile import BadZipFile, ZipFile

MAX_INPUT_BYTES = 10 * 1024 * 1024
MAX_PDF_PAGES = 300
MAX_DOCUMENT_PAGES = 3000
MAX_DOCUMENT_CHARS = 6_000_000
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
# These are legitimate letters. Only their repeated co-occurrence inside Latin
# words with non-whitespace C1 controls is a review signal for the observed
# legacy font failure. Unicode NEXT LINE (U+0085) is a valid separator.
# Never use this pattern to replace letters or infer the intended language.
_PDF_LEGACY_LATIN = re.compile(r"(?<=[A-Za-z])[ØŒŁø]|[ØŒŁø](?=[A-Za-z])")
_PDF_SPLIT_DIAERESIS = re.compile(r"(?<!\w)[A-Za-z]{2,30}¨[ \t]{1,3}[A-Za-z]{3,30}(?!\w)")
_PDF_LEGACY_THRESHOLDS = {"minimum_suspicious_c1_controls_per_page": 5,
                          "minimum_latin_letter_occurrences_per_page": 12,
                          "minimum_distinct_latin_letters_per_page": 3}
_MC = "{http://schemas.openxmlformats.org/markup-compatibility/2006}"
_WORD_FILENAME_TITLE = re.compile(r"Microsoft Word\s+-\s+.+\.docx", re.IGNORECASE)
_DOCX_MATERIAL_TEXT_MIN_CHARS = 40


def _mib(size: int) -> str:
    mib = size / (1024 * 1024)
    return f"{mib:g} MiB" if mib >= 1 else f"{size} byte" + ("" if size == 1 else "s")


class DocumentParseError(ValueError):
    """The input cannot be safely converted by the lightweight parser."""


def parse_document_bytes(content: bytes, suffix: str, *, max_input_bytes: int = MAX_INPUT_BYTES,
                         pages: str | None = None, chapters: str | None = None) -> dict:
    """Extract a PDF/DOCX into Markdown and explicit extraction metadata.

    ``suffix`` is an extension, for example ``.pdf``. Empty or image-only
    documents raise rather than returning an apparent successful empty result.
    ``max_input_bytes`` is the operator-configured size limit; all other limits are fixed.
    """
    suffix = suffix.lower().strip()
    if suffix not in {".pdf", ".docx", ".epub", ".hwpx"}:
        raise DocumentParseError("Only .pdf, .docx, .epub and .hwpx documents are supported in Lite mode; legacy .hwp is unsupported.")
    if not isinstance(content, bytes) or not content:
        raise DocumentParseError("Document is empty or is not a byte string.")
    if len(content) > max_input_bytes:
        raise DocumentParseError(f"Document exceeds the {_mib(max_input_bytes)} input limit.")
    try:
        if pages is not None and suffix != ".pdf":
            raise DocumentParseError("pages is supported only for PDF documents.")
        if chapters is not None and suffix != ".epub":
            raise DocumentParseError("chapters is supported only for EPUB documents.")
        if suffix == ".hwpx":
            from .hwpx import parse_hwpx
            result = parse_hwpx(content)
        elif suffix == ".epub":
            from .epub import parse_epub
            result = parse_epub(content, chapters=chapters)
        else:
            result = _parse_pdf(content, max_input_bytes, pages=pages) if suffix == ".pdf" else _parse_docx(content)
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


def parse_range(value: str, total: int, *, window_limit: int = 300) -> tuple[int, int, str, bool]:
    """Validate a single 1-based inclusive range, clipping the last unit only."""
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{1,4}(?:-[0-9]{1,4})?", value.strip()):
        raise DocumentParseError("invalid_range: use N or A-B.")
    fields = value.strip().split("-")
    first, requested_last = int(fields[0]), int(fields[-1])
    if not 1 <= first <= requested_last <= MAX_DOCUMENT_PAGES or requested_last - first + 1 > window_limit:
        raise DocumentParseError(f"invalid_range: range must be within 1-3000 and at most {window_limit} units.")
    if first > total:
        raise DocumentParseError("invalid_range: first unit exceeds document length.")
    last = min(requested_last, total)
    return first, last, str(first) if first == last else f"{first}-{last}", last != requested_last


def extract_pdf_window(content: bytes, first: int, last: int, *, max_input_bytes: int = MAX_INPUT_BYTES) -> dict:
    if type(first) is not int or type(last) is not int:
        raise DocumentParseError("invalid_range: page numbers must be integers.")
    return parse_document_bytes(content, ".pdf", max_input_bytes=max_input_bytes, pages=f"{first}-{last}")


def pdf_parse_limits(max_input_bytes: int = MAX_INPUT_BYTES):
    """ContextVar-scoped pypdf limits shared by text extraction and layout views."""
    from pypdf import apply_configuration

    # pypdf >= 6.21.4 provides ContextVar-scoped limits. They are restored on
    # exit (including errors), so concurrent parses never alter global limits.
    return apply_configuration(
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
        page_tree_maximum_entries=30_000,
        page_tree_maximum_page_entries=30_000,
        xform_maximum_invocations_per_extraction=MAX_PDF_FORM_INVOCATIONS_PER_PAGE,
        jbig2dec_binary=None,
    )


def _parse_pdf(content: bytes, max_input_bytes: int = MAX_INPUT_BYTES, *, pages: str | None = None) -> dict:
    with pdf_parse_limits(max_input_bytes):
        return _extract_pdf(content) if pages is None else _extract_pdf(content, pages=pages)


_PDF_PERMISSIONS = {"print": "PRINT", "modify": "MODIFY", "extract_text_and_graphics": "EXTRACT",
                    "annotate_and_fill": "ADD_OR_MODIFY", "fill_forms": "FILL_FORM_FIELDS",
                    "extract_for_accessibility": "EXTRACT_TEXT_AND_GRAPHICS", "assemble": "ASSEMBLE_DOC",
                    "print_high_quality": "PRINT_TO_REPRESENTATION"}


def _open_encrypted_pdf(reader) -> dict:
    """Open a PDF that any viewer opens without a password; never guess passwords.

    Owner-password-only PDFs (common for public notices) carry an empty user
    password. Their declared permission flags are reported, not enforced or
    removed: the saved original keeps its encryption unchanged.
    """
    from pypdf.constants import UserAccessPermissions

    try:
        opened = reader.decrypt("")
    except Exception as exc:  # unsupported handler or missing crypto provider
        raise DocumentParseError("Encrypted PDF uses an unsupported encryption method "
                                 f"({type(exc).__name__}); provide an unlocked copy.") from exc
    if not opened:
        raise DocumentParseError("Encrypted PDF requires a password (encrypted_password_required); "
                                 "provide an unlocked copy.")
    flags = reader.user_access_permissions
    permissions = ({name: bool(flags & getattr(UserAccessPermissions, member))
                    for name, member in _PDF_PERMISSIONS.items()} if flags is not None else None)
    return {"encrypted": True, "opened_with": "empty_user_password", "permissions": permissions,
            "permissions_enforced_by_reader": False,
            "note": "The PDF opens without a password in any viewer. Declared permission flags are "
                    "reported as observed; the original bytes are preserved unchanged."}


def _extract_pdf(content: bytes, *, pages: str | None = None) -> dict:
    from pypdf import PdfReader
    from pypdf.errors import LimitReachedError

    if b"%PDF-" not in content[:1024]:
        raise DocumentParseError("Input is not a PDF document.")
    reader = PdfReader(BytesIO(content), strict=False)
    encryption = _open_encrypted_pdf(reader) if reader.is_encrypted else None
    page_count = len(reader.pages)
    if not page_count:
        raise DocumentParseError("PDF contains no pages.")
    if page_count > MAX_DOCUMENT_PAGES:
        raise DocumentParseError(f"document_too_long: PDF exceeds {MAX_DOCUMENT_PAGES} pages.")
    windowed = pages is not None or page_count > MAX_PDF_PAGES
    first, last, normalized, clipped = parse_range(pages or f"1-{min(page_count, MAX_PDF_PAGES)}", page_count,
                                                   window_limit=MAX_PDF_PAGES)
    extracted_count = last - first + 1
    page_blocks = {}

    parts: list[str] = []
    empty_pages: list[int] = []
    page_metrics: list[dict] = []
    first_page_text = ""
    total_stream_bytes = 0
    output_chars = 0
    form_budget = _FormParseBudget()
    for number in range(first, last + 1):
        page = reader.pages[number - 1]
        # Check aggregate content as well as the per-decoder limits above.
        # Parsing still occurs in-process; these bounds are not a substitute
        # for an isolated parser with a hard memory/time limit for hostile files.
        try:
            stream = page.get_contents()
            stream_size = len(stream.get_data()) if stream is not None else 0
            total_stream_bytes += stream_size
            if stream_size > MAX_PDF_PAGE_STREAM_BYTES or total_stream_bytes > MAX_PDF_TOTAL_STREAM_BYTES:
                raise DocumentParseError("PDF content streams exceed the Lite parsing limit.")
            page_text = _extract_pdf_page(page, number, form_budget)
        except LimitReachedError as exc:
            raise DocumentParseError(
                f"PDF parser_limit_reached on page {number}: {str(exc)[:250]} "
                "No partial document was saved. The original PDF may still be valid."
            ) from exc
        output_chars += len(page_text)
        if output_chars > MAX_OUTPUT_CHARS:
            raise DocumentParseError("Extracted text exceeds the 2,000,000-character limit.")
        if number == 1:
            first_page_text = page_text
        metrics = _pdf_text_metrics(page_text)
        metrics.update(page_number=number, signal_codes=_pdf_quality_signals(metrics, per_page=True))
        page_metrics.append(metrics)
        page_blocks[str(number)] = f"## Page {number}\n\n{page_text}"
        if not page_text:
            empty_pages.append(number)
            continue
        parts.append(f"## Page {number}\n\n{page_text}")

    if not parts:
        raise DocumentParseError("PDF has no extractable text; it may be scanned and require OCR.")
    warnings = ["PDF text extraction does not reconstruct complex tables, mathematical layout or figures, "
                "and does not perform OCR. Verify equations and diagrams against the original PDF."]
    if empty_pages:
        warnings.append("No text found on PDF pages: " + ", ".join(map(str, empty_pages)) + ".")
    metadata = reader.metadata
    title = metadata.title if metadata is not None else None
    author = metadata.author if metadata is not None else None
    if title or author:
        warnings.append("PDF title/author come from embedded document properties, which can be stale or incorrect; "
                        "they have not been verified against the visible title page.")
    if encryption:
        warnings.append("The PDF is encrypted with an owner password only and opened without a password; "
                        "its declared permission flags are recorded in pdf_encryption.")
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
                    "c1_control_characters", "c1_whitespace_characters", "suspicious_c1_control_characters",
                    "legacy_latin_letter_occurrences", "split_diaeresis_words",
                    *_PDF_MATH_GLYPH_FIELDS, *_PDF_STATISTICAL_GLYPH_FIELDS)
    }
    quality_metrics.update({key.removesuffix("s") + "_ratio":
                            round(quality_metrics[key] / max(quality_metrics["text_characters"], 1), 6)
                            for key in ("replacement_characters", "control_characters", "glyph_name_characters",
                                        "dingbat_characters", "mixed_dingbat_run_characters")})
    reasons = _pdf_quality_signals(quality_metrics, per_page=False)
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
    legacy_pages = [page["page_number"] for page in page_metrics
                    if "repeated_legacy_font_encoding" in page["signal_codes"]]
    split_pages = [page["page_number"] for page in page_metrics if page["split_diaeresis_words"]]
    if legacy_pages:
        warnings.append("Repeated non-whitespace C1 controls together with mixed Latin letters suggest a legacy font "
                        "encoding failure on PDF pages " + ", ".join(map(str, legacy_pages)) + ". "
                        "Accents and punctuation may be wrong. Compare the rendered original before "
                        "using this extraction as full text; no characters have been guessed or repaired.")
    if split_pages:
        warnings.append("Spacing diaeresis separates Latin word fragments on PDF pages "
                        + ", ".join(map(str, split_pages)) + ". Names and word searches may be affected; "
                        "compare accents with the rendered original. Extracted characters are retained.")
    normalized_cover = re.sub(r"\s+", " ", first_page_text).casefold()
    cover_only = (page_count > 1 and len(parts) == 1 and bool(first_page_text)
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
    result = {
        "markdown": markdown,
        "engine": "pypdf",
        "title": str(title).strip() if title else "",
        "title_provenance": "PDF metadata /Title" if title else None,
        "authors": [str(author).strip()] if author else [],
        "author_provenance": "PDF metadata /Author" if author else None,
        "published_at": None,
        "date_provenance": None,
        "page_count": page_count,
        **({"pdf_encryption": encryption} if encryption else {}),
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
                    "text_page_coverage_ratio": round(len(parts) / extracted_count, 6),
                    "page_coverage_verified": False,
                    "coverage_status": "pages_without_extracted_text" if empty_pages else "text_on_every_page_unverified",
                    "text_metrics": quality_metrics,
                    "metrics_basis": "extracted page text before generated Markdown headings; whitespace included",
                    "unicode_database_version": unicodedata.unidata_version,
                    "glyph_name_pattern": _GLYPH_NAME_RUN.pattern,
                    "signal_policy": "pdf-text-quality-v4",
                    **({"legacy_font_encoding_diagnostic": {
                        "policy": "repeated-c1-mixed-latin-v2", "pages": legacy_pages,
                        "control_metric": "suspicious_c1_control_characters",
                        "whitespace_excluded": True,
                        "observed_letters": "ØŒŁø", "repair_applied": False,
                        "interpretation": "Suspected encoding failure, not proof of corruption or meaning.",
                    }} if legacy_pages else {}),
                    **({"split_diaeresis_diagnostic": {
                        "policy": "latin-spacing-diaeresis-v1", "pages": split_pages,
                        "repair_applied": False,
                    }} if split_pages else {}),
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
                        "repeated_legacy_font_encoding": _PDF_LEGACY_THRESHOLDS,
                    }},
        "warnings": warnings,
    }
    if windowed:
        if clipped:
            result["warnings"].append("Requested last page exceeds page_count and was clipped.")
        result["markdown"], result["page_index"] = indexed_blocks(page_blocks, page_count, kind="Page")
        result.update(page_window=normalized, windows=[normalized],
                      coverage={"status": "complete" if extracted_count == page_count else "partial",
                                "extracted": extracted_count, "total": page_count,
                                "ratio": round(extracted_count / page_count, 6)},
                      next_pages=(f"{last + 1}-{min(last + MAX_PDF_PAGES, page_count)}"
                                  if last < page_count else None))
        result["quality"]["document_coverage_ratio"] = round(extracted_count / page_count, 6)
        if extracted_count < page_count:
            result["full_text"] = False
    return result


def document_index(page: dict, *, chapters: bool = False) -> dict:
    """Recover old PDF offsets from recorded exact page lengths, without heading heuristics."""
    key = "chapter_index" if chapters else "page_index"
    if isinstance(page.get(key), dict):
        return page[key]
    if chapters or page.get("engine") != "pypdf" or not page.get("page_text_metrics"):
        return {}
    index, position, text = {}, 0, page.get("markdown", "")
    for item in page["page_text_metrics"]:
        number, length = item["page_number"], item["text_characters"]
        if not length:
            # Legacy extraction omitted empty headings, but did inspect the
            # physical page. An empty exact span is evidence of that extraction.
            index[str(number)] = [min(position, len(text)), min(position, len(text))]
            continue
        prefix = f"## Page {number}\n\n"
        if not text.startswith(prefix, position):
            return {}
        end = position + len(prefix) + length
        if end > len(text):
            return {}
        index[str(number)] = [position, end]
        position = end + 2
    return index if position == len(text) + 2 else {}


def indexed_blocks(blocks: dict[str, str], total: int, *, kind: str = "Page") -> tuple[str, dict]:
    """Construct exact block offsets with explicit gaps, without parsing generated headings."""
    pieces, index, position, previous = [], {}, 0, 0
    for number in sorted(map(int, blocks)):
        if number > previous + 1:
            gap = f"[{kind}s {previous + 1}-{number - 1} not extracted]"
            pieces.append(gap)
            position += len(gap) + 2
        text = blocks[str(number)]
        index[str(number)] = [position, position + len(text)]
        pieces.append(text)
        position += len(text) + 2
        previous = number
    if previous < total:
        pieces.append(f"[{kind}s {previous + 1}-{total} not extracted]")
    markdown = "\n\n".join(pieces)
    if len(markdown) > MAX_DOCUMENT_CHARS:
        raise DocumentParseError("document_output_limit: merged document exceeds 6,000,000 characters.")
    return markdown, index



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
        "c1_control_characters": sum(0x80 <= ord(char) <= 0x9f for char in text),
        "c1_whitespace_characters": sum(0x80 <= ord(char) <= 0x9f and char.isspace() for char in text),
        "suspicious_c1_control_characters": sum(0x80 <= ord(char) <= 0x9f and not char.isspace() for char in text),
        "legacy_latin_letter_occurrences": len(_PDF_LEGACY_LATIN.findall(text)),
        "legacy_latin_distinct_letters": len(set(_PDF_LEGACY_LATIN.findall(text))),
        "split_diaeresis_words": sum(8 <= len(match[0].replace("¨", "").replace(" ", "")
                                              .replace("\t", "")) <= 64
                                     for match in _PDF_SPLIT_DIAERESIS.finditer(text)),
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
    if (per_page
            and metrics["suspicious_c1_control_characters"] >= _PDF_LEGACY_THRESHOLDS[
                "minimum_suspicious_c1_controls_per_page"]
            and metrics["legacy_latin_letter_occurrences"] >= _PDF_LEGACY_THRESHOLDS[
                "minimum_latin_letter_occurrences_per_page"]
            and metrics["legacy_latin_distinct_letters"] >= _PDF_LEGACY_THRESHOLDS[
                "minimum_distinct_latin_letters_per_page"]):
        signals.append("repeated_legacy_font_encoding")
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
            from .zip_safety import UnsafeZipError, validate_zip
            infos = archive.infolist()
            try:
                names = validate_zip(archive, max_entries=MAX_DOCX_ENTRIES,
                                     max_entry_bytes=MAX_DOCX_ENTRY_BYTES,
                                     max_expanded_bytes=MAX_DOCX_EXPANDED_BYTES,
                                     max_ratio=None, reject_nested=False)
            except UnsafeZipError as exc:
                raise DocumentParseError("DOCX " + str(exc)) from exc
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
