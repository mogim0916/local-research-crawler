"""Exercise independently labelled values at the original product offsets."""
from copy import deepcopy
from unicodedata import normalize

import pytest

from local_crawler.devdocs import DevDocs
from test_eval_korean_audit import delivery, g, hand, markdown, scored
from test_eval_korean_grounding import NOTE, _example, _served
from test_korean_table_delivery import table


def _query(c, result, query):
    c["query"] = result["query"] = result["intent_diagnostics"]["query_plan"]["raw_query"] = query


def _promote(result):
    result["sections"][0]["intent_alignment"]["level"] = "medium"
    hand(result)["evidence_counts"].update(weak_sections=0, source_passages=1)
    hand(result)["action_hint"] = "If supported by returned sections, cite their URLs. State the gaps."


@pytest.mark.parametrize(("expression", "ok"), [
    ("몇 묶음", True), ("몇 상자", False), ("742묶음", True), ("742상자", False),
    ("742 묶음을", True), ("742 상자로", False), ("742상자라는", False),
    ("742상자였다", False), ("742 상자뿐", False), ("742.00상자", False),
    ("3상자에 담긴 742묶음을", True), ("742상자를 3묶음으로", False),
    (normalize("NFD", "742상자라는"), False),
])
def test_explicit_count_and_question_use_the_selected_tables_unit(expression, ok):
    c, _, result = _served("matrix")
    _query(c, result, f"다온 인쇄소에서 지도를 2016년에 {expression} 인수했다는 근거")
    _promote(result)
    a = scored(c, result)["audit"]
    assert not a["problems"] and a["bound_match"] is ok and a["delivery_ok"] is ok
    assert a["wrong_promotion"] is not ok


@pytest.mark.parametrize(("quantity", "ok"), [
    ("2,581kg", True), ("2581 ㎏을", True), ("2,581킬로그램으로", True),
    ("2,581g", False), ("2581밀리그램이라는", False), ("2,581 ㎎을", False),
])
def test_thousands_and_compatibility_units_preserve_the_original_hash(quantity, ok):
    c, _, result = _served("unit_cell")
    c["must_include"].remove("kg")
    _query(c, result, f"2020년 푸른밭 농장의 성인 오이 수확량이 {quantity} 맞나요?")
    before = deepcopy(result)
    a = scored(c, result)["audit"]
    assert not a["problems"] and a["bound_match"] is ok and result == before


@pytest.mark.parametrize("unit", ["kg", "mg"])
@pytest.mark.parametrize("omit", ["none", "text", "entry", "column", "relabel"])
def test_unit_column_is_discovered_from_source_even_when_absent_from_the_reply(unit, omit):
    c, original, result = _served("unit_cell")
    c["must_include"].remove("kg")
    c["html"] = c["html"].replace("<td>kg</td>", f"<td>{unit}</td>")
    body = markdown(c)
    assert body == original.replace("<td>kg</td>", f"<td>{unit}</td>")
    section, = result["sections"]
    for source in (section, result["pages"][0]):
        source.update(content_sha256=g.digest(body), raw_sha256=g.digest(c["html"]))
    proof = section["table_evidence"]
    for key in ("table", "row"):
        proof[key + "_text_sha256"] = g.digest(body[slice(*proof[key + "_char_range"])])
    labels = proof["context"]
    item = next(i for i in labels if i["kind"] == "unit_cell")
    item["text"] = body[slice(*item["char_range"])]
    item["text_sha256"] = g.digest(item["text"])
    if omit == "text":
        item.pop("text")
    if omit in ("entry", "column"):
        labels.remove(item)
    if omit == "column":
        proof["context"] = [x for x in labels if "단위" not in x["text"]]
    if omit == "relabel":
        item["kind"] = "row_label_cell"
    _promote(result)
    a = scored(c, result)["audit"]
    ok = unit == "kg" and omit == "none"
    assert a["bound_match"] is ok and a["delivery_ok"] is ok
    if omit != "entry":
        assert not a["problems"] and a["wrong_promotion"] is not ok
    else:
        assert "context_ownership" in a["problems"] and a["unverifiable_promotion"]


@pytest.mark.parametrize(("unit", "requested", "ok"), [
    ("장", "매", True), ("매", "장", True), ("㎡", "m²", True), ("m²", "m", False),
    ("개월", "개", False), ("시간", "h", True), ("명", "건", False),
])
def test_plain_table_has_the_same_unit_contract_as_a_cell(unit, requested, ok):
    raw = table("인수 기록", ["품목", f"수량({unit})"], [["지도", "742"]], pipe=False)
    c = _example("matrix") | dict(html=f"<html><body><article>{raw}</article></body></html>",
                                  query=f"표에 있는 지도 742{requested}을 인용해 줘.", must_include=["지도", "742"])
    row = scored(c, delivery(c, promote=True))
    assert row["matched"] and row["audit"]["bound_match"] is ok
    assert row["audit"]["wrong_promotion"] is not ok


