# 유지보수와 세션 인계

[AGENTS.md](../AGENTS.md) → [현재 상태](CURRENT_STATE.md) 순서로 읽고 필요한 부분만 아래에서 찾는다.
설치·검사는 [DEVELOPMENT](DEVELOPMENT.md), 연결·재시작은 [CLOUD_CONNECTION](CLOUD_CONNECTION.md)를 참고한다.
아이콘 실행·화면 사용·포트와 이어 읽기 규칙은 [WEB_APP](WEB_APP.md)에 있다.
최신 사용자 요청이 우선이며, 현재 코드와 실행 상태를 과거 검증 기록과 구별한다.

## 증상별 진입점

모듈은 `src/local_crawler/`, 검사는 `tests/`, 별도로 적은 경로는 저장소 루트 기준이다.

| 증상 | 모듈 | 관련 검사 |
| --- | --- | --- |
| 화면 조작·이어 읽기·로그인 | `page_actions.py`, `page_session.py`, `page_tools.py`, `page_privacy.py`, `signed_state.py`, `login_window.py`, `login_profiles.py` | `test_page_actions.py`, `test_page_boundaries.py`, `test_login_*.py`, `test_pages_interfaces.py`, `test_pages_cli.py` |
| 본문 변경·예약·알림 | `page_tracking.py`, `page_changes.py`, `monitor_tools.py`, `watch_schedule.py`, `watch_store.py`, `watch_runner.py` | `test_public_page_history.py`, `test_watch_*.py`, `test_monitor_*.py`, `test_desktop_monitor_login.py` |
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
| v2·MCP·CLI 구조화 추출과 작업 복구 | `extraction_formats.py`, `extraction_job.py`, `structured_extract.py`, `model_provider.py`, `crawl_engine.py`, `job_store.py` | `test_extraction_http.py`, `test_structured_extract.py`, `scripts/smoke_sdk.py --only extraction` |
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
| HWPX·Apple DocC·첨부 원본 | `hwpx.py`, `docc.py`, `documents.py`, `originals.py` | `test_hwpx.py`, `test_docc.py`, `test_attachment_headers.py`, `test_archive_bundle.py` |
| PDF 쪽 창·EPUB 장·원본 재사용 | `documents.py`, `epub.py`, `xml_package.py`, `originals.py`, `archive.py` | `test_longdoc_*.py`, `test_epub*.py`, `test_longdoc_service.py` |
| HAL·인용 내보내기·참고문헌/피인용 | `hal.py`, `scholarly.py`, `citations_export.py`, `citation_graph.py`, `providers/openalex.py` | `test_hal*.py`, `test_citations_export.py`, `test_citation_graph.py`, `test_expansion_interfaces.py` |

## 수정과 검사

- 문제를 작은 고정 입력으로 재현하고 관련 검사부터 실행한다. 문서 수정 때문에 전체 코퍼스·외부 요청을 다시 검사하지 않는다.
- 자료원 추가는 접근 조건·공식 API·본문 경로를 확인한다. 후보 등록, 메타데이터 확보, 본문 저장, 원문 대조는 각각 다른 결과다.
- 파서는 보존 원문과 저장 결과를 대조해 일반 규칙을 수정한다. 필요한 원문만 별도 출력에 재처리하고 누락·순서·경고를 비교한다.
- fixture의 출처·변형은 [NOTICE](../tests/fixtures/NOTICE.md)에 남긴다. 원문 수치·수식·부정어를 임의 교정하지 않는다.
- 추출은 `ServicePageReader`가 만든 메모리상의 HTML 트리를 재사용한다. 일괄·크롤 작업은 확인한 답과 페이지를 한 트랜잭션에 저장한다. 추출 전용 작업은 v2 DB의 일괄 큐, 요청의 `kind=extract`와 `engine_state`(필드 계획 또는 최종 답)를 쓴다. 완료한 쪽은 다시 호출하지 않는다. 결과를 저장하기 전에 중단되면 외부 서버가 이미 처리한 호출에도 재개 시 다시 비용이 들 수 있다.
- 도구 변경 시 `TOOL_NAMES`, CLI/REST, 입력 명세, 사용 안내와 도구 수를 가정한 검사를 함께 확인한다.
- `scripts/smoke_transports.py`는 합성 보관함으로 실제 STDIO·루프백 HTTP를 검사한다. pytest 통과와 별개다.
- `scripts/stress_public_reading.py --rounds 12`는 격리한 합성 응답으로 취소·부분 응답·저장 순서를 반복한다. `scripts/eval_korean_quotations.py`는 고정 한국어 인용 60건의 일치와 노출을 센다. [판정과 한계](benchmarks/CRAWLER_RELIABILITY.md)를 함께 확인한다.
- `scripts/smoke_desktop.py`는 격리 프로젝트의 수명주기·포트·세션·인증 보호를 검사한다. 실제 아이콘 설치와 실제 브라우저 조작은 별도 근거로 남긴다. `scripts/e2e_web_ui.py`는 합성 브라우저 시나리오 준비 도구이며 실행만으로 화면 검사가 완료된 것은 아니다.
- 결과에는 대상 코드·검사 범위·pass/skip을 적는다. 과거 CI는 새 변경의 검증이 아니며 원문 없는 clone의 skip도 품질 통과가 아니다.

