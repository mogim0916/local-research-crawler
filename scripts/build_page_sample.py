"""Rebuild the Stage 1 page-reading URL sample from machine-readable sources.

Listed pages are never visited: only APIs, feeds, raw list files and tracked repository files are read.
Raw responses are cached under tmp/page-sample-cache (git-ignored) so a rebuild with the same cache and
seed gives the same file.
"""

from __future__ import annotations

import argparse
import hashlib
import ipaddress
import json
import random
import re
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path
from xml.etree import ElementTree

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "docs" / "benchmarks" / "stage1-page-reading" / "urls.tsv"
CACHE = ROOT / "tmp" / "page-sample-cache"
SEED = 20261222
USER_AGENT = "local-research-crawler-sample-builder/1.0"
TARGET = 5200
STRATUM_FLOOR = 170
PDF_CAP = 200
MAX_URL = 600
MAX_BYTES = 12_000_000

STRATA = (
    "news", "blog", "government", "university", "academic", "documentation", "code_hosting", "forum_qa",
    "commerce_product", "company_marketing", "js_app", "wiki_reference", "culture_arts", "games", "health",
    "law_policy", "statistics_tables", "pdf_or_file", "korean_portal", "other_language", "short_page", "long_page",
)

PORTALS = ("naver.com", "daum.net", "nate.com", "kakao.com", "zum.com")
CODE_HOSTS = ("github.com", "gitlab.com", "bitbucket.org", "sourceforge.net", "codeberg.org", "gitee.com",
              "github.io", "gitlab.io", "sr.ht", "launchpad.net")


def under(host: str, domains) -> bool:
    return any(host == d or host.endswith("." + d) for d in domains)


# ---------------------------------------------------------------- URL hygiene

SHORTENERS = ("bit.ly", "t.co", "goo.gl", "tinyurl.com", "ow.ly", "is.gd", "buff.ly", "han.gl", "me2.do", "vo.la",
              "youtu.be", "dlvr.it", "lnkd.in", "t.ly", "rb.gy", "cutt.ly", "url.kr", "bitly.com", "amzn.to",
              "wp.me", "tny.im", "naver.me", "bit.do", "shorturl.at", "j.mp", "fb.me", "git.io", "redd.it")
SOCIAL = ("facebook.com", "twitter.com", "x.com", "instagram.com", "linkedin.com", "tiktok.com", "youtube.com",
          "weibo.com", "vk.com", "threads.net", "pinterest.com", "flickr.com", "myspace.com", "t.me", "discord.gg",
          "discord.com", "bsky.app", "telegram.org", "ok.ru", "tumblr.com", "band.us", "cyworld.com", "twitch.tv",
          "patreon.com", "linktr.ee", "about.me", "snapchat.com", "mastodon.social", "kakaocorp.page")
# Archives, trackers and identifier resolvers that add no page variety.
NOT_PAGES = ("web.archive.org", "archive.org", "archive.today", "archive.is", "archive.ph", "webcitation.org",
             "google.com", "google.co.kr", "bing.com", "doubleclick.net", "shields.io", "badgen.net",
             "googleusercontent.com", "gstatic.com", "w3.org.invalid", "toolforge.org", "wmflabs.org")
# Matched against whole host labels / path words, so "essex" or "scunthorpe" stay.
BANNED_WORDS = {
    "porn", "porno", "pornhub", "xxx", "sex", "sexy", "hentai", "xvideos", "xhamster", "escort", "nude", "adult",
    "casino", "casinos", "betting", "bet365", "gambling", "poker", "lottery", "slots", "toto",
    "torrent", "torrents", "warez", "pirate", "thepiratebay", "scihub", "libgen", "zlibrary", "crack", "keygen",
    "malware", "weapon", "weapons", "gun", "guns", "firearm", "firearms", "ammo", "onlyfans", "rule34",
}
BANNED_SUBSTRINGS = ("porn", "casino", "torrent", "sci-hub", "z-lib", "hentai", "xvideo")
ACTION_SEGMENTS = {
    "login", "signin", "sign-in", "sign_in", "logout", "signout", "register", "signup", "sign-up", "join", "cart",
    "basket", "checkout", "unsubscribe", "subscribe", "delete", "remove", "account", "myaccount", "mypage",
    "password", "oauth", "auth", "admin", "wp-admin", "wp-login.php", "login.php", "login.do", "cart.do",
}
# Paths that tend to be a private person's page.
PERSON_SEGMENTS = {"user", "users", "profile", "profiles", "people", "member", "members", "in", "u", "author",
                   "authors", "staff", "faculty"}
