"""Compare two public reader results, keeping evidence for differences we discount."""

from __future__ import annotations

import re
import unicodedata
from bisect import bisect_left
from collections import Counter, defaultdict, deque
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from functools import lru_cache, partial
from html import unescape
from itertools import zip_longest
from typing import Any
from urllib.parse import unquote, urljoin, urlsplit

from .signed_state import is_token
from .written_dates import dates_in


@dataclass(frozen=True)
class PageCopy:
    url: str
    markdown: str
    title: str = ""
    taken_at: float = 0.0
    state: str = "ok"
    data: Any = None


@dataclass(frozen=True)
class Ignored:
    reason: str
    previous: str
    current: str


@dataclass(frozen=True)
class PageChange:
    status: str
    text: str = ""
    lines: tuple[dict, ...] = ()
    fields: dict = field(default_factory=dict)
    ignored: tuple[Ignored, ...] = ()
    unstable: bool = False


UNSTABLE_WARNING = "읽을 때마다 본문 대부분이 달라져 이 페이지의 변경을 안정적으로 확인하기 어렵습니다."


_WALL = re.compile(
    r"sign in to (?:continue|read|view|access)|log ?in (?:required|to (?:continue|read|view|access))|"
    r"로그인(?:이 필요| 후 (?:이용|확인|열람|계속))|ログインが必要|구독자 전용|subscribe to (?:continue|read)|"
    r"verify (?:that )?you(?:'re| are) (?:a )?human|checking your browser|just a moment|captcha|로봇이 아닙니다|"
    r"access denied|서비스 (?:점검 중|오류)|(?:50[0234] )?(?:internal server error|bad gateway|service unavailable)|"
    r"enable javascript|javascript (?:is )?required", re.I)


def invalid_page(copy):
    if type(copy) is not PageCopy or copy.state not in ("ok", "gone"):
        return "페이지 읽기에 실패했습니다."
    if len(copy.markdown) > 4 * 1024 * 1024 or len(copy.title) > 4096:
        return "페이지가 확인 한도를 넘었습니다."
    visible = copy.markdown.strip()
    if not visible and copy.data in (None, {}, [], ""):
        return "본문이 비어 있습니다."
    head = visible[:500].strip("#* .\n\t")
    if (_WALL.search(copy.title) or (len(visible) < 2000 and _WALL.search(head))
            or re.match(r"(?i)^(?:sign in|log ?in|로그인|ログイン)\s*(?:\n|[|:：-])", head)
            or re.fullmatch(r"(?i)(?:[\s#*]*<(?:!doctype|/?(?:html|body|head|div|span|main))[^>]{0,120}>)+", head)
            or re.fullmatch(r"(?i)login|log in|sign in|로그인|ログイン|access denied|오류|error", copy.title.strip())
            or re.fullmatch(r"(?i)login|log in|sign in|로그인|ログイン|loading|로딩 중|error|오류|403 forbidden", head)):
        return "로그인, 접근 제한 또는 오류 화면이 표시되었습니다."
    return None


_QUOTES = str.maketrans("‘’‚‛“”„‟«»＇＂", "''''" + '"' * 6 + "'\"")
_TRACKING = re.compile(
    r"utm_.*|[a-z]{1,6}clid|[gw]braid|gclsrc|gad_.*|srsltid|mc_[ce]id|_ga|_gl|ref_(?:src|url)?|igsh(?:id)?|spm|scm|_hs(?:enc|mi)|mkt_tok|"
    r"vero_(?:id|conv)|oly_(?:anon|enc)_id|(?:pk|mtm|piwik)_.*|_trk(?:parms|sid)|p[fd]_rd_.*|guce_referrer(?:_sig)?|napm|"
    r"(?:(?:access|auth|csrf|session|x-amz)[_-]?)?token|(?:php|j)?session[_-]?id|nonce|csrf|signature|"
    r"x-amz-(?:signature|date|expires|credential|security-token)", re.I)
