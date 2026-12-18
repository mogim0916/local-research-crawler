"""Check the offline scorer independently of the evolving product scores."""

import importlib.util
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
    monkeypatch.setattr(bench, "load_cases", lambda: {"ko": [case]})
    responses = []
    score = bench.score

    def capture(case, result, cap):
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
