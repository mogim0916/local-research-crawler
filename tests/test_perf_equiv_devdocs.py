"""DevDocs request-local exclusions and section-local protected-block regressions."""

from types import SimpleNamespace

import pytest

from local_crawler import devdocs, doc_passages, doc_sections, doc_selection


def page(markdown):
    return {"url": "https://example.test/guide.md", "title": "Guide",
            "markdown": markdown, "engine": "markdown-source", "devdocs": {}}


@pytest.mark.parametrize("newline", ["\n", "\r\n", "\r", "\u2028"])
def test_section_local_structure_after_unclosed_comment(newline):
    text = newline.join([
        "<!-- broken comment", "# 표와 코드", "````python", "# inside fence",
        "```", "````", "<table>", "<table>", "inside table", "</table>",
        "</table>", "| a | b |", "| --- | --- |", "# next", "일반 문장", "",
    ])
    rows, count = doc_sections.index_sections(text)
    assert count == 0
    assert doc_sections._protected_blocks(text)[1:] == (0, 0)
    assert [(row.code_count, row.table_count) for row in rows] == [(0, 0), (1, 3), (0, 0)]
    assert [row.heading_path for row in rows] == [(), ("표와 코드" + (newline if newline == "\u2028" else ""),),
                                                ("next" + (newline if newline == "\u2028" else ""),)]
    assert [row.index_text for row in rows] == [text[row.start:row.end] for row in rows]


def test_recursive_exclusions_keep_original_ranges_and_skip_protected_block(monkeypatch):
    prefix = "# Guide\n\nBefore.\n\n"
    protected = "<table>\n<tr><td>needle</td></tr>\n" + "A" * 2200 + "\n</table>\n\n"
    wanted = "The needle is here.\n\n"
    links = "".join(f"- [menu {i}](/{i})\n" for i in range(5))
    text = prefix + protected + wanted + links + "\nAfter.\n"
    rows, count = doc_sections.index_sections(text)
    assert count == 2
    original = doc_sections._excluded_ranges
    calls = []

    def find(value):
        calls.append(value)
        return original(value)

    for module in (doc_sections, doc_passages, doc_selection):
        monkeypatch.setattr(module, "_excluded_ranges", find)
    span = doc_passages._excerpt(text, rows[0], {"needle"}, 100)
    assert calls == [text]
    assert span[0] >= len(prefix + protected.rstrip("\n"))
    assert wanted.strip() in text[slice(*span)]
    assert "menu " not in text[slice(*span)]


def test_exact_body_ranges_reused_cold_and_warm_but_recomputed_for_edit(monkeypatch):
    body = "# First\n\nneedle passage one.\n\n" + "A" * 2100 + "\n\n# Second\n\nneedle passage two.\n"
    edited = "# First\n\nneedle passage one.\n\n" + "가" * 2100 + "\n\n# Second\n\nneedle passage two.\n"
    original = doc_sections._excluded_ranges
    calls = []

    def find(value):
        calls.append(value)
        return original(value)

    reader = devdocs.DevDocs(None, registry=[])
    for module in (doc_sections, doc_passages, doc_selection):
        monkeypatch.setattr(module, "_excluded_ranges", find)
    cold = reader.select_sections([page(body)], "needle", enforce_alignment=False)
    warm = reader.select_sections([page(body)], "needle", enforce_alignment=False)
    changed = reader.select_sections([page(edited)], "needle", enforce_alignment=False)
    assert calls == [body, body, edited]
    assert cold == warm
    assert len(cold["sections"]) == len(changed["sections"]) == 2
    for result, source, excluded in [(cold, body, 1), (changed, edited, 0)]:
        for section in result["sections"]:
            assert section["excluded_regions"] == excluded
            assert section["text"] == source[slice(*section["char_range"])]


def test_warm_index_cannot_start_excerpt_exclusions_at_deadline(monkeypatch):
    reader = devdocs.DevDocs(None, registry=[])
    row = page("# Guide\n\nneedle passage.\n")
    assert reader.select_sections([row], "needle", enforce_alignment=False)["sections"]
    timestamps = iter([0, 0, 0, 0, 1])
    monkeypatch.setattr(doc_selection, "time", SimpleNamespace(monotonic=lambda: next(timestamps)))

    def unexpected(_):
        pytest.fail("an expired excerpt started scanning exclusions")

    for module in (doc_sections, doc_passages, doc_selection):
        monkeypatch.setattr(module, "_excluded_ranges", unexpected)
    stopped = reader.select_sections([row], "needle", enforce_alignment=False, deadline=1)
    assert not stopped["sections"]
    assert stopped["warnings"] == ["total_timeout"]
    assert stopped["omitted_pages"][0]["reason"] == "selection_timeout"