# Where a visitor came from, unless the value is a number or names a version: ?ref=v2.1, ?ref=main.
_REFERRER = re.compile(r"_?ref(?:er(?:r?er)?)?")
_VERSION = re.compile(r"[\d.,_-]*|v\d[\w.-]*|(?:refs|heads|tags)/.*|main|master|trunk|develop|release[\w./-]*|[\da-f]{40}", re.I)
_LINK = re.compile(r"(!\[[^\]\n]{0,512}\]\(|\]\(|(?=https?://))([^\s<>()\]]{1,8192})")
_ARGUMENT = re.compile(r"[?&;]([\w.-]{1,64})=([\w%+.~-]{16,512})")
_SEGMENT_ARGUMENT = re.compile(r";([\w.-]{1,64})=[^/;?#]*")
# A quantity without a unit is ambiguous. Match an attention noun next to it, in either order.
_HEAD = (
    r"(?:(?:총|누적|전체|일일|오늘|현재) *)?(?:조회|열람|방문|방문자|방문객|접속자?|독자|시청자?|구독자?|재생|클릭|댓글|답글|덧글|리플|추천|비추천|공감|좋아요|하트|"
    r"공유|읽음|노출|반응|스크랩|북마크|찜|리트윗|리포스트|응원|팔로워|다운로드|이웃|의견)(?: *(?:자? *수|횟수|건수))?|"
    r"(?:(?:総|累計|本日の?|昨日の?|ユニーク) *)?(?:閲覧|表示|再生|視聴|訪問者?|来場者?|来訪者?|読者|購読者?|登録者?|アクセス|ビュー|PV|UU|ユーザー|コメント|返信|レス|回答|感想|"
    r"いいね[!！]?|スキ|高評価|低評価|拍手|応援|シェア|リツイート|リポスト|ブックマーク|お気に入り|保存|クリック|ダウンロード|フォロワー)(?:者?回?数|件数)?|"
    r"(?:浏览|瀏覽|阅读|閱讀|查看|访问|訪問|访客|訪客|播放|点赞|點讚|赞|讚|评论|評論|留言|回复|回覆|收藏|关注|關注|粉丝|粉絲|弹幕|彈幕|人气|人氣|热度|熱度|分享|转发|轉發|点击|點擊|點閱|下载|下載)[量數数次]?|"
    r"(?:page *|video *|post *|unique |total |all[- ]time |daily )?(?:views?|viewers?|watching|likes?|dislikes?|loves?|hits?|visits?|visitors?|reads?|readers?|"
    r"comments?|repl(?:y|ies)|responses?|answers?|retweets?|reposts?|quotes?|plays?|streams?|listens?|listeners?|ratings|reviews?|votes?|upvotes?|downvotes?|claps?|kudos|"
    r"users? (?:online|browsing|active)|reactions?|clicks?|downloads?|installs?|saves?|favou?rites?|forks?|watchers?|stargazers?|"
    r"impressions?|followers?|subscribers?|bookmarks?|hearts?)(?: count)?|"
    r"(?:seiten|beitrags)?(?:aufrufe?|zugriffe?|ansichten|besucher|leser|kommentare?|antworten|reaktionen|stimmen|bewertungen|klicks?)|gefällt mir|geteilt|"
    r"vues?|lectures?|visites?|visiteurs?|lecteurs?|commentaires?|réponses?|réactions?|abonnés?|avis|partages?|(?:mentions? )?j'aime|"
    r"(?:visualizaciones|reproducciones|vistas?|visitas?|visitantes?|lecturas?|lectores?|comentarios?|respuestas?|reacciones|votos?|seguidores|suscriptores|me gusta|veces compartid[oa]s?)")
_ONLINE = (r"(?:users?|guests?|members?|visitors?|people|players|gäster|medlemmar|gäste|mitglieder|benutzer|membres|invités|utilisateurs|usuarios|miembros|"
           r"invitados) (?:are |aktuell )?(?:online|en ligne|en línea)")
_DIGITS = r"(?:\d{1,3}(?: \d{3}){1,5}(?!\d)|\d{1,18}(?:[,.]\d{1,6}){0,5}(?:[KkMm만천억万萬])?)"
_COUNTER = re.compile(  # Between caption and figure: a separator, a bracket of either width, and what sets one of them in bold.
    rf"(?<![\w/?&=])(?:{_HEAD})[ *_]*[:：·=|]?[ *_]*[(\[（［【]?[ *_]*(?P<n>{_DIGITS})(?![\d.,%]| *(?:원|円|[€$%]))"
    rf"(?: *(?:회|개|명|건|件|人|回|次|条|個))?[*_]*[)\]）］】]?(?!\w)"
    rf"|(?<![\w.,:$₩])(?P<m>{_DIGITS})[ *_]*(?:명이|回|次|個|件|人|개의)? *(?:の *)?(?:de )?[*_]*(?:{_HEAD}|{_ONLINE})(?!\w| *\d|[:：](?![ *_]*$))", re.I)
# What stands before such a word without counting it: the number of a chapter or a step.
_CHAPTER = re.compile(r"\d{1,3}(?:[.,]\d{1,2})+")
_STEP = re.compile(r"\d{1,2}[ *_]+(?:view|like|hit|visit|read|comment|reply|answer|quote|play|stream|listen|review|vote|click|download|"
                   r"install|save|fork|bookmark)[ *_]+(?:the|an?|your|our|its|these)\b", re.I)
_BARE_COUNT = re.compile(r"(?:[-*+] )?[(\[（]\d{1,7}[)\]）]")
# The visitors of a blog: "오늘 3 어제 12 전체 4,567", "TODAY 3 | TOTAL 4567".
_TALLY = re.compile(r"(?=.*(?:전체|누적|합계|total|合計|累計|总计|總計))(?=.*(?:오늘|today|本日|今日))"
                    r"(?:[ |/·,*_]*[^\W\d_]{2,9}[ :：*_]*\d{1,3}(?:,?\d{3})*(?![\d.])){2,4}[ *_]*", re.I)
