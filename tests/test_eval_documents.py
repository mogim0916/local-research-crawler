"""The judge must be fair: what a reader sees as the same counts as the same, and a changed number never does."""

from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "eval_documents.py"
spec = importlib.util.spec_from_file_location("eval_documents", SCRIPT)
judge = importlib.util.module_from_spec(spec)
spec.loader.exec_module(judge)

TABLE = [["지역", "2023년", "2024년"], ["서울", "1,234", "-5.6"], ["부산", "12,345", "7.8"]]


def test_phrases_are_found_whatever_marks_stand_between():
    text = "## 1. **국가데이터처**는 [10월](https://e.kr/a(1)?x=2) 소비자\\*물가[^1]를 발표했다\n\n<b>ＡＢＣ</b> 기관 &amp; 협회"
    found = judge.judge_document(text, {"must": ["국가데이터처는 10월 소비자*물가를 발표했다", "ABC 기관 & 협회"]})
    assert found["must"] == [2, 2] and found["order"] == [2, 2] and "missed" not in found


def test_missing_phrases_and_wrong_order_are_counted():
    text = "셋째 문단의 문장입니다\n\n첫째 문단의 문장입니다\n\n둘째 문단의 문장입니다"
    found = judge.judge_document(text, {"must": ["첫째 문단의 문장입니다", "둘째 문단의 문장입니다", "셋째 문단의 문장입니다", "없는 문장입니다"]})
    assert found["must"] == [3, 4] and found["order"] == [2, 3]
    assert found["missed"]["must"] == ["없는 문장입니다"]


@pytest.mark.parametrize("text", [
    "| 지역 | 2023년 | 2024년 |\n| --- | --- | --- |\n| 서울 | 1,234 | -5.6 |\n| 부산 | 12,345 | 7.8 |",
    "<table><tr><td>지역</td><td>2023년</td><td>2024년</td></tr><tr><td>서울</td><td>1,234</td><td>\u22125.6</td></tr>"
    "<tr><td>부산</td><td>12,345</td><td>7.8</td></tr></table>",
])
def test_numbers_stand_in_their_row_and_column(text):
    numbers = [{"value": "1,234", "row": "서울", "column": "2023년"}, {"value": "-5.6", "row": "서울", "column": "2024년"}]
    found = judge.judge_document(text, {"numbers": numbers, "tables": [TABLE]})
    assert [found[name] for name in ("value", "row", "column")] == [[2, 2]] * 3
    assert found["cells"] == [9, 9]


def test_a_changed_or_moved_number_is_never_right():
    text = "| 지역 | 2023년 | 2024년 |\n| --- | --- | --- |\n| 서울 | 12,345 | 5.6 |\n| 부산 | 1,234 | 7.8 |"
    numbers = [{"value": "1,234", "row": "서울", "column": "2023년"}, {"value": "-5.6", "row": "서울"}, {"value": "34", "row": "서울"}]
    found = judge.judge_document(text, {"numbers": numbers, "tables": [TABLE]})
    assert found["value"] == [1, 3] and found["row"] == [0, 3] and found["column"] == [1, 1]
    assert found["cells"][0] < found["cells"][1]


def test_merged_cells_and_tables_cut_by_a_page_break():
    text = ('<table><tr><td rowspan="2">구분</td><td colspan="2">인구</td></tr><tr><td>남자</td><td>여자</td></tr>'
            "<tr><td>서울</td><td>4,567</td><td>4,890</td></tr></table>\n\n| 부산 | 1,600 | 1,700 |\n| --- | --- | --- |")
    answer = {"tables": [[["구분", "인구"], ["남자", "여자"], ["서울", "4,567", "4,890"], ["부산", "1,600", "1,700"]]],
              "numbers": [{"value": "4,890", "row": "서울", "column": "여자"}, {"value": "4,890", "row": "서울", "column": "인구"}]}
    found = judge.judge_document(text, answer)
    assert found["cells"] == [10, 10] and found["column"] == [2, 2]


