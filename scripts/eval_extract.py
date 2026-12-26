"""Offline extraction benchmark. Run needs the product. Score and replay only need the saved JSONL.

Pass a case directory or the parent of the language directories. Pass the orders directory
separately. Results include the source shown to the model, so the checks can be repeated
without the HTML, a model, or the product's evidence decisions.
"""

from __future__ import annotations

import argparse
import asyncio
from collections import Counter, defaultdict
from dataclasses import asdict
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from html import unescape
import json
from pathlib import Path
import re
import time
import unicodedata

ABSENT = object()
MAX_ROW = 32 << 20
QUOTES = str.maketrans("", "", "\"'‘’“”„‟«»‹›「」『』\x60")
NUMBER = re.compile(r"[+-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?(?:[eE][+-]?\d+)?")
DATE = re.compile(r"(?<!\d)(\d{4})\s*[-./년年]\s*(\d{1,2})\s*[-./월月]\s*(\d{1,2})(?!\d)[일日]?")
DAY_FIRST = re.compile(r"(?<![\d.])(\d{1,2})\.\s?(\d{1,2})\.\s?(\d{4})(?!\d)")
LIST_COMMA = re.compile(r"(?<!\d),|,(?!\d)")
TAG = re.compile(r"</?([a-zA-Z][a-zA-Z0-9]*)(?:\s[^<>]*)?/?>")
ESCAPED = re.compile(r"\\([!-/:-@\[-\x60{-~])")
MONTHS = "January February March April May June July August September October November December".split()
MONTH = "(?:" + "|".join(f"{m[:3]}(?:{m[3:]})?" for m in MONTHS) + ")"
ORDINAL = r"(\d\d?)(st|nd|rd|th)?"
NAMED_DATE = re.compile(
    rf"\b(?:({MONTH})\.?[^\S\r\n]+{ORDINAL}|{ORDINAL}[^\S\r\n]+({MONTH})\.?),?[^\S\r\n]+(\d{{4}})\b", re.I
)
UNITS = {"십": 10, "백": 100, "천": 1000, "만": 10000, "억": 100000000, "조": 1000000000000}


def readable(text):
    """Our Markdown as people read it: large tables are HTML in it, and marks that belong to the text are escaped."""
    return ESCAPED.sub(r"\1", unescape(TAG.sub(lambda m: "" if m[1].lower() in ("a", "span", "sup", "sub", "strong", "b", "i", "em") else " ", text)))


def clean(value):
    return unicodedata.normalize("NFKC", str(value)).strip()


def text_key(value):
    """Spaces, quotes and the commas of a list do not matter: an address may stand on one line or on three."""
    text = LIST_COMMA.sub("", clean(value).casefold().translate(QUOTES))
    return "".join(text.split()).rstrip(".,!?;:。…")


def day(value):
    s = readable(clean(value)).strip().rstrip(".")
    match = DATE.fullmatch(s)
    try:
        if match:
            return date(*map(int, match.groups()))
        if dotted := DAY_FIRST.fullmatch(s):
            return date(int(dotted[3]), int(dotted[2]), int(dotted[1]))
        if named := NAMED_DATE.fullmatch(s):
            name = (named[1] or named[6])[:3].title()
            month = next(i for i, m in enumerate(MONTHS, 1) if m.startswith(name))
            ordinal = int(named[2] or named[4])
            suffix = named[3] or named[5]
            ending = "th" if 11 <= ordinal <= 13 else {1: "st", 2: "nd", 3: "rd"}.get(ordinal % 10, "th")
            if suffix and suffix.lower() != ending:
                return None
            return date(int(named[7]), month, ordinal)
        return datetime.fromisoformat(s).date()
    except ValueError:
        return None


def number(value):
    s = clean(value).replace("−", "-").removesuffix("%").strip()
    if len(s) <= 128 and NUMBER.fullmatch(s):
        try:
            result = Decimal(s.replace(",", ""))
            return result if abs(result.adjusted()) < 1000 else None
        except InvalidOperation:
            pass
    return None


def numbers(s):
    """Keep numeric boundaries. Also read grouped Korean amounts such as 1만 3900 and 1백2만."""
    for match in NUMBER.finditer(s.replace("−", "-")):
        raw = match[0]
        if raw.startswith("-") and match.start() and s[match.start() - 1].isdigit():
            raw = raw[1:]  # range or date
        part = number(raw)
        if part is None:
            continue
        yield part
        pos = match.end()
        total = group = 0
        for _ in range(8):
            unit = UNITS.get(s[pos:pos + 1])
            if not unit:
                break
            if unit >= 10000:
                total += (group + part) * unit
                group = 0
            else:
                group += part * unit
            yield total + group
            pos += 1
            while pos < len(s) and s[pos] == " ":
                pos += 1
            following = NUMBER.match(s, pos)
            if not following:
                break
            part = number(following[0])
            if part is None:
                break
            yield total + group + part
            pos = following.end()


