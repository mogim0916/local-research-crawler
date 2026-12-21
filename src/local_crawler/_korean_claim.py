"""Read only explicit propositions in Korean quotation requests."""

import re
from typing import NamedTuple
import unicodedata

from ._korean_institution import _CAUTION, _WORK_DELIMITERS, _WORK_MARK, conflicting_publisher

QUOTE = re.compile(r"인용|발췌|그대로|원문(?:으로|에서|을 (?:보여|옮겨|읽어))")
STATEMENTS = re.compile(r"[\r\n]|(?<=[.!?。！？])\s+")
SOURCE_LEAD = re.compile(r"^(?:[가-힣]{1,20} ){0,3}자료에서 ")
NEGATED = re.compile(r"아니|아닌|아님|아닙|않|없|불가|미제공|(?<!\w)(?:안|못)(?!\w)")
_OPEN = re.compile(
    r"누구|무엇|어디|언제|어느|어떤|몇 *시|관련|비교|대조|차이|맞는지|사실인지|여부|"
    r"정정|수정|잘못|틀린|또는|각각|모두|말고|인용하지|발췌하지|"
    r"(?:기사|문서|자료|사이트|페이지|링크)[을를]? *(?:찾|검색)"
)
_REPORT = re.compile(r"(.+?)(?:이?라|(?:이었|였)다|(?<=다))[고는] ([가-힣 ]{1,70})[.?!。！？]?$")
# Retain the local predicate stem in a coordinated pair such as "시작하고 ...".
COORDINATE = re.compile(r"(?:(?<=[이하되렸썼])(?:고|으?며),?|고(?= [가-힣]{1,12}[은는] )|[,，]) +")
COPULA = re.compile(r"(?:입니다|이?다|(?:이었|였)(?:다|습니다)|이)$")


def asserted_quote(query):
    """A supplied answer before -라고/-다는, not an open question about a label."""
    if (len(query) > 240 or _OPEN.search(query)
            or not (match := _REPORT.fullmatch(query)) or not QUOTE.search(match[2])):
        return None
    return SOURCE_LEAD.sub("", match[1])


def prose(body):
    for part in STATEMENTS.split(body):
        part = " ".join(part.split())
        if part and not part.startswith("#"):
            yield part.rstrip(".。!")


class _Marked(NamedTuple):
    before: str
    title: str
    after: str


def _marked(sentence):
    if len(sentence) > 400 or len(marks := list(_WORK_MARK.finditer(sentence))) != 2:
        return None
    left, right = marks
    if _WORK_DELIMITERS.get(left[0]) != right[0]:
        return None
    title = sentence[left.end():right.start()].replace(" ", "")
    if not re.fullmatch("[가-힣0-9]{2,80}", title):
        return None
    return _Marked(sentence[:left.start()].strip(), title, sentence[right.end():].strip())


def _single_difference(fields, claim, body):
    """A missing field, a partial name or an alternative elsewhere is inconclusive."""
    conflict = None
    for reason, wanted, observed in fields:
        if isinstance(wanted, set):  # Compatible clock readings include ambiguous AM/PM.
            if not wanted.isdisjoint(observed):
                continue
        elif wanted == observed:
            continue
        elif not wanted or not observed or wanted in body or observed in claim:
            return None
        if conflict:
            return None
        conflict = reason
    return conflict


