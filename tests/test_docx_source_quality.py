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


def handout(*, box_text=None, fallback=None, title=FILENAME_TITLE, style="Title"):
    document = Document()
    document.core_properties.title = title
    document.add_paragraph(DISPLAY_TITLE, style=style)
    document.add_paragraph(" ".join([INSTRUCTIONS] * 8))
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


def test_a_text_box_is_part_of_the_body_and_told_once():
    control = parse_document_bytes(handout(), ".docx")
    page = parse_document_bytes(handout(box_text=BOX_TEXT, fallback=BOX_TEXT), ".docx")
    assert page["markdown"] == control["markdown"] + "\n\n" + BOX_TEXT
    assert admission(control, URL, MIME) == admission(page, URL, MIME) == (True, "document_main_text")


def test_of_two_versions_of_a_text_box_the_newer_one_is_read():
    page = parse_document_bytes(handout(box_text=BOX_TEXT, fallback="An older version for older programs."), ".docx")
    assert BOX_TEXT in page["markdown"] and "older version" not in page["markdown"]


@pytest.mark.parametrize(("title", "style", "display", "provenance"), [
    (FILENAME_TITLE, "Title", DISPLAY_TITLE, "DOCX leading display title"),
    (FILENAME_TITLE, "Normal", FILENAME_TITLE, "DOCX core properties dc:title"),
    ("Document properties title", "Title", "Document properties title", "DOCX core properties dc:title"),
])
def test_docx_leading_title_replaces_only_filename_core_title(title, style, display, provenance):
    page = parse_document_bytes(handout(title=title, style=style), ".docx")
    assert page["title"] == display and page["title_provenance"] == provenance
    assert page["docx_core_title"] == title
