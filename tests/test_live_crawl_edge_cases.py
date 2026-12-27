"""Synthetic regressions for bot-challenge interstitials and RSS/Atom XML routing."""

from __future__ import annotations

import pytest

from local_crawler.config import Settings
from local_crawler.devdocs import _parser_error_details
from local_crawler.errors import error_code
from local_crawler.extraction import extract_html_page
from local_crawler.html_dom import ExtractionError
from local_crawler.jats import JatsParseError, detect_xml_feed_kind, extract_jats
from local_crawler.network import FetchResult, normalize_url
from local_crawler.service import CrawlerService

PROSE = (
    "Modern web platforms sometimes deploy proof-of-work gates or browser verification "
    "screens before serving automated requests. Researchers studying web archiving must "
    "distinguish an interstitial notice from genuine primary-source prose, preserve exact "
    "wording and citations, and abstain from bypassing access controls. "
) * 4


def _html(body: str, *, title: str = "Synthetic Page", head: str = "") -> bytes:
    return (
        f'<!doctype html><html lang="en"><head><meta charset="utf-8">'
        f"<title>{title}</title>{head}</head><body>{body}</body></html>"
    ).encode("utf-8")


class _FakeFetcher:
    def __init__(self) -> None:
        self.responses: dict[str, FetchResult] = {}

    def add(self, url: str, content: bytes, content_type: str, *, status_code: int = 200) -> None:
        clean = normalize_url(url)
        self.responses[clean] = FetchResult(
            url=clean, content=content, content_type=content_type, status_code=status_code,
        )

    async def fetch(self, url: str, *, respect_robots=True, scope_prefix=None, max_bytes=None) -> FetchResult:
        return self.responses[normalize_url(url)]

    async def aclose(self) -> None:
        pass


@pytest.fixture
def service(tmp_path):
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    fetcher = _FakeFetcher()
    instance = CrawlerService(
        Settings(db_path=tmp_path / "archive.db", document_root=inbox), fetcher=fetcher,
    )
    return instance, fetcher


def test_anubis_challenge_interstitial_is_rejected():
    raw = _html(
        "<main><h1>Making sure you&#39;re not a bot!</h1>"
        "<p id=\"status\">Loading...</p>"
        "<p>Please wait a moment while we ensure the security of your connection.</p>"
        "<footer><p>Protected by Anubis.</p></footer></main>",
        title="Making sure you&#39;re not a bot!",
        head=(
            '<script id="anubis_version" type="application/json">"v1.0.0"</script>'
            '<script id="anubis_challenge" type="application/json">{"rules":{"difficulty":1}}</script>'
        ),
    )
    with pytest.raises(ExtractionError, match="bot challenge") as excinfo:
        extract_html_page(raw, "https://example.org/doc")
    assert error_code(excinfo.value) == "challenge"


def test_anubis_title_without_markers_is_rejected_on_short_page():
    raw = _html(
        "<main><h1>Making sure you\u2019re not a bot!</h1>"
        "<p>Please wait a moment while we ensure the security of your connection.</p></main>",
        title="Making sure you\u2019re not a bot!",
    )
    with pytest.raises(ExtractionError, match="verification") as excinfo:
        extract_html_page(raw, "https://example.org/doc")
    assert error_code(excinfo.value) == "challenge"


def test_recaptcha_challenge_page_with_heavy_inline_script_is_rejected():
    padding_js = "var x = 1; " * 2000  # >20 KB inline script, matching real challenge pages
    raw = _html(
        "<div>Checking your browser before accessing example.org ... "
        '<a href="https://example.org/book/">Click here</a> if you are not automatically '
        "redirected after 5 seconds.</div>",
        title="Checking your browser - reCAPTCHA",
        head=(
            '<base href="https://www.google.com/recaptcha/challengepage/">'
            '<script src="https://www.gstatic.com/_/mss/boq-recaptcha/_/js/k=boq-recaptcha.'
            'RecaptchaChallengePageUi.en_US/m=_b"></script>'
            f"<script>{padding_js}</script>"
        ),
    )
    with pytest.raises(ExtractionError, match="bot challenge") as excinfo:
        extract_html_page(raw, "https://example.org/book/")
    assert error_code(excinfo.value) == "challenge"


