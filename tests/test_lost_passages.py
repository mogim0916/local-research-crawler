"""Passages that a page shows and that the text selection once lost. The forms come from real pages; the words do not."""

import pytest

from local_crawler.extraction import extract_html_page

LONG = ("The council measured the noise beside the canal for two summers and found that the new surface keeps the road "
        "quieter than the old one, above all at night and after rain.")
ANSWER = "You can change it on the settings page after you confirm the address that you signed up with."
QUESTIONS = ("How do I reset my password?", "Can I use one licence on two computers?", "What happens when my trial ends?")


def text(body: str, url: str = "https://example.org/about/noise", title: str = "Noise") -> str:
    page = f"<html><head><title>{title}</title></head><body>{body}</body></html>"
    return extract_html_page(page.encode(), url, content_type="text/html; charset=utf-8")["markdown"]


def paragraphs(word: str, count: int) -> str:
    return "".join(f"<p>{word} part {number}. {LONG}</p>" for number in range(1, count + 1))


def test_the_number_of_a_record_does_not_make_a_box_a_menu():
    # A content manager of Korean universities names every box after its record: menu4849_obj541.
    notices = "".join(f"<li><a href='/bbs/{n}'><strong>Notice {n} about the lectures of the winter term</strong></a></li>" for n in (1, 2))
    markdown = text("<article><span>We train people who lead the practice of finance in a world of many markets.</span>"
                    f"<div id='menu4849_obj541'><ul>{notices}</ul></div></article>", "https://finance.example.ac.kr/finance/index.do", "Finance")
    assert "Notice 1 about" in markdown and "Notice 2 about" in markdown


def test_the_page_speaks_when_only_a_side_box_is_chosen():
    side = ("<aside><div>We make strings and rackets for badminton and tennis at a good price, with the newest technology "
            "and a service that you can trust.</div></aside>")
    markdown = text(f"<div><div><p>Welcome to our little shop</p>{side}</div>{side}</div>", "https://example.org/", "Example")
    assert "Welcome to our little shop" in markdown


def test_cards_beside_paragraphs_of_the_page_are_not_the_page():
    cards = "".join(f"<article><h3>News {n}</h3><p>Day {n}. {LONG}</p></article>" for n in range(1, 7))
    markdown = text(f"<main><section><h2>Welcome</h2>{paragraphs('Welcome', 3)}</section><section class='actus'>{cards}</section></main>",
                    "https://example.org/", "Town of Example")
    assert "Welcome part 3." in markdown and "Day 5." in markdown


def test_small_cards_on_a_short_page_give_the_whole_page():
    cards = "".join(f"<article><h3>{name}</h3><p>Returns {name.lower()} data.</p></article>" for name in ("Create", "Read", "Remove"))
    markdown = text(f"<main><h1>Codes API</h1><p>Version 2 of the service that makes and reads codes.</p>{cards}</main>",
                    "https://example.org/docs/api", "Codes API")
    assert "Version 2 of the service" in markdown and all(name in markdown for name in ("Create", "Read", "Remove"))


def test_a_discussion_is_what_the_page_says_and_comments_below_a_story_are_not():
    comments = "".join(f"<div class='comment'><p>Reader {n} answers. {LONG}</p></div>" for n in range(1, 9))
    discussion = text(f"<main><h1>Snippet</h1><p>A short note on noise.</p><div class='comments'>{comments}</div></main>")
    assert all(f"Reader {n} answers." in discussion for n in range(1, 9))
    story = text(f"<main><article><h1>Noise</h1>{paragraphs('Story', 14)}</article><div class='comments'>{comments[:900]}</div></main>")
    assert "Story part 14." in story and "Reader 1 answers." not in story


def test_a_story_goes_on_in_a_second_article_and_ends_before_the_next_headline():
    parts = (f"<section><article><h1>Noise</h1>{paragraphs('First', 6)}</article></section><section class='map'><p>Map</p></section>"
             f"<section><article>{paragraphs('Second', 7)}</article></section>")
    markdown = text(f"<div>{parts}</div>")
    assert "First part 6." in markdown and "Second part 7." in markdown
    other = f"<section><article><h2>Another story</h2>{paragraphs('Other', 5)}</article></section>"
    assert "Other part 2." not in text(f"<div><section><article><h1>Noise</h1>{paragraphs('First', 14)}</article></section>{other}</div>")
    reply = f"<div id='comments'><article class='comment-body'>{paragraphs('Reply', 5)}</article></div>"
    assert "Reply part 2." not in text(f"<div><section><article><h1>Noise</h1>{paragraphs('First', 14)}</article></section>{reply}</div>")


FORMS = {
    "heading-with-button": '<h3><button type="button" aria-expanded="false" aria-controls="p{n}">{q}</button></h3><div id="p{n}" hidden><p>{a}</p></div>',
    "button-with-panel": '<div><button type="button" aria-expanded="false" aria-controls="p{n}"><span>{q}</span><svg></svg></button>'
                         '<div id="p{n}" hidden><p>{a}</p></div></div>',
    "named-accordion": '<div><button type="button" class="accordion">{q}</button><div class="panel"><p>{a}</p></div></div>',
    "div-as-button": '<div><div role="button" aria-expanded="false" aria-controls="p{n}">{q}</div><div id="p{n}" hidden><p>{a}</p></div></div>',
    "details": "<details><summary>{q}</summary><p>{a}</p></details>",
}


@pytest.mark.parametrize("form", FORMS.values(), ids=FORMS)
def test_a_question_written_as_a_button_stays_above_its_answer(form):
    items = "".join(form.format(n=n, q=q, a=f"{ANSWER} ({n})") for n, q in enumerate(QUESTIONS))
    markdown = text("<main><h1>Questions</h1><p>Answers to what people ask us most often about accounts and licences.</p>"
                    f"{items}<button>Send</button><button aria-expanded='false'>Menu</button></main>", "https://example.org/help/faq", "Questions")
    places = [markdown.find(piece) for n, q in enumerate(QUESTIONS) for piece in (q, f"({n})")]
    assert -1 not in places and places == sorted(places)
    assert "Send" not in markdown and "Menu" not in markdown


def test_a_card_that_is_one_button_keeps_its_words_and_plain_controls_do_not():
    card = f"<button type='button' class='plan'><h3>Plan {{n}}</h3><p>{LONG}</p></button>"
    markdown = text(f"<main><h1>Plans</h1><p>{LONG}</p>{''.join(card.format(n=n) for n in (1, 2))}"
                    "<button>Read more</button><button>Add to cart</button></main>", "https://example.org/plans", "Plans")
    assert "Plan 1" in markdown and "Plan 2" in markdown
    assert "Read more" not in markdown and "Add to cart" not in markdown
