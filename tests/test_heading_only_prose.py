"""A matching heading and a repeated paragraph do not independently confirm a topic."""

from hashlib import sha256
from unicodedata import normalize

import pytest

from test_prose_evidence_scope import select
from test_research_intent import archive_count, make as make
from test_research_navigation_evidence import URL, add, service as service


COURSE = "이슬 강좌 일정"
TOUR = "Lime gallery tour"
POINTERS = f"{COURSE} 자세히 보기 → " * 60
NOTICE = "Tickets for a train must be collected in person. Ask at the desk for details. "
FILLER = NOTICE * 15


def article(title, body):
    return f"<main><h2>{title}</h2><p>{body}</p></main>".encode()


@pytest.mark.parametrize("size", [500, 3500])
async def test_every_arrow_label_is_a_pointer_even_in_a_long_flat_paragraph(service, size):
    add(service, article(COURSE, POINTERS))
    result = await service.research_web(COURSE, urls=[URL], max_chars_per_section=size)
    assert not result["sections"] and not result["unverified_excerpts"]
    (page,) = result["pages"]
    assert page["intent_alignment"]["reason"] == "navigation_only"
    assert POINTERS.strip() in service.read_archive(**page["read_archive_hint"])["markdown"]
    requested = await service.research_web(COURSE + " 바로가기", urls=[URL])
    assert requested["sections"][0]["navigation_only"]


@pytest.mark.parametrize("size", [500, 3500])
async def test_repetition_is_not_independent_support_for_the_heading(service, size):
    add(service, article(TOUR, FILLER))
    result = await service.research_web(TOUR, urls=[URL], max_chars_per_section=size)
    handoff = result["intent_diagnostics"]["caller_handoff"]
    assert not handoff["evidence_counts"]["source_passages"]
    assert "cite" not in handoff["action_hint"]
    assert all(not row["quote_eligible"] for row in result["sections"])
    (page,) = result["pages"]
    assert page["intent_alignment"]["support_level"] == "weak_unverified"
    assert page["intent_alignment"]["positive_body_terms"] == []
    assert FILLER.strip() in service.read_archive(**page["read_archive_hint"])["markdown"]


async def test_discovered_repetitions_are_not_automatically_archived(make):
    service = make([("tour", TOUR, f"# {TOUR}\n\n{FILLER}")])
    result = await service.research_web(TOUR, sources=["web"])
    (page,) = result["pages"]
    assert not page["archive_saved"] and not archive_count(service)
    (row,) = result["sections"]
    assert FILLER.strip() in row["text"]
    assert row["quote_eligible"] is False and "read_archive_hint" not in row


@pytest.mark.parametrize("question,answer,extra", [
    (TOUR, "The artwork was moved to North Hall.", FILLER),
    (TOUR, "The artist did not move the collection.", "Go to site " * 70),
    (COURSE, "신청은 2월 17일부터 받습니다.", FILLER),
    (COURSE, "이슬 강좌는 다음 달에 개설하지 않습니다.", POINTERS),
    (COURSE, "신청은 2월 17일부터 받지 않습니다.", POINTERS),
])
@pytest.mark.parametrize("saved", [True, False])
@pytest.mark.parametrize("size", [500, 3500])
async def test_first_statement_is_a_contiguous_lead_and_not_a_verified_answer(
        service, question, answer, extra, saved, size):
    add(service, article(question, answer + " " + extra))
    result = await service.research_web(
        question, urls=[URL], max_chars_per_section=size, save_to_archive=saved)
    (row,) = result["sections"]
    source = f"## {question}\n\n{answer} {extra.strip()}"
    start, end = row["char_range"]
    assert start == 0 and end <= size
    assert row["text"] == source[:end] == f"## {question}\n\n{answer}"
    assert row["section_char_range"] == [0, len(source)]
    assert row["content_sha256"] == sha256(source.encode()).hexdigest()
    assert row["quote_eligible"] is False and row["intent_alignment"]["level"] == "weak"
    handoff = result["intent_diagnostics"]["caller_handoff"]
    assert result["status"] == "partial"
    assert handoff["evidence_counts"]["weak_sections"] == 1
    assert "cite" not in handoff["action_hint"]
    assert row["continue"]["offset"] == end
    if saved:
        assert handoff["next_if_needed"] == "read_archive"
        assert service.read_archive(**row["read_archive_hint"])["markdown"].startswith(row["text"])
        resume = {name: value for name, value in row["continue"].items() if name != "reader"}
        assert resume["expected_content_sha256"] == row["content_sha256"]
        assert service.read_archive(**resume)["markdown"] == source[end:]
    else:
        assert not archive_count(service)
        assert "read_archive_hint" not in row and "read_archive" not in str(handoff)
        assert row["continue"]["reader"] == "source_url"


def test_nfd_setext_heading_and_first_statement_share_the_original_coordinates():
    start = normalize("NFD", f"{COURSE}\r\n=====\r\n\r\n신청서는 4월 9일까지 받습니다.")
    source = start + "\r\n\r\n" + FILLER
    (row,) = select(COURSE, source)
    assert row["text"] == start and row["continue"]["offset"] == len(start)


@pytest.mark.parametrize("body", [
    (f"{COURSE}은 변경되지 않았습니다. " * 40),
    ("정원은 12명입니다. 개강일은 4월 13일입니다. " * 30),
    ("강물은 흘러간다.\n우리는 걷는다.\n" * 40),
    "~~~text\n" + FILLER + "\n~~~",
    "| 강의 | 모집 |\n| --- | --- |\n" + "| 그림 교실 | 4명 |\n" * 42,
    FILLER + "단, 이번에는 접수하지 않습니다.",
])
def test_repetition_alone_never_strips_authored_content(body):
    source = f"# {COURSE}\n\n" + body
    (row,) = select(COURSE, source, size=3500)
    assert row["text"] == source and "quote_omission_reason" not in row


def test_the_title_cannot_override_required_terms_or_displaced_exclusions():
    intro = "The paintings moved to the library."
    source = f"# {TOUR}\n\n{intro} " + FILLER
    assert not select(TOUR, source, must_include=["Lime"])
    assert not select(TOUR, source, exclude_terms=["library"])
    assert not select(TOUR, source, exclude_terms=["desk"])


@pytest.mark.parametrize("fact", [
    "개설 강좌는 주말반입니다.",
    "신청은 2월 17일부터 받습니다.",
    "신청이 필요하지 않습니다.",
])
async def test_an_independent_claim_inside_the_arrows_remains_readable(service, fact):
    add(service, article(COURSE, POINTERS + fact + " → " + POINTERS))
    result = await service.research_web(COURSE, urls=[URL])
    assert not result["pages"][0]["intent_alignment"].get("navigation_only")
    (row,) = result["sections"]
    assert fact in row["text"] and row.get("quote_eligible", True)


def test_a_complete_passage_keeps_priority_over_a_recovered_heading():
    first = f"# {TOUR}\n\nThe paintings moved to the library. " + FILLER
    second = f"## Statement\n\nThe {TOUR} begins at the library."
    rows = select(TOUR, first + "\n\n" + second)
    assert rows[0]["text"] == second and rows[1]["quote_eligible"] is False
