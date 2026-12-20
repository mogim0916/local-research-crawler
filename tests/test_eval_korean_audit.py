"""Synthetic hand-built deliveries and adversarial checks independent of product ranking."""
from copy import deepcopy
from itertools import product
import json
from pathlib import Path
import sys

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
