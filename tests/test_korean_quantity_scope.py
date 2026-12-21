"""A prose statistic and its comparison table must describe the same observation."""

from hashlib import sha256

import httpx
import pytest

from local_crawler.universal_research import _quantity_preview_limit
from test_decision_consistency import CLAIM, MATCH, OTHER, URL, Model, _read
from test_decision_rerank import _make_service
from test_korean_table_binding import CLAIM as ROW_CLAIM, grid, select, visible
from test_korean_table_delivery import matrix, read, shown
from test_quotation_numeric_rows import table
from test_research_quantity_boundaries import CONTACTS, HTML_CONTACTS


HEADER = ("연도", "대상", "방문객 수(명)")
NAMED = CLAIM.replace("성인", "다온연구소 성인")
NUMBER = "2016년 다온 인쇄소의 지도 인수 수량이 742묶음이라는 "
SUPPORT = NUMBER + "근거만 인용해 줘."
REFUTE = NUMBER + "주장을 반박하는 근거를 인용해 줘."
CHECK = NUMBER + "주장이 맞는지 확인해 줘."
VOID = "※ 2016년 지도 인수 수량 742묶음은 집계 오류로 무효입니다."


class Counter(Model):
    def __call__(self, request):
        data = super().__call__(request).json()
        for answer in data["answers"]:
            if answer["name"] == "doc_stance_0":
                answer["choice"] = "contradicts"
        return httpx.Response(200, json=data)


@pytest.mark.parametrize("html,first", [(True, False), (False, True)])
@pytest.mark.parametrize("model", [None, Model, Counter])
async def test_mixed_tables_keep_the_competing_reading_regardless_of_verdict(tmp_path, html, first, model):
    rows = table(HEADER, ("2024", "성인", "56"), html=html)
    contact = CONTACTS if html else HTML_CONTACTS
    body = "\n\n".join((rows, contact, MATCH) if first else (MATCH, contact, rows))
    result, counts = await _read(tmp_path, NAMED, body, model() if model else None, maximum=3500 if first else 500)
    doc = result["pages"][0]["intent_alignment"]
    assert not counts["source_passages"] and doc["reason"] == "passage_condition_unbound"
    assert doc["eligible"] and doc["level"] == "weak" and result["sections"]
    if model:
        stance = "contradicts" if model is Counter else "supports"
        assert doc["decision_alignment"]["claim_stance"] == stance


async def test_a_matching_table_keeps_counterprose_available_as_a_lead(tmp_path):
    rows = table(HEADER, ("2024", "성인", "65"))
    result, counts = await _read(tmp_path, CLAIM, "\n\n".join((OTHER, CONTACTS, rows)), Counter())
    assert counts["weak_sections"] and not counts["source_passages"]
    assert result["pages"][0]["intent_alignment"]["passage_condition_unbound"]


@pytest.mark.parametrize("value", [
    "미집계", "미확정", "자료 없음", "-", "65 이상", "60~65", "±65", "65상자", "65천명", "65건",
])
def test_uncertainty_in_the_same_cell_does_not_confirm_prose(value):
    rows = table(HEADER, ("2024", "성인", value))
    for query in (CLAIM, NAMED + "만 인용해 줘."):
        for extra in ("", CONTACTS + "\n\n"):
            assert _quantity_preview_limit(query, {"markdown": MATCH + "\n\n" + extra + rows}, check_match=False) == "scope"


def test_an_inherited_html_year_can_locate_a_competing_observation():
    rows = table(HEADER, ("2024", "어린이", "21"), ("", "성인", "56"), html=True)
    merged = rows.replace("<td>2024</td>", '<th scope="row" rowspan="2">2024</th>').replace("<td></td>", "")
    for year, expected in (("2024", "scope"), ("2023", "match")):
        body = "\n\n".join((MATCH, CONTACTS, merged.replace("2024", year)))
        assert _quantity_preview_limit(CLAIM, {"markdown": body}, check_match=True) == expected