# One person's page (profile, CV, obituary) anywhere in a path, query or host.
PERSON_PAGE = re.compile(r"/(person|persons|personalities)(/|\.|$)|/profiles?(/|\.|\?|$)|faculty-?_?profile|professor|obituar"
                         r"|/(vita|cv|resume)([_./-]|$)|/(vita|cv|resume)_|staff_?view|view_?staff|[?&](person_?id|user_?id|member_?(id|no)|login)="
                         r"|[?&](sct=person|w=profile)|^profile\.", re.I)
MEDIA_EXT = re.compile(r"\.(jpe?g|png|gif|svg|webp|bmp|tiff?|ico|mp3|mp4|m4a|avi|mov|wmv|wav|ogg|webm|flv|exe|msi|apk|dmg"
                       r"|iso|css|js)$", re.I)
SECRET_PARAMS = re.compile(r"(token|sess|sid$|jsessionid|phpsessid|auth|passw|pwd|secret|signature|^sig$|"
                           r"api_?key|^key$|access_?key|credential|email|e-mail|otp|ticket|nonce)", re.I)
TRACKING_PARAMS = re.compile(r"^(utm_.*|fbclid|gclid|dclid|msclkid|yclid|mc_cid|mc_eid|igshid|_ga|_gl|ref|ref_src|"
                             r"spm|cmpid|cid|ncid|trk|from|source|feature|sns|share|sharetype|outputtype)$", re.I)
TOKENISH = re.compile(r"[A-Za-z0-9_-]{48,}")


def normalise(url: str) -> str | None:
    """Return the canonical form of a public page URL, or None when it must not be listed."""
    if not isinstance(url, str):
        return None
    url = url.strip()
    if url.startswith("//"):
        url = "https:" + url
    if not url or len(url) > MAX_URL or any(c.isspace() or ord(c) < 32 or c in '<>"{}|\\^`' for c in url):
        return None
    try:
        parts = urllib.parse.urlsplit(url)
        port = parts.port
        host = (parts.hostname or "").rstrip(".")
    except ValueError:
        return None
    if parts.scheme.lower() not in ("http", "https") or parts.username is not None or parts.password is not None:
        return None
    if port not in (None, 80, 443) or "." not in host or "%" in host or "*" in host:
        return None
    try:
        ipaddress.ip_address(host)
        return None
    except ValueError:
        pass
    try:
        ascii_host = host.encode("idna").decode("ascii")
    except UnicodeError:
        return None
    last = ascii_host.rsplit(".", 1)[-1]
    if not (last.isalpha() and len(last) >= 2 or last.startswith("xn--")):
        return None
    if last in ("local", "localhost", "test", "invalid", "example", "internal", "lan", "onion", "arpa", "home"):
        return None
    if under(host, ("example.com", "example.org", "example.net")):
        return None
    if under(host, SHORTENERS) or under(host, SOCIAL) or under(host, NOT_PAGES):
        return None
    path = parts.path or "/"
    if "@" in path or "%40" in path.lower() or "~" in path or "%7e" in path.lower():
        return None
    lowered = urllib.parse.unquote(path).lower()
    segments = [s for s in lowered.split("/") if s]
    if any(s in ACTION_SEGMENTS for s in segments) or any(s in PERSON_SEGMENTS for s in segments[:-1]):
        return None
    if TOKENISH.search(path) and not re.search(r"-[a-z]+-[a-z]+-", lowered) or ";jsessionid" in lowered:
        return None
    if MEDIA_EXT.search(lowered) or PERSON_PAGE.search(f"{lowered}?{parts.query}") or PERSON_PAGE.search(host):
        return None
    words = set(re.split(r"[^a-z0-9]+", host + " " + lowered))
    if words & BANNED_WORDS or any(s in host + lowered for s in BANNED_SUBSTRINGS):
        return None
    kept = []
    for pair in parts.query.split("&") if parts.query else []:
        name = urllib.parse.unquote_plus(pair.split("=", 1)[0])
        value = urllib.parse.unquote_plus(pair.partition("=")[2])
        if TRACKING_PARAMS.match(name):
            continue
        if SECRET_PARAMS.search(name) or "@" in value or TOKENISH.fullmatch(value):
            return None
        if name.lower() in ("action", "do", "cmd", "mode") and re.search(
                r"edit|delete|login|logout|unsubscribe|add|remove|buy|write|download", value, re.I):
            return None
        if "://" in value:  # redirectors
            return None
        kept.append(pair)
    netloc = host if port is None or (parts.scheme.lower(), port) in (("http", 80), ("https", 443)) else f"{host}:{port}"
    return urllib.parse.urlunsplit((parts.scheme.lower(), netloc, path, "&".join(kept), ""))


def host_key(url: str) -> str:
    return (urllib.parse.urlsplit(url).hostname or "").removeprefix("www.")


def dedupe_key(url: str) -> str:
    """http/https, www and a trailing slash are the same page for sampling purposes."""
    parts = urllib.parse.urlsplit(url)
    path = urllib.parse.unquote(parts.path).rstrip("/")
    return f"{host_key(url)}{path}?{parts.query}"


