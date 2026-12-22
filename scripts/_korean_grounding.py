"""Independent, conservative checks for the simple Korean HTML fixtures.

The extractor is used by the caller to reproduce the coordinate system. Neither
the document classifier nor the product table/intent rules supply the answers
here. Unsupported markup and ambiguous table identities receive no row credit.
"""
from __future__ import annotations

import csv
from decimal import Decimal
from functools import lru_cache
from hashlib import sha256
from html import unescape
import json
from pathlib import Path
import re
from typing import NamedTuple
from unicodedata import normalize

from lxml import html


RUBRIC = Path(__file__).resolve().parents[1] / "docs/benchmarks/korean-evidence-audit-v1.tsv"
RUBRIC_SHA = "597c12e0bd6c4d1eda95367f1eb24aabdfacbdda8dcf685446dd5ef998f636db"
RUBRIC_V2 = Path(__file__).resolve().parents[1] / "docs/benchmarks/korean-evidence-audit-v2.tsv"
RUBRIC_V2_SHA = "e831b34efc2815628e94ab73a6996ebdd72a7b884d5bb792c114221d072ec405"
RUBRIC_SHAS = {
    RUBRIC.name: RUBRIC_SHA,
    RUBRIC_V2.name: RUBRIC_V2_SHA,
}
DIRECTIONS = {"S": "support_claim", "N": "neutral_check_or_info", "R": "refute_or_correct"}
STANCES = {"S": "supports", "C": "contradicts", "I": "inconclusive", "NA": "not_applicable", "?": None}
_CLOSED_TIME_QUERY = re.compile(r"몇시|언제|시작시간|출발시각")
Span = tuple[int, int]


def digest(text: str) -> str:
    return sha256(text.encode()).hexdigest()


def fingerprint(case: dict) -> str:
    return digest(json.dumps(case, sort_keys=True, separators=(",", ":"), ensure_ascii=False))


def resolve_rubric(spec: str | Path | None = None) -> tuple[Path, str]:
    if spec is None or str(spec) == "v1":
        return RUBRIC, "v1"
    if str(spec) == "v2":
        return RUBRIC_V2, "v2"
    path = Path(spec).expanduser().resolve()
    rubric_id = "v1" if path == RUBRIC.resolve() else "v2" if path == RUBRIC_V2.resolve() else path.name
    return path, rubric_id


@lru_cache(maxsize=8)
def _load_rubric(resolved: str) -> tuple[dict[str, dict], str]:
    path = Path(resolved)
    text = path.read_text(encoding="utf-8").replace("\r\n", "\n")
    sha = digest(text)
    expected = RUBRIC_SHAS.get(path.name)
    if expected is not None and sha != expected:
        raise ValueError("Supplementary Korean rubric changed")
    return {r["case_sha256"]: r for r in csv.DictReader(text.splitlines(), delimiter="\t")}, sha


def rubric(path: str | Path | None = None) -> dict:
    resolved, _ = resolve_rubric(path)
    return _load_rubric(str(resolved.resolve()))[0]


def rubric_info(path: str | Path | None = None) -> tuple[str, str]:
    resolved, rubric_id = resolve_rubric(path)
    _, sha = _load_rubric(str(resolved.resolve()))
    return rubric_id, sha


def target(case: dict, *, rubric_path: str | Path | None = None) -> dict:
    # Bind the review to the whole question, conditions, source and labels.
    # A changed synthetic input with the same ID cannot inherit the answer.
    review = rubric(rubric_path).get(fingerprint(case), {})
    role = review.get("delivery") or {
        "hold": "hold", "allow": "literal", "informational_negative": "info",
    }[case["expected"]]
    direction = DIRECTIONS.get(review.get("direction"))
    stance = STANCES.get(review.get("stance"))
    # A cancelled event defeats the premise of a start-time question. Its
    # actual start time remains unknown. A yes/no opening question differs.
    closed_time = (role == "info" and stance == "contradicts"
                   and bool(_CLOSED_TIME_QUERY.search(_fold(case["query"]))))
    premise_code = review.get("premise_stance") or ""
    time_code = review.get("requested_time_stance") or ""
    premise_stance = STANCES.get(premise_code) if premise_code else (stance if closed_time else None)
    requested_time_stance = STANCES.get(time_code) if time_code else ("inconclusive" if closed_time else None)
    return {
        "reviewed": bool(review),
        "delivery": role,
        "direction": direction,
        "stance": stance,
        "premise_stance": premise_stance,
        "requested_time_stance": requested_time_stance,
        "stance_deferred": review.get("stance") == "?",
        "correction_expected": role == "info" or role == "quote" and stance == "contradicts",
        "required": list(filter(None, review.get("required", "").split("|"))),
        "distractors": list(filter(None, review.get("distractors", "").split("|"))),
        "hold_reason": review.get("hold_reason") or None,
        "pair_group": review.get("pair_group") or None,
        "mutation_axis": review.get("mutation_axis") or None,
    }


