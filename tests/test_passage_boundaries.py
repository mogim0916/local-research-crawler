"""Short passage windows must keep conditions and values at their source offsets."""

from hashlib import sha256
from unicodedata import normalize

import pytest

from local_crawler import devdocs, doc_passages, doc_sections, doc_selection
from test_research_intent import archive_count, make as make, response, url


TOPIC = "해안 산책로"
PREFIX = "여러 차례 조사한 현장 기록을 종합하면 " * 12
ENDING = "월요일 휴장은 1,200명 이상일 때만 적용되며, 자동 연장되지 않습니다."
FILL = "담당자와 협의한 후 "


def selected(text, query=TOPIC, **kwargs):
    page = {
        "url": url("walk"),
        "title": "안내",
        "markdown": text,
        "engine": "markdown-source",
        "devdocs": {"content_sha256": sha256(text.encode()).hexdigest()},
    }
    (row,) = devdocs.DevDocs(None, registry=[]).select_sections(
        [page], query, max_chars_per_section=500, **kwargs
    )["sections"]
    start, end = row["char_range"]
    assert text[start:end] == row["text"] and 0 < end - start <= 500
    return row


@pytest.mark.parametrize("prefix", [PREFIX, "해안 안내입니다만 " + PREFIX, TOPIC + " " + PREFIX * 3],
                         ids=["ordinary", "partial-repeat", "repeat"])
@pytest.mark.parametrize("ending", [ENDING, "기준은 −12.75%가 아니라 −1.25%입니다."], ids=["conditional", "decimal"])
def test_keep_keyword_and_end_of_oversized_sentence_together(prefix, ending):
    claim = TOPIC + "는 " + FILL * 35 + ending
    assert 375 < len(claim) < 500
    text = prefix + claim
    row = selected(text)
    assert claim in row["text"]
    assert row["char_range"][1] == len(text)
    assert row["continue"] is None
    assert row["quote_eligible"] is False and row["quote_omission_reason"] == "incomplete_sentence"
    assert row["sentence_char_range"] == [0, len(text)]


def test_tight_fit_keeps_all_characters_of_keyword_and_ending():
    claim = TOPIC + " " + "가" * (499 - len(TOPIC + ENDING)) + ENDING
    assert len(claim) == 500
    assert selected(PREFIX + claim)["text"] == claim


def test_complete_sentence_between_neighbors_does_not_need_a_hold():
    claim = TOPIC + " " + "가" * (499 - len(TOPIC + ENDING)) + ENDING
    prefix = "먼저 다른 이야기입니다.\r\n"
    row = selected(prefix + claim + "\r\n다음 안내입니다.")
    assert row["text"] == claim
    assert row["continue"]["offset"] == len(prefix + claim)
    assert "quote_omission_reason" not in row and "sentence_char_range" not in row


def test_longer_than_one_window_marks_only_that_sentence_without_cutting_a_value():
    prefix = "# 현장 안내\r\n\r\n🍀 다른 이야기입니다. "
    sentence = TOPIC + " " + "평 " * 245 + "−12,345.67%가 아닙니다."
    text = prefix + sentence + " 후속 안내입니다."
    row = selected(text)
    assert row["sentence_char_range"] == [len(prefix), len(prefix + sentence)]
    assert row["quote_eligible"] is False and row["quote_omission_reason"] == "incomplete_sentence"
    assert "−" not in row["text"]
    assert row["continue"]["offset"] == row["char_range"][1] < len(prefix + sentence)


