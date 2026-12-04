import re

import pytest

from local_crawler.extraction import ExtractionError, extract_html_page


MIT = "https://ocw.mit.edu/courses/sample-course/pages/unit-1/"
ARTICLE = (
    "연구 자료를 읽을 때에는 자료의 출처와 작성자를 함께 확인합니다. "
    "자료의 발표 날짜가 명시되지 않았다면 다른 날짜를 추측해서 넣지 않습니다. "
    "수학 수식과 그림이 포함된 자료는 원문을 함께 보면서 의미가 유지되는지 살펴봅니다. "
) * 4


def document(body, head="", title="연구 기록"):
    return (f'<html><head><meta charset="utf-8"><title>{title}</title>{head}</head>'
            f"<body>{body}</body></html>").encode()


def test_generic_article_retains_main_wrappers_and_korean_authors():
    raw = document(f"<main><h1>연구 기록</h1><p>{ARTICLE}</p></main>",
                   '<meta name="author" content="재희">')
    result = extract_html_page(raw, "https://example.com/article")
    assert "연구 자료를 읽을 때에는" in result["markdown"]
    assert result["authors"] == ["재희"]
    assert result["engine"] == "trafilatura"


def test_citation_authors_are_preferred_and_unique_without_loss():
    head = ('<meta name="author" content="Site Editor">'
            '<meta name="citation_author" content="Vaswani, Ashish">'
            '<meta name="citation_author" content="Shazeer, Noam">'
            '<meta name="citation_author" content="Vaswani, Ashish">'
            '<meta name="citation_title" content="Paper title">')
    result = extract_html_page(document(f"<article><p>{ARTICLE}</p></article>", head),
                               "https://arxiv.org/abs/example")
    assert result["authors"] == ["Vaswani, Ashish", "Shazeer, Noam"]
    assert result["title"] == "Paper title"


AUTHORITY_NAVBOX = ('<div role="navigation" class="navbox authority-control">'
                    '<div class="navbox-title">Authority control databases</div>'
                    '<ul><li>National</li><li>GND</li></ul></div>')


def test_authority_control_navbox_is_not_a_byline():
    # Observed on Wikipedia: trafilatura matched "author" inside "authority-control".
    raw = document(f"<main><h1>Web crawler</h1><p>{ARTICLE}</p>{AUTHORITY_NAVBOX}</main>")
    assert extract_html_page(raw, "https://en.wikipedia.org/wiki/Web_crawler")["authors"] == []


def test_visible_byline_survives_authority_marker_recheck():
    body = (f'<article><h1>Web crawler</h1><p class="author">Jane Researcher</p><p>{ARTICLE}</p>'
            f"{AUTHORITY_NAVBOX}</article>")
    result = extract_html_page(document(body), "https://example.com/article")
    assert result["authors"] == ["Jane Researcher"]
    json_ld = ('<script type="application/ld+json">{"@context": "https://schema.org", "@type": "Article", '
               '"author": {"@type": "Person", "name": "Ada Example"}}</script>')
    raw = document(f"<main><p>{ARTICLE}</p>{AUTHORITY_NAVBOX}</main>", json_ld)
    assert extract_html_page(raw, "https://example.com/ld")["authors"] == ["Ada Example"]


def test_footer_url_and_modified_dates_are_never_publication_dates():
    head = '<meta property="article:modified_time" content="2026-11-30">'
    raw = document(f"<article><p>{ARTICLE}</p></article><footer>Copyright 2026-11-30</footer>", head)
    result = extract_html_page(raw, "https://example.com/2019/04/05/article")
    assert result["published_at"] is None
    assert result["date_provenance"] is None


@pytest.mark.parametrize("head,expected,source", [
    ('<meta property="article:published_time" content="2026-11-30T10:00:00+09:00">',
     "2026-11-30T10:00:00+09:00", "meta:article:published_time"),
    ('<script type="application/ld+json">{"@type":"ScholarlyArticle","datePublished":"2020-04-01"}</script>',
     "2020-04-01", "json-ld:datePublished"),
    ('<meta name="citation_publication_date" content="2018/03/04">',
     "2018-03-04", "meta:citation_publication_date"),
    ('<meta name="DC.date" content="2024-02-29">', "2024-02-29", "meta:dc.date"),
])
def test_explicit_publication_dates_have_provenance(head, expected, source):
    result = extract_html_page(document(f"<article><p>{ARTICLE}</p></article>", head),
                               "https://example.com/article")
    assert result["published_at"] == expected
    assert result["date_provenance"]["source"] == source


def test_invalid_explicit_date_stays_unknown():
    raw = document(f"<article><p>{ARTICLE}</p></article>", '<meta name="DC.date" content="2024-99-40">')
    assert extract_html_page(raw, "https://example.com/")["published_at"] is None


def test_mit_adapter_preserves_all_lesson_links_and_table_rows():
    lessons = "".join(f'<li><a href="../lesson-{i}/">Session {i}: Practice</a></li>' for i in range(1, 23))
    table = '<table><tr><th>Unit</th><th>Material</th></tr><tr><td>Chain rule</td><td><a href="/chain.pdf">PDF</a></td></tr></table>'
    raw = document(f'<nav><a href="/irrelevant">Site menu</a></nav><main id="course-content-section">'
                   f"<h2>Differentiation</h2><p>Course introduction.</p><ul>{lessons}</ul>{table}</main>")
    result = extract_html_page(raw, MIT)
    assert result["engine"] == "markdownify:mit-ocw-section"
    for i in range(1, 23):
        assert f"Session {i}: Practice" in result["markdown"]
    assert "Chain rule" in result["markdown"]
    assert "|" in result["markdown"]
    assert "Site menu" not in result["markdown"]
    assert result["resource_count"] == 23
    assert any(r["type"] == "pdf" and "Chain rule" in r["label"] for r in result["resources"])


def test_mit_home_uses_expanded_description_once_and_course_metadata():
    raw = document('''<div id="course-main-content"><div id="course-description">
      <h4>Course Description</h4><div id="collapsed-description">Repeated description…</div>
      <div id="expanded-description" class="d-none"><p>Repeated description with full details.</p>
      <ul><li>Worked examples</li><li>Exams with solutions</li></ul><button>Show less</button></div></div>
      <div data-search-variant="ocw"><h2>Course Info</h2><h3>Instructor</h3>Sample Teacher</div>
      <div data-search-variant="learn"><h2>Course Info</h2>Duplicate Teacher</div></div>''')
    result = extract_html_page(raw, "https://ocw.mit.edu/courses/sample-course/")
    assert result["markdown"].count("Repeated description") == 1
    assert "Worked examples" in result["markdown"]
    assert "Sample Teacher" in result["markdown"]
    assert "Duplicate Teacher" not in result["markdown"]
    assert "Show less" not in result["markdown"]


