"""Verify the exam and the scoring rules without a product comparator."""

import hashlib
import importlib
import json
import re
from collections import defaultdict
from dataclasses import asdict
from pathlib import Path
from types import SimpleNamespace

import pytest

MULTIPLE_CAPTIONS = ("fresh", "last")
SPLITS = ("dev", "hold", "final", *MULTIPLE_CAPTIONS)


@pytest.fixture
def exam(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).parents[1] / "scripts"))
    return importlib.import_module("eval_changes")


@pytest.mark.parametrize("split,digest", [
    ("dev", "e892fc8a265da463771e5f34194ddadda37c7465839c02347bacaf2a548a4356"),
    ("hold", "3a11b1c0f14a3600966369d158f386dc65b54e431042092d68561cfe067c9a67"),
    ("final", "0a904b4462e788b0c42393e44aed8b455c5a64c5d6698939de8e9589e938883c"),
    ("fresh", "1a06d5f39ea012563a4816343d007e488c7898c2fa8f62cda9dbf28146228cf4"),
    ("last", "c507efc0265d41f07293f53ee1220b09ebfd5d217e6824a2fb14782606d5b75f"),
])
def test_editions_byte_for_byte(exam, split, digest):
    # Hash every field of each pair, including all historical and repeat copies: a number in the documentation names
    # an edition, so whoever changes the pages has to measure again.
    checksum = hashlib.sha256()
    for pair in exam.generate(split):
        checksum.update(json.dumps(asdict(pair), ensure_ascii=False, sort_keys=True).encode())
    assert checksum.hexdigest() == digest


def test_split_integrity(exam):
    seen = set()
    assert set(exam.WORDS) == set(exam.QUERY_KEYS) == set(SPLITS)
    for split in SPLITS:
        rows = set()
        assert exam.self_check(split, exam.SEED)
        cases = list(exam.generate(split))
        assert len(set(c.id for c in cases)) == len(cases) == 400
        assert len([c for c in cases if c.status == "same" and c.noise]) == 200
        assert {c.status for c in cases} == {"same", "new", "removed", "changed"}
        assert {n for c in cases for n in c.noise} >= set(exam.NOISE)
        assert len({tuple(c.id.split("-")[1:4]) for c in cases if c.status == "changed"}) == 3 * 14 * 2
        assert all(c.must_show for c in cases if c.status == "changed")
        for c in cases:
            assert (c.previous is None) == (c.status == "new")
            assert (c.current.state == "gone") == (c.status == "removed")
            if c.previous:
                assert c.previous.markdown != c.current.markdown
                # Each target must actually appear or disappear, even for a swap or ranking change.
                for mark in c.must_show:
                    assert (mark in c.previous.markdown) != (mark in c.current.markdown)
            copies = [copy for copy in (c.current, c.previous, *c.history) if copy]
            assert all(x.taken_at > y.taken_at for x, y in zip(copies, copies[1:]))
            for copy in (*copies, c.again):
                assert copy.url == c.current.url
                assert "??" not in copy.markdown
                rows.update(copy.markdown.splitlines())
        rows.difference_update({"", "| --- | --- |"})
        if split not in MULTIPLE_CAPTIONS:  # Only the original editions require disjoint widget text.
            assert not seen.intersection(rows)
        seen.update(rows)


def test_split_vocabulary_is_independent(exam):
    # Standard captions and query keys can recur in the pools, but editorial copy must be new.
    seen = set()
    for split, languages in exam.WORDS.items():
        words = set()
        if split not in MULTIPLE_CAPTIONS:
            words.update(*exam.QUERY_KEYS[split])
        for lang, w in languages.items():
            words.update(w.titles.values(), w.items, exam.LEADS[split, lang].values())
            words.update(value for value in vars(w).values() if isinstance(value, str))
            if split not in MULTIPLE_CAPTIONS:
                words.update(caption.removesuffix(" {n}") for options in w.captions.values() for caption in options)
        words = {word.casefold() for word in words}
        assert not seen.intersection(words)
        seen.update(words)


def printed_style(pair, copy, captions):
    # Read the rendered lines, including views sharing a line with a job deadline.
    lines = copy.markdown.splitlines()
    style = {}
    links = re.findall(r"^\[([^\]]+)\]\(.+/details\?id=\d+&([^=]+)=", copy.markdown, re.MULTILINE)
    keys = [key for key in pair.noise if key in {"token", "tracking"}]
    if links:
        style["next"] = links[0][0]
        assert style["next"] in captions["next"]
    for key, (label, name) in zip(keys, links, strict=True):
        assert label == style["next"]
        style[key] = name
    numbers = {"clock": r"\d\d:\d\d:\d\d", "today": r"\d{4}-\d\d-\d\d", "relative": r"\d+"}
    for key in captions.keys() & set(pair.noise):
        if key == "recommendations":
            values = {line[4:] for line in lines if line.startswith("### ")}
        elif key in {"ad", "teaser"}:
            values = {line[2:-2] for line in lines if line.startswith("**") and line.endswith("**")}
        else:
            pattern = numbers.get(key, r"\d,\d{3}|\d{3}")
            # A view counter may have its own separator before the deadline.
            inline = key == "views" and "-job-" in pair.id
            values = {re.sub(pattern, "{n}", line.rsplit(" · ", 1)[0] if inline else line) for line in lines}
        matches = values.intersection(captions[key])
        assert len(matches) == 1, (pair.id, key, matches)
        style[key] = matches.pop()
    return style


