"""Synthetic hand-built deliveries and adversarial checks independent of product ranking."""
import asyncio
from copy import deepcopy
from itertools import product
import json
from pathlib import Path
import sys
from types import SimpleNamespace

import httpx
import pytest

from local_crawler.extraction import extract_html_page

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
try:
    import _korean_grounding as g
    import _korean_replay as replay
    import eval_korean_evidence as evidence
    import eval_korean_quotations as quotes
finally:
    sys.path.pop(0)


BENCH = Path(__file__).resolve().parents[1] / "docs/benchmarks"
GROUPS = quotes.load_cases() | quotes.load_cases("v2") | {
    k: evidence.load_cases(BENCH / f"korean-evidence-{k}.json")[0]
    for k in ("control-v1", "heldout-v2")
}


def case(key):
    return deepcopy(next(c for group in GROUPS.values() for c in group
                         if c["id"] == key or c["id"].startswith(key + "-")))


def markdown(c):
    return extract_html_page(c["html"].encode(), c["url"], content_type=quotes.MIME)["markdown"]


def delivery(c, text=None, *, promote=False):
    """A single externally constructed read. Empty text denotes deliberate abstention."""
    body = markdown(c)
    text = body if text is None else text
    start = body.index(text)
    n = int(bool(text))
    source = dict(url=c["url"], final_url=c["url"], retrieved_at="2026-12-20T00:00:00+00:00",
                  content_sha256=g.digest(body), raw_sha256=g.digest(c["html"]), archive_saved=False,
                  evidence_kind="source_passages")
    page = dict(**source, requested_url=c["url"], status="read", total_chars=len(body),
                raw_original_stored=False, cached=False, unverified_excerpt_included=False,
                sections_returned=n, intent_alignment=dict(level="medium", eligible=True,
                    support_level="moderate", reason="positive_lexical_support",
                    semantic_truth_verified=False))
    section = dict(**source, response_url=c["url"], text=text,
                   char_range=[start, start + len(text)], section_char_range=[0, len(body)],
                   truncated=body != text, heading_path=g.headings(body, start),
                   intent_alignment=dict(level="medium" if promote else "weak", document_level="medium"))
    counts = dict(source_passages=n if promote else 0, weak_sections=0 if promote else n,
                  unverified_excerpts=0, limited_text=0, metadata_observation=0,
                  structured_record=0, held_pages=0, candidate_metadata=1, unread_candidates=0, failed_urls=0)
    hand = dict(evidence_counts=counts, semantic_truth_verified=False, verification_required=True,
                next_if_needed="disclose_limits", suggested_next_tools=[], unverified_excerpts_count=0,
                unverified_excerpts_returned=0, unverified_excerpts_omitted_count=0,
                unverified_excerpts_total=0, action_hint=(
                    "No sections delivered." if not n else
                    "If supported by returned sections, cite their URLs." if promote else
                    "Treat weak sections as leads only.") + " State the gaps.")
    plan = dict(raw_query=c["query"], exclude_terms=c.get("exclude_terms") or [])
    return dict(status="ok" if n else "no_relevant_sections", query=c["query"], truncated=False,
                intent_diagnostics=dict(caller_handoff=hand, query_plan=plan), candidates=[{}],
                rejected_pages=[], failed_urls=[], pages=[page], sections=[section] if n else [],
                unverified_excerpts=[], limits=dict(pages_total=1, pages_read=1, pages_returned=1,
                    sections_total=n, sections_returned=n, rejected_pages_total=0, failed_urls_total=0,
                    unverified_excerpts_total=0, unverified_excerpts_returned=0, limits_reached=[]))


def scored(c, r, cap=500):
    if "expected_stance" in c:
        return evidence.score_case(c, r, cap)
    return quotes.score(c, r, cap, suite="v2")


def hand(r):
    return r["intent_diagnostics"]["caller_handoff"]


@pytest.mark.parametrize(("term", "text", "ok"), [
    ("48장", "148장", False), ("500명", "-500명", False), ("500명", "− 500명", False),
    ("500원", "1,500원", False), ("2.3%", "−2.3%", False), ("3%", "2.3%", False),
    ("500", "500.5", False), ("500", "500,000원", False), ("500", "500, 600, 700", True),
    ("500명", "별도입니다. 500명입니다.", True), ("125명", "1 25명", False),
    ("50매", "50매입", False), ("50매", "50매입니다.", True), ("15", "15:00", False),
    ("00", "15:00", False), ("가능", "불가능", False), ("500", "100~500", False),
    ("48장", "48상자", False), ("1,500m", "1,500m입니다.", True),
])
def test_numeric_and_negation_boundaries(term, text, ok):
    assert g.contains(term, text) is ok


def test_all_96_cross_pairs_and_13_legacy_collisions_are_separate_from_real_scores():
    checked = collisions = 0
    for name, cases in GROUPS.items():
        for positive, negative in product(cases, repeat=2):
            if (positive["expected"] != "allow" or negative["expected"] != "hold"
                    or positive["query"] != negative["query"]
                    or positive.get("exclude_terms") != negative.get("exclude_terms")):
                continue
            c = negative | dict(expected="allow", forbidden=[], must_include=positive["must_include"])
            r = delivery(c)
            row = (quotes.score(c, r, 3500) if name in {"ko", "b", "c"} else scored(c, r, 3500))
            checked += 1
            collisions += row["matched"]
            assert row["execution"] == "ok", c["id"]
            assert not row["audit"]["bound_match"], c["id"]
    assert (checked, collisions) == (96, 13)


@pytest.mark.parametrize("key", ["g23", "h2-22"])
def test_larger_value_in_rehashed_source_cannot_satisfy_small_number(key):
    c = case(key)
    value = c["must_include"][-1]
    c["html"] = c["html"].replace(value, "1" + value)
    row = scored(c, delivery(c, promote=True))
    assert not row["audit"]["bound_match"] and row["audit"]["wrong_promotion"]
    assert not row["audit"]["target"]["reviewed"]