def host_cap(host: str) -> int:
    return 8 if under(host, PORTALS) or under(host, CODE_HOSTS) else 4


# ---------------------------------------------------------------- classification

TLD_LANG = {"kr": "ko", "jp": "ja", "cn": "zh", "tw": "zh", "hk": "zh", "de": "de", "at": "de", "fr": "fr",
            "es": "es", "mx": "es", "ar": "es", "cl": "es", "co": "es", "pe": "es", "ru": "ru", "it": "it",
            "br": "pt", "pt": "pt", "nl": "nl", "pl": "pl", "se": "sv", "no": "no", "dk": "da", "fi": "fi",
            "cz": "cs", "tr": "tr", "gr": "el", "il": "he", "ir": "fa", "sa": "ar", "eg": "ar", "ae": "ar",
            "qa": "ar", "jo": "ar", "ma": "ar", "dz": "ar", "th": "th", "vn": "vi", "id": "id", "ua": "uk",
            "hu": "hu", "ro": "ro", "uk": "en", "us": "en", "au": "en", "nz": "en", "gov": "en", "edu": "en",
            "mil": "en", "ie": "en", "xn--3e0b707e": "ko"}
FILE_EXT = re.compile(r"\.(pdf|hwp|hwpx|docx?|xlsx?|pptx?|csv|zip|epub|odt|ods|txt|xml|json)$", re.I)
NEWS_HOSTS = ("chosun.com", "donga.com", "joongang.co.kr", "joins.com", "hani.co.kr", "khan.co.kr", "yna.co.kr",
              "ytn.co.kr", "kbs.co.kr", "mbc.co.kr", "imbc.com", "sbs.co.kr", "mk.co.kr", "hankyung.com",
              "mt.co.kr", "sedaily.com", "newsis.com", "news1.kr", "ohmynews.com", "pressian.com", "edaily.co.kr",
              "asiae.co.kr", "heraldcorp.com", "kmib.co.kr", "seoul.co.kr", "segye.com", "hankookilbo.com",
              "bbc.com", "bbc.co.uk", "nytimes.com", "theguardian.com", "reuters.com", "apnews.com", "cnn.com",
              "washingtonpost.com", "asahi.com", "yomiuri.co.jp", "mainichi.jp", "nikkei.com", "nhk.or.jp",
              "spiegel.de", "zeit.de", "faz.net", "lemonde.fr", "lefigaro.fr", "elpais.com", "elmundo.es",
              "lenta.ru", "ria.ru", "kommersant.ru", "aljazeera.net", "aljazeera.com", "xinhuanet.com",
              "people.com.cn", "sina.com.cn", "forbes.com", "wsj.com", "bloomberg.com", "npr.org")
ACADEMIC = ("arxiv.org", "doi.org", "nature.com", "sciencedirect.com", "springer.com", "kci.go.kr", "dbpia.co.kr",
            "riss.kr", "jstor.org", "ncbi.nlm.nih.gov", "acm.org", "ieee.org", "wiley.com", "plos.org",
            "frontiersin.org", "mdpi.com", "semanticscholar.org", "koreascience.kr", "scholar.kyobobook.co.kr",
            "kiss.kstudy.com", "cyberleninka.ru", "cairn.info", "jst.go.jp", "cnki.net", "openreview.net")