def marked_quote_conflict(query, body, *readers):
    """Compare one marked subject and its explicit arguments in one sentence.

    Readers must account for the same predicate and the same scope on both
    sides. No field is evidence for a stronger match, even if they all agree.
    """
    if len(query) > 240 or len(body) > 64_000 or not _WORK_MARK.search(query):
        return None
    query = " ".join(unicodedata.normalize("NFC", query).split())
    if (STATEMENTS.search(query) or COORDINATE.search(query) or not (claim := asserted_quote(query))
            or re.search(r"확인|검증|비판|반[례론]|부[정인]|어떻게|왜|검색|찾|인지| 맞|[과와] | 및 |하면", query)
            or not (target := _marked(claim))):
        return None
    body = unicodedata.normalize("NFC", body)
    # A source lead stripped by asserted_quote may contain a publisher.
    if lead := SOURCE_LEAD.match(query):
        publisher = lead[0].removesuffix("자료에서 ").strip()
        if publisher not in body or conflicting_publisher(body, publisher):
            return None
    if (sum(1 for _ in _WORK_MARK.finditer(body)) != 2 or re.search(r"[?？{}]|예시|예문|만약", body)
            or any(_CAUTION.search(s) or NEGATED.search(s) or re.search("누군|바로잡|변경|바뀌|취소", s)
                   for s in (query, body))):
        return None
    sentence = next((s for s in prose(body) if _WORK_MARK.search(s)), "")
    if not (source := _marked(sentence)):
        return None
    compact = "".join(body.split())
    # A bare heading may repeat the title without making a second assertion.
    if (compact.count(source.title) > 1
            and sum(s.replace(" ", "").count(source.title) for s in prose(body)) != 1):
        return None
    for reader in readers:
        if fields := reader(target, source, query, body):
            return _single_difference(fields, claim.replace(" ", ""), compact)
    return None


EVENT_CHECK = re.compile(
    r"반[박례론]|반대|바로잡|틀[렸린]|검토|검증|확인|부정|비판|정정|거짓|달라도|상관없이|"
    r"맞[나아는]|사실인가|사실이야|여부|(?:는지|인지|한지)(?=[를는도 ,?.]|$)"
)
EVENT_COPY = re.compile(r"(?:따|복사해|옮겨(?: 적어| 담아)?) *(?:줘|주세요|줄래요?|주실래요?)[.?!。！？]?$")
_POLITE_REQUEST = re.compile(
    r"(?:줘|주세요|줄래요?|주실래요?|주시겠어요|주시겠습니까|(?:줄|주실) 수 있(?:나요|어요|습니까))[?？]$"
)
_IF_STATED = re.compile(
    r"(?:그런|이런|그러한|해당|그) (?:안내문?|문구|문장|내용|공지)(?:이|가)? "
    r"(?:있으면|있다면|있는 경우에만) "
)


def event_quote_claim(query):
    """Read one supplied proposition. A plain yes/no question accepts either answer."""
    if _OPEN.search(query) or EVENT_CHECK.search(query):
        return None
    parts = STATEMENTS.split(query)
    if len(parts) > 2 or not (report := _REPORT.fullmatch(parts[0])):
        return None
    tail = report[2]
    if len(parts) == 2:
        # "X라고 했나요? 그런 안내가 있으면 인용" asks for a quote of X only.
        if (not re.fullmatch(r"(?:안내|공지|명시)?(?:했나요|했습니까|하나요|했어요)", tail)
                or not _IF_STATED.match(parts[1]) or NEGATED.search(parts[1])):
            return None
        tail = parts[1]
    if (query.endswith(("?", "？")) and not _POLITE_REQUEST.search(query)
            or not (QUOTE.search(tail) or EVENT_COPY.search(tail))):
        return None
    return SOURCE_LEAD.sub("", report[1])


# A fee modifier belongs to the operation that follows it. Neither a missing
# fee nor the word 취소 on its own supplies the polarity of that operation.
_TICKET_RULE = re.compile(
    r"(?<!\w)(환불|취소|입장)(?:[이가은는]? *(불가능|불가|가능)(?:합니다|하다|해요|입니다|이다)?"
    r"|[이가은는]? *안 *(?:됩니다|된다|돼요)"
    r"|[을를]? *할 *수 *(있|없)(?:습니다|다|어요))$"
)
_ADVICE = re.compile(r"하오니 (?:[가-힣]{1,12}에 )?(?:주의|유의|참고)(?:해|하여) *주(?:시기 바랍니다|세요)$")
_TICKET_LEAD = re.compile(r"^(?:[※·•-] *)?(?:단[,，] *)?")
_FREE_ACTION = re.compile(r" (?:(?:(환불|취소) *)?수수료 *없이(?: 무료)?|무료)(?:로)?$")
_TICKET_WHEN = re.compile(r" (이전|이후|전날|당일|전|후|뒤|시|경우|상태)(?:에서는?|에는?|[은는])?$")
_DAMAGE = r"(?:분실|도난|파손|훼손)"
_EITHER_DAMAGE = re.compile(rf"({_DAMAGE}) 또는 (?={_DAMAGE} (?:시|경우))")


