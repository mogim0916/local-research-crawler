"""Statements a page can support on its own, including what must not become a fact."""

import json

import pytest
from lxml import etree
from pydantic import BaseModel

from local_crawler.page_facts import Fact, page_facts
from local_crawler.page_source import ParsedPage
from local_crawler.structured_extract import Source, extract_values


def page(body):
    return ParsedPage(body.encode(), "https://example.org/", "text/html; charset=utf-8")


def ld(value):
    raw = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    return f'<script type="application/ld+json">{raw}</script>'


def schema(**fields):
    return {"type": "object", "properties": {name: {"type": value} if isinstance(value, str) else value
                                             for name, value in fields.items()}}


async def told(fields, facts):
    """What the page's own data answers without a model, after the checks that a model's answer goes through."""
    result = await extract_values(None, Source("", "https://example.org/", facts=facts), schema=fields, seconds=5)
    assert len(result.evidence) + len(result.missing) >= len(fields["properties"])
    return {name: value for name, value in result.data.items() if value is not None}


@pytest.mark.parametrize("attrs", ["hidden", 'class="paywall"', 'data-private="true"', 'class="concealed-by-style"'])
def test_restricted_metadata_never_becomes_a_fact(attrs):
    doc = page('<html><head><style>.concealed-by-style{display:none}</style>'
               + ld({"@type": "Book", "name": "공개 제목", "price": 20})
               + f'</head><body><section {attrs}>'
               + ld({"@type": "Book", "name": "비공개 제목", "isAccessibleForFree": False})
               + '<meta property="og:title" content="비공개 별칭"></section></body></html>')
    # A restriction still applies to the rest of the page, even inside a hidden container.
    assert page_facts(doc) == (Fact("Book.name", "공개 제목", "json-ld"),)


def test_restricted_metadata_is_absent_from_the_reader_and_the_shared_page_is_unchanged():
    from local_crawler.extraction import extract_html_page

    doc = page('<html><head><title>관람 안내</title></head><body><article><h1>관람 안내</h1><p>'
               + "이달의 상설 전시 이용 안내입니다. " * 30 + '</p><section data-requires-auth="true">'
               + ld({"@type": "Book", "name": "회원전용도서"}) +
               '<meta property="og:title" content="회원전용제목"></section></article></body></html>')
    original = etree.tostring(doc.root)
    result = extract_html_page(doc.raw, doc.url, page=doc)
    assert "회원전용" not in repr(result)
    assert page_facts(doc) == ()
    assert etree.tostring(doc.root) == original


def test_broken_json_ld_is_read_without_changing_a_string_or_a_number():
    facts = page_facts(page(ld(r'''
    <!--
    // the feed
    {"@context":"https://schema.org", "@graph":[
        {"@type": ["https://schema.org/Product"], "name":"새 상품 &amp; 가격",
         "offers":{"@type":"Offer","price":129.00,/* 현지 */"priceCurrency":"KRW",},
         "url":"https://example.org/a//b?x=1&y=2",
         "description":"그대로 /* ... */ ,} // \"문자열\"", "available": true, "missing":null},
        {"@type":"Article", "author":{"@type":"Person","name":"李明"},},
    ]}
    {"@type":"Recipe","ingredient":["두부","참기름",null,"ねぎ",]}
    -->
    ''')))
    assert facts == (
        Fact("Product.name", "새 상품 & 가격", "json-ld"),
        Fact("Product.offers.price", "129.00", "json-ld"),
        Fact("Product.offers.priceCurrency", "KRW", "json-ld"),
        Fact("Product.url", "https://example.org/a//b?x=1&y=2", "json-ld"),
        Fact("Product.description", '그대로 /* ... */ ,} // "문자열"', "json-ld"),
        Fact("Product.available", "true", "json-ld"),
        Fact("Article.author.name", "李明", "json-ld"),
        Fact("Recipe.ingredient.0", "두부", "json-ld"),
        Fact("Recipe.ingredient.1", "참기름", "json-ld"),
        Fact("Recipe.ingredient.3", "ねぎ", "json-ld"),
    )


