"""Synthetic archive transitions and local HTTPX verdicts, with no external I/O."""
from copy import deepcopy
from hashlib import sha256
import json
from types import SimpleNamespace

import httpx
import pytest

from local_crawler.config import Settings
from local_crawler.decision_rerank import DecisionReranker
from local_crawler.network import FetchResult
from local_crawler.service import CrawlerService
from scripts import _intent_scale_audit as audit
from scripts import _intent_scale_decisions as decisions
from scripts import _korean_replay as replay
from scripts import eval_intent_scale as scale
from scripts import eval_korean_evidence as evidence
from scripts.generate_synthetic_epub import make_epub


URL = "https://book.example.test/read"
QUERY = "2024년 성인 방문객 수가 65명이라는 근거"
MATCH = "# 다온연구소 통계\n\n2024년 성인 방문객 수가 65명입니다."


def _reply(request, fault=""):
    answers = []
    for q in json.loads(request.content)["questions"]:
        name = q["name"]
        a = dict(name=name, type=q["type"], confidence=.97)
        if q["type"] == "choice":
            a["choice"] = q["choices"][0]["value"]
        elif q["type"] == "score":
            a["score"] = 3
        else:
            a["probability"] = .9
        if name == fault:
            a = {"name": name, "type": "refusal"}
        if name == "sec_0":
            if fault == "zero":
                a["probability"] = 0
            if fault.startswith("duplicate"):
                answers.append(dict(a, probability=False if fault == "duplicate_bool" else 0))
        answers.append(a)
    if fault == "duplicate_reverse":
        answers.reverse()
    return httpx.Response(200, json={"usage": {"input_tokens": 1000}, "answers": answers})


async def _korean(monkeypatch, fault, mutation=""):
    """Use the real dispatcher and audit. Corruption is confined to this test."""
    async def local(self, request):
        return _reply(request, fault)

    case = evidence.load_cases(evidence.FIXTURE.with_name("korean-evidence-heldout-v2.json"))[0][16]
    monkeypatch.setattr(evidence, "load_cases", lambda *a, **k: ([case], "test"))
    monkeypatch.setattr(replay, "os", SimpleNamespace(getenv=lambda *a: "local-only"))
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", local)
    rerank = DecisionReranker.rerank_sections
    original = CrawlerService.research_web

    async def ignore(self, *args, **kwargs):
        await rerank(self, *args, **kwargs)
        return {}

    async def alter(self, *args, **kwargs):
        r = await original(self, *args, **kwargs)
        p = r["pages"][0]
        if mutation == "excerpt":
            # Even a differently positioned fallback from the vetoed URL is
            # forbidden. A malformed partial response must not conceal it.
            assert not r["sections"] and not r["unverified_excerpts"]
            r.update(status="partial", unverified_excerpts=[dict(url=p["url"], char_range=[0, 1])])
        if mutation == "drop_projection":
            p["intent_alignment"].pop("decision_alignment")
        if mutation == "invent_merge":
            a = p["intent_alignment"]
            a["previous_decision_alignment"] = a.pop("decision_alignment") | {"content_sha256": "a" * 64}
            a["decision_unassessed"] = True
        return r

    if mutation == "ignore":
        monkeypatch.setattr(DecisionReranker, "rerank_sections", ignore)
    monkeypatch.setattr(CrawlerService, "research_web", alter)
    return await evidence.run("on")


@pytest.mark.parametrize("fault", ["zero", "duplicate", "duplicate_reverse"])
@pytest.mark.parametrize("mutation", ["", "ignore", "excerpt"])
async def test_veto_is_separate_from_duplicates_and_covers_fallback(monkeypatch, fault, mutation):
    r = await _korean(monkeypatch, fault, mutation)
    assert r["execution"]["complete"] == (fault == "zero" and not mutation)
    assert ("section_answer_not_applied" in r["execution"]["api_errors"]) == bool(mutation)
    for run in r["runs"]:
        receipt = run["rows"][0]["api"]["receipts"][-1]
        assert receipt["vetoes"] == ["sec_0"]
        if fault.startswith("duplicate"):
            assert "sec_0" not in receipt["values"]
            assert receipt["questions"]["sec_0"] == "duplicate"


