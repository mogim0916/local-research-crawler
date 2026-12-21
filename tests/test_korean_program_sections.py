"""Keep the venue's notice and recover only complete programme descriptions."""

from hashlib import sha256
from unicodedata import normalize

import pytest

from local_crawler.devdocs import DevDocs
from local_crawler.query_intent import build_query_plan
from test_research_intent import exact_sections, make as make, url


QUERY = "가람박물관 영상실의 상영 프로그램은 어디에서 소개하나요?"
TITLE = "시설 안내 | 영상실"
INTRO = "## 영상실\n\n영상실은 바닷속에 사는 이웃들의 모습을 만날 수 있는 곳입니다.\n\n"
NOTICE = (
    "## 영상실 상영 방식 안내\n\n"
    "영상실은 기기 점검으로 입체 상영을 일시 중지합니다. "
    "입체 상영프로그램은 평면으로 바꾸어 상영합니다.\n\n"
    "※ 점검 결과에 따라 기간이 달라질 수 있습니다.\n\n"
)
PARENT = "## 특별 프로그램\n\n"
FIRST = (
    "### 1\\. 고래와 산호\n\n"
    "친구를 찾아 바다로 떠난 고래가 산호초에 들른 이야기를 들려줍니다.\n\n"
    "*상영시간*\n08:15, 11:05 \\| 상영시간 32분\n\n"
)
SECOND = (
    "### 2\\. 놀이터\n\n"
    "갯벌에는 어떤 생물이 살고 있을까요? 우글거리는 게와 조개를 찾아봅니다.\n\n"
    "*상영시간*\n17:00 \\| 상영시간 32분\n\n"
)
GUIDE = INTRO + NOTICE + PARENT + FIRST + SECOND


def select(body=GUIDE, *, question=QUERY, title=TITLE, limit=6, size=500, **hints):
    digest = sha256(body.encode()).hexdigest()
    page = {"title": title, "url": url("venue"), "markdown": body, "devdocs": {"content_sha256": digest}}
    result = DevDocs(None, registry=[]).select_sections(
        [page], question, plan=build_query_plan(question, **hints),
        max_sections=limit, max_chars_per_section=size,
    )
    assert len(result["sections"]) <= limit
    assert not result["alignments"][0]["semantic_truth_verified"]
    for row in result["sections"]:
        start, end = row["char_range"]
        assert body[start:end] == row["text"] and 0 < end - start <= size
        assert row["content_sha256"] == digest
    return result["sections"]


@pytest.mark.parametrize("form", ["NFC", "NFD"])
@pytest.mark.parametrize("size", [500, 3500])
def test_programmes_keep_original_ranges_beside_the_unchanged_notice(form, size):
    body = normalize(form, GUIDE.replace("\n", "\r\n"))
    rows = select(body, question=normalize(form, QUERY), title=normalize(form, TITLE), size=size)
    assert [row["text"] for row in rows] == [
        normalize(form, part.replace("\n", "\r\n")) for part in (NOTICE, FIRST, SECOND)]
    assert select(body, title=normalize(form, TITLE), size=size, limit=1) == rows[:1]
    assert select(body, title=normalize(form, TITLE), size=size, limit=2) == rows[:2]
    for row in rows[1:]:
        assert row["matched_terms"] == ["상영"]
        assert row["intent_alignment"]["level"] == "weak"
        assert row["section_char_range"] == row["char_range"] and not row["truncated"]
        assert row.get("quote_eligible", True)


@pytest.mark.parametrize("activity", ["공연", "교육", "체험"])
def test_activity_comes_from_the_question_and_an_unrelated_denial_does_not_hide_it(activity):
    notice = "## 창작홀 안내\n\n창작홀의 상영 프로그램은 강사가 진행합니다.\n\n"
    body = "이 문서는 주차 요금을 다루지 않습니다.\n\n" + notice + PARENT + FIRST + SECOND
    query = "해담미술관 창작홀의 상영 프로그램은 어디서 안내하나요?"
    rows = select(body.replace("상영", activity), question=query.replace("상영", activity),
                  title="창작홀 | 이용 안내")
    assert [s["text"] for s in rows] == [s.replace("상영", activity) for s in (notice, FIRST, SECOND)]


def test_description_and_its_clock_can_be_indented_below_a_different_heading():
    picture = "- ![공연](https://example.test/poster.png)\n\n"
    item = (
        "  #### River Days\n\n  물속으로 떠난 강아지는 어디로 갔을까?\n\n"
        "  **상영 시간**\n  09:30, 17:15 \\| 상영시간 18분\n\n"
        "  *이용 조건*\n  보호자 동반\n" + picture
    )
    body = INTRO + NOTICE + "## 기획작\n\n" + picture + item
    assert [r["text"] for r in select(body)] == [NOTICE, item]


def test_a_topic_only_in_a_heading_does_not_bind_the_list():
    heading = "## 영상실 상영 프로그램\n\n시설 이용 방법은 안내실에서 확인하세요.\n\n"
    rows = select(GUIDE.replace(NOTICE, heading))
    assert all("고래" not in row["text"] and "놀이터" not in row["text"] for row in rows)