def _fold(text: str) -> str:
    # Whitespace between two numbers, and punctuation followed by a space,
    # are boundaries. Never turn "1 25" into "125" or a list into a decimal.
    return re.sub(r"(?<![\d.,:])\s+|\s+(?![\s\d])", "", " ".join(text.split()))


_HOUR = r"(?:\d{1,2}|한|두|세|네|다섯|여섯|일곱|여덟|아홉|열[한두]?)시"
_CLOCK = re.compile(rf"(?:{_HOUR}(?:반|\d{{1,2}}분)?|\d{{1,2}}:\d{{2}})(?:정각)?$")
_ON_HOUR = re.compile(r"정각|0{1,2}분(?:0{1,2}초)?")
_MORE_TIME = re.compile(r"반|간|\d{1,2}(?:분|초)|[:：]\d|[일이삼사오육칠팔구십]{1,3}분")
_RANGE_START = re.compile(r"(?:[~∼～–—-]|부터|[\d시분반명건]에서)(?:오[전후]|새벽|저녁|낮|밤)?$")
_RANGE_END = re.compile(r"(?:\\?[~∼～–—-]|부터|에서)(?:오[전후]|새벽|저녁|낮|밤)?(?:\d|" + _HOUR + ")")
_QUALIFIED = re.compile(
    r"(?:정각)?(?:이상|이하|미만|초과|내외|가량|정도|전후|무렵|쯤|경(?:에|[.,]|$)|"
    r"(?:이|가|은|는|을|를|도)?(?:아니|아닌|아님|아닙|아냐|아닐|오류|오기|잘못|무효|취소|대신)|"
    r"[\(（](?:잠정|추정|무효|취소|정정|변경전|오류|오기|예정)[\)）]|"
    r"(?:을|를)[^.!?。\n]{0,20}(?:으로|로)(?:정정|수정|변경|바로잡))"
)
_APPROX = re.compile(r"(?:(?<![예계서절])약|대략|평균|추정|잠정|최[소대]|적어도|많아야|[<>≤≥≈])$")
_NEG_PREFIXES = (
    ("확정", "미"),
    ("공개", "비"),
    ("포함", "불"),
    ("포함", "미"),
    ("동의", "미"),
    ("승인", "미"),
    ("적격", "부"),
    ("허용", "불"),
    ("일치", "불"),
)
_NEG_TERM_CUE = re.compile(
    r"아니|아닌|아님|아닙|아냐|아닐|없|않|불가|미정|미상|미확정|비공개|불포함|미포함|"
    r"미동의|미승인|부적격|불허용|불일치|오류|오기|잘못|무효|취소|정정|대신|잠정|추정|변경전"
)
_NON_NUM_NEG = re.compile(
    r"(?:[^\s이가은는을를에의도.,!?()]{0,2}(?:이|가|은|는|도)(?:아니|아닌|아님|아닙|아냐|아닐)|"
    r"(?:아니|아닌|아님|아닙|아냐|아닐)|"
    r"(?:이|가|은|는|을|를|도)?(?:오류|오기|잘못|무효|취소|대신)|"
    r"[\(（](?:잠정|추정|무효|취소|정정|변경전|오류|오기|예정)[\)）]|"
    r"(?:을|를)[^.!?。\n]{0,20}(?:으로|로)(?:정정|수정|변경|바로잡))"
)


