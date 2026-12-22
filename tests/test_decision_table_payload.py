"""Offline regression tests for table-context fidelity in Decisions payloads."""
from __future__ import annotations

from hashlib import sha256
import json
from typing import Any

import httpx
import pytest

from local_crawler import decision_rerank as dr
from local_crawler._section_notes import table_note
from local_crawler._table_source import source_tables
from local_crawler.config import Settings
from local_crawler.devdocs import DevDocs
from local_crawler.network import FetchResult
from local_crawler.query_intent import (
    _PROTECTED_TEX,
    _literal_parser,
    build_query_plan,
)
from local_crawler.service import CrawlerService
from scripts import _decision_inputs as inputs

BASE_URL = "https://tables.example.test"


def _sha(value: str | bytes) -> str:
    return sha256(value.encode("utf-8") if isinstance(value, str) else value).hexdigest()


def _make_html_table_md(
    title: str,
    caption: str,
    headers: list[str],
    rows: list[list[str]],
    *,
    intro: str = "",
    unit_line: str = "",
    tfoot: str = "",
    note: str = "",
    row_th: bool = False,
) -> str:
    th_html = "".join(f'<th scope="col">{h}</th>' for h in headers)
    body_html = []
    for row in rows:
        cells = [
            f'<th scope="row">{val}</th>' if row_th and idx == 0 else f"<td>{val}</td>"
            for idx, val in enumerate(row)
        ]
        body_html.append(f"<tr>{''.join(cells)}</tr>")
    cap_html = f"<caption>{caption}</caption>" if caption else ""
    tfoot_html = f'<tfoot><tr><td colspan="{len(headers)}">{tfoot}</td></tr></tfoot>' if tfoot else ""
    table = f"<table>{cap_html}<thead><tr>{th_html}</tr></thead><tbody>{''.join(body_html)}</tbody>{tfoot_html}</table>"
    parts = [f"# {title}", intro, unit_line, table, note]
    return "\n\n".join(p for p in parts if p) + "\n"


def _make_pipe_table_md(
    title: str,
    caption: str | None,
    headers: list[str],
    rows: list[list[str]],
    *,
    unit_line: str = "",
    note: str = "",
) -> str:
    def line(vals: list[str]) -> str:
        return "| " + " | ".join(vals) + " |"

    sep = "|---" * len(headers) + "|"
    lines = []
    if caption:
        lines.append(line([caption, *[""] * (len(headers) - 1)]))
        lines.append(sep)
    lines.append(line(headers))
    lines.append(sep)
    lines.extend(line(r) for r in rows)
    parts = [f"# {title}", unit_line, "\n".join(lines), note]
    return "\n\n".join(p for p in parts if p) + "\n"


class _StaticFetcher:
    def __init__(self, routes: dict[str, tuple[bytes, str]]) -> None:
        self.routes = routes

    async def fetch(self, url: str, **_kwargs: Any) -> FetchResult:
        raw, content_type = self.routes[url]
        return FetchResult(url, raw, content_type, 200, {}, len(raw), len(raw))

    async def aclose(self) -> None:
        pass


class _Recorder:
    def __init__(self, sec_prob: float = 0.85) -> None:
        self.requests: list[dict[str, Any]] = []
        self.sec_prob = sec_prob

    def handler(self, request: httpx.Request) -> httpx.Response:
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
        self.requests.append({"stage": stage, "data": data, "questions": questions})
        answers = []
        for q in questions:
            if q["type"] == "score":
                answers.append({"type": "score", "name": q["name"], "score": 2.7, "confidence": 0.92})
            elif q["type"] == "choice":
                choice = (
                    "support_claim"
                    if q["name"] == "req_dir"
                    else "supports"
                    if q["name"].startswith("doc_stance_")
                    else "same_sense_relevant"
                )
                answers.append({"type": "choice", "name": q["name"], "choice": choice, "confidence": 0.92})
            else:
                answers.append({"type": "predicate", "name": q["name"], "probability": self.sec_prob})
        return httpx.Response(200, json={"answers": answers, "usage": {"input_tokens": 120}})