_BADGE = re.compile(r"(?<=\S) NEW(?=\]\(|$)")
_SENTENCE = re.compile(r"[.!?。！？](?=\s|$)|[|·•]")
_RELATIVE = re.compile(
    r"(?:(?:\d{1,9}|한|두|세|네) *(?:(?:초|분|시간|일|주(?:일)?|개월|년) *전|(?:秒|分|分鐘|分钟|時間|小时|小時|日|天|週間?|周|[ヶヵか个個]?月|年) *之?前)"
    r"|(?:\d{1,9}|an?|one) *(?:seconds?|minutes?|hours?|days?|weeks?|months?|years?|mins?|secs?|hrs?|[smhdwy]) ago"
    r"|vor (?:\d{1,9}|eine[mr]?|wenigen) *(?:Sekunden?|Minuten?|Stunden?|Tag(?:en)?|Wochen?|Monat(?:en)?|"
    r"Jahr(?:en)?|Sek|Min|Std)\.?"
    r"|il y a (?:\d{1,9}|une?) *(?:secondes?|minutes?|heures?|jours?|semaines?|mois|ans?|min|[shj])"
    r"|hace (?:\d{1,9}|una?|unos|unas) *(?:segundos?|minutos?|horas?|días?|semanas?|mes(?:es)?|años?|min|[sh])"
    r"|just now|yesterday|방금(?: *전)?|어제|그제|たった今|昨日|一昨日|刚刚|剛剛|刚才|剛才|昨天|gerade(?: eben)?|gestern|"
    r"à l'instant|hier|ahora mismo|ayer)(?=$| *[|·•)\]*])", re.I)
# What stands beside the day of a reading and turns with it.
_HOUR = re.compile(
    r"T?(?:(?:오전|오후|午前|午後|[ap]\.?m\.?) *)?(?<!\d)(?:[01]?\d|2[0-3])(?::[0-5]\d){1,2}(?!\d)(?: *[ap]\.?m\b\.?)?|"
    r"(?:[01]?\d|2[0-3])(?:시|時) *[0-5]?\d(?:분|分)|"
    r"[월화수목금토일]요일|[月火水木金土日]曜日?|\([월화수목금토일月火水木金土日]\)|"
    r"\b(?:mon|tues?|wed(?:nes)?|thu(?:rs?)?|fri|sat(?:ur)?|sun)(?:day)?\b[.,]?", re.I)
_DEADLINE = re.compile(
    r"마감|기한|(?:신청|접수|제출|등록) *(?:일시|기간|시각|일자|날짜|일)|까지|締[め切]|期限|日時|截止|截至|限期|"
    r"\b(?:deadline|expires?|due|cutoff|until|closes?|frist|bis|date limite|échéance|plazo|hasta)\b", re.I)
_AMOUNT = re.compile(
    r"(?:[$₩¥€£₹]|USD|EUR|GBP|KRW|JPY|가격|정가|금액|점수|price|score|prix|preis|precio)[ :：]*\d|"
    r"\d *(?:[만천억]? *원|엔|円|元|달러|점|도|[%％‰₩$€¥£°]|(?:[km]?g|[kcm]?m|m?l|USD|EUR|GBP|KRW|JPY|points?|pts?|mph|kwh|dollars?)\b)|"
    r"(?<![\d:])\d{1,3}(?: *[-–] *\d{1,3}| *: *\d)(?![\d:])", re.I)
_FACT = re.compile(
    r"가격|정가|금액|점수|접수|모집|재고|판매|품절|매진|종료|취소|대기|진행 중|受付|価格|完売|在庫|終了|售罄|状态|"
    r"offen|geschlossen|disponible|fermé|ouvert|cerrado|agotado|abierto|"
    r"\b(?:price|score|prix|preis|precio|open|closed|available|unavailable|sold out|in stock|cancelled|pending)\b", re.I)
_RANKING = re.compile(r"순위|랭킹|순서|ランキング|順位|\brank(?:s|ings?)?\b|\btop\s*\d", re.I)
_STRUCTURAL = re.compile(r"^(?:[#>|*+-]|\d+[.)번위]|~{3})|[|:]")
_LABELLED = re.compile(r"!?\[(?:[^\[\]\\]|\\.|\[[^\[\]]*\])*\]\([^()\s]*(?:\([^()\s]*\)[^()\s]*)*(?: \"[^\n]*?\")?\)")
_NUMBER = re.compile(r"\d{3}|^\d+$")
_SENTENCE_END = re.compile(r"[^\W\d_][\"'”’)\]]*[.?!。？！][\"'”’)\]]*\s*$")
_ITEM = re.compile(r"^(?:\d{1,4}[.)] |[-+*] |\[.+?\]\()")
_TOKEN = re.compile(r"(?:(?<==)[\w+/%.~-]{24,}={0,2}|[a-fA-F0-9]{12,}|\d{1,2}:\d\d(?::\d\d)?|\d+(?:[.,]\d+)*|[^\W\d_]+|[^\s]) *")
_MAX_TEXT = 4 * 1024 * 1024
_MAX_LINES = 80_000
_MAX_DIFF = 128_000
_MAX_EDITS = 1500
_ABSENT = object()


def _query_name(item: str) -> str:
    key, _, value = item.partition("=")
    name = unquote(key).lower()
    if name == "sig" and ((value := unquote(value)) == "…" or is_token(value)):
        return "signature"
    return name


def _visits(raw, changed):
    """A random value that at least three different links share names the visit, not what they lead to."""
    if not any("](" in line and _ARGUMENT.search(line) for line in changed if line):
        return frozenset()
    carriers = defaultdict(set)
    for line in raw:
        if "](" in line:
            for m in _LINK.finditer(line):
                for name, value in _ARGUMENT.findall(m[2]):
                    if is_token(unquote(value)):
                        carriers[value].add(m[2].replace(value, ""))
    return frozenset(value for value, links in carriers.items() if len(links) > 2)