def contains(term: str, text: str, *, exposure=False) -> bool:
    """Keep numeric and clock boundaries separate from the frozen lexical score."""
    word, source = _fold(term), _fold(text)
    if not word:
        return False
    with_unit = re.fullmatch(r"[\d,.]+(?:[가-힣a-zA-Z]+|%)", word)
    clock = _CLOCK.search(word)
    number = clock or re.search(r"\d(?:[가-힣a-zA-Z%㎡]{0,4})$", word)
    term_has_neg = bool(_NEG_TERM_CUE.search(word))
    for match in re.finditer(re.escape(word), source):
        # Anchor each lookaround to a bounded window, even on repeated digits.
        start, end = match.span()
        before, after = source[max(0, start - 2):start], source[end:end + 2]
        if word[0].isdigit() and re.search(r"[\d+±−～~∼–—-]$|\d[.,:/]$|^\.$", before):
            continue
        if word[-1].isdigit() and re.match(r"\d|[.,:/]\d|[～~∼–—-]\d", after):
            continue
        if word.startswith("가능") and before.endswith("불"):
            continue
        if not exposure and any(word.startswith(stem) and before.endswith(prefix) for stem, prefix in _NEG_PREFIXES):
            continue
        if with_unit and re.match(r"(?:입(?!니)|짜리|[a-zA-Z])", after):
            continue
        if word.isdigit() and after.startswith(("시", "분", "초")):
            continue
        if word.endswith("분") and word[0].isdigit() and before.endswith("시"):
            continue
        if clock and word.endswith("시") and (zero := _ON_HOUR.match(source, end)):
            end = zero.end()
        if clock and _MORE_TIME.match(source, end):
            continue
        if not exposure:
            if number and (
                _RANGE_START.search(source, max(0, start - 6), start)
                or _RANGE_END.match(source, end)
                or _APPROX.search(source, max(0, start - 4), start)
                or _QUALIFIED.match(source, end)
            ):
                continue
            if not number and not term_has_neg and _NON_NUM_NEG.match(source, end):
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
    outer: list[Span]

    def column(self, ref: Span) -> int | None:
        for cells in (self.cells, self.outer):
            if ref in cells:
                return cells.index(ref)
        return None


class Table(NamedTuple):
    area: Span
    header: Row
    data: list[Row]
    index: int
    caption: Span | None
    heading: Span | None
    before: Span | None
    after: Span | None


_TABLE = re.compile(r"<table\b[^>]*>.*?</table>|(?:^\|[^\n]*\|[ \t]*(?:\n|$)){3,}", re.M | re.S | re.I)
_TR = re.compile(r"<tr\b[^>]*>.*?</tr>|^\|[^\n]*\|[ \t]*$", re.M | re.S | re.I)
_CELL = re.compile(r"<t[dh]\b[^>]*>([^<>]*)</t[dh]>|(?<=\|)([^|\n]*)(?=\|)", re.I)
_TITLE = re.compile(r"^#{1,6}[ \t]+(.+)$", re.M)
_UNIT = re.compile(r"(?:단위|units?)\s*[:：]\s*([^\[\]()【】:\n]+)", re.I)
_UNIT_NAMES = {"매": "장", "킬로그램": "kg", "밀리그램": "mg", "그램": "g", "제곱미터": "m2",
               "미터": "m", "킬로미터": "km", "퍼센트": "%", "h": "시간"}
_MEASURE = (r"(?:천\s*원|만\s*원|묶음|상자|시간|개월|가구|그루|명|건|원|장|점|권|개|일|회|톤|편|kg|mg|g|km|cm|mm|m2|m|%|"
            + "|".join(_UNIT_NAMES) + ")")
_PAREN_UNIT = re.compile(rf"\(({_MEASURE})\)")
_NUMBER = r"(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?"
_ASKED_UNIT = re.compile(
    rf"(몇|(?<![\d.,]){_NUMBER})\s*({_MEASURE})(?=$|\W|[이가은는의을를에으로나와과만씩도인입라임였뿐짜])"
)
_UNIT_HEADER = re.compile(r"단위|units?", re.I)
_RELEASE_DATE = re.compile(
    r"(?<!\d)\d{4}\s*년(?:\s*\d{1,2}\s*월(?:\s*\d{1,2}\s*일)?)?\s*(?:에는?)?\s*"
    r"(?=(?:공표|발표|공개|발간|게시)(?:된|한|했|됐|되었|하였|일|\W|$))"
)
_NOTE_LABEL = re.compile(r"비고|참고|조건|유의사항|설명|주의사항|주석|각주")


def _plain(body: str, ref: Span) -> str:
    text = body[slice(*ref)]
    if tag := re.fullmatch(r"<(t[dh]|caption)\b[^>]*>([^<>]*)</\1>", text, re.I):
        text = tag[2]
    return " ".join(unescape(text).replace(r"\~", "~").split())


