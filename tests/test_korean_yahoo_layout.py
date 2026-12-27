"""Synthetic pages through the installed DDGS stack, with all HTTP replaced."""

from types import SimpleNamespace
from urllib.parse import quote, urlsplit

import pytest

from local_crawler.discovery import WebDiscovery

TARGET = "https://school.example.test/guide%2F2027?q=C%2B%2B&literal=a%26b&plus=a+b"
BASE = "https://rd.search.yahoo.com/_ylt=abc;_ylu=xyz/RV=2/RE=1800000000/RO=10/RU="
SUFFIX = "/RK=0/RS=abc-X1."
LINK = BASE + quote(TARGET, safe="") + SUFFIX


def card(
    link=LINK, title="입학 <strong>전형</strong> 안내", body="가상대 <b>지원</b> 정보",
    nested="", after_description="",
):
    return f"""
    <section class="dd fst algo s-algo">
      <div class="grp grp-talgo ag-1"><div class="compTitle p-r">
        <a href="https://favicon.example.test/">아이콘</a>
        <h3 class="title d-ib"><a class="s-title fz-m" href="{link}">
          <span class="d-ib p-abs">가상대 <span>school.example.test</span></span>{title}
        </a></h3>
      </div></div>
      <div class="grp grp-talgo-ext"><div class="compText">
        <p class="s-desc">{body}</p>
      </div>{after_description}</div>
      {nested}
    </section>"""


def page(*items):
    return '<main><section class="reg searchCenterMiddle">' + "".join(items) + "</section></main>"


@pytest.fixture
def offline(monkeypatch, request):
    # Exercise DDGS.text, engine selection, Yahoo.search and postprocessing for real.
    from ddgs.http_client import HttpClient

    response = SimpleNamespace(status_code=200, text="", calls=[])

    def http(self, method, url, **kwargs):
        response.calls.append((method, urlsplit(url).hostname, kwargs))
        if urlsplit(url).hostname == "search.yahoo.com":
            return response
        return SimpleNamespace(status_code=503, text="<html></html>")

    monkeypatch.setattr(HttpClient, "request", http)
    monkeypatch.setattr(
        WebDiscovery, "_health_identity", lambda _, name: request.node.nodeid + name
    )
    return response


async def test_korean_uses_mobile_cards_with_no_extra_request(offline):
    second = LINK.replace("rd.search", "r.search").replace("guide", "news")
    inner = card(second, "새 <em>소식</em>", "두 번째").replace("dd fst", "dd")
    offline.text = page(card(nested=inner))
    result = await WebDiscovery(None).search("가상대", limit=5)
    assert [(r["title"], r["snippet"], r["url"]) for r in result["results"]] == [
        ("입학 전형 안내", "가상대 지원 정보", TARGET),
        ("새 소식", "두 번째", TARGET.replace("guide", "news")),
    ]
    assert all(r["metadata_only"] and not r["content_read"] for r in result["results"])
    assert result["attempts"][0]["provider_metadata"]["yahoo_section_candidates"] == 2
    assert [c for c in offline.calls if c[1] == "search.yahoo.com"] == [
        ("GET", "search.yahoo.com", {"params": {"p": "가상대"}})
    ]


async def test_visible_inline_spans_retain_negation_units_and_site_label_boundaries(offline):
    offline.text = page(card(
        title="입장 <span>불가</span> 안내",
        body='주말은 <span>제외</span>됩니다. 10<small>원</small><br>정가<span hidden>무료</span>',
    ))
    found = await WebDiscovery(None).search("한국어 안내문")
    (row,) = found["results"]
    assert row["title"] == "입장 불가 안내"
    assert row["snippet"] == "주말은 제외됩니다. 10원 정가"


