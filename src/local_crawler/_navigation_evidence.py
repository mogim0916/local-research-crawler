"""Recognize navigation without deleting or rewriting any captured text."""

import re
import unicodedata

from lxml import etree


_REQUEST = re.compile(
    r"목차|목록|링크|바로가기|사이트맵|공식\s*기록|자료실|색인|目次|目录|目錄|リンク|链接|連結|"
    r"(?:어느|어떤|무슨)\s*(?:메뉴|게시판|탭|부록|별책)|"
    r"확인(?:하는|할\s*수\s*있는)?\s*(?:메뉴|게시판|탭)|(?:메뉴|게시판)\s*(?:이름|위치)|"
    r"어디(?:서|에서|에)?\s*(?:확인|찾|볼|봐|보[나면]|나와|실려|수록|게재)|"
    r"\bwhere\s+(?:can|do|should|could)\s+(?:i|we|you)\s+(?:find|see|look up|check|read)\b|"
    r"\bwhere\s+(?:is|are|was|were)\b.{1,120}\b(?:published|listed|reported|documented|available)\b|"
    r"\bwhich\s+(?:menu|tab|appendix|supplement)\b|"
    r"\b(?:table of contents|toc|index|links?|urls?|directory|catalog(?:ue)?|list of|"
    r"official records?|site map|sitemap)\b", re.I)
_NEGATED = re.compile(
    r"(?:목차|목록|링크|색인|메뉴|게시판|부록|별책)(?:은|는|이|가|을|를)?\s*(?:말고|제외|빼고|아닌|아니라)|"
    r"\b(?:no|not|without|excluding)\s+(?:the\s+)?(?:links?|index|toc|menu|appendix|supplement|table of contents)\b", re.I)
_INDEX = re.compile(
    r"(?:전체\s*)?(?:목차|차례)|관련\s*링크|바로가기|메뉴|둘러보기|목록|색인|目次|目录|目錄|"
    r"table of contents|contents|toc|on this page|index|menu|navigation|(?:quick |related )?links", re.I)
_SUPPLEMENT = (
    r"(?:(?:online|electronic|separate|print(?:ed)?|attached)\s+)?"
    r"(?:supplement|appendix|annex|attachment|supplementary materials?)"
)
# Require a complete pointer. A date, a prohibition, or even one independent
# statement outside it is enough to keep an otherwise very short policy.
_DIRECTION = (
    r"(?:(?:자세한|상세|세부)\s*(?:사항|내용|일정|정보|안내)(?:은|는)?\s*)?"
    r"(?:(?:아래|다음|해당|별도|관련)\s*)?(?:공지(?:문|사항)?|공고문?|링크|원문|첨부파일|여기|\x00)"
    r"(?:에서|을|를)?\s*(?:확인|참고|참조|클릭|바로가기)"
    r"(?:해\s*주세요|하세요|하시기\s*바랍니다|할\s*수\s*있습니다)?|"
    r"(?:for (?:more )?(?:details|information),? )?(?:please )?(?:see|visit|check|click|follow|read) "
    r"(?:the )?(?:following |full |official |linked |separate )?"
    rf"(?:links?|announcement|notice|page|guide|here|\x00|{_SUPPLEMENT})"
    r"(?: below| for (?:more |full )?(?:details|information))?"
)
_POINTER = re.compile(
    r"(?:이|본)\s*페이지는\s*(?:목차|링크\s*목록)입니다|"
    rf"{_DIRECTION}|"
    r"자세히\s*보기|더\s*보기|바로가기|이전(?:\s*페이지)?|다음(?:\s*페이지)?|맨\s*위로|"
    r"this page is (?:only )?(?:a |an )?(?:table of contents|index|list of links)|"
    r"read more|learn more|view details|next|previous|back to top|click here|詳細はこちら|查看详情", re.I)
_SUBSTANTIVE = re.compile(
    r"\d|[:：.!?。=]|[가-힣](?:은|는|을|를) |"
    r"(?:입니다|습니다|한다|않음|불가|금지|가능|없음|필수|면제|무료|미정|마감|휴무|전용|보류)$|"
    r"\b(?:is|are|must|not|no|only|prohibited|free|closed|required)\b", re.I)
_HEADING = re.compile(r"#{1,6}[ \t]+")
_BULLET = re.compile(r"(?:[-+*•]|\d{1,9}[.)])[ \t]+")
_LINK = re.compile(r"(?<!!)\[([^\[\]\n]{1,512})\]\([^()\n]*+(?:\([^()\n]*+\)[^()\n]*+)*+\)|"
                   r"<https?://[^<>\s]+>|\bhttps?://\S+", re.I)
_STATEMENT = re.compile(
    r"(?:입니다|습니다|한다|된다|이다|です|ます)[.。]$|"
    r"\b(?:is|are|must|shall|may|opens?|closes?)\b[^.]{1,120}\.$", re.I)
_BLOCKS = frozenset(("p", "li", "div", "br", "section", "article", "ul", "ol"))
_HEADINGS = frozenset(("h1", "h2", "h3", "h4", "h5", "h6"))
_ARROW = re.compile(r"[→⇒➜↗›»]")


