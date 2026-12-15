"""A returned answer keeps its own school, edition, role and qualifying note."""

from hashlib import sha256
from unicodedata import normalize

import pytest

from local_crawler.devdocs import DevDocs
from local_crawler.query_intent import build_query_plan


SCOPE = "한빛대학교 2027학년도 수시 지역균형전형"
QUERY = f"{SCOPE} 제출 서류 면제"
NOTE = "※ 단, 전자 제공에 동의하지 않은 지원자는 원본을 제출해야 합니다."


def select(source, query=QUERY, *, limit=6, maximum=500, **hints):
    digest = sha256(source.encode()).hexdigest()
    page = {
        "url": "https://reader.example.test/handbook",
        "title": QUERY,
        "markdown": source,
        "devdocs": {"content_sha256": digest},
    }
    result = DevDocs(None).select_sections(
        [page],
        query,
        plan=build_query_plan(query, **hints),
        max_sections=limit,
        max_chars_per_section=maximum,
    )
    for row in result["sections"]:
        start, end = row["char_range"]
        left, right = row["section_char_range"]
        assert 0 <= left <= start < end <= right <= len(source)
        assert row["content_sha256"] == digest
        assert row["text"] == source[start:end] and end - start <= maximum
        for item in row.get("table_evidence", {}).get("context", []):
            linked = source[slice(*item["char_range"])]
            assert sha256(linked.encode()).hexdigest() == item["text_sha256"]
            if "text" in item:
                assert linked == item["text"]
    return result


@pytest.mark.parametrize(
    "wrong,right",
    [
        ("지원자 공지입니다. 2026학년도", "2027학년도"),
        ("참고로 은샘대학교", "한빛대학교"),
        ("전형 안내입니다. 정시", "수시"),
        ("일반전형", "지역균형전형"),
    ],
)
@pytest.mark.parametrize("reverse", [True, False])
def test_changed_source_scope_in_prose_overrides_the_heading(wrong, right, reverse):
    lines = [
        f"{wrong} 제출 서류 면제 대상은 수료증입니다.",
        f"{right} 제출 서류 면제 대상은 졸업장입니다.",
    ]
    body = f"# {SCOPE}\n\n" + " ".join(reversed(lines) if reverse else lines)
    rows = select(body)["sections"]
    assert any("졸업장" in row["text"] for row in rows)
    assert all("수료증" not in row["text"] for row in rows)


@pytest.mark.parametrize("second", ["v2.0부터", "v2.0", "Version 2.0"])
def test_distinct_game_version_in_next_sentence(second):
    body = (
        "# 여울섬 v1.2 업데이트\n\n여울섬 게임의 보급 대기시간은 20초입니다. "
        f"{second} 보급 대기시간은 50초입니다."
    )
    rows = select(body, "여울섬 v1.2 게임 보급 대기시간")["sections"]
    assert any("20초" in row["text"] for row in rows)
    assert all("50초" not in row["text"] for row in rows)


def test_previous_edition_in_a_comparison_does_not_relabel_the_answer():
    body = f"# {SCOPE}\n\n2026학년도와 달리 이번 제출 서류 면제 대상은 졸업장입니다."
    rows = select(body)["sections"]
    assert any("졸업장" in row["text"] for row in rows)


def test_nfd_scopes_use_original_coordinates_even_after_casefold_expansion():
    body = normalize(
        "NFD",
        "# ß 한빛대학교 2026학년도 수시 지역균형전형\n\n제출 서류 면제 대상은 수료증입니다.\n\n"
        f"# ß {SCOPE}\n\n제출 서류 면제 대상은 졸업장입니다.",
    )
    (row,) = select(body)["sections"]
    assert "졸업장" in normalize("NFC", row["text"])
    scope = {
        item["kind"]: normalize("NFC", body[slice(*item["char_range"])])
        for item in row["scope_evidence"]
    }
    assert scope == {
        "institution": "한빛대학교",
        "academic_year": "2027",
        "admission_round": "수시",
        "program": "지역균형전형",
    }


def test_comparison_preserves_requested_school_year_pairs():
    body = "\n".join(
        f"## {school} {year}학년도 수시\n\n제출 서류 면제 대상은 {document}입니다.\n"
        for school, year, document in [
            ("한빛대학교", 2026, "수료증"),
            ("은샘대학교", 2027, "증명서"),
            ("한빛대학교", 2027, "등록증"),
            ("은샘대학교", 2026, "졸업장"),
        ]
    )
    rows = select(
        body, "한빛대학교 2027학년도 수시와 은샘대학교 2026학년도 수시 제출 서류 면제 비교"
    )["sections"]
    assert len(rows) == 2
    assert {"등록증" in r["text"] for r in rows} == {True, False}
    assert {"졸업장" in r["text"] for r in rows} == {True, False}
    assert not any("수료증" in r["text"] or "증명서" in r["text"] for r in rows)