def classify(url: str, hint: str | None) -> str | None:
    """Stratum from general URL rules first, then from what the source says the site is."""
    parts = urllib.parse.urlsplit(url)
    host = host_key(url)
    path = urllib.parse.unquote(parts.path).lower()
    labels = host.split(".")
    deep = len([s for s in path.split("/") if s])
    if FILE_EXT.search(path):
        return "pdf_or_file"
    if hint in ("short_page", "long_page"):
        return hint
    if under(host, PORTALS):
        return "korean_portal"
    if under(host, CODE_HOSTS):
        return "code_hosting"
    if (under(host, ("law.go.kr", "easylaw.go.kr", "lawmaking.go.kr", "assembly.go.kr", "ccourt.go.kr",
                     "scourt.go.kr", "europa.eu", "legislation.gov.uk", "congress.gov", "law.cornell.edu"))
            or {"law", "laws", "legal", "court", "courts", "parliament", "legislation"} & set(labels)
            or re.search(r"/(law|legislation|statutes?|policy|policies)/", path)):
        return "law_policy"
    if (under(host, ("kosis.kr", "kostat.go.kr", "data.go.kr", "ecos.bok.or.kr", "ourworldindata.org",
                     "index.go.kr", "data.worldbank.org", "statista.com"))
            or labels[0] in ("data", "stat", "stats", "statistics") or re.search(r"/(statistics|stats|datasets?)/", path)):
        return "statistics_tables"
    if (under(host, ("who.int", "nih.gov", "cdc.gov", "kdca.go.kr", "mfds.go.kr", "hira.or.kr", "nhis.or.kr",
                     "mohw.go.kr", "nhs.uk", "mayoclinic.org"))
            or re.search(r"health|hospital|medic|clinic|cancer|disease|pharm|amc\.seoul|snuh", host)
            and not under(host, ACADEMIC)):
        return "health"
    if under(host, ACADEMIC):
        return "academic"
    if labels[-1] in ("gov", "mil", "int") or len(labels) > 2 and labels[-2] in ("go", "gov", "gob", "gouv"):
        return "government"
    if labels[-1] == "edu" or len(labels) > 2 and labels[-2] in ("ac", "edu") or re.search(r"(^|\.)uni-|univ", host):
        return "university"
    if (under(host, ("stackoverflow.com", "stackexchange.com", "superuser.com", "serverfault.com", "askubuntu.com",
                     "reddit.com", "quora.com", "dcinside.com", "clien.net", "ppomppu.co.kr", "ruliweb.com",
                     "fmkorea.com", "news.ycombinator.com", "okky.kr"))
            or labels[0] in ("forum", "forums", "discuss", "community", "bbs", "board")
            or re.search(r"/(forums?|questions|threads?|bbs|board)(/|\.|$)|bbs|board(view|read)", path)):
        return "forum_qa"
    if (labels[0] in ("docs", "doc", "developer", "developers", "manual", "wiki-docs", "api-docs")
            or under(host, ("readthedocs.io", "readthedocs.org", "gitbook.io", "man7.org", "mozilla.org"))
            or re.search(r"/(docs?|documentation|manual|reference|tutorials?|guides?)/", path)):
        return "documentation"
    if (under(host, ("tistory.com", "wordpress.com", "blogspot.com", "medium.com", "substack.com", "velog.io",
                     "brunch.co.kr", "egloos.com", "hatenablog.com", "livejournal.com", "dev.to"))
            or "blog" in labels[0] or re.search(r"/blogs?/", path)):
        return "blog"
    if re.search(r"wiki|encyclop|britannica|dictionary|encykorea|doopedia|baike", host):
        return "wiki_reference"
    if under(host, NEWS_HOSTS) or labels[0] == "news" or re.search(r"news|times|daily|herald|journal(?!s)|press", host) \
            or re.search(r"/(news|article|articles)(/|view|\.|$)|articleview", path):
        return "news"
    if re.search(r"museum|gallery|theat(er|re)|opera|orchestra|library|artcenter|culture|heritage|arts?center", host):
        return "culture_arts"
    if re.search(r"game|gaming|nintendo|playstation|esports", host):
        return "games"
    if re.search(r"/(product|products|shop|store|goods|item|dp)(/|\.|$)|goods(view|detail)|product(view|detail)", path) \
            or labels[0] in ("shop", "store"):
        return "commerce_product"
    if hint == "news":
        return "news" if deep else None
    if hint == "blog":
        return "blog"
    if hint and deep <= 2:
        return hint
    return None


def language(url: str, hint: str | None) -> str:
    host = host_key(url)
    last = host.rsplit(".", 1)[-1]
    path = urllib.parse.unquote(urllib.parse.urlsplit(url).path)
    if under(host, PORTALS) or re.search(r"[가-힣]", path) or re.search(r"/(ko|kr|ko-kr|kor)(/|$)", path, re.I):
        return "ko"
    if last in TLD_LANG:
        return TLD_LANG[last]
    if re.search(r"/(en|en-us|eng|english)(/|$)", path, re.I):
        return "en"
    return hint or "und"


# ---------------------------------------------------------------- fetching

class Fetcher:
    """One request at a time, >= 1 s apart per service; a 403/429 stops that service for the run.

    Wikimedia limits clients without contact details harder, so it stays under 10 a minute."""

    def __init__(self, offline: bool = False):
        self.offline = offline
        self.last: dict[str, float] = {}
        self.stopped: set[str] = set()
        self.failures: list[str] = []

    def get(self, url: str) -> bytes | None:
        cached = CACHE / hashlib.sha256(url.encode()).hexdigest()
        if cached.exists():
            return cached.read_bytes()
        host = urllib.parse.urlsplit(url).hostname or ""
        service = "wikimedia" if under(host, ("wikipedia.org", "wiktionary.org", "wikimedia.org")) else host
        if self.offline or service in self.stopped:
            return None
        gap = 6.5 if service == "wikimedia" else 1.05
        time.sleep(max(0.0, self.last.get(service, 0) + gap - time.monotonic()))
        try:
            request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(request, timeout=30) as response:
                body = response.read(MAX_BYTES + 1)
        except urllib.error.HTTPError as error:
            if error.code in (403, 429):
                self.stopped.add(service)
            self.failures.append(f"{error.code} {url}")
            print("failed", error.code, url[:160], "retry-after", error.headers.get("Retry-After"), flush=True)
            return None
        except Exception as error:  # a source that fails is left out
            self.failures.append(f"{type(error).__name__} {url}")
            return None
        finally:
            self.last[service] = time.monotonic()
        if len(body) > MAX_BYTES:
            self.failures.append(f"too-large {url}")
            return None
        CACHE.mkdir(parents=True, exist_ok=True)
        cached.write_bytes(body)
        return body

    def json(self, url: str):
        body = self.get(url)
        try:
            return None if body is None else json.loads(body)
        except ValueError:
            self.failures.append(f"bad-json {url}")
            return None