async def test_boolean_zero_is_not_an_explicit_veto(monkeypatch):
    r = await _korean(monkeypatch, "duplicate_bool")
    assert "answer_issues" in r["execution"]["api_errors"]
    assert "section_answer_not_applied" not in r["execution"]["api_errors"]
    assert not r["runs"][0]["rows"][0]["api"]["receipts"][-1].get("vetoes")


@pytest.mark.parametrize("fault", ["doc_choice_0", "doc_score_0", "req_dir", "doc_stance_0"])
async def test_refusal_is_not_a_missing_or_misapplied_answer(monkeypatch, fault):
    r = await _korean(monkeypatch, fault)
    assert r["execution"]["api_errors"] == {"refusal": 2}
    assert r["decision_refusals"] == 2 and not r["execution"]["complete"]
    assert all(batch["without_api_issues"]["cases"] == 0 for batch in r["runs"])
    if fault in {"doc_choice_0", "doc_score_0"}:
        assert r["execution"]["document_requests"] == {"refused": 2}
        assert r["execution"]["stance_requests"] == {"valid_without_projection": 2}


async def test_refused_optional_answer_does_not_excuse_lost_document(monkeypatch):
    r = await _korean(monkeypatch, "doc_stance_0", "drop_projection")
    assert r["execution"]["api_errors"]["document_answer_not_applied"] == 2


async def test_unsaved_html_has_no_authority_for_a_claimed_merge(monkeypatch):
    r = await _korean(monkeypatch, "", "invent_merge")
    assert not r["execution"]["complete"]
    assert r["audit"]["problems"]["merged_source_unverified"] == 2
    assert not r["audit"]["source_passages"] and not r["audit"]["supported_matches"]


class _Book:
    def __init__(self):
        self.raw = make_epub(chapters=301, texts=[
            "<p>2024년 성인 방문객 수가 65명입니다. 별자리 자료집에는 다른 기록이 있습니다.</p>",
            *(["<p>참여 안내입니다.</p>"] * 299),
            "<p>이후 행사는 휴관일에 열리지 않습니다.</p>",
        ])

    async def fetch(self, url, **kwargs):
        assert url == URL
        return FetchResult(url, self.raw, "application/epub+zip", 200, {}, len(self.raw), len(self.raw))

    async def aclose(self):
        pass


