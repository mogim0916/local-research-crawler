"""Static HTML visibility at the research and Decisions projection boundaries."""

from hashlib import sha256
import json

import httpx
import pytest

from local_crawler.config import Settings
from local_crawler.network import FetchResult
from local_crawler.response_projection import _size
from local_crawler.service import CrawlerService


URL = "https://tables.example/schedule.md"
PUBLIC = "Public morning screening"
HIDDEN = "Concealed internal rehearsal"
CSS = "<style>.concealed { display: none }</style>"
INTRO = "# Movie schedule\n\nThe movie schedule guide describes the public screening dates.\n\n"
SAFE_ROW = f"<tr><td>Movie schedule</td><td>{PUBLIC}</td></tr>"


def sha(value):
    return sha256(value.encode() if isinstance(value, str) else value).hexdigest()


class MarkdownFetcher:
    def __init__(self, markdown):
        self.raw = markdown.encode("utf-8")

    async def fetch(self, url, **kwargs):
        assert url == URL
        return FetchResult(url, self.raw, "text/markdown; charset=utf-8", 200, {}, len(self.raw), len(self.raw))

    async def aclose(self):
        pass


def decisions(requests):
    def respond(request):
        body = json.loads(request.content)
        data = body["input"][1]["content"][1]["data"]
        requests.append(data)
        answers = []
        for question in body["questions"]:
            name = question["name"]
            if name.startswith("doc_choice"):
                answers.append({"type": "choice", "name": name, "choice": "same_sense_relevant", "confidence": 0.92})
            elif name.startswith("doc_score"):
                answers.append({"type": "score", "name": name, "score": 2.8, "confidence": 0.92})
            else:
                answers.append({"type": "predicate", "name": name, "probability": 0.92})
        return httpx.Response(200, json={"answers": answers})
    return respond


async def research(tmp_path, html, *, enable_decisions=True, **args):
    markdown = INTRO + html + "\n"
    fetcher = MarkdownFetcher(markdown)
    received = []
    settings = Settings(db_path=tmp_path / "test.db", document_root=tmp_path / "empty", app_mcp="off",
                        browser=False, decisions_api="on" if enable_decisions else "off",
                        openai_api_key="sk-fixture-not-a-secret",
                        openai_web_search="off", keep_originals="documents")
    service = CrawlerService(settings, fetcher=fetcher, allow_local_files=False, decision_transport=decisions(received))

    async def no_discovery(*args, **kwargs):
        raise AssertionError("No discovery in captured-source tests")

    service.discovery.search = no_discovery
    try:
        result = await service.research_web(urls=[URL], max_chars_per_section=500, **args)
        stored = service.archive.get_stored(URL, 10**12)
        assert stored["markdown"] == markdown
        assert stored["devdocs"]["content_sha256"] == sha(markdown)
        assert stored["devdocs"]["raw_sha256"] == sha(fetcher.raw)
        assert service.originals.read(stored["original"]) == fetcher.raw
        for section in (*result["sections"], *result.get("unverified_excerpts", [])):
            start, end = section["char_range"]
            assert markdown[start:end] == section["text"]
            assert section["content_sha256"] == sha(markdown)
            assert section["raw_sha256"] == sha(fetcher.raw)
            if evidence := section.get("table_evidence"):
                assert evidence["row_text_sha256"] == sha(section["text"])
                for item in evidence["context"]:
                    a, b = item["char_range"]
                    assert item["text_sha256"] == sha(markdown[a:b])
                    assert HIDDEN not in markdown[a:b]
        assert _size(result) <= 48 * 1024
        # A required term can legitimately appear in the user query and rubric.
        source_payloads = [
            payload.get("documents") or payload.get("passages", []) for payload in received
        ]
        return result, source_payloads
    finally:
        await service.aclose()


@pytest.mark.parametrize(("prefix", "hidden_row", "suffix"), [
    (CSS, f'<tr><td class="concealed">{HIDDEN}</td></tr>', ""),
    ("<style>#concealed { visibility: hidden }</style>", f'<tr><td id="concealed">{HIDDEN}</td></tr>', ""),
    ("<style>.closed tr { display: none }</style>", f'<tr><td>{HIDDEN}</td></tr>', ""),
    (CSS, f'<tr><td aria-hidden="true">{HIDDEN}</td></tr>', ""),
    ("", f'<tr><td style="display:none">{HIDDEN}</td></tr>', ""),
    (CSS, f'<tr><td><span class="concealed">{HIDDEN}</span></td></tr>', ""),
    (CSS, f'<tr class="concealed"><td>{HIDDEN}</td></tr>', ""),
    (CSS + '\n\n<div class="concealed">', f'<tr><td>{HIDDEN}</td></tr>', "</div>"),
    (CSS, f'<tr><td>Public outer cell<table><tr><td class="concealed">{HIDDEN}</td></tr></table></td></tr>', ""),
])
async def test_hidden_literal_and_document_preview_are_withheld(tmp_path, prefix, hidden_row, suffix):
    table_open = '<table class="closed">' if ".closed" in prefix else "<table>"
    result, payloads = await research(tmp_path, prefix + "\n\n" + table_open + hidden_row + "</table>" + suffix,
                                     query="Movie schedule", must_include=[HIDDEN])
    assert result["status"] == "no_relevant_sections"
    assert not result["sections"] and not result.get("unverified_excerpts")
    assert HIDDEN not in json.dumps(payloads)