def _link(m: re.Match, visits=frozenset()) -> str:
    prefix, target = m.groups()
    path, mark, query = target.partition("?")
    if prefix.startswith("!"):
        # CDN, cache-buster, resize and format variants keep the alt and file stem.
        stem = path.rsplit("/", 1)[-1]
        stem = re.sub(r"\.(?:jpe?g|png|webp|avif|gif|svg)$", "", stem, flags=re.I)
        return prefix + re.sub(r"[-_@](?:\d+x\d+|\d+x|[a-f0-9]{8,})$", "", stem)
    # The host coins these two anew for each visitor: a session within the path, an address hidden from harvesters.
    path = _SEGMENT_ARGUMENT.sub(lambda s: "" if _TRACKING.fullmatch(s[1]) else s[0], path)
    if "/cdn-cgi/l/email-protection#" in path:
        path = path.partition("#")[0]
    if path.count("/") > 3:
        path = path.rstrip("/")
    if not mark:
        return prefix + path
    query, fragment, anchor = query.partition("#")
    pairs = [(_query_name(item), item) for item in query.replace("&amp;", "&").split("&")]
    signed = any(name in {"signature", "token"} for name, _ in pairs)
    keep = [item for name, item in pairs if not (_TRACKING.fullmatch(name) or (signed and name == "expires")
                                                 or (value := item.partition("=")[2]) in visits
                                                 or (_REFERRER.fullmatch(name) and not _VERSION.fullmatch(value)))]
    return prefix + path + ("?" + "&".join(keep) if keep else "") + fragment + anchor


def _uncount(m: re.Match) -> str:
    """An attention counter without its figure. Within a longer sentence the figure is what the page reports."""
    if _CHAPTER.fullmatch(m["n"] or m["m"]) or _STEP.match(m.string, m.start()):
        return m[0]
    before = _SENTENCE.split(m.string[max(0, m.start() - 300):m.start()])[-1]
    end = _SENTENCE.search(m.string, m.end())
    if end and end[0] not in "|·•":
        rest = before + m.string[m.end():end.start()]
        if len(rest.split()) > 6 or len(rest) > 24 and not rest.isascii():
            return m[0]
    # "1 comment" becomes "2 comments": in these scripts the word goes with its figure.
    return "…" if m["m"] and m[0][-1] < "\u0250" else m[0].replace(m["n"] or m["m"], "…", 1)


def _clean(line, condition, record, visits=frozenset()):
    def step(reason, value):
        if line != value:
            record(reason, line)
        return value

    line = step("whitespace", " ".join(line.split()))
    if len(line) > 8192 or re.search(r"[\u0300-\u036f]{64}", line):
        return line
    line = step("unicode", unicodedata.normalize("NFC", line).translate(_QUOTES))
    if "](" in line or "://" in line:
        line = step("image" if "![" in line else "tracking", _LINK.sub(partial(_link, visits=visits), line))
    if not condition and not _DEADLINE.search(line):
        line = step("relative_time", _RELATIVE.sub("…", line))
    if any(c.isdigit() for c in line):
        line = step("counter", "…" if _BARE_COUNT.fullmatch(line) else re.sub(r"\d[\d,]*", "…", line) if _TALLY.fullmatch(line)
                    else _COUNTER.sub(_uncount, line))
    if "NEW" in line:
        line = step("badge", _BADGE.sub("", line))
    return line


def _blocks(raw, changed, record):
    blocks, block, condition, columns = [], [], False, []
    clean = lru_cache(maxsize=512)(partial(_clean, record=record, visits=_visits(raw, changed)))
    for i, line in enumerate(raw + [""]):
        heading = line.startswith("#") or (line.startswith("**") and line.endswith("**"))
        condition = bool(_DEADLINE.search(line)) if heading else condition
        if not line.startswith("|"):
            columns = []
        elif i + 1 < len(raw) and "---" in raw[i + 1] and not raw[i + 1].strip(" |:-"):
            columns = [k for k, x in enumerate(line.split("|")) if len(x) < 96 and _COUNTER.fullmatch(x.strip(" *_") + " 0")]
        if line in changed:
            line = clean(line, condition)
            if columns:
                cells = line.split("|")
                for k in columns:
                    if k < len(cells) and re.fullmatch(_DIGITS, cells[k].strip(" *_")):
                        record("counter", line)
                        cells[k] = " … "
                line = "|".join(cells)
        if block and (heading or not line.strip()):
            blocks.append(tuple(block))
            block = []
        if heading:
            blocks.append((line,))
        elif line.strip():
            block.append(line)
    return blocks