@pytest.mark.parametrize("split", MULTIPLE_CAPTIONS)
def test_fresh_page_styles(exam, split):
    seen = defaultdict(set)
    for pair, replay in zip(exam.generate(split), exam.generate(split), strict=True):
        assert pair == replay
        lang = pair.id.split("-")[1]
        captions = exam.WORDS[split][lang].captions
        copies = [c for c in (pair.current, pair.previous, *pair.history, pair.again) if c and c.state == "ok"]
        style = printed_style(pair, copies[0], captions)
        assert all(printed_style(pair, c, captions) == style for c in copies[1:])
        for key, label in style.items():
            seen[lang, key].add(label)
        if "token" in style and "tracking" in style:
            assert (style["token"], style["tracking"]) in exam.QUERY_KEYS[split]

    keys = {"relative", "clock", "today", "views", "likes", "visitors", "comments",
            "next", "recommendations", "ad", "teaser"}
    assert set(exam.WORDS[split]) == {"ko", "en", "ja"}
    assert len(exam.QUERY_KEYS[split]) == 5
    for lang, w in exam.WORDS[split].items():
        assert w.captions.keys() == keys
        for key, labels in w.captions.items():
            assert len(labels) == len(set(labels)) == 5
            for label in labels:
                assert label.splitlines() == [label] and label.strip() == label
                assert ("{n}" in label) == (key not in {"next", "recommendations", "ad", "teaser"})
            assert seen[lang, key] == set(labels), (lang, key)
        for index, key in enumerate(("token", "tracking")):
            names = {pair[index] for pair in exam.QUERY_KEYS[split]}
            assert len(names) == 5
            assert seen[lang, key] == names


def test_both_excludes_final(exam, monkeypatch):
    checked = []

    def check(split, seed):
        checked.append(split)
        return True

    monkeypatch.setattr("sys.argv", ["eval_changes.py", "--self-check", "--split", "both"])
    monkeypatch.setattr(exam, "self_check", check)
    assert exam.main() == 0
    assert checked == ["dev", "hold"]


@pytest.mark.parametrize("split", SPLITS)
def test_seed_and_volatile_price(exam, split):
    assert next(exam.generate(split, seed=15)) == next(exam.generate(split, seed=15))
    assert next(exam.generate(split, seed=15)) != next(exam.generate(split, seed=18))
    for pair in exam.generate(split, seed=11):
        if pair.kind == "price":
            assert len({copy.markdown for copy in pair.history}) == 3
        if "-shop-" in pair.id and pair.previous and pair.current.data:
            old = pair.previous.data["items"]
            new = pair.current.data["items"]
            assert [x["name"] for x in old] == [x["name"] for x in reversed(new)]
            assert (old == new[::-1]) == (pair.status == "same")
        if pair.kind == "mixed_deadline":
            assert "views" in pair.noise
            line = next(line for line in pair.current.markdown.splitlines() if pair.must_show[0] in line)
            assert " · " in line


@pytest.mark.parametrize("alarms,failed", [(4, False), (5, True)])
def test_two_percent_limit(exam, alarms, failed):
    answers = iter(exam.generate())

    def stub(old, new, *, history, again):
        nonlocal alarms
        case = next(answers)
        assert (old, new, history, again) == (case.previous, case.current, case.history, case.again)
        verdict = case.status
        if verdict == "same" and alarms:
            alarms -= 1
            verdict = "changed"
        return SimpleNamespace(status=verdict, text="\n".join(case.must_show))

    report = exam.measure(stub, verbose=False)
    assert report["failed"] is failed
    assert report["missed"] == report["missing_detail"] == report["errors"] == 0
    assert report["false"] == report["wrong_status"] == (5 if failed else 4)


def test_incomplete_and_broken_answers(exam):
    answers = iter(exam.generate())

    def stub(old, new, *, history, again):
        case = next(answers)
        assert again == case.again
        if case.kind == "rank":
            raise RuntimeError("fixture")
        return SimpleNamespace(status="same" if case.kind == "date" else case.status, text="")

    report = exam.measure(stub, verbose=False)
    assert report["failed"] and report["worst"]
    assert report["missed"] == report["by_kind"]["date"]["pairs"] + report["errors"]
    assert report["by_kind"]["rank"]["errors"] > 0
    assert report["by_kind"]["swap"]["missing_detail"] == report["by_kind"]["swap"]["pairs"]


def test_offline_edits_and_independent_repeats(exam, tmp_path, monkeypatch, capsys):
    import json

    real = importlib.import_module("eval_real_changes")
    row = dict(id="sample", url="https://example.org/news", content_type="text/html; charset=utf-8")
    (tmp_path / "index.jsonl").write_text(json.dumps(row), encoding="utf-8")
    (tmp_path / "index2.jsonl").write_text(json.dumps(row), encoding="utf-8")
    for when, amount, token in (("old", 10, "가"), ("now", 15, "가"), ("again", 15, "나"),
                                ("later", 15, "다"), ("later2", 15, "라")):
        page = (f"<html><title>모집 소식</title><body><article><h1>모집 소식</h1><p>신청 기간은 2027-04-06까지입니다.</p>"
                f"<p>참가 비용은 {amount}원입니다. <a href='/fee'>안내</a>를 참고하세요.</p>"
                f"<p>표시 {token}</p></article></body></html>")
        (tmp_path / f"sample.{when}.html").write_text(page, encoding="utf-8")
    monkeypatch.setattr("sys.argv", ["eval_real_changes.py", str(tmp_path), "--list"])
    real.main()
    report = json.loads(capsys.readouterr().out)
    assert report["hour"] == dict(pairs=1, repeated=1, reported=0)
    assert report["days"]["reported"] == 1
    assert report["edits"]["missed"] == 0 and report["edits"]["count"] >= 5
    assert not report["errors"] and "sample" in report["pages"]