@pytest.mark.parametrize(
    "role,other,subject",
    [
        ("원전", "후대 해설", "청람 읍지 조항 문구"),
        ("원작 소설", "영화판", "하늘섬 주인공 결말"),
        ("사회 운동", "신체 운동", "운동 확산 경로"),
    ],
)
@pytest.mark.parametrize("hint", ["raw", "context", "must_include", "compare"])
def test_role_is_bound_to_an_authored_sibling_not_a_title_alone(role, other, subject, hint):
    body = (
        f"# {subject}\n\n## {other}\n\n{subject} 대조 구절입니다.\n\n"
        f"## {role}\n\n{subject} 첫째 구절입니다.\n\n### 추가\n\n{subject} 둘째 구절입니다."
    )
    query = {"raw": f"{role} {subject}", "compare": f"{role} {other} {subject} 비교"}.get(
        hint, subject
    )
    hints = {"context": {"context": role}, "must_include": {"must_include": [role]}}.get(hint, {})
    rows = select(body, query, limit=2 if hint == "compare" else 6, **hints)["sections"]
    assert any("첫째" in row["text"] for row in rows)
    assert any("대조" in row["text"] for row in rows) == (hint == "compare")
    assert all("구절" in row["text"] for row in rows)


def short_table(heading):
    return (
        f"# 입학 자료집\n\n{heading}\n\n"
        '<table><thead><tr><th>대학</th><th scope="col">2027학년도 수시</th>'
        '<th scope="col">2026학년도 수시</th></tr></thead><tbody>'
        '<tr><th scope="row">한빛대학교 지역균형전형</th><td>재학증</td><td>수료증</td></tr>'
        '<tr><th scope="row">은샘대학교 지역균형전형</th><td>등록증</td><td>졸업장</td></tr>'
        "</tbody></table>"
    )


def test_short_values_need_the_attached_topic_and_only_their_own_headers():
    body = short_table("## 제출 서류 면제")
    (row,) = select(body, must_include=["수시", "지역균형전형"])["sections"]
    assert row["text"] == "<td>재학증</td>"
    context = [body[slice(*item["char_range"])] for item in row["table_evidence"]["context"]]
    assert "## 제출 서류 면제" in context
    assert any("2027학년도" in label for label in context)
    assert not any("2026학년도" in label or "은샘" in label for label in context)


@pytest.mark.parametrize(
    "heading",
    [
        "## 다른 주제",
        "## 제출 서류 면제\n\n이 표는 전혀 다른 활동입니다.",
        "## [제출 서류 면제](https://reader.example.test/other)",
        "## 안내\n\n> 제출 서류 면제",
        "## 안내\n\n<span hidden>제출 서류 면제</span>",
    ],
)
def test_unbound_text_is_not_a_short_cell_label(heading):
    rows = select(short_table(heading))["sections"]
    assert not any("table_evidence" in row for row in rows)


def test_explicit_column_can_supply_required_term_but_not_another_rows_value():
    body = (
        "# 입학 자료집\n\n<table><thead><tr><th>대학</th><th>2027학년도 수시</th></tr></thead>"
        '<tbody><tr><th scope="row">한빛대학교 지역균형전형</th><td>제출 서류 면제 재학증</td></tr>'
        '<tr><th scope="row">은샘대학교 지역균형전형</th><td>제출 서류 면제 수료증</td></tr></tbody></table>'
    )
    assert any("재학증" in r["text"] for r in select(body, must_include=["수시"])["sections"])
    assert not select(body, must_include=["수시", "수료증"])["sections"]


def test_html_table_note_keeps_its_own_hash_and_coordinates():
    body = (
        f"# {SCOPE} 제출 서류 면제\n\n<table><tr><th>대학</th><th>서류명</th></tr>"
        '<tr><th scope="row">한빛대학교</th><td>제출 서류 면제 재학증※</td></tr>'
        '<tr><th scope="row">은샘대학교</th><td>제출 서류 면제 출석증</td></tr>'
        f"</table>\n\n## 유의 사항\n\n{NOTE}"
    )
    rows = select(body)["sections"]
    (table,) = [r for r in rows if r.get("table_evidence")]
    assert table["text"].startswith("<tr>") and table["text"].endswith("</tr>")
    notes = [item for item in table["table_evidence"]["context"] if item["kind"] == "footnote"]
    assert [item["text"] for item in notes] == [NOTE]
    other = select(body, QUERY.replace("한빛대학교", "은샘대학교"))["sections"]
    assert any("출석증" in row["text"] for row in other)
    assert not any(NOTE in str(row) for row in other)


def test_another_years_exception_must_not_be_joined_to_the_table():
    body = (
        f"# {SCOPE} 제출 서류 면제\n\n|대상|서류|\n|---|---|\n|졸업자|재학증※|\n\n"
        "## 유의 사항\n\n※ 단, 2026학년도 지원자는 재학증을 제출해야 합니다."
    )
    rows = select(body)["sections"]
    assert any("재학증※" in row["text"] for row in rows)
    assert all("2026학년도" not in row["text"] for row in rows)