def _assert_exact_coords(markdown: str, raw_bytes: bytes, result: dict[str, Any]) -> None:
    md_sha = _sha(markdown)
    raw_sha = _sha(raw_bytes)
    for sec in (*result.get("sections", []), *result.get("unverified_excerpts", [])):
        a, b = sec["char_range"]
        assert 0 <= a <= b <= len(markdown)
        assert markdown[a:b] == sec["text"]
        assert sec["content_sha256"] == md_sha
        assert sec["raw_sha256"] == raw_sha
        if ev := sec.get("table_evidence"):
            ta, tb = ev["table_char_range"]
            ra, rb = ev.get("row_char_range", [a, b])
            assert 0 <= ta <= ra <= a <= b <= rb <= tb <= len(markdown)
            assert _sha(markdown[ra:rb]) == ev["row_text_sha256"]
            if "cell_text_sha256" in ev:
                assert _sha(markdown[a:b]) == ev["cell_text_sha256"]
            for item in ev["context"]:
                ca, cb = item["char_range"]
                assert 0 <= ca < cb <= len(markdown)
                assert _sha(markdown[ca:cb]) == item["text_sha256"]
                if "text" in item:
                    assert markdown[ca:cb] == item["text"]


async def _run_research(tmp_path, url: str, md: str, query: str, *, max_chars: int = 3500, sec_prob: float = 0.85):
    raw = md.encode("utf-8")
    rec = _Recorder(sec_prob=sec_prob)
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
        decision_transport=rec.handler,
    )

    async def no_discovery(*_a: Any, **_k: Any) -> Any:
        raise AssertionError("Discovery disabled")

    svc.discovery.search = no_discovery
    captured: dict[str, Any] = {}
    orig_eval = svc.decision_reranker.evaluate_documents
    orig_rerank = svc.decision_reranker.rerank_sections

    async def spy_eval(pages, alignments, plan, **kw):
        captured["plan"] = plan
        captured["pages"] = pages
        return await orig_eval(pages, alignments, plan, **kw)

    async def spy_rerank(sections, plan, **kw):
        captured["sec_plan"] = plan
        return await orig_rerank(sections, plan, **kw)

    svc.decision_reranker.evaluate_documents = spy_eval
    svc.decision_reranker.rerank_sections = spy_rerank

    try:
        result = await svc.research_web(query, urls=[url], max_sections=6, max_chars_per_section=max_chars)
        stored = svc.archive.get_stored(url, 10**12)
        assert stored is not None
        _assert_exact_coords(stored["markdown"], raw, result)
        return result, rec, stored["markdown"], captured
    finally:
        await svc.aclose()


def _reranker(tmp_path, transport) -> dr.DecisionReranker:
    return dr.DecisionReranker(
        Settings(
            db_path=tmp_path / "r.db",
            decisions_api="on",
            openai_api_key="sk-synthetic-mock-only",
            openai_web_search="off",
        ),
        transport=transport,
    )


