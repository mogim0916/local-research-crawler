"""Statistical glyph boundary fixtures adapted from the stored-text checks."""

from types import SimpleNamespace

import pytest

from local_crawler import documents
from scripts.collect_expansion_corpus import admission


STAT = "P /H11021 0.04. Means 8.2/H11006\n0.7. P /H11005 0.032."


@pytest.mark.parametrize(("pages", "corroborating", "reported"), [
    pytest.param([STAT], [1], [1], id="same-page-statistics"),
    pytest.param(["32 /H9262M.", STAT, "20 /H9262m."], [2], [1, 2, 3], id="neighboring-units"),
    pytest.param(["32 /H9262M and 50 /H9262m"], [], [], id="units-only"),
    pytest.param(["P /H11021 0.01. 8.2/H11006 0.7."], [], [], id="one-p-value"),
    pytest.param(["P /H11021 0.01. 8.2/H11006 0.7.", "P /H11005 0.032."], [], [], id="different-pages"),
    pytest.param(["P /H11021 0.03. P /H11005 0.04."], [], [], id="no-numeric-pair"),
    pytest.param(["Names /H11021 /H11006 /H11005 /H9262 are listed for lookup."], [], [], id="glyph-list"),
    pytest.param(["`P /H11021 0.04` and 'P /H11005 0.032' and \"8.2 /H11006 0.7\""], [], [], id="inline-literals"),
    pytest.param(["~~~text\n" + STAT + "\n~~~"], [], [], id="fenced-code"),
    pytest.param(["~~~\n" + STAT + "\n~~~\n" + STAT], [1], [1], id="literal-then-prose"),
    pytest.param(["~~~text\n" + STAT], [], [], id="unclosed-fence"),
    pytest.param(["fixtures/P /H11021 0.05. /work/P /H11005 0.032. /scores/8.2/H11006 0.7."],
                 [], [], id="paths"),
    pytest.param(["P /H110210 0.04. P /H11005suffix 0.032. 8.2 /H110060 0.7."], [], [], id="longer-names"),
    pytest.param(["P < 0.04. Mean 8.2 ± 0.7. P = 0.032. Unit 32 µM."], [], [], id="legible-operators"),
    pytest.param(["P /H11021 1.7. P /H11005 23. 8.2 /H11006 0.7."], [], [], id="outside-p-value-range"),
    pytest.param(["weight y/H9250 /H11001 /H12000 /H12001."], [], [], id="unrelated-glyphs"),
])
def test_statistical_glyph_diagnostic_needs_context_on_the_same_page(pages, corroborating, reported):
    metrics = [{"page_number": index, **documents._pdf_text_metrics(page)}
               for index, page in enumerate(pages, 1)]
    diagnostic = documents._pdf_statistical_glyph_diagnostic(metrics)
    assert (diagnostic or {}).get("corroborating_pages", []) == corroborating
    assert (diagnostic or {}).get("pages", []) == reported


def test_statistical_pdf_warning_leaves_literal_text_and_collector_admission_intact(monkeypatch):
    class StoredPage:
        def get_contents(self):
            return None

    first = "These are reported statistics. " * 26 + STAT
    second = "Further context for the measurement. " * 26
    texts = (first, second)
    monkeypatch.setattr("pypdf.PdfReader", lambda *args, **kwargs: SimpleNamespace(
        pages=[StoredPage(), StoredPage()], metadata=None, is_encrypted=False, trailer={},
    ))
    monkeypatch.setattr(documents, "_extract_pdf_page", lambda page, number, *_, **__: texts[number - 1])
    parsed = documents.parse_document_bytes(b"%PDF-synthetic-stored-text", ".pdf")
    assert parsed["markdown"] == f"## Page 1\n\n{first}\n\n## Page 2\n\n{second}"
    assert parsed["quality"]["statistical_glyph_name_diagnostic"]["pages"] == [1]
    assert parsed["quality"]["body_usable_reasons"] == []
    assert any("statistical expressions on PDF pages 1" in warning for warning in parsed["warnings"])
    assert admission(parsed, "https://example.org/observed.pdf", "application/pdf") == (True, "document_main_text")