def test_site_adapter_is_not_selected_by_lookalike_domain():
    raw = document(f'<main id="course-content-section"><p>{ARTICLE}</p></main>')
    result = extract_html_page(raw, "https://ocw.mit.edu.example.com/courses/sample/")
    assert result["engine"] == "trafilatura"


def test_stanford_see_preserves_downloads_and_lecture_transcripts():
    raw = document('''<h1 class="page-title">Machine Learning</h1><nav>Site navigation</nav>
      <div id="course-details"><h2>Handouts</h2><table><tr><td>Regression notes</td>
      <td><a href="/materials/regression.pdf">PDF</a></td><td><a href="/materials/all.zip">ZIP</a></td></tr></table></div>
      <div id="course-sessions"><h2>Lecture 1</h2><a href="#">Show All</a>
      <a href="https://www.youtube.com/watch?v=demo">Watch video</a>
      <a href="/materials/lecture-1-transcript.html">Transcript</a></div>''')
    result = extract_html_page(raw, "https://see.stanford.edu/Course/CS229")
    assert "Regression notes" in result["markdown"]
    assert "Lecture 1" in result["markdown"]
    assert "Show All" not in result["markdown"]
    assert {r["type"] for r in result["resources"]} == {"pdf", "zip", "video", "transcript"}


def test_commented_stanford_schedule_is_not_live_content():
    raw = document('''<div class="jumbotron"><h1>CS229</h1><p>Current course</p></div>
      <section id="info"><h2>Course Information</h2><p>Current notices</p>
      <!-- <table><tr><td>CancelledSecretSchedule</td></tr></table> -->
      <a href="syllabus.html">Syllabus</a></section>''')
    result = extract_html_page(raw, "https://cs229.stanford.edu/")
    assert "Current notices" in result["markdown"]
    assert "CancelledSecretSchedule" not in result["markdown"]


def test_mathjax_inline_tex_mathml_and_code_are_preserved_with_quality_warnings():
    body = (f'<main id="course-content-section"><p>{ARTICLE}</p>'
            '<p>Inline \\(x_1 + x_2\\) remains exact.</p>'
            '<script type="math/tex; mode=display">\\frac{a}{b}</script>'
            '<math><mfrac><mi>x</mi><mi>y</mi></mfrac></math>'
            '<pre><code>def f(x):\n    if x:\n        return x + 1\n</code></pre></main>')
    result = extract_html_page(document(body), MIT)
    assert r"\(x_1 + x_2\)" in result["markdown"]
    assert r"\frac{a}{b}" in result["markdown"]
    assert "<mfrac>" in result["markdown"]
    assert "MathML 원문" in result["markdown"]
    assert "    if x:\n        return x + 1" in result["markdown"]
    assert "LOCALCRAWLERPROTECTED" not in result["markdown"]
    assert result["quality"]["math_count"] == 3
    assert result["quality"]["status"] == "needs_review"
    assert result["quality"]["source_reviewed"] is False
    assert any("자동 검증하지" in warning for warning in result["warnings"])


def test_katex_uses_tex_annotation_instead_of_duplicate_rendered_glyphs():
    raw = document(f'<article><p>{ARTICLE}</p><span class="katex"><span class="katex-mathml">'
                   '<math><semantics><mi>x</mi><annotation encoding="application/x-tex">x^2</annotation>'
                   '</semantics></math></span><span class="katex-html">duplicateRenderedGlyphs</span></span></article>')
    result = extract_html_page(raw, "https://example.com/math")
    assert r"\(x^2\)" in result["markdown"]
    assert "duplicateRenderedGlyphs" not in result["markdown"]


def test_tex_data_attribute_is_preserved_exactly():
    raw = document(f'<article><p>{ARTICLE}</p><span data-tex="a_1 + \\frac{{b}}{{c}}">rendered glyphs</span></article>')
    result = extract_html_page(raw, "https://example.com/math")
    assert r"\(a_1 + \frac{b}{c}\)" in result["markdown"]
    assert result["quality"]["math_count"] == 1


def test_figures_have_absolute_source_alt_caption_without_social_icons():
    raw = document(f'<main><p>{ARTICLE}</p><figure><img src="/figure.png" alt="A curve and tangent">'
                   '<figcaption>Derivative at one point.</figcaption></figure>'
                   '<img src="/icons/social/reddit.png" alt="Reddit"></main>')
    result = extract_html_page(raw, "https://example.com/lesson")
    assert result["images"] == [{"src": "https://example.com/figure.png", "alt": "A curve and tangent",
                                 "caption": "Derivative at one point."}]
    assert result["quality"]["status"] == "needs_review"
    assert any("내려받거나" in warning for warning in result["warnings"])


def test_resource_inventory_deduplicates_and_reports_truncation():
    anchors = "".join(f'<a href="/file-{i}.pdf">Notes {i}</a>' for i in range(205))
    raw = document(f'<main id="course-content-section">{anchors}<a href="/file-0.pdf">Duplicate</a></main>')
    result = extract_html_page(raw, MIT)
    assert result["resource_count"] == 205
    assert len(result["resources"]) == 200
    assert result["resources_truncated"] is True


@pytest.mark.parametrize("body,title", [
    ('<form id="challenge-form">Checking</form><script src="/cdn-cgi/challenge-platform/test.js"></script>',
     "Just a moment..."),
    ('<form><input type="password"><button>Sign in</button></form>', "Login"),
    ("<main>Access denied</main>", "Access denied"),
])
def test_recognized_challenge_and_login_pages_raise(body, title):
    with pytest.raises(ExtractionError):
        extract_html_page(document(body, title=title), "https://example.com/article")


def test_article_merely_discussing_login_or_cloudflare_is_not_blocked():
    raw = document(f"<article><p>{ARTICLE}</p><p>Cloudflare login techniques are discussed here.</p></article>",
                   title="Login and Cloudflare research")
    assert extract_html_page(raw, "https://example.com/article")["markdown"]


def test_unsafe_resource_urls_and_images_are_not_exposed():
    raw = document(f'<main id="course-content-section"><p>{ARTICLE}</p>'
                   '<a href="javascript:alert(1)">Bad PDF</a><a href="file:///secret.pdf">File</a>'
                   '<figure><img src="data:image/png;base64,AAAA" alt="Unsafe"></figure></main>')
    result = extract_html_page(raw, MIT)
    assert result["resources"] == []
    assert result["images"] == []
    assert "javascript:" not in result["markdown"]
    assert "data:image" not in result["markdown"]


