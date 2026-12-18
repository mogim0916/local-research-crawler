"""A measurement must not be quoted independently of a nearby correction."""

import pytest

from test_korean_table_lookup import INTRO, TABLE, read


@pytest.mark.parametrize("chars", [500, 3500])
@pytest.mark.parametrize("before", [True, False])
@pytest.mark.parametrize("notice", [
    "북부의 표기값은 인쇄 오류입니다. 실제 값은 9일입니다.",
    "북부의 값은 7.20일에서 9일로 수정되었습니다.",
    "북부 수치는 무효입니다.",
    "북부와 남부 수치는 무효입니다.",
    "북부는 시간 기준입니다.",
    "숙성 기간은 분 기준입니다.",
    "이 표의 수치는 정정되었습니다.",
    "자료 제공일 2020년 4월 12일.</p><p>※ 북부의 값은 잘못 인쇄된 것이므로 사용하지 마십시오.",
])
async def test_preserved_cell_not_detached_from_local_revision(notice, before, chars):
    paragraph = f"<p>{notice}</p>"
    page, sections = await read(intro=INTRO + paragraph if before else INTRO,
                                after="" if before else paragraph, chars=chars)
    assert "<td>7.20</td>" in page["markdown"]
    assert not any(s.get("table_evidence") or "<td" in s["text"] for s in sections)


@pytest.mark.parametrize("notice", [
    "남부 수치는 무효입니다.",
    "이 표의 남부 수치는 무효입니다.",
    "동부는 시간 기준입니다.",
    "남부의 숙성 기간은 9일로 수정되었습니다.",
    "북부의 포장 기간은 시간 기준입니다.",
    "북부는 일 기준입니다.",
    "북부 사무실 전화번호가 수정되었습니다.",
    "홈페이지 수정 공지",
    "인쇄 오류 신고는 고객센터로 해주세요.",
    "자료 제공일 2020년 4월 12일.",
    "북부권 수치는 무효입니다.",
])
async def test_other_notices_do_not_hide_the_measurement(notice):
    _, sections = await read(after=f"<p>{notice}</p>")
    assert [s["text"] for s in sections if s.get("table_evidence")] == ["<td>7.20</td>"]


async def test_correction_beyond_a_second_table_does_not_apply():
    other = TABLE.replace("숙성기간", "배송기간")
    _, sections = await read(after=other + "<p>북부 수치는 무효입니다.</p>")
    assert [s["text"] for s in sections if s.get("table_evidence")] == ["<td>7.20</td>"]


async def test_preserved_measurement_revision_with_swapped_axes():
    table = TABLE.replace("북부", "임시").replace("숙성기간(일)", "북부").replace("임시", "숙성기간(일)")
    _, sections = await read(table, after="<p>북부는 시간 기준입니다.</p>")
    assert not any(s.get("table_evidence") or "<td" in s["text"] for s in sections)