async def test_nested_results_in_the_description_group_keep_their_own_links(offline):
    # The outer result's summary is followed by another organic section inside
    # grp-talgo-ext. Similar-looking links in arbitrary widgets stay outside it.
    second = card(LINK.replace("guide", "news"), "둘째", "둘째 설명")
    widget = "<aside>" + card(LINK.replace("guide", "ad")) + "</aside>"
    first = card(after_description=widget + second)
    offline.text = page(first)
    rows = (await WebDiscovery(None).search("가상대", limit=5))["results"]
    assert [(r["title"], r["snippet"], r["url"]) for r in rows] == [
        ("입학 전형 안내", "가상대 지원 정보", TARGET),
        ("둘째", "둘째 설명", TARGET.replace("guide", "news")),
    ]


@pytest.mark.parametrize(("container", "count"), [
    ('class="grp grp-thumbnail-section"', 2),
    ('class="grp grp-thumbnail-section" aria-hidden="true"', 1),
    ('class="grp sponsored grp-thumbnail-section"', 1),
    ('class="grp grp-thumbnail-section-widget"', 1),
])
def test_thumbnail_group_may_contain_next_card_but_does_not_supply_a_result(container, count):
    from ddgs.engines.yahoo import Yahoo

    from local_crawler._ddgs_yahoo import _mobile

    second = card(LINK.replace("guide", "news"), "둘째", "둘째 설명")
    widget = f'<div {container}><a href="{LINK}">사진</a>{second}</div>'
    rows = _mobile(Yahoo().extract_tree(page(card(nested=widget))))
    assert [r.title for r in rows] == ["입학 전형 안내", "둘째"][:count]


@pytest.mark.parametrize(("block", "count"), [
    ('<section class="dd mi6 s-dd AlsoTry_M"><div class="grp grp-alsoTry">{}</div></section>', 3),
    ('<section class="dd mi6 s-dd AlsoTry_M" hidden><div class="grp grp-alsoTry">{}</div></section>', 1),
    ('<section class="dd mi6 s-dd"><div class="grp"><div class="itm">{}</div></div></section>', 1),
    ('<div class="grp grp-alsoTry">{}</div>', 1),
])
def test_results_after_the_block_of_related_searches(block, count):
    from ddgs.engines.yahoo import Yahoo

    from local_crawler._ddgs_yahoo import _mobile

    third = card(LINK.replace("guide", "events"), "셋째").replace("dd fst", "dd lst")
    second = card(LINK.replace("guide", "news"), "둘째", after_description=third)
    related = f'<h3 class="title">관련 검색어</h3><a class="s-title" href="{LINK}">입학 일정</a>'
    rows = _mobile(Yahoo().extract_tree(page(card(after_description=block.format(related + second)))))
    assert [r.title for r in rows] == ["입학 전형 안내", "둘째", "셋째"][:count]


@pytest.mark.parametrize("cause", ["temporary", "plain", "hidden", "echo", "unrelated"])
async def test_only_an_explicit_temporary_error_heading_is_reported(offline, cause):
    message = "We had temporary problems searching for web pages. Search again"
    heading = f'<div class="msg zrp_yst"><h2 class="msg zrpmsg">{message}</h2></div>'
    offline.text = {
        "temporary": heading,
        "plain": "<div>No results</div>",
        "hidden": f"<aside hidden>{heading}</aside>",
        "echo": f"<title>{message}</title><p>{message}</p>",
        "unrelated": heading.replace("zrp_yst", "unrelated"),
    }[cause] + '<ul><li class="yprops-item"><a href="https://menu.test/">Menu</a></li></ul>'
    found = await WebDiscovery(None).search("자료 찾기")
    assert found["results"] == [] and found["status"] == "error"
    (attempt,) = found["attempts"]
    assert attempt["outcome"] == "ambiguous_empty_or_error"
    assert attempt["provider_metadata"].get("yahoo_temporary_error", False) is (cause == "temporary")
    assert sum(host == "search.yahoo.com" for _, host, _ in offline.calls) == 1
    assert message not in str(found)