@pytest.mark.parametrize(
    "case_id,row_count,row_key,val,query,pipe,unit_col",
    [
        ("html50", 50, "동쪽", "259※", "겨울 축제 동쪽 방문자", False, False),
        ("html100", 100, "서부관측소", "742※", "겨울 축제 서부관측소 방문자", False, False),
        ("pipe40", 40, "성인", "2,581※", "‘2020년 푸른밭 농장의 성인 오이 수확량은 2,581kg입니다.’라는 설명의 근거만 인용해 줘.", True, False),
        ("unit_col", 2, "동쪽", "259", "겨울 축제 동쪽 방문자 단위", False, True),
    ],
)
async def test_stage3_forwards_validated_table_evidence_and_matches_verifier(
    tmp_path, case_id, row_count, row_key, val, query, pipe, unit_col
):
    if unit_col:
        md = (
            "# 겨울 축제\n\n<table><caption>방문자</caption>"
            "<tr><th>지역</th><th>집계</th><th>단위</th></tr>"
            "<tr><td>서쪽</td><td>103</td><td>명</td></tr>"
            "<tr><td>동쪽</td><td>259</td><td>천 명</td></tr></table>\n"
        )
        expected = ["방문자", "단위", "동쪽", "259", "천 명"]
    elif pipe:
        rows = [[f"19{y}년", "성인", "오이", "1,951", "174"] for y in range(50, 50 + row_count - 2)] + [
            ["2020년", "노인", "오이", "2,581", "431"],
            ["2020년", "성인", "오이", "2,581※", "854"],
        ]
        md = _make_pipe_table_md(
            "푸른밭 농장",
            "푸른밭 농장 연간 기록",
            ["연도", "대상", "작물", "수확량(kg)", "자료 번호"],
            rows,
            unit_line="(단위: kg)",
            note="※ 단, 2020년 성인 오이 수확량은 공동 재배분을 제외했습니다.",
        )
        expected = ["푸른밭 농장 연간 기록", "수확량(kg)", "(단위: kg)", "2020년", "성인", "2,581※", "공동 재배분을 제외"]
    else:
        rows = [[f"지점-{i:03d}", f"{1000 + i}", f"{300 + i}"] for i in range(row_count - 1)] + [[row_key, val, "19"]]
        md = _make_html_table_md(
            "겨울 축제",
            "연도별 방문자 현황 (단위: 명)",
            ["지역", "방문자 (명)", "예약자 (명)"],
            rows,
            intro="지역별 방문자 및 예약자 기록입니다.",
            unit_line="(단위: 명)",
            note=f"※ 단, {row_key}은 단체 관람객을 포함하지 않습니다.",
        )
        expected = ["연도별 방문자 현황", "방문자 (명)", "(단위: 명)", row_key, val, "단체 관람객을 포함하지 않습니다"]

    url = f"{BASE_URL}/{case_id}"
    res, rec, stored_md, captured = await _run_research(tmp_path, url, md, query, max_chars=500 if unit_col else 3500)
    s3_reqs = [r for r in rec.requests if r["stage"] == "stage3"]
    assert len(s3_reqs) == 1
    wire_passages = s3_reqs[0]["data"]["passages"]
    table_p = next(p for p in wire_passages if "table_evidence" in p)
    assert table_p["table_context_complete"] is True
    assert table_p["table_evidence"]["context"]
    blob = table_p["text"] + "\n" + "\n".join(c["text"] for c in table_p["table_evidence"]["context"])
    for marker in expected:
        assert marker in blob, f"Missing {marker!r} in Stage 3 wire payload for {case_id}"

    sec_q = next(q for q in s3_reqs[0]["questions"] if q["name"] == f"sec_{table_p['index']}")
    assert "table_evidence" in sec_q["instructions"]

    # Verifier independently agrees on wire data & question instructions.
    plan = captured["sec_plan"]
    sources = {url: inputs.Source(stored_md, _sha(stored_md), _sha(md.encode("utf-8")))}
    sec_by_range = {tuple(s["char_range"]): s for s in res["sections"]}
    ordered_secs = [sec_by_range[tuple(p["char_range"])] for p in wire_passages]
    bound = inputs.prepare("passages", ordered_secs, plan, sources)
    assert not bound.problems
    assert not bound.check(s3_reqs[0]["data"])
    assert bound.matches_questions(s3_reqs[0]["questions"])

    # Tampered table_evidence text must be caught by verifier.
    tampered = json.loads(json.dumps(s3_reqs[0]["data"]))
    tampered_p = next(p for p in tampered["passages"] if "table_evidence" in p)
    tampered_p["table_evidence"]["context"][0]["text"] += "X"
    assert bound.check(tampered) == ["wrong_passage_preview"]


