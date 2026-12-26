"""Handwritten examples for the extraction benchmark. No provider or live page is needed."""

import asyncio
from dataclasses import dataclass
import importlib.util
import itertools
import json
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

SCRIPT = Path(__file__).parents[1] / "scripts" / "eval_extract.py"
spec = importlib.util.spec_from_file_location("eval_extract", SCRIPT)
judge = importlib.util.module_from_spec(spec)
spec.loader.exec_module(judge)


def row(expected, result, text="", **kwargs):
    return dict(id="sample", language="ko", kind="table", expected=expected, result=result,
                schema={"type": "object"}, source={"markdown": text}) | kwargs


def test_text_numbers_dates_and_strict_types():
    expected = {"이름": "“Ａ b”!", "date": "2024-02-29", "price": 1250, "rate": 0.5,
                "intro": True, "flag": False, "code": "0001", "no_data": None}
    result = {"이름": "a\nB。", "date": "2024년 2월 29일", "price": "1,250.00", "rate": 0.50,
              "intro": 1, "flag": 0, "code": 1}
    schema = {"properties": {"date": {"type": "string", "format": "date"}, "no_data": {"type": "number"}}}
    s = judge.score([row(expected, result, schema=schema)])
    assert (s["right"], s["fields"]) == (4, 8)
    assert s["by_type"]["date"]["accuracy"] == 1
    assert s["by_type"]["boolean"]["right"] == 0
    assert s["by_type"]["number"]["accuracy"] == 0.5
    assert s["non_null_when_null"] == 0


def test_numeric_choices_optional_types_and_prompt_facts_keep_json_types():
    schema = {"properties": {
        "choice": {"type": "integer", "enum": [2, 5]}, "amount": {"type": ["number", "null"]},
        "absent": {"type": ["null", "number"]},
    }}
    expected = {"choice": 5, "amount": 6.5, "absent": None}
    grade = judge.score([row(expected, expected, schema=schema)])
    assert (grade["right"], grade["invented"]) == (3, 0)
    assert grade["by_type"]["number"]["fields"] == 2
    assert grade["by_type"]["enum"]["right"] == 1
    assert not judge.same(1, True, "enum") and not judge.same(1, "1", "enum")


def test_prompt_matching_respects_json_boolean_and_number_types():
    facts = [{"value": 1}, {"value": 0.0}]
    grade = judge.score([row(facts, [1.0, 0, True, False, "1"], schema=None)])
    assert {item["path"] for item in grade["invented_values"]} == {"/2", "/3", "/4"}


def test_english_dates_and_numeric_text_have_boundaries():
    schema = {"properties": {"date": {"type": "string", "format": "date"}}}
    expected = {"date": "2024-01-12", "price": -100, "code": "23"}
    actual = {"date": "12 January 2024", "price": 100, "code": "23"}
    report = judge.score([row(expected, actual, "Jan 12, 2024 / -100 / 123", schema=schema)])
    assert report["right"] == 2
    assert not judge.Contents(["123"]).contains("23")
    # The reference supplies the exact code despite the lexical index missing it.
    assert {x["path"] for x in report["invented_values"]} == {"/price"}
    wrong = judge.score([row({"code": "25"}, {"code": "23"}, "123")])
    assert wrong["invented_values"] == [{"id": "sample", "path": "/code", "value": "23"}]


def test_optimal_pairing_beats_greedy_and_counts_extra_and_missing_leaves():
    # The first two candidate rows tie for the first reference. Only one fits the second.
    a, b = {"a": 1, "b": 1}, {"a": 1, "b": 2}
    c, d = {"a": 3, "b": 1}, {"a": 8, "b": 9}
    for left, right in [([a, b], [b, c, d]), ([a, b, d], [b, c])]:
        report = judge.score([row({"rows": left}, {"rows": right})])
        assert (report["right"], report["fields"]) == (3, 6)
    repeated = judge.score([row({"ids": [1, 1]}, {"ids": [1]})])
    assert repeated["right"] == 1 and repeated["fields"] == 2


def test_assignment_against_exhaustive_search():
    for n in range(1, 6):
        matrix = [[-((i * j + i + j) % 4) for j in range(n + 1)] for i in range(n)]
        picked = judge.assignment(matrix)
        assert len(set(picked.values())) == n
        best = min(sum(matrix[i][j] for i, j in enumerate(p)) for p in itertools.permutations(range(n + 1), n))
        assert sum(matrix[i][picked[i]] for i in range(n)) == best


