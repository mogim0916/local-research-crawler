"""Evaluate saved public reads and seeded edits offline."""

from __future__ import annotations

import argparse
import hashlib
import json
import random
import re
from collections import Counter
from dataclasses import replace
from pathlib import Path

from local_crawler.extraction import extract_html_page
from local_crawler.page_changes import PageCopy, compare, invalid_page

_LINK = re.compile(r"(?<!!)\[[^\[\]\n]{1,512}\]\(([^\s()]{1,4096})")
_WORD = re.compile(r"[^\W\d_]{2,}")
_DATE = re.compile(r"\d{4}[-./년] *\d\d?[-./월] *\d\d?")
_AMOUNT = re.compile(r"[$€¥£₩] *\d[\d,.]*|\d[\d,.]* *(?:원|円|%|USD|EUR|KRW)")
_NUMBER = re.compile(r"\d{1,12}")
_URL = re.compile(r"https?://\S+")
_PERIODS = {"hour": ("now", "later", "later2"), "days": ("old", "now", "again")}


def index(folder):
    rows = {}
    for name in ("index.jsonl", "index2.jsonl"):
        if (file := folder / name).exists():
            for line in file.read_text(encoding="utf-8").splitlines():
                row = json.loads(line)
                if not row.get("problem") and re.fullmatch(r"[\w-]+", key := row["id"]):
                    if name == "index2.jsonl":
                        # Later captures reuse the first pair's names for response metadata.
                        row = {k.replace("now_", "later_").replace("again_", "later2_"): v for k, v in row.items()}
                    rows.setdefault(key, {}).update(row)
    return rows


def readings(folder, key, row):
    copies, errors, cache = {}, {}, {}
    for kind in ("old", "now", "again", "later", "later2"):
        path = folder / f"{key}.{kind}.html"
        if not path.is_file():
            continue
        url = row.get(kind + "_url") or row["url"]
        content_type = row.get(kind + "_type") or row.get("content_type", "")
        try:
            raw = path.read_bytes()
            identity = url, content_type, hashlib.sha256(raw).digest()
            if identity not in cache:
                page = extract_html_page(raw, url, content_type=content_type)
                cache[identity] = PageCopy(url, page["markdown"], page.get("title") or "")
            copy = replace(cache[identity], taken_at=row.get(kind + "_at") or 0)
            if error := invalid_page(copy):
                errors[kind] = error
            else:
                copies[kind] = copy
        except Exception as exc:
            errors[kind] = type(exc).__name__
    return copies, errors


def edits(key, page, again):
    """Choose shared lines independently of the comparator. Replay the exact edit in both samples."""
    rng = random.Random("20261227-" + key)
    common = set(again.markdown.splitlines())
    rows = [s for s in page.markdown.splitlines() if s in common and s.strip() and len(s) < 8192]
    if not rows:
        return
    rng.shuffle(rows)
    for name, pattern in (("number", _NUMBER), ("amount", _AMOUNT), ("date", _DATE),
                          ("word", _WORD), ("link", _LINK)):
        for line in rows:
            matches = list(pattern.finditer(line if name == "link" else _URL.sub(lambda m: " " * len(m[0]), line)))
            if not matches:
                continue
            m = rng.choice(matches)
            i, j = m.span(1 if name == "link" else 0)
            value = line[i:j]
            if name == "link":
                value = value.split("#")[0] + "#section-58"
            elif name == "word":
                value += "수정"
            else:
                value = re.sub(r"\d", lambda d: str((int(d[0]) + 1) % 10), value, count=1)
            if value != line[i:j]:
                yield name, line, line[:i] + value + line[j:]
            break
    prose = [s for s in rows if "](" not in s and _WORD.search(s) and not s.startswith(("#", "|", "-"))]
    if prose:
        line = prose[0]
        yield "negation", line, _WORD.sub(r"not \g<0>", line, count=1)
    for kind, prefix, extra in (("sentence", "", "일정이 확정되었습니다."), ("row", "|", "| 기온 | 21°C |"),
                                ("entry", ("- ", "* ", "+ "), "- 야외 공연")):
        pool = [s for s in rows if s.startswith(prefix)] if prefix else prose
        if pool:
            yield kind + "+", pool[0], pool[0] + "\n" + extra
            if len(rows) > 1:
                yield kind + "-", pool[-1], ""


def edit(copy, line, value):
    rows = copy.markdown.splitlines()
    i = rows.index(line)
    rows[i:i + 1] = value.splitlines()
    return replace(copy, markdown="\n".join(rows))


def evaluate(key, copies, details):
    result = {}
    for period, names in _PERIODS.items():
        if set(names[:2]) <= copies.keys():
            old, new = (copies[n] for n in names[:2])
            delta = compare(old, new, again=copies.get(names[2]))
            result[period] = {"reported": delta.status == "changed",
                              "repeat": names[2] in copies and new.url == copies[names[2]].url}
            if details and delta.text:
                lines = [x for x in delta.text.splitlines()[2:] if x.startswith(("+", "-"))]
                result[period]["examples"] = [x[:150] for x in (lines[:3] + lines[-2:] if len(lines) > 5 else lines)]
    if "now" in copies and "again" in copies and copies["now"].url == copies["again"].url:
        old, again = copies["now"], copies["again"]
        result["edits"] = {}
        for kind, line, value in edits(key, old, again):
            delta = compare(old, edit(old, line, value), again=edit(again, line, value))
            miss = delta.status != "changed"
            result["edits"][kind] = miss
            if details and miss:
                result.setdefault("misses", {})[kind] = dict(
                    line=line[:180], reasons=sorted({x.reason for x in delta.ignored}))
    return result


def totals(pages):
    out = {}
    for period in _PERIODS:
        rows = [p[period] for p in pages.values() if period in p]
        out[period] = dict(pairs=len(rows), repeated=sum(x["repeat"] for x in rows),
                           reported=sum(x["reported"] for x in rows))
    attempts, misses = Counter(), Counter()
    for page in pages.values():
        for kind, miss in page.get("edits", {}).items():
            attempts[kind] += 1
            misses[kind] += miss
    out["edits"] = dict(count=attempts.total(), missed=misses.total(), attempts=attempts, misses=misses)
    return out


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--list", action="store_true")
    parser.add_argument("--start", type=int, default=0)
    parser.add_argument("--stop", type=int)
    args = parser.parse_args()
    pages = {}
    for key, row in list(index(args.folder).items())[args.start:args.stop]:
        copies, errors = readings(args.folder, key, row)
        pages[key] = evaluate(key, copies, args.list)
        if errors:
            pages[key]["errors"] = errors
    out = totals(pages) | {"errors": {key: p["errors"] for key, p in pages.items() if "errors" in p}}
    if args.list:
        out["pages"] = pages
    print(json.dumps(out, ensure_ascii=False))


if __name__ == "__main__":
    main()