async def test_structure_aware_preview_preserves_gt900_html_and_pipe_and_defeats_decoy(tmp_path):
    rows_20 = [[f"{2005 + i}년", f"제{i+1:02d}구역 관찰 지점 설명", f"{100 + i}", "확정"] for i in range(19)]
    rows_20.append(["2025년", "남부센터", "412※", "정정 예정"])
    md_html = _make_html_table_md(
        "시설 이용 통계",
        "연간 방문객 현황 (단위: 천 명)",
        ["연도", "권역", "방문객 (천 명)", "비고"],
        rows_20,
        intro="남부센터는 지역 주민을 위한 문화 공간입니다. " + ("일반 운영 안내 문장입니다. " * 40),
        unit_line="(단위: 천 명)",
        tfoot="※ 합계 및 수정: 2025년 남부센터 수치는 잠정치이며 추후 정정됩니다.",
        note="※ 단, 2025년 남부센터는 중복 집계를 제외하여 정정된 값입니다.",
        row_th=True,
    )
    query_html = "2025년 남부센터 방문객이 412천 명인지 표에서 확인해 줘."
    plan_html = build_query_plan(query_html)

    s2_doc, s2_trunc = dr._build_page_preview_with_status(
        {"url": f"{BASE_URL}/decoy", "title": "남부센터 통계", "markdown": md_html, "content_kind": "body"},
        plan_html,
        max_chars=2000,
    )
    assert s2_trunc is True
    for marker in ("연간 방문객 현황", "방문객 (천 명)", "(단위: 천 명)", "2025년", "남부센터", "412※", "잠정치", "정정된 값"):
        assert marker in s2_doc["preview"]

    s3_text, s3_trunc, s3_complete = dr._section_preview_with_status(md_html, plan_html, max_chars=900)
    assert s3_trunc is True and s3_complete is True
    assert len(s3_text) <= 900
    for marker in ("연간 방문객 현황", "방문객 (천 명)", "(단위: 천 명)", "2025년", "남부센터", "412※", "잠정치", "정정된 값"):
        assert marker in s3_text

    # Pipe table >900 chars with caption, unit line, and note.
    pipe_rows = [[f"{1995 + i}년", f"일반지점-{i:02d} 관찰 기록 설명", f"{100 + i}", "확정"] for i in range(29)]
    pipe_rows.append(["2025년", "남부 양식장", "24톤※", "잠정치"])
    md_pipe = _make_pipe_table_md(
        "어업센터 출하량",
        "남부 양식장 연도별 출하량 (단위: 톤)",
        ["연도", "구분", "출하량 (톤)", "비고"],
        pipe_rows,
        unit_line="(단위: 톤)",
        note="※ 단, 2025년 남부 양식장 24톤※은 정정 전 잠정치이며 수정 예정입니다.",
    )
    url = f"{BASE_URL}/pipe30"
    query_pipe = "어업센터 2025년 남부 양식장 출하량이 24톤이라는 근거를 인용해 줘."
    _res, rec, stored_md, captured = await _run_research(tmp_path, url, md_pipe, query_pipe)
    s3_req = next(r for r in rec.requests if r["stage"] == "stage3")
    p0 = s3_req["data"]["passages"][0]
    assert p0["table_context_complete"] is True
    assert p0["preview_truncated"] is True
    for marker in ("남부 양식장 연도별 출하량", "출하량 (톤)", "(단위: 톤)", "2025년", "24톤※", "정정 전 잠정치"):
        assert marker in p0["text"]

    # Independent verifier confirms exact match for the structure-aware pipe preview.
    sources = {url: inputs.Source(stored_md, _sha(stored_md), _sha(md_pipe.encode("utf-8")))}
    s2_bound = inputs.prepare("documents", captured["pages"], captured["plan"], sources)
    s2_req = next(r for r in rec.requests if r["stage"] == "stage2")
    assert not s2_bound.check(s2_req["data"])