def _align(old, new, ignored):
    """Match complete prose within a section or framing a structured list. Keep ordered entries in place."""
    def scoped(blocks):
        section, headings = ("", 0), defaultdict(int)
        # Only full sentences flanking a list can move across section boundaries.
        lists = [i for i, block in enumerate(blocks)
                 if len(block) > 1 and _ITEM.match(block[0]) and _ITEM.match(block[1])
                 and (len(block) > 3 or "](" not in block[0])]
        heading, ranked = -1, False
        for i, block in enumerate(blocks):
            first = block[0]
            if first.startswith("#") or (len(block) == 1 and first.startswith("**") and first.endswith("**")):
                heading = i
                headings[first] += 1
                section = first, headings[first]
                ranked = bool(_RANKING.search(first))
            elif _RANKING.fullmatch(first.strip(" :：")):
                heading, ranked = i, True
            elif all(not _STRUCTURAL.search(x) for x in block):
                text = " ".join(block)
                if len(text) > 8192 or _AMOUNT.search(text) or not any(c.isalpha() for c in text):
                    continue
                sentence = text.endswith((".", "!", "?", "。", "！", "？"))
                # Keep each heading's own paragraph attached.
                intro = lists and heading <= 0 and i + 1 < lists[0] and not _STRUCTURAL.search(blocks[i + 1][0])
                outro = lists and heading < lists[-1] < i - 1 and not _ITEM.match(blocks[i - 1][0])
                yield (i, block, section if not ranked and (sentence or len(text.split(None, 3)) >= 3 or len(text) >= 24) else None,
                       sentence and (intro or outro) and not any(c.isdigit() for c in text))

    # A paragraph keeps to its section where it can. What stands before it says whether it may leave that section, and
    # that differs between two paragraphs which have changed places.
    before, after, pairs, taken = list(scoped(old)), list(scoped(new)), {}, set()
    for wide in (False, True):
        locations = defaultdict(deque)
        for i, block, section, flanking in before:
            if i not in taken and (flanking if wide else section):
                locations[None if wide else section, block].append(i)
        for i, block, section, flanking in after:
            if i not in pairs and (flanking if wide else section) and (places := locations.get((None if wide else section, block))):
                pairs[i] = places.popleft()
                taken.add(pairs[i])
    matched = [pairs[i] for i in sorted(pairs)]
    for i, block in zip(sorted(matched), [old[k] for k in matched]):
        if old[i] != block:
            ignored("moved", "\n".join(old[i]), "\n".join(block))
            old[i] = block


def _edits(old, new):
    """Ordered anchors from occurrence queues and a longest increasing subsequence, O(n log n)."""
    first = 0
    while first < min(len(old), len(new)) and old[first] == new[first]:
        first += 1
    last, stop = len(old), len(new)
    while last > first and stop > first and old[last - 1] == new[stop - 1]:
        last -= 1
        stop -= 1
    positions = defaultdict(deque)
    for j in range(first, stop):
        positions[new[j]].append(j)
    ends, chains = [], []
    for i in range(first, last):
        line = old[i]
        if not (queue := positions.get(line)):
            continue
        j = queue.popleft()
        k = bisect_left(ends, j)
        node = (i, j, chains[k - 1] if k else None)
        if k == len(ends):
            ends.append(j)
            chains.append(node)
        else:
            ends[k], chains[k] = j, node
    node, anchors = (chains[-1] if chains else None), [(last, stop)]
    while node:
        i, j, node = node
        anchors.append((i, j))
    a = b = first
    for i, j in reversed(anchors):
        if a < i or b < j:
            yield a, i, b, j
        a, b = i + 1, j + 1


def _clock(line, taken):
    """A line whose date is the day it was read, give or take one: how many days, and all that does not turn with it."""
    folded = line.lower()
    if not taken or len(line) > 8192 or len(folded) != len(line) or "](" in line or _DEADLINE.search(line):
        return None
    for order in ("ymd", "dmy", ""):
        for d in dates_in(folded, order):
            for year in (0,) if d.year else (-1, 0, 1):
                try:
                    today = datetime.fromtimestamp(taken, timezone.utc).date()
                    shift = (date(d.year or today.year + year, d.month, d.day) - today).days
                except (ValueError, OverflowError, OSError):
                    continue
                if abs(shift) <= 1:
                    return shift, _HOUR.sub("", line[:d.start]).strip(), _HOUR.sub("", line[d.end:]).strip()
    return None


def _kind(address):
    """What the addresses of a site's entries share, and the address without what names the visit.

    /news/view/80705 and /news/view/80711 are two articles, /board.php?t=notice&no=12 and ...&no=13 two posts, and so are
    /tech/a-lamp-for-every-dock and /sports/the-crew-wins-at-home. None where neither a number nor a title names an
    entry: a front page or a section, whose links are its content.
    """
    try:
        parts = urlsplit(address)
        # The parts of one publisher: view.paper.co.kr and www.paper.co.kr.
        host = re.sub(r"^.*?\.(?=[^.]+\.(?:[^.]{4,}|[^.]{2,3}\.[^.]{2}|[^.]{2,3})$)", "", parts.hostname or "")
    except ValueError:
        return None, None
    path = _SEGMENT_ARGUMENT.sub("", parts.path).rstrip("/")
    query = {}
    for item in parts.query.replace("&amp;", "&").split("&"):
        name = _query_name(item)
        if item and not _TRACKING.fullmatch(name):
            query[name] = item.partition("=")[2]
    if any(_NUMBER.search(value) for value in query.values()):
        return (host, path, tuple(sorted(query))), (host, path, tuple(sorted(query.items())))
    place = host, path
    steps = path.strip("/").split("/")
    # A title in the address may hold a year of its own: the step that is nothing but a number names the entry.
    at = max((i for i, step in enumerate(steps) if re.fullmatch(r"\d+(?:\.\w{1,5})?", step)), default=None)
    form = m[0].lower() if (m := re.search(r"\.[a-zA-Z]\w{1,4}$", steps[-1])) else ""
    if at is None:
        if len(re.findall(r"[^\W_]+", unquote(steps[-1].removesuffix(form)))) >= 4:
            return (host, "title", form), place
        at = max((i for i, step in enumerate(steps) if _NUMBER.search(step)), default=None)
    if at is None:
        return None, None
    dated = next((i for i in range(at) if re.fullmatch(r"(?:19|20)\d\d", steps[i])), None)
    # Before a date stands the section, which differs between articles of one site. Elsewhere it tells posts from lists.
    common = (dated, None) if dated is not None else (at, tuple(steps[:at]))
    return (host, len(steps), *common, form), place