@pytest.mark.parametrize("rows", [
    table(HEADER, ("2024", "성인", "56")) + "\n|잘못된|행|",
    table(HEADER, ("2024", "성인", "56"), html=True).replace("<td>성인", '<td colspan="2">성인'),
    table(HEADER, ("2024", "성인", "56"), *[("2023", "성인", "65")] * 1024),
    table((*HEADER, "집계 상태"), ("2024", "성인", "65", "잠정")),
    table(HEADER, ("2024", "성인", "65")) + "\n\n※ 2024년 성인 방문객 수는 잠정치입니다.",
], ids=["broken", "merged", "over-pipe-limit", "tentative", "qualified"])
def test_only_an_unresolved_table_covering_the_target_can_limit_the_prose(rows):
    for year, expected in (("2024", "scope"), ("2023", "match")):
        body = "\n\n".join((MATCH, CONTACTS, rows.replace("2024", year)))
        assert _quantity_preview_limit(CLAIM, {"markdown": body}, check_match=True) == expected
    assert _quantity_preview_limit(CLAIM, {"markdown": MATCH.ljust(64_001)}, check_match=True) is None


@pytest.mark.parametrize("extra", [
    HTML_CONTACTS, table(HEADER, ("2024", "성인", "65")), table(HEADER, ("2024", "어린이", "56")),
    table(HEADER, ("2023", "성인", "56")), "## 다른연구소 통계\n\n" + table(HEADER, ("2024", "성인", "56")),
    "## 2024년 3분기 통계\n\n" + table(HEADER, ("2024", "성인", "56")),
])
async def test_a_different_observation_does_not_block_an_independent_fact(tmp_path, extra):
    body = "\n\n".join((MATCH, CONTACTS, extra))
    result, counts = await _read(tmp_path, NAMED, body, Model())
    assert counts["source_passages"] == 1
    assert any("65명입니다." in s["text"] for s in result["sections"])


@pytest.mark.parametrize("part", ["상반기", "하반기", "2분기", "제3분기"])
def test_subperiod_must_belong_to_the_observation(part):
    short = "성인 방문객 수가 65명입니다."
    for page in (
        {"title": f"2024년 {part} 통계", "markdown": short},
        {"markdown": f"# 2024년 통계\n\n## {part}\n\n### 방문 현황\n\n{short}"},
        {"markdown": f"2024년 {part} {short}"},
    ):
        for period, expected in (("", "scope"), ("연간 ", "scope"), (part + " ", "match")):
            query = CLAIM.replace("성인", period + "성인")
            assert _quantity_preview_limit(query, page, check_match=False) == expected


@pytest.mark.parametrize("period", ["연간", "상반기"])
async def test_only_the_requested_period_can_be_promoted(tmp_path, period):
    body = ("# 2024년 상반기 통계\n\n성인 방문객 수가 65명입니다.\n\n"
            "# 2024년 연간 통계\n\n2024년 성인 방문객 수가 65명입니다.")
    query = CLAIM if period == "연간" else CLAIM.replace("성인", "상반기 성인")
    result, counts = await _read(tmp_path, query, body, Model())
    assert counts["source_passages"] == 1
    aligned, = [s for s in result["sections"] if s["intent_alignment"]["level"] != "weak"]
    assert period in aligned["text"]


async def test_html_title_supplies_the_reporting_period(tmp_path):
    raw = ("<html><head><meta charset='utf-8'><title>2024년 2분기 통계</title></head><body><article>"
           "<p>2024년 성인 방문객 수가 65명입니다.</p><p>본 자료는 안내를 위해 제공됩니다.</p></article></body></html>")
    service = _make_service(tmp_path, {URL: {"title": "통계", "markdown": raw, "mime": "text/html; charset=utf-8"}},
                            decision_transport=Model(), decisions_api="on")
    try:
        answer = await service.research_web(CLAIM, urls=[URL])
        page, = answer["pages"]
        assert page["raw_sha256"] == sha256(raw.encode()).hexdigest() and "2분기" in page["title"]
        assert not answer["intent_diagnostics"]["caller_handoff"]["evidence_counts"]["source_passages"]
        view = service.read_archive(**page["read_archive_hint"])
        for row in answer["sections"]:
            assert view["markdown"][slice(*row["char_range"])] == row["text"]
    finally:
        await service.aclose()


