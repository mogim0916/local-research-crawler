from io import BytesIO
from concurrent.futures import ThreadPoolExecutor
import logging
from zipfile import ZIP_DEFLATED, ZipFile

import pytest
from docx import Document
from pypdf import PdfReader, PdfWriter, get_configuration
from pypdf.generic import (ArrayObject, DecodedStreamObject, DictionaryObject,
                          NameObject, NumberObject)

from local_crawler import documents, pdf_layout_worker, xml_package
from local_crawler.documents import DocumentParseError, parse_document_bytes


def make_pdf(*texts: str | None, encrypted: bool = False) -> bytes:
    writer = PdfWriter()
    for text in texts:
        page = writer.add_blank_page(width=612, height=792)
        if text is not None:
            font = DictionaryObject({NameObject("/Type"): NameObject("/Font"), NameObject("/Subtype"): NameObject("/Type1"), NameObject("/BaseFont"): NameObject("/Helvetica")})
            page[NameObject("/Resources")] = DictionaryObject({NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})})
            stream = DecodedStreamObject()
            stream.set_data(f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode("ascii"))
            page[NameObject("/Contents")] = stream
    writer.add_metadata({"/Title": "Research sample"})
    if encrypted:
        writer.encrypt("secret")
    buffer = BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


@pytest.fixture
def plain_reader(monkeypatch):
    """The reader without positions alone, as if the layout reader could not read any page."""
    monkeypatch.setattr(pdf_layout_worker, "read_layout", lambda *args, **options: {})


def docx_bytes(document) -> bytes:
    buffer = BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def test_pdf_extracts_page_order_title_and_blank_page_warning():
    result = parse_document_bytes(make_pdf("First page", None, "Third page"), ".PDF")
    assert result["title"] == "Research sample"
    assert result["engine"] == "pdf_layout"
    assert result["markdown"].index("First page") < result["markdown"].index("Third page")
    assert "## Page 3" in result["markdown"]
    assert any("pages: 2" in warning for warning in result["warnings"])


def test_image_only_or_blank_pdf_requests_ocr():
    with pytest.raises(DocumentParseError, match="require OCR"):
        parse_document_bytes(make_pdf(None), ".pdf")


def test_pdf_metadata_author_and_quality_do_not_invent_publication_date():
    writer = PdfWriter(clone_from=PdfReader(BytesIO(make_pdf("Source text"))))
    writer.add_metadata({"/Author": "David Jerison", "/CreationDate": "D:20000101000000Z"})
    stream = BytesIO()
    writer.write(stream)
    result = parse_document_bytes(stream.getvalue(), ".pdf")
    assert result["authors"] == ["David Jerison"]
    assert result["published_at"] is None
    assert result["quality"]["model_reviewed"] is False
    assert result["quality"]["math_layout_verified"] is False
    assert result["quality"]["bibliographic_metadata_verified"] is False
    assert result["title_provenance"] == "PDF metadata /Title"
    assert result["author_provenance"] == "PDF metadata /Author"
    assert any("stale or incorrect" in warning for warning in result["warnings"])
    assert result["page_count"] == 1
    assert any("equations" in warning for warning in result["warnings"])


def test_encrypted_pdf_fails_clearly():
    with pytest.raises(DocumentParseError, match="암호를 입력"):
        parse_document_bytes(make_pdf("Private", encrypted=True), ".pdf")


def test_pdf_page_limit(monkeypatch):
    monkeypatch.setattr(documents, "MAX_PDF_PAGES", 1)
    result = parse_document_bytes(make_pdf("One", "Two"), ".pdf")
    assert result["coverage"]["status"] == "partial"
    assert result["page_window"] == "1"
    assert result["next_pages"] == "2-2"
    assert "Two" not in result["markdown"]


def test_text_over_the_limit_of_one_reading_comes_with_the_next(monkeypatch):
    monkeypatch.setattr(documents, "MAX_OUTPUT_CHARS", 9)
    result = parse_document_bytes(make_pdf("One", "Two", "Three", "Four"), ".pdf")
    assert (result["page_window"], result["next_pages"], result["full_text"]) == ("1-2", "3-4", False)
    assert "Two" in result["markdown"] and "Three" not in result["markdown"]
    assert any("it ends after page 2" in warning for warning in result["warnings"])
    with pytest.raises(DocumentParseError, match="character limit"):
        parse_document_bytes(make_pdf("One page is too long"), ".pdf")


