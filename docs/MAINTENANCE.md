# 유지보수와 세션 인계

[AGENTS.md](../AGENTS.md) → [현재 상태](CURRENT_STATE.md) 순서로 읽고 필요한 부분만 아래에서 찾는다.
설치·검사는 [DEVELOPMENT](DEVELOPMENT.md), 연결·재시작은 [CLOUD_CONNECTION](CLOUD_CONNECTION.md)를 참고한다.
아이콘 실행·화면 사용·포트와 이어 읽기 규칙은 [WEB_APP](WEB_APP.md)에 있다.
최신 사용자 요청이 우선이며, 현재 코드와 실행 상태를 과거 검증 기록과 구별한다.

## 증상별 진입점

모듈은 `src/local_crawler/`, 검사는 `tests/`, 별도로 적은 경로는 저장소 루트 기준이다.

| 증상 | 모듈 | 관련 검사 |
| --- | --- | --- |
| 범용 질문·검색/읽기/보관·예산·실패 구분 | `universal_research.py`, `service.py` | `test_universal_research.py`, `test_research_web_interfaces.py`, `scripts/eval_universal.py` |
| 검색 맥락·다의어·후보/문서/구간 정렬 | `query_intent.py`, `devdocs.py`, `universal_research.py` | `test_query_intent.py`, `test_research_intent*.py`, `test_eval_intent_scale.py`, `scripts/eval_intent_scale.py` |
| Decisions API 의미 재순위·모호성 해소(기본 `auto`, scale v2) | `decision_rerank.py`, `universal_research.py`, `config.py` | `test_decision_rerank.py`, `test_eval_intent_scale.py`, `docs/benchmarks/universal-intent-scale-v2/` |
| 위키·정보상자·문화/예술 구조화 원문 | `wiki_extract.py`, `structured_meta.py`, `heritage_api.py`, `extraction.py` | `test_wiki_extraction.py`, `test_structured_metadata.py`, `test_heritage_api.py` |
| 한국어 띄어쓰기·영숫자·캐시된 Sitemap 힌트 | `korean_match.py`, `devdocs.py`, `network.py` | `test_korean_matching.py`, `test_devdocs_generic_depth.py`, `test_robot_sitemap_hints.py` |
| 학술 검색·논문 식별·본문 경로 | `scholarly.py`, `providers/`, `pmc_fulltext.py`, `service.py` | `test_scholarly*.py`, `test_pmc_fulltext.py` |
| 캐시·새로고침 | `metadata_cache.py`, `service.py` | `test_scholarly_cache.py` |
| SEC·공공문서·뉴스 검색 | `filings.py`, `public_documents.py`, `news.py`, `discovery.py` | `test_filings.py`, `test_public_documents.py`, `test_news.py` |
| 인문 원전 후보·소장 언어/자료 유형 | `primary_sources.py`, `primary_archive.py`, `service.py` | `test_primary_sources.py`, `test_primary_archive.py`, `test_primary_source_interfaces.py` |
| 타임아웃·취소·접근 제한 | `network.py` | `test_network.py`, `test_owned_network_transport.py` |
| HTML 본문·제목·날짜·자료원 | `extraction.py`, `source_*.py`, `sources.py` | `test_extraction.py`, `test_source_*.py`, `test_sources.py` |
| JATS 목록·표·인용·그림 참조 | `jats.py` | `test_jats*.py` |
| PDF·DOCX 누락·글리프 | `documents.py` | `test_documents.py`, `test_pdf_*.py`, `test_docx_source_quality.py` |
| 저장·FTS·import | `archive.py` | `test_archive.py`, `test_persistent_*import*.py` |
| 한국어 분야명·보관함 합성어 | `scholarly.py`, `archive.py` | `test_korean_routing.py`, `test_archive_korean.py` |
| 응답 구간·필드·경고 | `response_projection.py`, `service.py` | `test_response_projection.py`, `test_archive_response_transports.py` |
| 품질 보류 적용 | `review_registry.py`, `reviewed_extractions.json`, `corpus_review_overlay.py` | `test_corpus_review_overlay.py` |
| MCP·HTTP·터널 | `server.py`, `config.py`, `windows/run-*.ps1` | `test_transports.py`, `scripts/smoke_transports.py` |
| 아이콘·앱 시작/종료·포트·세션·로그 | `desktop/`, `config.py`, `windows/setup.ps1` | `test_desktop_*.py`, `scripts/smoke_desktop.py`, `scripts/windows_icon_test.py` |
| 개발 문서 탐색·구간·버전·원문 출처 | `devdocs.py`, `markdown_source.py`, `devdocs_sites.json` | `test_devdocs*.py`, `test_devdocs_integration.py`, `scripts/benchmark_devdocs.py` |
| 기관 정책·한국 대학 입학·첨부 이동 | `devdocs.py`, `site_navigation.py`, `admissions.py`, `document_types.py` | `test_institutional_coverage.py`, `test_institutional_html.py`, `test_document_types.py` |
| `research_web` 공지→첨부 따라가기·맥락 상속 | `attachments.py`, `universal_research.py`, `extraction.py`(`download_links`) | `test_research_attachments.py` |
| `research_web` 기본 압축 응답(`detail`) | `research_compact.py`, `service.py`, `server.py`(도구 표면 기본값) | `test_research_attachments.py`, `test_research_web_interfaces.py`, `scripts/smoke_transports.py` |
| PDF 표 구조 보기·암호화 PDF | `pdf_tables.py`, `documents.py`(`_open_encrypted_pdf`), `service.py`(`read_archive view`) | `test_pdf_tables.py`, `test_documents.py`, `tests/pdf_layout_factory.py` |
| HWPX·Apple DocC·첨부 원본 | `hwpx.py`, `docc.py`, `documents.py`, `originals.py` | `test_hwpx.py`, `test_docc.py`, `test_attachment_headers.py`, `test_archive_bundle.py` |
| PDF 쪽 창·EPUB 장·원본 재사용 | `documents.py`, `epub.py`, `zip_safety.py`, `originals.py`, `archive.py` | `test_longdoc_*.py`, `test_epub*.py`, `test_longdoc_service.py` |
| HAL·인용 내보내기·참고문헌/피인용 | `hal.py`, `scholarly.py`, `citations_export.py`, `citation_graph.py`, `providers/openalex.py` | `test_hal*.py`, `test_citations_export.py`, `test_citation_graph.py`, `test_expansion_interfaces.py` |

