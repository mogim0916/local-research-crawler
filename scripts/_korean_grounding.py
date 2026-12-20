"""Independent, conservative checks for the simple Korean HTML fixtures.

The extractor is used by the caller to reproduce the coordinate system. Neither
the document classifier nor the product table/intent rules supply the answers
here. Unsupported markup and ambiguous table identities receive no row credit.
"""
from __future__ import annotations

import csv
from functools import lru_cache
from hashlib import sha256
from html import unescape
import json
from pathlib import Path
import re
from typing import NamedTuple

from lxml import html


RUBRIC = Path(__file__).resolve().parents[1] / "docs/benchmarks/korean-evidence-audit-v1.tsv"
RUBRIC_SHA = "597c12e0bd6c4d1eda95367f1eb24aabdfacbdda8dcf685446dd5ef998f636db"
DIRECTIONS = {"S": "support_claim", "N": "neutral_check_or_info", "R": "refute_or_correct"}
STANCES = {"S": "supports", "C": "contradicts", "I": "inconclusive", "?": None}
Span = tuple[int, int]


def digest(text: str) -> str:
    return sha256(text.encode()).hexdigest()


def fingerprint(case: dict) -> str:
    return digest(json.dumps(case, sort_keys=True, separators=(",", ":"), ensure_ascii=False))


@lru_cache(maxsize=1)
def rubric() -> dict:
    text = RUBRIC.read_text(encoding="utf-8")
    if digest(text) != RUBRIC_SHA:
        raise ValueError("Supplementary Korean rubric changed")
    return {r["case_sha256"]: r for r in csv.DictReader(text.splitlines(), delimiter="\t")}


def target(case: dict) -> dict:
    # Bind the review to the whole question, conditions, source and labels.
    # A changed synthetic input with the same ID cannot inherit the answer.
    review = rubric().get(fingerprint(case), {})
    role = review.get("delivery") or {
        "hold": "hold", "allow": "literal", "informational_negative": "info",
    }[case["expected"]]
    direction = DIRECTIONS.get(review.get("direction"))
    stance = STANCES.get(review.get("stance"))
    # A cancelled event defeats the premise of a start-time question. Its
    # actual start time remains unknown. A yes/no opening question differs.
    closed_time = role == "info" and stance == "contradicts" and "몇시" in _fold(case["query"])
    return {
        "reviewed": bool(review),
        "delivery": role,
        "direction": direction,
        "stance": stance,
        "premise_stance": stance if closed_time else None,
        "requested_time_stance": "inconclusive" if closed_time else None,
        "stance_deferred": review.get("stance") == "?",
        "correction_expected": role == "info" or role == "quote" and stance == "contradicts",
        "required": list(filter(None, review.get("required", "").split("|"))),
        "distractors": list(filter(None, review.get("distractors", "").split("|"))),
    }


def _fold(text: str) -> str:
    # Whitespace between two numbers, and punctuation followed by a space,
    # are boundaries. Never turn "1 25" into "125" or a list into a decimal.
    return re.sub(r"(?<![\d.,:])\s+|\s+(?![\s\d])", "", " ".join(text.split()))


def contains(term: str, text: str) -> bool:
    """Stricter than the frozen lexical score. No sign or numeric suffix loss."""
    word, source = _fold(term), _fold(text)
    if not word:
        return False
    with_unit = re.fullmatch(r"[\d,.]+(?:[가-힣a-zA-Z]+|%)", word)
    for match in re.finditer(re.escape(word), source):
        # Every boundary rule needs at most two characters on either side.
        # Repeated hits inside one long number must not rescan the whole prefix.
        start, end = match.span()
        before, after = source[max(0, start - 2):start], source[end:end + 2]
        if word[0].isdigit() and re.search(r"[\d+±−～~∼–—-]$|\d[.,:/]$|^\.$", before):
            continue
        if word[-1].isdigit() and re.match(r"\d|[.,:/]\d|[～~∼–—-]\d", after):
            continue
        if word.startswith("가능") and before.endswith("불"):
            continue
        if with_unit and re.match(r"(?:입(?!니)|짜리|[a-zA-Z])", after):
            continue
        return True
    return False