def _others(lines, url):
    """Lines that only lead to other entries of the page's own kind: a site's latest, related and most read lists."""
    kind, here = _kind(url)
    found = set()
    if not kind or not any(len(x) >= 10 and "](" not in x and _SENTENCE_END.search(x) for x in lines):
        return found
    def leads(match):
        """1 for another entry, 0 for the topic or writer named beside it, and None for all else."""
        target, place = _kind(urljoin(url, unescape(match[2])))
        if target == kind:
            return 1 if place != here else None
        label = match.string[match.string.rfind("[", 0, match.start()) + 1:match.start()]
        return 0 if target is None and len(label) <= 32 and not stated(label.lower()) else None

    def stated(text):
        return _FACT.search(text) or _AMOUNT.search(text) or _DEADLINE.search(text)

    for i, line in enumerate(lines):
        if "](" not in line or len(line) > 8192:
            continue
        links = [m for m in _LINK.finditer(line) if not m[1].startswith("!")]
        # A sentence can end with a link, or go on behind one: "- [The founder](…), an old friend of the house".
        told = _LABELLED.sub("x", line)
        if _SENTENCE_END.search(told) or sum(w[0].islower() for w in told.partition("x, ")[2].split()) > 2:
            continue
        beside = _LABELLED.sub("", line).lower()
        for d in reversed(list(dates_in(beside[:200], "ymd"))):
            beside = beside[:d.start] + beside[d.end:]
        if links and len(beside) <= 80 and not _SENTENCE_END.search(beside) and not stated(beside):
            entries = [leads(m) for m in links]
            if None not in entries and any(entries):
                found.add(i)
    return found


def _detach(old, new, again, url, ignored):
    """What other entries a site shows beside this one is no change of this one."""
    def detach(lines):
        others = _others(lines, url)
        side = [lines[i] for i in sorted(others)]
        lines[:] = [x for i, x in enumerate(lines) if i not in others]
        return side

    before, after = detach(old), detach(new)
    detach(again)
    if before != after:
        gone, come = (list((Counter(x) - Counter(y)).elements()) for x, y in ((before, after), (after, before)))
        for x, y in zip_longest(gone or before[:1], come or after[:1], fillvalue=""):
            ignored("links", x, y)


def _open(now, repeat):
    """Index moving spans in current coordinates, including empty slots between stable anchors."""
    places, gaps = {}, set()
    for a, i, b, j in _edits(now, repeat):
        if a == i:
            gaps.add(a)
        for k in range(a, i):
            places[k] = repeat[b + k - a] if i - a == j - b else None
    return places, gaps


def _fixed(before, line, other):
    """Apply only the substitutions that the immediate repeat also makes at this position."""
    if (max(map(len, (before, line, other))) > 8192 or _AMOUNT.search(line)
            and re.sub(r"[\d,.]+", "#", line) == re.sub(r"[\d,.]+", "#", other)):
        return before, 0
    old, now, repeat = map(_TOKEN.findall, (before, line, other))
    places, gaps = _open(now, repeat)
    size = 0
    for a, i, b, j in reversed(list(_edits(now, old))):
        if (a in gaps if a == i else all(k in places for k in range(a, i))):
            old[b:j] = now[a:i]
            size += sum(map(len, now[a:i]))
    return "".join(old), size


def _shuffle(old, new, again, ignored):
    """A linked heading and its subordinate headings travel together."""
    def runs(lines):
        start, run = 0, []
        for i, line in enumerate(lines + [""]):
            if _ITEM.match(line.lstrip("# ")):
                run.append([line])
            elif run and run[-1][0].startswith("#") and line.startswith(run[-1][0].partition(" ")[0] + "#"):
                run[-1].append(line)
            else:
                if len(run) > 1:
                    yield slice(start, i), run
                start, run = i + 1, []
    for (k, z), (j, y), (i, x) in zip(runs(again), runs(new), runs(old)):
        if y != z and sorted(y) == sorted(z):
            again[k] = new[j]
            if x != y and sorted(x) == sorted(y):
                ignored("order", "\n".join(old[i]), "\n".join(new[j]))
                old[i] = new[j]