def requests_navigation(query, context=""):
    return any(_REQUEST.search(part) for part in (query, context)) and not any(
        _NEGATED.search(part) for part in (query, context))


# A prefix can consist of several prompts before real prose starts. Match
# a whole sentence, never remove a tail with a separate condition or date.
_TOPIC_POINTER = re.compile(
    r"(?:please\s+)?(?:click|tap)\s+here(?:\s+(?:for|to\s+(?:read|view|see))\s+"
    r"(?P<en>[^:;,!?]{1,180}))?|"
    r"(?:please\s+)?(?:read|learn|find\s+out)\s+more\s+about\s+(?P<about>[^:;,!?]{1,180})|"
    r"(?:(?P<ko>[^:;,!?]{1,180})\s+)?(?:(?:여기|링크)(?:을|를)?\s*클릭(?:하세요|해\s*주세요)?|"
    r"(?:더|자세히)\s*보기|바로\s*가기)", re.I)
_DIRECTED_TOPIC = re.compile(
    r"(?:for\s+(?P<en>[^:;,!?]{1,180}),\s*|(?P<ko>[^:;,!?]{1,180}[은는을를])\s+)"
    rf"(?:{_DIRECTION})", re.I)
# The destination names the container for the information. Require the
# complete direction, including the final verb, so that an instruction to
# perform an action in a menu is not mistaken for a referral.
_LOCATION = re.compile(
    r"(?P<ko>[^:;,!?]{1,180}?[은는을를])\s++"
    r"(?P<place>(?:[^\s:;,!?]{1,24}\s++){0,5}(?:메뉴|게시판|탭|자료실|별책|부록|첨부\s*문서))"
    r"(?:(?:에서|[을를])\s*(?:확인|참고|참조)(?:해\s*주세요|하세요|(?:하시기)?\s*바랍니다|할\s*수\s*있습니다)|"
    r"에\s*(?:나와|실려|수록되어|기재되어)\s*있(?:다|습니다))|"
    r"(?P<en>[^:;,!?]{1,180}?)\s+"
    r"(?:(?:is|are)\s+(?:(?:listed|reported|published|available|given)\s+)?|can be found\s+)"
    rf"in\s+(?:(?:the|a|an|our)\s+)?{_SUPPLEMENT}", re.I)
# An annex may be a building and a supplement may be a physical product.
# Without a publication cue, require a subject that names information.
_AMBIGUOUS_PLACE = re.compile(
    r"(?:is|are) in (?:(?:the|a|an|our) )?(?:supplement|annex|appendix|attachment)", re.I)
_INFORMATION = re.compile(
    r"\b(?:information|data|statistics|details?|results?|methods?|measurements?|figures?|sizes?|"
    r"tables?|records?|instructions?|requirements?|prices?|fees?|rates?|dates?|schedules?)\b", re.I)
_POINTER_CONDITION = re.compile(
    r"\b(?:is|are|must|shall|may|was|were|has|have|only|before|after|until|by|if|unless|not|no|closed|required)\b|"
    r"(?:입니다|습니다|합니다|됩니다|까지|부터|아니다|아닙니다|않음|금지|마감|불가|면제|필수|무료|"
    r"경우(?:에만)?|한해|한하여|하면|되면|아니면|이며|이고|라서|지만|아닌|아니라)(?:\s|$)", re.I)
_OTHER_CLAIM = re.compile(
    r"[$£€₩=]|\d\s*(?:천|만|억|원|명|월|일|시|분|%)|\b\d+(?:\.\d+)?\s+[A-Za-z]+|"
    r"\b(?:\w+ed\s+and|and\s+\w+ed)\b|(?:라는|다는)\s", re.I)


def literal_statement(sentence):
    return sentence.startswith((">", '"', "“", "‘", "'")) or "`" in sentence


def protected_statement(sentence):
    """A literal example, value, or separate assertion can itself be evidence."""
    return literal_statement(sentence) or bool(
        _OTHER_CLAIM.search(sentence) or _POINTER_CONDITION.search(sentence))


def pointer_subject(sentence):
    """Return the named topic, an empty generic referral, or None for prose."""
    if literal_statement(sentence):
        return None
    if "](" in sentence:
        sentence = _LINK.sub(lambda match: match[1] or "", sentence)
    # Collapse whitespace only in this classifier. The source offsets are
    # unchanged, and long runs cannot be divided among adjacent expressions.
    sentence = " ".join(sentence.split())
    if _POINTER.fullmatch(sentence):
        return ""
    # Inspect the topic separately because the direction itself can end in 있습니다.
    if match := _TOPIC_POINTER.fullmatch(sentence):
        topic = match["about"] or match["en"] or match["ko"] or ""
    elif match := _DIRECTED_TOPIC.fullmatch(sentence):
        topic = match["en"] or match["ko"]
    elif match := _LOCATION.fullmatch(sentence):
        topic = match["en"] or match["ko"]
        place = match["place"] or ""
        if (match["en"] and _AMBIGUOUS_PLACE.fullmatch(sentence[len(topic):].strip())
                and not _INFORMATION.search(topic)):
            return None
        if protected_statement(topic) or _POINTER_CONDITION.search(place) or _OTHER_CLAIM.search(place):
            return None
        return topic
    else:
        return None
    return None if _POINTER_CONDITION.search(topic) else topic