def span(value, body: str) -> Span:
    if (not isinstance(value, list) or len(value) != 2
            or not all(type(i) is int for i in value)
            or not 0 <= value[0] < value[1] <= len(body)):
        raise ValueError("invalid_range")
    return tuple(value)


def covers(outer: Span, inner: Span) -> bool:
    return outer[0] <= inner[0] < inner[1] <= outer[1]


def _trim(body: str, area: Span) -> Span:
    a, b = area
    text = body[a:b]
    return a + len(text) - len(text.lstrip()), a + len(text.rstrip())


def headings(body: str, start: int) -> list[str]:
    path = {}
    for match in re.finditer(r"(?m)^(#{1,6})[ \t]+(.+)$", body):
        if match.start() > start:
            break
        depth = len(match[1])
        path = {d: v for d, v in path.items() if d < depth}
        path[depth] = match[2].strip()
    return list(path.values())


class Row(NamedTuple):
    area: Span
    cells: list[Span]


class Table(NamedTuple):
    area: Span
    header: Row
    data: list[Row]


_TABLE = re.compile(r"<table\b[^>]*>.*?</table>|(?:^\|[^\n]*\|[ \t]*(?:\n|$)){3,}", re.M | re.S | re.I)
_TR = re.compile(r"<tr\b[^>]*>.*?</tr>|^\|[^\n]*\|[ \t]*$", re.M | re.S | re.I)
_CELL = re.compile(r"<t[dh]\b[^>]*>([^<>]*)</t[dh]>|(?<=\|)([^|\n]+)(?=\|)", re.I)


def tables(root, body: str) -> list[Table]:
    """Bind extracted cells to an unmerged DOM table in document order."""
    originals = root.xpath("descendant-or-self::table")
    matches = list(_TABLE.finditer(body))
    if len(originals) != len(matches):
        return []
    found = []
    for node, match in zip(originals, matches):
        if node.xpath(".//*[@rowspan or @colspan] | .//table"):
            continue
        dom = [[" ".join(cell.text_content().split()) for cell in tr.xpath("./th|./td")]
               for tr in node.xpath(".//tr")]
        rows = []
        for tr in _TR.finditer(body, *match.span()):
            if re.fullmatch(r"[| :\t-]+", tr[0]):
                continue
            cells = [_trim(body, cell.span(cell.lastindex))
                     for cell in _CELL.finditer(body, *tr.span())]
            rows.append(Row(_trim(body, tr.span()), cells))
        extracted = [[" ".join(unescape(body[a:b]).split()) for a, b in row.cells] for row in rows]
        if (len(rows) >= 2 and extracted == dom and all(dom[0])
                and all(len(row) == len(dom[0]) for row in dom)):
            found.append(Table(_trim(body, match.span()), rows[0], rows[1:]))
    return found


def context(row: dict, body: str, visible: Span, parsed: list[Table], limit: int) -> list[Span]:
    """Validate hashes *and* ownership before allowing displayed labels to help."""
    evidence = row.get("table_evidence")
    structure = row.get("table_structure")
    if evidence is None and structure not in {"source_cell", "source_row"}:
        return []
    if not isinstance(evidence, dict) or structure not in {"source_cell", "source_row"}:
        raise ValueError("missing_table_identity")
    area = span(evidence["table_char_range"], body)
    table = next((t for t in parsed if t.area == _trim(body, area)), None)
    if table is None or not covers(area, visible):
        raise ValueError("table_range")
    if "table_text_sha256" in evidence and digest(body[slice(*area)]) != evidence["table_text_sha256"]:
        raise ValueError("table_sha")
    cell = structure == "source_cell"
    bound = span(evidence["row_char_range"], body) if cell else visible
    data = next((r for r in table.data if r.area == _trim(body, bound)), None)
    if data is None or not covers(area, bound) or not covers(bound, visible):
        raise ValueError("row_range")
    if digest(body[slice(*bound)]) != evidence["row_text_sha256"]:
        raise ValueError("row_sha")
    if cell and (_trim(body, visible) not in data.cells
                 or digest(body[slice(*visible)]) != evidence["cell_text_sha256"]):
        raise ValueError("cell_range_or_sha")
    if not cell and ("row_char_range" in evidence or "cell_text_sha256" in evidence):
        raise ValueError("unexpected_cell_fields")
    labels, seen, total = [], set(), 0
    for label in evidence["context"]:
        ref = span(label["char_range"], body)
        text = body[slice(*ref)]
        total += len(text)
        if ref in seen or len(seen) >= 8 or total > min(limit, 4000):
            raise ValueError("context_budget_or_duplicate")
        seen.add(ref)
        if digest(text) != label["text_sha256"] or label.get("text", text) != text:
            raise ValueError("context_text_or_sha")
        key = _trim(body, ref)
        header = table.header
        kind = label["kind"]
        if kind == "row_label_cell":
            valid = key in data.cells and key != _trim(body, visible)
        elif kind == "header_cell":
            valid = key in header.cells and (
                not cell or header.cells.index(key) == data.cells.index(_trim(body, visible)))
        elif kind in {"header_row", "explicit_header_row"}:
            valid = key == header.area
        elif kind == "heading":
            valid = ref[1] <= area[0] and text.strip("# \n") in headings(body, area[0])
        elif kind == "caption":
            caption = re.compile(r"<caption\b[^>]*>([^<>]*)</caption>", re.I).search(
                body, area[0], header.area[0])
            valid = caption and key in {caption.span(), _trim(body, caption.span(1))}
        else:
            # Rowspans, footnotes and exterior units need separately reviewed bindings.
            valid = False
        if not valid:
            raise ValueError("context_ownership")
        if "text" in label:
            labels.append(ref)
    return labels