def _neighbours(node, body: str, area: Span):
    """Only an actual adjacent source paragraph or the nearest heading may travel with a table."""
    start, end = area
    heading = before = after = None
    titles = node.xpath("preceding::*[self::h1 or self::h2 or self::h3 or self::h4 or self::h5 or self::h6][1]")
    if titles:
        title = next(reversed(list(_TITLE.finditer(body, 0, start))), None)
        if title and _plain(body, title.span(1)) == " ".join(titles[0].text_content().split()):
            heading = title.span()
    for axis in ("preceding", "following"):
        texts = node.xpath(f"{axis}::text()[normalize-space()][1]")
        if not texts:
            continue
        parent = texts[0].getparent()
        if not texts[0].is_tail and parent.tag in {"p", "div", "li"}:
            text = parent.text_content()
        else:
            text = str(texts[0])
        if axis == "preceding":
            right = len(body[:start].rstrip())
            ref = _trim(body, (body.rfind("\n", 0, right) + 1, right))
        else:
            left = end + len(body[end:]) - len(body[end:].lstrip())
            stop = body.find("\n\n", left)
            ref = _trim(body, (left, len(body) if stop < 0 else stop))
        if (_plain(body, ref) != " ".join(text.split())
                or re.search(r"^[#|]|[<>]", body[slice(*ref)])):
            continue
        if axis == "preceding":
            before = ref
        else:
            after = ref
    return heading, before, after


def tables(root, body: str) -> list[Table]:
    """Bind extracted cells to an unmerged DOM table in document order."""
    originals = root.xpath("descendant-or-self::table")
    matches = list(_TABLE.finditer(body))
    if len(originals) != len(matches):
        return []
    found = []
    for index, (node, match) in enumerate(zip(originals, matches)):
        if node.xpath(".//*[@rowspan or @colspan] | .//table") or len(node.xpath("./caption")) > 1:
            continue
        dom = [[" ".join(cell.text_content().split()) for cell in tr.xpath("./th|./td")]
               for tr in node.xpath(".//tr")]
        rows = []
        for tr in _TR.finditer(body, *match.span()):
            if re.fullmatch(r"[| :\t-]+", tr[0]):
                continue
            fields = list(_CELL.finditer(body, *tr.span()))
            cells = [_trim(body, cell.span(cell.lastindex)) for cell in fields]
            rows.append(Row(_trim(body, tr.span()), cells, [_trim(body, f.span()) for f in fields]))
        caption = None
        if node.xpath("./caption"):
            title = " ".join(node.xpath("./caption")[0].text_content().split())
            if match[0].startswith("|"):
                if not rows or not dom or len(rows[0].cells) != len(dom[0]):
                    continue
                caption, *padding = rows.pop(0).cells
                if any(_plain(body, ref) for ref in padding):
                    continue
            elif tag := re.compile(r"<caption\b[^>]*>([^<>]*)</caption>", re.I).search(body, *match.span()):
                caption = _trim(body, tag.span(1))
            if not title or not caption or _plain(body, caption) != title:
                continue
        extracted = [[_plain(body, cell) for cell in row.cells] for row in rows]
        if (len(rows) >= 2 and extracted == dom and all(dom[0])
                and all(len(row) == len(dom[0]) for row in dom)):
            area = _trim(body, match.span())
            found.append(Table(area, rows[0], rows[1:], index, caption, *_neighbours(node, body, area)))
    return found


def _columns(header: Row, ref: Span, label: dict, body: str) -> set[int]:
    """Partial header fragments are inclusive runs of whole cells with a parent row."""
    if ref == header.area and "row_char_range" not in label and "row_text_sha256" not in label:
        return set(range(len(header.cells)))
    parent = span(label.get("row_char_range"), body)
    if (_trim(body, parent) != header.area or digest(body[slice(*parent)]) != label.get("row_text_sha256")
            or not covers(parent, ref)):
        raise ValueError("header_row_range_or_sha")
    indices = [i for i, cell in enumerate(header.cells) if covers(ref, cell)]
    if (not indices or ref[0] not in (header.cells[indices[0]][0], header.outer[indices[0]][0])
            or ref[1] not in (header.cells[indices[-1]][1], header.outer[indices[-1]][1])):
        raise ValueError("header_fragment")
    return set(indices)


_PAIR = re.compile(r"(모집|신청|대기)\s*/\s*(모집|신청|대기)\s*[:：]\s*"
                   r"([\d,]+\s*명)\s*/\s*([\d,]+\s*명)")


def _check_value(body, evidence, cell, query):
    value = span(evidence["value_char_range"], body)
    if (not covers(cell, value)
            or digest(body[slice(*value)]) != evidence.get("value_text_sha256")):
        raise ValueError("value_range_or_sha")
    pair = _PAIR.search(body, *cell)
    if value != cell or pair:
        if not pair or pair[1] == pair[2]:
            raise ValueError("unsupported_table_value")
        roles = re.findall(r"(모집|신청|대기)\s*(?:인원|자|수)", query)
        role = next((pair[i] for i in (1, 2) if value == pair.span(i + 2)), None)
        if not role or roles and set(roles) != {role}:
            raise ValueError("value_role")