def test_pdf_stream_limit(plain_reader, monkeypatch):
    monkeypatch.setattr(documents, "MAX_PDF_PAGE_STREAM_BYTES", 10)
    with pytest.raises(DocumentParseError, match="content streams"):
        parse_document_bytes(make_pdf("Long enough"), ".pdf")


def test_pdf_compressed_stream_limit_restores_configuration(plain_reader, monkeypatch):
    writer = PdfWriter(clone_from=PdfReader(BytesIO(make_pdf("x" * 1000))))
    writer.pages[0].compress_content_streams()
    buffer = BytesIO()
    writer.write(buffer)
    prior_configuration = get_configuration()
    monkeypatch.setattr(documents, "MAX_PDF_PAGE_STREAM_BYTES", 64)
    with pytest.raises(DocumentParseError, match="parser_limit_reached on page 1"):
        parse_document_bytes(buffer.getvalue(), ".pdf")
    assert get_configuration() is prior_configuration
    # The temporary small decoder cap must not leak to a different consumer.
    assert len(PdfReader(BytesIO(buffer.getvalue())).pages[0].get_contents().get_data()) > 64


def make_form_pdf(invocations: int, *, pages: int = 1, padding: int = 0) -> bytes:
    """Each page draws one shared-per-page form; padding adds inert graphics operators."""
    writer = PdfWriter(clone_from=PdfReader(BytesIO(make_pdf(*["Page prefix"] * pages))))
    for page in writer.pages:
        form = DecodedStreamObject()
        form.update({NameObject("/Type"): NameObject("/XObject"),
                     NameObject("/Subtype"): NameObject("/Form"),
                     NameObject("/BBox"): ArrayObject([NumberObject(v) for v in [0, 0, 612, 792]]),
                     NameObject("/Resources"): page["/Resources"]})
        form.set_data(b"BT /F1 12 Tf 72 700 Td (Repeated form text) Tj ET" + b"\nq Q" * padding)
        form_ref = writer._add_object(form)
        page[NameObject("/Resources")] = DictionaryObject({
            **page["/Resources"],
            NameObject("/XObject"): DictionaryObject({NameObject("/Form1"): form_ref}),
        })
        stream = DecodedStreamObject()
        stream.set_data(page.get_contents().get_data() + b"\n/Form1 Do" * invocations)
        page[NameObject("/Contents")] = stream
    buffer = BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


def test_pdf_form_limit_rejects_partial_text_even_when_logging_disabled(plain_reader, monkeypatch):
    content = make_form_pdf(documents.MAX_PDF_FORM_INVOCATIONS_PER_PAGE + 1)
    monkeypatch.setattr(logging.getLogger("pypdf._page"), "disabled", True)
    # The public parser returns text after dropping the final form; the crawler
    # must reject this result instead of counting it as a complete document.
    public_text = PdfReader(BytesIO(content)).pages[0].extract_text()
    assert "Page prefix" in public_text
    prior_configuration = get_configuration()
    with pytest.raises(DocumentParseError, match="form XObject limit"):
        parse_document_bytes(content, ".pdf")
    assert get_configuration() is prior_configuration


def test_pdf_form_boundary_matches_public_parser_and_concurrent_failure_is_isolated(plain_reader):
    cap = documents.MAX_PDF_FORM_INVOCATIONS_PER_PAGE
    good, limited = make_form_pdf(cap), make_form_pdf(cap + 1)
    expected = PdfReader(BytesIO(good)).pages[0].extract_text().strip()
    with ThreadPoolExecutor(max_workers=2) as executor:
        failed = executor.submit(parse_document_bytes, limited, ".pdf")
        successful = executor.submit(parse_document_bytes, good, ".pdf")
        with pytest.raises(DocumentParseError, match="form XObject limit"):
            failed.result()
        result = successful.result()
    assert result["markdown"] == f"## Page 1\n\n{expected}"
    assert result["markdown"].count("Repeated form text") == cap


def test_pdf_figure_scale_form_count_is_readable():
    # Real papers draw attention maps and plots as ~1,000 small forms per page;
    # the former 200-form cap rejected those documents entirely.
    result = parse_document_bytes(make_form_pdf(1200), ".pdf")
    assert result["markdown"].count("Repeated form text") == 1200


