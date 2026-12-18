"""A preserved HTML measurement must point to the same two source headers."""

from hashlib import sha256

import pytest

from local_crawler.devdocs import DevDocs
from local_crawler.network import FetchResult


URL = "https://lab.example.test/records"
QUERY = "해솔연구원 자료에서 북부의 숙성 기간이 며칠인지 찾아줘."
INTRO = "<p>해솔연구원</p>"
TABLE = (
    '<table><caption>숙성 참고값</caption><thead><tr><th scope="col">지점</th>'
    '<th scope="col">남부</th><th class="key" scope="col">북부</th></tr></thead>\r\n<tbody>'
    '<tr><th scope="row">포장기간(일)</th><td>2.50</td><td>3.5</td></tr>\r\n'
    '<tr><th class="key" scope="row">숙성기간(일)</th><td>5.03</td><td>7.20</td></tr>'
    # The final row group overruns the source. Earlier unmerged records
    # retain their own explicit header links, never infer the missing cells.
    '<tr><th scope="row" rowspan="4">특징</th><td>단맛</td><td>신맛</td></tr>'
    '<tr><td>보통</td><td>진함</td></tr></tbody></table>'
)


def digest(value):
    return sha256(value.encode()).hexdigest()


async def read(table=TABLE, query=QUERY, chars=500, intro=INTRO, after="", **hints):
    raw = (f"<html><head><title>특산물 통계</title></head><body>{intro}{table}{after}"
           "</body></html>").encode()

    class Capture:
        async def fetch(self, url, **kwargs):
            assert url == URL
            return FetchResult(url, raw, "text/html;charset=UTF-8", 200, {}, len(raw), len(raw))

    reader = DevDocs(Capture())
    result = await reader.query_docs(query, root_url=URL, urls=[URL], max_chars_per_section=chars, **hints)
    page = reader._cache(URL, 1)
    assert page["devdocs"]["raw_sha256"] == sha256(raw).hexdigest()
    return page, result["sections"]


@pytest.mark.parametrize("chars", [500, 3500])
async def test_large_preserved_table_keeps_exact_cell_labels_and_note(chars):
    note = "※ 단, 초과분은 포함하지 않습니다."
    table = TABLE.replace("7.20", "7.20※").replace("단맛", "단맛" * 1800)
    other = TABLE.replace("북부", "동부").replace("7.20", "91")
    page, sections = await read(table, chars=chars, after=f"<p>{note}</p><p>추가 지점</p>{other}")
    text = page["markdown"]
    first = sections[0]
    assert first["table_structure"] == "source_cell"
    assert first["text"] == text[slice(*first["char_range"])] == "<td>7.20※</td>"
    assert first["content_sha256"] == digest(text)
    assert first["raw_sha256"] == page["devdocs"]["raw_sha256"]
    assert first["continue"]["offset"] == first["char_range"][1]
    evidence = first["table_evidence"]
    assert evidence["cell_text_sha256"] == digest(first["text"])
    assert evidence["row_text_sha256"] == digest(text[slice(*evidence["row_char_range"])])
    assert first["section_char_range"] == evidence["table_char_range"]
    assert len(text[slice(*evidence["table_char_range"])]) > chars
    labels = {}
    for item in evidence["context"]:
        fragment = text[slice(*item["char_range"])]
        assert item["text"] == fragment and item["text_sha256"] == digest(fragment)
        labels[item["kind"]] = fragment
    assert labels == {"caption": "<caption>숙성 참고값</caption>", "row_label_cell": "숙성기간(일)",
                      "header_cell": "북부", "footnote": note}
    assert sum(map(len, labels.values())) <= chars
    assert not any(s.get("table_evidence") or "<td" in s["text"] for s in sections[1:])


@pytest.mark.parametrize(("query", "value"), [
    (QUERY.replace("북부", "남부"), "5.03"),
    (QUERY.replace("숙성", "포장"), "3.5"),
    ("북부의 숙성 기간은 몇 일인가요?", "7.20"),
])
async def test_selection_follows_the_named_axes(query, value):
    _, sections = await read(TABLE.replace('rowspan="4"', 'rowspan="2"'), query)
    assert [s["text"] for s in sections if s.get("table_evidence")] == [f"<td>{value}</td>"]


