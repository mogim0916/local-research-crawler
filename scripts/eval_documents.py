"""Judge how well a source tree reads the document sample: real public files and page scans with answers made elsewhere.

    eval_documents.py run OUT.jsonl [--format hwp] [--part K/N] [--tree PATH] [--docset DIR] [--ids a,b]
    eval_documents.py sum A.jsonl [B.jsonl]
    eval_documents.py show OUT.jsonl ID

DIR holds manifest.jsonl, raw/, answers/ and scans/ (default: the environment variable DOCSET_DIR, then tmp/docset). `run`
goes on where OUT.jsonl stops. Every file is read by `parse_document_bytes` of the tree in its own process, which has 60
seconds and 1.5 GB for itself and all its children. The pages that a call left are read as the archive does it for a user: by
further calls for the first unbroken run of them, each with a process and 60 seconds of its own. What the measures mean:

must      phrases of the document that stand in the text: letters and digits in order, whatever marks stand between them
order     longest run of those phrases that keeps the order of the document, as a share of the phrases found
value     table numbers that stand in the text as a whole number: 1234 is not found in 12345
row       those that stand in one table row or line with the label of their row
column    those that stand in one table column with the label of their column
cells     filled cells of whole answer tables that stand in the right row, in order
headings  headings that are written as headings
absent    texts that must not appear (hidden, deleted, page headers), and do
cer       scans: wrong characters by the length of the answer, spaces ignored
lost      scans: the same without regard to the order of the text, so that a wrong column order can be told from wrong letters
"""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from contextlib import suppress
from html import unescape
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import re
import statistics
import struct
import subprocess
import sys
import time
import unicodedata

ROOT = Path(__file__).resolve().parents[1]
SECONDS, START, MEMORY, CALLS = 60, 10, 1536 * 1024 * 1024, 12
MAX_TEXT = 12_000_000
UNKNOWN = "unknown_format"  # the tree has no reader for it; a reader that refuses a file is an error

# ---------------------------------------------------------------- the child that reads one file


def limit_memory(limit: int) -> None:
    """Put this process and all it starts into one Windows job with a memory limit; the job ends with this process."""
    import ctypes
    from ctypes import wintypes
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateJobObjectW.restype = kernel.GetCurrentProcess.restype = wintypes.HANDLE
    kernel.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    kernel.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    information = bytearray(144)  # JOBOBJECT_EXTENDED_LIMIT_INFORMATION, 64 bit
    struct.pack_into("<I", information, 16, 0x2000 | 0x200)  # KILL_ON_JOB_CLOSE, JOB_MEMORY
    struct.pack_into("<Q", information, 120, limit)
    job = kernel.CreateJobObjectW(None, None)
    buffer = (ctypes.c_char * 144).from_buffer(information)
    if not (job and kernel.SetInformationJobObject(job, 9, buffer, 144)
            and kernel.AssignProcessToJobObject(job, kernel.GetCurrentProcess())):
        raise OSError(ctypes.get_last_error(), "no memory limit")


def child(tree: str, source: str, suffix: str, target: str, pages: str = "") -> None:
    if os.name == "nt":
        limit_memory(MEMORY)
    sys.path.insert(0, str(Path(tree) / "src"))
    from local_crawler.document_formats import FORMATS
    from local_crawler.documents import parse_document_bytes

    known = {name for item in FORMATS.values() for name in item.suffixes}
    options = {"pages": pages} if pages else {}
    if suffix == "pdf":
        with suppress(ImportError):                 # an older tree has no such options
            from local_crawler.document_base import PdfOptions
            options["pdf"] = PdfOptions(seconds=SECONDS - 10)       # as the tools give it
    started = time.perf_counter()
    if suffix not in known:
        result = {"error": UNKNOWN}
    else:
        try:
            page = parse_document_bytes(Path(source).read_bytes(), "." + suffix, **options)
            result = {"markdown": page["markdown"][:MAX_TEXT], "warnings": [str(note)[:300] for note in page["warnings"]][:20],
                      "omitted": page.get("quality", {}).get("unsupported_elements", {})}
            if page.get("next_pages") or pages:
                result["total"] = page["page_count"]
                result["pages"] = {number: page["markdown"][start:end] for number, (start, end) in page["page_index"].items()}
        except MemoryError:
            result = {"error": "memory"}
        except Exception as exc:  # noqa: BLE001 - the judge has to report every kind of failure
            result = {"error": getattr(exc, "code", None) or type(exc).__name__, "message": str(exc)[:300]}
            if result["error"] == "memory" or "MemoryError" in result["message"]:
                result["error"] = "memory"
    result["seconds"] = round(time.perf_counter() - started, 3)
    Path(target).write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")


