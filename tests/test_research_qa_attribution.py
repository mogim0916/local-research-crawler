"""Attribution on a synthetic Korean Q&A board."""
import pytest

from local_crawler.universal_research import _warn_board_inquiry
from test_universal_research import check_sections, make_service as make_service, response

URL = "https://board.example.test/post"
HTML = """<html lang="ko"><meta charset="utf-8"><article>
<h2>꽃밭 표기 문의</h2>
<p><strong>작성자</strong>방문자</p><p><strong>등록일</strong>2026. 1. 1.</p>
<p>꽃밭 표기 변경이 확정되었다고 들었습니다. 꽃밭 표기 변경 이유를 알려 주세요.</p>
<h2>[답변]회신</h2>
<p><strong>답변자</strong>담당자</p><p><strong>답변일</strong>2026. 1. 2.</p>
<p>이 내용은 저희 답변 범위를 벗어나므로 확인해 드리기 어렵습니다. 감사합니다.</p>
</article></html>"""


@pytest.mark.parametrize("replace", [None, ("[답변]", "댓글"), ("답변자", "글쓴이"),
                                    ("답변일", "수정일"), ("작성자", "기자")])
async def test_board_question_attribution(make_service, replace):
    html = HTML.replace(*replace) if replace else HTML
    service = make_service({URL: response(URL, html, "text/html")})
    result = await service.research_web("꽃밭 표기 변경", urls=[URL])
    check_sections(result, service)
    section = result["sections"][0]
    assert "확정되었다고" in section["text"] and "벗어나므로" not in section["text"]
    assert ("문의 글" in str(section.get("warnings", []))) == (replace is None)


def test_inquiry_boundary_and_mixed_excerpt():
    post = "## 문의\n\n**작성자**방문자\n\n**등록일**2026. 1. 1.\n\n사실인가요?\n\n"
    reply = "## [답변]안내\n\n**답변자**담당자\n\n**답변일**2026. 1. 2.\n\n확인 중입니다."
    mixed = {"char_range": [len(post) - 5, len(post + reply)], "warnings": ["existing"]}
    answer = {"char_range": [len(post), len(post + reply)]}
    _warn_board_inquiry(post + reply, [mixed, answer])
    assert mixed["warnings"][0] == "existing"
    assert f"오프셋 {len(post)}에서" in mixed["warnings"][1]
    assert "warnings" not in answer
    for text in (post + "## 다른 게시물\n" + reply, (post + reply) * 2, "```\n" + post + reply + "\n```"):
        row = {"char_range": [0, len(text)]}
        _warn_board_inquiry(text, [row])
        assert "warnings" not in row
