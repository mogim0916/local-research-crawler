"""Locate independent prose without rewriting source characters or offsets."""

import re
from typing import NamedTuple
import unicodedata

from ._navigation_evidence import arrow_pointers, literal_statement, pointer_subject, protected_statement
from .query_intent import (
    PreparedText, _comparison_query, _DOCUMENT_NON_COVERAGE, _enough, _exclusions,
    _matched, _must_match_term, _required_evidence,
)
from .query_polarity import KO_NOT_PUBLISHED


_TITLE = re.compile(
    r" {0,3}#{1,6}[ \t]++[^\r\n]*+(?:\r\n?|\n|$)|"
    r"[^\r\n]+\r?\n {0,3}(?:={3,}|-{3,})[ \t]*(?:\r?\n|$)"
)
_SPACE = re.compile(r"\s*")
_END = re.compile(r"[\r\n]|[.!?。！？](?=\s|$)")
_FIRST_STOP = re.compile(r"""[.!?。！？][”’"']?(?=\s)""")
_STRUCTURE = re.compile(r"[#|<>\x60~\[\]]|(?:^|\n)[ \t]*[-+*•]\s")
_TOPIC_DISCLAIMER = re.compile(
    r"(?:(?:이|본|해당)\s*(?:글|문서|자료|안내|보고서|페이지)(?:에서는|은|는)\s+)?"
    r"(.{1,160}?)\s*(?:관한|대한|다룬|다루는|소개하는|설명하는|관련(?:된|한)?)\s*(?:보도\s*)?"
    r"(?:글|자료|문서|안내문?|주제|내용|페이지|소식|기사|보고서|공지|게시물)[이가은는도]?"
    r"\s*(?:아니다|아닙니다|아님|아니에요)"
)
_UNRELATED = re.compile(
    r"(?:(?:이|본|해당)\s*(?:글|문서|자료|기사|페이지)(?:은|는)\s+)?"
    r"(.{1,160}?)(?:와|과|에|하고)?\s+(?:관련이?\s*없는|무관한)\s*"
    r"(?:글|문서|기사|내용|자료|페이지)(?:입니다|이다|임)?"
)
_NOT_ABOUT = re.compile(
    r"this(?:\s+(?:article|document|guide|page|report|paper|post))?\s+"
    r"(?:is\s+not|isn['’]t)\s+about\s+(?!to\b)(.{1,160})"
)
_NEGATIVE_ENDING = re.compile(r"(?:습니다|는다|아요|음|다|겠습니다)?$")
_CONTRAST = re.compile(r"[,;:]|\b(?:but|however|although|whereas|instead|yet)\b")
_INQUIRY = r"(?:a|an)\s+(?:question|inquiry|enquiry)\s+(?:about|regarding|concerning)\s+"
_RECEIPT = re.compile(
    r"(?P<ko>.{1,160}?)(?:에\s*(?:대한|관한|대해|관해)\s*|\s++(?:관련\s*)?)"
    r"(?:문의|질문|질의)(?:[가이]?\s*(?:(?:접수|제출)(?:됨|(?:됐|되었)(?:다|습니다|음))|"
    r"(?:들어)?왔(?:다|습니다|음))|[을를]\s*(?:받았|접수했|접수하였)(?:다|습니다|음))|"
    rf"(?:we|i)\s+(?:have\s+)?received\s+{_INQUIRY}(?P<active>.{{1,160}})|"
    rf"{_INQUIRY}(?P<passive>.{{1,160}}?)\s+(?:was|has been)\s+(?:received|submitted|filed)"
)
_RECEIPT_REQUEST = re.compile(
    r"(?:문의|질문|질의).{0,36}(?:접수|제출|들어|받|왔|있었|건수|올라)|"
    r"(?:접수|제출|들어온|받은).{0,36}(?:문의|질문|질의)|"
    r"\b(?:questions?|inquir(?:y|ies)|enquir(?:y|ies)|asked)\b", re.I)
_ANSWER_REQUEST = re.compile(
    r"답변|회신|(?:문의|질문|질의).{0,24}(?:답은|답이|답을)|"
    r"\b(?:answer|response|reply|replied|answered)\b", re.I)
_LATER_NOTICE = re.compile(
    r"메뉴|게시판|별책|부록|첨부|질의|질문|문의|확인|탭에서|자료실|[\u1100-\u11ff]|"
    r"\b(?:supplement|appendix|annex|attachment|supplementary|question|inquiry|enquiry)\b", re.I)
_REPLY = re.compile(r"(?:답변|회신|답|answer|response)\s*[:：]\s*\S", re.I)
# An elliptical reply may depend entirely on the preceding subject. Accept
# a short predicate only with a compatible field and unit. Another event's
# attendance, price, or duration does not bind to this topic by proximity.
_NUMBER = r"\d[\d,.]{0,18}"
_REPLY_UNITS = (
    (r"요금|가격|예산|금액|총액|회비|참가비|수강료|입장료|\b(?:price|cost|fee)s?\b",
     rf"(?:{_NUMBER}\s*[천만억]?\s*원|[$€£₩]{_NUMBER}|무료|면제)"),
    (r"인원|정원|몇\s*명|\b(?:capacity|headcount)\b", rf"{_NUMBER}\s*명"),
    (r"일정|날짜|일자|기한|[가-힣]{2,12}일(?=[은는이가\s?]|$)|언제|\b(?:date|deadline)\b",
     r"(?:\d{4}년\s*)?\d{1,2}월\s*\d{1,2}일"),
    (r"기간|시간|\bduration\b", rf"{_NUMBER}\s*(?:초|분|시간|일|주|개월|년)"),
)


