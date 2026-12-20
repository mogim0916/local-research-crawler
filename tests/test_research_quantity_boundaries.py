"""A separate separator, note or table must not decide a prose quantity."""
from hashlib import sha256

import pytest

from local_crawler import universal_research as research
from test_decision_consistency import CLAIM, MATCH, OTHER, URL, Model, _read
from test_decision_rerank import _make_service
from test_quotation_numeric_rows import table


CONTACTS = table(("부서", "안내"), ("교육", "대표번호"))
HTML_CONTACTS = table(("부서", "안내"), ("교육", "대표번호"), html=True)


@pytest.mark.parametrize("fault", ["off", "", "timeout_doc", "omitted_stance"])
@pytest.mark.parametrize("cap", [500, 3500])
@pytest.mark.parametrize("tail", ["안내 | 연락처", "시설 면적은 500㎡ &lt; 600㎡입니다."])
async def test_html_footer_does_not_license_the_other_number(tmp_path, tail, cap, fault):
    for number in ("56", "65"):
        statement = f"2024년 성인 방문객 수가 {number}명입니다."
        source = (
            '<!doctype html><html lang="ko"><head><meta charset="utf-8"><title>다온연구소 통계</title>'
            f"</head><body><article><h1>다온연구소 통계</h1><p>{statement}</p><p>{tail}</p></article></body></html>"
        )
        service = _make_service(
            tmp_path / number,
            {URL: {"title": "통계", "markdown": source, "mime": "text/html; charset=utf-8"}},
            decisions_api="off" if fault == "off" else "on", decision_transport=Model(fault),
        )
        try:
            result = await service.research_web(CLAIM + "만", urls=[URL], max_chars_per_section=cap)
            page, = result["pages"]
            assert page["raw_sha256"] == sha256(source.encode()).hexdigest()
            view = service.read_archive(**page["read_archive_hint"])
            assert view["content_sha256"] == page["content_sha256"] and statement in view["markdown"]
            handoff = result["intent_diagnostics"]["caller_handoff"]
            assert not handoff["semantic_truth_verified"] and handoff["verification_required"]
            assert handoff["evidence_counts"]["source_passages"] == int(number == "65")
            for row in result["sections"] + result["unverified_excerpts"]:
                assert view["markdown"][slice(*row["char_range"])] == row["text"]
                assert service.read_archive(**row["read_archive_hint"])["markdown"].startswith(row["text"])
                if number == "56":
                    assert row.get("intent_alignment", {}).get("level", "weak") == "weak"
        finally:
            await service.aclose()


@pytest.mark.parametrize("extra", [
    "안내 | 연락처",
    "시설 면적은 500㎡ < 600㎡입니다.",
    '<a href="https://museum.example.test/contact">문의</a>',
    CONTACTS, HTML_CONTACTS,
    table(("연도", "대상", "방문객 수(명)"), ("2023", "성인", "65")),
    table(("연도", "대상", "방문객 수(명)"), ("2024", "어린이", "65"), html=True),
], ids=["pipe", "inequality", "link", "table", "html-table", "different-year", "different-population"])
@pytest.mark.parametrize("first", [True, False])
async def test_markdown_prose_survives_other_blocks(tmp_path, extra, first):
    for text, expected in ((MATCH, 1), (OTHER, 0)):
        body = "\n\n".join((extra, text) if first else (text, extra))
        result, counts = await _read(tmp_path / str(expected), CLAIM, body, Model())
        assert counts["source_passages"] == expected
        if expected:
            assert any("65명입니다." in s["text"] for s in result["sections"])


@pytest.mark.parametrize("replacement", [OTHER + "\n\n안내 | 연락처", OTHER + "\n\n" + HTML_CONTACTS])
async def test_merge_rechecks_the_new_prose_even_next_to_a_table(tmp_path, replacement):
    result, counts = await _read(tmp_path, CLAIM, MATCH, Model(), replacement=replacement)
    doc = result["pages"][0]["intent_alignment"]
    assert doc["decision_unassessed"] and "decision_alignment" not in doc
    assert doc["previous_decision_alignment"]["content_sha256"] == sha256(MATCH.encode()).hexdigest()
    assert counts["source_passages"] == 0


@pytest.mark.parametrize("other", [
    ("2024", "어린이", "65"),
    ("2023", "성인", "65"),
])
async def test_a_table_cannot_inherit_the_next_sections_positive_prose(tmp_path, other):
    rows = table(("연도", "대상", "방문객 수(명)"), other, html=True)
    result, counts = await _read(tmp_path, CLAIM, rows + "\n\n" + MATCH, Model())
    assert counts["source_passages"] == 1
    for section in result["sections"]:
        if section["table_count"]:
            assert section["intent_alignment"]["level"] == "weak"
            assert section["intent_alignment"]["table_condition_unbound"]
            assert "table_condition_unbound" in result["intent_diagnostics"]["caller_handoff"]["reasons"]
        else:
            assert "성인 방문객 수가 65명" in section["text"]


@pytest.mark.parametrize("html", [False, True])
async def test_same_period_table_conflicts_with_the_claimed_prose_value(tmp_path, html):
    rows = table(("연도", "대상", "방문객 수(명)"), ("2024", "성인", "56"), html=html)
    result, counts = await _read(tmp_path, CLAIM, MATCH + "\n\n" + rows, Model())
    assert counts["source_passages"] == 0
    assert all(row["intent_alignment"]["level"] == "weak" for row in result["sections"])


@pytest.mark.parametrize("value", [
    "56명 < 65명", "56명 | 65명", "56명(잠정)", "56명[^1]", "<em>56명</em>",
])
def test_uncertain_or_structured_value_is_not_an_exact_reading(value):
    page = {"markdown": OTHER.replace("56명", value)}
    assert research._quantity_preview_limit(CLAIM, page, check_match=True) == "scope"


@pytest.mark.parametrize("note", [
    "※ 본 수치는 잠정치이며 추후 변경될 수 있습니다.",
    "※ <em>잠정</em> 수치입니다.",
    "정정: 성인 방문객 수는 56명입니다.",
    "종전 수치를 취소합니다. 이번에는 56명으로 바로잡았습니다.",
])
def test_qualification_cannot_be_removed_from_the_matching_number(note):
    page = {"markdown": MATCH + "\n\n" + note}
    assert research._quantity_preview_limit(CLAIM, page, check_match=True) == "scope"


@pytest.mark.parametrize("html", [False, True])
def test_actual_table_and_equivalent_units_keep_their_own_scope(html):
    query = "2027년 소책자 수량이 194장이라는 표의 행을 인용해 줘."
    body = table(("연도", "품목", "수량"), ("2027년", "소책자", "194매"),
                 ("2028년", "소책자", "232매"), html=html)
    assert research._quantity_preview_limit(query, {"markdown": body}, check_match=False) is None
    assert research._quantity_preview_limit(query, {"markdown": body}, check_match=True) == "match"
    page = {"markdown": "전시실 길이는 2,500m입니다.\n\n" + body}
    for wanted, result in (("2.5", "match"), ("3.5", "different")):
        query = f"전시실 길이가 {wanted}km라는 근거"
        assert research._quantity_preview_limit(query, page, check_match=True) == result