@pytest.mark.parametrize("prefix", [
    CSS,
    "~~~~html\n" + CSS + "\n~~~~",
    "$$\n" + CSS + "\n$$",
    "<!-- local-crawler: public HTML details; collapsed_by_default -->",
    "<details><summary>Published schedule</summary>",
])
async def test_visible_cells_and_public_collapsed_table_reach_both_decision_stages(tmp_path, prefix):
    row = SAFE_ROW.replace("<td>", '<td class="concealed">' if prefix.startswith(("~~~~", "$$")) else "<td>")
    hidden_row = f'<tr><td>Movie schedule</td><td class="concealed">{HIDDEN}</td></tr>' if prefix == CSS else ""
    result, payloads = await research(
        tmp_path, prefix + "\n\n<table>" + row + hidden_row + "</table>\n\n"
        + ("</details>" if prefix.startswith("<details>") else ""),
        query="Movie schedule", must_include=[PUBLIC],
    )
    assert any(section["text"] == row and section.get("table_evidence") for section in result["sections"])
    assert len(payloads) == 2
    assert all(PUBLIC in json.dumps(payload) and HIDDEN not in json.dumps(payload) for payload in payloads)


@pytest.mark.parametrize("structure", [
    f'<thead><tr><th class="concealed">{HIDDEN}</th></tr></thead><tbody>{SAFE_ROW}</tbody>',
    f'<caption class="concealed">{HIDDEN}</caption>' + SAFE_ROW,
    f'<tr><td>Movie schedule and {PUBLIC}</td><td class="concealed">{HIDDEN}</td></tr>',
    f'<tr><td>Movie schedule and {PUBLIC}<div class="concealed">{HIDDEN}</div></td></tr>',
])
async def test_hidden_context_and_mixed_raw_rows_never_reach_automatic_outputs(tmp_path, structure):
    result, payloads = await research(tmp_path, f"{CSS}\n\n<table>{structure}</table>", query="Movie schedule")
    assert HIDDEN not in json.dumps([result["sections"], result.get("unverified_excerpts"), payloads])
    if structure.startswith("<caption"):
        assert any(section["text"] == SAFE_ROW for section in result["sections"])
    elif structure.startswith(("<thead", "<tr>")):
        assert not any(section.get("table_evidence") for section in result["sections"])


@pytest.mark.parametrize("opener", ["> ", "Example with "])
async def test_unbound_hidden_table_never_reaches_a_preview(tmp_path, opener):
    snippet = f'{opener}<table><tr><td class="concealed">{HIDDEN}</td></tr></table>'
    result, payloads = await research(tmp_path, f"{CSS}\n\n{snippet}", query="Movie schedule")
    assert result["sections"]
    assert HIDDEN not in json.dumps([result["sections"], result.get("unverified_excerpts"), payloads])


async def test_visible_cell_in_mixed_row_still_satisfies_literal(tmp_path):
    row = f'<tr><td>Movie schedule and {PUBLIC}</td><td class="concealed">{HIDDEN}</td></tr>'
    result, payloads = await research(
        tmp_path, f"{CSS}\n\n<table>{row}</table>", query="Movie schedule", must_include=[PUBLIC],
    )
    assert result["status"] == "partial"
    assert "table_row_context_unavailable" in result["warnings"]
    assert result["continue"]["reason"] == "table_row_context_unavailable"
    assert result["continue"]["reader"] == "read_archive"
    assert not result["pages"][0]["intent_alignment"]["missing_must_include"]
    assert not any(section.get("table_evidence") for section in result["sections"])
    assert HIDDEN not in json.dumps([result["sections"], result.get("unverified_excerpts"), payloads])


async def test_unverified_reader_does_not_echo_hidden_table(tmp_path):
    result, payloads = await research(
        tmp_path, f'{CSS}\n\n<table><tr><td class="concealed">{HIDDEN}</td></tr></table>',
        query="Movie lunar ocean acoustic telescope", enable_decisions=False,
    )
    excerpts = result.get("unverified_excerpts")
    assert excerpts and "movie schedule guide" in excerpts[0]["text"]
    assert HIDDEN not in json.dumps([result["sections"], excerpts, payloads])