def test_entities_in_markup_and_namespaces():
    raw = '<script type="APPLICATION/LD+JSON; charset=utf-8">' \
          '[{&quot;@type&quot;:&quot;schema:Article&quot;,&quot;schema:headline&quot;:&quot;A &amp; B&quot;}]</script>'
    assert page_facts(page(raw)) == (Fact("Article.headline", "A & B", "json-ld"),)


def test_values_that_were_long_are_not_shortened_or_squeezed_to_fit():
    facts = page_facts(page(ld({"@type": "Thing", "a": "한" * 300, "b": "한" * 301, "c": " " * 300 + "x"})
                            + '<meta name="citation_title" content="' + "x" * 301 + '">'
                            + '<div itemscope><span itemprop="name">' + "y" * 301 + '</span></div>'))
    assert facts == (Fact("Thing.a", "한" * 300, "json-ld"),)


def test_the_limit_does_not_give_site_furniture_priority_over_the_page():
    things = [{"@type": "WebSite", "name": "검색"}, {"@type": "SearchAction", "query": "q"},
              {"@type": "BreadcrumbList", "parts": list(range(500))},
              {"@type": "Product", "brand": "산"}]
    facts = page_facts(page(ld(things) + '<meta property="og:title" content="바다">'))
    assert len(facts) == 200
    assert [f.name for f in facts[:4]] == ["Product.brand", "og.title", "WebSite.name", "SearchAction.query"]


def test_hidden_metadata_is_still_metadata_but_hidden_microdata_is_not_read():
    body = '<div hidden>' + ld({"@type": "Article", "headline": "제목"}) + '''
        <meta property="og:title" content="제목">
        <meta name="citation_author" content="김 &amp; 함">
        <meta property="article:published_time" content="2026-02-03">
        <meta name="product:price:amount" content="900">
        <meta name="description" content="무관">
        <span itemscope itemtype="https://schema.org/Thing"><span itemprop="name">숨김</span></span>
    </div>'''
    assert page_facts(page(body)) == (
        Fact("Article.headline", "제목", "json-ld"), Fact("og.title", "제목", "meta"),
        Fact("citation.author", "김 & 함", "meta"), Fact("article.published_time", "2026-02-03", "meta"),
        Fact("product.price.amount", "900", "meta"))


def test_scoped_microdata_uses_the_shared_page_without_mutating_it():
    doc = page('''<main itemscope itemtype="https://schema.org/Product">
        <h1 itemprop="name">한국 <b>고전</b></h1>
        <a itemprop="url" href="/book">책</a>
        <img itemprop="image" src="book.png">
        <div itemprop="offers" itemscope itemtype="https://schema.org/Offer">
          <data itemprop="price" value="129000">129,000</data><meta itemprop="priceCurrency" content="KRW">
        </div><time itemprop="datePublished" datetime="2026-12-25">어제</time>
    </main>''')
    before = etree.tostring(doc.root)
    assert page_facts(doc) == (
        Fact("Product.name", "한국 고전", "microdata"), Fact("Product.url", "/book", "microdata"),
        Fact("Product.image", "book.png", "microdata"), Fact("Product.offers.price", "129000", "microdata"),
        Fact("Product.offers.priceCurrency", "KRW", "microdata"),
        Fact("Product.datePublished", "2026-12-25", "microdata"))
    assert etree.tostring(doc.root) == before


@pytest.mark.parametrize("attr", ["hidden", "inert", 'aria-hidden="true"', 'style="display: none"',
                                  'style="opacity:0"', 'style="visibility:hidden"', 'class="sr-only"',
                                  'class="paywall"', 'class="vanish"', 'data-private="true"'])
def test_hidden_ancestors_and_descendants_never_become_public(attr):
    doc = page(f'''<style>.vanish {{ display:none }}</style>
        <section itemscope itemtype="https://schema.org/Article">
         <div {attr}><span itemprop="name">secret</span></div>
         <span itemprop="headline">part <b {attr}>secret</b> 2</span>
         <input type="hidden" itemprop="price" value="secret">
         <template><span itemprop="url">secret</span></template>
         <span itemprop="author">공개</span>
        </section>''')
    assert page_facts(doc) == (Fact("Article.author", "공개", "microdata"),)