### 평가기와 응답을 함께 확인할 때

저장소 루트에서 프로젝트 가상환경으로 아래 네 고정 자료와 검색 의도 평가를 오프라인으로 재생한다. 보고서는 실행마다 별도 폴더에 남긴다.

```powershell
$out = New-Item -ItemType Directory -Path ("tmp/eval-" + [guid]::NewGuid())
python scripts/eval_korean_quotations.py --suite v1 --output "$out/quote-v1.json"
python scripts/eval_korean_quotations.py --suite v2 --output "$out/quote-v2.json"
python scripts/eval_korean_evidence.py --decisions-api off --output "$out/control-v1.json"
python scripts/eval_korean_evidence.py --decisions-api off --fixture docs/benchmarks/korean-evidence-heldout-v2.json --output "$out/heldout-v2.json"
python scripts/eval_intent_scale.py --spec docs/benchmarks/universal-intent-scale-v2/spec.json --emit-sections --out "$out/intent-scale.json"
```

앞 네 보고서의 `summary`는 문구 회수·미노출을 센다. `audit`에서 실제 전달 구간의 출처와 범위, 약한 단서와 정정을 따로 본다. 점수가 의심되면 같은 질문과 글자 한도로 원문과 응답을 직접 대조하고, 저장한 관측 행을 `--observed`로 다시 채점해 추출과 판정 중 어디서 달라졌는지 좁힌다. [평가기 감사](benchmarks/POST19_EVALUATOR_AUDIT.md)와 [같은 HTML의 세 방식 비교](benchmarks/POST19_CRAWL4AI.md)를 참고한다.

`eval_intent_scale.py`는 먼저 `execution.complete`가 참이고 `invariants`에 위반이 없는지 확인한다. 재집계가 어긋나면 `execution.errors`와 해당 사례의 관측 URL·구간을 대조한다. `overall`의 문서 회수율로 인용 정확도를 판단하지 않는다. `evidence`에서 실제 노출된 구간과 미확인 발췌를, `archive_integrity`에서 보관본 연결 상태를 확인한다. 재현할 때는 `spec_sha256`, `source_bundle_sha256`, `evaluator_sha256`을 맞추고 필요하면 `--genre`와 `--stratum`으로 범위를 좁힌다.

### 범용 탐구의 읽기 복구

MCP·REST의 `research_web`는 기본적으로 `max_pages`만큼만 시도한다. 이 기본값을 유지하려면 `max_read_attempts`(CLI에서는 `--max-read-attempts`)를 생략하고 데스크톱에서는 최대 읽기 시도 횟수를 비워 둔다. 읽기를 복구하려면 `max_pages` 이상, `min(24, 2 * max_pages)` 이하의 `max_read_attempts`를 지정한다. 예를 들어 `max_pages=3, max_read_attempts=6`은 페이지 3개를 확보할 때까지 이미 발견한 후보를 최대 6개 시도한다. 읽은 메타데이터·보류된 PDF·질문과 무관한 페이지·캐시도 확보 수에 포함한다.

복구 응답의 `limits`에서 후보 시도·실패·미열람·확보 수를 확인할 수 있다. `recovered_page_count`는 최초 슬롯 뒤에서 확보한 페이지 수다. `read_recovery.version=1`은 종료 사유와 후보별 읽기 상태를 제공하며, 후보 표시를 끄거나 응답 한도에 도달하면 생략 수를 표시한다. `logical_fetch_calls`는 별도 네트워크 호출 예산을 보고한다. 복구를 위해 공급자 검색을 다시 호출하지 않는다.

## 원문과 품질 근거 보존