def _filter(old, new, again, previous, current, ignored):
    _shuffle(old, new, again, ignored)
    _detach(old, new, again, current.url, ignored)
    places, gaps = _open(new, again) if again else ({}, set())
    conditions, deadline = set(), False
    for k, line in enumerate(new):
        if line.startswith("#") or (line.startswith("**") and line.endswith("**")):
            deadline = bool(_DEADLINE.search(line))
        if deadline:
            conditions.add(k)
    fixed, end, size = [], 0, 0
    for a, i, b, j in _edits(new, old):
        fixed.extend(old[end:b])
        end = j
        if i - a != j - b:
            moving = all(k in places and not _AMOUNT.search(new[k]) for k in range(a, i))
            if (a in gaps if a == i else moving and (i - a > j - b or places[a] is None or len(places) == len(new))):
                ignored("volatile", "\n".join(old[b:j]), "\n".join(new[a:i]))
                size += sum(map(len, new[a:i]))
                fixed.extend(new[a:i])
            else:
                fixed.extend(old[b:j])
            continue
        for k in range(a, i):
            before, line = old[b + k - a], new[k]
            day = _clock(line, current.taken_at)
            if k not in conditions and day and day == _clock(before, previous.taken_at):
                ignored("clock", before, line)
                before = line
            elif k in places:
                value, changed = _fixed(before, line, places[k]) if places[k] else (line, len(line))
                if value != before:
                    ignored("volatile", before, line)
                    before, size = value, size + changed
            fixed.append(before)
    old[:] = fixed + old[end:]
    return size * 2 > sum(map(len, new))


def _diff(old: list[str], new: list[str]) -> tuple[str, tuple[dict, ...]]:
    """Emit both unified text and parse-diff file/chunk/change objects from the same edit ranges."""
    file = {"from": "previous", "to": "current", "deletions": 0, "additions": 0, "chunks": []}
    output = ["--- previous", "+++ current"]
    remaining = _MAX_DIFF
    count = end = 0
    for a, i, b, j in _edits(old, new):
        before = min(2, max(0, a - end))
        after = min(2, len(old) - i, len(new) - j)
        while after and old[i:i + after] != new[j:j + after]:
            after -= 1
        end = i + after
        left, right = a - before, b - before
        rows = []
        old_n, new_n = i - left + after, j - right + after
        old_start, new_start = left + bool(old_n), right + bool(new_n)
        heading = f"@@ -{old_start},{old_n} +{new_start},{new_n} @@"
        file["chunks"].append(dict(content=heading, changes=rows, oldStart=old_start, oldLines=old_n,
                                   newStart=new_start, newLines=new_n))
        output.append(heading)
        offset = 0
        if a < i and b < j and max(len(old[a]), len(new[b])) > 8192:
            while old[a][offset:offset + 1024] == new[b][offset:offset + 1024] and offset < len(old[a]):
                offset += 1024
            offset = max(0, offset - 128)
        for kind, char, seq, start, stop in (("normal", " ", old, left, a), ("del", "-", old, a, i),
                                             ("add", "+", new, b, j), ("normal", " ", old, i, end)):
            for k in range(start, stop):
                value = seq[k]
                if len(value) > 8192:
                    file["truncated"] = True
                    begin = offset if kind != "normal" and k == start else 0
                    value = ("…" if begin else "") + value[begin:begin + 8192] + ("…" if begin + 8192 < len(value) else "")
                if len(value) > remaining or count >= _MAX_EDITS:
                    file["truncated"] = True
                    output.append("… 변경 표시 한도를 넘었습니다.")
                    return "\n".join(output), (file,)
                remaining -= len(value)
                count += 1
                item = {"type": kind, kind: True, "content": char + value}
                if kind == "normal":
                    item.update(ln1=k + 1, ln2=k + 1 + (b - a if k < a else j - i))
                else:
                    item["ln"] = k + 1
                    file["deletions" if kind == "del" else "additions"] += 1
                rows.append(item)
                output.append(item["content"])
    return ("\n".join(output), (file,)) if file["chunks"] else ("", ())


def _validate_data(data: Any):
    budget, chars = 20_000, _MAX_TEXT

    def visit(value, depth):
        nonlocal budget, chars
        budget -= 1
        if budget < 0 or chars < 0 or depth > 32:
            raise ValueError("비교할 JSON의 크기 또는 깊이 한도를 넘었습니다.")
        if isinstance(value, dict):
            for key, child in value.items():
                if not isinstance(key, str) or len(key) > 1024:
                    raise ValueError("JSON 필드 이름을 확인해 주세요.")
                chars -= len(key)
                visit(child, depth + 1)
        elif isinstance(value, list):
            for child in value:
                visit(child, depth + 1)
        elif isinstance(value, str):
            chars -= len(value)
        elif value is not None and not isinstance(value, (bool, int, float)):
            raise ValueError("JSON으로 표현할 수 없는 값입니다.")

    visit(data, 0)
    if chars < 0:
        raise ValueError("비교할 JSON의 크기 한도를 넘었습니다.")


def _list_pairs(old, new):
    # Deletions use old slots. A new entry taking a deleted slot is a replacement.
    for key in ("id", "key", "name", "이름", "名称"):
        if not all(isinstance(x, dict) and type(x.get(key)) in (str, int) for x in old + new):
            continue
        previous = {v[key]: i for i, v in enumerate(old)}
        current = {v[key]: i for i, v in enumerate(new)}
        if len(previous) == len(old) and len(current) == len(new):
            deleted = [i for k, i in previous.items() if k not in current]
            remaining = set(deleted)
            pairs = []
            for i, item in enumerate(new):
                origin = previous.get(item[key])
                if origin is None and i in remaining:
                    origin = i
                    remaining.remove(i)
                pairs.append((i, origin, i))
            return pairs + [(i, i, None) for i in sorted(remaining)]
    return [(i, i if i < len(old) else None, i if i < len(new) else None) for i in range(max(len(old), len(new)))]


