"""Check the offline scorer independently of the evolving product scores."""

import importlib.util
from hashlib import sha256
from pathlib import Path

import pytest

_spec = importlib.util.spec_from_file_location(
    "eval_korean_quotations", Path(__file__).resolve().parents[1] / "scripts/eval_korean_quotations.py"
)
bench = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(bench)


async def test_replay_and_scoring(monkeypatch):
    suites = bench.load_cases()
    assert {name: len(cases) for name, cases in suites.items()} == {"ko": 16, "b": 20, "c": 24}
    case = suites["ko"][0]
    monkeypatch.setattr(bench, "load_cases", lambda suite: {"ko": [case]})
    responses = []
    score = bench.score

    def capture(case, result, cap, *, suite):
        assert suite == "v1"
        responses.append(result)
        return score(case, result, cap)

    monkeypatch.setattr(bench, "score", capture)
    report = await bench.run()
    assert [run["cap"] for run in report["runs"]] == [500, 3500]
    assert all(run["summary"]["matched"] == 1 for run in report["runs"])
    result = responses[0]
    row = result["sections"][0]
    negative = case | dict(expected="hold", forbidden=case["must_include"], must_include=[])
    assert score(negative, result, 500)["section_hits"]
    weak = result | dict(sections=[], unverified_excerpts=[row])
    scored = score(negative, weak, 500)
    assert scored["excerpt_hits"] and not scored["section_hits"] and not scored["withheld"]
    assert not score(case, weak, 500)["matched"]
    with pytest.raises(ValueError, match="incomplete read"):
        score(negative, result | dict(pages=[], sections=[]), 500)
    with pytest.raises(ValueError, match="source mismatch"):
        score(negative, result | dict(sections=[row | dict(raw_sha256="wrong")]), 500)
    with pytest.raises(ValueError, match="passage mismatch"):
        score(case, result | dict(sections=[row | dict(char_range=[0, 1])]), 500)

    start, end = row["char_range"]
    mid = start + row["text"].index(case["must_include"][-1])
    split = [row | dict(char_range=[a, b], text=row["text"][a-start:b-start])
             for a, b in [(start, mid), (mid, end)]]
    assert not score(case, result | dict(sections=split), 500)["matched"]
    assert not score(case, result | dict(sections=split), 500, suite="v2")["matched"]

    spaced = "윤\t해 온"
    positive = case | dict(must_include=[spaced])
    negative = negative | dict(forbidden=[spaced])
    assert not score(positive, result, 500)["matched"]
    assert score(negative, result, 500)["withheld"]
    assert score(positive, result, 500, suite="v2")["matched"]
    assert not score(positive, weak, 500, suite="v2")["matched"]
    assert score(negative, result, 500, suite="v2")["section_hits"] == [spaced]
    assert score(negative, weak, 500, suite="v2")["excerpt_hits"] == [spaced]
    for flag in (dict(quote_eligible=False), dict(navigation_only=True)):
        excluded = result | dict(sections=[row | flag])
        assert not score(positive, excluded, 500, suite="v2")["matched"]
        assert not score(negative, excluded, 500, suite="v2")["withheld"]
    changed = row | dict(text=row["text"].replace(" ", "\t", 1))
    with pytest.raises(ValueError, match="passage mismatch"):
        score(negative, result | dict(unverified_excerpts=[changed]), 500, suite="v2")
    with pytest.raises(ValueError, match="source mismatch"):
        score(case, result | dict(sections=[row | dict(content_sha256="wrong")]), 500, suite="v2")

    # A visible table label counts as exposure but cannot complete a quotation.
    label = dict(text=split[1]["text"], char_range=split[1]["char_range"])
    label["text_sha256"] = sha256(label["text"].encode()).hexdigest()
    table = result | dict(sections=[split[0] | dict(table_evidence=dict(context=[label]))])
    forbidden = case | dict(expected="hold", forbidden=[case["must_include"][-1]])
    assert not score(case, table, 500, suite="v2")["matched"]
    assert not score(forbidden, table, 500, suite="v2")["withheld"]
    label["text_sha256"] = "wrong"
    with pytest.raises(ValueError, match="table context mismatch"):
        score(case, table, 500, suite="v2")


def test_v2_fingerprints(tmp_path):
    groups = bench.load_cases("v2")
    assert {k: len(v) for k, v in groups.items()} == {"D": 36, "E": 24, "F": 30, "G": 36}
    for name, cases in groups.items():
        raw = (bench.V2_DIR / f"{name}.json").read_bytes().replace(b"\r\n", b"\n")
        original = raw.removesuffix(b"\n") + b"\r\n" if name == "F" else raw
        assert sha256(original).hexdigest() == bench.V2_SHA[name]
        copy = tmp_path / f"{name}.json"
        copy.write_bytes(raw.replace(b"\n", b"\r\n"))
        assert bench.load_fixture(copy, bench.V2_LF_SHA[name]) == cases
        copy.write_bytes(raw + b" ")
        with pytest.raises(ValueError, match="fixture changed"):
            bench.load_fixture(copy, bench.V2_LF_SHA[name])


async def test_v2_reports_handoff_and_misses(monkeypatch):
    case = bench.load_cases("v2")["G"][0]
    # Exercise the miss report independently of which real cases the product solves.
    miss = case | dict(id="absent", must_include=["문서에 없는 필수 표현"])
    monkeypatch.setattr(bench, "load_cases", lambda suite: {"G": [case, miss]})
    research = bench.CrawlerService.research_web
    handoffs = []

    async def capture(self, *args, **kwargs):
        result = await research(self, *args, **kwargs)
        handoffs.append(result["intent_diagnostics"]["caller_handoff"])
        return result

    monkeypatch.setattr(bench.CrawlerService, "research_web", capture)
    report = await bench.run("v2")
    assert report["fixture_sha256"] == bench.V2_SHA
    assert report["fixture_lf_sha256"] == bench.V2_LF_SHA
    assert [run["cap"] for run in report["runs"]] == [500, 3500]
    for run in report["runs"]:
        assert run["failures"] == ["absent"]
        rows, summary = run["rows"], run["summary"]
        for row in rows:
            handoff = handoffs.pop(0)
            assert row["counts"] == handoff["evidence_counts"]
            assert row["next_action"] == handoff["next_if_needed"]
        for key in ("weak_sections", "source_passages"):
            assert summary[key] == sum(r["counts"][key] for r in rows)
        assert summary["next_actions"] == {rows[0]["next_action"]: 2}