async def test_unit_can_be_in_the_column_heading():
    table = TABLE.replace("북부", "임시").replace("숙성기간(일)", "북부").replace("임시", "숙성기간(일)")
    _, sections = await read(table)
    assert sections[0]["text"] == "<td>7.20</td>"
    context = {item["kind"]: item["text"] for item in sections[0]["table_evidence"]["context"]}
    assert context["header_cell"] == "숙성기간(일)" and context["row_label_cell"] == "북부"


@pytest.mark.parametrize("table", [
    TABLE.replace("숙성기간(일)", "숙성기간(시간)"),
    TABLE.replace("숙성기간(일)", "숙성기간"),
    TABLE.replace("숙성기간(일)", "평균숙성기간(일)"),
    TABLE.replace("숙성 참고값", "단위: 시간"),
    TABLE.replace("숙성 참고값", "실측 자료가 아닙니다."),
    TABLE.replace("숙성 참고값", "설명" * 270),
    TABLE.replace("남부", "북부"),
    TABLE.replace("남부", "단위").replace("5.03", "시간"),
    TABLE.replace("남부", "비고").replace("5.03", "북부 제외"),
    TABLE.replace("포장기간", "숙성기간"),
    TABLE.replace("북부", "북부권"),
    TABLE.replace("7.20", "7.20 아님"),
    TABLE.replace("7.20", "7.20년"),
    TABLE.replace("7.20", "7.20※"),
    TABLE.replace("7.20", "7.20※") + "<p>※ 남부 시료는 제외합니다.</p>",
    TABLE.replace("7.20", "7.20※") + "<p>※ 포장기간은 제외합니다.</p>",
    TABLE.replace("7.20</td>", "7.20"),
    TABLE.replace("<td>5.03</td>", ""),
    TABLE.replace("<td>7.20", '<td colspan="2">7.20'),
    TABLE.replace("<td>3.5", '<td rowspan="2">3.5'),
    TABLE.replace("<td>7.20", '<td headers="missing">7.20'),
    TABLE.replace('scope="col">북부', 'scope="row">북부'),
    TABLE.replace('scope="row">숙성', 'aria-hidden="true" scope="row">숙성'),
    TABLE.replace('scope="col">북부', 'style="display:none" scope="col">북부'),
    TABLE.replace("7.20", "7<span hidden>0</span>.20"),
    TABLE.replace("<td>7.20", "<td hidden>7.20"),
    "<blockquote>" + TABLE + "</blockquote>",
    TABLE + TABLE.replace("7.20", "91"),
    TABLE.replace("북부", "동부") + TABLE.replace("숙성기간", "배송기간"),
])
async def test_ambiguous_or_unavailable_measurement_stays_withheld(table):
    _, sections = await read(table)
    assert not any(s.get("table_evidence") or "<td" in s["text"] for s in sections)


@pytest.mark.parametrize("changes", [
    {"query": QUERY.replace("해솔연구원", "별빛연구원")},
    {"query": QUERY.replace("숙성", "평균 숙성")},
    {"query": QUERY.replace("북부의", "남부가 아닌 북부의")},
    {"query": QUERY.replace("며칠인지", "며칠 이내인지")},
    {"intro": INTRO + "<p>이 표는 숙성 기간 자료가 아닙니다.</p>"},
    {"after": "<p>※ 북부는 실제 관측값이 아닙니다.</p>"},
    {"must_include": ["남부"]},
    {"exclude_terms": ["북부"]},
    {"exclude_terms": ["참고값"]},
    {"exclude_terms": ["7.20"]},
    {"context": "기도원"},
])
async def test_constraints_cannot_be_filled_by_another_cell(changes):
    _, sections = await read(**changes)
    assert not any(s.get("table_evidence") for s in sections)


async def test_markdown_copy_of_a_preservation_notice_is_still_code():
    page, _ = await read()
    source = {"url": URL, "devdocs": {}, "markdown": page["markdown"]}
    sections = DevDocs(None).select_sections([source], QUERY)["sections"]
    assert not any(s.get("table_evidence") for s in sections)
