"""Literal corpus identity must preserve mathematical and code distinctions."""
import importlib.util
from pathlib import Path

_spec = importlib.util.spec_from_file_location("expansion_collector", Path(__file__).resolve().parents[1] / "scripts/collect_expansion_corpus.py")
_module = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_module)


def test_superscript_is_not_ordinary_digit():
    assert _module.body_digest("x²") != _module.body_digest("x2")
    assert _module.legacy_normalized_body_digest("x²") == _module.legacy_normalized_body_digest("x2")


def test_code_indentation_and_line_boundaries_are_identity_significant():
    assert _module.body_digest("if x:\n    y()") != _module.body_digest("if x: y()")
    assert _module.body_digest("a\nb") != _module.body_digest("a b")


def test_exact_literal_repetition_has_identical_digest():
    text = "한글 x²\n    print(1)\n"
    assert _module.body_digest(text) == _module.digest(text.encode("utf-8"))