def read(tree: Path, source: Path, suffix: str, target: Path) -> dict:
    whole = read_once(tree, source, suffix, target)
    if "pages" not in whole:
        return whole
    asked, texts = set(), whole["pages"]
    while (left := [n for n in range(1, whole["total"] + 1) if str(n) not in texts]) and len(asked) < CALLS:
        last = next(n for n in left if n + 1 not in left or n + 1 - left[0] == 300)
        if (pages := f"{left[0]}-{last}") in asked:
            break
        asked.add(pages)
        part = read_once(tree, source, suffix, target, pages)
        whole["seconds"] = round(whole["seconds"] + part["seconds"], 3)
        if "pages" not in part:
            whole["warnings"].append(f"pages {pages}: {part['error']}")
            break
        texts |= part["pages"]
    whole["markdown"] = "\n\n".join(texts[number] for number in sorted(texts, key=int))[:MAX_TEXT]
    target.write_text(json.dumps(whole, ensure_ascii=False), encoding="utf-8")
    return whole


def read_once(tree: Path, source: Path, suffix: str, target: Path, pages: str = "") -> dict:
    environment = {key: value for key, value in os.environ.items() if key not in {"OPENAI_API_KEY", "PYTHONPATH"}}
    target.unlink(missing_ok=True)
    command = [sys.executable, str(Path(__file__).resolve()), "child", str(tree), str(source), suffix, str(target), pages]
    # Files, not pipes: a grandchild that outlives a killed child would keep a pipe open.
    with open(target.with_suffix(".err"), "w+b") as errors:
        try:
            process = subprocess.run(command, env=environment | {"PYTHONUTF8": "1"}, stdin=subprocess.DEVNULL,
                                     stdout=subprocess.DEVNULL, stderr=errors, timeout=SECONDS + START)
        except subprocess.TimeoutExpired:
            return {"error": "timeout", "seconds": SECONDS}
        if not target.is_file():
            errors.seek(0)
            message = errors.read()[-300:].decode("utf-8", "replace")
            return {"error": "memory" if "MemoryError" in message else f"exit_{process.returncode}", "message": message,
                    "seconds": 0}
    result = json.loads(target.read_text(encoding="utf-8"))
    if result["seconds"] > SECONDS:
        return {"error": "timeout", "seconds": SECONDS}
    return result


# ---------------------------------------------------------------- comparing text

_MINUS = str.maketrans({"\u2212": "-", "\u2013": "-", "\uff0d": "-", "\u2010": "-", "\u2011": "-"})
_NUMBER = re.compile(r"(?<![\w.])-?\d[\d,]*(?:\.\d+)?(?![\d])|(?<=[^\W\d])\d[\d,]*(?:\.\d+)?")
_LINK = re.compile(r"!?\[((?:\\.|[^\[\]\\])*)\]\((?:<[^<>\n]*>|(?:[^()\s\\]|\\.|\([^()\s]*\))*)(?:\s+\"[^\"\n]*\")?\)")


_TAG = re.compile(r"</?(?:a|b|br|caption|code|col|colgroup|dd|del|div|dl|dt|em|h[1-6]|hr|i|img|ins|kbd|li|mark|ol|p|pre|rp|rt|ruby|s|small|span|"
                  r"strong|sub|sup|table|tbody|td|tfoot|th|thead|tr|u|ul)(?:\s[^<>]{0,300})?/?>|<!--.*?-->", re.I | re.S)


def plain(markdown: str) -> str:
    """The text without what is Markdown or HTML: tags, addresses, note marks, page marks and escapes."""
    text = re.sub(r"^## Page \d+$|^\[(?:Pages|Chapters) \d+-\d+ not extracted\]$", "", markdown, flags=re.M)
    text = re.sub(r"\[[A-Z]+ omitted: [^\]\n]*\]", " ", text)  # a notice of the reader, no text of the document
    text = _LINK.sub(r"\1", text)
    text = re.sub(r"\[\^[^\]\s]{1,20}\]:?", " ", text)
    text = _TAG.sub(" ", text)  # <resource> is a word of the document
    return re.sub(r"\\([\\`*_{}\[\]()#+\-.!|<>~$&])", r"\1", unescape(text))