def test_yale_transcript_siblings_poetry_repetitions_title_and_sidebar_resources():
    # Structure from oyc.yale.edu lecture pages: transcript and resource sidebar
    # are siblings of the introductory article, not its descendants.
    raw = document('''<main><div class="layout-content"><article>
      <h2 class="session-full__title">Lecture 1 - Introduction</h2><p>Overview only.</p></article>
      <div style="display:none"><div id="inline_content"><h3>Transcript</h3>
      <p><b>Student:</b> Again.</p><p><b>Instructor:</b> Please repeat.</p><p><b>Student:</b> Again.</p>
      <blockquote>Line one<br>Line two<br>Line three<br>Line four</blockquote>
      <blockquote>Line one<br>Line two<br>Line three<br>Line four</blockquote></div></div></div>
      <aside id="block-yale-oyc-views-block-session-resource-files-block-1">
      <a href="/slides.pdf">Lecture slides</a></aside></main>''', title="Course home")
    result = extract_html_page(raw, "https://oyc.yale.edu/philosophy/phil-181/lecture-1")
    assert result["title"] == "Lecture 1 - Introduction"
    assert result["markdown"].count("Again.") == 2
    assert result["markdown"].count("Line one") == 2
    assert "Line one  \n> Line two" in result["markdown"]
    assert any(r["url"] == "https://oyc.yale.edu/slides.pdf" for r in result["resources"])
    assert result["authors"] == []  # Speaker or quotation attribution is not a page byline.


def test_yale_home_retains_syllabus_and_sessions_tabs():
    raw = document('''<div class="layout-content"><article><h1>Course</h1></article>
      <div id="quicktabs-tabpage-course_quicktabs-0">Course overview</div>
      <div id="quicktabs-tabpage-course_quicktabs-1">Full syllabus and assignments</div>
      <div id="quicktabs-tabpage-course_quicktabs-2"><a href="/lecture-1">Lecture list</a></div></div>''')
    result = extract_html_page(raw, "https://oyc.yale.edu/philosophy/phil-176")
    assert "Full syllabus and assignments" in result["markdown"]
    assert "Lecture list" in result["markdown"]


def test_stanford_legacy_transcript_keeps_cp1252_punctuation_and_repeated_turns():
    # SEE /materials/.../transcripts/*.html omit charset; A0/97/92 are observed bytes.
    raw = ("<html>Lecture01<p><b>Instructor:</b> 15\xa0years — teacher’s notes.</p>"
           "<p><b>Student:</b> iCME.</p><p><b>Instructor:</b> Say again?</p>"
           "<p><b>Student:</b> iCME.</p></html>").encode("cp1252")
    result = extract_html_page(raw, "https://see.stanford.edu/materials/aimlcs229/transcripts/Lecture01.html")
    assert "15\xa0years" in result["markdown"]
    assert "—" in result["markdown"] and "teacher’s" in result["markdown"]
    assert "Ā" not in result["markdown"] and "Ś" not in result["markdown"]
    assert result["markdown"].count("iCME.") == 2
    assert result["encoding"]["name"] == "windows-1252"


def test_exponents_and_subscripts_keep_semantic_grouping():
    raw = document(f'<article><p>{ARTICLE}</p><p>A<sup>-1</sup>, e<sup>At</sup>, u<sub>k+1</sub>.</p></article>')
    result = extract_html_page(raw, "https://example.com/matrix")
    assert "A<sup>-1</sup>" in result["markdown"]
    assert "e<sup>At</sup>" in result["markdown"]
    assert "u<sub>k+1</sub>" in result["markdown"]
    assert result["quality"]["math_count"] == 3
    assert result["quality"]["status"] == "needs_review"


def test_merged_table_preserves_rowspan_html_and_nested_exponent_without_sentinels():
    raw = document('''<main id="course-content-section"><table>
      <tr><th rowspan="2">Experiment</th><td>A<sup>-1</sup></td></tr>
      <tr><td>Second result</td></tr></table></main>''')
    result = extract_html_page(raw, MIT)
    assert 'rowspan="2"' in result["markdown"]
    assert "A<sup>-1</sup>" in result["markdown"]
    assert "Second result" in result["markdown"]
    assert "```html" in result["markdown"]
    assert "LOCALCRAWLERPROTECTED" not in result["markdown"]
    assert result["quality"]["complex_tables"] == 1


def test_mit_correctness_icons_are_source_answer_information_not_user_results():
    raw = document('''<main id="course-content-section"><form><p>Choose a value.</p>
      <label><input type="radio">4 <span class="correctness-icon-correct">check</span></label>
      <label><input type="radio">2 <span class="correctness-icon-wrong">close</span></label>
      </form></main>''')
    result = extract_html_page(raw, MIT)
    assert "원문 정답 표시: 정답" in result["markdown"]
    assert "원문 정답 표시: 오답" in result["markdown"]
    assert "check" not in result["markdown"] and "close" not in result["markdown"]
    assert [item["correct"] for item in result["answer_markers"]] == [True, False]
    assert all(item["is_user_answer"] is False for item in result["answer_markers"])


def test_mit_resource_page_selects_document_and_download_instead_of_course_drawer():
    raw = document('''<div id="course-main-content"><div class="course-info">Duplicated drawer noise</div>
      <div id="course-title"><h2>Worked example PDF</h2></div>
      <div class="resource-page-container"><p>Document description.</p>
      <a class="download-file" href="/courses/sample/notes.pdf">Download File</a></div></div>''')
    result = extract_html_page(raw, "https://ocw.mit.edu/courses/sample/resources/notes/")
    assert "Worked example PDF" in result["markdown"]
    assert "Document description" in result["markdown"]
    assert "Duplicated drawer noise" not in result["markdown"]
    assert result["resources"][0]["type"] == "pdf"


def test_selected_stanford_video_keeps_lecture_title_bookmarks_duration_and_embed_url():
    raw = document('''<h1 class="page-title">CS229</h1><div class="video-player">
      <h2>Lecture 7 - Selected topic</h2><iframe src="https://www.youtube.com/embed/selected"></iframe>
      <p>00:05:10 Topic bookmark</p><dl><dt>Duration</dt><dd>1 hr 9 min</dd></dl></div>
      <div id="course-details">General course information</div>''')
    result = extract_html_page(raw, "https://see.stanford.edu/Course/CS229/47")
    assert result["title"] == "Lecture 7 - Selected topic"
    assert "00:05:10" in result["markdown"] and "1 hr 9 min" in result["markdown"]
    media = next(item for item in result["resources"] if "youtube" in item["url"])
    assert media["downloaded"] is False
    assert "영상 미다운로드" in result["markdown"]


