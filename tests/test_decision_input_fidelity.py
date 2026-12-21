"""Local protocol faults applied before the ordinary payload constructors return."""
from copy import deepcopy
from hashlib import sha256
import json
import unicodedata

import httpx
import pytest

from local_crawler import decision_rerank as dr
from local_crawler.query_intent import build_query_plan
from local_crawler.service import CrawlerService
from scripts import _decision_inputs as inputs
from scripts import _intent_scale_decisions as decisions
from scripts import eval_intent_scale as scale
from scripts import eval_korean_evidence as korean


URL = "https://stats.example.test/read"
TITLE = "다온연구소 통계"
QUERY = "다온연구소 통계에서 2024년 성인 방문객 수가 65명이라는 근거를 인용해 줘."
TEXT = "2024년 성인 방문객 수는 65명입니다."


def _reply(request):
    answers = []
    for q in json.loads(request.content)["questions"]:
        a = dict(type=q["type"], name=q["name"], confidence=.98761)
        if q["type"] == "predicate":
            a["probability"] = .9
        elif q["type"] == "score":
            a["score"] = 2.9
        else:
            a["choice"] = q["choices"][0]["value"]
        answers.append(a)
    return httpx.Response(200, json={"answers": answers, "usage": {"input_tokens": 100}})


def _case(query):
    return dict(id="synthetic", group="test", request_direction="support", expected_stance="supports",
                query=query, url=URL, expected="allow", forbidden=[], must_include=["65명"],
                html=f"<html><head><title>{TITLE}</title></head><body><article>"
                     f"<h1>{TITLE}</h1><p>{TEXT}</p></article></body></html>")


async def _run(family, tmp_path, monkeypatch, query=QUERY):
    if family == "scale":
        spec = dict(queries=[dict(id="synthetic", genre="local", stratum="unit", query=query,
                                 default_args={}, candidates=[dict(url=URL, label="relevant",
                                    title=TITLE, markdown=f"# {TITLE}\n\n{TEXT}")])])
        path = tmp_path / "local.json"
        path.write_text(json.dumps(spec), encoding="utf-8")
        return await scale.run_evaluation(spec_path=path, decisions_api=True, decision_transport=_reply)

    async def transport(self, request):
        return _reply(request)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", transport)
    monkeypatch.setenv("OPENAI_API_KEY", "local-test-only")
    monkeypatch.setattr(korean, "load_cases", lambda *a, **k: ([_case(query)], "local"))
    return await korean.run("on")


@pytest.mark.parametrize("family", ["ko", "scale"])
@pytest.mark.parametrize(("fault", "problem"), [
    ("none", None), ("omit", "wrong_decision_questions"),
    ("query", "wrong_decision_query"), ("document", "wrong_document_preview"),
    ("passage", "wrong_passage_preview"), ("late", "wrong_decision_query"),
])
async def test_replay_checks_original_request_and_source_not_just_generated_data(
    family, fault, problem, tmp_path, monkeypatch,
):
    if fault == "omit":
        monkeypatch.setattr(dr, "_needs_claim_stance", lambda plan: False)
    elif fault == "late":
        original_call = dr.DecisionReranker._call_decisions

        async def change(self, **kw):
            data = deepcopy(kw["data"])
            data["query_intent"]["query"] = "changed"
            return await original_call(self, **(kw | {"data": data}))

        monkeypatch.setattr(dr.DecisionReranker, "_call_decisions", change)
    elif fault != "none":
        name = {"query": "_query_intent_payload", "document": "_build_page_preview_with_status",
                "passage": "_section_preview"}[fault]
        original = getattr(dr, name)

        def change(*args, **kwargs):
            obj = original(*args, **kwargs)
            if fault == "passage":
                return obj.replace("65명", "96명")
            row, key = (obj, "query") if fault == "query" else (obj[0], "preview")
            row[key] = row[key].replace("65명", "96명")
            return obj

        monkeypatch.setattr(dr, name, change)

    report = await _run(family, tmp_path, monkeypatch)
    state = report["execution"]
    issues = report["decision_api"]["problems"] if family == "scale" else state["api_errors"]
    assert state["complete"] is (problem is None), issues
    if problem:
        assert problem in issues
    if family == "ko":
        assert state["api_execution_verified"] is (problem is None)
        assert report["decision_calls"] == report["decision_transport_attempts"] == 4
        if fault == "omit":
            assert state["direction_requests"] == state["stance_requests"] == {"omitted": 2}
        if problem:
            assert all(b["without_api_issues"]["cases"] == 0 for b in report["runs"])


@pytest.mark.parametrize("fault", ["claim_stance_confidence", "choice_confidence",
                                   "request_direction_confidence", "score_confidence", "model"])