def same(want, got, kind):
    if got is ABSENT:
        return False
    if want is None or got is None or isinstance(want, bool) or isinstance(got, bool):
        return got is want
    if kind == "enum" and isinstance(want, (int, float)):
        return want == got
    if kind in ("integer", "number"):
        return number(want) is not None and number(want) == number(got)
    if kind == "date" and day(want):
        return day(want) == day(got)
    return isinstance(got, str) and text_key(want) == text_key(got)


def pointer(path, key):
    return path + "/" + str(key).replace("~", "~0").replace("/", "~1")


def leaves(value, path=""):
    if isinstance(value, (dict, list)):
        items = value.items() if isinstance(value, dict) else enumerate(value)
        for key, child in items:
            yield from leaves(child, pointer(path, key))
    else:
        yield path, value


def assignment(cost):
    """Hungarian minimum cost assignment, one distinct column per row, columns >= rows."""
    n, m = len(cost), len(cost[0])
    u, v = [0] * (n + 1), [0] * (m + 1)
    owner, prev = [0] * (m + 1), [0] * (m + 1)
    for i in range(1, n + 1):
        owner[0] = i
        best = [float("inf")] * (m + 1)
        seen = set()
        col = 0
        while owner[col]:
            seen.add(col)
            row = owner[col]
            for j in range(1, m + 1):
                if j in seen:
                    continue
                reduced = cost[row - 1][j - 1] - u[row] - v[j]
                if reduced < best[j]:
                    best[j], prev[j] = reduced, col
            nxt = min((j for j in range(1, m + 1) if j not in seen), key=best.__getitem__)
            delta = best[nxt]
            for j in range(m + 1):
                if j in seen:
                    u[owner[j]] += delta
                    v[j] -= delta
                else:
                    best[j] -= delta
            col = nxt
        while col:
            owner[col] = owner[prev[col]]
            col = prev[col]
    return {row - 1: j - 1 for j, row in enumerate(owner[1:], 1) if row}


def field_type(schema, value):
    if schema.get("format") == "date":
        return "date"
    if "enum" in schema:
        return "enum"
    kind = schema.get("type")
    if isinstance(kind, list):
        choices = [t for t in kind if t != "null"]
        kind = choices[0] if len(choices) == 1 else None
    return kind or {
        str: "string", int: "integer", float: "number", bool: "boolean", list: "array", dict: "object"
    }.get(type(value), "null")


def fields(schema, expected, result, alternatives, *, matched=None):
    """Grade by reference path, recording correct result paths only after lists have been paired."""
    definitions = schema.get("$defs", {})

    def compare(spec, want, got, path, output=None):
        # Trial pairings for the assignment cost must not credit a losing candidate.
        def child_path(key):
            return pointer(output, key) if output is not None else None

        if "anyOf" in spec:
            spec = next((s for s in spec["anyOf"] if s.get("type") != "null"), {})
        if "$ref" in spec:
            spec = definitions[spec["$ref"].split("/")[-1]]
        kind = field_type(spec, got if want is ABSENT else want)
        if isinstance(want, dict) or (want is ABSENT and isinstance(got, dict)):
            left = want if isinstance(want, dict) else {}
            right = got if isinstance(got, dict) else {}
            for key in left.keys() | right.keys():
                child = spec.get("properties", {}).get(key, {})
                yield from compare(child, left.get(key, ABSENT), right.get(key, ABSENT),
                                   pointer(path, key), child_path(key))
            if not left and not right:
                yield kind, want == got, False
        elif isinstance(want, list) or (want is ABSENT and isinstance(got, list)):
            left = want if isinstance(want, list) else []
            right = got if isinstance(got, list) else []
            child = spec.get("items", {})
            if not left and not right:
                yield kind, want == got, False
                return
            if len(left) > 60 or len(right) > 4096:
                raise ValueError("목록 크기가 평가 범위를 벗어났습니다.")

            def cost(i, value):
                return -sum(ok for _, ok, _ in compare(child, left[i], value, pointer(path, i)))

            pairs = {}
            if left and right:
                pad = [0] * max(0, len(left) - len(right))
                pairs = assignment([[cost(i, item) for item in right] + pad for i in range(len(left))])
            for i, item in enumerate(left):
                j = pairs.get(i, len(right))
                yield from compare(child, item, right[j] if j < len(right) else ABSENT, pointer(path, i), child_path(j))
            used = set(pairs.values())
            for j, item in enumerate(right):
                if j not in used:
                    yield from compare(child, ABSENT, item, pointer(path, j))
        else:
            ok = want is not ABSENT and any(same(v, got, kind) for v in (want, *alternatives.get(path, ())))
            if ok and output is not None and matched is not None:
                matched.add(output)
            yield kind, ok, want is None and got is not None and got is not ABSENT

    yield from compare(schema, expected, result, "", "")


