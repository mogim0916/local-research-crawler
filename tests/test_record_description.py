"""Short record excerpts can carry their own description without changing rank."""

import pytest

from local_crawler import devdocs


QUERY = "연화 청자의 제작지는 어디인가요?"
RECORD = ("**연화 청자**\n\n- **다른 명칭** 보물 연화 무늬 청자(1992)\n- **제작지** 한국\n"
          "- **시대** 고려 후기\n- **전시 위치** 중앙 전시실 동쪽 진열장\n- **크기** 높이 12 cm\n\n")
LEAD = "대표적인 예가 연화 무늬 청자이다. 이 그릇은 바닷가에서 찾았다. 강진에서 구웠다. "
PAD = "유약의 색은 " + "매우 " * 180 + "맑다. "


def select(text, limit=500):
    page = dict(url="https://catalog.example.org/item", title="목록", markdown=text,
                engine="markdown-source", devdocs={})
    row, = devdocs.DevDocs(None, registry=[]).select_sections(
        [page], QUERY, max_chars_per_section=limit
    )["sections"]
    return row


@pytest.mark.parametrize("lead", [LEAD, "연화 청자는 강진에서 구웠다. "])
def test_record_lead_is_one_original_span(lead):
    text = RECORD + lead + PAD
    row = select(text)
    end = len(RECORD + lead)
    assert row["text"] == text[:end]
    assert row["char_range"] == [0, end]
    assert row["continue"]["offset"] == end
    assert row["section_char_range"] == [0, len(text)]
    full = select(text, 3500)
    assert full["text"] == text
    assert row["score"] == full["score"]
    assert row["intent_alignment"] == full["intent_alignment"]


@pytest.mark.parametrize("other", [
    "연화 무늬 백자는 남쪽에서 구웠다. ",
    "이웃 마을의 대표적인 예가 국화 무늬 청자이다. ",
    "연화 청자는 " + "매우 " * 180 + "맑다. ",
    "연화 청자는 강진에서 구웠다. 다만 일부는 산지가 불명이다. ",
    "연화 청자는 [도판](https://example.org)을 참조한다. ",
])
def test_no_borrowed_or_partial_description(other):
    assert select(RECORD + other + PAD)["text"] == RECORD


@pytest.mark.parametrize("name", ["국화 청자", "다른 그릇", "산수 백자"])
def test_lead_stops_before_new_subject(name):
    row = select(RECORD + LEAD + name + "는 다른 지역에서 만들었다. " + PAD)
    assert row["text"] == RECORD + LEAD


def test_do_not_raise_weak_label_support():
    short = RECORD.partition("- **시대")[0] + "\n"
    assert select(short + LEAD + PAD)["text"] == short