async def test_korean_disclosure_is_bound_to_original_reply(fault, tmp_path, monkeypatch):
    original = CrawlerService.research_web

    async def altered(self, *args, **kwargs):
        result = await original(self, *args, **kwargs)
        if fault == "model":
            result["decision_api"]["model"] = "changed"
        else:
            result["pages"][0]["intent_alignment"]["decision_alignment"][fault] = .01
        return result

    monkeypatch.setattr(CrawlerService, "research_web", altered)
    report = await _run("ko", tmp_path, monkeypatch)
    expected = "wrong_reported_model" if fault == "model" else "document_confidence_not_applied"
    assert not report["execution"]["complete"]
    assert report["execution"]["api_errors"][expected] == 2
    assert not report["audit"]["stance_scored"]


@pytest.mark.parametrize("query,expected", [
    ("다온연구소 통계의 성인 방문객 수를 알려 줘.", "not_requested"),
    ("다온연구소 통계의 성인 방문객 수에 대한 " + unicodedata.normalize("NFD", "근거"), "received"),
])
async def test_normalized_trigger_and_legitimate_absence(query, expected, tmp_path, monkeypatch):
    r = await _run("ko", tmp_path, monkeypatch, query)
    assert r["execution"]["complete"], r["execution"]
    assert r["execution"]["direction_requests"] == r["execution"]["stance_requests"] == {expected: 2}


def _source(body):
    digest = sha256(body.encode()).hexdigest()
    page = dict(url=URL, markdown=body, title="", content_kind="plain_text",
                devdocs=dict(content_sha256=digest, raw_sha256="f" * 64))
    pages, sources = inputs.documents([page], {URL: {"reason": "eligible"}})
    row = dict(url=URL, text=body, char_range=[0, len(body)], heading_path=[], content_sha256=digest)
    return pages, sources, row


def test_windows_use_real_source_offsets_and_exact_omission_separator():
    query = "visitor count"
    plan = build_query_plan(query)
    body = "x " * 1300 + "visitor count 65명. " + "z " * 600
    pages, sources, row = _source(body)
    intent = dict(query=query, core_terms=plan.core_terms, context_terms=[], must_include=[],
                  exclude_terms=[], entity_type=plan.entity_type, clarity=plan.clarity)
    # Independent source slices for an empty title and a hit at offset 2600.
    for kind, items, field, expected in [
        ("documents", pages, "preview", dict(index=0, ref_id="doc_A", url=URL, title="", headings="",
            content_kind="plain_text", preview=body[:980] + "\n...\n" + body[2400:3375])),
        ("passages", [row], "text", dict(index=0, ref_id="sec_A", url=URL, heading_path="",
            char_range=[0, len(body)], text=body[:300] + "\n...\n" + body[2452:3047])),
    ]:
        bound = inputs.prepare(kind, items, plan, sources)
        payload = {"query_intent": intent, kind: [expected]}
        assert not bound.problems and not bound.check(payload)
        for old, new in [("65명", "96명"), ("\n...\n", " … ")]:
            modified = deepcopy(payload)
            modified[kind][0][field] = expected[field].replace(old, new)
            assert bound.check(modified)
        assert "visitor count" not in repr(bound) and "65명" not in repr(sources)


@pytest.mark.parametrize("bad", [{"text": "다른 내용"}, {"content_sha256": "a" * 64},
                                 {"char_range": [1, 9]}, {"raw_sha256": "a" * 64}])
def test_passage_input_has_to_belong_to_the_captured_version(bad):
    pages, sources, row = _source(TEXT)
    plan = build_query_plan(QUERY)
    pages[0]["markdown"] = "96명"
    assert inputs.prepare("documents", pages, plan, sources).problems == ("decision_source_unverified",)
    assert inputs.prepare("passages", [row], plan, sources).problems == ()
    assert inputs.prepare("passages", [row | bad], plan, sources).problems == ("decision_source_unverified",)


def test_query_cap_is_independent_of_the_normalized_stance_trigger_and_hints():
    raw = "문서 " * 175 + unicodedata.normalize("NFD", "근거")
    plan = build_query_plan(raw, must_include=[" 방문객 "], exclude_terms=["기사", " 기사"])
    pages, sources, _ = _source(TEXT)
    bound = inputs.prepare("documents", pages, plan, sources)
    intent = dict(query=raw[:500], core_terms=plan.core_terms, context_terms=[],
                  must_include=["방문객"], exclude_terms=["기사"], entity_type="any", clarity="explicit")
    doc = dict(index=0, url=URL, ref_id="doc_A", title="", headings="", preview=TEXT,
               content_kind="plain_text", preview_truncated=True)
    actual = dict(query_intent=intent, documents=[doc])
    assert set(bound.questions()) == {"doc_choice_0", "doc_score_0", "req_dir", "doc_stance_0"}
    assert not bound.check(actual)
    assert "wrong_decision_query" in bound.check(actual | {"query_intent": intent | {"exclude_terms": []}})
    assert "wrong_document_preview" in bound.check(actual | {"documents": [doc | {"preview_truncated": False}]})