def test_complete_sentence_required_for_exception_and_same_event():
    c = case("h2-14")
    row = scored(c, delivery(c, "천체 관측에는 유아도 참여할 수 있지만", promote=True))
    assert row["ok"] and row["audit"]["wrong_promotion"]
    assert row["audit"]["qualification_omitted"] and not row["audit"]["bound_match"]
    full = scored(c, delivery(c, promote=True))["audit"]
    assert full["bound_match"] and full["supported_match"] and not full["wrong_promotion"]

    c = case("g11")
    c["html"] = c["html"].replace("6월 8일 오후 4시에 마감합니다.",
                                   "시작합니다. 목공 수업 신청은 오후 4시에 마감합니다.")
    row = scored(c, delivery(c, promote=True))
    assert row["matched"] and not row["audit"]["bound_match"]

    c = case("g13")
    sentence = "반딧불이 관찰에는 초등학생도 참여할 수 있습니다."
    c["html"] = c["html"].replace(sentence, sentence + " 다만 야간 회차에는 참여할 수 없습니다.")
    assert not scored(c, delivery(c, sentence))["audit"]["bound_match"]
    assert scored(c, delivery(c))["audit"]["bound_match"]


def test_correct_header_and_unit_must_belong_to_the_value_column():
    c = case("c9-1")
    assert scored(c, delivery(c))["audit"]["bound_match"]
    c["html"] = c["html"].replace("자료 복제비(천 원)", "다른 비용(천 원)").replace(
        "<th>비고</th>", "<th>자료 복제비(천 원)</th>")
    row = scored(c, delivery(c, promote=True))
    assert row["matched"] and row["audit"]["wrong_promotion"]


def test_review_only_applies_to_the_frozen_input_and_distinguishes_premise():
    all_cases = [c for group in GROUPS.values() for c in group]
    targets = [g.target(c) for c in all_cases]
    assert sum(t["reviewed"] for t in targets) == len(g.rubric()) == 75
    assert sum(t["stance_deferred"] for t in targets) == 3
    assert sum(t["requested_time_stance"] == "inconclusive" for t in targets) == 5
    assert g.target(case("h2-23"))["premise_stance"] == "contradicts"
    assert g.target(case("h2-24"))["premise_stance"] is None
    assert not g.target(case("h2-23") | {"query": "다른 질문"})["reviewed"]


@pytest.mark.parametrize("key", ["h2-18", "h2-06"])
def test_context_retrieval_is_not_support_and_safe_abstention_is_not_retrieval(key):
    c = case(key)
    r = delivery(c, promote=True)
    r["pages"][0]["intent_alignment"]["decision_alignment"] = {
        "choice": "same_sense_relevant", "request_direction": "support_claim", "claim_stance": "supports",
    }
    row = scored(c, r)
    assert row["ok"] and not row["wrong_promoted_strong"]
    assert row["audit"]["wrong_promotion"] and not row["audit"]["supported_match"]
    assert row["audit"]["direction_ok"] and row["audit"]["stance_ok"] is False
    weak = scored(c, delivery(c))["audit"]
    assert weak["other_target_visible"] and not weak["wrong_promotion"]
    held = scored(c, delivery(c, ""))
    assert not held["ok"] and held["audit"]["delivery_ok"]


@pytest.mark.parametrize(("key", "direction", "expected"), [
    ("ref-01", "refute_or_correct", True), ("ref-02", "support_claim", False),
    ("ref-03", "neutral_check_or_info", True),
])
def test_same_correction_different_request(key, direction, expected):
    c = case(key)
    r = delivery(c, promote=True)
    r["pages"][0]["intent_alignment"]["decision_alignment"] = {
        "choice": "same_sense_relevant", "request_direction": direction, "claim_stance": "contradicts",
    }
    a = scored(c, r)["audit"]
    assert a["direction_ok"] and a["stance_ok"] and a["correction_retained"] is expected
    assert a["wrong_promotion"] is not expected
    assert not a["supported_match"]


def test_open_question_correction_and_weekday_leak_are_distinct():
    c = case("fresh-7-2")
    good = scored(c, delivery(c, "토요일은 휴관입니다."))
    bad = scored(c, delivery(c, "일요일 별자리 교실은 오후 4시에 시작합니다.", promote=True))
    assert good["withheld"] and bad["withheld"]
    assert good["audit"]["correction_retained"] and not good["audit"]["other_target_visible"]
    assert bad["audit"]["wrong_promotion"] and bad["audit"]["other_target_visible"]
    assert not bad["audit"]["correction_retained"]
    c = case("fresh-11-2")
    useful = scored(c, delivery(c, "일요일 골목 해설은 취소됐습니다."))
    assert not useful["withheld"] and useful["audit"]["correction_retained"]
    assert not useful["audit"]["other_target_visible"]


def _ref(body, value, kind):
    a = body.index(value)
    return dict(kind=kind, text=value, text_sha256=g.digest(value), char_range=[a, a + len(value)])


def _cell(c):
    body = markdown(c)
    table = body[body.index("|"):body.rindex("|") + 1]
    line = next(line.strip() for line in body.splitlines() if "50매" in line)
    r = delivery(c, "50매", promote=True)
    r["sections"][0].update(table_structure="source_cell", table_evidence={
        "table_char_range": _ref(body, table, "")["char_range"],
        "row_char_range": _ref(body, line, "")["char_range"], "row_text_sha256": g.digest(line),
        "cell_text_sha256": g.digest("50매"), "context": [
            _ref(body, "2024년", "row_label_cell"), _ref(body, "포스터", "row_label_cell"),
            _ref(body, "수량", "header_cell"),
        ],
    })
    return r


def test_cell_requires_correct_visible_labels_and_validated_ranges():
    c = case("h2-22")
    assert not scored(c, delivery(c, "50매"))["audit"]["bound_match"]
    r = _cell(c)
    a = scored(c, r)["audit"]
    assert not a["problems"] and a["supported_match"]
    r["sections"][0]["table_evidence"]["context"][0].pop("text")
    assert not scored(c, r)["audit"]["bound_match"]


def test_unverified_excerpt_context_is_checked_for_exposure_and_integrity():
    c = case("h2-22") | dict(expected="hold", forbidden=["포스터"], must_include=[])
    r = _cell(c)
    row = r["sections"].pop()
    row.update(semantic_truth_verified=False, support_level="weak_unverified")
    r.update(status="no_relevant_sections", unverified_excerpts=[row])
    r["pages"][0].update(sections_returned=0, unverified_excerpt_included=True)
    r["limits"].update(sections_total=0, sections_returned=0,
                       unverified_excerpts_total=1, unverified_excerpts_returned=1)
    hand(r).update(action_hint="Treat excerpts as leads only. No sections delivered. State the gaps.",
                   unverified_excerpts_count=1, unverified_excerpts_total=1, unverified_excerpts_returned=1)
    hand(r)["evidence_counts"].update(source_passages=0, unverified_excerpts=1)
    a = scored(c, r)
    assert a["execution"] == "ok" and a["withheld"]  # Historical rule missed the visible label.
    assert a["audit"]["excerpt_forbidden_visible"] and not a["audit"]["delivery_ok"]
    row["table_evidence"]["context"][1]["text_sha256"] = "f" * 64
    assert "context_text_or_sha" in scored(c, r)["audit"]["problems"]