def ticket_rule(text):
    """Read a complete local condition, operation, fee qualification and permission."""
    if len(text) > 300 or not (rule := _TICKET_RULE.search(_ADVICE.sub("", text))):
        return None
    action, verdict, modal = rule.groups()
    prefix = _TICKET_LEAD.sub("", text[:rule.start()].strip())
    if action == "입장":
        # In a shared predicate 재발급 및 입장 must not become 재입장.
        prefix = re.sub(r" 재발[권급] *(?:및|과|[·,])$", "", prefix)
        if not re.search(_DAMAGE, prefix):
            return None
    free = _FREE_ACTION.search(prefix)
    if free:
        if free[1] and free[1] != action:
            return None
        prefix = prefix[:free.start()]
    when = _TICKET_WHEN.search(prefix)
    if not when or when.start() < 2:
        return None
    condition = prefix[:when.end(1)]
    return (condition, action, bool(free)), verdict == "가능" or modal == "있"


def ticket_request(query, direction):
    if not (report := _REPORT.fullmatch(query)):
        return None
    # A pair of triggering conditions can be part of one literal claim.
    # Do not relax the general open-question guard for other alternatives.
    if not direction and not event_quote_claim(_EITHER_DAMAGE.sub(r"\1 ", query)):
        return None
    return ticket_rule(report[1])