def test_headings_and_absent_text():
    found = judge.judge_document("# 제1장 총칙\n\n제2장 보칙\n\n숨긴 글자입니다",
                                 {"headings": ["제1장 총칙", "제2장 보칙"], "absent": ["숨긴 글자입니다", "쪽 머리글입니다"]})
    assert found["headings"] == [1, 2] and found["absent"] == [1, 2]


def test_scan_errors_ignore_spaces_and_marks():
    pytest.importorskip("numpy")
    assert judge.judge_scan("# 가나다 라마\n\n바 사아", "가나다라 마바사아", False) == {"cer": [0, 8], "lost": [0, 8]}
    assert judge.judge_scan("바사아 가나다라마", "가나다라마 바사아", False)["lost"] == [0, 8]
    assert judge.judge_scan("가나다라마 바사아", "가나디라마 바사아", False)["cer"] == [1, 8]
    assert judge.judge_scan("앞 문장. 가나다라 마바사. 뒤 문장.", "가나다라 마바샤.", True)["cer"] == [1, 8]
    assert judge.distance("", "가나") == 2


def _docset(folder: Path) -> Path:
    (folder / "raw").mkdir(parents=True)
    (folder / "answers").mkdir()
    rows = [{"id": "hwpx-001", "format": "hwpx"}, {"id": "zzz-001", "format": "zzz"}, {"id": "pdf-001", "format": "pdf"}]
    for row in rows[:2]:
        (folder / "raw" / f"{row['id']}.{row['format']}").write_bytes(b"broken")
    (folder / "manifest.jsonl").write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    return folder


def test_run_reports_every_kind_of_failure_and_goes_on_where_it_stopped(tmp_path):
    docset, out = _docset(tmp_path / "docset"), tmp_path / "out.jsonl"
    environment = os.environ | {"PYTHONUTF8": "1"}
    command = [sys.executable, str(SCRIPT), "run", str(out), "--docset", str(docset)]
    subprocess.run([*command, "--part", "1/2"], check=True, env=environment, timeout=120)
    assert len(judge.load(out)) == 2
    subprocess.run(command, check=True, env=environment, timeout=120)
    rows = {row["id"]: row["error"] for row in judge.load(out)}
    assert rows["zzz-001"] == judge.UNKNOWN and rows["pdf-001"] == "missing_file"
    assert rows["hwpx-001"] and rows["hwpx-001"] != judge.UNKNOWN
    shown = subprocess.run([sys.executable, str(SCRIPT), "sum", str(out), str(out)], check=True, env=environment,
                           capture_output=True, encoding="utf-8", timeout=60).stdout
    assert "worse in some measure: 0" in shown


@pytest.mark.skipif(os.name != "nt", reason="the memory limit is a Windows job")
@pytest.mark.parametrize("body, error", [("return bytearray(3 << 30)", "memory"), ("time.sleep(60)", "timeout"),
                                         ("os._exit(3)", "exit_3")])
def test_a_parser_that_runs_away_costs_its_file_only(tmp_path, monkeypatch, body, error):
    package = tmp_path / "src" / "local_crawler"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("")
    (package / "document_formats.py").write_text(
        "class F:\n    name, suffixes = 'pdf', ('pdf',)\nFORMATS = {'pdf': F}\n")
    (package / "documents.py").write_text(f"import os, time\ndef parse_document_bytes(content, suffix):\n    {body}\n")
    source = tmp_path / "a.pdf"
    source.write_bytes(b"x")
    monkeypatch.setattr(judge, "SECONDS", 4)
    monkeypatch.setattr(judge, "START", 2)
    assert judge.read(tmp_path, source, "pdf", tmp_path / "a.json")["error"] == error


def test_only_tags_of_html_are_no_text():
    text = judge.plain("[HWPX omitted: pic]a<br>b <td colspan='2'>c</td> one <resource> and \\<derefUri\\> <!-- note -->")
    assert judge.letters(text) == "abconeresourceandderefuri"