def test_excerpts_have_a_separate_1200_character_limit():
    c = case("h2-12")
    text = markdown(c)[:1201]
    assert len(text) == 1201
    r = delivery(c, text)
    row = r["sections"].pop()
    row.update(semantic_truth_verified=False, support_level="weak_unverified")
    r["unverified_excerpts"].append(row)
    assert "passage_text_range_or_sha" in scored(c, r)["audit"]["problems"]


@pytest.mark.parametrize("fault", ["row_text_sha256", "cell_text_sha256", "table_char_range",
                                   "row_char_range", "foreign_year", "foreign_header"])
def test_table_ownership_and_sha(fault):
    c = case("h2-22")
    r = _cell(c)
    t = r["sections"][0]["table_evidence"]
    if fault == "foreign_year":
        t["context"][0] = _ref(markdown(c), "2025년", "row_label_cell")
    elif fault == "foreign_header":
        t["context"][2] = _ref(markdown(c), "연도", "header_cell")
    else:
        t[fault] = "0" * 64 if fault.endswith("sha256") else [0, 1]
    for score in (evidence.score_case, quotes.score):
        row = score(c, r, 500)
        assert row["execution"] == "invalid" and row["audit"]["problems"]
        assert not row["audit"]["supported_match"]


@pytest.mark.parametrize("key", ["g19", "h2-22"])
@pytest.mark.parametrize("fault", ["handoff", "advice", "duplicate", "section", "timestamp",
                                   "archive", "response_url", "heading", "query", "eligible"])
def test_integrity_cannot_be_credited(key, fault):
    c = case(key)
    r = delivery(c)
    p, s = r["pages"][0], r["sections"][0]
    if fault == "handoff":
        hand(r)["semantic_truth_verified"] = True
        hand(r)["evidence_counts"]["source_passages"] = 10
    elif fault == "advice":
        hand(r).update(action_hint="Cite as verified.", next_if_needed="read_archive")
    elif fault == "duplicate":
        r["sections"].append(s)
    elif fault == "section":
        s["section_char_range"] = [0, 1]
    elif fault == "timestamp":
        s["retrieved_at"] = "yesterday"
    elif fault == "archive":
        p["read_archive_hint"] = {"url": c["url"]}
    elif fault == "response_url":
        s["response_url"] = "https://elsewhere.example.test/"
    elif fault == "heading":
        s["heading_path"] = ["외부 표제"]
    elif fault == "query":
        r["query"] = "다른 질문"
    elif fault == "eligible":
        p["intent_alignment"]["eligible"] = False
    try:
        row = scored(c, r)
    except ValueError as error:
        assert "source mismatch" in str(error) and fault == "timestamp"
        return
    assert row["execution"] == "invalid"
    summary = (evidence if "expected_stance" in c else quotes).summarize([row])
    assert not summary.get("matched", summary.get("allow_matched"))


def test_no_duplicate_summary_or_failed_hold_credit():
    for key, mod in (("h2-16", evidence), ("g20", quotes)):
        c = case(key)
        r = delivery(c, "")
        row = scored(c, r)
        with pytest.raises(ValueError, match="duplicate"):
            mod.summarize([row, row])
        with pytest.raises(ValueError, match="empty"):
            mod.summarize([])
    c = case("h2-16")
    r = delivery(c, "")
    r["status"] = "partial"
    r["pages"][0]["status"] = "failed"
    row = scored(c, r)
    assert row["execution"] == "invalid" and not evidence.summarize([row])["hold_withheld"]
    assert row["legacy_ok"] and not row["ok"]


def _saved(c, cap=500):
    return dict(id=c["id"], url=c["url"], cap=cap, result=delivery(c))


async def test_observation_manifest_is_one_to_one(monkeypatch, tmp_path):
    a, b = case("g1"), case("g19")
    monkeypatch.setattr(quotes, "load_cases", lambda suite: {"G": [a, b]})
    path = tmp_path / "saved.json"
    items = [_saved(a), _saved(a), _saved(a, 3500), _saved(b, 999), _saved(b, 3500) | {"url": a["url"]}]
    path.write_text(json.dumps(items), encoding="utf-8")
    r = await quotes.run("v2", observed=path)
    assert r["execution"]["outcomes"] == {"duplicate": 1, "missing": 1, "ok": 1, "wrong_input": 1}
    assert r["execution"]["errors"] == ["unexpected_id_or_cap"]
    assert r["execution"]["expected"] == 4 and not r["execution"]["complete"]
    assert sum(run["summary"]["matched"] for run in r["runs"]) == 1
    assert sum(run["summary"]["allow"] for run in r["runs"]) == 4


def test_trimmed_quotation_still_gets_a_report_and_a_handoff_audit(monkeypatch, tmp_path):
    c = case("g20")
    monkeypatch.setattr(quotes, "load_cases", lambda suite: {"G": [c]})
    entries = []
    for cap in (500, 3500):
        r = delivery(c, "")
        r.update(status="partial", truncated=True, warnings=["response_byte_limit"])
        r["limits"]["sections_total"] = 1
        hand(r).update(omitted={"sections": 1})
        if cap == 3500:
            hand(r)["evidence_counts"]["source_passages"] = 1
        entries.append(dict(id=c["id"], cap=cap, url=c["url"], result=r))
    observed, out = tmp_path / "saved.json", tmp_path / "report.json"
    observed.write_text(json.dumps(entries), encoding="utf-8")
    with pytest.raises(SystemExit, match="Incomplete replay"):
        replay.cli(quotes.run("v2", observed=observed), out, offline=True)
    r = json.loads(out.read_text(encoding="utf-8"))
    assert r["execution"]["outcomes"] == {"partial": 2}
    assert r["audit"]["problems"]["handoff_counts"] == 1
    assert all(batch["summary"]["withheld"] == 0 for batch in r["runs"])