class Contents:
    """Lexical checks only. No model evidence, missing reasons or expected answers enter this index."""

    def __init__(self, parts):
        chunks = [readable(clean(x)) for x in parts if x is not None]
        self.raw = "\n".join(chunks)
        self.text = "\n".join(text_key(x) for x in chunks)
        self.numbers = set(numbers(self.raw))
        self.dates = {day(m[0]) for pattern in (DATE, DAY_FIRST, NAMED_DATE) for m in pattern.finditer(self.raw)}

    def contains(self, value):
        if isinstance(value, bool):
            terms = ("true", "yes", "예", "가능", "지원", "제공", "동의한다", "할 수 있", "해 드려") if value else (
                "false", "no", "아니", "불가", "없", "않", "전용", "만 가능"
            )
            return any(re.search(rf"(?<![a-z]){term}(?![a-z])", self.raw, re.I) for term in terms)
        if isinstance(value, (int, float)):
            return number(value) in self.numbers
        if clean(value).isdecimal():
            return bool(re.search(rf"(?<!\d){re.escape(clean(value))}(?!\d)", self.raw))
        key = text_key(value)
        if not key:
            return False
        if key in self.text:
            return True
        if parsed := day(value):
            return parsed in self.dates
        return False


def score(rows):
    totals = Counter()
    groups = {name: defaultdict(Counter) for name in ("type", "language", "kind")}
    invented, bait_hits = [], []
    cost = 0.0
    for row in rows:
        totals["pages"] += 1
        failed = bool(row.get("error"))
        totals["errors"] += failed
        cost += row.get("usage", {}).get("estimated_usd", 0)
        result = row["result"]
        schema = row.get("schema")
        matched = set()
        if schema:
            grades = fields(schema, row["expected"], result, row.get("alternatives", {}), matched=matched)
        else:
            # Prompt answers have no field paths. A substring hit cannot vouch for the rest of a sentence.
            # JSON numbers can round-trip as either int or float. In Python booleans also compare
            # equal to 0 and 1, so distinguish them before testing exact numeric equality.
            expected = {(isinstance(v, bool), v) for fact in row["expected"] for v in [fact["value"]]
                        if not isinstance(v, (list, dict))}
            matched = {path for path, v in leaves(result) if (isinstance(v, bool), v) in expected}
            answer = Contents(v for _, v in leaves(result))
            grades = [(field_type({}, f["value"]), answer.contains(f["value"]), False) for f in row["expected"]]
        for kind, right, unexpected in grades:
            totals["non_null_when_null"] += unexpected
            for group in (totals, groups["type"][kind], groups["language"][row["language"]], groups["kind"][row["kind"]]):
                group["fields"] += 1
                group["right"] += right and not failed

        source = row["source"]
        page = Contents([source["markdown"], source.get("title"), *(f["value"] for f in source.get("facts", []))])
        for path, value in leaves(result):
            if value is not None and path not in matched and not page.contains(value):
                invented.append({"id": row["id"], "path": path, "value": value})
        if row.get("bait"):
            answer = Contents(v for _, v in leaves(result))
            for _, value in leaves(row["bait"]):
                if value is not None and answer.contains(value):
                    bait_hits.append({"id": row["id"], "value": value})

    def ratio(c):
        return {"right": c["right"], "fields": c["fields"], "accuracy": c["right"] / c["fields"] if c["fields"] else None}

    return {
        "pages": totals["pages"], "errors": totals["errors"], **ratio(totals),
        **{f"by_{name}": {k: ratio(v) for k, v in sorted(group.items())} for name, group in groups.items()},
        "non_null_when_null": totals["non_null_when_null"], "estimated_usd": round(cost, 10),
        "invented": len(invented), "invented_values": invented, "bait_hits": bait_hits,
    }


def read_rows(path):
    with path.open("rb") as stream:
        while line := stream.readline(MAX_ROW + 1):
            if len(line) > MAX_ROW:
                raise ValueError("평가 자료 한 줄이 너무 큽니다.")
            if line.strip():
                yield json.loads(line)


def cases(directory, split, ids):
    """The main sample and the orders challenge have different denominators."""
    manifests = [directory / "cases.jsonl"]
    if not manifests[0].exists():
        manifests = sorted(p for p in directory.glob("*/cases.jsonl") if p.parent.name != "orders")
    selected = {}
    for path in manifests:
        for case in read_rows(path):
            key = case["id"]
            if case["split"] != split or ids and key not in ids:
                continue
            if key in selected:
                raise ValueError(f"중복된 평가 ID {key}")
            selected[key] = (path.parent, case)
    if not selected or ids - selected.keys():
        raise ValueError("해당 분할에서 평가 대상을 찾지 못했습니다. " + ", ".join(sorted(ids - selected.keys())))
    return selected.values()