_ELIG_ACTION = r"(?:참여|참가|입장|이용|관람|신청|출입)"
_ELIG_POS_PAT = rf"{_ELIG_ACTION}(?:할 *수 *있다|[이가]? *(?:가능(?:하다)?|된다))"
_ELIG_NEG_PAT = rf"{_ELIG_ACTION}(?:할 *수 *없다|[이가]? *(?:(?:불가능|불가)(?:하다)?|안 *된다)|하지 *못한다)"
_ELIG_POS_BODY_PAT = (
    rf"{_ELIG_ACTION}(?:할\s*수\s*있(?:습니다|다|어요|아요)|"
    rf"[이가]?\s*가능(?:합니다|하다|해요|함|입니다|이다)?|[이가]?\s*(?:됩니다|된다|돼요))"
)
_ELIG_NEG_BODY_PAT = (
    rf"{_ELIG_ACTION}(?:할\s*수\s*없(?:습니다|다|어요|아요)|"
    rf"[이가]?\s*(?:불가능|불가)(?:합니다|하다|해요|함|입니다|이다)?|"
    rf"[이가]?\s*안\s*(?:됩니다|된다|돼요)|하지\s*못(?:합니다|한다|해요))"
)
_ELIG_POS = re.compile(rf"(?P<action>{_ELIG_ACTION})(?:할\s*수\s*있|[이가]?\s*가능|[이가]?\s*(?:됩|된|돼))")
_ELIG_NEG = re.compile(
    rf"(?P<action>{_ELIG_ACTION})(?:할\s*수\s*없|[이가]?\s*불가|[이가]?\s*안\s*(?:됩|된|돼)|하지\s*못(?:합|하|해|한))"
)
_ELIG_SUBJECT = (
    r"(?P<event>[가-힣0-9 ]{2,40}?)(?:에(?:는|서는|서)?|[은는이가]) "
    r"(?:(?P<audience>[가-힣0-9]{2,16}?)(?:도|은|는|이|가|만) )?"
    r"(?:(?P<channel>현장|온라인|사전|당일|방문|전화)(?:에서|으로|로)? *)?"
)
_ELIG_CLAIM = re.compile(_ELIG_SUBJECT + rf"(?P<predicate>{_ELIG_POS_PAT}|{_ELIG_NEG_PAT})")
_ELIG_BODY_CLAIM = re.compile(_ELIG_SUBJECT + rf"(?P<predicate>{_ELIG_POS_BODY_PAT}|{_ELIG_NEG_BODY_PAT})")
_ELIG_DISPUTED = re.compile(
    r"확인|검증|비판|반[례론박]|부정|정정|수정|바로잡|틀[린렸]|잘못|변경|바뀌|취소|연기|중단|"
    r"미정|미확정|미확인|추후|예외|예시|만약|동반|보호자|경우에만|한해|제한|제외|여부|맞는지|사실인지|"
    r"거짓|오해|오보|오기|참고|다만|단[ ,，]|사실이\s*아니|사실과\s*다르|작년|지난해|이전|종전|과거"
)
_ELIG_SOURCE_LEAD = re.compile(r"^(?:[가-힣]{1,20} ){0,3}?(?:자료|공지|안내|게시글|누리집)(?:에서|에는|에)?\s+")
_ELIG_CLAUSE_COND = re.compile(
    r"단[ ,，]|다만|예외|보호자|동반|경우에|한해|제외|말고|빼고|변경|정정|취소|"
    r"지만|으나|만[,，]|는데|반면|아니라|않|들었|소문|드뭅|드물|\[|\]"
)
_ELIG_QUOTE_MARK = re.compile(r"[‘’“”\"'〈〉《》「」『』]")
_ELIG_PAREN_SPAN = re.compile(r"\([^()]{1,400}\)")
_ELIG_PAREN_KW = re.compile(r"보호자|동반|승인|예외|가능|불가|제외|한해|경우|단[ ,，]|다만")
_ELIG_GLOBAL_RETRACT = re.compile(r"거짓|오해|오보|사실이\s*아니|사실과\s*다르")
_ELIG_ORG_TOKEN = re.compile(
    r"[가-힣]{2,20}(?:생태원|공예원|도서관|박물관|미술관|출판사?|문고|책방|기록관|정원|센터|과학관|습지관|천문대|극단|영화마당|별관|공방|회관)"
)
_ELIG_VENUE = re.compile(r"([가-힣]{2,20}(?:관|공방|교육원|센터|마당|극장|천문대))(?:에서는?|의) ")
_ELIG_JOINT = re.compile(r"[과와] | 및 | 모두|또는|공통|같은 |해당 |^(?:이|그|본|두|모든|전체|일부) ")
_ELIG_PROGRAMS = tuple(
    "행사 프로그램 축제 관찰 관측 탐방 체험 강좌 수업 실습 강연 워크숍 교실 공예 대회 해설 "
    "모임 공연 연극 상영회 음악회 낭독회 영화제 전시회".split()
)
_ELIG_FOLLOWUP_START = re.compile(r"^(?:단[ ,，]|다만|하지만|그러나|※|[-*]\s|\d+[.)]\s|[○•▶]|참고|유의|\(|위\s|이는\s|단서)")
_ELIG_TIME_CHANGE = re.compile(
    r"부터|이후|변경|정정|취소|오기|수정|예외|다만|단[ ,，]|"
    r"보호자(?:를|가|와|과)?\s*(?:동반|함께)|부모(?:님)?(?:이|가|와|과)?\s*(?:함께|동반)"
)
_ELIG_RETRACT_OTHER = re.compile(
    r"무효|폐기|적용\s*(?:되지\s*않|안\s*(?:됩|된|돼|되|됨))|유효하지\s*않|효력이?\s*없|더\s*이상\s*적용"
)
_ELIG_THEMATIC_BREAK_RE = re.compile(r"^ {0,3}(?:[-*_][ \t]*){3,}$")
_ELIG_OPEN_FENCE_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})")
_ELIG_CLOSE_FENCE_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})[ \t]*$")
_ELIG_BLOCKQUOTE_RE = re.compile(r"^ {0,3}>[ \t]?")
_ELIG_HEADING_RE = re.compile(r"^ {0,3}#{1,6}(?:[ \t]|$)")
_ELIG_LIST_ITEM_RE = re.compile(r"^(?:[-*+]|\d+[.)])\s+")
_ELIG_PARAGRAPH_SPLIT = re.compile(r"\n\s*\n+")


def _visual_indent(line: str) -> int:
    width = 0
    for ch in line:
        if ch == " ":
            width += 1
        elif ch == "\t":
            width += 4 - (width % 4)
        else:
            break
    return width