def test_cmu_content_keeps_grid_siblings_and_unexplained_diagram_reference():
    raw = document('''<div id="content"><div class="breadcrumbs">Unneeded crumbs</div>
      <div class="content"><h1>Teaching principles</h1><p>Introduction</p></div>
      <div class="grid"><h2>Second section</h2><ul><li>Learning task</li></ul>
      <img src="/teaching/diagram.gif" alt=""></div>
      <div id="footer-grid">Footer noise</div></div>''')
    result = extract_html_page(raw, "https://www.cmu.edu/teaching/designteach/")
    assert "Second section" in result["markdown"] and "Learning task" in result["markdown"]
    assert "Footer noise" not in result["markdown"] and "Unneeded crumbs" not in result["markdown"]
    assert result["images"] == [{"src": "https://www.cmu.edu/teaching/diagram.gif", "alt": "", "caption": ""}]
    assert any("의미는 확인하지" in warning for warning in result["warnings"])


def test_saml_stale_login_request_is_blocked_without_password_input():
    # Based on login.cmu.edu/idp/profile/SAML2/Redirect/SSO response to protected PDF.
    raw = document("<div>You used the back button. Please reload the page and log in again.</div>",
                   title="Web Login Service - Stale Request")
    with pytest.raises(ExtractionError, match="SAML"):
        extract_html_page(raw, "https://login.cmu.edu/idp/profile/SAML2/Redirect/SSO?execution=e1s1")
    normal = document(f"<article><p>{ARTICLE}</p></article>", title="Web Login Service research")
    assert extract_html_page(normal, "https://example.com/article")["markdown"]


def test_citation_date_does_not_confuse_online_revision_date_with_publication():
    head = ('<meta name="citation_date" content="2017/06/12">'
            '<meta name="citation_online_date" content="2023/08/02">')
    result = extract_html_page(document(f"<article><p>{ARTICLE}</p></article>", head),
                               "https://arxiv.org/abs/1706.03762")
    assert result["published_at"] == "2017-06-12"
    assert result["date_provenance"]["source"] == "meta:citation_date"


def test_yale_nested_download_table_does_not_flatten_transcript_verse_or_assignments():
    # Real Yale source shape: hidden transcript inside a media-download table td;
    # assignments may live outside the main layout-content region.
    raw = document('''<main><div class="layout-content"><article><h2 class="session-full__title">Lecture 2</h2>
      <p>Overview</p></article><table><tr><th>Audio</th><th>Transcript</th></tr><tr><td>Download</td><td>
      <div class="element-hidden"><div id="inline_content"><h3>Chapter One</h3>
      <p>First paragraph.</p><blockquote>First line<br>Second line<br>Third line</blockquote>
      <p>Final paragraph.</p></div></div></td></tr></table></div>
      <aside><div class="field--name-field-session-assignment"><h3>Assignment</h3>
      <p>Read the first essay.</p><p>Read the second essay.</p></div></aside></main>''')
    result = extract_html_page(raw, "https://oyc.yale.edu/english/engl-310/lecture-2")
    assert "### Chapter One" in result["markdown"]
    assert "> First line  \n> Second line  \n> Third line" in result["markdown"]
    assert "First paragraph.\n\n" in result["markdown"]
    assert "Read the first essay." in result["markdown"]
    assert "Read the second essay." in result["markdown"]
    assert result["markdown"].count("First paragraph.") == 1


def test_superscript_footnotes_preserve_absolute_fragment_link():
    raw = document(f'<article><p>{ARTICLE}</p><p>Claim<sup>[<a href="notes.html#note-10">10</a>]</sup>.</p></article>')
    result = extract_html_page(raw, "https://plato.stanford.edu/entries/agency/")
    assert 'href="https://plato.stanford.edu/entries/agency/notes.html#note-10"' in result["markdown"]
    assert "<sup>" in result["markdown"] and ">10</a>" in result["markdown"]


def test_vendor_neutral_short_browser_challenge_is_rejected_without_cf_markers():
    raw = document("<main>Checking your browser. Please verify you are human.</main>", title="Just a moment...")
    with pytest.raises(ExtractionError, match="verification"):
        extract_html_page(raw, "https://example.com/blocked")
    normal = document(f"<article><p>{ARTICLE}</p><p>This article discusses checking your browser.</p></article>",
                      title="Just a moment")
    assert extract_html_page(normal, "https://example.com/article")["markdown"]


def test_complex_table_urls_are_absolute_and_active_markup_removed_before_preservation():
    raw = document('''<main id="course-content-section"><table><tr><td colspan="2" onclick="alert(1)">
      <a href="../notes.pdf#page=3">Notes</a><img src="../diagram.png" alt="Diagram" onload="alert(2)">
      <script>alert(3)</script><script type="math/tex">x^2</script>
      <iframe src="https://example.com/untrusted"></iframe></td></tr></table></main>''')
    result = extract_html_page(raw, MIT)
    assert 'href="https://ocw.mit.edu/courses/sample-course/pages/notes.pdf#page=3"' in result["markdown"]
    assert 'src="https://ocw.mit.edu/courses/sample-course/pages/diagram.png"' in result["markdown"]
    assert "x^2" in result["markdown"]
    for active in ("<script", "<iframe", "alert(", "onclick", "onload"):
        assert active not in result["markdown"]


def test_mit_empty_alt_pedagogical_image_is_counted_without_inventing_description():
    raw = document('''<main id="course-content-section"><p>Exam diagram follows.</p>
      <img src="../diagram.gif" alt="" width="30">
      <img src="/static_shared/resources-download.svg" alt=""></main>''')
    result = extract_html_page(raw, MIT)
    assert result["image_count"] == 1
    assert result["images"][0]["alt"] == ""
    assert result["quality"]["figure_count"] == 1
    assert result["quality"]["status"] == "needs_review"
    assert any("의미는 확인하지" in warning for warning in result["warnings"])


def test_caption_track_urls_are_resources_without_fetching_media():
    raw = document('''<main id="course-content-section"><video src="/lecture.mp4">
      <track kind="captions" src="/lecture-en.vtt" label="English captions"></video></main>''')
    result = extract_html_page(raw, MIT)
    captions = next(item for item in result["resources"] if item["type"] == "transcript")
    assert captions["url"] == "https://ocw.mit.edu/lecture-en.vtt"
    assert captions["downloaded"] is False


@pytest.mark.parametrize("tag", ["em", "i", "strong", "b", "del"])
def test_explicit_verse_breaks_survive_inside_adjacent_inline_emphasis(tag):
    # ENGL310 lectures14/15 source shape: each emphasized line ends with <br>
    # inside the inline element. Preserve only those breaks, not every span boundary.
    verse = (f"<blockquote><{tag}>First verse line<br> </{tag}>"
             f" <{tag}>Second verse line<br></{tag}>"
             f" <{tag}>Third verse line</{tag}> <{tag}>same source line</{tag}></blockquote>")
    raw = document(f'<div class="layout-content"><div id="inline_content">{verse}</div></div>')
    result = extract_html_page(raw, "https://oyc.yale.edu/english/engl-310/lecture-14")
    quote_lines = [line for line in result["markdown"].splitlines() if line.startswith(">")]
    assert len(quote_lines) == 3
    assert "First verse line" in quote_lines[0]
    assert "Second verse line" in quote_lines[1]
    assert "Third verse line" in quote_lines[2] and "same source line" in quote_lines[2]