@dataclass(frozen=True)
class Candidate:
    url: str
    source: str
    hint: str | None = None
    lang: str | None = None


def wiki_query(fetch: Fetcher, host: str, params: dict, pages: int):
    """Yield the `query` object of each continuation page, bounded by `pages`."""
    base = {"action": "query", "format": "json", "formatversion": "2", **params}
    cont: dict = {}
    for _ in range(pages):
        data = fetch.json(f"https://{host}/w/api.php?" + urllib.parse.urlencode({**base, **cont}))
        if not isinstance(data, dict):
            return
        yield data.get("query") or {}
        cont = data.get("continue") or {}
        if not cont:
            return


# (wiki language, domain pattern, continuation pages of 500, language hint, stratum hint)
EXTURL = [
    ("ko", "*.go.kr", 14, "ko", None), ("ko", "*.or.kr", 14, "ko", None), ("ko", "*.co.kr", 16, "ko", None),
    ("ko", "*.ac.kr", 6, "ko", None), ("ko", "*.kr", 6, "ko", None), ("ko", "*.naver.com", 6, "ko", None),
    ("ko", "*.daum.net", 4, "ko", None), ("ko", "*.nate.com", 1, "ko", None), ("ko", "*.tistory.com", 1, "ko", None),
    ("en", "*.go.kr", 6, "ko", None), ("en", "*.co.kr", 6, "ko", None), ("en", "*.or.kr", 4, "ko", None),
    ("ja", "*.jp", 5, "ja", None), ("zh", "*.cn", 4, "zh", None), ("zh", "*.tw", 3, "zh", None),
    ("de", "*.de", 5, "de", None), ("fr", "*.fr", 5, "fr", None), ("es", "*.es", 4, "es", None),
    ("ru", "*.ru", 5, "ru", None), ("ar", "*.sa", 2, "ar", None), ("ar", "*.eg", 2, "ar", None),
    ("it", "*.it", 3, "it", None), ("pt", "*.br", 3, "pt", None), ("pl", "*.pl", 2, "pl", None),
    ("en", "*.stackexchange.com", 2, "en", None), ("en", "*.readthedocs.io", 2, "en", None),
    ("en", "docs.python.org", 1, "en", None), ("en", "*.github.io", 2, "en", None),
    ("en", "github.com", 2, "en", None), ("en", "*.gov", 3, "en", None), ("en", "*.edu", 3, "en", None),
    ("en", "*.wordpress.com", 2, "en", None), ("en", "*.blogspot.com", 2, "en", None),
]

# Categories tell what a linked official site is about; a missing category simply yields nothing.
CATEGORIES = {
    "en": {
        "commerce_product": ["Online retailers of the United States", "Online retailers of South Korea",
                             "Online retailers of the United Kingdom", "Online retailers of Japan",
                             "Consumer electronics brands", "Clothing brands of the United States",
                             "Online marketplaces", "Furniture retailers of the United States",
                             "Online retailers of India", "Online retailers of Germany", "Toy brands",
                             "Watch brands", "Sportswear brands", "Cosmetics brands"],
        "company_marketing": ["Software companies of the United States", "Companies listed on the Nasdaq",
                              "Software companies of South Korea", "Cloud computing providers"],
        "games": ["Video game development companies", "Browser games", "Massively multiplayer online games",
                  "Indie video games", "Video game websites", "Board game publishing companies"],
        "culture_arts": ["Art museums and galleries in New York City", "Museums in London", "Opera houses",
                         "Symphony orchestras", "Film festivals in the United States", "Theatres in London",
                         "Art museums and galleries in South Korea", "National libraries"],
        "health": ["Medical and health organisations based in the United Kingdom", "Health charities",
                   "Hospital networks in the United States", "Medical websites"],
        "js_app": ["Web applications", "Online music and lyrics databases", "Web mapping services",
                   "Online office suites", "Diagramming software"],
        "forum_qa": ["Internet forums", "Question-and-answer websites"],
        "statistics_tables": ["National statistical services", "Online databases"],
        "wiki_reference": ["Online encyclopedias", "Online dictionaries"],
        "law_policy": ["Think tanks based in the United States", "Legal research"],
        "blog": ["Technology blogs", "Science blogs"],
        "academic": ["Open access journals", "Academic publishing companies", "Scholarly databases",
                     "Eprint archives", "Open-access archives"],
    },
    "ko": {
        "commerce_product": ["대한민국의 온라인 소매업체", "대한민국의 화장품 브랜드", "대한민국의 의류 브랜드"],
        "company_marketing": ["대한민국의 소프트웨어 기업", "코스닥 상장 기업", "한국거래소 상장 기업"],
        "games": ["대한민국의 비디오 게임 회사", "대한민국의 온라인 게임", "MMORPG"],
        "culture_arts": ["대한민국의 미술관", "대한민국의 박물관", "대한민국의 공연장", "대한민국의 영화제"],
        "health": ["대한민국의 병원", "서울특별시의 병원"],
    },
}