def split_fenced_and_blockquotes(text: str, *, markdown: bool = True) -> tuple[str, list[str]]:
    """Drop CommonMark fenced code, non-list indented code, and > blockquotes; also return dropped quote/indented lines."""
    if not markdown:
        return text, []
    kept: list[str] = []
    dropped: list[str] = []
    fence_char = ""
    fence_len = 0
    fence_max_indent = 3
    in_quote = False
    quote_lazy_ok = False
    prev_blank = True
    prev_block = "blank"
    list_indent: int | None = None
    for line in text.splitlines():
        if fence_char:
            l_indent = _visual_indent(line)
            l_rest = line.lstrip(" \t")
            close_m = _ELIG_CLOSE_FENCE_RE.match(l_rest)
            if (l_indent <= fence_max_indent and close_m
                    and close_m[1][0] == fence_char and len(close_m[1]) >= fence_len):
                fence_char = ""
                fence_len = 0
                fence_max_indent = 3
                prev_blank = True
                prev_block = "fence"
            else:
                dropped.append(line)
                prev_blank = False
                prev_block = "fence"
            kept.append("")
            if not fence_char:
                list_indent = None
            continue
        open_m = _ELIG_OPEN_FENCE_RE.match(line)
        if open_m and not (open_m[1][0] == "`" and "`" in line[open_m.end():]):
            fence_char = open_m[1][0]
            fence_len = len(open_m[1])
            fence_max_indent = 3
            in_quote = False
            quote_lazy_ok = False
            list_indent = None
            kept.append("")
            prev_blank = False
            prev_block = "fence"
            continue
        if not line.strip():
            in_quote = False
            quote_lazy_ok = False
            kept.append("")
            prev_blank = True
            continue
        indent = _visual_indent(line)
        stripped = line.lstrip(" \t")
        if quote_m := _ELIG_BLOCKQUOTE_RE.match(line):
            inner = line[quote_m.end():]
            in_quote = True
            list_indent = None
            inner_stripped = inner.lstrip(" \t")
            inner_open = _ELIG_OPEN_FENCE_RE.match(inner)
            quote_lazy_ok = bool(
                inner_stripped
                and _visual_indent(inner) < 4
                and not _ELIG_HEADING_RE.match(inner)
                and not _ELIG_THEMATIC_BREAK_RE.match(inner)
                and not (inner_open and not (inner_open[1][0] == "`" and "`" in inner[inner_open.end():]))
            )
            kept.append("")
            dropped.append(inner)
            prev_blank = False
            prev_block = "quote"
            continue
        if in_quote:
            if (quote_lazy_ok and not _ELIG_HEADING_RE.match(line)
                    and not _ELIG_LIST_ITEM_RE.match(stripped)
                    and not _ELIG_THEMATIC_BREAK_RE.match(line)):
                kept.append("")
                dropped.append(line)
                prev_blank = False
                prev_block = "quote"
                continue
            in_quote = False
            quote_lazy_ok = False
        if indent >= 4:
            if list_indent is not None and indent >= list_indent:
                if prev_blank and indent >= list_indent + 4:
                    kept.append("")
                    dropped.append(line)
                    prev_blank = False
                    prev_block = "code"
                    continue
                kept.append(line)
                prev_blank = False
                prev_block = "list"
                continue
            if prev_blank or prev_block in {"code", "heading", "hr"}:
                kept.append("")
                dropped.append(line)
                prev_blank = False
                prev_block = "code"
                continue
        if _ELIG_THEMATIC_BREAK_RE.match(line):
            list_indent = None
            kept.append(line)
            prev_blank = False
            prev_block = "hr"
            continue
        if _ELIG_HEADING_RE.match(line):
            list_indent = None
            kept.append(line)
            prev_blank = False
            prev_block = "heading"
            continue
        if list_m := _ELIG_LIST_ITEM_RE.match(stripped):
            if indent < 4 or list_indent is not None:
                list_indent = indent + list_m.end()
                after_marker = stripped[list_m.end():]
                li_open = _ELIG_OPEN_FENCE_RE.match(after_marker)
                if li_open and not (li_open[1][0] == "`" and "`" in after_marker[li_open.end():]):
                    fence_char = li_open[1][0]
                    fence_len = len(li_open[1])
                    fence_max_indent = list_indent + 3
                    in_quote = False
                    quote_lazy_ok = False
                    kept.append("")
                    prev_blank = False
                    prev_block = "fence"
                    continue
                kept.append(line)
                prev_blank = False
                prev_block = "list"
                continue
        elif list_indent is not None and indent < list_indent:
            list_indent = None
        kept.append(line)
        prev_blank = False
        prev_block = "list" if list_indent is not None else "para"
    return "\n".join(kept), dropped


