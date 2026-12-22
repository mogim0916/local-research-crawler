"""Wave 3 regressions for outer-table hidden HTML masking and truncated negative_block."""
from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from local_crawler import decision_rerank as dr
from local_crawler.config import Settings
from local_crawler.network import FetchResult
from local_crawler.query_intent import (
    automatic_table_preview,
    build_query_plan,
    evaluate_document_alignment,
)
from local_crawler.service import CrawlerService
from local_crawler.universal_research import _apply_document_decision

BASE_URL = "https://wave3.example.test"

OUTER_HIDDEN_VECTORS = (
    ("p_hidden", '<p hidden>OUTER_SECRET_P_HIDDEN</p>', "OUTER_SECRET_P_HIDDEN"),
    ("div_display_none", '<div style="display:none">OUTER_SECRET_DISPLAY_NONE</div>', "OUTER_SECRET_DISPLAY_NONE"),
    ("p_aria_hidden", '<p aria-hidden="true">OUTER_SECRET_ARIA_HIDDEN</p>', "OUTER_SECRET_ARIA_HIDDEN"),
    ("template_p", "<template><p>OUTER_SECRET_TEMPLATE</p></template>", "OUTER_SECRET_TEMPLATE"),
)


class _StaticFetcher:
    def __init__(self, routes: dict[str, tuple[bytes, str]]) -> None:
        self.routes = routes

    async def fetch(self, url: str, **_kwargs: Any) -> FetchResult:
        raw, content_type = self.routes[url]
        return FetchResult(url, raw, content_type, 200, {}, len(raw), len(raw))

    async def aclose(self) -> None:
        pass


def _make_recorder(
    *,
    doc_choice: str = "same_sense_relevant",
    doc_score: float = 2.6,
    doc_conf: float = 0.92,
    score_conf: float = 0.90,
    req_dir: str = "neutral_check_or_info",
    stance: str = "inconclusive",
    sec_prob: float = 0.85,
):
    requests: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "api.openai.com"
        body = json.loads(request.content.decode("utf-8"))
        data = body["input"][1]["content"][1]["data"]
        questions = body["questions"]
        stage = (
            "stage1"
            if any(q["name"].startswith("cand_") for q in questions)
            else "stage2"
            if any(q["name"].startswith("doc_") for q in questions)
            else "stage3"
        )
        requests.append({"stage": stage, "data": data, "questions": questions})
        answers = []
        for q in questions:
            if q["type"] == "score":
                answers.append({"type": "score", "name": q["name"], "score": doc_score, "confidence": score_conf})
            elif q["type"] == "choice":
                if q["name"] == "req_dir":
                    choice, conf = req_dir, 0.90
                elif q["name"].startswith("doc_stance_"):
                    choice, conf = stance, 0.80
                else:
                    choice, conf = doc_choice, doc_conf
                answers.append({"type": "choice", "name": q["name"], "choice": choice, "confidence": conf})
            else:
                answers.append({"type": "predicate", "name": q["name"], "probability": sec_prob})
        return httpx.Response(200, json={"answers": answers, "usage": {"input_tokens": 100}})

    return requests, handler


async def _run_research(tmp_path, url: str, md: str, query: str, handler, *, max_chars: int = 3500):
    raw = md.encode("utf-8")
    settings = Settings(
        db_path=tmp_path / "test.db",
        document_root=tmp_path / "inbox",
        app_mcp="off",
        browser=False,
        decisions_api="on",
        openai_api_key="sk-synthetic-mock-only",
        openai_web_search="off",
        keep_originals="documents",
    )
    svc = CrawlerService(
        settings,
        fetcher=_StaticFetcher({url: (raw, "text/markdown; charset=utf-8")}),
        allow_local_files=False,
        decision_transport=handler,
    )

    async def no_discovery(*_a: Any, **_k: Any) -> Any:
        raise AssertionError("Discovery disabled")

    svc.discovery.search = no_discovery
    try:
        return await svc.research_web(query, urls=[url], max_sections=6, max_chars_per_section=max_chars)
    finally:
        await svc.aclose()


def _assert_same_length_mask(original: str, masked: str) -> None:
    assert len(masked) == len(original)
    for old, new in zip(original, masked):
        if new != old:
            assert new == " "
            assert old not in "\r\n"


