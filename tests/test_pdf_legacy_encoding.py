"""Synthetic text controls for legacy-font signals; no source PDF is bundled."""

import pytest

from local_crawler.documents import parse_document_bytes
from test_pdf_dingbat_quality import unicode_fixture


SIGNAL = "repeated_legacy_font_encoding"


def parse(text):
    return parse_document_bytes(unicode_fixture([text]), ".pdf")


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