@pytest.mark.parametrize("style", ["width:0;height:0;overflow:clip", "position:absolute;left:-3000px"])
def test_clipped_microdata_without_a_stylesheet_never_becomes_a_fact(style):
    doc = page(f'''<section itemscope itemtype="https://schema.org/Article">
                     <div style="{style}"><span itemprop="name">숨긴 이름</span></div>
                     <span itemprop="author">공개</span>
                   </section>''')
    assert page_facts(doc) == (Fact("Article.author", "공개", "microdata"),)


def test_one_closed_side_alone_does_not_hide_a_page_fact():
    doc = page("""<section itemscope itemtype="https://schema.org/Article">
        <div style="width:0;overflow:clip"><span itemprop="name">기사 제목</span></div></section>""")
    assert page_facts(doc) == (Fact("Article.name", "기사 제목", "microdata"),)


def test_prose_fields_are_excluded_at_every_depth_from_every_source():
    article = {"@type": "Article", "articleBody": "secret", "review": {"reviewBody": "secret"},
               "transcript": [{"name": "secret"}], "text": {"@value": "secret"}, "name": "제목"}
    doc = page(ld(article) + '''<meta property="og:text" content="secret">
        <meta name="citation_article_body" content="secret">
        <div itemscope><span itemprop="review-body">secret</span></div>''')
    assert page_facts(doc) == (Fact("Article.name", "제목", "json-ld"),)


@pytest.mark.parametrize("notice", [
    ld({"hasPart": [{"isAccessibleForFree": False}]}),
    ld('{"isAccessibleForFree": "False",}'),
    ld('{"isAccessibleForFree": false, broken}'),
    ld({"hidden": [{"x": 1}] * 300 + [{"isAccessibleForFree": False}]}),
    '<meta itemprop="isAccessibleForFree" content="false">',
    '<div hidden><span itemprop="isAccessibleForFree">false</span></div>',
], ids=["hasPart", "string", "broken", "past-limit", "meta", "hidden"])
def test_a_late_restriction_applies_to_the_whole_page(notice):
    doc = page(ld({"@type": "NewsArticle", "headline": "한글", "author": {"name": "고운"},
                   "publisher": {"name": "신문", "description": "secret"}, "datePublished": "2026-12-12",
                   "description": "secret", "abstract": "secret", "sku": "secret"})
               + '<meta property="og:description" content="secret"><meta property="og:title" content="제목">'
               + '<div itemscope><b itemprop="price">secret</b></div>' + notice)
    assert [f.value for f in page_facts(doc)] == ["한글", "고운", "신문", "2026-12-12", "제목"]


@pytest.mark.parametrize("bad", ['{"a":NaN}', '{"x":1,"x":2}', '{"x":"\\ud800"}', "[[" * 2000,
                                 '{invalid}', '{"text":"' + "a" * 270_000 + '"}'],
                         ids=["nan", "duplicate", "surrogate", "deep", "broken", "oversize"])
def test_malformed_or_oversize_data_does_not_hide_other_scripts(bad):
    assert page_facts(page(ld(bad) + ld({"@type": "Article", "name": "공개"}))) == (
        Fact("Article.name", "공개", "json-ld"),)


def test_empty_or_binary_pages_have_no_facts():
    for raw in (b"", b"%PDF-1.7\n\x00"):
        assert page_facts(ParsedPage(raw, "https://example.org/")) == ()


