from io import BytesIO

from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject
import pytest

from local_crawler import documents
from scripts.collect_expansion_corpus import admission


BRACES = "/bracehtipupleft /bracehtipdownright/bracehtipdownleft /bracehtipupright"


@pytest.mark.parametrize(("body", "expected_matches", "warns"), [
    pytest.param(f"∀x∆{BRACES}\n∀y∆{BRACES}", 2, True, id="two-underbraces"),
    pytest.param("ν ∈ /llbracketx/rrbracketB and π ∈ /llbrackety/rrbracketB", 2, True, id="paired-brackets"),
    pytest.param("A(x)=/summation.disp\nλ∈K\nVar/parenleft.alt1E", 2, True, id="known-dotted-variants"),
    pytest.param("ν ∈ /llbracketx/rrbracketB", 1, False, id="below-threshold"),
    pytest.param('The labels are "ν ∈ /llbracketx/rrbracketB" and `A(x)=/summation.disp`. Also \'a∈/divides.alt0\'.',
                 0, False, id="quoted-code"),
    pytest.param("∀ x: /var/fonts/summation.disp, /home/u/divides.alt0, https://host/dir/parenleft.alt1, "
                 "/srv/llbracketx/rrbracket, /llbracketx/rrbracket/cache", 0, False, id="paths-and-urls"),
    pytest.param("x∈A /summation.disp.txt /divides.alt0/data C:/tmp/parenright.alt1", 0, False, id="dotted-filenames"),
    pytest.param('A(x)= use "/divides.alt0" and "/summation.disp" from the project.', 0, False, id="quoted-paths"),
    pytest.param(f"The font uses {BRACES}. It also recognizes /llbracket and /rrbracket, "
                 "/summation.disp and /divides.alt0.", 0, False, id="glyph-list-in-prose"),
    pytest.param("∀x /llbracket /rrbracket ∀y /llbracket /rrbracket", 0, False, id="empty-brackets"),
    pytest.param("For x∈F: A/B/C and alpha/beta/gamma; route /resolve/formula2.", 0, False, id="ordinary-slashes"),
    pytest.param("Հայերեն նախադասություն։ Ավելին։ Այստեղ կա նախադասություն։", 0, False, id="armenian"),
    pytest.param("Since 412 = 13 (mod 399), the residual is 13.", 0, False, id="modular-equality"),
    pytest.param("the boxes, which in this case is 412 = 13 .", 0, False, id="flattened-fraction"),
    pytest.param("ν ∈ /llbracketx/rrbracketB, A(x)=/parenleft.alt1E(Y)", 2, True, id="compact-capital-suffix"),
    pytest.param("∀x /summation.dispersion and /parenleft.alt1suffix", 0, False, id="longer-dotted-names"),
    pytest.param("ν ∈ K /divides.alt0more plus /parenright.alt100prefix", 0, False, id="longer-numbered-names"),
    pytest.param("ν∈K /llbracketx/rrbracketSuffix and /llbrackety/rrbracketSuffix", 0, False, id="longer-bracket-name"),
    pytest.param("x∈A; ./summation.disp and ./divides.alt0", 0, False, id="current-directory-paths"),
    pytest.param("x∈A; fonts/summation.disp and fonts/divides.alt0", 0, False, id="relative-font-paths"),
])
def test_formula_glyph_diagnostic_requires_observed_boundary_and_context(body, expected_matches, warns):
    metrics = {"page_number": 3, **documents._pdf_text_metrics(body)}
    assert sum(value for key, value in metrics.items() if key.startswith("math_glyph_name_")) == expected_matches
    diagnostic = documents._pdf_math_glyph_diagnostic([metrics])
    if warns:
        assert diagnostic is not None and diagnostic["pages"] == [3]
    else:
        assert diagnostic is None


def test_pdf_formula_glyph_warning_preserves_page_text_and_admission():
    formula = "A(x)=/summation.disp and B(y)=/divides.alt0"
    body = formula + " " + "This PDF paragraph provides scholarly context for the source formula. " * 10
    escaped = body.replace("(", r"\(").replace(")", r"\)")
    writer = PdfWriter()
    page = writer.add_blank_page(width=612, height=792)
    font = writer._add_object(DictionaryObject({
        NameObject("/Type"): NameObject("/Font"), NameObject("/Subtype"): NameObject("/Type1"),
        NameObject("/BaseFont"): NameObject("/Helvetica"),
    }))
    page[NameObject("/Resources")] = DictionaryObject({NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})})
    stream = DecodedStreamObject()
    stream.set_data(f"BT /F1 12 Tf 10 700 Td ({escaped}) Tj ET".encode("ascii"))
    page[NameObject("/Contents")] = writer._add_object(stream)
    output = BytesIO()
    writer.write(output)

    parsed = documents.parse_document_bytes(output.getvalue(), ".pdf")
    assert parsed["markdown"] == "## Page 1\n\n" + body.rstrip()
    assert parsed["quality"]["math_glyph_name_diagnostic"]["pages"] == [1]
    assert parsed["quality"]["body_usable_reasons"] == []
    assert admission(parsed, "https://example.org/source.pdf", "application/pdf") == (True, "document_main_text")