def test_consecutive_breaks_and_nested_emphasis_are_not_collapsed_or_invented():
    raw = document('''<div class="layout-content"><div id="inline_content"><blockquote>
      <em>Opening <strong>nested phrase<br>next phrase</strong><br><br>Final line</em>
      </blockquote></div></div>''')
    result = extract_html_page(raw, "https://oyc.yale.edu/english/engl-310/lecture-15")
    quote_lines = [line for line in result["markdown"].splitlines() if line.startswith(">")]
    assert len(quote_lines) == 4
    assert "Opening" in quote_lines[0] and "nested phrase" in quote_lines[0]
    assert "next phrase" in quote_lines[1]
    assert not quote_lines[2].strip("> ")
    assert "Final line" in quote_lines[3]


def test_yale_reading_assignment_keeps_its_observed_parent_heading():
    raw = document('''<div class="layout-content"><p>Course overview.</p></div>
      <div id="block-yale-oyc-contentfield"><h2>Assignment</h2>
      <div class="field--name-field-session-assignment"><p>Read chapters one and two.</p></div></div>''')
    result = extract_html_page(raw, "https://oyc.yale.edu/philosophy/phil-181/lecture-1")
    assert "## Assignment\n\nRead chapters one and two." in result["markdown"]


@pytest.mark.parametrize("source,expected", [
    ("a<strong> </strong>provocateur", "a provocateur"),
    ("of<em> </em>Hegel", "of Hegel"),
    ("calls<strong> </strong><em>Herrschaft</em>", "calls *Herrschaft*"),
    ("<em>types&nbsp;</em>of", "*types*\xa0of"),
    ("<em>Second Treatise&nbsp;</em>may", "*Second Treatise*\xa0may"),
])
def test_inline_formatting_preserves_source_boundary_spaces(source, expected):
    raw = document(f'<div class="layout-content"><div id="inline_content"><p>{source}</p></div></div>')
    result = extract_html_page(raw, "https://oyc.yale.edu/sociology/socy-151/lecture-5")
    assert expected in result["markdown"]


def test_openstax_source_figures_and_original_asset_survive_zoom_button_wrapper():
    raw = document('''<nav>Book navigation excluded</nav><main><div id="main-content">
      <div data-book-content="true" data-type="page" class="chapter-content-module" id="page-section">
      <h2>1.2 A sample lesson</h2><p>Primary lesson prose.</p>
      <figure><button class="image-button-wrapper" aria-label="Click to enlarge image">
      <img src="/cdn/figure.webp" data-original-src="/archive/figure.png" alt="Two labeled experimental groups">
      </button><figcaption>Figure 1.2 A source-provided comparison. Credit: source author.</figcaption></figure>
      <button>Open image controls</button></div></div></main><footer>Book footer excluded</footer>''')
    result = extract_html_page(raw, "https://openstax.org/books/sample/pages/1-2-lesson")
    assert result["engine"] == "markdownify:openstax-textbook"
    assert result["image_count"] == 1
    assert result["images"][0] == {
        "src": "https://openstax.org/cdn/figure.webp", "original_src": "https://openstax.org/archive/figure.png",
        "alt": "Two labeled experimental groups",
        "caption": "Figure 1.2 A source-provided comparison. Credit: source author.",
    }
    assert "Figure 1.2 A source-provided comparison." in result["markdown"]
    assert "![Two labeled experimental groups](https://openstax.org/cdn/figure.webp)" in result["markdown"]
    assert all(text not in result["markdown"] for text in ("Click to enlarge", "Open image controls", "Book navigation excluded", "Book footer excluded"))
    assert result["quality"]["figure_count"] == 1 and result["warnings"]
    assert result["source_unit"]["type"] == "textbook_section"
    assert result["source_unit"]["chapter_assembly_performed"] is False


def test_openstax_introduction_retains_outline_list_and_nested_podcast_instruction():
    entries = "".join(f'<li><a href="1-{number}-lesson">1.{number} Lesson {number}</a></li>' for number in range(1, 5))
    raw = document(f'''<main><div id="main-content"><div data-book-content="true" class="introduction">
      <div class="os-chapter-outline"><h2>Chapter Outline</h2><ul>{entries}</ul></div>
      <div data-type="note" class="link-to-learning"><header><h3>Link to Learning</h3></header>
      <section><div class="os-note-body"><p>Listen to this
      <a href="https://openstax.org/l/podcast-demo">podcast about a source study</a> before discussing its evidence.</p>
      </div></section></div></div></div></main>''')
    result = extract_html_page(raw, "https://openstax.org/books/sample/pages/1-introduction")
    for number in range(1, 5):
        assert f"- [1.{number} Lesson {number}](https://openstax.org/books/sample/pages/1-{number}-lesson)" in result["markdown"]
    assert "### Link to Learning" in result["markdown"]
    assert "podcast about a source study" in result["markdown"] and "before discussing its evidence." in result["markdown"]
    sections = [item for item in result["resources"] if item["type"] == "book_section"]
    assert len(sections) == 4
    podcast = next(item for item in result["resources"] if item["type"] == "learning_resource")
    assert podcast["label"] == "podcast about a source study"
    assert result["source_unit"]["type"] == "chapter_introduction"


def test_openstax_composite_glossary_and_section_math_are_preserved():
    raw = document('''<main><div id="main-content"><div data-book-content="true" data-type="composite-page"
      data-uuid-key="glossary" class="os-eoc os-glossary-container"><h2>Key Terms</h2>
      <dl><dt>First term</dt><dd>The first source definition.</dd>
      <dt>Second term</dt><dd>The second source definition.</dd></dl>
      <p>Formula: <math><mi>x</mi><mo>+</mo><mn>1</mn></math>.</p></div></div></main>''')
    result = extract_html_page(raw, "https://openstax.org/books/sample/pages/1-key-terms")
    for text in ("First term", "first source definition", "Second term", "second source definition"):
        assert text in result["markdown"]
    assert "<mi>x</mi>" in result["markdown"] and result["quality"]["math_count"] == 1
    assert result["source_unit"]["type"] == "glossary"


def test_openstax_book_adapter_does_not_capture_unrelated_marketing_page():
    raw = document(f'<main id="main-content"><p>{ARTICLE}</p></main>')
    result = extract_html_page(raw, "https://openstax.org/impact")
    assert result["quality"]["adapter"] == "generic"