def _note_pair(body, table, data, column, note, label):
    """A note is either a field of this row or a note below this column."""
    title = _fold(_plain(body, label))
    sibling = table.header.column(label)
    if sibling is not None:
        return (sibling != column and data.column(note) == sibling
                and (_NOTE_LABEL.fullmatch(title) or re.search(r"정정|수정|오류", _plain(body, note))))
    if len(table.data) == 2 and data == table.data[0]:
        other = table.data[1]
        return (_NOTE_LABEL.fullmatch(title) and other.column(label) == 0
                and column and other.column(note) == column)
    return False


def _bare_column_year(body, table, column):
    """Only the selected header of an explicitly annual table can supply a bare year."""
    title = table.caption or table.heading
    if column is None or not title:
        return None
    label = _plain(body, table.header.cells[column])
    if re.fullmatch(r"(?:19|20)\d{2}", label) and re.search(r"연도별|연간", _fold(_plain(body, title))):
        return label
    return None


def _exterior(body, table, data, column, visible, kind, ref):
    if kind == "heading":
        return ref == table.heading
    if kind == "unit":
        return (ref == table.before and _UNIT.fullmatch(_plain(body, ref).strip("()[]【】")))
    if ref not in (table.before, table.after) or kind == "footnote" and ref != table.after:
        return False
    text = _plain(body, ref)
    markers = set(re.findall(r"[※†‡]", _plain(body, visible)))
    if markers and markers != {text[0]}:
        return False
    if text.startswith(("※", "†", "‡", "*")):
        marked = [c for r in table.data for c in r.cells if text[0] in _plain(body, c)]
        if marked and (len(marked) != 1 or not covers(visible, marked[0])):
            return False
    elif kind == "footnote" and not re.match(r"단[, ]|다만[, ]|예외", text):
        return False
    # A year or a named sibling in the note can contradict its physical proximity.
    local = [_plain(body, c) for c in data.cells]
    if column is not None:
        local.append(_plain(body, table.header.cells[column]))
    years = set(re.findall(r"(?<!\d)(\d{4})\s*년", " ".join(local)))
    years.update(v for v, header in zip(local, table.header.cells) if re.fullmatch(r"\d{4}", v)
                 and re.search(r"연도|년도", _plain(body, header)))
    if year := _bare_column_year(body, table, column):
        years = {year}
    # Only the date directly attached to a release verb is metadata. Keep
    # observation years and the subject of the very same note in scope.
    if years and set(re.findall(r"(?<!\d)(\d{4})\s*년", _RELEASE_DATE.sub("", text))) - years:
        return False
    for i, key in enumerate(local[:len(data.cells)]):
        if i == column or not re.fullmatch("[가-힣 ]{2,32}", key):
            continue
        if any(other != key and re.fullmatch("[가-힣 ]{2,32}", other) and other in text
               for other in (_plain(body, r.cells[i]) for r in table.data)):
            return False
    return True