- 수집 원문·추출 결과·manifest·품질 검토·수정 근거를 보존한다. GitHub에는 전체 자료가 없으므로 clone이나 push를 자료 백업으로 취급하지 않는다.
- `data/research-expansion/raw/`와 manifest가 참조하는 이전 replay의 page/text를 함께 보존한다. 오래된 폴더라는 이유로 통째 삭제하지 않는다.
- 정적 HTML의 현재 공개 범위 판정 기준은 `quality.html_visibility_revision=static-html-v9`이다. 판정은 세 단계를 거친다. `html_nesting.py`가 닫지 않은 태그를 브라우저와 같은 자리에서 닫고, `html_state.py`가 화면을 방문자가 보는 상태(스트리밍 조각의 제자리, 넓은 화면, 보이는 단추가 여는 탭·아코디언)로 맞추고, `html_styles.py`가 페이지 안의 스타일시트를 우선순위대로 읽어 가려지는 부분을 찾는다. 이전 추출본은 확인 가능한 보관 원본에서 다시 읽는다. 원본이 없거나 해시가 다르거나 즉시 이동이 필요한 경우 자동 인용을 보류한다. 이때 캐시가 유효하면 재검사만을 위해 외부 요청을 추가하지 않는다. 캐시가 만료되거나 `ttl_hours=0`으로 새로 읽을 때 현행 정책이 적용된다.
- `read_archive`가 `legacy_html_visibility_unverified`를 반환하면 과거 추출본은 검토용으로만 열고 원본과 대조한다. `expected_content_sha256`은 필드·쪽·장 선택과 관계없이 저장된 전체 Markdown의 UTF-8 해시다.
- `reviewed_extractions.json`은 정확한 URL·Markdown 해시에 연결된다. 달라진 출력에 판정을 자동 승계하지 않고 참조된 원문·그림도 보존한다.
- 새 수정 결과는 별도 출력과 필요한 근거로 남긴다. 과거 원문·판정을 덮어쓰지 않으며 없는 근거는 미확인으로 둔다.
- 정리는 참조·실제 경로·사용 여부를 확인한 재생성 가능 항목에 한정하고, 계획과 실제 삭제를 구별한다.
- 문서 원본과 범용 탐구의 비문서 원본(`.bin`)은 DB 옆 `originals/`에 보존한다. `.bin`은 opaque bytes이며 문서 파서 지원이나 HTML 실행 경로가 아니다. `CRAWLER_KEEP_ORIGINALS=off`는 기존 원본 삭제가 아니다. 공유 `.bin`/HWPX에는 새 버전 참여 PC가 필요하며 구버전 혼용은 검증하지 않았다.

## DB와 운영 경계

- 메인 DB 대신 별도 임시 DB에서 수정 사항을 확인한다. 운영 반영에는 일관된 SQLite 백업을 사용하며 실행 중인 DB를 단순 복사·동기화하지 않는다.
- 일회성 비교 사본(`<보관함 이름>.changes.db`), 예약과 확인 기록(`monitors.db`), 로그인 상태(`login-profiles`)는 보관함과 분리한다. 설치된 앱은 다른 PC의 판본을 받을 때 보관함 폴더를 바꾸므로 이 PC의 파일 위치를 `Settings.local_dir`로 고정한다. 보관함 옆에 둘 파일을 새로 만들 때는 `Settings.local_path()`로 위치를 정한다. 로그인 상태는 현재 PC와 계정에만 두고, 폴더 전체를 동기화하거나 지원 자료로 내보내지 않는다. 예약을 관리하는 일반 서버가 여러 개여도 한 번에 하나만 실행 권한을 가진다. 공유 실행 모드에서는 자동 예약을 시작하지 않는다. 모니터 저장소 버전 3은 개별 확인마다 마지막 실행 권한 갱신 시점을 남긴다. 이전 버전을 열 때 완료한 사본을 유지한다.
- 로그인 상태로 읽은 페이지에는 비공개 표시를 유지한다. 공개 읽기·경로 탐색·작업 재개·보관·모델 호출 전에 표시를 확인한다. 중단된 확인은 다음 확인의 근거로 쓰지 않는다. 오류를 재현할 때는 실제 로그인 상태와 웹훅 대신 임시 폴더와 모의 응답을 사용한다.
- import 전후 본문·payload·취득 시각·FTS, 더 최신인 자료와 대상 밖 행의 보존을 확인한다.
- 코드 변경은 실행 중인 HTTP·STDIO 서버에 자동 반영되지 않는다. 필요한 재시작은 소유 프로세스를 확인하고 `pwsh` 실행 안내를 따른다.
- 앱 재시작은 앱이 소유한 서버만 갱신한다. 8765의 미확인·구버전 서버에는 토큰을 보내거나 종료하지 않는다. 신원 증명 뒤 같은 TCP 연결에서 재사용한 외부 서버와 터널의 갱신은 별도다. 원격 새 도구에는 서버 재시작과 ChatGPT Plugins Refresh가 필요하다.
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