@pytest.mark.parametrize("damaged_read", [False, True])
async def test_real_epub_merge_retires_only_the_old_model_judgment(tmp_path, damaged_read):
    book = _Book()
    cfg = Settings(db_path=tmp_path / "book.db", document_root=tmp_path / "docs", browser=False,
                   keep_originals="documents", decisions_api="on", openai_api_key="local-only")
    service = CrawlerService(cfg, fetcher=book, decision_transport=_reply, allow_local_files=False)
    observer = decisions.DecisionObserver()
    observer.attach(service.decision_reranker, service=service)
    try:
        await service.parse_document(URL, chapters="301")
        read = service.read_archive
        if damaged_read:
            service.read_archive = lambda **kw: read(**kw) | {"markdown": "다른 판본"}
        result = await service.research_web(QUERY, urls=[URL], save_to_archive=True, ttl_hours=0,
                                            max_chars_per_section=500)
        page, = result["pages"]
        section, = result["sections"]
        stored = service.archive.get_stored(URL, 10**12)
        assert len(stored["chapter_index"]) == 301
        assert service.originals.read(stored["original"]) == book.raw
        assert read(**section["read_archive_hint"])["markdown"].startswith(section["text"])
    finally:
        await service.aclose()

    alignment = page["intent_alignment"]
    previous = alignment["previous_decision_alignment"]
    assert alignment["decision_unassessed"] and "decision_alignment" not in alignment
    usage = observer.assess(result, cfg.decisions_model)
    revision = usage["revisions"][URL]
    assert revision["document_sha256"] == previous["content_sha256"]
    assert revision["passage_sha256"] == page["content_sha256"] != previous["content_sha256"]
    assert revision["raw_sha256"] == sha256(book.raw).hexdigest()
    assert revision["verified"] is not damaged_read
    assert usage["stages"][-1]["input_verified"] is not damaged_read
    # The scale fixture generator itself does not serve books. Verify the
    # archive-backed observer and grade directly on the returned product data.
    doc = dict(normalized_url=URL, content_sha256=page["content_sha256"], raw_sha256=page["raw_sha256"],
               previous_decision=previous, decision_unassessed=True, revision=revision, problems=[],
               label="relevant", normalized=dict(unverified_excerpt=False), section_decisions=[
                   dict(char_range=section["char_range"],
                        decision_probability=section["intent_alignment"]["decision_probability"])])
    decisions.check_projections([doc], usage)
    reasons = []
    handoff = result["intent_diagnostics"]["caller_handoff"]
    assert handoff["evidence_counts"]["source_passages"] == 1
    evidence_counts = audit._handoff(result, handoff, [doc], reasons)
    if damaged_read:
        assert "merged_source_unverified" in reasons and "decision_source_unverified" in usage["problems"]
        assert evidence_counts["source_passages"] == 0
        return
    assert not reasons and not usage["problems"] and evidence_counts["source_passages"] == 1

    for mutation in ({"decision": previous}, {"previous_decision": previous | {"content_sha256": "f"*64}}):
        bad = deepcopy(usage)
        decisions.check_projections([doc | mutation], bad)
        assert "stale_document_decision" in bad["problems"]
    altered = deepcopy(usage)
    decisions.check_projections([doc | {"previous_decision": previous | {"choice": "unrelated"}}], altered)
    assert "changed_document_decision" in altered["problems"]
    reason = alignment["reason"]
    alignment["reason"] = "decision_semantic_alignment"
    assert audit._handoff(result, handoff, [doc], reasons)["source_passages"] == 0
    assert "page_grade" in reasons
    reasons.clear()
    alignment["reason"] = reason
    alignment["passage_condition_unbound"] = True
    assert audit._handoff(result, handoff, [doc], reasons)["source_passages"] == 0
    assert "handoff_counts" in reasons


@pytest.mark.parametrize("replacement", [MATCH + " 다음 행사는 휴관입니다.", MATCH.replace("65명", "56명")])
async def test_markdown_replacement_must_not_inherit_archive_or_source_credit(tmp_path, monkeypatch, replacement):
    path = tmp_path / "case.json"
    scale.write_json_atomic(path, {"queries": [
        dict(id="synthetic", query=QUERY, stratum="local", genre="unit", default_args={},
             candidates=[dict(url=URL, title="다온연구소 통계", markdown=MATCH, label="relevant")])]})
    save = CrawlerService._save_capture

    def inject(self, page, *, fetched_at):
        meta = dict(page["devdocs"], content_sha256=sha256(replacement.encode()).hexdigest())
        return save(self, dict(page, markdown=replacement, devdocs=meta), fetched_at=fetched_at)

    monkeypatch.setattr(CrawlerService, "_save_capture", inject)
    r = await scale.run_evaluation(spec_path=path, decisions_api=True, decision_transport=_reply)
    assert not r["execution"]["complete"] and r["invariants"]["offset_sha_errors"]
    assert r["invariants"]["archive_truthfulness_errors"] and not r["overall"]["relevant_in_sections"]
    assert "merged_source_unverified" in r["decision_api"]["problems"]
    assert "missing_document_decision" not in r["decision_api"]["problems"]
    assert "handoff_counts" not in r["cases"][0]["problems"]
    doc, = r["cases"][0]["documents"]
    assert doc["previous_decision"]["content_sha256"] == doc["content_sha256"]
    assert doc["returned_content_sha256"] != doc["content_sha256"]
    assert doc["revision"]["verified"] is False and "decision" not in doc
