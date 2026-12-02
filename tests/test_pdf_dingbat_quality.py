"""Generated PDF controls from the independently reviewed Dingbat gate draft."""

from io import BytesIO

from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject
import pytest

from local_crawler.documents import parse_document_bytes

SIGNAL = "severe_mixed_dingbat_runs"


def unicode_fixture(pages):
    """Build small Unicode CMaps so the tests exercise pypdf's real text path."""
    encoding = {char: index for index, char in enumerate(sorted(set("".join(pages))), 1)}
    mappings = "\n".join(f"<{slot:02X}> <{ord(char):04X}>" for char, slot in encoding.items())
    writer = PdfWriter()
    cmap = DecodedStreamObject()
    cmap.set_data((
        "/CIDInit /ProcSet findresource begin\n12 dict begin begincmap\n"
        "/CIDSystemInfo << /Registry (Adobe) /Ordering (UCS) /Supplement 0 >> def\n"
        "/CMapName /Review-Draft-Font def /CMapType 2 def\n"
        "1 begincodespacerange <00> <FF> endcodespacerange\n"
        f"{len(encoding)} beginbfchar\n{mappings}\nendbfchar\n"
        "endcmap CMapName currentdict /CMap defineresource pop end end"
    ).encode("ascii"))
    font = DictionaryObject({
        NameObject("/Type"): NameObject("/Font"), NameObject("/Subtype"): NameObject("/Type1"),
        NameObject("/BaseFont"): NameObject("/Helvetica"),
        NameObject("/ToUnicode"): writer._add_object(cmap),
    })
    resources = DictionaryObject({NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})})
    for source in pages:
        page = writer.add_blank_page(width=612, height=792)
        page[NameObject("/Resources")] = resources
        stream = DecodedStreamObject()
        glyphs = bytes(encoding[char] for char in source).hex()
        stream.set_data(f"BT /F1 12 Tf 72 720 Td <{glyphs}> Tj ET".encode("ascii"))
        page[NameObject("/Contents")] = stream
    buffer = BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


def dense_text(run_size, run_count, dingbats, text_size):
    mixed = (("✣✱✧✶" * ((run_size + 3) // 4))[:run_size] + " ") * run_count
    body = mixed + "✩" * (dingbats - run_count * run_size)
    return body + "x" * (text_size - len(body))


def check_synthetic(label, pages, held):
    page = parse_document_bytes(unicode_fixture(pages), ".pdf")
    expected = "\n\n".join(f"## Page {i}\n\n{value}" for i, value in enumerate(pages, 1))
    assert page["markdown"] == expected, label
    assert page["quality"]["text_fidelity_verified"] is False
    assert page["quality"]["body_usable"] is (False if held else None), label
    assert page["quality"]["body_usable_reasons"] == ([SIGNAL] if held else [])
    assert all(SIGNAL not in metric["signal_codes"] for metric in page["page_text_metrics"])
    return {"fixture": label, "held": held, "metrics": page["quality"]["text_metrics"]}


def synthetic_cases():
    table = "✓ Found ✓ Compared ✗ Unknown ⟹ " * 400
    math = "∀x ∈ ℝ: ∑ ∫ ∂ ≤ ≥ ≠ ⊕ ∞ ⇒ ∇. ✷ " * 450
    ornament = "✩" * 2000 + " section title"
    palette = ("✦✧ ✿❀ ❁❃ ❉❊ " * 180).strip()
    examples = [
        ("math with repeated Dingbat proof marks", [math.strip()], False),
        ("check and cross marks among prose", [table.strip()], False),
        ("dense repeated title ornament", [ornament], False),
        ("paired decorative symbol samples", [palette], False),
        ("one dense symbol insert in a larger document",
         [dense_text(4, 60, 1200, 1700), "Mathematical narrative. " * 300 + "End."], False),
        ("exact minimum symbol count", [dense_text(4, 32, 1000, 1500)], True),
        ("one below minimum symbol count", [dense_text(4, 32, 999, 1500)], False),
        ("exact 30 percent Dingbat ratio", [dense_text(4, 75, 1200, 4000)], True),
        ("below 30 percent Dingbat ratio", [dense_text(4, 75, 1200, 4001)], False),
        ("exact 32 mixed runs", [dense_text(8, 32, 1300, 3500)], True),
        ("one below minimum mixed-run count", [dense_text(8, 31, 1300, 3500)], False),
        ("exact five percent mixed-run ratio", [dense_text(4, 50, 1400, 4000)], True),
        ("below five percent mixed-run ratio", [dense_text(4, 50, 1400, 4001)], False),
    ]
    return examples


@pytest.mark.parametrize("label,pages,held", synthetic_cases())
def test_document_dingbat_quality_gate_keeps_exact_mapped_text(label, pages, held):
    check_synthetic(label, pages, held)