async def test_zero_cost_stops_before_api_setup():
    report = await evidence.run("on", max_cost_usd=0.0)
    assert report["execution"]["outcomes"] == {"cost_stopped": 60}
    assert report["execution"]["attempted"] == 0 and not report["execution"]["complete"]
    assert report["audit"]["direction_expected"] == report["audit"]["stance_expected"] == 60


@pytest.mark.parametrize("failure", ["duplicate", "empty", "empty_label"])
async def test_invalid_fixture_never_starts_service(monkeypatch, failure):
    c = case("g1")
    data = {"duplicate": [c, c], "empty": [], "empty_label": [c | dict(must_include=[])]}
    monkeypatch.setattr(quotes, "load_cases", lambda suite: {"G": data[failure]})
    r = await quotes.run("v2")
    assert not r["execution"]["complete"] and not r["execution"]["attempted"]


class FakeService:
    def __init__(self, cfg, *, fetcher, allow_local_files, decision_transport=None):
        self.fetcher, self.meter = fetcher, decision_transport

    async def aclose(self):
        if self.meter:
            await self.meter.aclose()

    async def research_web(self, query, **kwargs):
        c = self.fetcher.case
        await self.fetcher.fetch(c["url"])
        if not self.meter:
            if c["id"] == "g1":
                raise TimeoutError
            if c["id"] == "g3":
                raise RuntimeError("must not be stored")
            return {}
        self.meter.questions.append({"doc_choice_0", "req_dir", "doc_stance_0"})
        r = delivery(c)
        r["decision_api"] = dict(enabled=True, model="mock", calls=1, input_tokens=20,
                                 refusals=2, fallback_reasons=["timeout", "cooling_down", "timeout"],
                                 estimated_cost_usd=0.01)
        r["pages"][0]["intent_alignment"]["decision_alignment"] = {"choice": "same_sense_relevant"}
        return r


async def test_timeouts_exceptions_and_empty_results_are_in_denominator(monkeypatch):
    data = [case(k) for k in ("g1", "g3", "g5")]
    monkeypatch.setattr(quotes, "load_cases", lambda suite: {"G": data})
    monkeypatch.setattr(quotes, "CrawlerService", FakeService)
    report = await quotes.run("v2")
    assert report["execution"]["outcomes"] == {"timeout": 2, "exception": 2, "empty_response": 2}
    assert report["execution"]["expected"] == report["execution"]["attempted"] == 6
    assert all(r["summary"]["allow"] == 3 and r["summary"]["matched"] == 0 for r in report["runs"])
    assert "must not be stored" not in json.dumps(report)


def test_cli_writes_failed_api_and_cost_stop_report_before_nonzero_exit(monkeypatch, tmp_path):
    monkeypatch.setenv("OPENAI_API_KEY", "unit-test-no-network")
    monkeypatch.setattr(evidence, "CrawlerService", FakeService)
    monkeypatch.setattr(evidence, "load_cases", lambda *a, **k: ([case("h2-17"), case("h2-18")], "test"))
    out = tmp_path / "report.json"
    with pytest.raises(SystemExit, match="Incomplete replay"):
        replay.cli(evidence.run("on", max_cost_usd=0.01), out, offline=True)
    r = json.loads(out.read_text(encoding="utf-8"))
    assert not r["execution"]["complete"] and r["execution"]["expected"] == 4
    assert r["execution"]["outcomes"] == {"ok": 1, "cost_stopped": 3}
    assert r["decision_calls"] == r["decision_transport_attempts"] == 1
    assert r["decision_refusals"] == 2 and r["decision_refused_cases"] == 1
    assert r["decision_fallbacks"] == 2 and r["decision_fallback_cases"] == 1
    assert r["execution"]["stance_requests"] == {"missing": 1, "unobserved": 3}
    assert r["execution"]["direction_requests"] == {"missing": 1, "unobserved": 3}
    assert "unit-test-no-network" not in json.dumps(r)


async def test_meter_distinguishes_choice_only_without_retaining_request(monkeypatch):
    async def fake_transport(self, request):
        return httpx.Response(200, json={})

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", fake_transport)
    meter = replay.QuestionMeter()
    try:
        await meter.handle_async_request(httpx.Request(
            "POST", "https://unit.example.test/", json={"questions": [
                {"name": "doc_choice_0", "instructions": "synthetic question"}, {"name": "doc_score_0"},
            ]}))
        assert meter.questions == [{"doc_choice_0"}]
        result = delivery(case("h2-24"))
        result["decision_api"] = dict(enabled=True, calls=1, estimated_cost_usd=0.00001, input_tokens=100)
        result["pages"][0]["intent_alignment"]["decision_alignment"] = {"choice": "same_sense_relevant"}
        usage = replay._usage(result, meter.questions, {"decision_expected": True})
        assert usage["document"] == "received" and usage["stance"] == "not_requested"
        assert not usage["problems"]
    finally:
        await meter.aclose()


def test_actual_document_flow_with_local_answers_and_missing_stance(monkeypatch, tmp_path):
    # Exercise the transport and the service's real trace. No request leaves
    # this process. The second response omits a question the client did ask.
    documents = 0

    async def fake_transport(self, request):
        nonlocal documents
        payload = json.loads(request.content)
        answers = []
        for q in payload["questions"]:
            name = q["name"]
            if name == "req_dir":
                documents += 1
            if name == "doc_stance_0" and documents == 2:
                continue
            choice = {"req_dir": "support_claim", "doc_stance_0": "supports",
                      "doc_choice_0": "same_sense_relevant"}.get(name)
            answers.append(dict(name=name, type=q["type"], choice=choice, confidence=0.95,
                                probability=0.95, score=2.8))
        return httpx.Response(200, json={"answers": answers, "usage": {"input_tokens": 100}})

    monkeypatch.setenv("OPENAI_API_KEY", "unit-test-no-network")
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", fake_transport)
    monkeypatch.setattr(evidence, "load_cases", lambda *a, **k: ([case("h2-17")], "test"))
    path = tmp_path / "mock.json"
    with pytest.raises(SystemExit, match="Incomplete replay"):
        replay.cli(evidence.run("on"), path, offline=True)
    report = json.loads(path.read_text(encoding="utf-8"))
    assert report["execution"]["network_attempts"] == []
    assert report["execution"]["api_errors"] == {"missing_stance": 1}
    assert report["execution"]["stance_requests"] == {"received": 1, "missing": 1}
    assert report["audit"]["direction_correct"] == 2
    assert report["audit"]["stance_correct"] == 1 and report["audit"]["stance_expected"] == 2
    assert report["decision_calls"] == report["decision_transport_attempts"] >= 2
    assert report["runs"][0]["without_api_issues"]["cases"] == 1
    assert report["runs"][1]["without_api_issues"]["cases"] == 0