def test_nikl_legacy_article_header_and_hidden_click_footnote_preserved():
    raw = document('''<font><b>특집</b></font>
      <p align="center"><b><font size="4">여러 문자의 비교</font></b><br></p>
      <div align="right"><font size="2"><b>김연구 / 예시연구원 교수</b></font></div>
      <p align="center"><b><font size="3">I. 서 설</font></b></p>
      본문 주장을 읽습니다.<sup id="sup_u1" onclick="toggle()">1)</sup>
      <div id="sup_d1" style="display:none"><table><tr><td><font>첫 번째 주석의 실제 내용입니다.<br>
      두 번째 줄도 원문에 있습니다.</font></td></tr></table></div>
      <script>function toggle(){alert('not source text')}</script>다음 본문 문장입니다.''',
      title="새국어생활 제6권 제2호(1996년 여름)")
    result = extract_html_page(raw, "https://www.korean.go.kr/nkview/nklife/1996_2/6_4.html")
    assert result["title"] == "여러 문자의 비교"
    assert result["authors"] == ["김연구"]
    assert result["author_provenance"]["raw"] == "김연구 / 예시연구원 교수"
    assert result["published_at"] is None
    assert result["markdown"].startswith("**특집**")
    assert "# 여러 문자의 비교" in result["markdown"] and "## I. 서 설" in result["markdown"]
    assert 'href="#sup_d1"' in result["markdown"]
    assert "6_4.html#sup_d1" not in result["markdown"]
    assert '<a id="sup_d1"></a>' in result["markdown"]
    assert "> 주석 1)" in result["markdown"]
    assert "첫 번째 주석의 실제 내용입니다.  \n> 두 번째 줄도 원문에 있습니다." in result["markdown"]
    assert "다음 본문 문장입니다." in result["markdown"]
    assert all(active not in result["markdown"] for active in ("onclick", "<script", "not source text"))


def test_nikl_legacy_phonetic_table_preserves_line_tiers_and_captioned_image():
    raw = document('''<center><font><b><font size="5">소리 체계</font></b></font></center>
      <p align="right"><b>이연구 예시대학교 국어학과교수</b></p><p>본문 설명.</p>
      <table><tr><td>양순음<br>ㅂ<br>↓<br>ㅁ</td><td>치경음<br>ㄷ<br>↓<br>ㄴ</td></tr></table>
      <table><caption>표 1. 문자 비교. 출처: 원문 저자.</caption><tr><td>
      <img src="diagram.gif" width="600"></td></tr></table>''')
    result = extract_html_page(raw, "https://www.korean.go.kr/nkview/nklife/1998_4/8-13.html")
    assert result["title"] == "소리 체계" and result["authors"] == ["이연구"]
    assert "<td>양순음<br/>ㅂ<br/>↓<br/>ㅁ</td>" in result["markdown"]
    assert "<td>치경음<br/>ㄷ<br/>↓<br/>ㄴ</td>" in result["markdown"]
    assert result["images"][0]["caption"] == "표 1. 문자 비교. 출처: 원문 저자."
    assert result["images"][0]["src"] == "https://www.korean.go.kr/nkview/nklife/1998_4/diagram.gif"
    assert result["images"][0]["alt"] == ""
    assert any("줄·열" in warning for warning in result["warnings"])


def test_nikl_unclosed_bibliography_items_become_siblings_without_repetition():
    raw = document('''<p align="center"><b><font size="4">학습 자료</font></b></p>
      <p>본문입니다.</p><p align="center"><b>참 고 문 헌</b></p>
      <dl><dd>첫째 참고문헌.<dd>둘째 참고문헌.<dd>셋째 참고문헌.</dl>
      <div align="right">후기 인용자 / 예시기관</div>''')
    result = extract_html_page(raw, "https://www.korean.go.kr/nkview/nklife/1996_2/example.html")
    for entry in ("첫째 참고문헌.", "둘째 참고문헌.", "셋째 참고문헌."):
        assert result["markdown"].count(entry) == 1
    assert result["authors"] == []
    assert result["author_provenance"] is None
    assert "## 참 고 문 헌" in result["markdown"]


def test_legacy_header_style_on_unrelated_host_does_not_enable_nikl_adapter():
    raw = document(f'<p align="center"><b><font size="4">A heading</font></b></p><p>{ARTICLE}</p>')
    result = extract_html_page(raw, "https://example.com/nkview/nklife/1996_2/example.html")
    assert result["quality"]["adapter"] == "generic"


def test_preformatted_source_superscripts_keep_hailstone_semantics_without_code_invention():
    # MIT 6.005 Reading 1's actual markup shape: a sequence, not executable code.
    raw = document('''<main id="course-content-section"><h2>Hailstone Sequence</h2>
      <pre class="no-markdown">2, 1
3, 10, 5, 16, 8, 4, 2, 1
2<sup>n</sup>, 2<sup>n-1</sup> , ... , 4, 2, 1
</pre><pre><code>while (n != 1) {
    n = n / 2;
}</code></pre></main>''')
    result = extract_html_page(raw, MIT)
    markdown = result["markdown"]
    assert '<pre class="no-markdown">2, 1\n3, 10, 5, 16, 8, 4, 2, 1\n2<sup>n</sup>, 2<sup>n-1</sup>' in markdown
    assert "2^n" not in markdown and "2n-1" not in markdown
    assert result["quality"]["math_count"] == 2
    assert result["quality"]["code_blocks"] == 1
    assert result["quality"]["preserved_math_pre_blocks"] == 1
    assert "```\nwhile (n != 1) {\n    n = n / 2;\n}\n```" in markdown
    assert any("pre 안의" in warning for warning in result["warnings"])


def test_preformatted_subscripts_mathml_and_backticks_are_inside_one_safe_html_fence():
    raw = document('''<main id="course-content-section"><pre>before ``` source fence
      A<sup>-1</sup> and x<sub>i+1</sub>
      <math><mfrac><mi>x</mi><mi>y</mi></mfrac><msup><mi>a</mi><mn>2</mn></msup></math>
      after</pre><p>Following narrative stays outside the source block.</p></main>''')
    result = extract_html_page(raw, MIT)
    markdown = result["markdown"]
    opening = re.search(r"(?P<fence>`{3,})html\n", markdown)
    assert opening is not None and len(opening["fence"]) == 4
    close = markdown.index("\n" + opening["fence"], opening.end())
    source = markdown[opening.end():close]
    assert "<sup>-1</sup>" in source and "<sub>i+1</sub>" in source
    assert "<mfrac><mi>x</mi><mi>y</mi></mfrac>" in source
    assert "<msup><mi>a</mi><mn>2</mn></msup>" in source
    assert markdown[close + len(opening["fence"]) + 1:].strip() == "Following narrative stays outside the source block."
    assert "LOCALCRAWLERPROTECTED" not in markdown
    assert result["quality"]["math_count"] == 3