def test_pdf_repeated_heavy_form_is_bounded_per_document(plain_reader, monkeypatch):
    # pypdf re-parses a form at every invocation. Each page stays under the
    # per-page count cap, but the second page exhausts the document budget.
    content = make_form_pdf(4, pages=2, padding=200)
    form_bytes = len(PdfReader(BytesIO(content)).pages[0]["/Resources"]["/XObject"]["/Form1"].get_data())
    monkeypatch.setattr(documents, "MAX_PDF_FORM_PARSE_BYTES", form_bytes * 6)
    parsed = []
    original = documents._extract_pdf_page

    def counting(page, number, budget, **kwargs):
        try:
            return original(page, number, budget, **kwargs)
        finally:
            parsed.append((number, budget.parsed_bytes))

    monkeypatch.setattr(documents, "_extract_pdf_page", counting)
    result = parse_document_bytes(content, ".pdf")
    assert result["coverage"]["extracted"] == 1 and "[Pages 2-2 not extracted]" in result["markdown"]
    assert any("page 2: form XObject content exceeds" in warning for warning in result["warnings"])
    # Counting stops at the first form beyond the budget; nothing is parsed after it.
    assert parsed == [(1, form_bytes * 4), (2, form_bytes * 7)]
    monkeypatch.setattr(documents, "MAX_PDF_FORM_PARSE_BYTES", form_bytes * 8)
    assert parse_document_bytes(content, ".pdf")["markdown"].count("Repeated form text") == 8


def test_pdf_nested_form_decoder_limit_cannot_silently_drop_text(plain_reader, monkeypatch):
    writer = PdfWriter(clone_from=PdfReader(BytesIO(make_form_pdf(1))))
    form = writer.pages[0]["/Resources"]["/XObject"]["/Form1"]
    form.set_data(b"BT /F1 12 Tf 72 700 Td (" + b"x" * 1000 + b") Tj ET")
    writer.pages[0]["/Resources"]["/XObject"][NameObject("/Form1")] = writer._add_object(
        form.flate_encode()
    )
    buffer = BytesIO()
    writer.write(buffer)
    monkeypatch.setattr(documents, "MAX_PDF_PAGE_STREAM_BYTES", 64)
    monkeypatch.setattr(logging.getLogger("pypdf._page"), "disabled", True)
    with pytest.raises(DocumentParseError, match="incomplete form.*LimitReachedError"):
        parse_document_bytes(buffer.getvalue(), ".pdf")


def test_pdf_invalid_unicode_cmap_is_explicit_parse_failure(plain_reader):
    writer = PdfWriter(clone_from=PdfReader(BytesIO(make_pdf("x"))))
    cmap = DecodedStreamObject()
    cmap.set_data(b"""/CIDInit /ProcSet findresource begin
12 dict begin begincmap
/CIDSystemInfo << /Registry (Adobe) /Ordering (UCS) /Supplement 0 >> def
/CMapName /Broken-Unicode def /CMapType 2 def
1 begincodespacerange <00> <FF> endcodespacerange
1 beginbfchar <78> <D800> endbfchar
endcmap CMapName currentdict /CMap defineresource pop end end""")
    writer.pages[0]["/Resources"]["/Font"]["/F1"][NameObject("/ToUnicode")] = writer._add_object(cmap)
    buffer = BytesIO()
    writer.write(buffer)
    # pypdf preserves the undecodable lone surrogate, which cannot be saved as
    # UTF-8 text. Reject at the parser boundary instead of a late archive error.
    assert "\ud800" in PdfReader(BytesIO(buffer.getvalue())).pages[0].extract_text()
    with pytest.raises(DocumentParseError, match="undecodable Unicode"):
        parse_document_bytes(buffer.getvalue(), ".pdf")


def test_docx_preserves_paragraph_and_table_order():
    document = Document()
    document.core_properties.title = "연구 노트"
    document.add_heading("실험 결과", level=1)
    document.add_paragraph("표 이전 문장")
    table = document.add_table(rows=2, cols=2)
    table.cell(0, 0).text = "항목"
    table.cell(0, 1).text = "값"
    table.cell(1, 0).text = "A|B"
    table.cell(1, 1).text = "첫째\n둘째"
    document.add_paragraph("표 이후 문장")
    result = parse_document_bytes(docx_bytes(document), ".docx")
    assert result["title"] == "연구 노트"
    assert result["engine"] == "docx"
    assert "# 실험 결과" in result["markdown"]
    assert result["markdown"].index("표 이전") < result["markdown"].index("항목") < result["markdown"].index("표 이후")
    assert r"A\|B" in result["markdown"]
    assert "첫째<br>둘째" in result["markdown"]


