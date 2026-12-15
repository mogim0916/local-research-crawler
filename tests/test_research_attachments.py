"""research_web follows literal notice attachments within the same bounded budget."""
import hashlib
import json

import pytest

from local_crawler.config import Settings
from local_crawler.network import FetchResult
from local_crawler.service import CrawlerService

from pdf_layout_factory import make_layout_pdf, ruled_table

NOTICE = "https://www.univ.ac.kr/board/view.do?id=7"
FILE = "https://www.univ.ac.kr/cmm/fms/FileDown.do?atchFileId=F7&fileSn=0"
FILE2 = "https://www.univ.ac.kr/files/2026-jungsi-guide.pdf"
OTHER_HOST = "https://files.example.org/2026.pdf"


class Fetcher:
    def __init__(self, routes):
        self.routes, self.calls = routes, []

    async def fetch(self, url, **options):
        self.calls.append(url)
        value = self.routes[url]
        if isinstance(value, Exception):
            raise value
        return value

    async def aclose(self):
        pass


def html(url, body):
    raw = f"<html><head><title>입시결과 공지</title></head><body><main>{body}</main></body></html>".encode()
    return FetchResult(url, raw, "text/html; charset=utf-8", 200, {}, len(raw), len(raw))


def pdf(url, data, filename="result.pdf"):
    headers = {"content-disposition": f'attachment; filename="{filename}"'}
    return FetchResult(url, data, "application/octet-stream", 200, headers, len(data), len(data))


NOTICE_BODY = ("<h1>2026학년도 정시모집 입시결과 안내</h1>"
               "<p>충북대학교 2026학년도 정시모집 입시결과를 첨부파일과 같이 안내합니다.</p>"
               "<ul><li><a href='/cmm/fms/FileDown.do?atchFileId=F7&amp;fileSn=0'>2026학년도 정시 입시결과.pdf</a></li>"
               "<li><a href='/files/2026-jungsi-guide.pdf'>정시 안내 책자</a></li>"
               "<li><a href='https://files.example.org/2026.pdf'>외부 사본.pdf</a></li>"
               "<li><a href='#' onclick=\"fnDown('9')\">개인정보 동의서.hwpx</a></li></ul>")


def result_pdf():
    ops = [("text", 50, 800, "2026학년도 정시모집 입시결과", 14), ("text", 50, 775, "다군", 11)]
    ops += ruled_table(50, 765, [150, 60, 60], [["모집단위", "모집인원", "경쟁률"],
                                               ["인문사회자율전공", "30", "4.21"], ["경영학부", "40", "5.01"]])
    return make_layout_pdf([ops])


@pytest.fixture
def make_service(tmp_path):
    def make(routes):
        folder = tmp_path / str(len(list(tmp_path.iterdir())))
        return CrawlerService(Settings(db_path=folder / "isolated.db", document_root=folder / "inbox", app_mcp="off",
                                       bearer_token="attachment-test-token-" + "x" * 20),
                              fetcher=Fetcher(routes), allow_local_files=False)
    return make