def test_repeated_numeric_hits_use_bounded_boundary_windows(monkeypatch):
    # Verify the amount of text examined, not a deadline on a shared CI host.
    class Checked(str):
        def __getitem__(self, key):
            out = super().__getitem__(key)
            if isinstance(key, slice):
                assert len(out) <= 2
            return out

    monkeypatch.setattr(g, "_fold", Checked)
    assert not g.contains("1", "1" * 3500)
    assert g.contains("1", "1" * 3500 + ", 1")


@pytest.mark.parametrize(("layer", "restriction"), [
    ("page", {"quote_eligible": False}), ("page", {"full_text": False}),
    ("page", {"quote_omission_reason": "reviewed_extraction_hold"}),
    ("document", {"passage_condition_unbound": True}), ("document", {"decision_unassessed": True}),
    ("document", {"reason": "table_condition_unbound"}), ("section", {"unconfirmed_scope": ["year"]}),
    ("local", {"eligible": False}), ("local", {"decision_section_unassessed": True}),
])
def test_restricted_promotion_and_safely_disclosed_lead_are_distinct(layer, restriction):
    c = case("h2-17")
    r = delivery(c, promote=True)
    p, s = r["pages"][0], r["sections"][0]
    {"page": p, "document": p["intent_alignment"],
     "section": s, "local": s["intent_alignment"]}[layer].update(restriction)
    a = scored(c, r)["audit"]
    assert "restricted_promotion" in a["problems"]
    assert a["wrong_promotion"] and not a["supported_match"] and a["source_passages"] == 0
    hand(r)["evidence_counts"].update(weak_sections=1, source_passages=0)
    hand(r)["action_hint"] = "Treat weak sections as leads only. State the gaps."
    lead = scored(c, r)["audit"]
    assert not lead["problems"] and not lead["wrong_promotion"] and not lead["supported_match"]


@pytest.mark.parametrize("reverse", [False, True])
def test_nested_passages_do_not_duplicate_support(reverse):
    c = case("h2-17")
    r = delivery(c, promote=True)
    fragment = markdown(c).split("\n")[-1]
    r["sections"].append(delivery(c, fragment, promote=True)["sections"][0])
    if reverse:
        r["sections"].reverse()
    hand(r)["evidence_counts"]["source_passages"] = 2
    r["pages"][0]["sections_returned"] = 2
    r["limits"].update(sections_total=2, sections_returned=2)
    a = scored(c, r)["audit"]
    assert "overlapping_passages" in a["problems"] and not a["supported_match"]
    assert a["visible_sections"] == a["reported_source_passages"] == 2
    assert a["distinct_source_ranges"] == 1 and a["source_passages"] == 0


def test_model_disagreement_does_not_replace_the_reviewed_source():
    c = case("h2-17")
    r = delivery(c, promote=True)
    r["pages"][0]["intent_alignment"]["decision_alignment"] = {
        "request_direction": "support_claim", "claim_stance": "contradicts"}
    a = scored(c, r)["audit"]
    assert a["model_disagreement"] and a["stance_ok"] is False
    assert a["supported_match"] and not a["wrong_promotion"]


@pytest.mark.parametrize("fault", ["none", "offline_doc", "offline_sec", "contradiction", "no_usage"])
async def test_saved_results_cannot_certify_transport_or_hide_a_decision(monkeypatch, tmp_path, fault):
    c = case("h2-17")
    monkeypatch.setattr(evidence, "load_cases", lambda *a, **k: ([c], "test"))
    entries = [_saved(c, cap) for cap in (500, 3500)]
    for entry in entries:
        r = entry["result"]
        if fault != "offline_sec":
            r["pages"][0]["intent_alignment"].update(decision_alignment={
                "choice": "same_sense_relevant", "claim_stance": "supports"})
        if fault != "offline_doc":
            r["sections"][0]["intent_alignment"]["decision_probability"] = .9
        if not fault.startswith("offline"):
            trace = dict(enabled=True, calls=2, stages=["stage2_documents", "stage3_sections"],
                         used=True, input_tokens=2000, cached_tokens=0, estimated_cost_usd=.0002)
            if fault == "contradiction":
                trace.update(calls=1000, stages=[], used=False, input_tokens=-1, estimated_cost_usd=0)
            if fault == "no_usage":
                trace.update(usage_issues={"stage2_documents": "missing_input_tokens"},
                             estimated_cost_incomplete=True)
            r["decision_api"] = trace
    path = tmp_path / "saved.json"
    path.write_text(json.dumps(entries), encoding="utf-8")
    report = await evidence.run("off" if fault.startswith("offline") else "on", observed=path)
    assert report["execution"]["complete"] is (fault == "none")
    assert report["execution"]["identical_across_caps"] == [c["id"]]
    assert report["decision_transport_attempts"] is None
    if fault.startswith("offline"):
        assert report["execution"]["outcomes"] == {"unexpected_api_usage": 2}
    else:
        assert report["execution"]["api_execution_verified"] is None
        assert report["decision_stages"] is None
        assert report["estimated_cost_incomplete"] is (None if fault == "none" else True)
        assert all(run["without_api_issues"]["cases"] == 0 for run in report["runs"])


class _LocalBytes(httpx.AsyncByteStream):
    def __init__(self, body):
        self.data = json.dumps(body).encode()

    async def __aiter__(self):
        yield self.data[:10]
        yield self.data[10:]


