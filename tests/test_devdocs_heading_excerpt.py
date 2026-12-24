"""Heading/body ties must preserve authored spans and existing admission gates."""

from hashlib import sha256
from unicodedata import normalize

import pytest

from local_crawler import devdocs, doc_passages, doc_sections, doc_terms
from local_crawler.config import Settings
from local_crawler.network import FetchResult
from local_crawler.service import CrawlerService

ROOT = "https://passages.example.test/"
TOPIC = "도시 공원"
HEAD = "# 도시 공원\n\n"
PROSE = "도시 공원에서는 나무 그늘의 온도가 낮아졌습니다. "
PAD = "수업에서는 종이배 접는 방법을 단계별로 설명했습니다. "


def page(text, name="one"):
    return {
        "url": ROOT + name + ".md",
        "title": "Notes",
        "markdown": text,
        "engine": "markdown-source",
        "devdocs": {"content_sha256": sha256(text.encode()).hexdigest()},
    }


def select(text, **kwargs):
    return devdocs.DevDocs(None, registry=[]).select_sections(
        [page(text)], TOPIC, max_chars_per_section=500, **kwargs
    )["sections"]


@pytest.mark.parametrize("heading", [HEAD, "## 도시 공원\r\n\r\n", "도시 공원\n=====\n\n"])
@pytest.mark.parametrize("length", [500, 501, 508, 521, 1100])
def test_exceeding_the_cap_by_a_character_cannot_hide_an_independent_body(heading, length):
    text = heading + (PROSE * 60)[: length - len(heading)]
    (row,) = select(text)
    start, end = row["char_range"]
    assert start == (0 if length == 500 else len(heading))
    assert start < end <= min(length, start + 500)
    assert row["text"] == text[start:end] and PROSE in row["text"]
    assert row["section_char_range"] == [0, length]
    assert row["heading_path"] == [TOPIC]
    assert row["truncated"] == (length > 500)
    assert bool(row["continue"]) == (end < length)
    if end < length:
        assert row["continue"]["offset"] == end


def test_a_heading_merged_with_its_prose_keeps_priority_and_never_rescores(monkeypatch):
    intro = PROSE + "\n\n"
    text = HEAD + intro + PROSE * 50
    (section,) = doc_sections.index_sections(text)[0]
    calls = []
    original = doc_terms._matching_tokens

    def count(source, *args, **kwargs):
        calls.append(source)
        return original(source, *args, **kwargs)

    monkeypatch.setattr(doc_passages, "_matching_tokens", count)
    assert doc_passages._excerpt(text, section, {"도시", "공원"}, 500) == (0, len(HEAD + intro))
    assert calls == [HEAD]


def test_short_body_precedes_a_long_tie_and_keeps_adjacent_context():
    prefix = HEAD + PROSE * 24 + "\n\n"
    wanted = "저자의 관찰\n\n" + PROSE + "\n\n다음 문장입니다.\n\n"
    (row,) = select(prefix + wanted + PAD * 30)
    assert row["text"] == wanted
    assert row["char_range"] == [len(prefix), len(prefix + wanted)]
    assert row["continue"]["offset"] == len(prefix + wanted)


def test_closed_exclusions_and_indivisible_fences_do_not_supply_or_cut_prose():
    noise = "".join(f"- [도시 공원 {i}](/{i})\n" for i in range(6))
    code = "~~~\n" + PROSE * 24 + "\n~~~\n\n"
    prefix = HEAD + noise + "\n" + code
    (row,) = select(prefix + PROSE * 24)
    assert row["char_range"][0] == len(prefix)
    assert row["text"].startswith(PROSE) and row["excluded_regions"] == 1
    assert row["code_count"] == row["table_count"] == 0


@pytest.mark.parametrize(
    "body",
    [
        "",
        PAD * 30,
        "공원을 기록했습니다. " * 60,
        "이 안내는 도시 공원을 다루지 않습니다. " * 32,
        "이 글은 도시 공원에 관한 문서가 아닙니다. " * 30,
        PAD * 30 + "\n\n도시 공원",
        PAD * 30 + "\n\n[자세히](/도시/공원)",
        "<aside>" + PROSE * 30 + "</aside>",
        "<span hidden>" + PAD * 30 + PROSE * 30 + "</span>",
        "~~~text\n" + PROSE * 30 + "\n~~~\n",
        "<table><tr><td>" + PROSE * 30 + "</td></tr></table>",
    ],
)
def test_no_promotion_of_empty_partial_disclaimed_or_unreadable_sources(body):
    assert select(HEAD + body) == []


def test_existing_sections_stay_first_even_with_a_higher_scoring_discarded_heading():
    long = page(HEAD + PROSE * 40)
    short = page("## 현장 자료\n\n" + PROSE, "other")
    reader = devdocs.DevDocs(None, registry=[])

    def selected(limit):
        return reader.select_sections(
            [long, short], TOPIC, max_chars_per_section=500, max_sections=limit
        )["sections"]

    (previous,) = selected(1)
    assert previous["url"] == short["url"]
    first, second = selected(2)
    assert first == previous and second["url"] == long["url"]
    assert second["score"] > first["score"]