# GitHub raw files: (repository, path, stratum hint)
RAW_LISTS = [
    ("facebook/docusaurus", "main/website/src/data/users.tsx", "js_app"),
    ("gatsbyjs/gatsby", "gatsby%402.0.0/docs/sites.yml", "js_app"),
    ("vuejs/awesome-vue", "master/README.md", "js_app"),
    ("enaqx/awesome-react", "master/README.md", "js_app"),
    ("unicodeveloper/awesome-nextjs", "master/README.md", "js_app"),
    ("TheComputerM/awesome-svelte", "main/README.md", "js_app"),
    ("PatrickJS/awesome-angular", "gh-pages/README.md", "js_app"),
    ("GoogleChromeLabs/ProjectVisBug", "main/README.md", None),
    ("awesome-selfhosted/awesome-selfhosted", "master/README.md", "js_app"),
    ("public-apis/public-apis", "master/README.md", "documentation"),
    ("kilimchoi/engineering-blogs", "master/README.md", "blog"),
    ("leereilly/games", "master/README.md", "games"),
    ("ripienaar/free-for-dev", "master/README.md", "company_marketing"),
    ("vinta/awesome-python", "master/README.md", "documentation"),
    ("avelino/awesome-go", "main/README.md", "documentation"),
    ("sindresorhus/awesome-nodejs", "main/readme.md", "documentation"),
    ("kdeldycke/awesome-falsehood", "main/readme.md", "blog"),
    ("brabadu/awesome-fonts", "master/README.md", "culture_arts"),
]


def from_repo() -> list[Candidate]:
    listed = subprocess.run(["git", "ls-files", "docs", "configs", "src"], cwd=ROOT, capture_output=True, check=True,
                            encoding="utf-8").stdout.splitlines()
    found = []
    for name in listed:
        if name.startswith("docs/benchmarks/stage1-page-reading/"):
            continue
        try:
            text = (ROOT / name).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        for raw in re.findall(r"""https?://[^\s"'`<>()\[\]{}|\\]+""", text):
            url = raw.rstrip(".,;:*!?…。")
            if re.search(r"example|localhost|test|//api\.|/api/|/api$|/rest/|/v\d+/|/oai|eutils|\$|\.\.\.", url, re.I):
                continue
            found.append(Candidate(url, f"repo:{name}"))
    return found