async def test_native_results_take_precedence_even_on_a_mixed_page(offline):
    offline.text = (
        page(card())
        + """
      <div class="relsrch">
        <div class="compTitle"><a href="https://legacy.example.test/"><h3>기존 제목</h3></a></div>
        <div class="compText">기존 설명</div>
      </div>"""
    )
    result = await WebDiscovery(None).search("전형")
    (row,) = result["results"]
    assert (row["title"], row["snippet"], row["url"]) == (
        "기존 제목",
        "기존 설명",
        "https://legacy.example.test/",
    )


async def test_korean_language_hint_keeps_public_address_and_scope_filters(offline):
    offline.text = page(
        card(),
        card(LINK.replace("school.example.test", "elsewhere.test")),
        card(LINK.replace("school.example.test", "127.0.0.1")),
    )
    result = await WebDiscovery(None).search("Orion", language="ko", domains=["example.test"])
    assert [r["url"] for r in result["results"]] == [TARGET]
    (attempt,) = result["attempts"]
    assert attempt["candidate_counts"] == dict(
        examined=3, invalid=1, relative_url=0, domain_filtered=1, duplicate=0
    )


@pytest.mark.parametrize("status", [403, 429, 503])
async def test_non_successful_pages_are_not_parsed_or_replayed(offline, status):
    offline.status_code = status
    offline.text = page(card())
    result = await WebDiscovery(None).search("입학")
    assert result["results"] == []
    assert sum(host == "search.yahoo.com" for _, host, _ in offline.calls) == 1


async def test_concurrent_english_and_korean_workers_do_not_share_the_parser(offline, monkeypatch):
    import asyncio

    from ddgs.ddgs import ENGINES
    from ddgs.engines.yahoo import Yahoo

    # Give the default auto backend the very same engine and page deterministically.
    monkeypatch.setitem(ENGINES, "text", {"yahoo": Yahoo})
    original = Yahoo.extract_results
    offline.text = page(card())
    service = WebDiscovery(None)
    korean, english = await asyncio.gather(
        service.search("입학", language="ko"), service.search("입학", language="en")
    )
    assert [row["url"] for row in korean["results"]] == [row["url"] for row in english["results"]] == [TARGET]
    assert sum(host == "search.yahoo.com" for _, host, _ in offline.calls) == 2
    assert Yahoo.extract_results is original


@pytest.mark.parametrize(
    "href",
    [
        "/relative",
        "//rd.search.yahoo.com/result",
        TARGET,
        LINK.replace("https://", "http://"),
        LINK.replace("rd.search", "ad.search"),
        LINK.replace("yahoo.com", "yahoo.com.attacker.test"),
        LINK.replace("yahoo.com", "yahoo.com@attacker.test"),
        LINK.replace("yahoo.com", "yahoo.com:443"),
        LINK.replace("/RV=", "?/RV="),
        LINK.replace("/RO=10", "/RU=https%3A%2F%2Fevil.test"),
        LINK.replace("/RK=0", "/RK=0/RU=https%3A%2F%2Fevil.test"),
        LINK.replace(SUFFIX, ""),
        LINK + "?url=https://elsewhere.test/",
        BASE + "%2Frelative" + SUFFIX,
        BASE + "https%253A%252F%252Fschool.example.test" + SUFFIX,
        BASE + "https://school.example.test" + SUFFIX,
        BASE + "https%3A%2F%2Fschool.example.test%2F%FF" + SUFFIX,
        BASE + "https%3A%2F%2Fschool.example.test%2F%ZZ" + SUFFIX,
        BASE + quote("https://name@school.example.test/", safe="") + SUFFIX,
        BASE + quote("https://site.example.test/a/RU=https://elsewhere.test/", safe="") + SUFFIX,
        BASE + quote("https://www.bing.com/aclick?q=ads", safe="") + SUFFIX,
        BASE + quote(LINK, safe="") + SUFFIX,
        pytest.param(
            BASE + quote("https://site.example.test/" + "a" * 8200, safe="") + SUFFIX,
            id="oversized",
        ),
    ],
)
def test_ambiguous_or_untrusted_redirect_is_not_a_candidate(href):
    from local_crawler._ddgs_yahoo import _target

    assert _target(href) is None