def test_nullable_refs_and_alternatives_use_escaped_reference_pointers():
    schema = {"$defs": {"Item": {"type": "object", "properties": {
        "날짜": {"anyOf": [{"type": "string", "format": "date"}, {"type": "null"}]},
        "a~/": {"type": "string"},
    }}}, "type": "array", "items": {"$ref": "#/$defs/Item"}}
    expected = [{"날짜": "2020-02-29", "a~/": "서울"}, {"날짜": None, "a~/": "광주"}]
    actual = [{"날짜": "2020-01-01", "a~/": "광주"}, {"날짜": "2020.2.29.", "a~/": "서울시"}]
    s = judge.score([row(expected, actual, schema=schema, alternatives={"/0/a~0~1": ["서울시"]})])
    assert s["accuracy"] == 0.75
    assert s["by_type"]["date"]["accuracy"] == 0.5
    assert s["non_null_when_null"] == 1


def test_empty_lists_wrong_shapes_and_failed_pages_do_not_earn_nulls():
    s = judge.score([
        row({"x": [], "y": None}, {"x": [], "y": None}),
        row({"x": [{"v": 1, "w": 2}]}, {"x": "invalid"}),
        row({"x": []}, {"x": [{"a": 1, "b": 2}]}),
        row({"x": None}, None, error="model_off"),
    ])
    assert (s["errors"], s["right"], s["fields"]) == (1, 2, 7)
    assert judge.score([])["accuracy"] is None


def test_inventions_ignore_untrusted_evidence_and_accept_the_matched_reference():
    source = {"markdown": "행사 2023년 5월 6일\n수입 1만 3900원\n거래 370억원\n거래량 3,004개\n초대 작가\n최정",
              "facts": [{"name": "Book.author", "value": "王明", "where": "json-ld"}]}
    result = {"date": "2023-05-06", "income": 13900, "sales": 37000000000, "qty": 3004,
              "name": "王明", "guest": "작가 최정", "missing": "가공", "small": 300, "extra": None}
    assert judge.score([row(result, result, source=source)])["invented"] == 0
    expected = dict(result, missing=None, small=301)
    s = judge.score([row(expected, result, source=source, evidence=[{"text": "가공 300"}])])
    assert s["right"] == 7
    assert {x["value"] for x in s["invented_values"]} == {"가공", 300}
    assert s["invented"] == 2


def test_only_correctly_assigned_leaves_exempt_from_inventions():
    expected = [{"id": "가", "x/y": "참"}, {"id": "나", "x/y": "별"}]
    result = [expected[1], {"id": "가", "x/y": "별"}, {"id": "나", "x/y": "가짜"}]
    s = judge.score([row(expected, result, alternatives={"/0/id": ["다른 표기"]})])
    assert (s["right"], s["fields"]) == (3, 6)
    assert {x["path"] for x in s["invented_values"]} == {"/1/x~1y", "/2/id", "/2/x~1y"}
    s = judge.score([row({"승인": True}, {"승인": 1, "추가": True})])
    assert s["invented"] == 2
    s = judge.score([row([{"value": "서울"}, {"value": 12}], {"a": "서울", "b": 12, "c": "서울시"},
                         schema=None, bait=["서울"])])
    assert s["invented_values"] == [{"id": "sample", "path": "/c", "value": "서울시"}]
    assert s["bait_hits"] == [{"id": "sample", "value": "서울"}]


@pytest.mark.parametrize("written,iso", [
    ("June 22<sup>nd</sup>, 2026", "2026-06-22"),
    ("June&nbsp;22<sup>nd</sup>,&nbsp;2026", "2026-06-22"),
    ("Jun. 1st, 2026", "2026-06-01"),
    ("23rd June 2026", "2026-06-23"),
    ("June 12TH, 2026", "2026-06-12"),
])
def test_ordinal_dates_in_both_grades_and_source(written, iso):
    assert judge.same(iso, written, "date")
    assert judge.Contents(["event " + written + "!"]).contains(iso)
    assert not judge.Contents(["event " + written + "!"]).contains("2026-06-24")


def test_ordinals_keep_day_boundaries_and_reject_invalid_dates():
    for invalid in ["June 112th, 2026", "June 12nd, 2026", "June 12thly, 2026", "Feb 29th, 2025"]:
        assert judge.day(invalid) is None
        assert not judge.Contents([invalid]).contains("2026-06-12")


def test_prompt_facts_in_nested_output_bait_and_totals():
    prompt = row([{"value": "동백"}, {"value": 42}, {"value": 2.5}], {"x": ["동백 축제", "예약 142명", 2.5]},
                 "동백 축제 예약 142명 2.5", schema=None, usage={"estimated_usd": 0.12}, bait=[42, "예약 142명"])
    other = row({"id": 1}, {"id": 2}, "id 2", kind="profile", language="en", usage={"estimated_usd": 0.03})
    s = judge.score([prompt, other])
    assert s["by_language"]["ko"]["right"] == 2
    assert s["by_kind"]["profile"]["accuracy"] == 0
    assert (s["accuracy"], s["estimated_usd"], s["invented"]) == (0.5, 0.15, 0)
    assert s["bait_hits"] == [{"id": "sample", "value": "예약 142명"}]