def context(row: dict, body: str, visible: Span, parsed: list[Table], limit: int,
            *, query="", record=None) -> list[Span]:
    """Validate hashes *and* ownership before allowing displayed labels to help."""
    evidence = row.get("table_evidence")
    structure = row.get("table_structure")
    if evidence is None and structure not in {"source_cell", "source_row"}:
        return []
    if not isinstance(evidence, dict) or structure not in {"source_cell", "source_row"}:
        raise ValueError("missing_table_identity")
    area = span(evidence["table_char_range"], body)
    table = next((t for t in parsed if t.area == _trim(body, area)), None)
    if table is None and any(_trim(body, m.span()) == _trim(body, area) for m in _TABLE.finditer(body)):
        raise ValueError("unsupported_table_layout")
    if table is None or not covers(area, visible):
        raise ValueError("table_range")
    if "table_index" in evidence and (
        type(evidence["table_index"]) is not int or evidence["table_index"] != table.index
    ):
        raise ValueError("table_index")
    if "table_text_sha256" in evidence and digest(body[slice(*area)]) != evidence["table_text_sha256"]:
        raise ValueError("table_sha")
    cell = structure == "source_cell"
    bound = span(evidence["row_char_range"], body) if cell else visible
    data = next((r for r in table.data if r.area == _trim(body, bound)), None)
    if data is None or not covers(area, bound) or not covers(bound, visible):
        raise ValueError("row_range")
    if digest(body[slice(*bound)]) != evidence["row_text_sha256"]:
        raise ValueError("row_sha")
    column = data.column(visible) if cell else None
    if cell and (column is None
                 or digest(body[slice(*visible)]) != evidence["cell_text_sha256"]):
        raise ValueError("cell_range_or_sha")
    if not cell and ("row_char_range" in evidence or "cell_text_sha256" in evidence):
        raise ValueError("unexpected_cell_fields")
    if "value_char_range" in evidence or "value_text_sha256" in evidence:
        if not cell or "value_char_range" not in evidence:
            raise ValueError("value_range_or_sha")
        _check_value(body, evidence, data.cells[column], query)
    elif cell and _PAIR.search(body, *data.cells[column]):
        raise ValueError("missing_value_range")
    labels, seen, total = [], set(), 0
    attached, headers, keys = {}, set(), set()
    for label in evidence["context"]:
        ref = span(label["char_range"], body)
        text = body[slice(*ref)]
        total += len(text)
        if (any(a < ref[1] and b > ref[0] for a, b in (*seen, visible))
                or len(seen) >= 8 or total > min(limit, 4000)):
            raise ValueError("context_budget_or_duplicate")
        seen.add(ref)
        if digest(text) != label["text_sha256"] or label.get("text", text) != text:
            raise ValueError("context_text_or_sha")
        header = table.header
        kind = label["kind"]
        if kind in {"row_label_cell", "unit_cell"}:
            index = data.column(ref)
            valid = cell and index is not None and index != column
            if valid and kind == "unit_cell":
                valid = _UNIT_HEADER.fullmatch(_fold(_plain(body, header.cells[index])))
            keys.add(index)
        elif kind == "header_cell":
            index = header.column(ref)
            valid = index is not None
            headers.add(index)
        elif kind in {"header_row", "explicit_header_row"}:
            headers.update(_columns(header, _trim(body, ref), label, body))
            valid = True
        elif kind == "caption":
            valid = ref == table.caption or (
                table.caption and covers(ref, table.caption)
                and re.fullmatch(r"<caption\b[^>]*>[^<>]*</caption>", text, re.I))
        elif kind in {"heading", "unit", "footnote", "adjacent_text"}:
            valid = _exterior(body, table, data, column, visible, kind, ref)
        elif kind in {"column_note", "column_note_label"}:
            valid = cell
        else:
            raise ValueError("unsupported_table_context")
        if not valid:
            raise ValueError("context_ownership")
        if kind not in {"header_row", "explicit_header_row", "header_cell", "row_label_cell"}:
            if kind in attached:
                raise ValueError("context_ownership")
            attached[kind] = ref
        if "text" in label:
            labels.append(ref)
    if cell and (column not in headers or not headers <= keys | {column}):
        raise ValueError("context_ownership")
    if attached.keys() & {"column_note", "column_note_label"} and not (
        "column_note" in attached and "column_note_label" in attached
        and _note_pair(body, table, data, column, attached["column_note"], attached["column_note_label"])
    ):
        raise ValueError("column_note_ownership")
    if record:
        for key in ("table_index", "table_char_range", "table_text_sha256", "row_text_sha256",
                    "value_char_range", "value_text_sha256"):
            if record.get(key) != evidence.get(key):
                raise ValueError("table_record_mismatch")
        target = span(record.get("cell_char_range"), body)
        if (record.get("row_char_range") != list(bound) or data.column(target) is None
                or digest(body[slice(*target)]) != record.get("cell_text_sha256")
                or cell and target != visible):
            raise ValueError("table_record_mismatch")
        for kind in ("heading", "unit", "footnote", "adjacent_text", "column_note", "column_note_label"):
            if part := record.get(kind):
                ref = attached.get(kind)
                if (ref not in labels or part.get("char_range") != list(ref)
                        or part.get("text_sha256") != digest(body[slice(*ref)])):
                    raise ValueError("table_record_context")
    return labels


def _unit_key(text):
    # Normalize only the comparison copy. Offsets, hashes and quoted text stay literal.
    unit = _fold(normalize("NFKC", text).casefold())
    return _UNIT_NAMES.get(unit, unit)