def test_vendor_suffixed_browser_check_without_script_marker_is_rejected():
    padding_js = "var y = 2; " * 2000
    raw = _html(
        "<div>Checking your browser before accessing example.org ...</div>",
        title="Checking your browser - reCAPTCHA",
        head=f"<script>{padding_js}</script>",
    )
    with pytest.raises(ExtractionError, match="verification") as excinfo:
        extract_html_page(raw, "https://example.org/book/")
    assert error_code(excinfo.value) == "challenge"


IMPERVA = "/_Incapsula_Resource?SWUDNSAI=31&amp;incident_id=1-2"
CHECK = ('<main><h1>Additional check</h1><p>Our systems saw many automated visits.</p><div class="h-captcha"></div>'
         f"<p>{'Please complete the step above so that we know a person is visiting this website. ' * 9}</p></main>")


@pytest.mark.parametrize("raw", [
    _html(f'<div data-lrc-source="https://example.org{IMPERVA}">{CHECK}</div>'),       # as our browser puts frames into the page
    _html(f'<iframe id="main-iframe" src="{IMPERVA}">Request unsuccessful. Incident ID: 1-2</iframe>'),
    _html('<h4>Enter the characters you see below</h4><form action="/errors/validateCaptcha"><input name="field"></form>',
          title="Shop"),
    _html("<h1>Pardon Our Interruption</h1><p>Something about your browser made us think you were a bot.</p>",
          title="Pardon Our Interruption"),
    _html("<p>Let\u2019s confirm you are human. Complete the security check before continuing.</p>", title="Human Verification"),
    _html("<p>Sorry, we just need to make sure you\u2019re not a robot.</p>", title="Robot Check"),
    _html("<p>Please confirm you are human to go on.</p>", title="Additional security check is required"),
    # a check that a site runs itself, under the site's own name
    _html("<h1>City Library Collections</h1><h2>Verifying that you're human...</h2><p>It will refresh with the content you "
          'requested.</p><form action="/challenge" method="post"><div class="cf-turnstile"></div>'
          '<input type="hidden" name="destination" value="/maps/"></form>', title="Verifying Connection"),
    _html('<h1>City Library</h1><p>Please prove that you are not a robot.</p><div id="box"></div>', title="City Library",
          head='<script src="https://js.hcaptcha.com/1/api.js"></script>'),
    _html('<h1>시립 도서관</h1><p>계속하려면 사람인지 확인해 주세요.</p><div class="g-recaptcha"></div>', title="시립 도서관"),
])
def test_check_pages_of_protection_services_are_never_read_as_the_site(raw):
    with pytest.raises(ExtractionError, match="verification") as excinfo:
        extract_html_page(raw, "https://example.org/doc")
    assert error_code(excinfo.value) == "challenge"


@pytest.mark.parametrize("title,extra", [
    ("Human verification", "<p>The form says: confirm you are human.</p>"),
    ("Field notes", f'<iframe src="https://maps.example{IMPERVA}"></iframe>'),
    ("Field notes", f'<div data-lrc-source="https://maps.example{IMPERVA}">Request unsuccessful.</div>'),
])
def test_a_real_page_that_mentions_or_embeds_a_check_is_read(title, extra):
    page = extract_html_page(_html(f"<main><h1>{title}</h1><p>{PROSE * 2}</p>{extra}</main>", title=title), "https://example.org/a")
    assert "proof-of-work gates" in page["markdown"]


@pytest.mark.parametrize("text,head", [
    ("This site is protected by reCAPTCHA and the Google Privacy Policy and Terms of Service apply.",
     '<script src="https://www.google.com/recaptcha/api.js"></script>'),
    ("The band wrote the song I Am Not a Robot in one evening.", ""),
])
def test_a_short_page_is_read_when_only_one_sign_of_a_check_is_there(text, head):
    raw = _html(f"<main><h1>Notes</h1><p>The old mill opens again in May.</p><p>{text}</p></main>", title="Notes", head=head)
    assert "opens again in May" in extract_html_page(raw, "https://example.org/notes")["markdown"]