@pytest.mark.parametrize("vec_id,html_block,secret", OUTER_HIDDEN_VECTORS)
def test_automatic_table_preview_masks_outer_hidden_html_blocks(vec_id, html_block, secret):
    md = (
        "# 겨울 축제 안내\n\n"
        "공개 안내 문장: 동쪽 방문자는 259명입니다.\n\n"
        f"{html_block}\n\n"
        "<table><thead><tr><th>지역</th><th>방문자</th></tr></thead>"
        "<tbody><tr><td>동쪽</td><td>259</td></tr></tbody></table>\n\n"
        "후속 공개 문장입니다.\n"
    )
    masked = automatic_table_preview(md)
    _assert_same_length_mask(md, masked)
    assert secret not in masked
    assert "공개 안내 문장: 동쪽 방문자는 259명입니다." in masked
    assert "후속 공개 문장입니다." in masked
    assert "<td>259</td>" in masked


@pytest.mark.parametrize("vec_id,html_block,secret", OUTER_HIDDEN_VECTORS)
async def test_outer_hidden_html_does_not_leak_into_stage2_or_stage3_payload(
    tmp_path, vec_id, html_block, secret
):
    md = (
        "# 겨울 축제 안내\n\n"
        "동쪽 방문자는 259명입니다.\n\n"
        f"{html_block}\n\n"
        "<table><thead><tr><th>지역</th><th>방문자</th></tr></thead>"
        "<tbody><tr><td>동쪽</td><td>259</td></tr></tbody></table>\n\n"
        "이웃 공개 단락입니다.\n"
    )
    requests, handler = _make_recorder()
    res = await _run_research(
        tmp_path,
        f"{BASE_URL}/{vec_id}",
        md,
        "겨울 축제 동쪽 방문자 259명 확인",
        handler,
    )
    stage_payloads = [r["data"] for r in requests if r["stage"] in {"stage2", "stage3"}]
    assert any(r["stage"] == "stage2" for r in requests)
    assert secret not in json.dumps(stage_payloads, ensure_ascii=False)
    assert any("259" in s["text"] for s in res["sections"])


def test_outer_hidden_html_edge_cases_and_code_literal_controls():
    # Nested hidden blocks, multiline, CRLF, uppercase, attributes with '>' inside quotes, void tags.
    md = (
        "# 안내\r\n\r\n"
        "앞 공개 문장.\r\n\r\n"
        '<DIV style="display: none" title="a > b"><div>내부 숨김</div>OUTER_NESTED</DIV>\r\n\r\n'
        '<P HIDDEN title="</p>">OUTER_ATTR_CLOSE</P>\r\n\r\n'
        "<template><template><p>OUTER_NESTED_TMPL</p></template>OUTER_TMPL_TAIL</template>\r\n\r\n"
        '<p aria-hidden=true>OUTER_UNQUOTED_ARIA</p>\r\n\r\n'
        "<p inert>OUTER_INERT</p>\r\n\r\n"
        "<noscript><p>OUTER_NOSCRIPT</p></noscript>\r\n\r\n"
        '<img hidden src="x.png">뒤 공개 문장.\r\n\r\n'
        '<br aria-hidden="true">줄바꿈 뒤 공개.\r\n'
    )
    masked = automatic_table_preview(md)
    _assert_same_length_mask(md, masked)
    for token in (
        "OUTER_NESTED",
        "내부 숨김",
        "OUTER_ATTR_CLOSE",
        "OUTER_NESTED_TMPL",
        "OUTER_TMPL_TAIL",
        "OUTER_UNQUOTED_ARIA",
        "OUTER_INERT",
        "OUTER_NOSCRIPT",
    ):
        assert token not in masked
    for visible in ("앞 공개 문장.", "뒤 공개 문장.", "줄바꿈 뒤 공개."):
        assert visible in masked

    # Code literal examples MUST remain intact.
    code_md = (
        "# HTML 예시\n\n"
        "인라인 예시: `<p hidden>KEEP_INLINE_EXAMPLE</p>` 그대로 유지.\n\n"
        "```html\n"
        '<div style="display:none">KEEP_FENCED_EXAMPLE</div>\n'
        "<template><p>KEEP_FENCED_TEMPLATE</p></template>\n"
        "```\n\n"
        "    <p aria-hidden=\"true\">KEEP_INDENTED_EXAMPLE</p>\n\n"
        "<pre><p hidden>KEEP_PRE_EXAMPLE</p></pre>\n\n"
        "<code><p hidden>KEEP_CODE_EXAMPLE</p></code>\n\n"
        '<p style="display:block">KEEP_VISIBLE_STYLE</p>\n'
        '<p aria-hidden="false">KEEP_ARIA_FALSE</p>\n'
    )
    assert automatic_table_preview(code_md) == code_md

    # Hidden <pre> or <code> itself MUST still be masked.
    hidden_code = '<pre hidden>SECRET_HIDDEN_PRE</pre>\n<code style="display:none">SECRET_HIDDEN_CODE</code>\n'
    masked_hc = automatic_table_preview(hidden_code)
    _assert_same_length_mask(hidden_code, masked_hc)
    assert "SECRET_HIDDEN_PRE" not in masked_hc
    assert "SECRET_HIDDEN_CODE" not in masked_hc

    # Unclosed outer hidden tag fails closed to end of string.
    unclosed = "앞 공개.\n<div style=\"display:none\">SECRET_UNCLOSED\n뒤까지 숨김."
    masked_unclosed = automatic_table_preview(unclosed)
    _assert_same_length_mask(unclosed, masked_unclosed)
    assert "앞 공개." in masked_unclosed
    assert "SECRET_UNCLOSED" not in masked_unclosed
    assert "뒤까지 숨김." not in masked_unclosed

    # Stage 2/3 preview helper marks outer-hidden-masked markdown as truncated.
    plan = build_query_plan("공개 안내")
    with_hidden = "# 공개 안내\n\n<p hidden>SECRET_TRUNC</p>\n\n공개 안내 본문입니다."
    p_doc, truncated = dr._build_page_preview_with_status(
        {"url": f"{BASE_URL}/trunc", "title": "공개 안내", "markdown": with_hidden, "content_kind": "body"},
        plan,
    )
    assert truncated is True
    assert "SECRET_TRUNC" not in p_doc["preview"]
    assert "공개 안내 본문입니다." in p_doc["preview"]