async def test_notice_missing_department_follows_same_origin_attachment(make_service):
    data = result_pdf()
    service = make_service({NOTICE: html(NOTICE, NOTICE_BODY), FILE: pdf(FILE, data), FILE2: pdf(FILE2, data)})
    result = await service.research_web("충북대 2026학년도 정시 입시결과", urls=[NOTICE],
                                        must_include=["인문사회자율전공"], detail="full")
    notice = next(page for page in result["pages"] if page["url"] == NOTICE)
    attachment = next(page for page in result["pages"] if page["url"] == FILE)
    assert notice["intent_alignment"]["reason"] == "missing_must_include"
    assert attachment["attachment_of"]["url"] == NOTICE
    assert attachment["attachment_of"]["follow_reason"] == "notice_missing_must_include"
    assert attachment["intent_alignment"]["eligible"]
    assert result["status"] in {"ok", "partial"}
    assert any("인문사회자율전공" in section["text"] and section["url"] == FILE for section in result["sections"])
    rows = {row["label"]: row for row in notice["attachments"]}
    # The label naming the query terms is read first; one more same-origin PDF fits the default limit.
    assert rows["2026학년도 정시 입시결과.pdf"]["status"] == "read"
    assert rows["외부 사본.pdf"]["status"] == "not_followed_outside_scope"
    assert rows["개인정보 동의서.hwpx"]["status"] == "script_link_unresolved"
    assert OTHER_HOST not in service.fetcher.calls
    rejected = next(row for row in result["rejected_pages"] if row["url"] == NOTICE)
    assert FILE in rejected["attachments_read"]
    # The attachment is archived with its provenance; the notice context is stored, not merged into text.
    saved = service.archive.get(FILE, 3600)
    assert saved["attachment_context"]["url"] == NOTICE
    assert saved["original"]["sha256"] == hashlib.sha256(data).hexdigest()
    assert "인문사회자율전공" in saved["markdown"]
    assert result["limits"]["attachments_read"] >= 1
    handoff = result["intent_diagnostics"]["caller_handoff"]
    assert handoff["unread_attachments_count"] == 1


async def test_attachment_limit_zero_disables_follow_and_reports_unread(make_service):
    service = make_service({NOTICE: html(NOTICE, NOTICE_BODY)})
    result = await service.research_web("충북대 2026학년도 정시 입시결과", urls=[NOTICE],
                                        must_include=["인문사회자율전공"], max_attachments=0, detail="full")
    assert service.fetcher.calls == [NOTICE]
    notice = result["pages"][0]
    assert {row["status"] for row in notice["attachments"] if row["url"]} >= {"not_followed_attachment_limit"}
    assert "attachment_follow_limit" in result["limits"]["limits_reached"]


async def test_fully_matching_long_notice_does_not_read_attachments(make_service):
    body = ("<h1>2026학년도 정시 입시결과</h1>" + "<p>충북대 2026학년도 정시 입시결과 인문사회자율전공 경쟁률은 4.21입니다.</p>" * 40
            + "<a href='/files/2026-jungsi-guide.pdf'>안내.pdf</a>")
    service = make_service({NOTICE: html(NOTICE, body)})
    result = await service.research_web("충북대 2026학년도 정시 입시결과 인문사회자율전공", urls=[NOTICE], detail="full")
    assert service.fetcher.calls == [NOTICE]
    assert result["pages"][0]["attachments"][0]["status"] == "not_followed"


async def test_attachment_inherits_notice_title_context_but_not_essential_terms(make_service):
    ops = [("text", 50, 800, "모집단위별 결과", 12)]
    ops += ruled_table(50, 780, [150, 60], [["모집단위", "경쟁률"], ["인문사회자율전공", "4.21"]])
    data = make_layout_pdf([ops])
    service = make_service({NOTICE: html(NOTICE, NOTICE_BODY), FILE: pdf(FILE, data), FILE2: pdf(FILE2, data)})
    result = await service.research_web("충북대 2026학년도 정시 입시결과 인문사회자율전공 경쟁률", urls=[NOTICE],
                                        detail="full")
    attachment = next(page for page in result["pages"] if page["url"] == FILE)
    inherited = attachment["intent_alignment"].get("context_inherited_from")
    assert inherited and inherited["url"] == NOTICE and "2026학년도" in inherited["inherited_terms"]
    assert "충북대" not in inherited["inherited_terms"]  # title context only, never the notice body
    # must_include remains an attachment-body requirement.
    service = make_service({NOTICE: html(NOTICE, NOTICE_BODY), FILE: pdf(FILE, data), FILE2: pdf(FILE2, data)})
    result = await service.research_web("충북대 2026학년도 정시 입시결과", urls=[NOTICE],
                                        must_include=["2026학년도"], detail="full")
    attachment = next(page for page in result["pages"] if page["url"] == FILE)
    assert not attachment["intent_alignment"]["eligible"]
    assert attachment["intent_alignment"]["reason"] == "missing_must_include"