def letters(text: str) -> str:
    return "".join(char for char in unicodedata.normalize("NFKC", text).casefold() if char.isalnum())


def numbers(text: str) -> set[str]:
    return {found.replace(",", "") for found in _NUMBER.findall(unicodedata.normalize("NFKC", text).translate(_MINUS))}


def cell_key(text: str) -> str:
    """What must agree in a table cell: letters, digits, the sign and the decimal point."""
    text = re.sub(r"(?<=\d),(?=\d{3})", "", unicodedata.normalize("NFKC", text).translate(_MINUS)).casefold()
    text = re.sub(r"\s+", "", text)
    return re.sub(r"(?<!\d)\.|\.(?!\d)|(?<=\w)-|-(?!\d)|[^\w.\-△▲%]|_", "", text)


class _Tables(HTMLParser):
    """HTML tables as rows of (text, rowspan, colspan); an inner table is part of the text of its cell."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.tables, self.depth = [], 0

    def handle_starttag(self, tag, attrs):
        if tag == "table":
            self.depth += 1
            if self.depth == 1:
                self.tables.append([])
        elif self.depth == 1 and tag == "tr":
            self.tables[-1].append([])
        elif self.depth == 1 and tag in {"td", "th"}:
            if not self.tables[-1]:
                self.tables[-1].append([])
            span = {name: int(value) for name, value in attrs if value and value.isdigit() and len(value) < 5}
            self.tables[-1][-1].append(["", span.get("rowspan", 1), span.get("colspan", 1)])
        elif self.depth and tag in {"br", "p", "div", "li", "tr", "td"}:
            self.handle_data(" ")

    def handle_endtag(self, tag):
        if tag == "table" and self.depth:
            self.depth -= 1

    def handle_data(self, data):
        if self.depth and self.tables[-1] and self.tables[-1][-1]:
            self.tables[-1][-1][-1][0] += data


def tables(markdown: str) -> list[list[list[tuple[str, int, int]]]]:
    found = []
    for part in re.findall(r"<table\b.*?</table>(?:\s*</t[dhr]>.*?</table>)*", markdown, flags=re.S | re.I):
        reader = _Tables()
        reader.feed(part)
        found += reader.tables
    rows: list = []
    for line in [*re.sub(r"<table\b.*?</table>", "", markdown, flags=re.S | re.I).split("\n"), ""]:
        if line.startswith("|") and line.rstrip().endswith("|"):
            if not re.fullmatch(r"[|\s:\-]+", line) or "---" not in line:
                rows.append([(plain(cell), 1, 1) for cell in re.split(r"(?<!\\)\|", line.strip()[1:-1])])
        elif rows:
            found.append(rows)
            rows = []
    return found


def grid_columns(table) -> list[list[str]]:
    """The texts of every column from top to bottom; a merged cell counts in each column that it covers."""
    columns: dict[int, list[str]] = defaultdict(list)
    taken: dict[int, int] = {}
    for number, row in enumerate(table):
        column = 0
        for text, rowspan, colspan in row:
            while taken.get(column, 0) > number:
                column += 1
            for covered in range(column, column + min(colspan, 1000)):
                columns[covered].append(text)
                taken[covered] = number + rowspan
            column += colspan
    return list(columns.values())


def common_length(left: list[str], right: list[str]) -> int:
    lengths = [0] * (len(right) + 1)
    for item in left:
        before = 0
        for index, other in enumerate(right, 1):
            before, lengths[index] = lengths[index], (before + 1 if item == other else max(lengths[index], lengths[index - 1]))
    return lengths[-1]


def cells_right(answer: list[list[str]], rows: list[list[str]], where: dict[str, list[int]]) -> tuple[int, int]:
    """Match the rows of the answer to rows of the text, in order. A table that a page break cut in two still counts."""
    wanted = [[key for key in map(cell_key, row) if key] for row in answer]
    total = sum(map(len, wanted))
    best: list[tuple[int, int]] = [(-1, 0)]  # (last row used, cells right), both rising
    for row in wanted:
        shared = Counter(index for key in set(row) for index in where.get(key, ())[:3000])
        steps = []
        for index, _ in shared.most_common(60):
            gain = common_length(row, rows[index][:400])
            base = max((score for last, score in best if last < index), default=0)
            steps.append((index, base + gain))
        front: list[tuple[int, int]] = []
        for last, score in sorted(best + steps, key=lambda item: (item[0], -item[1])):
            if not front or score > front[-1][1]:
                front.append((last, score))
        best = front[-400:]
    return best[-1][1], total


def rising(values: list[int]) -> int:
    from bisect import bisect_left
    tails: list[int] = []
    for value in values:
        place = bisect_left(tails, value)
        tails[place:place + 1] = [value]
    return len(tails)


def judge_document(markdown: str, answer: dict) -> dict:
    text = plain(markdown)
    whole = letters(text)
    result: dict = {"chars": len(whole)}
    missed: dict[str, list] = {}

    def share(name: str, wanted: list, found: list[bool]) -> None:
        if wanted:
            result[name] = [sum(found), len(wanted)]
            if not all(found):
                missed[name] = [item for item, ok in zip(wanted, found, strict=True) if not ok][:12]

    must = answer.get("must", [])
    places, position = [], 0
    for phrase in must:
        key = letters(phrase)
        place = whole.find(key, position)
        place = whole.find(key) if place < 0 else place
        places.append(place)
        position = max(position, place)
    share("must", must, [place >= 0 for place in places])
    if len(found := [place for place in places if place >= 0]) > 1:
        result["order"] = [rising(found), len(found)]

    read_tables = tables(markdown)
    rows = [[key for text_, _, _ in row if (key := cell_key(text_))] for table in read_tables for row in table]
    where: dict[str, list[int]] = defaultdict(list)
    for index, row in enumerate(rows):
        for key in set(row):
            where[key].append(index)
    if wanted := answer.get("numbers", []):
        every = numbers(text)
        # A line of plain text is a row as well: a reader sees the label and the number side by side.
        lines = [(letters(" ".join(cell[0] for cell in row)), numbers(" ; ".join(cell[0] for cell in row)))
                 for table in read_tables for row in table]
        lines += [(letters(line), numbers(line)) for line in text.split("\n") if not line.startswith("|") and len(line) < 5000]
        columns = [(letters(" ".join(column)), numbers(" ; ".join(column)))
                   for table in read_tables for column in grid_columns(table)]
        values = [next(iter(numbers(item["value"])), "") for item in wanted]
        share("value", wanted, [value in every for value in values])
        for name, places_ in (("row", lines), ("column", columns)):
            part = [(item, value, letters(item[name])) for item, value in zip(wanted, values, strict=True) if item.get(name)]
            share(name, [item for item, _, _ in part],
                  [any(value in held and label in line for line, held in places_) for _, value, label in part])
    counted = [cells_right(table, rows, where) for table in answer.get("tables", [])]
    if total := sum(count for _, count in counted):
        result["cells"] = [sum(right for right, _ in counted), total]
        if poor := [index for index, (right, count) in enumerate(counted) if right < count]:
            missed["tables"] = poor
    marked = [letters(line) for line in text.split("\n") if re.match(r"\s{0,3}#{1,6}\s", line)]
    headings = answer.get("headings", [])
    share("headings", headings, [any(letters(item) in line for line in marked) for item in headings])
    if absent := answer.get("absent", []):
        seen = [item for item in absent if letters(item) in whole]
        result["absent"] = [len(seen), len(absent)]
        if seen:
            missed["absent"] = seen
    if missed:
        result["missed"] = missed
    return result


def distance(left: str, right: str) -> int:
    """Edit distance, one row at a time."""
    import numpy
    if not left or not right:
        return len(left) + len(right)
    codes = numpy.fromiter(map(ord, right), dtype=numpy.int32)
    steps = numpy.arange(len(right) + 1)
    row = steps.copy()
    for number, char in enumerate(left, 1):
        new = numpy.empty_like(row)
        new[0] = number
        new[1:] = numpy.minimum(row[1:] + 1, row[:-1] + (codes != ord(char)))
        row = numpy.minimum.accumulate(new - steps) + steps
    return int(row[-1])


def judge_scan(markdown: str, answer: str, part: bool) -> dict:
    """`part`: the answer is one paragraph of the page, so it is compared with the best place in the text."""
    def marks(text: str) -> str:
        return re.sub(r"\s+", "", unicodedata.normalize("NFKC", text).translate(_MINUS))

    wanted = marks(answer)
    text = plain(re.sub(r"^\s*(?:\|[\s:|\-]+\||#{1,6}(?= )|[-*+](?= ))", "", markdown, flags=re.M))
    text = marks(re.sub(r"(?<!\\)\||\*\*", " ", text))
    if part:
        errors = part_distance(wanted, text)
        return {"cer": [errors, len(wanted)]}
    left, right = Counter(wanted), Counter(text)
    lost = max(sum((left - right).values()), sum((right - left).values()))
    return {"cer": [distance(wanted, text[:4 * len(wanted) + 1000]), len(wanted)], "lost": [lost, len(wanted)]}


def part_distance(wanted: str, text: str) -> int:
    import numpy
    if not text:
        return len(wanted)
    codes = numpy.fromiter(map(ord, text), dtype=numpy.int32)
    steps = numpy.arange(len(text) + 1)
    row = numpy.zeros_like(steps)  # the paragraph may start and end anywhere
    for number, char in enumerate(wanted, 1):
        new = numpy.empty_like(row)
        new[0] = number
        new[1:] = numpy.minimum(row[1:] + 1, row[:-1] + (codes != ord(char)))
        row = numpy.minimum.accumulate(new - steps) + steps
    return int(row.min())


# ---------------------------------------------------------------- commands


def load(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def run(args) -> None:
    docset, tree = args.docset.resolve(), args.tree.resolve()
    work = [(item, docset / "raw" / f"{item['id']}.{item['format']}", item["format"]) for item in load(docset / "manifest.jsonl")]
    work += [(item | {"format": "scan"}, docset / "scans" / f"{item['id']}.pdf", "pdf")
             for item in load(docset / "scans" / "manifest.jsonl")]
    if not work:
        raise SystemExit(f"no manifest in {docset}")
    if args.format:
        work = [item for item in work if item[0]["format"] in args.format.split(",")]
    if args.ids:
        work = [item for item in work if item[0]["id"] in args.ids.split(",")]
    part, parts = map(int, args.part.split("/"))
    if not 1 <= part <= parts:
        raise SystemExit("--part K/N needs 1 <= K <= N")
    done = {item["id"] for item in load(args.out)}
    args.out.parent.mkdir(parents=True, exist_ok=True)
    texts = args.out.with_suffix("")
    texts.mkdir(exist_ok=True)
    with args.out.open("a", encoding="utf-8") as out:
        for item, source, suffix in work[part - 1::parts]:
            if item["id"] in done:
                continue
            scan = item["format"] == "scan"
            answer_file = docset / "answers" / f"{item['id']}.json"
            answer = item if scan else json.loads(answer_file.read_text(encoding="utf-8")) if answer_file.is_file() else {}
            page = read(tree, source, suffix, texts / f"{item['id']}.json") if source.is_file() else {"error": "missing_file"}
            row = {"id": item["id"], "format": item["format"], "group": item.get("group", ""), "error": page.get("error", ""),
                   "seconds": page.get("seconds", 0)}
            if "message" in page:
                row["message"] = page["message"]
            if "markdown" in page:
                row |= (judge_scan(page["markdown"], answer["text"], answer.get("part", False)) if scan
                        else judge_document(page["markdown"], answer))
                row["omitted"] = page["omitted"]
            out.write(json.dumps(row, ensure_ascii=False) + "\n")
            out.flush()
            print(item["id"], row["error"] or "ok", row["seconds"], *(f"{name}={row[name][0]}/{row[name][1]}" for name in MEASURES
                                                                       if name in row), flush=True)


MEASURES = ("must", "order", "value", "row", "column", "cells", "headings", "absent", "cer", "lost")


def summary(rows: list[dict], by: str) -> dict[str, dict]:
    """Per group: files, opened, unsupported, and each measure as the mean over the files that have it."""
    groups: dict[str, list[dict]] = defaultdict(list)
    for row in rows:
        scan = row["format"] == "scan"
        if scan == (by == "scan"):
            groups[row["group"] if scan else row["format"]].append(row)
            groups["all"].append(row)
    result = {}
    for name in sorted(groups, key=lambda key: (key == "all", key)):
        items = groups[name]
        known = [row for row in items if row["error"] != UNKNOWN]
        opened = [row for row in known if not row["error"]]
        entry = {"files": len(items), "unsupp": len(items) - len(known),
                 "opened": len(opened) / len(known) if known else None}
        # A file that did not open has lost everything; one in an unknown format says nothing about reading.
        entry["good"] = (sum(not row["error"] and ratio(row.get("must"), 1.0) >= .9 and ratio(row.get("value"), 1.0) >= .9
                             for row in known) / len(known) if known and by != "scan" else None)
        for measure in MEASURES:
            shares = [ratio(row[measure]) for row in opened if measure in row]
            entry[measure] = statistics.fmean(shares) if shares else None
        entry["seconds"] = statistics.median(row["seconds"] for row in opened) if opened else None
        result[name] = entry
    return result


def ratio(pair, default: float = 0.0) -> float:
    return pair[0] / pair[1] if pair and pair[1] else default


def show_sum(args) -> None:
    before = load(args.a)
    after = load(args.b) if args.b else None
    if after is not None:
        shared = {row["id"] for row in before} & {row["id"] for row in after}
        before, after = ([row for row in rows if row["id"] in shared] for rows in (before, after))
    for by, names in (("format", ("opened", "good", "must", "order", "value", "row", "column", "cells", "headings", "absent")),
                      ("scan", ("opened", "cer", "lost"))):
        first, second = summary(before, by), summary(after, by) if after is not None else None
        if not first:
            continue
        table = second or first
        print(f"{by:14}{'files':>6}{'unsupp':>7}" + "".join(f"{name:>{15 if second else 9}}" for name in (*names, "seconds")))
        for group, entry in table.items():
            cells = []
            for name in (*names, "seconds"):
                value, old = entry[name], first.get(group, {}).get(name)
                shown = "-" if value is None else f"{value:.2f}" if name == "seconds" else f"{100 * value:.1f}"
                if second:
                    shown += "" if value is None or old is None else (
                        f" ({value - old:+.2f})" if name == "seconds" else f" ({100 * (value - old):+.1f})")
                cells.append(f"{shown:>{15 if second else 9}}")
            print(f"{group:14}{entry['files']:>6}{entry['unsupp']:>7}" + "".join(cells))
        print()
    if errors := Counter((row["format"], row["error"]) for row in after or before if row["error"] and row["error"] != UNKNOWN):
        print("errors: " + ", ".join(f"{name} {error} {count}" for (name, error), count in sorted(errors.items())))
    if after is not None:
        old = {row["id"]: row for row in before}
        worse = [row["id"] for row in after if (row["error"] and not old[row["id"]]["error"]) or any(
            name in row and name in old[row["id"]] and ratio(row[name]) < ratio(old[row["id"]][name]) - 1e-9
            for name in MEASURES[:7])]
        print(f"worse in some measure: {len(worse)}: {' '.join(worse[:60])}")


def show(args) -> None:
    row = next((row for row in load(args.out) if row["id"] == args.id), None)
    if row is None:
        raise SystemExit(f"{args.id} is not in {args.out}")
    print(json.dumps(row, ensure_ascii=False, indent=1))
    text = args.out.with_suffix("") / f"{args.id}.json"
    if text.is_file():
        print("\n" + json.loads(text.read_text(encoding="utf-8")).get("markdown", "")[:args.chars])


def main() -> None:
    if sys.argv[1:2] == ["child"]:
        child(*sys.argv[2:])
        return
    top = argparse.ArgumentParser(description="Judge how a source tree reads the document sample.")
    sub = top.add_subparsers(dest="command", required=True)
    one = sub.add_parser("run")
    one.add_argument("out", type=Path)
    one.add_argument("--format", help="formats with commas between; 'scan' for the page pictures")
    one.add_argument("--part", default="1/1")
    one.add_argument("--tree", type=Path, default=ROOT)
    one.add_argument("--docset", type=Path, default=Path(os.environ.get("DOCSET_DIR") or ROOT / "tmp" / "docset"))
    one.add_argument("--ids")
    one.set_defaults(act=run)
    two = sub.add_parser("sum")
    two.add_argument("a", type=Path)
    two.add_argument("b", type=Path, nargs="?")
    two.set_defaults(act=show_sum)
    three = sub.add_parser("show")
    three.add_argument("out", type=Path)
    three.add_argument("id")
    three.add_argument("--chars", type=int, default=3000)
    three.set_defaults(act=show)
    args = top.parse_args()
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    args.act(args)


if __name__ == "__main__":
    main()