class _ReplyField(NamedTuple):
    label: re.Pattern
    unit: re.Pattern
    short_answer: re.Pattern


_REPLIES = tuple(
    _ReplyField(
        re.compile(label, re.I),
        re.compile(unit, re.I),
        re.compile(rf"(?:(?:총|약|합계|1인당|인당|it is)\s*)?{unit}"
                   r"(?:입니다|이다|임)?(?:[.!。](?=\s|$)|$)", re.I),
    )
    for label, unit in _REPLY_UNITS
)


_AUTHOR_QUERY = re.compile(
    r"(?:[가-힣]*사전에서\s+)?(?P<title>[가-힣]{2,40}?)"
    r"(?:[을를]\s*(?:쓴|지은|저술한)\s*사람|의?\s*저자)[은는이가]?"
    r"(?:\s*누구(?:인지|인가요|인가|야|예요|입니까)?)?(?:\s+알려줘)?[.?!]?"
)
_AUTHOR_DEFINITION = re.compile(
    r"(?:[가-힣]+ ){0,5}[가-힣]{2,8}[이가] "
    r"(?:쓴|지은|저술한|찬술한|집필한|(?:[가-힣·, ]{1,80} )?서술한) "
    r"(?:책|역사서|저서|소설|작품|문집|시집)(?:이다|입니다)?"
    r"|저자는 [가-힣]{2,8}(?:이다|입니다)"
)


def author_query_title(plan):
    match = _AUTHOR_QUERY.fullmatch(plan.raw_query.strip())
    if match and not (plan.must_include or plan.exclude_terms or plan._context_text or plan.scope_request.kinds):
        return match["title"]
    return None


def author_lead(text, title):
    """Require the work as the opening topic of an explicit definition."""
    heading = _TITLE.match(text)
    body = text[heading.end():].strip() if heading else text.strip()
    sentence = re.split(r"[.。](?=\s|$)", body, maxsplit=1)[0]
    if re.search(r"아니|아닌|않|없|미상|불명|미확인|비교|번역|편집|인용|발문|서문|해설|대신|다른|경우|조건|못 |안 ", sentence):
        return False
    for topic in (title, f"『{title}』", f"《{title}》"):
        if sentence.startswith(topic):
            tail = sentence[len(topic):]
            return tail.startswith(("은 ", "는 ", "의 ")) and bool(_AUTHOR_DEFINITION.fullmatch(tail[2:]))
    return False


def _notice(sentence, plan):
    """Return redirected terms, () for a generic notice or denial, or None for prose."""
    if literal_statement(sentence):
        return None
    if (pointer := pointer_subject(sentence)) is not None:
        if not pointer:
            return ()
        return _matched(pointer, plan.core_terms, plan, normalized=True) or None
    if _comparison_query(plan) or _CONTRAST.search(sentence):
        return None
    # Acknowledging a question supports a claim about its receipt, not an
    # answer to that question. Keep explicit claims and mixed clauses intact.
    if receipt := _RECEIPT.fullmatch(sentence):
        subject = receipt["ko"] or receipt["active"] or receipt["passive"]
        requested = (plan.raw_query, plan._context_text)
        asks_about_receipt = (any(_RECEIPT_REQUEST.search(part) for part in requested)
                              and not any(_ANSWER_REQUEST.search(part) for part in requested))
        if asks_about_receipt or protected_statement(subject):
            return None
        return _matched(subject, plan.core_terms, plan, normalized=True) or None
    # Recognise the author's declared subject only. A negated fact or a
    # disclaimer about a different topic cannot disqualify the heading.
    if "아" in sentence and (explicit := _TOPIC_DISCLAIMER.fullmatch(sentence)):
        subject = explicit[1]
    elif omission := KO_NOT_PUBLISHED.fullmatch(sentence):
        subject = omission["ko"]
    elif unrelated := _UNRELATED.fullmatch(sentence):
        subject = unrelated[1]
    elif about := _NOT_ABOUT.fullmatch(sentence):
        subject = about[1]
    elif scope := _DOCUMENT_NON_COVERAGE.match(sentence):
        if not _NEGATIVE_ENDING.fullmatch(sentence[scope.end():]):
            return None
        subject = scope["ko"] or scope["en"]
    else:
        return None
    return () if _enough(_matched(subject, plan.core_terms, plan, normalized=True), plan) else None