def test_a_requirement_supported_only_by_the_title_cannot_justify_a_new_passage():
    plan = devdocs.build_query_plan(TOPIC, must_include=["측정값"])
    head = "# 도시 공원 측정값\n\n"
    assert not select(head + PROSE * 26, plan=plan)
    (row,) = select(head + ("측정값을 기록했습니다. " + PROSE) * 26, plan=plan)
    assert "측정값" in row["text"]


@pytest.mark.parametrize("enforce", [False, True])
def test_denied_source_stays_unselected_even_if_its_heading_contains_the_query(enforce):
    body = normalize("NFD", "도시 공원에 관한 글이 아닙니다. " * 27)
    assert not select(HEAD + body, enforce_alignment=enforce)


def test_fallback_does_not_promote_explicitly_excluded_context():
    plan = devdocs.build_query_plan(TOPIC, exclude_terms=["그늘"])
    assert not select(HEAD + PROSE * 24, plan=plan)
    (row,) = select(HEAD + ("도시 공원은 여름에도 휴무가 아닙니다. " * 35), plan=plan)
    assert "휴무가 아닙니다" in row["text"]


@pytest.mark.parametrize("label", ["소식이", "안내문이", "기사가", "보고서가"])
def test_disclaimed_topic_does_not_reenter_through_the_heading(label):
    body = f"이 자료는 도시 공원에 관한 {label} 아닙니다. " * 32
    assert not select(HEAD + body)


def test_navigation_prompts_alone_cannot_rescue_an_english_heading():
    def passages(prose):
        source = "# City park\n\n" + prose * 32
        return devdocs.DevDocs(None, registry=[]).select_sections(
            [page(source)],
            "city park",
            max_chars_per_section=500,
        )["sections"]

    assert not passages("Click here to read all about the city park. ")
    (row,) = passages("The city park does not close in December. ")
    assert "does not close" in row["text"]


@pytest.mark.parametrize(
    "pointer",
    [
        "도시 공원에 대한 자세한 내용은 여기를 클릭하세요. ",
        "도시 공원 자세히 보기. ",
        "도시 공원의 부대 시설 안내 바로가기. ",
    ],
)
def test_only_a_pointer_to_the_requested_material_is_not_new_body_evidence(pointer):
    assert not select(HEAD + pointer * 50)
    fact = "도시 공원은 11월에 문을 닫지 않습니다. "
    (row,) = select(HEAD + (fact + pointer) * 25)
    assert fact in row["text"]


def test_factual_denial_of_priority_is_not_a_topic_disclaimer():
    fact = "도시 공원을 다룬 첫 기사가 아닙니다. 이전 보도는 지난해에 나왔습니다. "
    (row,) = select(HEAD + fact * 30)
    assert fact in row["text"]


async def test_reopened_quote_uses_original_nfd_offsets_and_rejects_a_stale_pin(tmp_path):
    url = ROOT + "one.md"
    text = normalize(
        "NFD", "# 도시 공원\r\n\r\n" + "도시 공원의 기록은 “7명이 아니었다.” x ≤ 3.5, −10%. " * 28
    )

    class Fetcher:
        async def fetch(self, target, **kwargs):
            assert target == url
            return FetchResult(url, b"\xef\xbb\xbf" + text.encode(), "text/markdown", 200, {})

        async def aclose(self):
            pass

    settings = Settings(
        db_path=tmp_path / "a.sqlite",
        document_root=tmp_path / "inbox",
        decisions_api="off",
        browser=False,
        app_mcp="off",
    )
    service = CrawlerService(settings, fetcher=Fetcher(), allow_local_files=False)
    try:
        result = await service.research_web(
            TOPIC, urls=[url], max_chars_per_section=500, ttl_hours=0
        )
        (section,) = result["sections"]
        start, end = section["char_range"]
        assert text[start:end] == section["text"] and start == text.index("\r\n\r\n") + 4
        assert "“7명이 아니었다.” x ≤ 3.5, −10%" in normalize("NFC", section["text"])
        pin = section["read_archive_hint"]
        assert pin["expected_content_sha256"] == sha256(text.encode()).hexdigest()
        assert service.read_archive(**pin)["markdown"].startswith(section["text"])
        continuation = section["continue"]
        assert continuation["offset"] == end and continuation["reader"] == "read_archive"
        resume = {key: value for key, value in continuation.items() if key != "reader"}
        assert text[end:].startswith(service.read_archive(**resume)["markdown"])
        text = text.replace("7", "9")
        await service.research_web(TOPIC, urls=[url], max_chars_per_section=500, ttl_hours=0)
        with pytest.raises(ValueError, match="content_sha256"):
            service.read_archive(**pin)
    finally:
        await service.aclose()