def test_empty_docx_is_not_successful():
    with pytest.raises(DocumentParseError, match="no extractable"):
        parse_document_bytes(docx_bytes(Document()), ".docx")


def test_empty_docx_table_is_not_successful():
    document = Document()
    document.add_table(rows=2, cols=2)
    with pytest.raises(DocumentParseError, match="no extractable"):
        parse_document_bytes(docx_bytes(document), ".docx")


@pytest.mark.parametrize("content,suffix,pattern", [(b"hello", ".txt", "not a supported document"), (b"", ".pdf", "empty"), (b"<html>not pdf</html>", ".pdf", "not a PDF"), (b"not a zip", ".docx", "valid DOCX")])
def test_invalid_inputs(content, suffix, pattern):
    with pytest.raises(DocumentParseError, match=pattern):
        parse_document_bytes(content, suffix)


def test_input_limit_states_the_configured_size():
    content = make_pdf("Limit text") + b"\n%" + b"0" * (2 * 1024 * 1024)
    with pytest.raises(DocumentParseError, match=r"Document exceeds the 2 MiB input limit\."):
        parse_document_bytes(content, ".pdf", max_input_bytes=2 * 1024 * 1024)
    assert "Limit text" in parse_document_bytes(content, ".pdf", max_input_bytes=3 * 1024 * 1024)["markdown"]


def test_default_input_limit_is_fifty_mib():
    assert documents.MAX_INPUT_BYTES == 50 * 1024 * 1024
    with pytest.raises(DocumentParseError, match="50 MiB input limit"):
        parse_document_bytes(b"%PDF-1.7" + b"0" * documents.MAX_INPUT_BYTES, ".pdf")


def test_configured_input_limit_sets_declared_stream_limit(monkeypatch):
    seen = []
    monkeypatch.setattr(documents, "_extract_pdf",
                        lambda content, options, pages: seen.append(get_configuration().maximum_declared_stream_length) or
                        {"markdown": "text", "title": "", "authors": []})
    parse_document_bytes(b"%PDF-synthetic", ".pdf", max_input_bytes=40 * 1024 * 1024)
    parse_document_bytes(b"%PDF-synthetic", ".pdf")
    assert seen == [40 * 1024 * 1024, documents.MAX_INPUT_BYTES]