async def test_wide_25col_thead_gt900_fails_closed_in_stage3(tmp_path):
    wide_headers = [f"세부측정지표_{c:02d}_항목명및기준설명_단위천명" for c in range(1, 26)]
    wide_tbl = (
        "<table><thead><tr>"
        + "".join(f'<th scope="col">{h}</th>' for h in wide_headers)
        + "</tr></thead><tbody><tr>"
        + "".join(f"<td>{100 + c}</td>" for c in range(25))
        + "</tr></tbody></table>"
    )
    plan = build_query_plan("세부측정지표_25_항목명및기준설명_단위천명 값 확인해 줘.")
    _prev, trunc, complete = dr._section_preview_with_status(wide_tbl, plan, max_chars=900)
    assert trunc is True and complete is False

    calls = 0

    def fail_if_called(_req: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        raise AssertionError("Incomplete wide table must not be sent to Stage 3")

    reranker = _reranker(tmp_path, fail_if_called)
    trace = reranker.new_trace()
    try:
        probs = await reranker.rerank_sections(
            [{"url": f"{BASE_URL}/wide25", "char_range": [0, len(wide_tbl)], "heading_path": ["표"], "text": wide_tbl}],
            plan,
            trace=trace,
        )
        assert probs == {}
        assert calls == 0
        assert "table_context_incomplete" in trace.fallback_reasons
    finally:
        await reranker.aclose()


async def test_64kib_budget_preserves_corrections_refuses_shrunk_veto_and_reports_single_drop(
    tmp_path, monkeypatch
):
    plan = build_query_plan("2025년 방문자가 412천 명인지 확인해 줘.")
    rec = _Recorder(sec_prob=0.0)
    reranker = _reranker(tmp_path, rec.handler)
    try:
        # 1) 12 passages exceeding 64 KiB: trailing items dropped, p0 keeps full text & correction.
        secs = [
            {
                "url": f"{BASE_URL}/clip/{i}",
                "char_range": [500, 750],
                "heading_path": ["통계"],
                "text": "2025년 방문자 412명" + (" " * 90) + "※ 정정: 실제로는 312명이며 412명은 오류로 무효입니다.",
                "scope_evidence": [{"kind": "meta", "value": "x" * 5100}],
                "unconfirmed_scope": [],
            }
            for i in range(12)
        ]
        trace1 = reranker.new_trace()
        probs1 = await reranker.rerank_sections(secs, plan, trace=trace1)
        assert len(rec.requests[-1]["data"]["passages"]) == 11
        p0 = rec.requests[-1]["data"]["passages"][0]
        assert "412명" in p0["text"] and "정정" in p0["text"] and "무효" in p0["text"]
        assert "input_json_byte_limit" in trace1.fallback_reasons
        assert (secs[0]["url"], 500, 750) in probs1

        # 2) Single huge passage >64 KiB: explicit fallback_reasons (never silent []).
        huge = [
            {
                "url": f"{BASE_URL}/huge",
                "char_range": [0, 10],
                "heading_path": ["표"],
                "text": "<td>412</td>",
                "scope_evidence": [{"kind": "note", "value": "가" * 25000}],
                "unconfirmed_scope": [],
            }
        ]
        before = len(rec.requests)
        trace2 = reranker.new_trace()
        assert await reranker.rerank_sections(huge, plan, trace=trace2) == {}
        assert len(rec.requests) == before
        assert "input_json_byte_limit" in trace2.fallback_reasons

        # 3) Forced shrink to 100 chars: hard veto probability 0.0 MUST NOT be accepted.
        def force_shrink(data, items_key, text_keys, **_kw):
            for item in data[items_key]:
                for k in text_keys:
                    if isinstance(item.get(k), str):
                        item[k] = item[k][:100]
            return data

        monkeypatch.setattr(dr, "_cap_input_json_data", force_shrink)
        trace3 = reranker.new_trace()
        probs3 = await reranker.rerank_sections(secs[:1], plan, trace=trace3)
        assert probs3 == {}
        assert "input_json_byte_limit" in trace3.fallback_reasons
    finally:
        await reranker.aclose()


async def test_keywordless_marked_footnotes_attach_or_fail_closed(tmp_path):
    def make_doc(note: str) -> str:
        return _make_html_table_md(
            "겨울 축제",
            "방문자 현황",
            ["지역", "방문자 (명)"],
            [["서쪽", "103"], ["동쪽", "259※"]],
            note=note,
        )

    short_note = ("※ 단, 동쪽은 " + ("별도 집계 안내입니다. " * 2)).rstrip()
    long_note = "※ 단, 동쪽은 " + ("매우 긴 단서 조건 설명입니다. " * 40)
    gt1000_note = "※ 단, 동쪽은 " + ("매우 긴 단서 조건 설명입니다. " * 60)

    # Complete keywordless ※ note fits -> reserved by table_note & attached verbatim.
    md_short = make_doc(short_note)
    t_short = source_tables(md_short, _literal_parser(), _PROTECTED_TEX)[0]
    assert table_note(md_short, t_short) is not None
    sel_short = DevDocs(None).select_sections(
        [{"url": f"{BASE_URL}/kw-short", "markdown": md_short, "devdocs": {}}],
        "겨울 축제 동쪽 방문자",
        max_sections=6,
        max_chars_per_section=3500,
        plan=build_query_plan("겨울 축제 동쪽 방문자"),
    )
    assert any(
        short_note in c.get("text", "")
        for s in sel_short["sections"]
        for c in (s.get("table_evidence") or {}).get("context", [])
        if c["kind"] == "footnote"
    )

    # Complete 729-char keywordless ※ note > 500 cap -> table_row_context_unavailable.
    md_long = make_doc(long_note)
    sel_long = DevDocs(None).select_sections(
        [{"url": f"{BASE_URL}/kw-long", "markdown": md_long, "devdocs": {}}],
        "겨울 축제 동쪽 방문자",
        max_sections=6,
        max_chars_per_section=500,
        plan=build_query_plan("겨울 축제 동쪽 방문자"),
    )
    assert not sel_long["sections"]
    assert sel_long["continue"]["reason"] == "table_row_context_unavailable"

    # >1000-char keywordless ※ note -> table_note returns None (never truncated attachment) & holds.
    md_gt1000 = make_doc(gt1000_note)
    t_gt1000 = source_tables(md_gt1000, _literal_parser(), _PROTECTED_TEX)[0]
    assert table_note(md_gt1000, t_gt1000) is None
    sel_gt1000 = DevDocs(None).select_sections(
        [{"url": f"{BASE_URL}/kw-gt1000", "markdown": md_gt1000, "devdocs": {}}],
        "겨울 축제 동쪽 방문자",
        max_sections=6,
        max_chars_per_section=3500,
        plan=build_query_plan("겨울 축제 동쪽 방문자"),
    )
    assert not sel_gt1000["sections"]
    assert sel_gt1000["continue"]["reason"] == "table_row_context_unavailable"

    # Stage 3 dangling ※ mark without footnote line or tfoot -> fail-closed omit.
    bare_marked = (
        "# 겨울 축제\n\n<table><caption>방문자 현황</caption><thead><tr><th>지역</th><th>방문자 (명)</th></tr></thead>"
        "<tbody><tr><td>서쪽</td><td>103</td></tr><tr><td>동쪽</td><td>259※</td></tr></tbody></table>\n"
    )
    reranker = _reranker(tmp_path, lambda _req: (_ for _ in ()).throw(AssertionError("Must not call Stage 3")))
    trace = reranker.new_trace()
    try:
        assert await reranker.rerank_sections(
            [{"url": f"{BASE_URL}/dangle", "char_range": [0, len(bare_marked)], "heading_path": ["표"], "text": bare_marked}],
            build_query_plan("겨울 축제 동쪽 방문자"),
            trace=trace,
        ) == {}
        assert "table_context_incomplete" in trace.fallback_reasons
    finally:
        await reranker.aclose()


async def test_hidden_vectors_plain_text_masking_and_hidden_table_evidence_blocking(tmp_path):
    # 1) All 8 inner-table hidden vectors stay 0 leaks end-to-end.
    secrets = (
        "SEC_HIDDEN_ATTR",
        "SEC_DISPLAY_NONE",
        "SEC_ARIA_HIDDEN",
        "SEC_TEMPLATE",
        "SEC_CSS_CLASS",
        "SEC_VIS_HIDDEN",
        "SEC_OPACITY_ZERO",
        "SEC_INERT",
    )
    md_hidden = (
        "# 겨울 축제\n\n"
        "<style>.concealed { display: none } .ghost { opacity: 0 } .invis { visibility: hidden }</style>\n\n"
        "<table><caption>방문자 현황 (단위: 명)</caption>"
        "<thead><tr><th>지역</th><th>방문자 (명)</th><th>비고</th></tr></thead><tbody>"
        "<tr><td>동쪽</td><td>259</td><td>확정</td></tr>"
        "<tr hidden><td>비공개1</td><td>SEC_HIDDEN_ATTR</td><td>숨김</td></tr>"
        '<tr><td>비공개2</td><td style="display:none">SEC_DISPLAY_NONE</td><td>숨김</td></tr>'
        '<tr><td>비공개3</td><td aria-hidden="true">SEC_ARIA_HIDDEN</td><td>숨김</td></tr>'
        "<tr><td>비공개4</td><td><template>SEC_TEMPLATE</template></td><td>숨김</td></tr>"
        '<tr><td>비공개5</td><td class="concealed">SEC_CSS_CLASS</td><td>숨김</td></tr>'
        '<tr><td>비공개6</td><td class="invis">SEC_VIS_HIDDEN</td><td>숨김</td></tr>'
        '<tr><td>비공개7</td><td class="ghost">SEC_OPACITY_ZERO</td><td>숨김</td></tr>'
        "<tr inert><td>비공개8</td><td>SEC_INERT</td><td>숨김</td></tr>"
        "</tbody></table>\n"
    )
    res, rec, _stored, _captured = await _run_research(tmp_path, f"{BASE_URL}/hidden", md_hidden, "겨울 축제 동쪽 방문자가 259명인지 확인해 줘.")
    wire_blob = json.dumps(rec.requests, ensure_ascii=False)
    resp_blob = json.dumps([res.get("sections", []), res.get("unverified_excerpts", [])], ensure_ascii=False)
    for token in secrets:
        assert token not in wire_blob
        assert token not in resp_blob

    # 2) plain_text Stage 2 and direct _section_preview mask hidden HTML tables.
    plan = build_query_plan("공개 항목 값이 100인지 확인해 줘.")
    hidden_tbl = (
        "# 공지\n\n<table><tr><th>항목</th><th>값</th></tr>"
        "<tr hidden><td>비공개</td><td>SECRET_HIDDEN_999</td></tr>"
        "<tr><td>공개</td><td>100</td></tr></table>\n"
    )
    p_plain, trunc = dr._build_page_preview_with_status(
        {"url": f"{BASE_URL}/plain", "title": "공지", "markdown": hidden_tbl, "content_kind": "plain_text"},
        plan,
    )
    assert trunc is True and "SECRET_HIDDEN_999" not in p_plain["preview"]
    assert "SECRET_HIDDEN_999" not in dr._section_preview(hidden_tbl, plan, max_chars=900)

    # 3) Hidden fragment, missing text, or oversized context in table_evidence fail closed.
    bad_ev_cases = [
        {"context": [{"kind": "header_cell", "char_range": [0, 10], "text": '<th hidden>SECRET_EV</th>'}]},
        {"context": [{"kind": "header_cell", "char_range": [0, 10], "text": '<td style="display:none">SECRET_EV</td>'}]},
        {"context": [{"kind": "header_cell", "char_range": [0, 10], "text": "<td><template>SECRET_EV</template></td>"}]},
        {"context": [{"kind": "header_cell", "char_range": [0, 10]}]},
        {"context": [{"kind": "footnote", "char_range": [0, 1900], "text": "가" * 1900}]},
    ]
    reranker = _reranker(tmp_path, lambda _req: (_ for _ in ()).throw(AssertionError("Must not leak bad table_evidence")))
    try:
        for ev in bad_ev_cases:
            trace = reranker.new_trace()
            probs = await reranker.rerank_sections(
                [{"url": f"{BASE_URL}/bad-ev", "char_range": [0, 11], "heading_path": ["표"], "text": "<td>259</td>", "table_evidence": ev}],
                plan,
                trace=trace,
            )
            assert probs == {}
            assert "table_context_incomplete" in trace.fallback_reasons
    finally:
        await reranker.aclose()