def test_masked_table_and_excluded_document_are_not_unrestricted_inputs():
    hidden = "<table hidden><tr><td>96명</td></tr></table>"
    body = f"{TEXT}\n\n{hidden}\n\n자료 안내"
    pages, sources, _ = _source(body)
    pages[0]["content_kind"] = "body"
    plan = build_query_plan(QUERY)
    bound = inputs.prepare("documents", pages, plan, sources)
    doc = dict(index=0, ref_id="doc_A", title="", headings="", url=URL, preview_truncated=True,
               content_kind="body", preview=body.replace(hidden, " " * len(hidden)))
    payload = dict(query_intent=dr._query_intent_payload(plan), documents=[doc])
    assert not bound.check(payload)
    doc["preview"] = body
    assert bound.check(payload) == ["wrong_document_preview"]
    excluded, sources = inputs.documents(pages, {URL: {"reason": "excluded_by_intent"}})
    assert inputs.prepare("documents", excluded, plan, sources).questions() == {}


@pytest.mark.parametrize("family", ["ko", "scale"])
async def test_disagreeing_model_identity_in_raw_reply(monkeypatch, tmp_path, family):
    original = _reply

    def wrong_model(request):
        return httpx.Response(200, json=original(request).json() | {"model": "unexpected-model"})

    monkeypatch.setitem(globals(), "_reply", wrong_model)
    report = await _run(family, tmp_path, monkeypatch)
    assert not report["execution"]["complete"]
    issues = report["decision_api"]["problems"] if family == "scale" else report["execution"]["api_errors"]
    assert "wrong_response_model" in issues


def test_budget_clipping_for_multibyte_candidate_text_is_not_arbitrary():
    plan = build_query_plan(QUERY)
    items = [dict(url=URL + "🌊" * 510 + str(i), title="💡" * 250, snippet="📘" * 400,
                  source_engine="web") for i in range(15)]
    expected = inputs.prepare("candidates", items, plan, {})
    rows = [item | dict(url=item["url"][:500], index=i, ref_id=f"cand_{chr(65+i)}")
            for i, item in enumerate(items)]
    payload = dr._cap_input_json_data(dict(query_intent=dr._query_intent_payload(plan), candidates=rows),
                                      "candidates", ("title", "snippet"))
    assert len(rows[0]["snippet"]) < 400 and len(items[0]["snippet"]) == 400
    assert not expected.check(payload)
    rows[0]["snippet"] = rows[0]["snippet"][:-1]
    assert "wrong_candidate_preview" in expected.check(payload)


def test_byte_omission_is_bound_to_one_unscored_passage(monkeypatch):
    text = TEXT + "\n" + TEXT
    _, sources, base = _source(text)
    rows = [base | dict(text=TEXT, char_range=[i, i + len(TEXT)]) for i in (0, len(TEXT) + 1)]
    plan = build_query_plan(QUERY)
    data = dict(query_intent=dr._query_intent_payload(plan), passages=[
        dict(index=0, ref_id="sec_A", url=URL, heading_path="", char_range=rows[0]["char_range"], text=TEXT)])
    limit = len(json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode())
    monkeypatch.setattr(dr, "MAX_INPUT_JSON_BYTES", limit)
    observer = decisions.DecisionObserver()
    observer.sources = sources
    observer._plan("stage3_sections", rows, plan)
    expected = observer.inputs["stage3_sections"]
    assert expected.count == expected.omitted == 1 and not expected.check(data)
    assert expected.questions() == {"sec_0": 0}
    usage = dict(stages=[], problems=[], passages_omitted_by_byte_limit=observer.omitted_passages)
    withheld = dict(char_range=rows[1]["char_range"], decision_probability=None)
    doc = dict(normalized_url=URL, normalized={"unverified_excerpt": False},
               content_sha256=base["content_sha256"], section_decisions=[withheld])
    decisions.check_projections([doc], usage)
    assert not usage["problems"]
    withheld["decision_probability"] = 0.97
    decisions.check_projections([doc], usage)
    assert usage["problems"] == ["unexpected_section_probability"]
    withheld["decision_probability"] = None
    withheld["char_range"] = [0, 5]
    decisions.check_projections([doc], usage)
    assert usage["problems"][-1] == "unplanned_section"
