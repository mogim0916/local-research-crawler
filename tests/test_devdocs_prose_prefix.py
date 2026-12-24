"""A repeated empty prose prefix is safe to reuse only within one partition scan."""

import unicodedata

import pytest

from local_crawler import doc_scopes, doc_sections

_REQUEST = {"institution": {"한별대"}, "academic_year": {"2027"}}
_NOTE = "절차를 설명합니다. "


@pytest.fixture
def scanned(monkeypatch):
    calls = []
    original = doc_scopes._prose_scope

    def record(prefix, requested, position):
        calls.append((prefix, position))
        return original(prefix, requested, position)

    monkeypatch.setattr(doc_scopes, "_prose_scope", record)
    return calls


def _parts(text, requested):
    [section], _ = doc_sections.index_sections(text)
    return list(doc_scopes._local_partitions(text, section, {}, requested, []))


def test_only_last_empty_prefix_matches_without_normalizing_or_sharing(scanned):
    decomposed = unicodedata.normalize("NFD", _NOTE)
    wider = _NOTE + " "
    text = _NOTE * 3 + decomposed * 2 + wider * 2 + _NOTE + "끝"
    for request in (_REQUEST, {"academic_year": {"2027"}}, _REQUEST):
        scanned.clear()
        assert _parts(text, request) == [(0, len(text), {})]
        assert [prefix for prefix, _ in scanned] == [_NOTE, decomposed, wider, _NOTE, "끝"]


def test_repeated_subjects_keep_new_source_offsets_after_scope_changes(scanned):
    first = "한별대학교 2027학년도 지원자를 안내합니다. "
    second = "두별대학교 2028학년도 지원자를 안내합니다. "
    text = _NOTE * 500 + first * 2 + _NOTE * 500 + second + _NOTE * 500 + first + "끝"
    parts = _parts(text, _REQUEST)
    starts = [0, text.index(first), text.index(second), text.rindex(first)]
    assert [(left, right) for left, right, _ in parts] == list(zip(starts, starts[1:] + [len(text)]))
    assert parts[0][2] == {}
    for (left, _, scope), label in zip(parts[1:], (first, second, first)):
        name, year, *_ = label.split()
        evidence = scope["institution"][name[:-2]]
        assert evidence["source"] == "prose_scope"
        assert evidence["char_range"] == [left, left + len(name)]
        offset = left + len(name) + 1
        assert scope["academic_year"][year[:4]]["char_range"] == [offset, offset + 4]
    assert [prefix for prefix, _ in scanned] == [_NOTE, first, first, second, first, "끝"]


def test_no_prose_checks_for_inactive_scope_or_protected_data(scanned):
    assert _parts(_NOTE * 4, {"title": {"Guide"}})
    data = "~~~\n" + _NOTE * 3 + "\n~~~\n| 안내 | 조건 |\n| --- | --- |\n| 가 | 나 |"
    assert _parts(data, _REQUEST)
    assert not scanned


def test_empty_string_is_checked_once_per_section_even_with_identical_headings(scanned):
    heading = "# 안내\n\n"
    block = heading + "한별대학교 2027학년도 지원자입니다.\n\n두별대학교 2028학년도 지원자입니다.\n\n"
    text = block * 2
    rows, _ = doc_sections.index_sections(text)
    for row in rows:
        parts = list(doc_scopes._local_partitions(text, row, {}, _REQUEST, []))
        assert [scope.get("institution", {}).keys() for _, _, scope in parts] == [
            set(), {"한별대"}, {"두별대"},
        ]
    assert [pos for prefix, pos in scanned if prefix == ""] == [len(heading), len(block) + len(heading)]
