# 유지보수와 세션 인계

[AGENTS.md](../AGENTS.md) → [현재 상태](CURRENT_STATE.md) 순서로 읽고 필요한 부분만 아래에서 찾는다.
설치·검사는 [DEVELOPMENT](DEVELOPMENT.md), 연결·재시작은 [CLOUD_CONNECTION](CLOUD_CONNECTION.md)를 참고한다.
최신 사용자 요청이 우선이며, 현재 코드와 실행 상태를 과거 검증 기록과 구별한다.

## 증상별 진입점

모듈은 `src/local_crawler/`, 검사는 `tests/`, 별도로 적은 경로는 저장소 루트 기준이다.

| 증상 | 모듈 | 관련 검사 |
| --- | --- | --- |
| 학술 검색·논문 식별·본문 경로 | `scholarly.py`, `providers/`, `pmc_fulltext.py`, `service.py` | `test_scholarly*.py`, `test_pmc_fulltext.py` |
| 순위 시험 규칙·서평 신호 | `ranking.py`, `book_reviews.py`, `scholarly.py` | `test_ranking*.py` |
| 인용 탐색·기초 문헌 | `scholarly.py`, `providers/openalex.py` | `test_citations.py` |
| 참고문헌 내보내기 | `citations_export.py`, `network.py`(`fetch_doi_citation`) | `test_export_citations.py` |
| 1차 사료(위키문헌·인터넷 아카이브), `CRAWLER_CONTACT` | `primary_sources.py`(약관 확인 기록), `service.py`(`_scrape_archive_item`), `network.py` | `test_primary_sources.py` |
| PDF 주소의 HTML 응답·Anubis 감지·Zenodo 랜딩 | `service.py`(`_document_suffix`), `extraction.py`(`_check_interstitial`), `scholarly_landing.py`(`_zenodo`) | `test_oa_routes.py` |
| 캐시·새로고침 | `metadata_cache.py`, `service.py` | `test_scholarly_cache.py` |
| SEC·공공문서·뉴스 검색 | `filings.py`, `public_documents.py`, `news.py`, `discovery.py` | `test_filings.py`, `test_public_documents.py`, `test_news.py` |
| 타임아웃·취소·접근 제한 | `network.py` | `test_network.py`, `test_owned_network_transport.py` |
| HTML 본문·제목·날짜·자료원 | `extraction.py`, `source_*.py`, `sources.py` | `test_extraction.py`, `test_source_*.py`, `test_sources.py` |
| JATS 목록·표·인용·그림 참조 | `jats.py` | `test_jats*.py` |
| PDF·DOCX 누락·글리프 | `documents.py` | `test_documents.py`, `test_pdf_*.py`, `test_docx_source_quality.py` |
| 긴 PDF 창·보관 병합·원본 캐시 | `documents.py`, `longdoc.py`, `service.py`, `archive.py` | `test_pdf_windows.py`, `test_long_documents.py` |
| EPUB·OCR | `documents.py`, `ocr.py` | `test_epub.py`, `test_ocr.py` |
| 저장·FTS·import | `archive.py` | `test_archive.py`, `test_persistent_*import*.py` |
| 응답 구간·필드·경고 | `response_projection.py`, `service.py` | `test_response_projection.py`, `test_archive_response_transports.py` |
| 품질 보류 적용 | `review_registry.py`, `reviewed_extractions.json`, `corpus_review_overlay.py` | `test_corpus_review_overlay.py` |
| MCP·HTTP·터널 | `server.py`, `config.py`, `windows/run-*.ps1` | `test_transports.py`, `scripts/smoke_transports.py` |

## 수정과 검사

