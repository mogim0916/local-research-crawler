"""The part of the live research evaluation that needs neither the web nor a model."""

import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

SCRIPT = Path(__file__).parents[1] / "scripts" / "eval_research_live.py"
spec = importlib.util.spec_from_file_location("eval_research_live", SCRIPT)
live = importlib.util.module_from_spec(spec)
spec.loader.exec_module(live)

TEXT = "Opening hours\n\nThe museum opens at 10:00. Tickets cost 5 euros."


def evidence(source, quote):
    start = TEXT.index(quote)
    return {"source_id": source, "quote": quote, "char_range": [start, start + len(quote)]}


def answer(name, *, quote="Tickets cost 5 euros."):
    first, second = evidence("S1", "The museum opens at 10:00."), evidence("S2", "Tickets cost 5 euros.") | {"quote": quote}
    return {"task": {"id": name, "language": "en", "query": "When and how much?", "points": ["the hours", "the price"], "options": {}},
            "error": None, "seconds": 2.0, "result": {
                "status": "complete", "answer": "It opens at 10:00 [S1]. A visit costs 5 euros [S1][S2].", "data": None, "passages": [],
                "sources": [{"id": s, "url": f"https://museum.example/{s}", "title": s, "content_sha256": "0" * 64} for s in ("S1", "S2")],
                "claims": [{"id": "C1", "text": "It opens at 10.", "evidence": [first]}, {"id": "C2", "text": "It costs 5 euros.", "evidence": [second]}],
                "usage": {"usd": 0.01}}}


class Archive:
    def read_archive(self, url, *, offset, max_chars, expected_content_sha256):
        assert expected_content_sha256 == "0" * 64 and max_chars >= 100
        return {"markdown": TEXT[offset:offset + max_chars]}


class Provider:
    def __init__(self):
        self.seen = []

    async def ask(self, *, instructions, data, **options):
        data = json.loads(data)
        self.seen.append(data)
        if "points" in data:
            return SimpleNamespace(data={"points": [{"n": 1, "covered": "yes"}, {"n": 2, "covered": "partly"}], "finished": False, "reason": "price"})
        verdicts = [{"n": s["n"], "verdict": "supported" if s["n"] == 1 else "partly", "reason": ""} for s in data["statements"]]
        return SimpleNamespace(data={"verdicts": [*verdicts, {"n": 99, "verdict": "supported", "reason": ""}]})

    async def aclose(self):
        pass


async def test_answers_are_judged_by_their_archived_quotes_and_counted(tmp_path, capsys):
    rows = [answer("a"), answer("b", quote="Tickets cost 9 euros.")]
    for row in rows:
        row["places"] = live.places(Archive(), row["result"])
    rows.append({"task": rows[0]["task"] | {"id": "c"}, "result": None, "error": "TimeoutError: late", "seconds": 9.0, "places": {}})
    (tmp_path / "answers.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    provider = Provider()
    await live.judge(SimpleNamespace(answers=tmp_path / "answers.jsonl", out=tmp_path / "verdicts.jsonl", state=tmp_path / "state"), provider)

    sentences = next(d for d in provider.seen if "statements" in d and d["statements"][0]["statement"] == "It opens at 10:00")
    assert [len(s["evidence"]) for s in sentences["statements"]] == [1, 2]
    assert TEXT in sentences["statements"][0]["evidence"][0]["text_around"]
    live.main(["report", str(tmp_path / "verdicts.jsonl")])
    result = live.summary([json.loads(line) for line in (tmp_path / "verdicts.jsonl").read_text(encoding="utf-8").splitlines()])
    assert result["claims"] == {"all": 4, "share_supported": .5, "supported": 2, "partly": 2} == result["sentences"]
    assert result["points"] == {"required": 6, "yes": 2, "partly": 2, "missing": 2}
    assert result["finished"] == 0 and result["errors"] == 1 and result["usd"] == .02
    assert result["quotes_that_are_not_in_the_archive"] == [f"b S2:{TEXT.index('Tickets')}:{len(TEXT)}"]
    assert "b partly | It costs 5 euros." in capsys.readouterr().out