@pytest.mark.parametrize("other", [
    "## 교육실 상영 프로그램\n\n", "## 바람홀의 특별 프로그램\n\n", "## 여울박물관 행사\n\n",
    "## 영상실별관 프로그램\n\n", "## 프로그램 폐지\n\n", "## 해양극장에서의 강좌\n\n",
])
def test_a_different_facility_or_cancelled_programme_cannot_borrow_the_notice(other):
    rows = select(GUIDE.replace(PARENT, other))
    assert all("고래" not in row["text"] and "놀이터" not in row["text"] for row in rows)


@pytest.mark.parametrize("status", [
    "영상실의 상영 프로그램은 폐지했습니다.", "영상실은 운영을 중단합니다.",
    "영상실의 상영 프로그램은 운영하지 않습니다.", "영상실의 상영 프로그램은 일시 중지합니다.",
    "영상실은 상영 프로그램을 다루지 않습니다.", "영상실 상영 프로그램은 취소되었습니다.",
    "영상실의 상영 프로그램을 상영합니다. 다만 현재는 일시 중지합니다.",
    "교육관의 상영 프로그램은 매일 진행합니다.",
])
def test_old_list_cannot_fill_a_slot_with_only_a_closure_as_support(status):
    rows = select(GUIDE.replace(NOTICE, f"## 영상실 상영 안내\n\n{status}\n\n"))
    assert all("고래" not in row["text"] and "놀이터" not in row["text"] for row in rows)


@pytest.mark.parametrize("item", [
    "### 고래와 산호\n\n", "### 고래와 산호\n\n*상영시간*\n08:15\n\n",
    FIRST.replace("상영시간", "대여시간"), FIRST.replace("상영시간", "시간"),
    FIRST.replace("상영시간", "상영관 입장시간"), FIRST.replace("08:15, 11:05", "32분"),
    FIRST.replace("08:15, 11:05", "미정"), FIRST.replace("08:15, 11:05", "08:15이 아닙니다."),
    FIRST.replace("*상영시간*", "다목적홀 상영시간"), FIRST.replace("친구를", "예술관에서 친구를"),
    FIRST.replace("*상영시간*", "[상영시간](https://example.test)"),
    FIRST.replace("친구를", "별책의 예시입니다. 친구를"),
    FIRST.replace("고래와 산호", "상영시간"), FIRST.replace("1\\. 고래와 산호", "1"),
    FIRST.replace("친구를", "이 문서는 상영 정보를 다루지 않습니다. 친구를"),
    FIRST.replace("친구를", "운영을 전혀 하지 않습니다. 친구를"),
    FIRST.replace("친구를", "음악홀에 사는 친구를"),
    FIRST.replace("08:15", "08:15 취소"),
    FIRST.replace("*상영시간*\n08:15, 11:05", "> 상영시간: 08:15"),
])
def test_unsupported_entries_do_not_take_an_extra_slot(item):
    rows = select(INTRO + NOTICE + PARENT + item)
    assert [r["text"] for r in rows] == [NOTICE]


@pytest.mark.parametrize("hints", [
    {"context": "휴일"}, {"exclude_terms": ["바람"]}, {"must_include": ["기기"]},
    {"entity_type": "place"}, {"aliases": {"상영": ["영화"]}}, {"title": "시설 안내 | 영상실별관"},
    {"title": "영상실 | 시설 안내 | 교육실"},
])
def test_constraints_and_title_conflicts_keep_the_usual_floor(hints):
    rows = select(**hints)
    assert all("고래" not in row["text"] and "놀이터" not in row["text"] for row in rows)


@pytest.mark.parametrize("restriction", ["운영을 중단합니다.", "모든 일정이 취소되었습니다."])
def test_no_clipped_programme_and_no_hidden_later_restriction(restriction):
    text = FIRST.replace("친구를", "파도가 힘차게 칩니다. " * 80 + "친구를")
    body = INTRO + NOTICE + PARENT + text
    assert [r["text"] for r in select(body, size=500)] == [NOTICE]
    assert [r["text"] for r in select(body, size=3500)] == [NOTICE, text]
    rows = select(body + "## 공지\n\n" + restriction, size=3500)
    assert all("고래" not in r["text"] for r in rows)


@pytest.mark.parametrize("size", [500, 3500])
async def test_research_keeps_other_sources_slots_and_reopens_exact_programmes(make, size):
    source = f"# {TITLE}\n\n" + GUIDE
    other = "# 행사 소식\n\n가람박물관 영상실의 상영 프로그램은 매달 새로 소개합니다."
    service = make([("venue", TITLE, source), ("news", "행사 소식", other)])
    arguments = {"urls": [url("venue"), url("news")], "max_chars_per_section": size}
    two = await service.research_web(QUERY, **arguments, max_sections=2)
    assert {row["url"] for row in two["sections"]} == set(arguments["urls"])
    assert any("일시 중지" in row["text"] for row in two["sections"])
    more = await service.research_web(QUERY, **arguments, max_sections=4)
    exact_sections(more, service)
    assert [row["char_range"] for row in more["sections"][:2]] == [row["char_range"] for row in two["sections"]]
    assert [row["text"].rstrip() for row in more["sections"][2:]] == [FIRST.rstrip(), SECOND.rstrip()]
    for row in more["sections"][2:]:
        assert row["read_archive_hint"]["offset"] == row["char_range"][0]
        assert row["read_archive_hint"]["expected_content_sha256"] == row["content_sha256"]
        original = service.read_archive(**row["read_archive_hint"])["markdown"]
        assert original[:len(row["text"])] == row["text"]