def _fields(before, after, ignored) -> dict:
    _validate_data(before)
    _validate_data(after)
    changes = {}

    def walk(a, b, path):
        if isinstance(a, dict) and isinstance(b, dict):
            for key in sorted(a.keys() | b.keys()):
                walk(a.get(key, _ABSENT), b.get(key, _ABSENT), path + "/" + key.replace("~", "~0").replace("/", "~1"))
            return
        if isinstance(a, list) and isinstance(b, list):
            for index, i, j in _list_pairs(a, b):
                if i is not None and j is not None and i != j:
                    ignored("entry_order", f"{path}/{i}", f"{path}/{j}")
                walk(a[i] if i is not None else _ABSENT, b[j] if j is not None else _ABSENT, f"{path}/{index}")
            return
        elif type(a) is type(b) and a == b:
            return
        changes[path] = {"previous": None if a is _ABSENT else a, "current": None if b is _ABSENT else b}

    walk(before, after, "")
    return changes


def _window(old, new):
    """For a flood of tiny lines, retain context around the first through the last edit."""
    start = 0
    length = min(len(old), len(new))
    while start + 4096 < length and old[start:start + 4096] == new[start:start + 4096]:
        start += 4096
    end = 0
    while (end + 4096 < length - start
           and old[len(old) - end - 4096:len(old) - end] == new[len(new) - end - 4096:len(new) - end]):
        end += 4096
    # Always keep the whole first and last lines at each cut.
    left = old.rfind("\n", 0, max(0, start - 1024)) + 1
    right = old.find("\n", len(old) - end + 1024)
    tail = len(old) - right if right >= 0 else 0
    return old[left:len(old) - tail], new[left:len(new) - tail]


def compare(previous: PageCopy | None, current: PageCopy, *, history: Sequence[PageCopy] = (),
            again: PageCopy | None = None) -> PageChange:
    """Only an immediate repeat can demonstrate volatility. Earlier visits may represent real changes."""
    if current.state not in ("gone", "ok") or (previous and previous.state not in ("gone", "ok")):
        raise ValueError("읽기에 실패해 변경 여부를 판단할 수 없습니다.")
    if current.state == "gone":
        return PageChange("same" if previous and previous.state == "gone" else "removed")
    if previous is None or previous.state == "gone":
        _validate_data(current.data)
        return PageChange("new")
    notes = []

    def ignored(reason, a, b):
        if len(notes) < 256:
            notes.append(Ignored(reason, a[:512], b[:512]))
        elif len(notes) == 256:
            notes.append(Ignored("truncated", "", ""))

    fields = _fields(previous.data, current.data, ignored)
    text, lines, unstable = "", (), False
    old, new = previous.markdown, current.markdown
    if old != new or previous.title != current.title:
        if max(len(old), len(new)) <= _MAX_TEXT and max(old.count("\n"), new.count("\n")) > _MAX_LINES:
            old, new = _window(old, new)
            again = None
        if (max(len(previous.markdown), len(current.markdown), len(previous.title), len(current.title)) > _MAX_TEXT
                or max(old.count("\n"), new.count("\n")) > _MAX_LINES):
            return PageChange("changed", "문서가 커서 변경 내역을 표시할 수 없습니다.", fields=fields, ignored=tuple(notes))
        copies = [previous, current]
        raw = [old.split("\n"), new.split("\n")]
        if (again and not invalid_page(again) and again.state == "ok" and again.url == current.url
                and again.markdown and (again.markdown, again.title) != (new, current.title)
                and again.markdown.count("\n") <= _MAX_LINES):
            copies.append(again)
            raw.append(again.markdown.split("\n"))
        changed = {s for group in zip_longest(*raw) if any(s != group[0] for s in group[1:]) for s in group}
        evidence = defaultdict(lambda: ([], []))
        blocks, titles = [], []
        for side, (copy, body) in enumerate(zip(copies, raw)):
            def record(reason, line):
                if side < 2 and len(evidence[reason][side]) <= 256:
                    evidence[reason][side].append(line)
            titles.append(_clean(copy.title, False, record))
            blocks.append(_blocks(body, changed, record))
        _align(blocks[0], blocks[1], ignored)
        for reason, (left, right) in evidence.items():
            for x, y in zip_longest(left, right, fillvalue=""):
                if x != y:
                    ignored(reason, x, y)
        first, second, *repeats = [([f"# {t}"] if t else []) + [x for block in parts for x in block]
                                   for t, parts in zip(titles, blocks)]
        if first != second and " ".join(first) != " ".join(second):
            unstable = _filter(first, second, repeats[0] if repeats else [], previous, current, ignored)
            text, lines = _diff(first, second)
        if not text and not notes:
            ignored("whitespace", old, new)
    return PageChange("changed" if text or fields else "same", text, lines, fields, tuple(notes), unstable)