@pytest.mark.parametrize("saved", [False, True])
async def test_reopen_the_whole_sentence_only_from_a_matching_capture(make, saved):
    prefix = "# 공개 기록\r\n\r\n🍀 "
    sentence = normalize("NFD", TOPIC + "는 " + FILL * 42 + ENDING)
    body = prefix + sentence
    service = make([("walk", TOPIC, body)])
    result = await service.research_web(
        TOPIC, urls=[url("walk")], max_chars_per_section=500, save_to_archive=saved, ttl_hours=0
    )
    (row,) = result["sections"]
    start, end = row["char_range"]
    assert body[start:end] == row["text"]
    left, right = row["sentence_char_range"]
    assert body[left:right] == "🍀 " + sentence and right > end
    info = result["intent_diagnostics"]["caller_handoff"]
    assert info["evidence_counts"]["source_passages"] == 0
    assert info["evidence_counts"]["weak_sections"] == 1
    assert "incomplete" in info["action_hint"].lower()
    if not saved:
        assert not archive_count(service) and "read_archive" not in str(info)
        assert "read_archive_hint" not in row and row["continue"]["reader"] == "source_url"
        return
    assert info["next_if_needed"] == "read_archive"
    assert f"offset={left}" in info["action_hint"] and f"max_chars={right - left}" in info["action_hint"]
    pin = row["read_archive_hint"]
    assert pin["expected_content_sha256"] == sha256(body.encode()).hexdigest()
    assert service.read_archive(**pin)["markdown"] == row["text"]
    context = dict(pin, offset=left, max_chars=right - left)
    assert service.read_archive(**context)["markdown"] == body[left:right]
    service.fetcher.routes[url("walk")] = response("walk", body.replace("1,200", "999"))
    await service.research_web(TOPIC, urls=[url("walk")], ttl_hours=0)
    with pytest.raises(ValueError, match="content_sha256"):
        service.read_archive(**context)


@pytest.mark.parametrize("heading", ["# 평일 이용 안내\n", "평일 이용 안내\r\n=====\r\n"])
def test_heading_without_blank_line_does_not_make_a_complete_sentence_partial(heading):
    claim = TOPIC + " " + "평 " * 242 + "열지 않습니다."
    assert len(claim) <= 500 < len(heading + claim)
    row = selected(heading + claim)
    assert row["text"] == claim and row["heading_path"] == ["평일 이용 안내"]
    assert "quote_omission_reason" not in row and "sentence_char_range" not in row


def test_scoped_tie_prefers_the_conclusion_within_the_same_sentence_only():
    heading = "## 2027학년도\n\n"
    sentence = TOPIC + "는 " + FILL * 75 + TOPIC + " " + ENDING
    row = selected(heading + sentence, "2027학년도 " + TOPIC)
    assert row["text"].endswith(TOPIC + " " + ENDING)
    assert row["scope_evidence"][0]["value"] == "2027"
    assert row["sentence_char_range"] == [len(heading), len(heading + sentence)]


def test_semantic_fallback_does_not_approve_a_partial_sentence_or_cut_a_fence():
    def rescued(body):
        precomputed = {
            url("walk"): {
                "content_sha256": sha256(body.encode()).hexdigest(),
                "alignment": {"reason": "decision_semantic_alignment", "eligible": True,
                              "support_level": "moderate", "score": 1.0, "level": "medium"},
            }
        }
        page = {"url": url("walk"), "markdown": body, "title": "안내", "devdocs": {}}
        return devdocs.DevDocs(None, registry=[]).select_sections(
            [page], TOPIC, max_chars_per_section=500, precomputed_alignments=precomputed
        )["sections"]

    long = "별도 고시 " * 180 + ENDING
    (row,) = rescued(long)
    assert not row["quote_eligible"] and row["sentence_char_range"] == [0, len(long)]
    (row,) = rescued(("별도 안내입니다. " * 100) + ENDING)
    assert row["text"].rstrip().endswith(".") and "quote_omission_reason" not in row
    assert not rescued("~~~\n" + long + "\n~~~")


def test_expiring_during_a_long_sentence_does_not_start_a_second_term_scan(monkeypatch):
    from types import SimpleNamespace

    text = TOPIC + "는 " + FILL * 90 + ENDING
    page = {"url": url("walk"), "markdown": text, "title": "안내", "devdocs": {}}
    scans = []
    locate = doc_sections._term_position

    def locate_once(body, *args, **kwargs):
        scans.append(len(body))
        return locate(body, *args, **kwargs)

    monkeypatch.setattr(doc_selection, "time", SimpleNamespace(monotonic=lambda: int(bool(scans))))
    monkeypatch.setattr(doc_passages, "_term_position", locate_once)
    result = devdocs.DevDocs(None, registry=[]).select_sections(
        [page], TOPIC, max_chars_per_section=500, deadline=1
    )
    assert scans == [len(text)]
    assert result["warnings"] == ["total_timeout"] and not result["sections"]