def test_only_visible_organic_cards_and_their_own_fields_are_used():
    from ddgs.engines.yahoo import Yahoo

    from local_crawler._ddgs_yahoo import _mobile

    other = LINK.replace("guide", "other")
    inner = card(other, title="진짜 <b>공</b>고", body="안내<script>숨김</script>문")
    first = card(nested=inner).replace("s-desc", "other-desc", 1)
    html = card() + page(
        card().replace("s-algo", "s-algo-ad"),
        card().replace("s-title", "s-title-icon"),
        card().replace("dd fst", "dd fst sponsored"),
        card().replace('class="s-title', 'rel="sponsored" class="s-title'),
        card().replace('class="dd fst', 'hidden class="dd fst'),
        card().replace("grp-talgo ag-1", "grp-talgo-ext"),
        card().replace("</h3>", f'<a class="s-title" href="{other}">두 번째</a></h3>'),
        card(title=""),
        "<aside>" + card() + "</aside>",
        first,
    )
    rows = _mobile(Yahoo().extract_tree(html))
    assert [(r.title, r.body, r.href) for r in rows] == [
        ("입학 전형 안내", "", TARGET),
        ("진짜 공고", "안내문", TARGET.replace("guide", "other")),
    ]


def test_fallback_limit_applies_to_bytes_and_cards_and_is_one_shot():
    from ddgs import DDGS
    from ddgs.engines.yahoo import Yahoo

    from local_crawler._ddgs_yahoo import yahoo_mobile_layout

    html = page(*[card() for _ in range(65)])
    client = DDGS()
    original = Yahoo.extract_results
    with yahoo_mobile_layout(client, len(html.encode())):
        (engine,) = client._get_engines("text", "yahoo")
        assert Yahoo.extract_results is original and Yahoo().extract_results(html) == []
        assert len(engine.extract_results(html)) == 60
        assert engine.extract_results(html) == []
    assert "extract_results" not in vars(engine)
    client = DDGS()
    with yahoo_mobile_layout(client, len(html.encode()) - 1):
        (engine,) = client._get_engines("text", "yahoo")
        assert engine.extract_results(html) == []


def test_unsupported_or_shared_internals_leave_native_engine_alone(monkeypatch):
    from ddgs import DDGS
    from ddgs.ddgs import ENGINES

    from local_crawler._ddgs_yahoo import yahoo_mobile_layout

    client = DDGS()
    (engine,) = client._get_engines("text", "yahoo")
    for obj in (None, object(), client):
        with yahoo_mobile_layout(obj, 10000):
            assert "extract_results" not in vars(engine)

    client = DDGS()
    monkeypatch.setattr(client, "_get_engines", lambda *args: [engine])
    with yahoo_mobile_layout(client, 10000):
        assert "extract_results" not in vars(engine)

    monkeypatch.delitem(ENGINES["text"], "yahoo")
    monkeypatch.setattr(client, "_get_engines", lambda *args: pytest.fail("must not select auto"))
    with yahoo_mobile_layout(client, 10000):
        assert not client._engines_cache
        assert "extract_results" not in vars(engine)


@pytest.mark.parametrize("outer", ['<form action="/consent">', "<div hidden>", "<template>"])
def test_inert_or_consent_markup_is_not_used_as_a_search_page(outer):
    from ddgs.engines.yahoo import Yahoo

    from local_crawler._ddgs_yahoo import _mobile

    assert _mobile(Yahoo().extract_tree(outer + page(card()))) == []


def test_aborted_search_restores_instance_and_preserves_exception():
    from ddgs import DDGS

    from local_crawler._ddgs_yahoo import yahoo_mobile_layout

    client = DDGS()
    with pytest.raises(TimeoutError):
        with yahoo_mobile_layout(client, 10000):
            (engine,) = client._get_engines("text", "yahoo")
            raise TimeoutError
    assert "extract_results" not in vars(engine)