def test_retained_semantic_pre_sanitizes_active_markup_but_keeps_explicit_tex_source():
    raw = document('''<main id="course-content-section"><pre onclick="run()">before
      A<sup onmouseover="run()"><a href="javascript:run()">-1</a></sup>
      <script>activeScript()</script><iframe src="https://example.com/active">frame</iframe>
      <script type="math/tex">x^{2}</script>after</pre></main>''')
    result = extract_html_page(raw, MIT)
    assert "<sup><a>-1</a></sup>" in result["markdown"]
    assert '<code data-source-math-format="math/tex">x^{2}</code>' in result["markdown"]
    assert "before" in result["markdown"] and "after" in result["markdown"]
    for active in ("<script", "<iframe", "activeScript", "onclick", "onmouseover", "javascript:"):
        assert active not in result["markdown"]


def test_escaped_html_in_ordinary_pre_remains_literal_code_without_math_reclassification():
    raw = document('''<main id="course-content-section"><pre><code>&lt;sup&gt;n&lt;/sup&gt;
&lt;script&gt;example&lt;/script&gt;
List&lt;Integer&gt;
    &lt;a onclick="example"&gt;literal&lt;/a&gt;</code></pre></main>''')
    result = extract_html_page(raw, MIT)
    expected = '<sup>n</sup>\n<script>example</script>\nList<Integer>\n    <a onclick="example">literal</a>'
    assert "```\n" + expected + "\n```" in result["markdown"]
    assert result["quality"]["math_count"] == 0
    assert result["quality"]["code_blocks"] == 1
    assert result["quality"]["preserved_math_pre_blocks"] == 0


def test_generic_inline_code_preserves_narrative_boundaries_and_adaptive_backticks():
    raw = document(f'''<article><p>{ARTICLE}</p><p>Use <code>if</code> and <code>while</code>
      in a statement; type <code>int</code> declares an integer.</p>
      <p>A literal <code>`tick`</code> stays inline, as does <code>&lt;sup&gt;n&lt;/sup&gt;</code>.</p>
      <p>Following explanation stays prose.</p></article>''')
    result = extract_html_page(raw, "https://example.com/technical-reading")
    assert "Use `if` and `while`" in result["markdown"]
    assert "type `int` declares an integer." in result["markdown"]
    assert "`` `tick` ``" in result["markdown"]
    assert "`<sup>n</sup>`" in result["markdown"]
    assert "```" not in result["markdown"]
    assert "Following explanation stays prose." in result["markdown"]
    assert result["quality"]["inline_code_spans"] == 5
    assert result["quality"]["code_blocks"] == 0


def test_inline_code_keeps_source_padding_and_tex_is_not_reclassified_as_math():
    raw = document('''<main id="course-content-section"><p>A <code> spaced </code>
      value and <code>$literal$</code>, followed by prose.</p></main>''')
    result = extract_html_page(raw, MIT)
    assert "`  spaced  `" in result["markdown"]
    assert "`$literal$`" in result["markdown"]
    assert result["quality"]["math_count"] == 0


def test_inline_code_inside_retained_complex_table_keeps_original_html_tag():
    raw = document('''<main id="course-content-section"><table><tr><td colspan="2">
      Use <code>int</code> and <code>while</code>.</td></tr></table></main>''')
    result = extract_html_page(raw, MIT)
    assert "<code>int</code>" in result["markdown"] and "<code>while</code>" in result["markdown"]
    assert result["quality"]["inline_code_spans"] == 0
    assert "LOCALCRAWLERPROTECTED" not in result["markdown"]


def test_mit_course_reading_uses_article_markup_for_inline_code_and_prose():
    raw = document('''<main class="container-fluid"><div data-outline="reading">
      <h1>Reading: Static Checking</h1><p>A
         <strong>type</strong>
         has operations such as <code>if</code> and <code>while</code>.</p>
      <pre><code>int n = 3;
while (n != 1) {
    n = n / 2;
}</code></pre><p>The next explanation is prose.</p></div></main>''')
    result = extract_html_page(raw, "https://ocw.mit.edu/ans7870/6/6.005/s16/classes/01-static-checking/")
    assert result["quality"]["adapter"] == "mit-course-reading"
    assert "`if` and `while`" in result["markdown"]
    assert result["markdown"].count("```") == 2
    assert "\n    n = n / 2;" in result["markdown"]
    assert "The next explanation is prose." in result["markdown"]


def test_sapiens_extraction_uses_visible_author_and_article_only_captioned_images():
    raw = document('''<aside><img src="/related.jpg" alt="Related story"></aside>
      <div class="c-article-content" data-article-content><div class="p-header-article">
      <h1 class="p-header-article__title">A visible field article</h1>
      <div class="c-article-author"><a href="/authors/visible">Visible Researcher</a></div>
      <div class="c-article-tax"><a href="/essays">Essay</a>
      <a class="c-article-tax__kicker" href="/series">Field Notes</a></div></div>
      <div class="c-modules"><p>The primary article paragraph.</p>
      <figure><img src="/map.jpg" alt="A source map"><footer class="c-image-video__footer">
      <div class="c-media-caption"><p>Caption for this article map.</p></div></footer></figure></div>
      <div class="m-authors"><img src="/avatar.jpg" alt="Writer avatar">Outside author biography</div></div>''',
      head='<meta name="author" content="Stale Editor">')
    result = extract_html_page(raw, "https://www.sapiens.org/culture/synthetic-article/")
    assert result["title"] == "A visible field article"
    assert result["authors"] == ["Visible Researcher"]
    assert result["metadata_authors"] == ["Stale Editor"]
    assert result["author_metadata_conflict"] is True
    assert result["content_genre"] == "Essay" and result["series"] == "Field Notes"
    assert result["image_count"] == 1
    assert result["images"][0]["caption"] == "Caption for this article map."
    assert "Caption for this article map." in result["markdown"]
    assert "related.jpg" not in result["markdown"] and "Outside author biography" not in result["markdown"]


def test_conversation_primary_publication_and_later_update_remain_separate():
    raw = document(f'''<article id="article" itemtype="https://schema.org/Article">
      <header><div class="timestamps"><time itemprop="datePublished" datetime="2013-07-02T20:51:41Z"></time>
      </div></header><p>{ARTICLE}</p></article><footer>
      <time itemprop="datePublished" datetime="2026-01-01">Footer date</time></footer>''',
      head='<meta property="og:updated_time" content="2024-10-17T09:28:46Z">')
    result = extract_html_page(raw, "https://theconversation.com/source-article-123")
    assert result["published_at"] == "2013-07-02T20:51:41+00:00"
    assert result["updated_at"] == "2024-10-17T09:28:46+00:00"
    assert result["date_provenance"]["source"] == "primary-article:datePublished"
    assert result["updated_provenance"]["source"] == "meta:og:updated_time"
    assert result["publication_date_ambiguous"] is False