- 문제를 작은 고정 입력으로 재현하고 관련 검사부터 실행한다. 문서 수정 때문에 전체 코퍼스·외부 요청을 다시 검사하지 않는다.
- 자료원 추가는 접근 조건·공식 API·본문 경로를 확인한다. 후보 등록, 메타데이터 확보, 본문 저장, 원문 대조는 각각 다른 결과다.
- 파서는 보존 원문과 저장 결과를 대조해 일반 규칙을 수정한다. 필요한 원문만 별도 출력에 재처리하고 누락·순서·경고를 비교한다.
- fixture의 출처·변형은 [NOTICE](../tests/fixtures/NOTICE.md)에 남긴다. 원문 수치·수식·부정어를 임의 교정하지 않는다.
- 도구 변경 시 `TOOL_NAMES`, CLI/REST, 입력 명세, 사용 안내와 도구 수를 가정한 검사를 함께 확인한다.
- `scripts/smoke_transports.py`는 합성 보관함으로 실제 STDIO·루프백 HTTP를 검사한다. pytest 통과와 별개다.
- 결과에는 대상 코드·검사 범위·pass/skip을 적는다. 과거 CI는 새 변경의 검증이 아니며 원문 없는 clone의 skip도 품질 통과가 아니다.

## 원문과 품질 근거 보존

- 수집 원문·추출 결과·manifest·품질 검토·수정 근거를 보존한다. GitHub에는 전체 자료가 없으므로 clone이나 push를 자료 백업으로 취급하지 않는다.
- `data/research-expansion/raw/`와 manifest가 참조하는 이전 replay의 page/text를 함께 보존한다. 오래된 폴더라는 이유로 통째 삭제하지 않는다.
- `reviewed_extractions.json`은 정확한 URL·Markdown 해시에 연결된다. 달라진 출력에 판정을 자동 승계하지 않고 참조된 원문·그림도 보존한다.
- 새 수정 결과는 별도 출력과 필요한 근거로 남긴다. 과거 원문·판정을 덮어쓰지 않으며 없는 근거는 미확인으로 둔다.
- 정리는 참조·실제 경로·사용 여부를 확인한 재생성 가능 항목에 한정하고, 계획과 실제 삭제를 구별한다.
- `raw-cache/`(긴 PDF 원본 캐시)는 재생성 가능한 임시 사본이다. 크롤러가 크기·기간에 따라 자기 해시 이름 파일만 지운다. 원문 증거는 보관 레코드와 그 `source_sha256`이 맡는다.

## DB와 운영 경계

- 메인 DB 대신 별도 임시 DB에서 수정 사항을 확인한다. 운영 반영에는 일관된 SQLite 백업을 사용하며 실행 중인 DB를 단순 복사·동기화하지 않는다.
- import 전후 본문·payload·취득 시각·FTS, 더 최신인 자료와 대상 밖 행의 보존을 확인한다.
- 코드 변경은 실행 중인 HTTP·STDIO 서버에 자동 반영되지 않는다. 필요한 재시작은 소유 프로세스를 확인하고 `pwsh` 실행 안내를 따른다.
- HTTP·터널 ready와 실제 원격 호출은 별도로 확인한다. PC·서버·터널 실행 유지가 필요하며 자동 시작은 별도 설정이다.
- 비밀값을 로그·문서에 넣지 않고 인증·Origin·공개 주소·다운로드 보호를 검사 편의를 위해 해제하지 않는다.
- 대량 수집·재처리·import 스크립트를 기본 진단처럼 실행하지 않는다. 필요한 경우 입력·별도 출력·예산·중단 조건을 먼저 확인한다.
- trigram·벡터 색인과 메타데이터 제안은 [보관함 유지보수 안내](ARCHIVE_MAINTENANCE.md)를 따른다.

## 세션 종료 인계

[CURRENT_STATE](CURRENT_STATE.md)에 다음 네 항목만 필요한 만큼 갱신한다. 관련 원문·품질 근거는 보존하고 중복 설명은 줄인다.

1. **변경:** 요청, 바뀐 동작·파일, 코드 기준.
2. **검증:** 실행한 검사와 결과, 관련 근거 경로, 미검증 범위.
3. **운영·자료:** 실제 반영·재시작 여부, 필요한 백업·보존 상태.
4. **남은 일:** 알려진 문제와 다음 최소 행동. 없으면 없음.