def _units_match(table, row, body, shown, parts, values, selected, terms, query):
    def units(ref):
        return _PAREN_UNIT.findall(_unit_key(_plain(body, ref)))

    observed = units(table.caption) if table.caption else []
    if table.before and (unit := _UNIT.fullmatch(_plain(body, table.before).strip("()[]【】"))):
        if not shown(table.before):
            return False
        observed.append(unit[1])
    amounts = set()
    requested = {_fold(t) for t in terms}
    for i, header in enumerate(table.header.cells):
        if _UNIT_HEADER.fullmatch(_fold(_plain(body, header))):
            # Discover a unit from the original row even if a response drops
            # both the unit and its heading, or downgrades it to a row key.
            cell = row.cells[i]
            if (not shown(header) or not shown(cell)
                    or selected is not None and parts.get("unit_cell") not in {cell, row.outer[i]}):
                return False
            observed.append(_plain(body, cell))
        if i not in values or not (i == selected or selected is None and _fold(values[i]) in requested):
            continue
        value = _unit_key(values[i])
        if number := re.match(_NUMBER, value):
            amounts.add(Decimal(number[0].replace(",", "")))
            if match := _ASKED_UNIT.match(value):
                observed.append(match[2])
            if shown(header):
                observed.extend(units(header))
    if not observed and table.heading and shown(table.heading):
        observed.extend(units(table.heading))
    # A date or a count for a different field (e.g. 3 boxes containing
    # 742 bundles) cannot override the unit of the selected amount.
    query = re.sub(r"\d{1,2}\s*월\s*\d{1,2}\s*일", " ", normalize("NFKC", query).casefold())
    wanted = {_unit_key(unit) for n, unit in _ASKED_UNIT.findall(query)
              if n == "몇" or Decimal(n.replace(",", "")) in amounts}
    actual = {_unit_key(unit) for unit in observed}
    return len(actual) <= 1 and wanted <= actual


def _row_match(table: Table, row: Row, body: str, visible: list[Span], terms: list[str], evidence, query) -> bool:
    def shown(cell):
        return any(covers(piece, cell) for piece in visible)

    if evidence and not covers(row.area, _trim(body, visible[0])):
        return False
    selected = row.column(visible[0])
    if selected is None and not all(shown(cell) for cell in row.cells):
        return False
    if selected is not None and not evidence:
        return False
    parts = {item["kind"]: tuple(item["char_range"]) for item in (evidence or {}).get("context", [])
             if "text" in item}
    labels = {tuple(item["char_range"]) for item in (evidence or {}).get("context", [])
              if item["kind"] in {"row_label_cell", "unit_cell"} and "text" in item}
    values = {}
    for i, cell in enumerate(row.cells):
        if selected is not None and i != selected and not labels.intersection((cell, row.outer[i])):
            continue
        if i == selected and "value_char_range" in evidence:
            cell = tuple(evidence["value_char_range"])
        values[i] = _plain(body, cell)
    # Keep a unit in a header bound to the actual value column. A number by
    # itself is insufficient if its label is absent or belongs to another field.
    headers = table.header.cells
    if selected is not None and not shown(headers[selected]):
        return False
    quantity_columns = {i for i, value in values.items() if re.fullmatch(r"[\d.,+−-]+", value)}
    for i in quantity_columns:
        if not shown(headers[i]):
            return False
    if table.caption and not shown(table.caption):
        return False
    if (table.after and not shown(table.after) and _plain(body, table.after).startswith(("※", "†", "‡"))
            and _exterior(body, table, row, selected, visible[0], "adjacent_text", table.after)):
        return False
    if any(re.search(r"[※†‡]", v) for v in values.values()):
        if not table.after or not shown(table.after):
            return False
        values = {i: v.rstrip("※†‡") for i, v in values.items()}
    if not _units_match(table, row, body, shown, parts, values, selected, terms, query):
        return False
    context = [_plain(body, ref) for k, ref in parts.items()
               if k in {"caption", "heading", "unit", "footnote", "adjacent_text",
                        "column_note", "column_note_label"}]
    column_year = _bare_column_year(body, table, selected)
    for term in terms:
        # Literal table values and statuses must be whole cells. In particular
        # "확정" in "미확정" and "50매" in a correction note are not values.
        word = _fold(term)
        if column_year and re.fullmatch(r"\d{4}년", word):
            if word[:-1] != column_year or not shown(table.caption or table.heading):
                return False
            continue
        if any(word == _fold(value) for i, value in values.items() if (
            selected is None or i == selected or not re.fullmatch(r"[\d.,+−-]+(?:명|건|kg|장|매|권|원)?", word)
        )):
            continue
        if re.fullmatch(r"\d{4}년", term) and any(
                contains(term, v) or v == term[:-1] and "연도" in _plain(body, headers[i])
                for i, v in values.items()):
            continue
        if not re.fullmatch(r"[\d.,+−-]+(?:[가-힣a-zA-Z]+|%)?", word) and any(
                word == _fold(t) for t in context):
            continue
        if any(
                k in {"caption", "heading", "unit"} and not re.search(r"\d", term)
                and contains(term, _plain(body, ref)) for k, ref in parts.items()):
            continue
        if not any(shown(h) and word == _fold(_plain(body, h))
                   and (i == selected or i in values and values[i] in terms
                        and (selected is not None or i in quantity_columns))
                   for i, h in enumerate(headers)):
            return False
    return True


