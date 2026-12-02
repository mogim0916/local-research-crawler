from io import BytesIO

from docx import Document
from docx.oxml import parse_xml
import pytest

from local_crawler.documents import parse_document_bytes
from scripts.collect_expansion_corpus import admission


URL = "https://example.edu/source-handout.docx"
MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
FILENAME_TITLE = "Microsoft Word - Reading Guide.docx"
DISPLAY_TITLE = "Reading and Evaluating Sources"
INSTRUCTIONS = "Follow the handout instructions and review every entry before submitting the bibliography."
BOX_TEXT = "This example entry identifies a distinct source referenced by the assignment."


def handout(*, box_text=None, fallback=None, emitted=False, title=FILENAME_TITLE, style="Title"):
    document = Document()
    document.core_properties.title = title
    document.add_paragraph(DISPLAY_TITLE, style=style)
    document.add_paragraph(" ".join([INSTRUCTIONS] * 8))
    if emitted:
        document.add_table(rows=1, cols=1).cell(0, 0).text = box_text
    if box_text is not None:
        document.add_paragraph()._p.append(parse_xml(f"""
        <w:r xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"
             xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006"
             xmlns:v="urn:schemas-microsoft-com:vml"
             xmlns:wps="http://schemas.microsoft.com/office/word/2010/wordprocessingShape">
          <mc:AlternateContent>
            <mc:Choice Requires="wps"><w:drawing><wps:txbx>
              <w:txbxContent><w:p><w:r><w:t>{box_text}</w:t></w:r></w:p></w:txbxContent>
            </wps:txbx></w:drawing></mc:Choice>
            <mc:Fallback><w:pict><v:shape><v:textbox>
              <w:txbxContent><w:p><w:r><w:t>{fallback}</w:t></w:r></w:p></w:txbxContent>
            </v:textbox></v:shape></w:pict></mc:Fallback>
          </mc:AlternateContent>
        </w:r>"""))
    output = BytesIO()
    document.save(output)
    return output.getvalue()


def test_docx_material_text_box_omission_blocks_admission_without_rewriting_body():
    control = parse_document_bytes(handout(), ".docx")
    omitted = parse_document_bytes(handout(box_text=BOX_TEXT, fallback=BOX_TEXT), ".docx")
    assert control["markdown"] == omitted["markdown"]
    assert admission(control, URL, MIME) == (True, "document_main_text")
    assert admission(omitted, URL, MIME) == (False, "explicit_non_full_text_scope")
    assert omitted["full_text"] is False and omitted["content_scope"] == "suspect_text_extraction"
    quality = omitted["quality"]
    assert quality["body_usable"] is False and quality["body_usable_reasons"] == ["docx_body_text_box_omission"]
    boxes = quality["docx_text_boxes"]
    assert (boxes["logical_nonempty_boxes"], boxes["equivalent_alternate_content_groups"],
            boxes["missing_material_paragraphs"]) == (1, 1, 1)


def test_docx_alternate_content_with_different_branches_is_ambiguous():
    page = parse_document_bytes(handout(box_text=BOX_TEXT, fallback=BOX_TEXT + " Different source."), ".docx")
    assert page["quality"]["docx_text_boxes"]["ambiguous_alternate_content_groups"] == 1
    assert page["quality"]["body_usable_reasons"] == []
    assert admission(page, URL, MIME) == (True, "document_main_text")


def test_docx_text_box_content_already_in_body_does_not_trigger_hold():
    page = parse_document_bytes(handout(box_text=BOX_TEXT, fallback=BOX_TEXT, emitted=True), ".docx")
    assert BOX_TEXT in page["markdown"] and page["quality"]["docx_text_boxes"]["missing_material_paragraphs"] == 0
    assert admission(page, URL, MIME) == (True, "document_main_text")


@pytest.mark.parametrize(("title", "style", "display", "provenance"), [
    (FILENAME_TITLE, "Title", DISPLAY_TITLE, "DOCX leading display title"),
    (FILENAME_TITLE, "Normal", FILENAME_TITLE, "DOCX core properties dc:title"),
    ("Document properties title", "Title", "Document properties title", "DOCX core properties dc:title"),
])
def test_docx_leading_title_replaces_only_filename_core_title(title, style, display, provenance):
    page = parse_document_bytes(handout(title=title, style=style), ".docx")
    assert page["title"] == display and page["title_provenance"] == provenance
    assert page["docx_core_title"] == title