def _repeated_without_support(body, plan, *, after_statement=False):
    """Require exact repetition throughout the passage, never just a repeated prefix."""
    if arrow_pointers(body):
        return True
    # Preserve measurements, dates and lineated text. Folding separators here
    # is only for comparing repeated paragraphs, never for source offsets.
    if re.search(r"\d|[^\r\n]\r?\n[^\r\n]", body):
        return False
    flat = " ".join(body.split())
    if not flat or (not after_statement and not flat.endswith((".", "!", "?", "。", "！", "？"))):
        return False
    for sample in (flat + " ", flat):
        # An exact period is the first matching rotation of the whole string.
        period = (sample + sample).find(sample, 1)
        if period * 4 <= len(sample):
            unit = sample[:period]
            return not _matched(unit, (*plan.core_terms, *plan.context_terms), plan)
    return False


class _HeadingLead(NamedTuple):
    end: int
    body_terms: list[str]


def heading_lead(text, left, right, plan):
    """A bounded, unstructured passage may depend on its heading alone.

    A distinct opening statement can be shown beside its heading. Otherwise
    leave the repeated body intact for inspection. An empty range indicates
    a failed constraint. None keeps ordinary selection and clipping unchanged.
    """
    if (not 500 < right - left <= 65_536 or not plan.core_terms or plan.navigation_requested
            or _comparison_query(plan) or plan.scope_request.kinds):
        return None
    title = _TITLE.match(text, left, right)
    if not title or _STRUCTURE.search(text, title.end(), right):
        return None
    start = _SPACE.match(text, title.end(), right).end()
    body = text[start:right].rstrip()
    if not body or literal_statement(body):
        return None
    if _repeated_without_support(body, plan):
        end = right
    else:
        boundary = _FIRST_STOP.search(text, start, min(start + 512, right))
        if not boundary:
            return None
        end = boundary.end()
        suffix = text[end:right].strip()
        if (len(suffix) < len(body) // 2
                or not _repeated_without_support(suffix, plan, after_statement=True)):
            return None
    if not _enough(_matched(title[0], plan.core_terms, plan), plan):
        return None
    lead = text[start:end]
    body_terms = _matched(lead, plan.core_terms, plan) if end < right else []
    if len(body_terms) == len(plan.core_terms):
        return None
    # A required term in the heading alone cannot justify a new passage.
    if plan.must_include or plan.exclude_terms:
        view = PreparedText(lead, markdown=True).literal_view
        if (_exclusions(body, plan)[0]
                or not all(_required_evidence(view, _must_match_term(t), plan) for t in plan.must_include)):
            return _HeadingLead(left, [])
    return _HeadingLead(end, body_terms)


def prose_start(text, left, right, plan):
    """Omit a leading referral when independent prose supports its subject.

    Notices inside the body are ignored for this check only. The caller
    always gets one contiguous range of the original text.
    """
    if plan.navigation_requested or not plan.core_terms:
        return left
    title = _TITLE.match(text, left, right)
    cursor = _SPACE.match(text, title.end() if title else left, right).end()
    start, previous, terms = left, None, None
    prefix, body_start, parts = True, cursor, []
    redirected = set()
    while cursor < right:
        # Do not decide on a partial clause, including a very long label.
        boundary = _END.search(text, cursor, min(cursor + 512, right))
        if right - cursor > 512 and (boundary is None or boundary.end() == cursor + 512):
            break
        end = boundary.start() if boundary else right
        sample = text[cursor:end].rstrip()
        if not prefix and not _LATER_NOTICE.search(sample):
            terms = None
        elif sample != previous:
            terms = _notice(unicodedata.normalize("NFC", sample).casefold(), plan)
        previous = sample
        after = _SPACE.match(text, boundary.end() if boundary else right, right).end()
        if terms is None:
            # Keep the normal path to one sentence. Only inspect later
            # sentences in a bounded passage with signs of another referral.
            if prefix and (right - after > 16_384 or not _LATER_NOTICE.search(text, after, right)):
                break
            prefix = False
        else:
            redirected.update(terms)
            if prefix:
                start = after
            else:
                parts.append(text[body_start:cursor])
            body_start = after
        cursor = after
    if not redirected or start == right:
        return start
    # Repeating the site or institution from the heading does not answer a
    # question about a different field, even if a number is present.
    parts.append(text[body_start:right])
    body = unicodedata.normalize("NFC", "\n".join(parts).strip()).casefold()
    heading = _matched(title[0], plan.core_terms, plan) if title else ()
    query = unicodedata.normalize("NFC", plan.raw_query)
    fields = [field for field in _REPLIES if field.label.search(query)]
    focus = redirected.difference(heading)
    # A course name can occur in both a fee question and an unrelated class
    # size. Require the field when only another quantity has been reported.
    conflict = (bool(fields) and not any(field.unit.search(body) for field in fields)
                and any(field.unit.search(body) for field in _REPLIES))
    if not focus or conflict:
        focus = {term for term in plan.core_terms if any(field.label.search(term) for field in fields)}
        if conflict and not focus:
            return right
    if _matched(body, focus or redirected, plan, normalized=True):
        return start
    # Keep an immediate short answer with its subject in a single span.
    if (start > left and not conflict
            and (_REPLY.match(body) or any(field.short_answer.match(body) for field in fields))):
        return left
    return right
