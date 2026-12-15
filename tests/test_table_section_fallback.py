"""A table whose cells cannot be bound alone stays readable in its own section."""

from hashlib import sha256

import pytest

from local_crawler.devdocs import DevDocs
from local_crawler.extraction import extract_html_page
from local_crawler.query_intent import build_query_plan


def section_texts(url, html, query, **plan_options):
    page = extract_html_page(f"<html><body><main>{html}</main></body></html>".encode(), url)
    markdown = page["markdown"]
    loaded = [{"url": url, "title": page["title"], "markdown": markdown, "engine": "html",
               "devdocs": {"raw_sha256": "1" * 64,
                           "content_sha256": sha256(markdown.encode()).hexdigest()}}]
    plan = build_query_plan(query, scoped=True, **plan_options)
    result = DevDocs(None).select_sections(loaded, query, plan=plan, max_chars_per_section=1500)
    for section in result["sections"]:
        start, end = section["char_range"]
        assert markdown[start:end] == section["text"]
    return [section["text"] for section in result["sections"]]


# The subject is named by the document heading; the table sits under a generic
# sub-heading, and natural questions carry words the page never uses.
CASES = [
    pytest.param(
        "https://game.example.test/patch-1-12", "별빛 연대기 1.12 패치 대검 공격력 변경", {},
        "<h1>별빛 연대기 1.12 업데이트 패치 노트</h1><h2>무기 밸런스 조정</h2>"
        "<table><tr><th>무기 종류</th><th>변경 전</th><th>변경 후</th></tr>"
        "<tr><td>대검</td><td>공격력 138</td><td>공격력 146</td></tr>"
        "<tr><td>단검</td><td>공격력 92</td><td>공격력 92</td></tr></table>"
        "<p>대검 계열의 강공격 경직이 증가했습니다.</p>",
        "공격력 146", id="game-ko"),
    pytest.param(
        "https://game.example.test/patch-1-12", "별빛 연대기 1.12 패치 대검 공격력 변경",
        {"must_include": ["대검", "공격력"]},
        "<h1>별빛 연대기 1.12 업데이트 패치 노트</h1><h2>무기 밸런스 조정</h2>"
        "<table><tr><th>무기 종류</th><th>변경 전</th><th>변경 후</th></tr>"
        "<tr><td>대검</td><td>공격력 138</td><td>공격력 146</td></tr></table>"
        "<p>대검 계열의 강공격 경직이 증가했습니다.</p>",
        "공격력 146", id="game-ko-must-include"),
    pytest.param(
        "https://ir.example.test/2026q3", "가나전자 2026년 3분기 연결 영업이익", {},
        "<h1>가나전자 2026년 3분기 경영실적</h1><p>당사는 2026년 3분기 경영실적을 다음과 같이 공시합니다.</p>"
        "<h2>연결 손익 요약</h2><table><tr><th>구분</th><th>2026년 3분기</th><th>2025년 3분기</th></tr>"
        "<tr><td>매출액</td><td>52,310억 원</td><td>48,900억 원</td></tr>"
        "<tr><td>영업이익</td><td>4,020억 원</td><td>3,610억 원</td></tr></table>",
        "4,020억 원", id="filing-ko"),
    pytest.param(
        "https://fed.example.test/cup-2026", "2026 Continental Cup Group B standings points leader", {},
        "<h1>2026 Continental Cup</h1><p>The group stage ended on 14 June.</p><h2>Group B</h2>"
        "<table><tr><th>Team</th><th>Played</th><th>Points</th></tr>"
        "<tr><td>Southvale</td><td>3</td><td>9</td></tr><tr><td>Northport</td><td>3</td><td>4</td></tr></table>",
        "Southvale", id="standings-en"),
    pytest.param(
        "https://gov.example.test/rent-2026", "2026년 청년월세 특별지원 재산 기준", {},
        "<h1>2026년 청년월세 특별지원 공고</h1><p>지원 대상과 기준은 아래와 같습니다.</p><h2>지원 기준</h2>"
        "<table><tr><th>구분</th><th>기준</th></tr><tr><td>소득</td><td>기준 중위소득 60% 이하</td></tr>"
        "<tr><td>재산</td><td>1억 2,200만 원 이하</td></tr></table>",
        "1억 2,200만 원", id="policy-ko"),
]


@pytest.mark.parametrize(("url", "query", "options", "html", "answer"), CASES)
def test_unbound_table_is_not_masked_out_of_its_section(url, query, options, html, answer):
    texts = section_texts(url, html, query, **options)
    assert any(answer in text for text in texts), texts


def test_scoped_table_for_another_year_stays_excluded():
    # An explicit academic-year request still keeps another edition's table out.
    html = ("<h1>가상 한빛대 수시 모집요강</h1><h2>가상 한빛대 2026학년도 제출 서류</h2>"
            "<table><tr><th>지원 대상</th><th>제출 면제 서류</th></tr>"
            "<tr><td>국내 고교 졸업예정자</td><td>졸업예정증명서</td></tr></table>")
    texts = section_texts("https://school.example.test/guide", html,
                          "가상 한빛대 2027학년도 수시 제출 면제 서류")
    assert not any("졸업예정증명서" in text for text in texts), texts