def _row_match(table: Table, row: Row, body: str, visible: list[Span], terms: list[str]) -> bool:
    def shown(cell):
        return any(covers(piece, cell) for piece in visible)

    if not all(shown(cell) for cell in row.cells):
        return False
    values = [body[a:b] for a, b in row.cells]
    # Keep a unit in a header bound to the actual value column. A number by
    # itself is insufficient if its label is absent or belongs to another field.
    headers = table.header.cells
    if visible[0] in row.cells and not shown(headers[row.cells.index(visible[0])]):
        return False
    quantity_columns = {i for i, value in enumerate(values)
                        if re.fullmatch(r"[\d.,+−-]+", value)}
    for i in quantity_columns:
        if not shown(headers[i]):
            return False
    for term in terms:
        # Literal table values and statuses must be whole cells. In particular
        # "확정" in "미확정" and "50매" in a correction note are not values.
        if any(_fold(term) == _fold(value) for value in values):
            continue
        if re.fullmatch(r"\d{4}년", term) and any(contains(term, v) for v in values):
            continue
        if not any(shown(h) and _fold(term) == _fold(body[slice(*h)])
                   and i in quantity_columns and values[i] in terms
                   for i, h in enumerate(headers)):
            return False
    return True


def grounded(case: dict, root, body: str, parsed: list[Table], visible: list[Span],
             terms: list[str]) -> bool:
    """One complete source sentence or one complete row, never pooled snippets."""
    if not terms:
        return False
    if root.xpath("descendant-or-self::table") and (
        re.search(r"표|행|줄", case["query"]) or any(
            covers(t.area, visible[0]) for t in parsed
        )
    ):
        terms = terms + re.findall(r"(?<!\d)\d{4}년", case["query"])
        return sum(_row_match(t, row, body, visible, terms)
                   for t in parsed for row in t.data) == 1
    dom = _fold(root.text_content())
    matches = list(re.finditer(r"[^\n]+?(?:[.!?。](?=\s|$)|(?=\n|$))", body))
    for index, match in enumerate(matches):
        a, b = _trim(body, match.span())
        if a >= b or not covers(visible[0], (a, b)):
            continue
        sentence = body[a:b]
        if (not sentence.startswith(("#", "|", "<")) and _fold(sentence) in dom
                and all(contains(word, sentence) for word in terms)):
            if index + 1 < len(matches):
                following = matches[index + 1]
                if (re.match(r"\s*(?:단[,，]|다만[,，\s]|예외[:：])", following[0])
                        and not covers(visible[0], _trim(body, following.span()))):
                    continue
            return True
    return False


def source_dom(case: dict):
    root = html.fromstring(case["html"])
    for node in root.xpath("//script|//style|//template|//noscript|//*[@hidden or @aria-hidden='true']"):
        if node.getparent() is not None:
            node.drop_tree()
    return root
