"""Wave 3 regressions: table ※ note retention and safe Korean 하더라도 ending."""

from hashlib import sha256

import pytest

from local_crawler.devdocs import DevDocs
from local_crawler.query_intent import _SOURCE_LIGHT_VERB, build_query_plan
from local_crawler.query_language import literal_variants

BASE_URL = "https://wave3.example.test"


def _make_html_table_md(title, caption, headers, rows, *, intro="", note=""):
    th = "".join(f'<th scope="col">{h}</th>' for h in headers)
    body = "".join("<tr>" + "".join(f"<td>{v}</td>" for v in row) + "</tr>" for row in rows)
    table = f"<table><caption>{caption}</caption><thead><tr>{th}</tr></thead><tbody>{body}</tbody></table>"
    parts = [f"# {title}", intro, table, note]
    return "\n\n".join(p for p in parts if p) + "\n"


def _select(url, markdown, query, *, max_chars=500, **plan_options):
    page = {
        "url": url,
        "title": "겨울 축제",
        "markdown": markdown,
        "content_kind": "body",
        "devdocs": {"raw_sha256": "1" * 64, "content_sha256": sha256(markdown.encode("utf-8")).hexdigest()},
    }
    plan = build_query_plan(query, **plan_options)
    return DevDocs(None).select_sections([page], query, plan=plan, max_chars_per_section=max_chars, max_sections=6)


def test_case15b_conversational_query_never_emits_bare_marked_table():
    query = "겨울 축제 동쪽 방문자가 몇 명인지 알려 줘."
    long_note = "※ 단, 동쪽은 " + ("매우 긴 단서 조건 설명입니다. " * 40)
    md = _make_html_table_md(
        "겨울 축제",
        "방문자 현황",
        ["지역", "방문자 (명)"],
        [["서쪽", "103"], ["동쪽", "259※"]],
        note=long_note,
    )
    for max_chars in (500, 3500):
        result = _select(f"{BASE_URL}/case15b-{max_chars}", md, query, max_chars=max_chars)
        has_bare = any("259※" in s["text"] and "단서 조건" not in s["text"] for s in result["sections"])
        assert not has_bare, (max_chars, result["sections"])
        has_attached = any("259※" in s["text"] and "단서 조건" in s["text"] for s in result["sections"])
        if not has_attached:
            assert (result.get("continue") or {}).get("reason") == "table_row_context_unavailable", (max_chars, result)


def test_short_marked_note_is_not_split_from_unbound_table():
    query = "겨울 축제 동쪽 방문자가 몇 명인지 알려 줘."
    md = _make_html_table_md(
        "겨울 축제",
        "방문자 현황",
        ["지역", "방문자 (명)"],
        [["서쪽", "103"], ["동쪽", "259※"]],
        intro="겨울 축제의 일반적인 운영 일정과 안내 문단입니다. " * 7,
        note="※ 단, 동쪽은 별도 집계 기준 설명입니다. " * 4,
    )
    result = _select(f"{BASE_URL}/split-note", md, query, max_chars=500)
    has_bare = any("259※" in s["text"] and "별도 집계" not in s["text"] for s in result["sections"])
    assert not has_bare, result["sections"]
    if not any("259※" in s["text"] and "별도 집계" in s["text"] for s in result["sections"]):
        assert (result.get("continue") or {}).get("reason") == "table_row_context_unavailable"


def test_excluded_footnote_does_not_release_bare_table():
    query = "겨울 축제 동쪽 방문자가 몇 명인지 알려 줘."
    md = _make_html_table_md(
        "겨울 축제",
        "방문자 현황",
        ["지역", "방문자 (명)"],
        [["서쪽", "103"], ["동쪽", "259※"]],
        note="※ 단, 동쪽은 시범 운영 기준 제외 항목입니다.",
    )
    result = _select(f"{BASE_URL}/excluded-note", md, query, max_chars=500, exclude_terms=["시범"])
    assert not any("259※" in s["text"] for s in result["sections"])
    assert (result.get("continue") or {}).get("reason") == "table_row_context_unavailable"


def test_unbound_table_without_footnote_stays_readable():
    md = _make_html_table_md(
        "별빛 연대기 1.12 업데이트 패치 노트",
        "무기 밸런스 조정",
        ["무기 종류", "변경 전", "변경 후"],
        [["대검", "공격력 138", "공격력 146"], ["단검", "공격력 92", "공격력 92"]],
    )
    result = _select(f"{BASE_URL}/no-note", md, "별빛 연대기 1.12 패치 대검 공격력 변경", max_chars=1500)
    assert any("공격력 146" in s["text"] for s in result["sections"])
    assert (result.get("continue") or {}).get("reason") != "table_row_context_unavailable"


def test_unrelated_table_with_marked_note_adds_no_spurious_warning():
    md = _make_html_table_md(
        "겨울 축제",
        "부스 전력 기록",
        ["시설", "전력 (kW)"],
        [["음향", "12※"], ["조명", "18"]],
        intro="겨울 축제의 메인 공연장은 북부 광장에서 운영됩니다.",
        note="※ 단, 음향 전력은 예비 발전기 포함 조건 설명입니다.",
    )
    result = _select(f"{BASE_URL}/unrelated-note", md, "겨울 축제 메인 공연장 위치", max_chars=500)
    assert any("북부 광장" in s["text"] for s in result["sections"])
    assert not any("12※" in s["text"] and "예비 발전기" not in s["text"] for s in result["sections"])
    assert (result.get("continue") or {}).get("reason") != "table_row_context_unavailable"


@pytest.mark.parametrize(("term", "stem"), [("포기하더라도", "포기"), ("취소하더라도", "취소")])
def test_light_verb_hadurado_adds_noun_variant(term, stem):
    forms = literal_variants(term)
    assert forms[0] == term and stem in forms
    match = _SOURCE_LIGHT_VERB.search(term)
    assert match is not None and match.group(1) == stem


@pytest.mark.parametrize("term", ["하더라도", "가하더라도", "바나나", "오해나"])
def test_hadurado_and_particle_na_negative_controls(term):
    assert literal_variants(term) == (term,)
    assert _SOURCE_LIGHT_VERB.search(term) is None


def test_protected_hadurado_keeps_literal_only():
    assert literal_variants("포기하더라도", protected=True) == ("포기하더라도",)