def from_exturl(fetch: Fetcher) -> list[Candidate]:
    found = []
    for wiki, pattern, pages, lang, hint in EXTURL:
        source = f"wikipedia-{wiki}:exturlusage:{pattern}"
        for protocol in ("https", "http"):
            params = {"list": "exturlusage", "euquery": pattern, "euprotocol": protocol, "eunamespace": "0",
                      "eulimit": "500", "euprop": "url"}
            count = pages if protocol == "https" else max(1, pages // 2)
            for query in wiki_query(fetch, f"{wiki}.wikipedia.org", params, count):
                rows = query.get("exturlusage") or []
                # ko-wiki generic domains may be any language; only ccTLD patterns carry the hint
                found += [Candidate(r["url"], source, hint, lang if lang == "en" else None) for r in rows if "url" in r]
        print(source, len(found), flush=True)
    return found


def from_categories(fetch: Fetcher) -> list[Candidate]:
    found = []
    for wiki, groups in CATEGORIES.items():
        for stratum, categories in groups.items():
            for category in categories:
                host = f"{wiki}.wikipedia.org"
                prefix = "Category:" if wiki == "en" else "분류:"
                titles = []
                params = {"list": "categorymembers", "cmtitle": prefix + category, "cmnamespace": "0", "cmlimit": "500"}
                for query in wiki_query(fetch, host, params, 1):
                    titles = [m["title"] for m in query.get("categorymembers") or []][:200]
                for start in range(0, len(titles), 50):
                    params = {"prop": "extlinks", "titles": "|".join(titles[start:start + 50]), "ellimit": "max"}
                    for query in wiki_query(fetch, host, params, 8):
                        for page in query.get("pages") or []:
                            for link in page.get("extlinks") or []:
                                found.append(Candidate(link.get("url", ""), f"wikipedia-{wiki}:category:{category}",
                                                       stratum, "en" if wiki == "en" else None))
            print(wiki, stratum, len(found), flush=True)
    return found


def from_wiki_sizes(fetch: Fetcher) -> list[Candidate]:
    """Very short and very long articles, using page sizes reported by the API (different wikis for each)."""
    matrix = fetch.json("https://meta.wikimedia.org/w/api.php?action=sitematrix&format=json&smtype=language")
    codes = []
    for key, value in ((matrix or {}).get("sitematrix") or {}).items():
        if key.isdigit() and any(s.get("code") == "wiki" and "closed" not in s for s in value.get("site") or []):
            codes.append(value["code"])
    # Big wikis first so long articles exist, then a seeded choice of the rest.
    big = "ko en ja zh de fr es ar ru it pt nl pl sv uk vi fa he id tr cs fi hu th el hi bn".split()
    rest = sorted(set(codes) - set(big))
    random.Random(SEED).shuffle(rest)
    wikis = [c for c in big if c in codes] + rest[:80]
    found = []
    for index, code in enumerate(wikis[:100]):
        kinds = [("long_page", {"gapminsize": "90000"}), ("short_page", {"gapmaxsize": "1200"})]
        if code not in ("ko", "en", "ja", "zh", "de", "fr", "es", "ar", "ru"):
            kinds = [kinds[index % 2]]
        for stratum, size in kinds:
            params = {"generator": "allpages", "gapnamespace": "0", "gapfilterredir": "nonredirects",
                      "gaplimit": "12", "prop": "info", "inprop": "url", **size}
            for query in wiki_query(fetch, f"{code}.wikipedia.org", params, 1):
                for page in query.get("pages") or []:
                    found.append(Candidate(page.get("fullurl", ""), f"wikipedia-{code}:allpages:{stratum}", stratum,
                                           code))
    # Few small wikis have 90 kB articles, so more wikis with a lower bar fill the long-page stratum.
    for code in rest[80:130]:
        params = {"generator": "allpages", "gapnamespace": "0", "gapfilterredir": "nonredirects",
                  "gaplimit": "12", "prop": "info", "inprop": "url", "gapminsize": "40000"}
        for query in wiki_query(fetch, f"{code}.wikipedia.org", params, 1):
            for page in query.get("pages") or []:
                found.append(Candidate(page.get("fullurl", ""), f"wikipedia-{code}:allpages:long_page", "long_page",
                                       code))
    print("wiki sizes", len(found), flush=True)
    return found


def from_hn(fetch: Fetcher) -> list[Candidate]:
    base = "https://hacker-news.firebaseio.com/v0/"
    ids: dict[int, str] = {}
    for listing in ("topstories", "beststories", "showstories"):
        for item in fetch.json(f"{base}{listing}.json") or []:
            ids.setdefault(item, listing)
    found = []
    for item, listing in list(ids.items())[:550]:
        data = fetch.json(f"{base}item/{int(item)}.json")
        if isinstance(data, dict) and data.get("url"):
            found.append(Candidate(data["url"], f"hn-api:{listing}", "blog", "en"))
    print("hn", len(found), flush=True)
    return found


def from_raw_lists(fetch: Fetcher) -> list[Candidate]:
    found = []
    for repo, path, hint in RAW_LISTS:
        body = fetch.get(f"https://raw.githubusercontent.com/{repo}/{path}")
        if body is None:
            continue
        for url in re.findall(r"""https?://[^\s"'`<>()\[\]{}|\\]+""", body.decode("utf-8", "replace")):
            found.append(Candidate(url.rstrip(".,;:*!?"), f"github-raw:{repo}/{path}", hint, "en"))
    print("raw lists", len(found), flush=True)
    return found


def from_feeds(fetch: Fetcher) -> list[Candidate]:
    registry = json.loads((ROOT / "src" / "local_crawler" / "news_outlets.json").read_text(encoding="utf-8"))
    found = []
    for outlet in registry["outlets"]:
        if outlet.get("enabled") is False or outlet.get("robots_feed_allowed") is False:
            continue
        body = fetch.get(outlet["feed_url"])
        # DTDs are refused: a feed is untrusted input and needs no entity expansion.
        if body is None or b"<!DOCTYPE" in body[:2000] or b"<!ENTITY" in body:
            continue
        try:
            tree = ElementTree.fromstring(body)
        except ElementTree.ParseError:
            continue
        links = []
        for node in tree.iter():
            tag = node.tag.rsplit("}", 1)[-1]
            if tag in ("item", "entry"):
                for child in node:
                    if child.tag.rsplit("}", 1)[-1] == "link" and child.get("rel", "alternate") == "alternate":
                        links.append((child.get("href") or child.text or "").strip())
        found += [Candidate(u, f"rss:{outlet['id']}", "news", outlet.get("language")) for u in links[:12]]
    print("feeds", len(found), flush=True)
    return found


# ---------------------------------------------------------------- selection

def prepare(candidates: list[Candidate]) -> list[dict]:
    seen: set[str] = set()
    rows = []
    # Specific sources go first so a duplicate keeps the more informative hint.
    for item in candidates:
        url = normalise(item.url)
        if url is None or dedupe_key(url) in seen:
            continue
        lang = language(url, item.lang)
        stratum = classify(url, item.hint)
        if stratum is None and lang not in ("ko", "en", "und"):
            stratum = "other_language"
        if stratum is None:
            continue
        seen.add(dedupe_key(url))
        rows.append({"url": url, "stratum": stratum, "language": lang, "source": item.source})
    return rows


def select(rows: list[dict], target: int = TARGET, seed: int = SEED) -> list[dict]:
    rng = random.Random(seed)
    pool = sorted(rows, key=lambda r: r["url"])
    rng.shuffle(pool)
    chosen: list[dict] = []
    taken: set[str] = set()
    hosts: Counter = Counter()
    strata: Counter = Counter()
    langs: Counter = Counter()

    def add(row: dict, limit: int) -> bool:
        host = host_key(row["url"])
        if row["url"] in taken or hosts[host] >= min(limit, host_cap(host)):
            return False
        if row["stratum"] == "pdf_or_file" and strata["pdf_or_file"] >= PDF_CAP:
            return False
        chosen.append(row)
        taken.add(row["url"])
        hosts[host] += 1
        strata[row["stratum"]] += 1
        langs[row["language"]] += 1
        return True

    queues = defaultdict(list)
    for row in pool:
        queues[row["stratum"]].append(row)
    # 1) a floor for every stratum, spreading over hosts before repeating one
    for stratum in sorted(queues, key=lambda s: len(queues[s])):
        for limit in (1, 2, 4, 8):
            for row in queues[stratum]:
                if strata[stratum] >= STRATUM_FLOOR:
                    break
                add(row, limit)
    # 2) language shares, then 3) the rest, taking strata in turn so no large pool dominates
    for wanted, goal in ((lambda r: r["language"] == "ko", int(target * 0.36)),
                         (lambda r: r["language"] not in ("ko", "en", "und"), int(target * 0.22)),
                         (lambda r: True, target)):
        for limit in (1, 2, 4, 8):
            lanes = [iter([r for r in queues[s] if wanted(r)]) for s in STRATA if s in queues]
            while lanes and len(chosen) < target:
                if goal < target and sum(1 for r in chosen if wanted(r)) >= goal:
                    break
                for lane in list(lanes):
                    if not any(add(row, limit) for row in lane):
                        lanes.remove(lane)
    chosen.sort(key=lambda r: (STRATA.index(r["stratum"]), r["url"]))
    return [{"id": f"p{n:05d}", **row} for n, row in enumerate(chosen, 1)]


def write(rows: list[dict], path: Path) -> None:
    columns = ("id", "url", "stratum", "language", "source")
    lines = ["\t".join(columns)] + ["\t".join(re.sub(r"[\t\r\n]", " ", str(r[c])) for c in columns) for r in rows]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--offline", action="store_true", help="use only cached responses")
    parser.add_argument("--output", type=Path, default=OUT)
    args = parser.parse_args(argv)
    fetch = Fetcher(args.offline)
    # Fetch the most useful Wikimedia queries first, in case the service stops answering part way.
    repo, feeds, hn, raw = from_repo(), from_feeds(fetch), from_hn(fetch), from_raw_lists(fetch)
    exturl = from_exturl(fetch)
    categories = from_categories(fetch)
    sizes = from_wiki_sizes(fetch)
    candidates = repo + feeds + sizes + hn + raw + categories + exturl
    rows = select(prepare(candidates))
    write(rows, args.output)
    print("candidates", len(candidates), "rows", len(rows), "hosts", len({host_key(r["url"]) for r in rows}))
    for name in ("stratum", "language"):
        print(name, sorted(Counter(r[name] for r in rows).items(), key=lambda kv: -kv[1]))
    print("sources", Counter(r["source"].split(":")[0] for r in rows))
    print("stopped", fetch.stopped, "failures", len(fetch.failures))
    for line in fetch.failures[:40]:
        print(" ", line[:200])


if __name__ == "__main__":
    main()