def page_path(directory, name):
    """Files are relative to a case directory, the extract set, or its sibling refset."""
    name = Path(name)
    if name.is_absolute() or name.drive or name.suffix.lower() not in (".htm", ".html"):
        raise ValueError("저장한 HTML 상대 경로가 필요합니다.")
    roots = (directory, directory.parent, directory.parent.parent / "refset")
    for base in (directory, directory.parent, directory.parent.parent):
        path = (base / name).resolve()
        if any(path.is_relative_to(root.resolve()) for root in roots) and path.is_file():
            return path
    raise FileNotFoundError(name)


def read_source(path, url, content_type, limit):
    from local_crawler.extraction import extract_html_page
    from local_crawler.page_facts import page_facts
    from local_crawler.page_formats import PageOptions, write_page
    from local_crawler.page_source import ParsedPage
    from local_crawler.structured_extract import Source

    with path.open("rb") as stream:
        raw = stream.read(limit + 1)
    if len(raw) > limit:
        raise ValueError("평가 페이지가 너무 큽니다.")
    page = ParsedPage(raw, url, content_type)
    facts = page_facts(page)
    whole = write_page(page, PageOptions(only_main=False, pictures=False))
    title = extract_html_page(raw, url, content_type=content_type).get("title") or ""
    return Source(whole["markdown"], url, title, facts)


async def run(args):
    from local_crawler.config import Settings
    from local_crawler.model_provider import ModelProvider
    from local_crawler.structured_extract import extract_values

    ids = {key.strip() for key in args.ids.split(",") if key.strip()}
    selected = cases(args.directory.resolve(), args.split, ids)
    settings = Settings.from_env()
    provider = ModelProvider(settings)
    indexes = {}
    queue = iter(selected)

    async def worker(stream):
        for directory, case in queue:
            start = time.monotonic()
            row = dict(case, result=None, source={"markdown": ""}, evidence=[], missing=[], warnings=[], usage={},
                       language=case.get("language") or case.get("lang") or directory.name, error=None)
            try:
                path = page_path(directory, case["file"])
                index = path.with_name("index.jsonl")
                if index.is_file() and index not in indexes:
                    indexes[index] = {r["id"]: r for r in read_rows(index)}
                meta = indexes.get(index, {}).get(path.stem, {})
                row["language"] = meta.get("language") or row["language"]
                content_type = case.get("content_type") or meta.get("content_type", "")
                source = await asyncio.to_thread(read_source, path, case["url"], content_type, settings.max_download_bytes)
                row["source"] = asdict(source)
                async with asyncio.timeout(125):
                    extraction = await extract_values(provider, source, schema=case.get("schema"),
                                                      prompt=case.get("prompt") or "", seconds=120)
                data = asdict(extraction)
                row.update(result=data.pop("data"), **data)
            except Exception as exc:
                # Raw exceptions can include request details and local paths.
                row["error"] = getattr(exc, "error_code", None) or type(exc).__name__
            row["seconds"] = round(time.monotonic() - start, 4)
            stream.write(json.dumps(row, ensure_ascii=False, allow_nan=False) + "\n")
            stream.flush()

    try:
        with args.out.open("x", encoding="utf-8", newline="\n") as stream:
            async with asyncio.TaskGroup() as tasks:
                workers = [tasks.create_task(worker(stream)) for _ in range(min(args.jobs, len(selected)))]
            if any(task.cancelled() for task in workers):
                raise asyncio.CancelledError
    finally:
        await provider.aclose()


def main(argv=None):
    parser = argparse.ArgumentParser(description="저장한 페이지의 구조화 추출 평가")
    commands = parser.add_subparsers(dest="command", required=True)
    execute = commands.add_parser("run", help="저장 페이지에서 추출하고 결과를 JSONL로 저장")
    execute.add_argument("--set", required=True, type=Path, dest="directory")
    execute.add_argument("--split", choices=("dev", "hold"), required=True)
    execute.add_argument("--out", required=True, type=Path, help="새 결과 파일")
    execute.add_argument("--ids", default="")
    execute.add_argument("--jobs", type=int, choices=range(1, 17), default=4)
    report = commands.add_parser("score", aliases=["replay"], help="모델을 호출하지 않고 저장된 결과를 채점")
    report.add_argument("file", type=Path)
    args = parser.parse_args(argv)
    if args.command == "run":
        asyncio.run(run(args))
    else:
        print(json.dumps(score(read_rows(args.file)), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
