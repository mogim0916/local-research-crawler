"""Synthetic text controls for legacy-font signals; no source PDF is bundled."""

import pytest

from local_crawler.documents import parse_document_bytes
from test_pdf_dingbat_quality import unicode_fixture


SIGNAL = "repeated_legacy_font_encoding"


def parse(text):
    return parse_document_bytes(unicode_fixture([text]), ".pdf")


def test_valid_nel_separators_and_multilingual_names_do_not_block_pdf():
    # Independent ASTRA-05 reproduction: exact ToUnicode NEXT LINE separators.
    text = ("Søren Østergård Łukasiewicz Œuvre\x85" * 12).strip()
    result = parse(text)
    assert result["markdown"] == "## Page 1\n\n" + text
    assert SIGNAL not in result["quality"]["body_usable_reasons"]
    assert result["quality"]["body_usable"] is None
    assert result["content_scope"] == "pdf_text_unverified"
    assert "full_text" not in result
    metric = result["page_text_metrics"][0]
    assert metric["c1_control_characters"] == metric["c1_whitespace_characters"] == 11
    assert metric["suspicious_c1_control_characters"] == 0
    assert "legacy_font_encoding_diagnostic" not in result["quality"]


def test_repeated_legacy_pattern_is_held_without_repairing_characters():
    text = ("phØnomØne maniŁre mŒme oø d\x92un " * 12).strip()
    result = parse(text)
    assert result["markdown"] == "## Page 1\n\n" + text
    assert result["quality"]["body_usable"] is False
    assert result["quality"]["body_usable_reasons"] == [SIGNAL]
    assert result["content_scope"] == "suspect_text_extraction"
    assert result["full_text"] is False
    assert result["quality"]["legacy_font_encoding_diagnostic"]["repair_applied"] is False
    assert any("rendered original" in warning for warning in result["warnings"])
    metric = result["page_text_metrics"][0]
    assert metric["c1_control_characters"] == 12
    assert metric["suspicious_c1_control_characters"] == 12
    assert metric["c1_whitespace_characters"] == 0
    assert metric["legacy_latin_distinct_letters"] == 4


@pytest.mark.parametrize("text", [
    "Ø is a legitimate letter. Søren Kierkegaard and Łódź. Œuvre et cœur.",
    "Søren Østergård Łódź Œuvre " * 40,
    "phØnomØne maniŁre mŒme " * 10 + "\x92" * 4,
    "phØnomØne mŒme " * 20 + "\x92" * 8,
    "aØ aŁ aŒ " * 3 + "\x92" * 8,
    "d\x92un " * 40,
    "L’œuvre peut être étudiée à l’université, où l’on écoute. " * 10,
])
def test_legitimate_letters_or_uncorroborated_controls_do_not_block(text):
    result = parse(text.strip())
    assert SIGNAL not in result["quality"]["body_usable_reasons"]
    assert result["quality"]["body_usable"] is None


def test_legacy_signal_requires_corroboration_on_the_same_page():
    result = parse_document_bytes(unicode_fixture([
        "phØnomØne maniŁre mŒme " * 20,
        "d\x92un " * 20,
    ]), ".pdf")
    assert result["quality"]["body_usable_reasons"] == []


@pytest.mark.parametrize("separator,held", [
    ("\x80", True), ("\x84", True), ("\x85", False), ("\x86", True), ("\x9f", True),
    ("\xa0", False), ("\u2028", False), ("\u2029", False),
])
def test_c1_boundaries_and_unicode_whitespace_preserve_exact_text(separator, held):
    text = ("Søren Østergård Łukasiewicz Œuvre" + separator) * 12 + "End."
    result = parse(text)
    assert result["markdown"] == "## Page 1\n\n" + text
    assert result["quality"]["body_usable_reasons"] == ([SIGNAL] if held else [])
    assert result["quality"]["body_usable"] is (False if held else None)
    metric = result["page_text_metrics"][0]
    is_c1 = 0x80 <= ord(separator) <= 0x9f
    assert metric["c1_control_characters"] == (12 if is_c1 else 0)
    assert metric["c1_whitespace_characters"] == (12 if is_c1 and separator.isspace() else 0)
    assert metric["suspicious_c1_control_characters"] == (12 if held else 0)


@pytest.mark.parametrize("suspicious_count,held", [(4, False), (5, True)])
def test_nel_does_not_contribute_to_suspicious_control_threshold(suspicious_count, held):
    text = "Søren Østergård Łukasiewicz Œuvre\x85" * 12 + "\x92" * suspicious_count + "End."
    result = parse(text)
    assert result["markdown"] == "## Page 1\n\n" + text
    assert result["quality"]["body_usable_reasons"] == ([SIGNAL] if held else [])
    metric = result["page_text_metrics"][0]
    assert metric["c1_control_characters"] == 12 + suspicious_count
    assert metric["c1_whitespace_characters"] == 12
    assert metric["suspicious_c1_control_characters"] == suspicious_count


@pytest.mark.parametrize("include_legacy_page", [False, True])
def test_mixed_nel_and_control_page_metrics_sum_without_cross_page_corroboration(include_legacy_page):
    pages = [
        "Søren Østergård Łukasiewicz Œuvre\x85" * 12 + "End.",
        "d\x92un " * 12 + "End.",
    ]
    if include_legacy_page:
        pages.append("phØnomØne maniŁre mŒme oø d\x92un " * 12 + "End.")
    result = parse_document_bytes(unicode_fixture(pages), ".pdf")
    assert result["markdown"] == "\n\n".join(f"## Page {i}\n\n{text}" for i, text in enumerate(pages, 1))
    assert result["quality"]["body_usable_reasons"] == ([SIGNAL] if include_legacy_page else [])
    diagnostic = result["quality"].get("legacy_font_encoding_diagnostic", {})
    assert diagnostic.get("pages", []) == ([3] if include_legacy_page else [])
    assert [page["signal_codes"] for page in result["page_text_metrics"][:2]] == [[], []]
    for key, expected in [("c1_control_characters", 36 if include_legacy_page else 24),
                          ("c1_whitespace_characters", 12),
                          ("suspicious_c1_control_characters", 24 if include_legacy_page else 12)]:
        assert result["quality"]["text_metrics"][key] == expected
        assert result["quality"]["text_metrics"][key] == sum(page[key] for page in result["page_text_metrics"])


def test_split_diaeresis_is_a_warning_and_preserves_names_and_math():
    text = "Schr¨ odinger and Schrödinger. x¨ y is a formula; ¨ is also a symbol."
    result = parse(text)
    assert result["markdown"] == "## Page 1\n\n" + text
    assert result["quality"]["body_usable"] is None
    assert result["quality"]["split_diaeresis_diagnostic"]["pages"] == [1]
    assert result["page_text_metrics"][0]["split_diaeresis_words"] == 1
    assert any("word searches" in warning for warning in result["warnings"])


@pytest.mark.parametrize("text", ["x¨ y", "ab¨ cde", "Schrödinger", "Schr¨\nodinger"])
def test_short_or_multiline_diaeresis_does_not_suggest_split_word(text):
    assert "split_diaeresis_diagnostic" not in parse(text)["quality"]