def test_docx_compressed_expansion_limit(monkeypatch):
    monkeypatch.setattr(xml_package, "MAX_PART_BYTES", 1024)
    buffer = BytesIO()
    with ZipFile(buffer, "w", ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", "<Types/>")
        archive.writestr("word/document.xml", "x" * 2048)
    with pytest.raises(DocumentParseError, match="expanded ZIP"):
        parse_document_bytes(buffer.getvalue(), ".docx")


def test_docx_rejects_entity_declarations_before_parser():
    buffer = BytesIO()
    with ZipFile(buffer, "w", ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", "<Types/>")
        archive.writestr("word/document.xml", '<!DOCTYPE document [<!ENTITY x "value">]><document/>')
    with pytest.raises(DocumentParseError, match="DTD/entity"):
        parse_document_bytes(buffer.getvalue(), ".docx")


def _make_unicode_signal_pdf(prefix_count, codepoint, suffix):
    # Exercise actual pypdf decoding with an explicit Unicode CMap rather than
    # asking a Type1 standard font to infer an unsupported Unicode character.
    writer = PdfWriter(clone_from=PdfReader(BytesIO(make_pdf("x" * prefix_count + suffix))))
    cmap = DecodedStreamObject()
    cmap.set_data((
        "/CIDInit /ProcSet findresource begin\n12 dict begin begincmap\n"
        "/CIDSystemInfo << /Registry (Adobe) /Ordering (UCS) /Supplement 0 >> def\n"
        "/CMapName /Synthetic-Signal def /CMapType 2 def\n"
        "1 begincodespacerange <00> <FF> endcodespacerange\n"
        f"1 beginbfchar <78> <{codepoint:04X}> endbfchar\n"
        "endcmap CMapName currentdict /CMap defineresource pop end end"
    ).encode("ascii"))
    writer.pages[0]["/Resources"]["/Font"]["/F1"][NameObject("/ToUnicode")] = writer._add_object(cmap)
    buffer = BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


def test_pdf_page_text_metrics_include_blank_physical_pages_and_exclude_generated_headers():
    result = parse_document_bytes(make_pdf("First text", None, "Last text"), ".pdf")
    metrics = result["page_text_metrics"]
    assert [page["page_number"] for page in metrics] == [1, 2, 3]
    assert [page["text_characters"] for page in metrics] == [len("First text"), 0, len("Last text")]
    for page in metrics:
        assert page["control_characters"] == page["replacement_characters"] == 0
        assert page["glyph_name_characters"] == page["glyph_name_runs"] == 0
        assert page["unassigned_codepoints"] == 0
        assert page["signal_codes"] == []
    quality = result["quality"]
    assert quality["text_page_count"] == 2
    assert quality["empty_text_pages"] == [2]
    assert quality["text_page_coverage_ratio"] == pytest.approx(2 / 3)
    assert quality["body_usable"] is None
    assert quality["body_usable_reasons"] == []
    assert quality["text_fidelity_verified"] is False
    assert result["content_scope"] == "pdf_text_unverified"
    assert result.get("full_text") is not True
    assert result["markdown"] == "## Page 1\n\nFirst text\n\n## Page 3\n\nLast text"


def test_multipage_hal_cover_without_other_text_is_metadata_only_and_literal_text_is_retained():
    cover = "HAL Id: hal-123456. To cite this version: Researcher, A synthetic study."
    result = parse_document_bytes(make_pdf(cover, None, None), ".pdf")
    assert result["content_scope"] == "cover_metadata_only"
    assert result["full_text"] is False
    assert result["quality"]["body_usable"] is False
    assert result["quality"]["body_usable_reasons"]
    assert result["quality"]["text_page_coverage_ratio"] == pytest.approx(1 / 3)
    assert result["quality"]["empty_text_pages"] == [2, 3]
    assert result["markdown"] == "## Page 1\n\n" + cover
    assert result["quality"]["text_fidelity_verified"] is False


@pytest.mark.parametrize("pages", [
    ("HAL Id: hal-123456. To cite this version: Example.", "The actual study body follows."),
    ("HAL Id: hal-123456. To cite this version: Example.",),
    ("HAL Id: hal-123456. Only one marker is present.", None),
    ("To cite this version: Example. Only one marker is present.", None),
    ("A normal text page followed by blank or image-only pages.", None, None),
    (None, "HAL Id: hal-123456. To cite this version: Example."),
])
def test_sparse_pdf_text_or_hal_marker_alone_does_not_claim_cover_only(pages):
    result = parse_document_bytes(make_pdf(*pages), ".pdf")
    assert result["content_scope"] == "pdf_text_unverified"
    assert result["quality"]["body_usable"] is None
    assert result["quality"]["body_usable_reasons"] == []
    assert result["quality"]["text_fidelity_verified"] is False
    assert result.get("full_text") is not True


def test_heavy_pdf_glyph_runs_are_flagged_without_replacement_characters_or_repair():
    glyph_text = " ".join(["/C8/D6/D3/D4"] * 50)
    clean_text = "This readable study text stays intact. " * 300
    result = parse_document_bytes(make_pdf(clean_text, glyph_text), ".pdf")
    damaged = result["page_text_metrics"][1]
    assert damaged["page_number"] == 2
    assert damaged["text_characters"] == len(glyph_text)
    assert damaged["glyph_name_characters"] == 600
    assert damaged["glyph_name_runs"] == 50
    assert damaged["replacement_characters"] == 0
    assert "severe_glyph_name_runs" in damaged["signal_codes"]
    assert "severe_glyph_name_runs" in result["quality"]["body_usable_reasons"]
    assert result["quality"]["body_usable"] is False
    assert result["content_scope"] == "suspect_text_extraction"
    assert result["full_text"] is False
    assert result["markdown"] == "## Page 1\n\n" + clean_text.strip() + "\n\n## Page 2\n\n" + glyph_text
    assert result["quality"]["text_fidelity_verified"] is False


@pytest.mark.parametrize("text", [
    "Math examples: A/B/C, x/y/z, 1/2, AB / CD / EF, and /AB/CD/EF.",
    "/C8/D6/D3/D4",
    " ".join(["/C8/D6/D3/D4"] * 41),  # 492 matched characters: below 500.
    "/C8/D6/D3/D4" * 100,  # One long run is not twenty separate runs.
])
def test_short_or_sparse_slash_notation_does_not_block_pdf_text(text):
    result = parse_document_bytes(make_pdf(text), ".pdf")
    assert result["quality"]["body_usable"] is None
    assert result["quality"]["body_usable_reasons"] == []
    assert result["content_scope"] == "pdf_text_unverified"
    assert "severe_glyph_name_runs" not in result["page_text_metrics"][0]["signal_codes"]
    assert result["markdown"] == "## Page 1\n\n" + text


@pytest.mark.parametrize("plain_characters,blocked", [(550, True), (551, False)])
def test_pdf_glyph_severity_requires_at_least_half_the_page_text(plain_characters, blocked):
    text = " ".join(["/C8/D6/D3/D4"] * 50) + " " + "a" * plain_characters
    result = parse_document_bytes(make_pdf(text), ".pdf")
    metric = result["page_text_metrics"][0]
    assert metric["glyph_name_characters"] == 600
    assert metric["text_characters"] == len(text)
    assert ("severe_glyph_name_runs" in metric["signal_codes"]) is blocked
    assert result["quality"]["body_usable"] is (False if blocked else None)


def test_pdf_aggregate_glyph_signal_can_detect_many_individually_short_pages():
    text = " ".join(["/C8/D6/D3/D4"] * 41)
    result = parse_document_bytes(make_pdf(text, text, text), ".pdf")
    assert sum(page["glyph_name_characters"] for page in result["page_text_metrics"]) == 1476
    assert all("severe_glyph_name_runs" not in page["signal_codes"] for page in result["page_text_metrics"])
    assert "severe_glyph_name_runs" in result["quality"]["body_usable_reasons"]
    assert result["quality"]["body_usable"] is False
    assert result["content_scope"] == "suspect_text_extraction"
    assert result["full_text"] is False


@pytest.mark.parametrize("control_count,plain_count,blocked", [(50, 950, True), (49, 451, False), (50, 951, False)])
def test_pdf_control_severity_requires_both_count_and_ratio(control_count, plain_count, blocked):
    text = "\x01" * control_count + "a" * plain_count
    result = parse_document_bytes(make_pdf(text), ".pdf")
    metric = result["page_text_metrics"][0]
    assert metric["control_characters"] == control_count
    assert metric["text_characters"] == len(text)
    assert ("severe_control_characters" in metric["signal_codes"]) is blocked
    assert result["quality"]["body_usable"] is (False if blocked else None)
    assert result["markdown"] == "## Page 1\n\n" + text
    if blocked:
        assert result["content_scope"] == "suspect_text_extraction"
        assert "severe_control_characters" in result["quality"]["body_usable_reasons"]
        assert result["full_text"] is False


@pytest.mark.parametrize("replacement_count,plain_count,blocked", [(50, 450, True), (49, 51, False), (50, 451, False)])
def test_pdf_replacement_severity_requires_both_count_and_ratio(replacement_count, plain_count, blocked):
    content = _make_unicode_signal_pdf(replacement_count, 0xFFFD, "a" * plain_count)
    result = parse_document_bytes(content, ".pdf")
    text = "\ufffd" * replacement_count + "a" * plain_count
    metric = result["page_text_metrics"][0]
    assert metric["replacement_characters"] == replacement_count
    assert metric["text_characters"] == len(text)
    assert ("severe_replacement_characters" in metric["signal_codes"]) is blocked
    assert result["quality"]["body_usable"] is (False if blocked else None)
    assert result["markdown"] == "## Page 1\n\n" + text
    if blocked:
        assert "severe_replacement_characters" in result["quality"]["body_usable_reasons"]
        assert result["content_scope"] == "suspect_text_extraction"
        assert result["full_text"] is False


def test_pdf_unassigned_unicode_is_counted_without_guessing_replacement_text():
    result = parse_document_bytes(_make_unicode_signal_pdf(3, 0x0378, "observed prose"), ".pdf")
    metric = result["page_text_metrics"][0]
    assert metric["unassigned_codepoints"] == 3
    assert metric["replacement_characters"] == 0
    assert result["markdown"] == "## Page 1\n\n" + "\u0378" * 3 + "observed prose"
    assert result["quality"]["body_usable"] is None
    assert result["quality"]["text_fidelity_verified"] is False


def test_pdf_plain_transliteration_is_neither_repaired_nor_claimed_verified():
    text = "Eto primer transliteratsii. Schrodinger equation: psi equals phi."
    result = parse_document_bytes(make_pdf(text), ".pdf")
    assert result["markdown"] == "## Page 1\n\n" + text
    assert result["quality"]["body_usable"] is None
    assert result["quality"]["text_fidelity_verified"] is False
    assert result["content_scope"] == "pdf_text_unverified"
    assert result.get("full_text") is not True