def test_a_short_contact_page_with_a_captcha_form_is_read():
    raw = _html("<main><h1>Contact</h1><p>Our office in the old mill is open on weekdays from nine to five.</p>"
                "<p>Write to us with this form. Please confirm you are human before you send it.</p>"
                '<form action="/send"><textarea></textarea><div class="h-captcha"></div></form></main>', title="Contact us")
    assert "open on weekdays" in extract_html_page(raw, "https://example.org/contact")["markdown"]


@pytest.mark.parametrize(
    "title,head",
    [
        ("Anubis and bot challenges in web archiving", ""),
        ("Making sure you're not a bot! — how proof-of-work challenges work", ""),
        ("Checking your browser - reCAPTCHA", '<script src="https://www.google.com/recaptcha/api.js"></script>'),
        ("Making sure you're not a bot!", ""),
    ],
)
def test_legitimate_article_discussing_bot_challenges_is_not_rejected(title, head):
    raw = _html(
        f"<main><article><h1>{title}</h1><p>{PROSE}</p>"
        '<p>For example, a challenge page may display "Checking your browser" or '
        '"Making sure you\'re not a bot!" and mention Anubis using '
        '<code>&lt;script id="anubis_challenge"&gt;</code>.</p></article></main>',
        title=title,
        head=head,
    )
    page = extract_html_page(raw, "https://example.org/articles/bot-challenges")
    assert "proof-of-work gates" in page["markdown"]
    assert "anubis_challenge" in page["markdown"]


def test_legitimate_long_main_without_article_tag_is_not_rejected():
    long_prose = PROSE * 3
    raw = _html(
        f"<main><h1>Checking your browser</h1><p>{long_prose}</p>"
        "<p>Researchers documented Anubis and bot challenge screens in detail.</p></main>",
        title="Checking your browser",
    )
    page = extract_html_page(raw, "https://example.org/guide")
    assert "Researchers documented Anubis" in page["markdown"]


@pytest.mark.parametrize(
    "payload,expected",
    [
        (b'<?xml version="1.0" encoding="UTF-8"?><rss version="2.0"><channel><title>T</title></channel></rss>', "rss"),
        (
            b'<?xml version="1.0" encoding="UTF-8"?>'
            b'<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#" '
            b'xmlns="http://purl.org/rss/1.0/"><channel><title>T</title></channel></rdf:RDF>',
            "rss",
        ),
        (b'<?xml version="1.0" encoding="UTF-8"?><feed xmlns="http://www.w3.org/2005/Atom"><title>T</title></feed>', "atom"),
        (b'<?xml version="1.0" encoding="UTF-8"?><feed xmlns="http://purl.org/atom/ns#"><title>T</title></feed>', "atom"),
        (
            '<?xml version="1.0" encoding="UTF-16"?><rss version="2.0"><channel><title>T</title></channel></rss>'
            .encode("utf-16"),
            "rss",
        ),
        (b'<?xml version="1.0"?><rss version="2.0"><channel><item><title>cut', "rss"),
    ],
)
def test_detect_xml_feed_kind_identifies_rss_and_atom(payload, expected):
    assert detect_xml_feed_kind(payload) == expected


@pytest.mark.parametrize(
    "payload",
    [
        b"",
        b"<article><front><article-meta><title-group><article-title>Study</article-title>"
        b"</title-group></article-meta></front><body><p>Body prose.</p></body></article>",
        b'<!DOCTYPE pmc-articleset PUBLIC "-//NLM//DTD ARTICLE SET 2.0//EN" "https://dtd.example/pmc.dtd">'
        b"<pmc-articleset><article><body><p>Body.</p></body></article></pmc-articleset>",
        b'<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#"><rdf:Description/></rdf:RDF>',
        b"<urlset xmlns=\"http://www.sitemaps.org/schemas/sitemap/0.9\"></urlset>",
        b"not xml at all",
    ],
)
def test_detect_xml_feed_kind_ignores_non_feeds(payload):
    assert detect_xml_feed_kind(payload) is None