def _link_marker(label):
    # A lone linked sentence inside prose may itself state a rule. Do not
    # make that exception for a directory of headlines or a list of links.
    return "\x01" if _STATEMENT.search(label) and not _POINTER.fullmatch(label[:-1]) else "\x00"


def arrow_pointers(text):
    """Check every label in a flattened run, including any text after the last arrow."""
    if len(text) > 256_000 or not _ARROW.search(text):
        return False
    previous = None
    for raw in _ARROW.split(text):
        label = raw.strip()
        if not label or label == previous:
            continue
        if len(label) > 256:
            return False
        topic = pointer_subject(unicodedata.normalize("NFC", label))
        if topic is None or protected_statement(topic) or _SUBSTANTIVE.search(topic):
            return False
        previous = label
    return previous is not None


def _only_navigation(blocks, *, under_index=False, pruned_menu=False):
    observed = False
    title, unmarked, links = "", 0, 0
    listed = linked_sentence = False
    explicit_index = under_index
    for kind, raw in blocks:
        if kind == "protected":
            return False
        if kind != "heading" and arrow_pointers(raw):
            observed = True
            continue
        if len(raw) > 512 and "\x00" not in raw and "\x01" not in raw:
            return False
        line = " ".join(raw.split()).strip(" \t:：")
        if not line:
            continue
        if _INDEX.fullmatch(line):
            explicit_index |= kind == "heading"
            observed = under_index = True
            continue
        if kind == "heading":
            title = title or line
            under_index = False
            continue
        # Each anchor is represented by a single placeholder. Inspect all its
        # surrounding text, including tails after emphasis or a closing link.
        if "\x00" in line or "\x01" in line:
            if kind == "text" and not under_index and line == "\x01":
                linked_sentence = True
            line = line.replace("\x01", "\x00")
            links += line.count("\x00")
            if not line.strip("\x00 \t·•,/>›»→|‧｜-–—"):
                observed = True
                continue
        if len(line) > 256:
            return False
        parts = [s.strip() for s in re.split(r"[.!?。！？|·]", line) if s.strip()]
        if parts and all(pointer_subject(s) is not None for s in parts):
            explicit_index |= under_index
            observed = True
            continue
        if len(line) <= 80 and not _SUBSTANTIVE.search(line):
            if under_index:
                listed |= kind == "item"
                unmarked += kind == "text"
                observed = True
                continue
            if title and (line == title or title.endswith(" " + line)):
                continue
        return False
    # A caption outside a list can be useful even when extremely short.
    # With flattened text require an actual heading or a pointer as well.
    if unmarked and (not explicit_index or links or listed or unmarked == 1):
        return False
    return (observed or bool(pruned_menu and title)) and not (linked_sentence and links == 1)


def _html_blocks(root):
    """Inspect the already pruned body before density extraction flattens anchors."""
    fragments, depth = [], 0
    walk = etree.iterwalk(root, events=("start", "end"))
    for event, node in walk:
        tag = node.tag
        if tag in {"table", "dl", "pre", "code", "math", "blockquote", "time", "figure"}:
            yield "protected", ""
            return
        if (tag in _BLOCKS or tag in _HEADINGS) and fragments:
            yield "item" if depth else "text", "".join(fragments)
            fragments.clear()
        if event == "start":
            if tag in _HEADINGS:
                yield "heading", "".join(node.itertext())
                walk.skip_subtree()
            elif tag == "a" and node.get("href"):
                fragments.append(_link_marker("".join(node.itertext()).strip()))
                walk.skip_subtree()
            else:
                depth += tag == "li"
                if node.text:
                    fragments.append(node.text)
        else:
            depth -= tag == "li"
            if node is not root and node.tail:
                fragments.append(node.tail)
    if fragments:
        yield "text", "".join(fragments)


def html_navigation_only(root, *, pruned_menu=False):
    return _only_navigation(_html_blocks(root), pruned_menu=pruned_menu)


def _text_blocks(text, title):
    for i, raw in enumerate(text.splitlines()):
        line = raw.strip()
        if not line:
            continue
        if heading := _HEADING.match(line):
            yield "heading", line[heading.end():].rstrip("# ")
        elif i == 0 and line == title:
            yield "heading", line
        else:
            bullet = _BULLET.match(line)
            if bullet:
                line = line[bullet.end():]
            if ("](" in line and ")" in line) or "://" in line:
                line = _LINK.sub(lambda match: _link_marker(match[1] or ""), line)
            yield "item" if bullet else "text", line


def text_navigation_only(text, *, title="", heading=""):
    # Do not base a negative decision on a prefix of a long capture.
    return bool(text and len(text) <= 256_000 and _only_navigation(
        _text_blocks(text, title), under_index=bool(_INDEX.fullmatch(heading))))