## 수정과 검사

- 문제를 작은 고정 입력으로 재현하고 관련 검사부터 실행한다. 문서 수정 때문에 전체 코퍼스·외부 요청을 다시 검사하지 않는다.
- 자료원 추가는 접근 조건·공식 API·본문 경로를 확인한다. 후보 등록, 메타데이터 확보, 본문 저장, 원문 대조는 각각 다른 결과다.
- 파서는 보존 원문과 저장 결과를 대조해 일반 규칙을 수정한다. 필요한 원문만 별도 출력에 재처리하고 누락·순서·경고를 비교한다.
- fixture의 출처·변형은 [NOTICE](../tests/fixtures/NOTICE.md)에 남긴다. 원문 수치·수식·부정어를 임의 교정하지 않는다.
- 도구 변경 시 `TOOL_NAMES`, CLI/REST, 입력 명세, 사용 안내와 도구 수를 가정한 검사를 함께 확인한다.
- `scripts/smoke_transports.py`는 합성 보관함으로 실제 STDIO·루프백 HTTP를 검사한다. pytest 통과와 별개다.
- `scripts/smoke_desktop.py`는 격리 프로젝트의 수명주기·포트·세션·인증 보호를 검사한다. 실제 아이콘 설치와 실제 브라우저 조작은 별도 근거로 남긴다. `scripts/e2e_web_ui.py`는 합성 브라우저 시나리오 준비 도구이며 실행만으로 화면 검사가 완료된 것은 아니다.
- 결과에는 대상 코드·검사 범위·pass/skip을 적는다. 과거 CI는 새 변경의 검증이 아니며 원문 없는 clone의 skip도 품질 통과가 아니다.

## 원문과 품질 근거 보존

- 수집 원문·추출 결과·manifest·품질 검토·수정 근거를 보존한다. GitHub에는 전체 자료가 없으므로 clone이나 push를 자료 백업으로 취급하지 않는다.
- `data/research-expansion/raw/`와 manifest가 참조하는 이전 replay의 page/text를 함께 보존한다. 오래된 폴더라는 이유로 통째 삭제하지 않는다.
- `reviewed_extractions.json`은 정확한 URL·Markdown 해시에 연결된다. 달라진 출력에 판정을 자동 승계하지 않고 참조된 원문·그림도 보존한다.
- 새 수정 결과는 별도 출력과 필요한 근거로 남긴다. 과거 원문·판정을 덮어쓰지 않으며 없는 근거는 미확인으로 둔다.
- 정리는 참조·실제 경로·사용 여부를 확인한 재생성 가능 항목에 한정하고, 계획과 실제 삭제를 구별한다.
- 문서 원본과 범용 탐구의 비문서 원본(`.bin`)은 DB 옆 `originals/`에 보존한다. `.bin`은 opaque bytes이며 문서 파서 지원이나 HTML 실행 경로가 아니다. `CRAWLER_KEEP_ORIGINALS=off`는 기존 원본 삭제가 아니다. 공유 `.bin`/HWPX에는 새 버전 참여 PC가 필요하며 구버전 혼용은 검증하지 않았다.