@pytest.mark.parametrize("note,expected", [
    ("※ 이 수치는 2025년 1월 공표된 잠정치입니다.", 0),
    ("이 수치는 2025년 1월 5일에 발표된 잠정치입니다.", 0),
    ("※ 이 수치는 2025년 1월 기준 잠정치입니다.", 0),
    ("※ 2025년 1월 방문객 수는 잠정치입니다.", 1),
    ("※ 2025년 1월 공표된 어린이 방문객 수는 잠정치입니다.", 1),
    ("※ 다음 행사는 취소됐습니다.", 1),
    ("※ 이 수치는 2025년 1월에 공표했습니다.", 1),
])
async def test_publication_date_is_not_an_independent_observation(tmp_path, note, expected):
    answer, counts = await _read(tmp_path, CLAIM, MATCH + "\n\n" + note, Model())
    assert counts["source_passages"] == expected
    if not expected:
        assert any(note in s["text"] for s in answer["sections"])


@pytest.mark.parametrize("kind", ["heading", "pipe", "html"])
async def test_a_withdrawal_is_only_a_lead_for_a_challenge_or_check(tmp_path, kind):
    rows = ("# 다온 인쇄소 인수 수량 (묶음)\n\n" + table(("종류", "2015년", "2016년"), ("지도", "724", "742※"))
            if kind == "heading" else "# 업무 일지\n\n" + matrix(kind == "pipe", "※"))
    body = rows + "\n\n" + VOID
    for i, query in enumerate((REFUTE, CHECK, SUPPORT)):
        result, counts = await _read(tmp_path / str(i), query, body, Model())
        assert not result["unverified_excerpts"] and not counts["source_passages"]
        if query == SUPPORT:
            assert not result["sections"]
            continue
        row, = result["sections"]
        assert "742※" in row["text"] and row["table_structure"] == "source_cell"
        assert row["intent_alignment"]["level"] == "weak"
        assert all(term in shown(row) for term in ("2016년", "지도", "다온 인쇄소"))
        for item in row["table_evidence"]["context"]:
            assert body[slice(*item["char_range"])] == item["text"]
            assert sha256(item["text"].encode()).hexdigest() == item["text_sha256"]
        assert [x["text"] for x in row["table_evidence"]["context"] if x["kind"] == "footnote"] == [VOID]


@pytest.mark.parametrize("mark", ["", "※"])
@pytest.mark.parametrize("text", ["731묶음으로 정정합니다.", "742묶음에서 731묶음으로 수정했습니다."])
def test_only_the_explicit_replacement_can_be_requested_as_support(mark, text):
    note = f"{mark} 2016년 지도 인수 수량은 {text}".strip()
    body = matrix(True, mark) + "\n\n" + note
    for query in (SUPPORT, REFUTE.replace("742", "731")):
        assert not read(body, query)["sections"]
    for query in (REFUTE, SUPPORT.replace("742", "731"), CHECK):
        section, = read(body, query)["sections"]
        assert note in shown(section) and "742" in section["text"] and section["intent_alignment"]["level"] == "weak"


def test_a_denied_error_and_a_foreign_number_are_not_retractions():
    start = matrix(True, "※") + "\n\n"
    denied = VOID.replace("집계 오류로 무효입니다", "오류가 아닙니다")
    assert denied in shown(read(start + denied, SUPPORT)["sections"][0])
    for note in (denied, VOID.replace("742", "1742"), VOID.replace("지도", "엽서"), VOID.replace("2016", "2015")):
        assert not read(start + note, REFUTE)["sections"]


def test_record_tables_and_matrices_keep_the_same_direction_on_withdrawal():
    note = "※ 2017년 시집 구입량 269권은 오류로 무효입니다."
    body = grid(True, value="269※") + "\n\n" + note
    assert not select(body, ROW_CLAIM)["sections"]
    challenge = ROW_CLAIM.split("라는")[0] + " 이 주장을 반박하는 근거를 찾아줘."
    row, = select(body, challenge)["sections"]
    assert note in visible(row) and row["intent_alignment"]["level"] == "weak"