_EXCEPTION_SENTENCE = re.compile(
    r"\s*(?:※|†|‡|단[,，]|다만[,，\s]|예외[:：\s]|하지만[,，\s]|그러나[,，\s]|주의[:：\s]|유의[:：\s])"
)
_NOTE_MARK_START = re.compile(r"\s*(?:※|†|‡)")
_BARE_YEAR = re.compile(
    r"(?<!\d)((?:19|20)\d{2})"
    r"(?!\d|\s*년|\s*(?:원|명|권|건|매|장|회|개|점|상자|묶음|가구|그루|톤|편|kg|mg|g|km|cm|mm|m2|m|%))"
)


def _match_tables(parsed: list[Table], body: str, query_text: str) -> list[Table]:
    # A named title on a different table is not a free source of keywords.
    query = _fold(query_text)

    def _titles(table: Table) -> list[str]:
        out = []
        for ref in (table.caption, table.heading):
            if not ref:
                continue
            raw = _plain(body, ref).lstrip("# ").strip()
            stripped = re.sub(r"\([^)]*\)$", "", raw).strip()
            if stripped:
                out.append(stripped)
        return out

    full_named = [t for t in parsed if any(_fold(title) in query for title in _titles(t))]
    if full_named:
        return full_named
    scored = []
    for t in parsed:
        best = 0
        for title in _titles(t):
            tokens = title.split()
            first2 = _fold(" ".join(tokens[:2]))
            if first2 and first2 in query:
                hit_count = sum(1 for tok in tokens if _fold(tok) and _fold(tok) in query)
                best = max(best, hit_count)
        if best:
            scored.append((best, t))
    if not scored:
        return parsed
    top = max(score for score, _ in scored)
    return [t for score, t in scored if score == top]


def grounded(case: dict, root, body: str, parsed: list[Table], visible: list[Span],
             terms: list[str], evidence=None) -> bool:
    """One complete source sentence or one complete row, never pooled snippets."""
    if not terms:
        return False
    if root.xpath("descendant-or-self::table") and (
        evidence or re.search(r"표|행|줄", case["query"]) or any(
            covers(t.area, _trim(body, visible[0])) for t in parsed
        )
    ):
        years = re.findall(r"(?<!\d)\d{4}년", case["query"])
        bare_years = [f"{y}년" for y in _BARE_YEAR.findall(case["query"])]
        terms = list(dict.fromkeys([*terms, *years, *bare_years]))
        if not parsed:
            raise ValueError("unsupported_table_layout")
        if len(parsed) > 1:
            parsed = _match_tables(parsed, body, case["query"])
        return sum(_row_match(t, row, body, visible, terms, evidence, case["query"])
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
            missing_exception = False
            prev_end = b
            for offset, following in enumerate(matches[index + 1:], start=1):
                gap = body[prev_end:following.start()]
                if "\n\n" in gap:
                    if offset == 1 and _NOTE_MARK_START.match(following[0]) and "\n\n\n" not in gap:
                        if not covers(visible[0], _trim(body, following.span())):
                            missing_exception = True
                    break
                if (_EXCEPTION_SENTENCE.match(following[0])
                        and not covers(visible[0], _trim(body, following.span()))):
                    missing_exception = True
                    break
                prev_end = following.end()
            if missing_exception:
                continue
            return True
    return False


def source_dom(case: dict):
    root = html.fromstring(case["html"])
    for node in root.xpath("//script|//style|//template|//noscript|//*[@hidden or @aria-hidden or @style or @inert]"):
        if (node.tag not in {"script", "style", "template", "noscript"}
                and "hidden" not in node.attrib and "inert" not in node.attrib
                and node.get("aria-hidden", "").strip().lower() != "true"
                and not re.search(r"(?:^|;)\s*(?:display\s*:\s*none|visibility\s*:\s*(?:hidden|collapse))\b",
                                  node.get("style", ""), re.I)):
            continue
        if node is root:
            return html.fromstring("<div></div>")
        if node.getparent() is not None:
            node.drop_tree()
    return root