@pytest.mark.parametrize(("title", "value", "query", "ok"), [
    ("수량", "742 묶음", "지도 742상자를 인수했어?", False),
    ("수량 (묶음)", "742", "지도 742묶음을 인수했어?", True),
    ("수량 (상자)", "742", "지도 742묶음을 인수했어?", False),
    ("신청 현황", "18명", "7월 18일 지도 신청 인원은 몇 명?", True),
])
def test_only_the_selected_quantity_and_its_visible_unit_count(title, value, query, ok):
    raw = ("<table><tr><th>품목</th><th>수량</th></tr>"
           f"<tr><td>지도</td><td>{value}</td></tr></table>")
    c = _example("matrix") | dict(html=f"<html><body><article><h1>{title}</h1>{raw}</article></body></html>",
                                  query="표에서 " + query, must_include=["지도", value.replace(" ", "")])
    a = scored(c, delivery(c, promote=True))["audit"]
    assert not a["problems"] and a["bound_match"] is ok


RELEASE = "※ 이 수치는 2025년 1월 공표된 잠정치입니다."


def _publication(note):
    rows = [[f"{year}년", "성인", "32"] for year in range(1995, 2024)]
    rows += [["2024년", "어린이", "13"], ["2024년", "성인", "65※"]]
    raw = table("다온연구소 통계", ["연도", "대상", "방문객 수(명)"], rows, pipe=False)
    title = "<html><body><article><h1>다온연구소 통계</h1>"
    c = _example("matrix") | dict(query="2024년 다온연구소의 성인 방문객 수는 몇 명인가요?",
                                  must_include=["2024년", "성인", "65"],
                                  html=f"{title}{raw}<p>{RELEASE}</p></article></body></html>")
    return _rebind_note(c, RELEASE, note)


def _rebind_note(c, original, note):
    body = markdown(c)
    page = dict(url=c["url"], markdown=body, devdocs={"content_sha256": g.digest(body)})
    read = DevDocs(None).select_sections([page], c["query"], max_chars_per_section=500)
    section, = read["sections"]
    item, = [i for i in section["table_evidence"]["context"] if i["kind"] == "footnote"]
    assert item["text"] == original and section["intent_alignment"]["level"] == "weak"
    # Preserve the selected row and independently rebind only the final paragraph.
    c["html"] = c["html"].replace(original, note)
    changed = markdown(c)
    assert changed == body.replace(original, note)
    item.update(text=note, text_sha256=g.digest(note), char_range=[changed.index(note), changed.index(note) + len(note)])
    result = delivery(c, section["text"])
    result["sections"][0].update({k: section[k] for k in ("char_range", "table_structure", "table_evidence")})
    return c, result


@pytest.mark.parametrize(("note", "ok"), [
    (RELEASE, True), ("※ 2025년 1월 5일에 발표된 2024년 성인 방문객 수입니다.", True),
    ("※ 이 수치는 2025년 1월에 공표됐습니다.", True),
    ("※ 이 수치는 2025년 1월에 측정됐습니다.", False),
    ("※ 이 수치는 2025년 1월에 공표됐지만 2023년 기준입니다.", False),
    ("※ 2025년 공표된 2023년 조사 결과입니다.", False),
    ("※ 이 수치는 2025년 1월 측정된 잠정치입니다.", False),
    ("※ 이 수치는 2025년 1월 기준 잠정치입니다.", False),
    ("※ 2025년 1월 공표된 어린이 방문객 수입니다.", False),
])
def test_release_date_does_not_override_observation_year_or_subject(note, ok):
    c, result = _publication(note)
    a = scored(c, result)["audit"]
    assert a["bound_match"] is ok and a["delivery_ok"] is ok
    assert ("context_ownership" in a["problems"]) is not ok
    assert not a["source_passages"] and not a["supported_match"]


@pytest.mark.parametrize("quantity", ["742", "2017"])
@pytest.mark.parametrize("year", ["2016", "2017"])
def test_bare_annual_column_owns_the_note_not_the_sibling_or_quantity(quantity, year):
    c = _example("footnote")
    c["html"] = c["html"].replace("인수 수량 (묶음)", "연도별 인수량 (묶음)").replace("년</th>", "</th>")
    c["html"] = c["html"].replace("742※", quantity + "※")
    c["must_include"] = ["지도", "2016년", quantity]
    c, result = _rebind_note(c, NOTE, NOTE.replace("2016", year))
    section, = result["sections"]
    assert section["table_structure"] == "source_cell" and quantity + "※" in section["text"]
    assert any(i["text"] in {"2016", "<th>2016</th>"} for i in section["table_evidence"]["context"])
    a = scored(c, result)["audit"]
    assert a["bound_match"] is (year == "2016")
    assert a["problems"] == ([] if year == "2016" else ["context_ownership"])
    assert not a["supported_match"]
    if year == "2016":
        _query(c, result, c["query"].replace("2016년", "2017년"))
        c["must_include"] = ["지도", quantity]
        assert not scored(c, result)["audit"]["bound_match"]