async def test_clipped_start_reopens_even_when_there_is_no_forward_cursor(make, monkeypatch):
    from local_crawler import universal_research

    prefix = "# 현장 기록\n\n"
    body = prefix + PREFIX + TOPIC + FILL * 35 + ENDING
    service = make([("walk", TOPIC, body)])
    args = dict(urls=[url("walk")], max_chars_per_section=500, ttl_hours=0)
    result = await service.research_web(TOPIC, **args)
    (row,) = result["sections"]
    assert not row["continue"] and row["text"].endswith(ENDING)
    info = result["intent_diagnostics"]["caller_handoff"]
    assert info["next_if_needed"] == "read_archive"
    assert f"offset={len(prefix)}" in info["action_hint"]
    bounded = universal_research._bounded

    def replace_before_delivery(result):
        result = bounded(result)
        stored = service.archive.get_stored(url("walk"), 10**12)
        stored["markdown"] = "다른 판본입니다."
        service.archive.save(stored)
        return result

    monkeypatch.setattr(universal_research, "_bounded", replace_before_delivery)
    stale = await service.research_web(TOPIC, **args)
    (row,) = stale["sections"]
    assert "archive_link_unavailable" in stale["warnings"] and not row["archive_saved"]
    assert "read_archive_hint" not in row and not row["quote_eligible"]
    assert "read_archive" not in str(stale["intent_diagnostics"]["caller_handoff"])


@pytest.mark.parametrize(
    "body,terms,wanted",
    [
        ("외출 " * 230 + "−12,345.67" + " " + "입구 " * 163 + ".", {"12,345.67"}, "−12,345.67"),
        (TOPIC + " " + "가" * 490 + "−12,345.67%에 해당하지 않습니다.", {"산책로"}, TOPIC),
        (normalize("NFD", "가" * 700 + TOPIC + " " + "기온 " * 30 + " 변화하지 않음."), {"해안"}, TOPIC),
    ],
    ids=["sign-at-start", "decimal-at-end", "decomposed-hangul"],
)
def test_a_cut_in_unspaced_text_keeps_signed_numbers_and_hangul_syllables(body, terms, wanted):
    (section,) = doc_sections.index_sections(body)[0]
    left, right = doc_passages._excerpt(body, section, terms, 500)
    visible = normalize("NFC", body[left:right])
    assert wanted in visible and 0 < right - left <= 500
    assert "−" not in visible or "−12,345.67" in visible
    assert not any("\u1100" <= char <= "\u11ff" for char in visible)


async def test_utf8_budget_cannot_separate_a_partial_claim_from_its_hold_and_source(make):
    from pydantic_core import to_json

    sentence = TOPIC + "는 " + FILL * 1850 + ENDING
    body = "\n\n".join(f"# 현장 {index}\n\n{sentence}" for index in range(3))
    service = make([("walk", TOPIC, body)])
    result = await service.research_web(TOPIC, urls=[url("walk")], max_chars_per_section=9000)
    assert "response_byte_limit" in result["warnings"]
    assert max(len(to_json(result)), devdocs._size(result)) <= 48 * 1024
    assert 0 < len(result["sections"]) < 3
    info = result["intent_diagnostics"]["caller_handoff"]
    assert info["evidence_counts"]["weak_sections"] == len(result["sections"])
    for row in result["sections"]:
        assert row["quote_omission_reason"] == "incomplete_sentence" and not row["quote_eligible"]
        assert row["text"] == body[slice(*row["char_range"])]
        left, right = row["sentence_char_range"]
        assert body[left:right] == sentence
        pin = row["read_archive_hint"]
        assert pin["expected_content_sha256"] == sha256(body.encode()).hexdigest()
        offset = left
        while offset < right:
            read = service.read_archive(**dict(pin, offset=offset, max_chars=max(100, right - offset)))
            fragment = read["markdown"]
            assert fragment and body[offset:].startswith(fragment)
            offset += len(fragment)
            if offset < right:
                assert read["next_offset"] == offset