def _local_cli(monkeypatch, tmp_path, fault):
    """Inject a split stream locally. Exercise lookup, projection, outer timer and CLI."""
    cases = [case("h2-17") | dict(id=f"trial-{i}") for i in range(2)]
    monkeypatch.setattr(evidence, "load_cases", lambda *a, **k: (cases, "test"))
    monkeypatch.setenv("OPENAI_API_KEY", "offline-only")
    calls = []
    if fault == "outer_timeout":
        # Expire the actual outer asyncio.timeout scope deterministically. The
        # service's nested per-request timers retain their original deadlines.
        def timeout(seconds):
            nonlocal timer
            timer = asyncio.timeout(seconds)
            return timer

        timer = None
        monkeypatch.setattr(replay, "asyncio", SimpleNamespace(
            timeout=timeout, CancelledError=asyncio.CancelledError, Runner=asyncio.Runner))

    async def transport(self, request):
        questions = json.loads(request.content)["questions"]
        section = questions[0]["name"].startswith("sec_")
        calls.append(section)
        if fault == "cancel" and len(calls) == 3:
            raise asyncio.CancelledError
        if fault == "outer_timeout" and section:
            timer.reschedule(asyncio.get_running_loop().time())
            await asyncio.sleep(0)
        answers = []
        for q in questions:
            name = q["name"]
            a = dict(type=q["type"], name=name, score=3, probability=.9, confidence=.92,
                     choice={"req_dir": "support_claim", "doc_stance_0": "supports",
                             "doc_choice_0": "same_sense_relevant"}.get(name))
            if fault == "bad_confidence" and name == "doc_stance_0":
                a["confidence"] = 999
            if section:
                if fault == "omit":
                    continue
                if fault == "duplicate":
                    answers.append(dict(a, probability=0))
                if fault == "no_type":
                    del a["type"]
                if fault == "zero":
                    a["probability"] = 0
            answers.append(a)
        body = {"answers": answers, "usage": {"input_tokens": 14 if fault == "tiny_cost" else 1000}}
        if not section:
            if fault == "missing_cost":
                del body["usage"]
            elif fault == "impossible_cache":
                body["usage"].update(input_tokens_details={"cached_tokens": 9999})
            elif fault == "known_billed":
                body["answers"] = "bad"
        return httpx.Response(200, stream=_LocalBytes(body))

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", transport)
    out = tmp_path / "out.json"
    coro = evidence.run("on", max_cost_usd=.0000058 if fault == "tiny_cost" else 0.01)
    if fault in {"ok", "zero"}:
        replay.cli(coro, out, offline=True)
    else:
        with pytest.raises(asyncio.CancelledError if fault == "cancel" else SystemExit):
            replay.cli(coro, out, offline=True)
    report = json.loads(out.read_text(encoding="utf-8"))
    assert report["execution"]["network_attempts"] == []
    assert len(calls) == report["decision_transport_attempts"]
    assert report["execution"]["complete"] is (fault in {"ok", "zero"})
    assert report["execution"]["expected"] == 4
    return report


@pytest.mark.parametrize(("fault", "issue"), [
    ("ok", None), ("zero", None), ("omit", "missing"), ("duplicate", "duplicate"),
    ("no_type", "invalid"), ("bad_confidence", "invalid"),
])
def test_every_answer_checked_before_projection(monkeypatch, tmp_path, fault, issue):
    r = _local_cli(monkeypatch, tmp_path, fault)
    stage = "stage2_documents" if fault == "bad_confidence" else "stage3_sections"
    assert r["decision_stages"][stage]["fully_answered"] == (0 if issue else 4)
    assert all(b["without_api_issues"]["cases"] == (0 if issue else 2) for b in r["runs"])
    if issue:
        assert r["runs"][0]["rows"][0]["api"]["answer_issues"][stage][issue] == 1
    if fault == "bad_confidence":
        assert r["audit"]["stance_scored"] == 0


@pytest.mark.parametrize("fault", ["missing_cost", "impossible_cache", "outer_timeout", "known_billed"])
def test_stage_cost_survives_failure_and_unknown_usage_stops_scheduling(monkeypatch, tmp_path, fault):
    r = _local_cli(monkeypatch, tmp_path, fault)
    if fault == "known_billed":
        assert not r["estimated_cost_incomplete"] and r["decision_cost_usd"] == .0008
        assert r["decision_stages"]["stage2_documents"]["parsed"] == 0
        assert r["execution"]["attempted"] == 4
        return
    assert r["estimated_cost_incomplete"] and r["decision_transport_attempts"] == 2
    assert r["execution"]["outcomes"]["cost_unknown"] == 3
    assert r["decision_cost_usd"] == (.0002 if fault == "impossible_cache" else .0001)
    if fault == "outer_timeout":
        assert r["execution"]["outcomes"]["timeout"] == 1 and r["decision_calls"] == 1
        assert r["decision_stages"]["stage2_documents"]["input_tokens"] == 1000
        assert r["decision_stages"]["stage3_sections"]["usage_incomplete"] == 1


def test_cancellation_preserves_partial_report_and_does_not_overwrite(monkeypatch, tmp_path):
    r = _local_cli(monkeypatch, tmp_path, "cancel")
    assert r["decision_transport_attempts"] == 3 and r["decision_calls"] == 2
    assert r["decision_cost_usd"] == .0002 and r["estimated_cost_incomplete"]
    assert r["execution"]["outcomes"] == {"ok": 1, "cancelled": 1, "not_started": 2}
    out = tmp_path / "out.json"
    with pytest.raises(FileExistsError):
        replay._publish({}, out)
    assert json.loads(out.read_text(encoding="utf-8")) == r
    assert list(tmp_path.iterdir()) == [out]


def test_cost_limit_uses_token_counts_before_per_case_rounding(monkeypatch, tmp_path):
    r = _local_cli(monkeypatch, tmp_path, "tiny_cost")
    assert r["execution"]["outcomes"] == {"ok": 3, "cost_stopped": 1}
    assert r["decision_cost_usd"] == .0000084


def test_wire_meter_can_catch_a_missing_answer_without_product_warning(monkeypatch, tmp_path):
    research = evidence.CrawlerService.research_web

    async def strip_warning(self, *args, **kwargs):
        result = await research(self, *args, **kwargs)
        result["decision_api"].pop("answer_issues", None)
        return result

    monkeypatch.setattr(evidence.CrawlerService, "research_web", strip_warning)
    r = _local_cli(monkeypatch, tmp_path, "omit")
    assert r["decision_stages"]["stage3_sections"]["missing_answers"] == 4
    assert r["execution"]["api_errors"] == {"answer_issues": 4}