@pytest.mark.parametrize("neg_choice", ["unrelated", "off_sense_homonym", "topical_denial_or_non_coverage"])
@pytest.mark.parametrize("preview_complete", [False, True])
def test_negative_block_respects_preview_complete(neg_choice, preview_complete):
    query = "겨울 축제 동쪽 방문자가 259명이라는 근거를 인용해 줘."
    plan = build_query_plan(query)
    page = {"url": f"{BASE_URL}/case17", "markdown": "# 겨울 축제\n\n동쪽 방문자 259명 안내입니다."}
    base = evaluate_document_alignment(page, plan)
    assert base["eligible"] is True

    dec = {
        "choice": neg_choice,
        "choice_confidence": 0.92,
        "score": 0.3,
        "score_confidence": 0.90,
        "p_negative": 0.92,
        "request_direction": "support_claim",
        "request_direction_confidence": 0.90,
        "claim_stance": "inconclusive",
        "claim_stance_confidence": 0.75,
        "preview_complete": preview_complete,
    }
    res = _apply_document_decision(dict(base), dec, page, plan)
    if preview_complete or neg_choice == "topical_denial_or_non_coverage":
        assert res["eligible"] is False
        assert res["level"] == "mismatch"
        assert res["reason"].startswith("decision_")
    else:
        assert res["eligible"] is True
        assert res["level"] == "weak"
        assert res["support_level"] == "weak_unverified"
        assert res["decision_contradiction_unresolved"] is True
        assert not res["reason"].startswith("decision_")


@pytest.mark.parametrize("neg_choice", ["unrelated", "off_sense_homonym"])
async def test_truncated_long_doc_negative_block_does_not_hard_reject_end_to_end(tmp_path, neg_choice):
    query = "겨울 축제 동쪽 방문자가 259명이라는 근거를 인용해 줘."
    intro = "# 겨울 축제 안내\n\n" + ("주차장과 셔틀버스 일반 운영 안내 문장입니다. " * 120)
    tail = "\n\n## 방문자 집계\n\n겨울 축제 동쪽 방문자는 259명입니다.\n"
    md = intro + tail
    requests, handler = _make_recorder(
        doc_choice=neg_choice,
        doc_score=0.3,
        doc_conf=0.93,
        req_dir="support_claim",
        stance="inconclusive",
    )
    res = await _run_research(tmp_path, f"{BASE_URL}/long-{neg_choice}", md, query, handler)
    s2_req = next(r for r in requests if r["stage"] == "stage2")
    assert s2_req["data"]["documents"][0]["preview_truncated"] is True
    page_align = res["pages"][0]["intent_alignment"]
    assert page_align["decision_alignment"]["preview_complete"] is False
    assert page_align["eligible"] is True
    assert page_align["level"] == "weak"
    assert page_align["decision_contradiction_unresolved"] is True
    assert not page_align["reason"].startswith("decision_")
    assert not any(r["reason"] in {"decision_unrelated", "decision_off_sense"} for r in res["rejected_pages"])