def strip_fenced_and_blockquotes(text: str, *, markdown: bool = True) -> str:
    """Drop CommonMark fenced code blocks, non-list indented code, and > blockquotes (with lazy continuation)."""
    return split_fenced_and_blockquotes(text, markdown=markdown)[0]


def _has_paren_condition(text: str, kw_re: re.Pattern[str]) -> bool:
    return any(kw_re.search(m.group()) for m in _ELIG_PAREN_SPAN.finditer(text))


def _eligibility_polarity(predicate):
    if match := _ELIG_NEG.match(predicate):
        return match["action"], False
    if match := _ELIG_POS.match(predicate):
        return match["action"], True
    return None, None


def _clean_eligibility_event(text):
    # A source lead is removed once, before reading the subject. 안내 inside
    # the event name (e.g. 미술관 안내 프로그램) must remain significant.
    return "".join(text.split())


def _separate_eligibility(wanted, other):
    """Only disregard a complete independent assertion, never a possible exception."""
    event, observed = map(_clean_eligibility_event, (wanted["event"], other["event"]))
    if event != observed:
        # A standalone time or condition such as 이번 주 or 사전 예약자 may
        # refer back to the same activity, even in a new paragraph.
        return (event not in observed and observed not in event and " " in other["event"]
                and other["audience"] == wanted["audience"] and other["channel"] == wanted["channel"]
                and not _ELIG_JOINT.search(other["event"]) and observed.endswith(_ELIG_PROGRAMS))
    # An overlapping group (e.g. 어린이 / 초등학생) may qualify the rule.
    groups = {wanted["audience"], other["audience"]}
    return "성인" in groups and bool(groups & {"유아", "어린이", "유치원생", "초등학생"})