def test_limits_bad_input_and_selection(tmp_path, monkeypatch):
    path = tmp_path / "cases.jsonl"
    path.write_bytes(b"{broken")
    with pytest.raises(json.JSONDecodeError):
        list(judge.read_rows(path))
    monkeypatch.setattr(judge, "MAX_ROW", 20)
    path.write_bytes(b"x" * 21)
    with pytest.raises(ValueError):
        list(judge.read_rows(path))
    with pytest.raises(ValueError):
        judge.page_path(tmp_path, "test.txt")
    with pytest.raises(ValueError):
        judge.score([row({"x": [1]}, {"x": [1] * 4097})])
    with pytest.raises(SystemExit):
        judge.main(["run", "--set", ".", "--out", "x", "--split", "dev", "--jobs", "0"])


@pytest.fixture
def local_product(monkeypatch):
    from local_crawler.config import Settings

    @dataclass
    class Source:
        markdown: str
        url: str
        title: str
        facts: tuple

    @dataclass
    class Result:
        data: dict
        evidence: tuple = ()
        missing: tuple = ()
        warnings: tuple = ()
        usage: dict = None

    class Provider:
        closed = False

        def __init__(self, settings):
            self.limit = settings.max_download_bytes

        async def aclose(self):
            Provider.closed = True

    async def extract(model, source, *, schema, prompt, seconds):
        assert model.limit and seconds > 0
        assert "본문" in source.markdown and "숨긴글" not in source.markdown
        assert source.facts[0]["value"] == "안내"
        if prompt == "timeout":
            raise TimeoutError("private")
        if prompt == "cancel":
            raise asyncio.CancelledError
        return Result({"title": source.title}, usage={"estimated_usd": 0.01})

    def facts(page):
        assert page.content_type == "text/html; charset=utf-8"
        return ({"value": page.root.find(".//title").text},)

    monkeypatch.setattr(Settings, "from_env", lambda: SimpleNamespace(max_download_bytes=50000))
    for name, module in {
        "model_provider": SimpleNamespace(ModelProvider=Provider),
        "page_facts": SimpleNamespace(page_facts=facts),
        "structured_extract": SimpleNamespace(Source=Source, extract_values=extract),
    }.items():
        monkeypatch.setitem(sys.modules, "local_crawler." + name, module)
    return Provider


def prepare(root, *prompts):
    directory = root / "extractset" / "ko"
    directory.mkdir(parents=True)
    pages = root / "refset" / "hold"
    pages.mkdir(parents=True)
    body = "<html><head><title>안내</title></head><body><article><h1>안내</h1><p>" + "본문 자료입니다. " * 50
    (pages / "a.html").write_text(body + "</p><div hidden>숨긴글</div></article></body></html>", encoding="utf-8")
    (pages / "index.jsonl").write_text('{"id":"a","content_type":"text/html; charset=utf-8"}', encoding="utf-8")
    with (directory / "cases.jsonl").open("w", encoding="utf-8") as stream:
        for i, prompt in enumerate(prompts):
            data = dict(id=str(i), file="refset/hold/a.html" if prompt != "missing" else "missing.html",
                        split="dev", url="https://example.org/test", schema={"type": "object"}, prompt=prompt,
                        expected={"title": "안내"}, kind="school")
            print(json.dumps(data), file=stream)
    return ["run", "--set", str(directory.parent), "--split", "dev", "--out", str(root / "out.jsonl")]


def test_run_real_reader_with_standins_and_replay(tmp_path, local_product, capsys):
    argv = prepare(tmp_path, "", "timeout", "missing", "skip")
    judge.main(argv + ["--ids", "0,1,2", "--jobs", "2"])
    path = tmp_path / "out.jsonl"
    rows = {r["id"]: r for r in judge.read_rows(path)}
    assert sorted(rows) == ["0", "1", "2"]
    assert rows["0"]["result"] == {"title": "안내"}
    assert rows["1"]["error"] == "TimeoutError"
    assert rows["2"]["error"] == "FileNotFoundError"
    assert "private" not in path.read_text(encoding="utf-8")
    assert local_product.closed
    capsys.readouterr()
    judge.main(["score", str(path)])
    report = json.loads(capsys.readouterr().out)
    judge.main(["replay", str(path)])
    assert json.loads(capsys.readouterr().out) == report
    assert (report["errors"], report["right"], report["fields"]) == (2, 1, 3)


def test_cancel_does_not_leak_provider(tmp_path, local_product):
    with pytest.raises(asyncio.CancelledError):
        judge.main(prepare(tmp_path, "cancel"))
    assert local_product.closed