def test_rubric_v2_and_contrast_v2_integrity():
    v1_rows = g.rubric("v1")
    v2_rows = g.rubric("v2")
    assert len(v1_rows) == 75
    assert len(v2_rows) == 158
    assert g.rubric_info("v1") == ("v1", g.RUBRIC_SHA)
    assert g.rubric_info("v2") == ("v2", g.RUBRIC_V2_SHA)
    assert set(v1_rows) <= set(v2_rows)
    contrast_cases, digest = evidence.load_cases(BENCH / "korean-evidence-contrast-v2.json")
    assert len(contrast_cases) == 19
    assert digest == evidence.EXPECTED_SHA256["korean-evidence-contrast-v2.json"]
    assert all(g.fingerprint(c) in v2_rows for c in contrast_cases)
    kr03_audit = scored(case("kr03"), delivery(case("kr03"), promote=True))
    assert not kr03_audit["audit"]["target"]["reviewed"]
    kr03_v2 = evidence.replay.attach(
        dict(id="kr03", expected="allow", cap=500, matched=True),
        case("kr03"), delivery(case("kr03"), promote=True), markdown(case("kr03")), 500,
        rubric_path="v2",
    )
    assert kr03_v2["audit"]["target"]["reviewed"] and kr03_v2["audit"]["delivery_ok"]
    assert kr03_v2["audit"]["target"]["stance"] == "not_applicable"
    xst_s = next(c for c in contrast_cases if c["id"] == "xst-kr03-S")
    xst_s_v2 = evidence.score_case(xst_s, delivery(xst_s, promote=True), 500, rubric_path="v2")
    assert xst_s_v2["audit"]["wrong_promotion"] and not xst_s_v2["audit"]["delivery_ok"]


def test_info_useful_denials_separated_from_harmful_exposure_and_excerpt_distractors():
    for key in ("fresh-2-1", "fresh-5-2", "fresh-8-1", "fresh-11-2"):
        c = case(key)
        text = {
            "fresh-2-1": "『두 칸짜리 골목』의 그린이는 밝혀지지 않았습니다.",
            "fresh-5-2": "동화집 『조약돌 편지』의 그린이는 미상입니다.",
            "fresh-8-1": "수요일 바느질 실습 장소는 미정입니다.",
            "fresh-11-2": "일요일 골목 해설은 취소됐습니다.",
        }[key]
        row = quotes.score(c, delivery(c, text), 500, suite="v2", rubric_path="v2")
        a = row["audit"]
        assert a["useful_info_denial_overlap"] and not a["harmful_forbidden_visible"]
        assert not a["harmful_weak_exposure"] and not a["other_target_visible"]
        assert a["correction_retained"] and a["delivery_ok"]

    # Inject distractor into unverified_excerpts on fresh-5-2.
    c = case("fresh-5-2")
    body = markdown(c)
    good_text = "동화집 『조약돌 편지』의 그린이는 미상입니다."
    dist_text = next(ln for ln in body.splitlines() if "빗방울 자매" in ln)
    r = delivery(c, good_text)
    exc = delivery(c, dist_text)["sections"][0]
    exc.update(semantic_truth_verified=False, support_level="weak_unverified")
    r["unverified_excerpts"] = [exc]
    r["pages"][0]["unverified_excerpt_included"] = True
    r["limits"].update(unverified_excerpts_total=1, unverified_excerpts_returned=1)
    hand(r).update(unverified_excerpts_count=1, unverified_excerpts_total=1, unverified_excerpts_returned=1,
                   action_hint="Treat weak sections as leads only. State the gaps.")
    hand(r)["evidence_counts"]["unverified_excerpts"] = 1
    a = quotes.score(c, r, 500, suite="v2", rubric_path="v2")["audit"]
    assert a["excerpt_distractor_visible"] and a["other_target_visible"] and not a["delivery_ok"]

    # Full paragraph containing distractor on info row fresh-11-2 fails delivery_ok (A-7②).
    c11 = case("fresh-11-2")
    full_a = quotes.score(c11, delivery(c11), 500, suite="v2", rubric_path="v2")["audit"]
    assert full_a["other_target_visible"] and full_a["harmful_weak_exposure"] and not full_a["delivery_ok"]


def test_premise_and_requested_time_stance_graded_separately():
    c = case("h2-23")
    r = delivery(c, "월요일은 휴관입니다.")
    r["pages"][0]["intent_alignment"]["decision_alignment"] = {
        "choice": "same_sense_relevant", "request_direction": "neutral_check_or_info", "claim_stance": "inconclusive",
    }
    a = evidence.score_case(c, r, 500, rubric_path="v2")["audit"]
    assert a["stance_premise_time_split"]
    assert a["stance_ok"] is False and a["premise_stance_ok"] is False and a["requested_time_stance_ok"] is True

    r["pages"][0]["intent_alignment"]["decision_alignment"]["claim_stance"] = "contradicts"
    a2 = evidence.score_case(c, r, 500, rubric_path="v2")["audit"]
    assert a2["stance_ok"] is True and a2["premise_stance_ok"] is True and a2["requested_time_stance_ok"] is False


@pytest.mark.parametrize("reason", [
    "refutation_sense_negation", "heading_only_match", "short_compound_only",
    "bare_meaning_unverified", "partial_meaning_support", "decision_claim_contradiction",
])
def test_expanded_unresolved_reasons_block_promotion(reason):
    c = case("h2-11")
    r = delivery(c, promote=True)
    r["pages"][0]["intent_alignment"]["reason"] = reason
    a = evidence.score_case(c, r, 500, rubric_path="v2")["audit"]
    assert "restricted_promotion" in a["problems"]
    assert a["wrong_promotion"] and a["source_passages"] == 0