def eligibility_conflict(query: str, body: str, *, markdown: bool = True) -> str | None:
    """Detect direct allow-vs-deny polarity contradiction for one event and audience.

    Only explicit single-claim Korean quotation requests qualify; exceptions,
    refutations, neutral checks, past/quoted/contrastive claims, and conflicting
    publisher notices abstain. Dispute/temporal/parenthetical guards apply to
    headings, matching paragraphs, follow-up exception paragraphs, and any
    other paragraph repeating the audience and action.
    """
    if len(query) > 240 or len(body) > 64_000:
        return None
    query = " ".join(unicodedata.normalize("NFC", query).split())
    if (not re.search(_ELIG_ACTION, query) or not (claim := event_quote_claim(query))
            or _ELIG_DISPUTED.search(_IF_STATED.sub("", query))):
        return None
    body_nfc = unicodedata.normalize("NFC", body)
    publisher = ""
    if lead := _ELIG_SOURCE_LEAD.match(query):
        publisher = re.sub(r"(?:자료|공지|안내|게시글|누리집)(?:에서|에는|에)?\s*$", "", lead[0]).strip()
        if publisher and publisher not in body_nfc:
            return None
        claim = claim.removeprefix(lead[0])
    elif venue := _ELIG_VENUE.match(claim):
        publisher, claim = venue[1], claim[venue.end():]
    match = _ELIG_CLAIM.fullmatch(claim)
    if not match or _ELIG_JOINT.search(match["event"]):
        return None
    action, wanted_allowed = _eligibility_polarity(match["predicate"])
    if action is None:
        return None
    event = _clean_eligibility_event(match["event"])
    qualifier = match["audience"] or match["channel"]
    if len(event) < 2 or not qualifier:
        return None
    if (conflicting_publisher(body_nfc, publisher) or _ELIG_GLOBAL_RETRACT.search(body_nfc)
            or _CAUTION.search(claim.replace(match["predicate"], ""))):
        return None
    prose_body, dropped_lines = split_fenced_and_blockquotes(body_nfc, markdown=markdown)
    for dline in dropped_lines:
        d_stripped = dline.strip()
        if not d_stripped:
            continue
        d_compact = "".join(d_stripped.split())
        if (_ELIG_DISPUTED.search(d_stripped)
                or _ELIG_TIME_CHANGE.search(d_stripped)
                or _ELIG_RETRACT_OTHER.search(d_stripped)
                or _ELIG_FOLLOWUP_START.match(d_stripped)
                or (qualifier in d_compact and action in d_compact)
                or (action in d_compact and (_ELIG_POS.search(d_stripped) or _ELIG_NEG.search(d_stripped)))):
            return None
    for line in prose_body.splitlines():
        if line.lstrip().startswith("#"):
            if _ELIG_DISPUTED.search(line):
                return None
            if publisher:
                for org in _ELIG_ORG_TOKEN.findall(line):
                    if org != publisher:
                        return None
    blocks = [b for b in _ELIG_PARAGRAPH_SPLIT.split(prose_body) if b.strip()]
    matched_states = set()
    matched_indices: list[int] = []
    for idx, block in enumerate(blocks):
        block_compact = "".join(block.split())
        related = event in block_compact
        if not related:
            stripped = block.lstrip()
            if _ELIG_RETRACT_OTHER.search(block):
                return None
            if len(block) <= 600 and (
                _ELIG_FOLLOWUP_START.match(stripped)
                or _ELIG_TIME_CHANGE.search(block)
            ):
                return None
            if action not in block_compact:
                continue
        elif (_ELIG_DISPUTED.search(block) or _has_paren_condition(block, _ELIG_PAREN_KW)
                or _ELIG_TIME_CHANGE.search(block) or _ELIG_RETRACT_OTHER.search(block)):
            return None
        if publisher:
            for org in _ELIG_ORG_TOKEN.findall(block):
                if org != publisher:
                    return None
        if related:
            matched_indices.append(idx)
        for sentence in prose(block):
            if publisher and sentence.startswith(publisher):
                sentence = re.sub(rf"^{re.escape(publisher)}(?:에서는?|의)? ", "", sentence)
            compact = "".join(sentence.split())
            if len(sentence) > 300 or "?" in sentence or "？" in sentence:
                if (event in compact and qualifier in compact) or action in sentence:
                    return None
                continue
            if _ELIG_FOLLOWUP_START.match(sentence) or _ELIG_RETRACT_OTHER.search(sentence):
                return None
            if action not in compact:
                continue
            found_match = _ELIG_BODY_CLAIM.fullmatch(sentence)
            if not found_match:
                if qualifier in compact or _ELIG_POS.search(sentence) or _ELIG_NEG.search(sentence):
                    return None
                continue
            if _ELIG_CLAUSE_COND.search(sentence) or _ELIG_QUOTE_MARK.search(sentence):
                return None
            if _separate_eligibility(match, found_match):
                continue
            outside_pred = sentence[:found_match.start("predicate")] + " " + sentence[found_match.end("predicate"):]
            if sentence.count(action) != 1 or _CAUTION.search(outside_pred):
                return None
            obs_action, obs_allowed = _eligibility_polarity(found_match["predicate"])
            obs_event = _clean_eligibility_event(found_match["event"])
            if (obs_action != action or obs_event != event or found_match["audience"] != match["audience"]
                    or found_match["channel"] != match["channel"]):
                return None
            matched_states.add(obs_allowed)
    if matched_states == {not wanted_allowed}:
        for idx in matched_indices:
            if idx + 1 < len(blocks):
                nxt = blocks[idx + 1].lstrip()
                if (_ELIG_FOLLOWUP_START.match(nxt)
                        or (_ELIG_TIME_CHANGE.search(nxt) and len(nxt) <= 600)):
                    return None
        return "activity_eligibility_mismatch"
    return None