async def test_plain_names_aliases_and_nested_fields_have_the_right_scope():
    facts = page_facts(page(ld({"@type": "Product", "name": "비누", "sku": "023", "brand": {"name": "숲"},
                               "offers": {"price": "1200", "priceCurrency": "KRW"},
                               "aggregateRating": {"ratingValue": "4.5"}, "author": {"name": "박"},
                               "image": "soap.jpg", "url": "/soap", "제작_국가": "한국"})))
    fields = schema(title="string", SKU="string", brand="string", price="number", currency="string", rating="number",
                    image="string", url="string", author="string", 제작국가="string", offers=schema(price="integer"))
    assert await told(fields, facts) == {
        "title": "비누", "SKU": "023", "brand": "숲", "price": 1200, "currency": "KRW", "rating": 4.5,
        "image": "soap.jpg", "url": "/soap", "author": "박", "제작국가": "한국", "offers": {"price": 1200}}


async def test_a_nested_model_behind_a_reference_is_answered_too():
    class Offer(BaseModel):
        price: float
        currency: str | None = None

    class Product(BaseModel):
        name: str
        offers: Offer

    facts = page_facts(page(ld({"@type": "Product", "name": "비누", "offers": {"price": "1,200원", "priceCurrency": "KRW"}})))
    assert await told(Product.model_json_schema(), facts) == {"name": "비누", "offers": {"price": 1200, "currency": "KRW"}}


async def test_a_conflict_is_not_settled_by_type_order_or_site_furniture():
    facts = page_facts(page(ld([{"@type": "WebSite", "name": "회사"},
                                {"@type": "Product", "offers": [{"price": 5}, {"price": "없음"}],
                                 "brand": {"name": "상표"}, "author": [{"name": "A"}, {"name": "B"}]}])))
    assert await told(schema(name="string", author="string", price="number", product="string"), facts) == {}


async def test_different_sources_can_agree_but_a_conflicting_title_stays_unknown():
    first = page_facts(page(ld({"@type": "Article", "headline": "제목"})
                            + '<meta property="og:title" content="제목"><meta name="citation_date" content="2025">'))
    fields = schema(title="string", **{"date-published": "integer"})
    assert await told(fields, first) == {"title": "제목", "date-published": 2025}
    assert "title" not in await told(fields, (*first, Fact("Book.name", "다른 제목", "json-ld")))


async def test_a_value_of_another_type_is_no_answer():
    facts = [Fact("Product." + name, value, "json-ld") for name, value in
             [("sku", "007"), ("price", "1.25"), ("available", "true"), ("stock", "yes"), ("fee", "1e999"),
              ("a/b~c", "영"), ("size", "L")]]
    fields = schema(sku="string", price="integer", available="boolean", stock="boolean", fee="number",
                    size={"type": "string", "enum": ["S", "M"]}, **{"a/b~c": {"type": ["string", "null"]}})
    assert await told(fields, facts) == {"sku": "007", "available": True, "a/b~c": "영"}


def test_unclosed_escaped_quotes_terminate_and_valid_literals_keep_internal_spaces():
    bad = '{"property":"' + r'\"' * 80_000
    doc = page(ld(bad) + ld({"@type": "Product", "name": "A  B", "sku": "001-2"}))
    assert page_facts(doc) == (Fact("Product.name", "A  B", "json-ld"), Fact("Product.sku", "001-2", "json-ld"))


async def test_metadata_price_currency_and_publication_date_can_answer_by_name():
    facts = page_facts(page("""<meta property="product:price:amount" content="19.95">
                              <meta property="product:price:currency" content="EUR">
                              <meta property="article:published_time" content="2026-12-25">"""))
    fields = schema(price="number", price_currency="string", published_at="string")
    assert await told(fields, facts) == {"price": 19.95, "price_currency": "EUR", "published_at": "2026-12-25"}


async def test_equal_prices_of_two_offers_still_do_not_identify_an_offer():
    facts = page_facts(page(ld({"@type": "Product", "offers": [{"price": 1}, {"price": 1}]})))
    assert not await told(schema(price="integer"), facts)


async def test_boolean_choices_are_not_numeric_and_facts_cannot_add_another_line():
    facts = page_facts(page(ld({"@type": "Product", "price": 1, "name": "A\n[S7] another line"})))
    assert facts[1].value == "A [S7] another line"
    assert not await told(schema(price={"type": ["number", "boolean"], "enum": [True]}), facts)