@pytest.mark.parametrize(
    "payload",
    [
        b'<!DOCTYPE rss [<!ENTITY boom "AAAAAAAA">]><rss><channel><title>&boom;</title></channel></rss>',
        '<!DOCTYPE rss [<!ENTITY boom "AAAAAAAA">]><rss><channel><title>&boom;</title></channel></rss>'.encode("utf-16"),
        b" " * (10 * 1024 * 1024 + 1) + b"<rss><channel/></rss>",
    ],
    ids=["entity", "utf16-entity", "oversized"],   # the payload itself is too long for a Windows test name
)
def test_detect_xml_feed_kind_refuses_entities_and_oversized_input(payload):
    assert detect_xml_feed_kind(payload) is None
    with pytest.raises(JatsParseError):
        extract_jats(payload, "https://example.org/feed.xml")


@pytest.mark.parametrize(
    "mime,payload,expected_code",
    [
        (
            "text/xml; charset=utf-8",
            b'<?xml version="1.0" encoding="UTF-8"?><rss version="2.0"><channel><title>News</title></channel></rss>',
            "unsupported_document_format:rss_feed",
        ),
        (
            "application/xml",
            b'<?xml version="1.0" encoding="UTF-8"?>'
            b'<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#" '
            b'xmlns="http://purl.org/rss/1.0/"><channel><title>Science</title></channel></rdf:RDF>',
            "unsupported_document_format:rss_feed",
        ),
        (
            "application/xml; charset=utf-8",
            b'<?xml version="1.0" encoding="UTF-8"?><feed xmlns="http://www.w3.org/2005/Atom"><title>Feed</title></feed>',
            "unsupported_document_format:atom_feed",
        ),
    ],
)
async def test_service_rejects_xml_feeds_as_unsupported_not_jats_error(service, mime, payload, expected_code):
    crawler, fetcher = service
    url = "https://example.org/rss.xml"
    fetcher.add(url, payload, mime)
    with pytest.raises(ValueError, match=expected_code) as excinfo:
        await crawler.scrape_url(url)
    assert not isinstance(excinfo.value, JatsParseError)
    assert error_code(excinfo.value) == "unsupported_format"
    assert _parser_error_details(excinfo.value) == {"error_code": expected_code}
    assert crawler.archive.search("News") == []


async def test_service_still_parses_legitimate_jats_article(service):
    crawler, fetcher = service
    url = "https://example.org/article.xml"
    jats = (
        b'<?xml version="1.0" encoding="UTF-8"?>'
        b"<article><front><article-meta><title-group>"
        b"<article-title>Legitimate JATS Article</article-title>"
        b"</title-group></article-meta></front>"
        b"<body><p>Primary study prose discussing RSS and Atom feed syndication.</p></body></article>"
    )
    fetcher.add(url, jats, "application/xml")
    result = await crawler.scrape_url(url)
    assert result["engine"] == "jats"
    assert result["title"] == "Legitimate JATS Article"
    assert "Primary study prose" in result["markdown"]


async def test_service_does_not_archive_bot_challenge_pages(service):
    crawler, fetcher = service
    url = "https://example.org/blocked"
    raw = _html(
        "<main><h1>Making sure you&#39;re not a bot!</h1>"
        "<p>Please wait a moment while we ensure the security of your connection.</p></main>",
        title="Making sure you&#39;re not a bot!",
        head='<script id="anubis_challenge" type="application/json">{}</script>',
    )
    fetcher.add(url, raw, "text/html; charset=utf-8", status_code=202)
    with pytest.raises(ExtractionError, match="bot challenge"):
        await crawler.scrape_url(url)
    assert crawler.archive.search("not a bot") == []
