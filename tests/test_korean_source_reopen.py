"""Reopen Korean HTML evidence from a synthetic archive after a service restart."""

from contextlib import aclosing
from datetime import datetime
from hashlib import sha256

import pytest

from local_crawler.config import Settings
from local_crawler._korean_institution import record_title_mismatch
from local_crawler.network import FetchResult
from local_crawler.service import CrawlerService
from test_korean_public_detail import WORK_QUERY, document
from test_korean_table_lookup import INTRO, QUERY, TABLE, URL, digest
from test_research_intent import Fetcher


def offline(tmp_path, fetcher):
    settings = Settings(db_path=tmp_path / "test.db", document_root=tmp_path / "inbox",
                        decisions_api="off", ddgs_search="off", keep_originals="off")
    return aclosing(CrawlerService(settings, fetcher=fetcher, allow_local_files=False))


def capture(raw):
    return FetchResult(URL, raw, "text/html;charset=UTF-8", 200, {}, len(raw), len(raw))


def check_cell(service, result, raw, value, column, row):
    cell, = [s for s in result["sections"] if s.get("table_evidence")]
    assert cell["table_structure"] == "source_cell"
    assert cell["raw_sha256"] == sha256(raw).hexdigest()
    hint = cell["read_archive_hint"]
    body = service.read_archive(URL, expected_content_sha256=hint["expected_content_sha256"])["markdown"]
    assert hint["expected_content_sha256"] == cell["content_sha256"] == digest(body)
    start, end = cell["char_range"]
    assert body[start:end] == cell["text"] == f"<td>{value}</td>"
    assert service.read_archive(**hint)["markdown"][:end - start] == cell["text"]
    resume = cell["continue"]
    assert resume["offset"] == end and resume["expected_content_sha256"] == digest(body)
    assert service.read_archive(URL, end, expected_content_sha256=digest(body))["markdown"] == body[end:]
    evidence = cell["table_evidence"]
    assert evidence["cell_text_sha256"] == digest(cell["text"])
    assert evidence["row_text_sha256"] == digest(body[slice(*evidence["row_char_range"])])
    assert cell["section_char_range"] == evidence["table_char_range"]
    labels = {}
    for item in evidence["context"]:
        a, b = item["char_range"]
        fragment = service.read_archive(URL, a, expected_content_sha256=digest(body))["markdown"][:b - a]
        assert fragment == item["text"] and digest(fragment) == item["text_sha256"]
        labels[item["kind"]] = fragment
    assert column in labels["header_cell"] and row in labels["row_label_cell"]
    return hint


async def test_table_reopens_per_question_and_rejects_a_replaced_body(tmp_path):
    raw = f"<html><head><title>특산물 통계</title></head><body>{INTRO}{TABLE}</body></html>".encode()
    fetcher = Fetcher({URL: capture(raw)})
    async with offline(tmp_path, fetcher) as service:
        first = await service.research_web(QUERY, urls=[URL], save_to_archive=True)
        south = await service.research_web(QUERY.replace("북부", "남부"), urls=[URL])
        check_cell(service, south, raw, "5.03", "남부", "숙성기간(일)")

    async with offline(tmp_path, fetcher) as service:
        hint = check_cell(service, first, raw, "7.20", "북부", "숙성기간(일)")
        other = await service.research_web(QUERY.replace("숙성", "포장"), urls=[URL])
        check_cell(service, other, raw, "3.5", "북부", "포장기간(일)")
        missing = await service.research_web(QUERY.replace("북부", "동부"), urls=[URL])
        assert not any(s.get("table_evidence") or "<td" in s["text"] for s in missing["sections"])
        assert not missing["unverified_excerpts"]
        assert len(fetcher.calls) == 1

        revised = raw.replace(b"7.20", b"8.15")
        fetcher.routes[URL] = capture(revised)
        new = await service.research_web(QUERY, urls=[URL], ttl_hours=0)
        check_cell(service, new, revised, "8.15", "북부", "숙성기간(일)")
        with pytest.raises(ValueError, match="content_sha256"):
            service.read_archive(**hint)


@pytest.mark.parametrize("legacy", [False, True])
async def test_cached_record_keeps_its_title_when_the_question_changes(tmp_path, legacy):
    raw = document().decode().replace("해담전시관", "해담미술관").replace("구름결", "구름결 2").encode()
    fetcher = Fetcher({URL: capture(raw)})
    async with offline(tmp_path, fetcher) as service:
        original = await service.research_web(WORK_QUERY.replace("구름결", "구름결 2"), urls=[URL])
        section, = original["sections"]
        if legacy:
            # Before record_title, the same visibility revision stored only the prose.
            page = service.archive.get_stored(URL, 10**12)
            assert page.pop("source_unit")["record_title"] == "구름결 2"
            service.archive.save_capture(page, fetched_at=datetime.fromisoformat(page["fetched_at"]).timestamp())
    async with offline(tmp_path, fetcher) as service:
        for title in ("구름결", "‘구름결’", "「구름결」"):
            result = await service.research_web(WORK_QUERY.replace("구름결", title), urls=[URL])
            assert result["pages"][0]["intent_alignment"]["reason"] == "record_title_mismatch"
            assert not result["sections"] and not result["unverified_excerpts"]
            assert result["pages"][0]["status"] == "cached"
        assert len(fetcher.calls) == 1
        assert service.read_archive(**section["read_archive_hint"])["markdown"].startswith(section["text"])


@pytest.mark.parametrize("text", [
    "### 이아름 | 구름결 2 | 2007\n\n작품을 따로 소개합니다.",
    "### 이다른 | 구름결 2 | 2007\n\n〈구름결 2〉는 설치 작품입니다.",
    "### 이아름 | 구름결 | 2007\n\n〈구름결〉에는 〈구름결 2〉가 언급됩니다.",
    "### 이아름 | 구름결 2 | 전시\n\n〈구름결 2〉는 설치 작품입니다.",
])
def test_an_ambiguous_legacy_heading_cannot_establish_a_conflict(text):
    assert not record_title_mismatch(WORK_QUERY, {"engine": "markdownify:generic-authored-body", "markdown": text})


async def test_current_unlabelled_record_does_not_force_repeated_fetches(tmp_path):
    raw = document().decode().replace("<dt>제목</dt>", "<dt>항목</dt>").encode()
    fetcher = Fetcher({URL: capture(raw)})
    async with offline(tmp_path, fetcher) as service:
        for state in ("read", "cached"):
            result = await service.research_web("이아름 구름결 유리 조각", urls=[URL])
            assert result["pages"][0]["status"] == state
    assert len(fetcher.calls) == 1