def test_propublica_source_date_precedence_recognizes_equivalent_timezone_instants():
    raw = document(f'''<main id="main"><article><div class="entry-header">
      <div class="p-article-meta-1__pubdate"><time datetime="2026-11-25T14:30:00-05:00"></time></div>
      </div><p>{ARTICLE}</p></article></main>''', head='''
      <meta property="article:published_time" content="2026-11-25T19:30:00+00:00">
      <meta property="article:modified_time" content="2026-11-25T19:30:17+00:00">''')
    result = extract_html_page(raw, "https://www.propublica.org/article/source-story")
    assert result["published_at"] == "2026-11-25T19:30:00+00:00"
    assert result["date_provenance"]["source"] == "meta:article:published_time"
    assert result["updated_at"] == "2026-11-25T19:30:17+00:00"
    assert result["publication_date_ambiguous"] is False
    assert len(result["publication_date_observations"]) == 2


def test_conflicting_explicit_publication_times_are_observed_without_guessing():
    raw = document(f'''<article id="article" itemtype="https://schema.org/Article"><header>
      <div class="timestamps"><time itemprop="datePublished" datetime="2024-02-02T10:00:00Z"></time></div>
      </header><p>{ARTICLE}</p></article>''',
      head='<meta property="article:published_time" content="2024-01-01T10:00:00Z">')
    result = extract_html_page(raw, "https://theconversation.com/source-story-123")
    assert result["published_at"] is None and result["date_provenance"] is None
    assert result["publication_date_ambiguous"] is True
    assert len(result["publication_date_observations"]) == 2
    assert any("발행 메타데이터" in warning for warning in result["warnings"])


def test_explicit_update_without_publication_does_not_become_publication():
    raw = document(f"<article><p>{ARTICLE}</p></article>",
                   head='<meta property="article:modified_time" content="2025-12-16T11:00:18Z">')
    result = extract_html_page(raw, "https://example.com/article")
    assert result["published_at"] is None and result["date_provenance"] is None
    assert result["updated_at"] == "2025-12-16T11:00:18+00:00"


def test_federal_register_unblock_redirect_is_not_archived_as_the_document():
    # Synthetic stand-in for the unblock page cloud networks are redirected to.
    raw = document(f"<main><h1>Access notice</h1><p>{ARTICLE}</p></main>", title="Federal Register")
    with pytest.raises(ExtractionError, match="unblock page"):
        extract_html_page(raw, "https://unblock.federalregister.gov/")
    # Same HTML on another host is unaffected (the check is host-scoped).
    assert extract_html_page(raw, "https://example.com/notice")["markdown"]


def test_plos_empty_figures_heading_is_removed_only_on_plos_and_carousel_images_stay():
    # Synthetic reduction of the journals.plos.org figure carousel above the article body.
    body = ('<div class="article-content"><div id="figure-carousel-section"><h2>Figures</h2>'
            '<div id="figure-carousel"><img src="article/figure/image?id=x.g001" alt="Figure 1"></div></div>'
            f'<div class="abstract"><h2>Abstract</h2><p>{ARTICLE}</p></div></div>')
    url = "https://journals.plos.org/plosone/article?id=10.1371/journal.pone.0000001"
    result = extract_html_page(document(body, title="Sample article"), url)
    assert "Figures" not in result["markdown"] and "## Abstract" in result["markdown"]
    assert any(image["alt"] == "Figure 1" and image["src"].endswith("x.g001") for image in result["images"])
    other = extract_html_page(document(body, title="Sample article"), "https://example.com/article")
    assert "Figures" in other["markdown"]


WIKI_PROSE = ("The diarist records his fear that the people around him plan to eat him; "
              "the narrative questions the classics of benevolence and virtue. ") * 6


def mediawiki_page(edit_label, heading="第一节"):
    edit = (f'<span class="mw-editsection"><span class="mw-editsection-bracket">[</span>'
            f'<a href="/w/index.php?title=X&amp;action=edit&amp;section=1">{edit_label}</a>'
            f'<span class="mw-editsection-bracket">]</span></span>')
    body = (f'<a class="mw-jump-link" href="#bodyContent">Jump to navigation</a>'
            f'<main id="content"><div id="mw-content-text"><div class="mw-parser-output">'
            f'<p>{WIKI_PROSE}</p>'
            f'<h2><span class="mw-headline" id="s1">{heading}</span>{edit}</h2>'
            f'<p>{WIKI_PROSE}<sup class="reference" id="cite_ref-1"><a href="#cite_note-1">[1]</a></sup></p>'
            f'<p>Edit history is kept in [{edit_label}] notes of this ordinary sentence.</p>'
            f'<div role="navigation" class="navbox"><a href="/wiki/Other">Other works</a> navbox text</div>'
            f'<ol class="references"><li id="cite_note-1">Lu Xun, 1918.</li></ol>'
            f'</div></div></main>')
    head = '<meta name="generator" content="MediaWiki 1.44.0-wmf.5">'
    return document(body, head=head, title="狂人日記")


@pytest.mark.parametrize("label", ["edit", "编辑", "편집", "編集", "Bearbeiten", "modifier"])
def test_mediawiki_edit_links_navboxes_and_skip_links_are_removed_by_class(label):
    page = extract_html_page(mediawiki_page(label), "https://zh.wikisource.org/wiki/%E7%8B%82")
    markdown = page["markdown"].replace("\\[", "[").replace("\\]", "]")
    assert "## 第一节" in markdown and "people around him plan to eat him" in markdown
    assert f"## 第一节[{label}]" not in markdown and f"[{label}](" not in markdown
    assert markdown.count(f"[{label}]") == 1
    assert f"[{label}] notes of this ordinary sentence" in markdown  # body text is never pattern-matched
    assert "action=edit" not in markdown and "Jump to navigation" not in markdown
    assert "navbox text" not in markdown
    assert "[1]" in markdown and "Lu Xun, 1918." in markdown


def test_mediawiki_classes_outside_mediawiki_pages_are_kept():
    from lxml import html as lxml_html

    from local_crawler.extraction import _strip_mediawiki_chrome

    plain = lxml_html.document_fromstring(document('<main><div class="navbox">본문 상자</div></main>'))
    assert _strip_mediawiki_chrome(plain) == 0 and plain.xpath('//*[@class="navbox"]')
    wiki = lxml_html.document_fromstring(mediawiki_page("edit"))
    assert _strip_mediawiki_chrome(wiki) == 3  # edit link, skip link, navbox (brackets nested)