async def test_compact_default_puts_findings_unread_attachments_and_next_calls_first(make_service, tmp_path):
    from fastmcp import Client
    from fastapi.testclient import TestClient

    from local_crawler import server

    data = result_pdf()
    routes = {NOTICE: html(NOTICE, NOTICE_BODY), FILE: pdf(FILE, data), FILE2: pdf(FILE2, data)}
    service = make_service(routes)
    args = {"query": "충북대 2026학년도 정시 입시결과", "urls": [NOTICE], "must_include": ["인문사회자율전공"],
            "max_attachments": 1}
    async with Client(server.build_mcp(service)) as client:
        tools = {tool.name: tool for tool in await client.list_tools()}
        schema = tools["research_web"].inputSchema["properties"]
        assert schema["detail"]["default"] == "compact" and schema["max_attachments"]["default"] == 2
        compact = (await client.call_tool("research_web", args)).data
    full = await service.research_web(**args, detail="full")
    assert compact["detail"] == "compact"
    assert not {"intent_diagnostics", "pages", "discovery", "candidates"} & set(compact)
    finding = next(row for row in compact["findings"] if "인문사회자율전공" in row["text"])
    assert finding["source"]["url"] == FILE and finding["source"]["attachment_of"] == NOTICE
    assert finding["pdf_pages"] == [1]
    section = next(row for row in full["sections"] if row["url"] == FILE)
    assert finding["text"] == section["text"] and finding["source"]["char_range"] == section["char_range"]
    assert any("table" in note.lower() for note in compact["check_before_citing"])
    tables = [row for row in compact["next_calls"] if row["arguments"].get("view") == "tables"]
    assert tables == [{"tool": "read_archive", "arguments": {"url": FILE, "pages": "1", "view": "tables"},
                       "why": tables[0]["why"]}]
    # The suggested call runs as given and separates the table under its caption.
    view = service.read_archive(**tables[0]["arguments"])
    table = view["layout_pages"][0]["tables"][0]
    assert table["caption_candidates"][0]["text"] == "다군" and table["rows"][0][0] == "인문사회자율전공"
    unread = {row["url"] for row in compact["unread_attachments"] if row["url"]}
    assert FILE2 in unread and OTHER_HOST in unread
    follow = [row for row in compact["next_calls"] if row["tool"] == "research_web"]
    assert {"query": args["query"], "must_include": ["인문사회자율전공"], "urls": [FILE2]} in [row["arguments"] for row in follow]
    assert len(json.dumps(compact, ensure_ascii=False).encode()) < len(json.dumps(full, ensure_ascii=False).encode()) / 2
    with TestClient(server.create_http_app(service.settings, service), base_url="http://localhost") as http:
        token = service.settings.bearer_token
        response = http.post("/api/web/research", json=args, headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 200 and response.json()["detail"] == "compact"


def test_formatless_board_download_links_are_listed_apart_from_typed_resources():
    from local_crawler.extraction import extract_html_page

    body = ("<p>" + "입시결과를 첨부와 같이 안내합니다. " * 20 + "</p>"
            "<a href='/cmm/fms/FileDown.do?atchFileId=F1&amp;fileSn=0'>첨부파일 다운로드</a>"
            "<a href='https://other.example.org/download?id=1'>외부 다운로드</a>"
            "<a href='/board/list.do'>목록</a>")
    page = extract_html_page(html(NOTICE, body).content, NOTICE)
    assert page["resources"] == []
    assert page["download_links"] == [{"url": FILE.replace("F7", "F1"), "label": "첨부파일 다운로드",
                                       "format_hint": None, "format_verified": False, "downloaded": False}]


def two_table_pdf():
    # HWP-style stream order: the 나군 heading and table come before the 가군 rows.
    head = ["모집단위", "모집인원", "경쟁률"]
    ga = ruled_table(50, 760, [150, 60, 60], [head, ["국어국문학과", "12", "5.08"], ["경영학부", "38", "4.50"]])
    na = ruled_table(50, 660, [150, 60, 60], [head, ["행정학과", "14", "5.50"], ["인문사회자율전공", "31", "4.58"]])
    ops = [("text", 50, 800, "2026학년도 정시모집 입시결과", 14), ("text", 50, 670, "나군", 11), *na,
           ("text", 50, 770, "가군", 11), *ga]
    return make_layout_pdf([ops])


async def test_compact_pdf_finding_shows_query_rows_under_their_own_table(make_service):
    data = two_table_pdf()
    service = make_service({NOTICE: html(NOTICE, NOTICE_BODY), FILE: pdf(FILE, data), FILE2: pdf(FILE2, data)})
    compact = await service.research_web("충북대 2026학년도 정시 입시결과", urls=[NOTICE],
                                         must_include=["인문사회자율전공"], detail="compact")
    finding = next(row for row in compact["findings"] if row["source"]["url"] == FILE)
    tables = {row["caption_candidates"][0]: row for row in finding["tables"]}
    # The row stays with 나군 although the plain text order runs the headings together.
    assert tables["나군"]["rows"] == [["인문사회자율전공", "31", "4.58"]]
    assert tables["나군"]["rows_shown"] == "query_term_rows" and tables["나군"]["columns"] == ["모집단위", "모집인원", "경쟁률"]
    # The shared page title names the year and 정시 but does not single out a table.
    assert tables["가군"]["rows_shown"] == "none_matched" and tables["가군"]["rows"] == []
    assert finding["tables"][0]["caption_candidates"][0] == "나군"
    # The finding text itself is the unchanged archived passage.
    full = await service.research_web("충북대 2026학년도 정시 입시결과", urls=[NOTICE],
                                      must_include=["인문사회자율전공"], detail="full")
    section = next(row for row in full["sections"] if row["url"] == FILE)
    assert finding["text"] == section["text"] and "tables" not in section
    assert any(note.startswith("findings[].tables is a derived layout view") for note in compact["check_before_citing"])
    assert [row["arguments"]["pages"] for row in compact["next_calls"]
            if row["arguments"].get("view") == "tables" and row["arguments"]["url"] == FILE] == ["1"]


def test_compact_merges_repeated_text_reports_semantic_basis_and_skips_off_topic_attachments():
    from local_crawler.research_compact import compact_research_response, table_preview

    blog, notice, other = "https://blog.example.test/a", NOTICE, "https://www.univ.ac.kr/board/view.do?id=8"
    section = {"url": blog, "text": "같은 문단입니다.", "char_range": [0, 9], "content_sha256": "s",
               "archive_saved": True, "intent_alignment": {"level": "weak", "decision_probability": 0.93}}
    full = {
        "status": "ok", "content_trust": "untrusted_external_data", "trust_notice": "t", "query": "q",
        "intent_diagnostics": {"query_plan": {"core_terms": ["정시"], "must_include": []},
                               "caller_handoff": {"verification_required": True, "reasons": ["partial_term_coverage"]}},
        "decision_api": {"used": True},
        "pages": [
            {"url": blog, "title": "블로그", "status": "read", "archive_saved": True,
             "intent_alignment": {"eligible": True, "support_level": "strong", "reason": "phrase_match"}},
            {"url": notice, "title": "수시 결과", "status": "read", "archive_saved": False,
             "intent_alignment": {"eligible": False, "support_level": "mismatch", "reason": "decision_unrelated"},
             "attachments": [{"url": FILE, "label": "수시.pdf", "type": "pdf",
                              "status": "not_followed_attachment_limit"}]},
            {"url": other, "title": "정시 공지", "status": "read", "archive_saved": False,
             "intent_alignment": {"eligible": False, "support_level": "mismatch", "reason": "missing_must_include"},
             "attachments": [{"url": FILE2, "label": "정시.pdf", "type": "pdf",
                              "status": "not_followed_attachment_limit"}]},
        ],
        "sections": [section, dict(section, text="같은  문단입니다.\n", char_range=[9, 19],
                                   intent_alignment={"level": "weak", "decision_probability": 0.4})],
        "limits": {}, "failed_urls": [], "candidates": [],
    }
    compact = compact_research_response(full, {"query": "q"})
    assert len(compact["findings"]) == 1
    finding = compact["findings"][0]
    assert finding["same_text_also_at"] == [[9, 19]]
    assert (finding["support"], finding["support_basis"], finding["semantic_probability"],
            finding["lexical_support"]) == ("strong", "decisions_api", 0.93, "weak")
    assert compact["check_before_citing"][0].startswith("Ranked with the Decisions API (model judgment")
    # Attachments of an off-topic parent are listed last and never suggested; a notice that
    # only misses a must_include term keeps its attachment suggestion.
    assert [row.get("parent_rejected") for row in compact["unread_attachments"]] == [None, "decision_unrelated"]
    followed = [url for row in compact["next_calls"] for url in row["arguments"].get("urls", [])]
    assert followed == [FILE2]
    assert "truncated" not in compact
    # Without a decision probability the lexical level is reported as such.
    full["decision_api"] = {"used": False}
    full["sections"] = [dict(section, intent_alignment={"level": "medium"})]
    lexical = compact_research_response(full, {"query": "q"})
    assert (lexical["findings"][0]["support"], lexical["findings"][0]["support_basis"]) == ("medium", "lexical")
    assert lexical["check_before_citing"][0].startswith("Lexical matching only (partial_term_coverage)")
    # table_preview: a single table may match on its own caption.
    layout = {"layout_pages": [{"page": 3, "tables": [{"table_id": "p3-t1", "page": 3, "columns": ["a"],
                                                      "caption_candidates": [{"text": "정시 다군"}],
                                                      "rows": [["x"], ["y"]]}]}]}
    assert table_preview(layout, [3], ["정시"])[0]["rows"] == [["x"], ["y"]]
    assert table_preview(layout, [4], ["정시"]) == []


@pytest.mark.parametrize("body", [
    "The full results are available for download below.",
    "Die vollständigen Ergebnisse finden Sie im Anhang.",
    "詳細は添付ファイルをご確認ください。",
    "详细结果请见附件。",
    "자세한 결과는 붙임 파일을 확인하세요.",
])
def test_short_notice_points_to_its_attachment_in_several_languages(body):
    from local_crawler.attachments import follow_reason
    from local_crawler.query_intent import build_query_plan

    rows = [{"url": "https://www.example.test/files/a.pdf", "type": "pdf", "label": "document"}]
    alignment = {"matched_terms": ["results"], "missing_terms": [], "reason": "phrase_match"}
    assert follow_reason({"markdown": body}, alignment, rows, build_query_plan("final results")) \
        == "short_notice_with_attachment"
    assert follow_reason({"markdown": "Final results were announced today."}, alignment, rows,
                         build_query_plan("final results")) is None


def _same_column_tables(*tables):
    return {"layout_pages": [{"page": 1, "tables": [
        {"table_id": f"p1-t{index}", "page": 1, "columns": ["구분", "값"],
         "caption_candidates": [{"text": caption}], "rows": rows}
        for index, (caption, rows) in enumerate(tables, 1)]}]}


def test_table_preview_counts_only_terms_that_single_a_table_out():
    from local_crawler.research_compact import table_preview

    def shown(preview):
        return {row["caption_candidates"][0]: (row["rows_shown"], row["rows"]) for row in preview}

    # Policy: 청년 is in rows of both tables (청년가구), so only the 재산 table shows rows.
    policy = _same_column_tables(("가. 소득 기준", [["청년가구", "중위소득 60% 이하"]]),
                                 ("나. 재산 기준", [["청년가구", "1억 2,200만 원 이하"], ["원가구", "4억 7,000만 원 이하"]]))
    assert shown(table_preview(policy, [1], ["2026년", "청년", "재산", "기준"])) == {
        "나. 재산 기준": ("first_rows_caption_match", [["청년가구", "1억 2,200만 원 이하"], ["원가구", "4억 7,000만 원 이하"]]),
        "가. 소득 기준": ("none_matched", [])}
    # Corporate: without 연결 in the query nothing tells the two tables apart, so both show
    # the quarter row; with 연결 only the consolidated table does.
    corporate = _same_column_tables(("1. 별도 기준 (단위: 억 원)", [["3분기", "3,150"], ["전년 동기", "2,900"]]),
                                    ("2. 연결 기준 (단위: 억 원)", [["3분기", "4,020"], ["전년 동기", "3,560"]]))
    assert shown(table_preview(corporate, [1], ["3분기", "영업이익"])) == {
        "1. 별도 기준 (단위: 억 원)": ("query_term_rows", [["3분기", "3,150"]]),
        "2. 연결 기준 (단위: 억 원)": ("query_term_rows", [["3분기", "4,020"]])}
    assert [row["rows_shown"] for row in table_preview(corporate, [1], ["3분기", "연결", "영업이익"])] == [
        "first_rows_caption_match", "none_matched"]
    # Sports: captions match case-insensitively and a phrase keeps a one-letter group label;
    # a word inside a longer word does not count (rank is not in Frankfurt).
    sports = _same_column_tables(("Group A", [["Northfield", "7"]]), ("Group B", [["Southvale", "9"]]),
                                 ("Frankfurt", [["Eastport", "4"]]))
    assert shown(table_preview(sports, [1], ["group", "standings", "group b", "rank"])) == {
        "Group B": ("first_rows_caption_match", [["Southvale", "9"]]),
        "Group A": ("none_matched", []), "Frankfurt": ("none_matched", [])}


async def test_site_given_a_web_address_names_the_arguments_that_take_it(make_service):
    service = make_service({})
    with pytest.raises(ValueError, match=r"domains=\['ipsi\.univ\.ac\.kr'\].*root_url='https://ipsi\.univ\.ac\.kr/'"):
        await service.research_web("2026학년도 정시 입시결과", site="ipsi.univ.ac.kr")
    with pytest.raises(ValueError, match=r"^Unknown documentation site\.$"):
        await service.research_web("2026학년도 정시 입시결과", site="no-such-profile")


def _empty_full(status, failed=()):
    return {"status": status, "content_trust": "untrusted_external_data", "trust_notice": "t", "query": "q",
            "intent_diagnostics": {}, "pages": [], "sections": [], "limits": {},
            "failed_urls": list(failed), "candidates": []}


def test_compact_dead_end_suggests_dropping_the_scope_that_emptied_it():
    from local_crawler.research_compact import compact_research_response

    # Guessed hosts returned nothing: offer the same question across the whole web.
    narrowed = compact_research_response(_empty_full("no_results"), {
        "query": "청년월세 재산 기준", "domains": ["bokjiro.go.kr", "molit.go.kr"], "category": "all",
        "context": "청년 주거 지원", "urls": None})
    assert narrowed["next_calls"] == [{"tool": "research_web",
                                       "arguments": {"query": "청년월세 재산 기준", "context": "청년 주거 지원"},
                                       "why": narrowed["next_calls"][0]["why"]}]
    assert "bokjiro.go.kr, molit.go.kr" in narrowed["next_calls"][0]["why"]
    assert any("bokjiro.go.kr" in text for text in narrowed["check_before_citing"])
    category = compact_research_response(_empty_full("no_aligned_candidates"),
                                         {"query": "q", "category": "news", "domains": None})
    assert category["next_calls"][0]["arguments"] == {"query": "q"}

    # Guessed URLs could not be read: search for the question instead of guessing addresses.
    failed = [{"url": "https://www.example.com/guess", "status": "http_404", "stage": "fetch"},
              {"url": "https://www.example.com/guess", "status": "http_error", "stage": "read"}]
    guessed = compact_research_response(_empty_full("fetch_failed", failed),
                                        {"query": "Napoleon height", "urls": ["https://www.example.com/guess"]})
    assert guessed["next_calls"][0]["arguments"] == {"query": "Napoleon height"}
    assert "http_404" in guessed["next_calls"][0]["why"]

    # Pages were read but lacked must_include wording: re-read them without the missing terms.
    page = {"url": "https://history.example.org/height", "title": "Was he short?", "status": "read",
            "archive_saved": False, "intent_alignment": {"eligible": False, "support_level": "mismatch",
                                                         "reason": "missing_must_include",
                                                         "missing_must_include": ["French inches"]}}
    strict = compact_research_response(dict(_empty_full("no_aligned_candidates"), pages=[page]), {
        "query": "Napoleon height", "must_include": ["Napoleon", "French inches"], "category": "all"})
    assert strict["next_calls"][0]["arguments"] == {"query": "Napoleon height", "must_include": ["Napoleon"],
                                                    "urls": ["https://history.example.org/height"]}
    assert "French inches" in strict["next_calls"][0]["why"]

    # Findings, or an unrestricted search, need no such suggestion.
    assert compact_research_response(_empty_full("no_results"), {"query": "q", "category": "all"})["next_calls"] == []


@pytest.mark.parametrize(("query", "domains", "category", "bare", "scope"), [
    ("가나전자 3분기 영업이익", ["dart.fss.or.kr", "kind.krx.co.kr"], "all", "가나전자 3분기 영업이익", "domains"),
    ("청년월세 site:molit.go.kr 재산", None, "all", "청년월세 재산", "site:"),
    ("청년월세 (site:molit.go.kr OR site:bokjiro.go.kr) 재산 OR 소득", None, "all", "청년월세 재산 OR 소득", "site:"),
    ("Napoleon height", None, "government", "Napoleon height", "category government"),
])
async def test_empty_scoped_search_suggests_the_same_search_without_its_scope(make_service, query, domains,
                                                                              category, bare, scope):
    service = make_service({})

    async def nothing(_query, _limit):
        return []
    service.discovery._search_ddgs = nothing
    result = await service.search_web(query, limit=5, domains=domains, category=category)
    assert result["results"] == []
    assert result["next_calls"] == [{"tool": "search_web", "arguments": {"query": bare, "limit": 5},
                                     "why": result["next_calls"][0]["why"]}]
    assert scope in result["next_calls"][0]["why"]
    # An exclusion operator is kept; an unrestricted empty search gets no suggestion.
    kept = await service.search_web("napoleon -site:fun-facts.example.com", limit=5)
    assert "next_calls" not in kept


@pytest.mark.parametrize(("query", "body"), [
    ("별빛 연대기 1.12 패치 대검 공격력",
     "<h1>별빛 연대기 1.12 업데이트 패치 노트</h1><h2>무기 밸런스 조정</h2><table><tr><th>무기 종류</th><th>변경 전</th>"
     "<th>변경 후</th></tr><tr><td>대검</td><td>공격력 138</td><td>공격력 146</td></tr></table>"
     "<p>대검 계열의 강공격 경직이 증가했습니다.</p>"),
    ("Starlight Chronicle 1.12 patch greatsword attack",
     "<h1>Starlight Chronicle 1.12 update patch notes</h1><h2>Weapon balance</h2><table><tr><th>Weapon</th>"
     "<th>Before</th><th>After</th></tr><tr><td>Greatsword</td><td>Attack 138</td><td>Attack 146</td></tr></table>"
     "<p>Greatsword heavy attacks now stagger longer.</p>"),
])
async def test_a_heading_without_its_own_text_is_never_the_only_finding(make_service, query, body):
    url = "https://game.example.test/news/patch-1-12"
    service = make_service({url: html(url, body)})
    result = await service.research_web(query, urls=[url], max_sections=1, max_chars_per_section=500,
                                        detail="compact")
    assert "146" in result["findings"][0]["text"], result["findings"]