## DB와 운영 경계

- 메인 DB 대신 별도 임시 DB에서 수정 사항을 확인한다. 운영 반영에는 일관된 SQLite 백업을 사용하며 실행 중인 DB를 단순 복사·동기화하지 않는다.
- import 전후 본문·payload·취득 시각·FTS, 더 최신인 자료와 대상 밖 행의 보존을 확인한다.
- 코드 변경은 실행 중인 HTTP·STDIO 서버에 자동 반영되지 않는다. 필요한 재시작은 소유 프로세스를 확인하고 `pwsh` 실행 안내를 따른다.
- 앱 재시작은 앱이 소유한 서버만 갱신한다. 8765의 미확인·구버전 서버에는 토큰을 보내거나 종료하지 않는다. 신원 증명 뒤 같은 TCP 연결에서 재사용한 외부 서버와 터널의 갱신은 별도다. 원격 새 도구에는 서버 재시작과 ChatGPT Plugins Refresh가 필요하다.
- 압축 응답의 PDF `findings[].tables`는 `service._finding_table_layouts`가 보관 원본으로 만든 `read_archive(view="tables")` 결과에서 고른다(문서3개·10쪽·10초, 실패 시 생략). 전체 응답·보관 본문에는 넣지 않는다. Decisions API가 켜지면 구간 순서는 확률 0.2 구간이 먼저 정하고 어휘 점수는 같은 구간 안에서만 쓴다.
- 의도 판정 규칙에 특정 분야 낱말 목록을 넣지 않는다. 1–2음절 한글 질의어가 더 긴 낱말의 앞부분으로만 맞으면 약한 일치지만, 서술성 명사의 활용(촬영했습니다·포함되지·축조된)·서술격 조사(단신이었나)·조사 `나`(객체나)는 같은 낱말이고(`query_intent._inflected_stem_match`), 다른 질의어가 둘 이상 모두 독립 낱말로 나오면 접두 일치도 같은 개념이다(정시모집 입시결과·결승전 진출 국가). 한 음절 파생 접미(사회인·운동장·곡성군)와 다른 질의어가 하나뿐인 합성어(산출세액 … 근거)는 약한 일치로 남는다.
- 문서가 다루지 않는다는 진술(`query_polarity._KO_NON_COVERAGE`)에는 다루지·설명하지·언급하지·소개하지·수록되어 있지 않 같은 범위 동사만 넣는다. 분석하지·검토하지 않았다 같은 일반 사실 부정은 넣지 않는다.
- Decisions API가 켜지면 `select_sections(semantic_rerank=True)`가 문서 지지 strong/moderate인 쪽의 첫 구간에 상대 하한 0.15를 준다. 어휘 점수가 높은 1위 쪽이 관련 2위 쪽을 재순위 전에 밀어내지 않게 하려는 것이며 끔 모드는 기존 하한 그대로다.
- 압축 응답 표 미리보기(`research_compact.table_preview`)는 모든 표의 제목·행에 공통인 질의어로 표를 고르지 않고, 제목이 구별 질의어를 가장 많이 담은 표만 첫 행을 보인다. 구별할 수 없으면 모든 표의 질의어 행을 보인다. 첨부 단서(`attachments._ATTACHMENT_CUE`)는 한·영·중·일·독·불·서 표현을 쓴다.
- MCP 도구 표시(`server.TOOL_SURFACE`)는 제목·주석·`_meta`를 함께 정한다. 도구를 더하거나 저장 동작을 바꾸면 여기와 `test_transports.py`의 기대값을 같이 고친다. 보관함에 쓰는 도구를 `readOnlyHint: true`로 표시하지 않는다(같은 URL 보관본 갱신 외에는 지우지 않으므로 `destructiveHint: false`). `TOOL_NAMES` 순서는 데스크톱 신원 digest에 들어가므로 바꾸지 않는다. 목록 순서는 `_LISTED_FIRST`로 정한다. 핵심 도구 설명의 첫 문장은 "Use this when…"으로 언제 쓰는지 말하고, 코드로 확인한 능력만 적는다.
- `scrape_url`의 `formats`·`actions`는 도구 수를 늘리지 않는 확장이다. 기본값(`formats` 없음)의 응답은 바뀌지 않아야 한다. 페이지 조작은 `browser.RenderGate.begin_actions()` 뒤 GET·HEAD·OPTIONS만 허용하고, 쓰기 폼은 `_FORM_GUARD`(조작이 있는 렌더링에만 넣는 고정 스크립트)로도 막는다. 거부된 주 문서 이동은 Chromium 오류 페이지가 되므로 직전 DOM을 읽는다(`refused_write_navigations`). 클릭 뒤 대기는 Playwright `networkidle`(문서당 한 번)이 아니라 `_Traffic`의 진행 중 요청 수로 한다. 글자 입력·스크립트 실행 단계를 더하지 않는다. 캡처는 `screenshots/`에 digest 이름으로 저장하고 MCP 래퍼(`_screenshot_mcp_callable`)만 이미지 블록을 덧붙인다. `scrape_url` 설명 끝의 브라우저 켬/끔 문장(`BROWSER_ON_NOTE`/`BROWSER_OFF_NOTE`)은 서버 시작 시 설정에서 정한다. 실제 Chromium 회귀(`tests/test_page_actions.py`)는 Playwright·Chromium이 없으면 건너뛰므로, 브라우저 코드를 바꾸면 `CRAWLER_BROWSER_EXECUTABLE`을 지정해 직접 돌린다.
- 막다른 결과의 다음 행동: `research_compact`는 발견이 없을 때 호출자가 좁힌 범위(`domains`·`category`·읽지 못한 `urls`·읽은 쪽에 없던 `must_include` 문구)만 뺀 같은 호출을 `next_calls`로 제안하고, `service._search_retry`는 빈 `search_web`에 같은 일을 한다(`-site:` 제외 연산자는 유지). `category` 설명에 preset 호스트 목록(미국·영국 정부 등)을 넣으면 실측에서 한국어 연구 질문이 다른 도구로 크게 빠졌으므로 짧은 문구를 유지한다. `extraction._page_controls`는 클릭하지 않고 이름만 관찰하며(선택된 탭·펼쳐진 항목·내비·헤더·푸터·폼·숨김·제출 버튼 제외, 12개), `devdocs.select_sections`는 본문 없는 제목 절을 하위 절까지 넓혀 읽고 겹치는 절은 다시 내지 않는다.
- `research_web`의 `detail` 기본값은 도구 표면(MCP·REST·CLI)이 `compact`, Python API가 `full`이다. 서버 `_intent_mcp_callable`이 입력 모델 기본값을 MCP 서명에 반영한다. 전체 필드를 검사하는 테스트·스크립트는 `detail="full"`을 명시한다.
- `next_offset`은 현재 선택한 본문·쪽·장의 문자 위치다. 추출 응답의 `next_extraction_pages`/`next_extraction_chapters`는 미추출 창, `read_archive`의 `missing_pages`/`missing_chapters`는 보관함에 없는 단위다. `read_archive`의 `next_pages`/`next_chapters`는 선택 창의 남은 표시분이므로 새 추출 안내와 혼동하지 않는다.
- HTTP·터널 ready와 실제 원격 호출은 별도로 확인한다. PC·서버·터널 실행 유지가 필요하며 자동 시작은 별도 설정이다.
- 비밀값을 로그·문서에 넣지 않고 인증·Origin·공개 주소·다운로드 보호를 검사 편의를 위해 해제하지 않는다.
- 대량 수집·재처리·import 스크립트를 기본 진단처럼 실행하지 않는다. 필요한 경우 입력·별도 출력·예산·중단 조건을 먼저 확인한다.

## 세션 종료 인계

[CURRENT_STATE](CURRENT_STATE.md)에 다음 네 항목만 필요한 만큼 갱신한다. 관련 원문·품질 근거는 보존하고 중복 설명은 줄인다.

1. **변경:** 요청, 바뀐 동작·파일, 코드 기준.
2. **검증:** 실행한 검사와 결과, 관련 근거 경로, 미검증 범위.
3. **운영·자료:** 실제 반영·재시작 여부, 필요한 백업·보존 상태.
4. **남은 일:** 알려진 문제와 다음 최소 행동. 없으면 없음.