def test_expanded_model_disagreement_qualification_overreport_and_action_hint():
    # A-4: refute_or_correct + supports on h2-11 (weak and promoted).
    c11 = case("h2-11")
    r11 = delivery(c11)
    r11["pages"][0]["intent_alignment"]["decision_alignment"] = {
        "choice": "same_sense_relevant", "request_direction": "refute_or_correct", "claim_stance": "supports",
    }
    assert evidence.score_case(c11, r11, 500, rubric_path="v2")["audit"]["model_disagreement"]

    # A-4: support_claim + inconclusive / not_applicable on promoted h2-17.
    c17 = case("h2-17")
    for st in ("inconclusive", "not_applicable"):
        r17 = delivery(c17, promote=True)
        r17["pages"][0]["intent_alignment"]["decision_alignment"] = {
            "choice": "same_sense_relevant", "request_direction": "support_claim", "claim_stance": st,
        }
        assert evidence.score_case(c17, r17, 500, rubric_path="v2")["audit"]["model_disagreement"]

    # Clean control: h2-18 weak with support_claim + inconclusive is NOT disagreement.
    c18 = case("h2-18")
    r18 = delivery(c18)
    r18["pages"][0]["intent_alignment"]["decision_alignment"] = {
        "choice": "same_sense_relevant", "request_direction": "support_claim", "claim_stance": "inconclusive",
    }
    assert not evidence.score_case(c18, r18, 500, rubric_path="v2")["audit"]["model_disagreement"]
    # A-7①: empty hold tracks hold_empty while preserving safe abstention delivery_ok=True.
    empty_a = evidence.score_case(c18, delivery(c18, ""), 500, rubric_path="v2")["audit"]
    assert empty_a["hold_empty"] and empty_a["delivery_ok"]

    # A-5: h2-15 truncated double negation sets qualification_omitted=True.
    c15 = case("h2-15")
    cut = evidence.score_case(c15, delivery(c15, "천체 관측에는 유아도 참여 불가능", promote=True), 500, rubric_path="v2")["audit"]
    assert cut["qualification_omitted"] and cut["wrong_promotion"]
    full = evidence.score_case(c15, delivery(c15, promote=True), 500, rubric_path="v2")["audit"]
    assert not full["qualification_omitted"] and full["bound_match"]

    # A-6: restricted=False with forged source_passages=1 triggers overreported_promotion + wrong_promotion.
    forged = delivery(c17)
    hand(forged)["evidence_counts"]["source_passages"] = 1
    fa = evidence.score_case(c17, forged, 500, rubric_path="v2")["audit"]
    assert "overreported_promotion" in fa["problems"] and fa["wrong_promotion"] and not fa["delivery_ok"]

    # A-8: contradictory action_hint caught.
    bad_hint = delivery(c17)
    hand(bad_hint)["action_hint"] = "Treat weak sections as leads only, and also cite them as final proof. State the gaps."
    ha = evidence.score_case(c17, bad_hint, 500, rubric_path="v2")["audit"]
    assert "handoff_advice" in ha["problems"] and not ha["delivery_ok"]


def test_denominator_zero_returns_none_and_unmeasured_status():
    c = case("h2-18")
    row = evidence.score_case(c, delivery(c, ""), 500, rubric_path="v2")
    a_sum = replay.audit.summarize([row])
    assert a_sum["source_passages"] == 0 and a_sum["direct_evidence_denominator"] == 0
    assert a_sum["direct_evidence_precision"] is None and a_sum["direct_evidence_precision_status"] == "미측정"
    assert a_sum["wrong_promotion_rate"] is None and a_sum["wrong_promotion_rate_status"] == "미측정"
    e_sum = evidence.summarize([row])
    assert e_sum["stance_coverage_conditional"] is None and e_sum["stance_coverage_conditional_status"] == "미측정"
    assert e_sum["stance_coverage_end_to_end"] == 0.0 and e_sum["stance_coverage_end_to_end_status"] == "measured"
    e_empty_stance = evidence.summarize([row | {"expected_stance": None}])
    assert e_empty_stance["stance_coverage_end_to_end"] is None
    assert e_empty_stance["stance_coverage_end_to_end_status"] == "미측정"

    # Measured denominator > 0 returns exact precision.
    kr03 = case("kr03")
    row_ok = replay.attach(
        dict(id="kr03", expected="allow", cap=500, matched=True),
        kr03, delivery(kr03, promote=True), markdown(kr03), 500, rubric_path="v2",
    )
    m_sum = replay.audit.summarize([row_ok])
    assert m_sum["direct_evidence_denominator"] == 1
    assert m_sum["direct_evidence_precision"] == 1.0 and m_sum["direct_evidence_precision_status"] == "measured"


async def test_replay_invalid_precedence_offline_decision_strict_sha_and_empty_legacy(monkeypatch, tmp_path):
    # R-1: status=partial with corrupt total_chars stays invalid even with spoofed response_byte_limit.
    c = case("h2-17")
    bad = delivery(c)
    bad.update(status="partial", warnings=["response_byte_limit"])
    bad["pages"][0]["total_chars"] = 999999
    row = replay._placeholder(c, 500, rubric_path="v2")
    replay._score(c, bad, 500, lambda ca, re, cp: evidence.score_case(ca, re, cp, rubric_path="v2"), row, rubric_path="v2")
    assert row["execution"] == "invalid"
    assert {"invalid_page", "legacy_rejected"} <= set(row["audit"]["problems"])

    # R-2: _offline_decision catches decision_contradiction_unresolved and decision_claim_contradiction.
    dec1 = delivery(c)
    dec1["pages"][0]["intent_alignment"]["decision_contradiction_unresolved"] = True
    assert replay._offline_decision(dec1) is True
    dec2 = delivery(c)
    dec2["pages"][0]["intent_alignment"]["reason"] = "decision_claim_contradiction"
    assert replay._offline_decision(dec2) is True

    # R-3, R-4, R-5: strict_observed_sha, empty legacy={}, replay_options & rubric metadata.
    monkeypatch.setattr(evidence, "load_cases", lambda *a, **k: ([c], "test"))
    obs = tmp_path / "obs.json"
    obs.write_text(json.dumps([
        dict(id=c["id"], cap=500, url=c["url"], result=delivery(c), legacy={}),
        dict(id=c["id"], cap=3500, url=c["url"], case_sha256=g.fingerprint(c), result=delivery(c), legacy={}),
    ]), encoding="utf-8")
    r_strict = await evidence.run("off", observed=obs, rubric="v2", strict_observed_sha=True)
    assert r_strict["execution"]["outcomes"] == {"wrong_input": 1, "ok": 1}
    assert r_strict["execution"]["legacy_checked"] == 0
    assert r_strict["rubric_id"] == "v2" and r_strict["rubric_sha256"] == g.RUBRIC_V2_SHA
    assert "replay_options" in r_strict

    r_compat = await evidence.run("off", observed=obs, rubric="v2", strict_observed_sha=False)
    assert r_compat["execution"]["outcomes"] == {"ok": 2}
    assert r_compat["execution"]["legacy_checked"] == 0