@pytest.mark.parametrize("boundary", [", ", ";\n", "\n"])
def test_new_year_mid_paragraph_does_not_inherit_previous_claim(boundary):
    body = (
        f"# {SCOPE}\n\n제출 서류 면제 대상은 재학증이며{boundary}"
        "2026학년도 제출 서류 면제 대상은 졸업장입니다."
    )
    (row,) = select(body)["sections"]
    assert "재학증" in row["text"] and "졸업장" not in row["text"]


@pytest.mark.parametrize("line_end", ["\n", "\r\n"])
def test_pipe_table_keeps_each_value_and_exception_with_the_right_school(line_end):
    body = line_end.join(
        [
            "# 입학 자료집",
            "",
            "## 제출 서류 면제",
            "",
            "| 대학 | 2027학년도 수시 | 2026학년도 수시 | ",
            "|---|---|---|",
            "| 한빛대학교 지역균형전형 | 재학증※ | 수료증 | ",
            "| 은샘대학교 지역균형전형 | 등록증 | 졸업장 |",
            "",
            "### 유의 사항",
            "",
            NOTE,
        ]
    )
    for school, year, document in [
        ("한빛", "2027", "재학증※"),
        ("한빛", "2026", "수료증"),
        ("은샘", "2027", "등록증"),
        ("은샘", "2026", "졸업장"),
    ]:
        query = QUERY.replace("한빛", school).replace("2027", year)
        (row,) = select(body, query)["sections"]
        assert row["text"] == document
        assert row["table_structure"] == "source_cell"
        context = [body[slice(*item["char_range"])] for item in row["table_evidence"]["context"]]
        assert (NOTE in context) == ("※" in document)
        assert any(school in label for label in context) and any(year in label for label in context)


def test_a_note_that_would_not_fit_does_not_leave_an_unqualified_table():
    body = (
        f"# {SCOPE} 제출 서류 면제\n\n| 지원자 | 서류 |\n|---|---|\n"
        f"| 졸업자 | 재학증※ {'수험생' * 145} |\n\n## 유의 사항\n\n{NOTE}"
    )
    result = select(body)
    assert not any("재학증※" in row["text"] for row in result["sections"])


def test_a_specific_column_topic_does_not_borrow_its_neighbors_value():
    body = (
        "# 입학 자료집\n\n<table><tr><th>지원처</th>"
        "<th>2027학년도 수시 제출 서류 면제</th><th>2027학년도 수시 합격 등록</th></tr>"
        '<tr><th scope="row">한빛대학교 지역균형전형</th><td>재학증</td><td>예치금 70만원</td></tr></table>'
    )
    (row,) = select(body)["sections"]
    assert row["text"] == "<td>재학증</td>"
    contexts = [body[slice(*item["char_range"])] for item in row["table_evidence"]["context"]]
    assert "<th>2027학년도 수시 제출 서류 면제</th>" in contexts
    assert not any("합격 등록" in s for s in contexts)


@pytest.mark.parametrize("hidden", ["hidden", 'aria-hidden="true"', 'style="display:none"'])
def test_hidden_ancestor_heading_cannot_supply_a_table_scope(hidden):
    body = (
        f"<div {hidden}>\n\n# {SCOPE}\n\n</div>\n\n## 제출 서류 면제\n\n"
        "<table><tr><th>지원처</th><th>정보</th></tr>"
        "<tr><td>대학</td><td>제출 서류 면제 대상은 재학증입니다.</td></tr></table>"
    )
    assert not any(row.get("scope_evidence") for row in select(body)["sections"])


def test_scope_change_inside_quoted_form_does_not_split_the_answer():
    body = (
        f"# {SCOPE}\n\n제출 서류 면제 대상은 재학증입니다. "
        "이의신청서에 “신청함, 2026학년도 재학 대상자.”라고 적혀 있습니다. "
        "수험생은 원본을 낼 필요가 없습니다."
    )
    (row,) = select(body)["sections"]
    assert row["text"] == body


def test_a_shared_term_cannot_make_conflicting_year_columns_a_single_quote():
    body = short_table("## 제출 서류 면제").replace("<td>", "<td>제출 서류 면제 ")
    result = select(body, "한빛대학교 제출 서류 면제", must_include=["수시", "지역균형전형"])
    assert not any(
        "재학증" in row["text"] and "수료증" in row["text"] for row in result["sections"]
    )
    assert result["continue"]["reason"] == "table_row_context_unavailable"


@pytest.mark.parametrize("html", [True, False])
def test_unmarked_negative_submission_condition_under_a_note_heading(html):
    note = "온라인 제공에 동의하지 않은 지원자는 원본을 제출해야 합니다."
    table = (
        "<table><tr><th>대상</th><th>서류</th></tr>"
        "<tr><td>고교생</td><td>제출 서류 면제 재학증</td></tr></table>"
        if html
        else "|대상|서류|\n|---|---|\n|고교생|재학증|"
    )
    body = f"# {SCOPE} 제출 서류 면제\n\n{table}\n\n## 유의 사항\n\n{note}"
    (row,) = select(body)["sections"]
    assert "재학증" in row["text"]
    if html:
        assert any(item.get("text") == note for item in row["table_evidence"]["context"])
    else:
        assert row["text"].endswith(note)
