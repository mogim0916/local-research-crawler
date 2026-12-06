# 웹 앱·개발 문서·장문·연구 흐름 확장 실행 계획 (v0.4.0)

- **작성:** Claude Code(Opus 5.5) — 계획·독립 검토 담당입니다. 읽기 전용으로 조사했고, 아래 내용은 **아직 구현·실행·테스트하지 않은 계획**입니다.
- **기준:** 브랜치 `improvement/web-launcher-expansion-20261206`, base `origin/main` `ad4287e`(PR #7 병합). 본문의 `파일:줄`은 이 기준 코드의 위치입니다.
- **보존 위치 권장:** 이 문서를 그대로 `docs/WEB_APP_EXPANSION_PLAN.md`로 저장합니다.
- **역할:** 부모 Codex가 구현·실행·통합을 맡고, 선택형 GPT-6.1 Sol High 작업자는 독립적인 모듈을 맡습니다. 마일스톤마다 고정 SHA와 근거를 받아 제가 독립 검토합니다.

---

## 0. 핵심 결정 요약

1. **첫 출시(v0.4.0)는 필수 4묶음으로 정합니다.** M1 데스크톱 앱·웹 UI, M2 개발 문서 탐색·구간 질의, M3 장문 PDF 창·원본 보존·EPUB, M4 HAL 실연동·인용 내보내기·인용 탐색·분야 auto입니다. OCR, 의미 검색, trigram, 영상 전사, 로그인 자동 시작은 넣지 않습니다.
2. **실행은 프로세스 하나로 합니다.** 아이콘을 누르면 `pythonw` 호스트 프로세스 하나가 같은 이벤트 루프에서 두 서버를 띄웁니다.
   - (a) 별도 출처의 UI 서버: `127.0.0.1:8766`, 쓰지 못하면 임시 포트
   - (b) 기존 `create_http_app`을 그대로 쓰는 소유 백엔드: 8765가 비어 있으면 8765, 아니면 임시 포트
   - 8765에서 실행 중인 외부 백엔드는 **Bearer를 보내지 않는 HMAC 신원 증명**을 통과하고 같은 프로젝트·버전일 때만 재사용합니다.
   - 알 수 없는 프로세스나 이전 버전 서버, 터널은 종료하거나 재시작하지 않습니다.
3. **브라우저는 MCP Bearer를 모릅니다.** UI는 고정 허용 목록 프록시만 호출하고, Bearer는 서버 메모리에서 업스트림 헤더로만 붙입니다. UI 세션은 다음 순서로 만듭니다.
   - 1회용 부트스트랩 코드(120초)를 발급합니다.
   - 탭의 `sessionStorage`에 보관한 헤더 토큰으로 바꿉니다.
   - 쿠키는 쓰지 않습니다. 정확한 Host·Origin 검사, 엄격한 CSP, `textContent` 렌더링을 적용합니다.
4. **개발 문서 기능은 자체 구현입니다.**
   - 신규 도구: `map_docs`, `query_docs`
   - 탐색: 공식 범위 고정, llms.txt·sitemap(색인 포함)·링크 제한 탐색
   - 원문: Markdown 원문 우선, 구간 단위 원문 그대로 반환
   - 출처 정보: 취득 시각·ETag/Last-Modified·해시·버전 표시
   - 외부 서비스에 위임하지 않으며 Firecrawl 동등성을 주장하지 않습니다.
5. **장문은 DB 스키마를 바꾸지 않습니다.**
   - 쪽 범위 문법: `pages="A-B"`, 창당 최대 300쪽, 문서당 최대 3,000쪽
   - 원본 바이트는 내용 주소 방식으로 보존합니다.
   - 창은 같은 보관 행에 `BEGIN IMMEDIATE`로 원자적으로 병합합니다.
   - EPUB은 spine 순서로 추출하고 ZIP 안전 검사를 거칩니다.
6. **도구는 17개에서 21개로 늘어납니다.** `map_docs`, `query_docs`, `export_citations`, `explore_citations`를 추가하고, 기존 도구에는 선택 인자 `pages`/`chapters`만 더합니다.
7. **독립 검토는 R1(데스크톱 보안 핵심) → R2(기능 묶음 통합) → R3(최종·Windows 아이콘 근거) 순서입니다.** 확인된 P1/P2는 모두 고친 뒤 재검토하고 나서야 완료입니다. PR 병합과 운영 서버·터널 갱신은 하지 않습니다.

---

## 1. 범위와 완료 동작

### 1.1 필수 묶음

| 묶음 | 완료된 모습 | 핵심 산출물 |
| --- | --- | --- |
| **M1 앱·웹 UI** | 바탕화면이나 시작 메뉴 아이콘을 한 번 누르면 PowerShell 없이 서버가 뜨고, 기본 브라우저에 연구 UI가 열립니다. 다시 누르면 같은 인스턴스에 새 탭이 열리고, "종료"로 소유 구성요소만 멈춥니다. | `local_crawler/desktop/`, 바로가기 설치 명령, 신원 증명 경로, UI(검색·읽기·문서·인용·보관함·상태) |
| **M2 개발 문서** | 공식 범위 안에서 문서 지도를 만들고, 질의와 관련된 구간만 원문 그대로 짧게 돌려줍니다. 구간마다 출처·시각·버전 정보를 붙입니다. Claude Code 설정 조사 과제를 독립 공식 근거와 대조해 통과합니다. | `devdocs.py`, `devdocs_sites.json`, Markdown 원문 경로, 헤더 출처, sitemap 색인 |
| **M3 장문·책** | 300쪽 넘는 PDF를 창 단위로 읽고 이어 붙이며 쪽 단위로 다시 읽습니다. 원본 바이트를 보존하고, EPUB 책을 장 단위로 읽습니다. 기존 쪽별 품질 게이트는 유지합니다. | `documents.py` 창 추출, `originals.py`, `epub.py`, `zip_safety.py`, 보관 병합, `read_archive(pages/chapters)` |
| **M4 자료원·연구 흐름** | HAL을 명시 자료원·식별자 해석·원문 후보로 실제 연결합니다. BibTeX·RIS·CSL-JSON 내보내기와 OpenAlex 1단계 인용 탐색(참고문헌·피인용)을 제공합니다. 알 수 없는 분야는 오류 대신 `auto`로 처리하고 그 사실을 표시합니다. | `scholarly.py` HAL 등록, `citations_export.py`, `citation_graph.py` |

### 1.2 사용자 흐름별 완료 동작과 수용 기준

**F1 아이콘 → UI (M1)**
- 완료 동작:
  - 첫 클릭이면 호스트가 시작되고 브라우저 탭에 "준비됨" 상태가 보입니다.
  - 실행 중에 다시 클릭하면 새 탭과 새 세션이 열립니다.
  - "종료"를 누르면 소유 서버만 멈춥니다.
- 수용 기준(개발 PC 측정):
  - 시작 시간: 콜드 스타트 5회 중앙값 ≤ 8초, 최대 ≤ 20초(호스트 준비 상한). 재클릭 시 새 탭까지 ≤ 3초.
  - 동시성: `.lnk`를 거의 동시에 5회 실행하면 호스트 프로세스가 정확히 1개이고 오류 대화상자는 0개입니다.
  - 종료: 종료 후 10초 안에 두 포트가 닫히고 잠금이 풀립니다. 호스트를 강제 종료한 뒤 재클릭해도 20초 안에 정상 시작합니다.
  - 점유 포트: 8765나 8766을 미리 점유한 더미 리스너는 `Authorization` 헤더가 있는 요청을 0건 받습니다. 그 리스너는 앱 시작·종료 후에도 살아 있습니다.
  - 로그: 총 크기 ≤ 8 MiB이고, Bearer·API 키·세션 토큰·부트스트랩 코드 값이 0건입니다.

**F2 연구 질문 → 검색 → 원문 → 보관 → 인용 (M4 + UI)**
- 완료 동작: UI에서 검색합니다(분야 auto, 자료원 선택에 `hal` 포함). 결과마다 자료원별 상태를 보여 주고, 원문 읽기(`read`/`needs_review`/`unavailable` 구분)를 거쳐 보관합니다. 선택 항목을 BibTeX·RIS·CSL-JSON으로 내려받고, 인용 탐색으로 참고문헌·피인용을 펼칩니다.
- 수용 기준:
  - 합성 fake fetcher를 쓴 E2E에서 전 과정이 성공합니다.
  - 내보내기 골든 테스트 30건(10개 레코드 × 3형식)이 일치하고, 제공되지 않은 필드는 0건 생성합니다.
  - 실제 소량 대조:
    - HAL: 고정 질의 3개와 HAL ID 해석 2건
    - DOI 5건: doi.org 콘텐츠 협상 결과와 제목·저자·연도·DOI 일치
    - OpenAlex 시드 2건: 보고된 참고문헌 수 대비 해석 비율 기록

**F3 개발 문서 질의 (M2)**
- 완료 동작: 등록 사이트나 사용자 지정 루트 범위 안에서 질의하면 관련 구간 최대 6개를 돌려줍니다. 각 구간에는 원문 그대로의 텍스트, 제목 경로, 문자 범위, URL, 취득 시각, 해시, HTTP 검증자, 버전 표시가 붙습니다.
- 수용 기준: §5.8의 Claude Code 과제를 통과합니다.
  - 알려진 URL 모드: 고정 구절 재현율 100%
  - 탐색 모드: 핵심 주장 3/3
  - 응답 크기 ≤ 48 KiB
  - 내장 JSON·내비게이션 잡음 0건
  - 출처 정보 완비율 100%

**F4 장문 PDF·EPUB·책 (M3)**
- 완료 동작: `read_paper`·`parse_document`·`scrape_url`이 `pages="401-500"`을 받습니다. `read_archive`는 `pages`와 `chapters`를 받습니다. 결과에는 `coverage`(complete/partial, 추출 범위, 누락 범위, 다음 범위)를 표시합니다.
- 수용 기준:
  - 합성 900쪽 PDF의 401–500쪽을 20초 안에 읽고, `## Page 401..500` 표지가 정확합니다.
  - 창 3개를 동시에 병합해도 쪽 누락·중복이 0이고, 해당 URL의 FTS 행은 1개입니다.
  - 같은 창을 다시 읽을 때 원본 재다운로드는 0회입니다.
  - 300쪽 이하 문서는 창 추출 결과가 기존 전체 추출과 **쪽별로 동일**합니다.
  - EPUB:
    - 합성 EPUB2·EPUB3에서 장 순서가 spine과 일치합니다.
    - 원문 XHTML의 보이는 텍스트 대비 추출 비율 ≥ 0.98입니다.
    - ZIP slip·폭탄·암호화·DRM 픽스처는 지정한 오류 코드로 거부합니다.

**F5 보관함 (기존 + M3)**
- 완료 동작: UI에서 `search_archive`, `read_archive`의 `next_offset`, 쪽·장 이동을 사용합니다. 기존 exact/prefix/split_diaeresis 동작은 바꾸지 않습니다.
- 수용 기준: 기존 관련 검사가 모두 통과하고, 합성 장문에서 쪽 범위 읽기가 48 KiB 응답 예산을 지킵니다.

**F6 기존 사용 경로 (회귀 방지)**
- 완료 동작: STDIO, 인증 HTTP MCP/REST, 터널 업스트림 8765를 유지하고 신규 도구 4개가 추가됩니다.
- 수용 기준:
  - 전체 pytest 실패 0건, Windows 로컬 skip 0건
  - `smoke_transports.py`에서 도구 21개, Bearer·Origin·로컬 파일·64 KiB 제한 유지
  - 신원 증명 경로 외 모든 HTTP 경로가 Bearer 없이 401
  - wheel에 신규 자원 포함

### 1.3 선택(후속)과 범위 밖

- **선택 후속** — 출시 차단 아님. 각 항목은 해당 게이트를 거쳐야 합니다.
  - HAL의 기본·분야 라우팅 편입: v1 블라인드 순위 게이트
  - 영어 복수형 대체 검색(W5-1)
  - 개발 문서 등록부 확대: 사이트별 검증
  - Semantic Scholar 인용 탐색 교차 확인
  - 트레이 아이콘
  - Linux/macOS 바로가기
  - 8분과 표본 평가(§8 Phase 6)
- **범위 밖** — 로그인 자동 시작, `lrc://` 같은 사용자 정의 URL 프로토콜(원격 웹페이지가 PC 서버를 깨우는 경로), OCR, 영상 전사, 의미 검색, trigram(운영 DB 이전 필요), 프록시·TLS 가로채기 지원, 운영 DB 자동 이전, PR 병합, 운영 서버·터널 재시작.

---

## 2. 기존 코드 판단

### 2.1 이미 갖춰진 것(재사용)

| 항목 | 근거 | 활용 |
| --- | --- | --- |
| HTTP 보호: 모든 경로 Bearer, Origin 거부, 64 KiB 요청 제한 | `server.py:117-157` `TokenMiddleware` | 소유 백엔드를 그대로 사용합니다. 신원 증명 경로 하나만 사전 인증 예외로 추가합니다(§4.2). |
| HTTP는 로컬 파일 읽기를 항상 끔 | `server.py:278-280` | UI 프록시도 이 경계를 상속합니다. inbox는 UI 호스트의 고정 폴더 로컬 동작으로만 다룹니다. |
| 입력 모델 `extra="forbid"`와 범위 검사 | `server.py:160-273` | UI 프록시가 같은 Pydantic 모델로 먼저 검증합니다. |
| 공개 주소, DNS 고정, 리디렉션 홉마다 robots, 범위 검사 | `network.py:576-599`, `601-636`, `url_in_scope` `network.py:161` | 개발 문서 공식 범위와 리디렉션 이탈 거부에 그대로 씁니다. |
| 보관 원자성: WAL, `BEGIN IMMEDIATE`, 페이지와 FTS 동일 트랜잭션, 이력 보존 | `archive.py:165`, `272-349`, `save_capture` `229-240` | 장문 창 병합을 같은 쓰기 경로로 구현합니다. 다중 프로세스 쓰기는 SQLite 수준에서 안전합니다(대기 15초). |
| PDF 쪽별 품질 지표와 신호, 정책 `pdf-text-quality-v4` | `documents.py:164-331` | 창 추출에서도 같은 함수(`_extract_pdf_page`, `_pdf_text_metrics`, `_pdf_quality_signals`)를 씁니다. |
| DOCX ZIP 검사 | `documents.py:550` `_validate_docx_zip` | `zip_safety.py`로 분리해 EPUB과 공유합니다. |
| 응답 예산 48 KiB와 구간 투영 | `response_projection.py:10`, `226` | `pages`·`chapters` 투영과 `query_docs` 응답 예산의 기준으로 씁니다. |
| HAL 클라이언트(CC0 메타데이터, 파일 URL은 미검증 후보) | `hal.py:1-219`, `tests/test_hal.py` | 검색 어댑터와 식별자 해석으로 연결합니다. |
| HTML 추출의 코드·`pre`·수식·표 보호 | `extraction.py:1013-1195` | 개발 문서 HTML 경로의 코드 충실성 기반입니다. |
| 장문 벤치마크 하니스의 `pages` 계약 | `scripts/benchmark_research_quality.py:716-734`, `tests/test_benchmark_research_quality.py:376-458` | `pages` 문자열("1-3", "301-336"), `document.page_window` 반향, `## Page N` 표지를 **그대로 구현 계약으로** 씁니다. |
| 합성 PDF 생성기 | `tests/pdf_factory.py`(`tests/test_pdf_factory.py:5`) | 900쪽 합성 검사에 씁니다. |
| 실제 프로세스 STDIO·HTTP 스모크 | `scripts/smoke_transports.py` | 21개 도구와 신원 증명 검사로 확장합니다. |

### 2.2 실제 간극

| 간극 | 근거 | 처리 |
| --- | --- | --- |
| 웹 UI가 없고, 실행기는 PowerShell과 고정 8765, 인스턴스 조정 없음 | `windows/run-http.ps1:1-7` | M1 |
| `/health`가 프로젝트·DB·프로세스를 식별하지 않으며 Bearer가 필요 | `server.py:300-303` | 사전 인증 HMAC 신원 증명(§4.2)을 추가합니다. `/health`는 유지합니다. |
| HTTP 바인딩을 uvicorn 기본 동작에 맡김 | `server.py:526-529` | 소켓을 직접 만들고 Windows에서는 `SO_EXCLUSIVEADDRUSE`를 설정합니다(앱과 `server.main` 둘 다). |
| GUI 진입점이 없고 console script만 있음 | `pyproject.toml:30-31` | `[project.gui-scripts]`와 `-m local_crawler.desktop`을 추가합니다. |
| 도구 수 17이 여러 곳에 하드코딩 | `scripts/smoke_transports.py:142,216`, `tests/test_transports.py:60`, `tests/test_news_monitor.py:683` | 명시적인 기대 목록 상수로 바꿉니다. |
| `text/markdown` 응답 거부 | `service.py:723-724` | 개발 문서용 Markdown 원문 경로를 추가합니다. |
| `FetchResult`에 응답 헤더가 없어 ETag·Last-Modified 추적 불가 | `network.py:87-92` | 허용 목록 헤더 필드를 추가합니다(기본값 있는 필드라 하위 호환). |
| `crawl_docs`가 sitemap 색인을 따라가지 않음 | `service.py:1427-1428` | 공용 탐색 모듈로 제한 순회를 구현합니다. |
| PDF 300쪽 초과는 오류, 쪽 범위 API 없음, 전체 일괄 추출 | `documents.py:16,154-155`, `MAX_OUTPUT_CHARS` `29` | M3 창 추출 |
| PDF·DOCX만 지원하고 EPUB 없음 | `documents.py:95-96`, `service.py:49-56,818` | M3 |
| 원본 바이트를 보존하지 않음(추출 payload만 저장) | `service.py:703-755` | `originals.py` |
| HAL이 자료원 목록에 없음 | `scholarly.py:31`, `720-739` | M4. 단 `hal.py`는 `sort=docid asc`(`:177`)와 `files_only=True` 기본값(`:160`)인 수확용이므로 관련도 검색용 경로를 따로 둡니다. |
| 알 수 없는 분야가 `ValueError` | `scholarly.py:759-760` | `auto`로 처리하고 `routing.discipline_note`를 남깁니다. |
| 인용 그래프와 내보내기 없음 | — | M4 |
| CI가 STDIO·HTTP 스모크를 실행하지 않음 | `.github/workflows/ci.yml:38-63` | 스모크와 데스크톱 스모크를 CI에 추가합니다. |

### 2.3 v0.4 웨이브 갱신(옛 의존성의 재판단)

| 옛 항목 | 현재 판단 | 이번 처리 |
| --- | --- | --- |
| W1-1 분야 별칭·auto | 미구현 | **M4**(오류였던 입력만 바뀌므로 순위 게이트 불필요) |
| W1-2 다국어 안내 | A2·PR #5로 대부분 완료 | 유지 |
| W1-3 위키 편집 링크 잡음 | 미구현 | 후속 |
| W1-4/5 뉴스 피드·시간·429 | F4(검색 진단·429)로 일부 완료 | 후속(10초 지연 게이트는 별도) |
| W2-1~5 쪽 범위·원본 캐시·창 병합 | 미구현. 하니스가 계약을 이미 기대함 | **M3** |
| W2-6 EPUB | 미구현 | **M3** |
| W2-7 OCR | 미구현 | 범위 밖(후속 선택) |
| W3-1~4 순위 잡음·공동 인용 보강 | 블라인드 게이트 필요 | 후속 |
| W3-5 `explore_citations` | 검색 순위를 바꾸지 않으므로 순위 게이트와 분리 가능 | **M4**(식별·대조 게이트만) |
| W4 `export_citations` | 미구현 | **M4** |
| W4 인문 원문·1차 사료·뉴스 본문 | 공식 접근 확인 필요 | 후속 |
| W5-1 복수형 | 미구현 | 선택 후속 |
| W5-2 trigram / W5-4 의미 검색 | 운영 DB 이전·새 의존성 | 범위 밖 |
| "Wave 4는 Wave 1의 위키·쿨다운 사용" | 쿨다운은 F 수정으로 이미 존재. 내보내기·탐색은 위키 변경과 무관 | 의존성 삭제 |
| "Wave 3는 Wave 0 하니스 필요" | 순위 변경에만 해당 | HAL 기본 라우팅 편입 같은 순위 영향 변경에만 적용 |
| v0.4.1 B1·C2 | 그대로 별도 | 변경 없음 |

### 2.4 주의

- `src/local_crawler/__pycache__/`에 `longdoc`, `ocr`, `citations_export`, `primary_sources`, `book_reviews`, `archive_maintenance`, `archive_repair`, `archive_semantic`의 `.pyc`가 있지만 **대응하는 소스가 어느 브랜치에도 보이지 않습니다.** 기존 구현이 있다고 가정하지 마세요. 부모는 Phase 0에서 `git worktree list`와 `git stash list`로 다른 작업 흔적을 확인만 하고, 발견해도 그대로 들여오지 말고 검토 대상으로 둡니다.
- `scripts/check_http_ready.py:47-54`는 8765에 바로 Bearer를 보냅니다. 기존 운영자가 명시적으로 실행하는 도구라 유지하지만, **앱의 자동 판정 경로는 이 방식을 쓰지 않습니다.**

---

## 3. Windows 실행 구조

### 3.1 구성요소와 진입점

- **패키지:** `src/local_crawler/desktop/`

| 파일 | 역할 |
| --- | --- |
| `__main__.py` | `launch`·`stop`·`status`·`install-shortcuts`·`uninstall-shortcuts` |
| `host.py` | 두 서버 수명주기 |
| `instance.py` | 잠금·상태 파일·신원 검증 |
| `ui_app.py` | UI 서버 |
| `proxy.py` | 고정 허용 목록 프록시 |
| `session.py` | 부트스트랩·세션 |
| `winapi.py` | ctypes: `MessageBoxW`, `SHGetKnownFolderPath`, `GetProcessTimes`, `IShellLinkW` |
| `logs.py` | 비밀값 가림·용량 제한 로그 |
| `local_actions.py` | inbox 목록·파싱, 로그 폴더 열기 |
| `static/` | `index.html`, `app.js`, `app.css` |
| `assets/app.ico` | 아이콘 |

- **바로가기 대상:** `<프로젝트>\.venv\Scripts\pythonw.exe`
  - 인자: `-X utf8 -m local_crawler.desktop launch --project-dir "<프로젝트 절대 경로>"`
  - 작업 폴더: 프로젝트 경로
  - 한글 경로(`로컬 크롤러 개발`)는 `.lnk`의 유니코드 필드로 그대로 전달합니다.
- **`pyproject.toml`:** `version = "0.4.0"`, `[project.gui-scripts] local-crawler-app = "local_crawler.desktop.__main__:main"`(wheel 사용자용). 바로가기는 투명성을 위해 `pythonw -m` 방식을 씁니다.
- **pythonw 대비:** `pythonw`에서는 `sys.stdout`·`sys.stderr`가 `None`입니다. 진입 직후 두 스트림을 로그 핸들러로 돌리고, uvicorn에는 명시적인 `log_config`를 넘깁니다(콘솔 핸들러 없음, access log 끔).

### 3.2 시작 알고리즘(`launch`)

1. `--project-dir`을 확인합니다(존재하는 디렉터리). `chdir`한 뒤 `Settings.from_env()`를 읽습니다. 실패하면 설정 이름만 담은 `MessageBoxW`를 띄우고 종료합니다(값은 출력하지 않음).
2. 프로젝트 지문은 `fp = sha256("lrc-project-v1\0" + casefold(resolved db_path))`로 만듭니다. 상태 폴더는 `%LOCALAPPDATA%\LocalResearchCrawler\projects\<fp[:16]>\`입니다(Known Folder API, 사용자 전용 ACL을 상속).
3. **인스턴스 잠금**(`instance.lock`, Windows `msvcrt.locking` / POSIX `flock`)을 비차단으로 시도합니다.
   - **획득하면 호스트 모드**입니다. 상태 파일을 `starting`으로 원자적으로 씁니다(임시 파일 후 `os.replace`).
   - **실패하면 클라이언트 모드**입니다(§3.4).
4. 호스트는 인스턴스별 제어 비밀(32바이트, `control.key`)을 만들고 백엔드를 정합니다(§3.3 표).
5. 소켓을 직접 바인딩합니다(127.0.0.1 전용, Windows는 `SO_EXCLUSIVEADDRUSE`). 같은 루프에서 `uvicorn.Server.serve(sockets=[...])`로 두 서버를 동시에 실행합니다. 신호 처리기 설치는 끄고, 두 서버의 종료를 직접 조정합니다.
6. 준비 확인은 20초를 상한으로 합니다. UI `/ui/healthz`와 백엔드 HMAC 증명을 자기 자신에게 확인한 뒤 상태 파일을 `ready`로 씁니다.
7. 1회용 부트스트랩 코드를 발급하고 `webbrowser.open("http://127.0.0.1:<ui>/?b=<code>")`로 브라우저를 엽니다. 실패하면 새 코드를 넣은 URL과 로그 경로를 `MessageBoxW`로 보여 줍니다(Ctrl+C로 복사 가능).
8. 호스트는 UI 종료 요청, 시작 메뉴 "종료", 로그오프 전까지 실행됩니다. 브라우저 창을 닫아도 계속 돌며, UI 상태 표시줄에 그렇게 안내합니다.

### 3.3 포트와 소유 정책

| 8765(터널 업스트림) 상태 | 판정 방법 | 동작 |
| --- | --- | --- |
| 비어 있고 `.env` 토큰이 유효(≥ 32자)하며 `CRAWLER_APP_MCP≠off` | 독점 바인딩 성공 | **소유 백엔드를 8765에 둡니다.** 기존 터널 설정은 그대로 이 서버를 사용할 수 있습니다. 종료 시 "원격 호출이 끊길 수 있음"을 확인받습니다. |
| 같은 프로젝트·같은 버전·같은 도구 해시 | Bearer 없는 HMAC 증명(§4.2) 통과 | **재사용합니다.** 앱 종료가 그 서버를 멈추지 않습니다. |
| 같은 프로젝트지만 버전이 다르거나, 증명 경로가 없거나(구버전), 알 수 없는 프로세스 | 증명 실패·401·타임아웃 3초 | **건드리지 않습니다.** 소유 백엔드를 임시 포트에 띄우고 배너를 표시합니다("8765는 다른·이전 서버가 사용 중. 터널은 그 서버를 계속 사용. 두 서버는 같은 보관함을 쓰고 사이트 요청 간격은 서버별로 계산됨"). |
| `.env` 토큰이 없거나 약함 | — | 메모리에만 있는 임시 토큰으로 소유 백엔드를 임시 포트에 띄웁니다. `.env`는 수정하지 않습니다. 배너: "터널용 8765 서버 미시작". |

- **UI 포트:** 기본은 8766(`CRAWLER_UI_PORT`)입니다. 점유되어 있으면 임시 포트로 열고 오류로 다루지 않습니다.
- **소유 범위:** 호스트가 소유하는 것은 **자기 프로세스 안의 두 서버뿐**입니다. 자식 프로세스를 만들지 않으며, 어떤 경우에도 PID로 다른 프로세스를 종료(`taskkill`)하지 않습니다.

### 3.4 단일 인스턴스, 오래된 상태, PID 재사용

- 잠금은 OS가 프로세스 종료 때 해제합니다. 따라서 **잠금을 얻을 수 있으면 상태 파일은 무조건 오래된 것**으로 보고 덮어씁니다.
- 클라이언트 모드에서는 상태 파일을 `ready`가 될 때까지 최대 30초 기다립니다. 다음 세 가지가 모두 맞아야 호스트로 인정합니다.
  - PID 생존과 프로세스 생성 시각 일치(`GetProcessTimes`)
  - `instance_id` 일치
  - UI 제어 경로의 HMAC 챌린지 응답(제어 비밀은 전송하지 않음)

  확인되면 서명된 요청으로 새 부트스트랩 코드를 받아 브라우저를 열고 종료합니다.
- 호스트가 `stopping` 상태면 잠금 해제를 최대 10초 기다린 뒤 호스트 모드로 재시도합니다.
- **버전 불일치:** 실행 중 호스트의 `build_id`(버전 + 정적 자원 해시 + 도구 해시)가 클라이언트와 다르면 기존 UI를 열고 배너를 보여 줍니다("새 버전이 설치됨. 종료 후 다시 실행"). 자동 재시작은 하지 않습니다.
- venv의 `pythonw.exe`는 기본 인터프리터를 다시 실행하는 리디렉터일 수 있습니다. 그래서 **실행 파일 경로나 PID만으로 신원을 판정하지 않습니다.**

### 3.5 종료

- **UI "종료" 버튼:** 세션 토큰과 Origin 검사를 거친 뒤 종료합니다. 소유 8765라면 확인 대화를 띄웁니다.
- **시작 메뉴 "로컬 연구 크롤러 종료":** `pythonw -m local_crawler.desktop stop`이 HMAC 서명된 제어 요청을 보냅니다. 소유 8765라면 `MessageBoxW`로 예/아니요를 묻습니다.
- **호스트의 종료 순서:** 새 요청 수락 중지 → 진행 중 요청을 최대 10초 대기 → 두 서버 종료 → `service.aclose()` → 상태 `stopped` 기록 → `control.key` 삭제 → 잠금 해제.

### 3.6 시간 상한

| 항목 | 상한 |
| --- | --- |
| 호스트 준비 | 20초 |
| 클라이언트의 호스트 대기 | 30초 |
| 외부 백엔드 증명 | 3초 |
| 브라우저 실행 | 10초 |
| 부트스트랩 코드 | 120초, 1회용, 미사용 코드 최대 16개 |
| 세션 | 유휴 8시간 / 절대 24시간, 최대 16개 |
| 프록시 작업별 대기 | §4.5 표 |

### 3.7 사용자에게 보이는 오류(한국어, 비밀값 없음)

- **대화상자:** 설정 오류(항목 이름), 준비 시간 초과(로그 폴더 경로), 브라우저 열기 실패(복사용 URL), 호스트 응답 없음(30초), `pythonw`나 프로젝트 경로 없음.
- **UI 배너:** 포트 대체, 8765 미사용 사유, 백엔드 연결 끊김("다시 연결" 버튼은 §3.3 판정을 다시 수행), 새 버전 설치됨, 공급자별 오류(기존 `_safe_error` 결과만).

### 3.8 로그

- **위치:** `…\projects\<fp16>\logs\launcher.log`, `host.log`
- **용량:** 각각 `RotatingFileHandler` 1 MiB × 백업 3개. 접근 로그는 끕니다.
- **가림 필터:** 메시지·인자·예외 문자열에 모두 적용합니다.
  - 가림 대상: Bearer, `Settings`의 모든 키 필드, 제어 비밀, 세션 토큰, 부트스트랩 코드, `Authorization:` 패턴, `?b=`, `key=`·`token=` 같은 질의 매개변수(`scholarly.py:819`와 같은 규칙)
  - 요청 본문·헤더는 기록하지 않습니다. 사건 이름과 코드만 남깁니다.

### 3.9 바로가기 설치(관리자 권한·실행 정책 우회 없음)

- **구현:** `python -m local_crawler.desktop install-shortcuts`
  - 순수 Python ctypes COM으로 `CLSID_ShellLink`, `IShellLinkW`, `IPersistFile`을 씁니다.
  - 폴더는 `SHGetKnownFolderPath(FOLDERID_Desktop / FOLDERID_Programs)`로 찾으므로 OneDrive로 재지정된 바탕화면도 반영됩니다.
  - 따라서 PowerShell과 실행 정책이 필요 없습니다.
  - `windows/setup.ps1`에는 선택 스위치 `-AppShortcuts`만 추가하고, 이 스위치는 위 명령을 호출합니다.
- **생성물:**
  - 바탕화면 `로컬 연구 크롤러.lnk`
  - 시작 메뉴 `로컬 연구 크롤러\로컬 연구 크롤러.lnk`, `로컬 연구 크롤러\로컬 연구 크롤러 종료.lnk`
- **설치 동작:** 멱등입니다. 쓴 뒤 다시 읽어 TargetPath·Arguments·WorkingDirectory·IconLocation이 일치하는지 검증합니다. 결과는 JSON으로 출력하고 `--dry-run`을 지원합니다.
- **테스트 지원:** `--desktop-dir`·`--programs-dir`로 임시 폴더를 지정합니다.
- **제거(`uninstall-shortcuts`):** Description 표식과 대상·인자가 모두 일치하는 파일만 지웁니다.
- **아이콘:** `scripts/make_app_icon.py`(표준 라이브러리 PNG를 ICO로 감쌈, 결정적)로 만든 **독자적인 단순 도형**(문서 위 돋보기)을 씁니다. 출처는 NOTICE에 기록합니다.
- **방화벽:** 127.0.0.1에만 바인딩하므로 Windows 방화벽 허용 창이 뜨지 않습니다.

### 3.10 새 선택 설정(`.env.example`에 빈 값으로 추가)

`CRAWLER_UI_PORT`(기본 8766), `CRAWLER_APP_MCP`(`auto`|`off`), `CRAWLER_KEEP_ORIGINALS`(`documents`|`off`, 기본 `documents`).

---

## 4. 웹 구조와 보안

### 4.1 토폴로지

```
브라우저 ──(세션 헤더 토큰)──> UI 서버 127.0.0.1:8766  [Host·Origin·CSP 검사]
                                  │ 고정 허용 목록 프록시(서버 메모리의 Bearer 부착, 브라우저 헤더 미전달)
                                  ▼
                       백엔드 127.0.0.1:8765|임시  = 기존 create_http_app (Bearer·Origin·로컬파일 차단 그대로)
                                  ▲
                       터널 클라이언트(기존 설정, 변경 없음)
UI 서버의 로컬 동작: 상태, inbox 목록·파싱(고정 폴더), 로그 폴더 열기, 종료
```

**이 구성을 고른 이유:** 프로젝트의 네트워크 서비스가 하나(소유 백엔드 또는 재사용 백엔드)로 모여, robots 캐시·호스트별 요청 간격·인용 서지 연결(`service.py:567-609`, 프로세스 메모리)이 UI와 터널 호출 사이에서 공유됩니다. 기존 MCP 보호 코드도 바꿀 필요가 없습니다. UI가 서비스를 직접 품는 방식은 외부 백엔드와 함께 돌 때 요청 간격이 둘로 나뉘는 문제가 생겨 택하지 않았습니다.

### 4.2 백엔드 신원 증명(Bearer를 보내지 않음)

- **경로:** `GET /.well-known/local-research-crawler/instance?nonce=<base64url 32B>`
  - `TokenMiddleware` 안에서 Bearer 검사보다 **먼저**, 이 정확한 경로·메서드에만 적용합니다.
  - `Origin` 헤더가 있으면 403입니다(기존과 같음).
  - `Host`가 `127.0.0.1:<바인딩 포트>`나 `localhost:<포트>`가 아니면 421입니다. 같은 출처가 되는 DNS 재바인딩 읽기를 막기 위해서입니다.
- **키와 메시지:**
  - `k = HMAC-SHA256(bearer, "lrc-instance-proof-key-v1")`
  - `proof = HMAC(k, "v1\n" + nonce + "\n" + 바인딩 포트(scope["server"][1]) + "\n" + version + "\n" + tools_sha256 + "\n" + project_fp + "\n" + instance_id)`
- **응답:** `{app, proof_version, instance_id, version, tools_sha256, proof}`만 돌려줍니다. 경로·DB·PID는 반환하지 않습니다.
- **검증:** 앱이 자기 `.env` 토큰과 지문으로 다시 계산해 비교합니다. 포트를 메시지에 묶어 두었으므로, 다른 포트의 진짜 서버로 증명을 중계하는 공격이 실패합니다.
- **테스트 갱신:** `tests/test_transports.py:100`의 "모든 경로 Bearer" 검사는 이 경로 하나를 명시적 예외로 두도록 바꿉니다. 대신 응답 필드 고정, Origin 403, Host 421을 따로 검사합니다.

### 4.3 UI 세션 부트스트랩

1. 호스트가 1회용 코드(256비트, 메모리에는 해시만 보관, 120초)를 만들고 `/?b=<code>`로 브라우저를 엽니다.
2. `app.js`가 `location.search`에서 코드를 읽고 즉시 `history.replaceState`로 주소에서 지웁니다. 그런 다음 `POST /ui/api/session {code}`를 보냅니다(정확한 Origin과 Host 필요).
3. 서버가 코드를 소비하고 세션 토큰(256비트)을 돌려줍니다. `app.js`는 토큰을 **`sessionStorage`**에 두고, 이후 모든 API 요청에 `X-LRC-Session` 헤더로 보냅니다.
4. 쿠키를 쓰지 않으므로 CSRF가 성립하지 않습니다. 저장소는 출처(호스트+포트) 단위로 분리되므로, 루프백의 다른 포트 서비스로 쿠키가 새는 문제도 생기지 않습니다. 새로고침하면 세션이 유지되고, 새 탭은 아이콘을 다시 누르면 됩니다.
5. 호스트를 다시 시작하면 모든 세션이 무효가 되고 UI는 "앱이 다시 시작됨, 아이콘을 다시 누르세요"를 표시합니다.

이 토큰은 **UI 전용**이며 MCP Bearer와 무관합니다. MCP Bearer는 JS·HTML·URL·저장소 어디에도 나타나지 않습니다. 이는 검사로 강제합니다(§4.9).

### 4.4 요청 검증(UI 서버의 모든 요청)

- `Host`가 정확히 `127.0.0.1:<ui_port>`여야 합니다. 다르면 421입니다.
- API는 모두 `POST`입니다. 다음을 모두 요구합니다.
  - `Origin == http://127.0.0.1:<ui_port>`
  - `Sec-Fetch-Site`가 있다면 `same-origin`
  - `Content-Type: application/json`
  - 본문 ≤ 64 KiB
  - 유효한 세션 헤더
- 세션당 동시 작업 3개, 전체 6개로 제한합니다.
- FastAPI의 `docs_url`, `redoc_url`, `openapi_url`은 끕니다. 정적 파일은 **명시적 파일명 매핑 4개**만 제공하며, 디렉터리 마운트는 쓰지 않습니다.

### 4.5 고정 프록시 허용 목록

업스트림 기준 주소는 시작할 때 정한 `http://127.0.0.1:<backend_port>` 하나로 고정합니다(`httpx`, `trust_env=False`, 리디렉션을 따라가지 않음). 요청은 다음 순서로 처리합니다.

1. `op` 이름을 아래 표에서 찾습니다. 없으면 404입니다.
2. 같은 Pydantic 입력 모델로 검증합니다.
3. 업스트림 헤더에는 `Authorization`, `Content-Type`, `Accept`만 넣습니다. 브라우저의 Origin·Referer·User-Agent는 전달하지 않습니다.
4. 응답은 최대 4 MiB까지 JSON으로 다시 직렬화하고, 상태 코드를 매핑합니다.

| UI op | 업스트림 | 대기 상한 |
| --- | --- | --- |
| `search_literature`, `search_web`, `search_news`, `search_public_documents`, `search_filings`, `search_papers` | 해당 `/api/...` | 90초 |
| `resolve_paper` | `/api/literature/resolve` | 60초 |
| `read_paper`, `scrape_url`, `parse_document`(URL 전용) | 해당 경로 | 180초 |
| `search_archive`, `read_archive`, `list_sources`, `list_news_outlets` | 해당 경로 | 15초 |
| `discover_resources`, `monitor_news` | 해당 경로 | 120초 |
| `map_docs`, `query_docs` | `/api/docs/map`, `/api/docs/query` | 120초 |
| `export_citations`, `explore_citations` | `/api/citations/export`, `/api/citations/explore` | 120초 |
| `crawl_docs` | `/api/crawl` | 600초 |

경로를 이어 붙이거나 정규화하는 코드는 없습니다. `/ui/api/../api/…`나 `%2e%2e` 같은 요청은 표에 없으므로 404입니다. 대기 시간을 넘기면 업스트림 연결만 닫습니다. 백엔드 작업은 계속될 수 있다고 UI에 표시합니다.

### 4.6 로컬 동작(프록시를 거치지 않음)

- **`status`:** `build_id`, 백엔드 모드(소유 8765 / 소유 임시 / 재사용), 8765 판정 사유, 키 설정 여부(불리언만), 브라우저 렌더링 상태, 로그 폴더, 세션 수를 보여 줍니다. 터널이 실행 중인지는 확인하지 않는다고 명시합니다.
- **`inbox_list` / `inbox_parse`:** `settings.document_root` 최상위의 `.pdf`·`.docx`·`.epub` 파일 **이름만** 나열합니다. 파싱은 현재 목록에 있는 이름(경로 구분자 금지, resolve한 결과가 루트 안의 일반 파일)만 받고, `pages`·`chapters`를 지원합니다. 자유 경로 입력은 없습니다. 기존 `parse_document`의 로컬 경로 분기(`service.py:811-834`)를 공용 함수로 분리해 재사용합니다.
- **`open_logs` / `open_inbox`:** 고정 폴더를 `os.startfile`로 엽니다(Windows).
- **`shutdown`:** §3.5의 절차를 따릅니다.

### 4.7 렌더링과 CSP

- **헤더:**
  - CSP: `default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'`
  - `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`, `Cross-Origin-Opener-Policy: same-origin`, `Cross-Origin-Resource-Policy: same-origin`
  - API 응답은 `Cache-Control: no-store`
- **렌더링 규칙:**
  - 수집한 텍스트는 모두 신뢰하지 않는 자료로 다룹니다. `textContent`와 `createElement`로만 만들고 `innerHTML`, `outerHTML`, `insertAdjacentHTML`, `document.write`, `eval`, `new Function`은 금지합니다.
  - Markdown은 원문 그대로의 텍스트로 보여 줍니다. 제목 줄과 코드 펜스만 DOM 구조로 나눠 표시합니다.
  - 원격 이미지는 불러오지 않고 링크로만 보여 줍니다.
  - 외부 링크는 `http`·`https`만 허용하고 `rel="noopener noreferrer"`, `target="_blank"`를 붙이며 호스트명을 함께 표시합니다.
  - 내보내기 파일은 `fetch`로 받아 Blob URL로 내려받습니다.

### 4.8 UI가 절대 하지 않는 것

MCP Bearer·키 반환, 임의 업스트림 URL·경로, 로컬 자유 경로 읽기, 외부 CDN·폰트·스크립트 사용, 원격 페이지가 서버를 시작하게 하는 프로토콜 처리기, 알 수 없는 프로세스·터널의 종료나 재시작.

### 4.9 보안 검사(pytest와 실제 소켓)

- **UI 요청 검사:** Host 불일치 421, Origin 불일치·`null`·누락 403, 세션 없음·다른 인스턴스 토큰 401, 부트스트랩 재사용·만료 401, 본문 > 64 KiB 413, 미등록 op·경로 탐색 404, `/docs`·`/openapi.json` 404, CSP 등 헤더 존재.
- **비밀값 노출 검사:** 프록시 응답·로그·정적 자원·상태 파일 어디에도 Bearer가 없어야 합니다. 정적 JS에서 금지 API를 문자열로 찾아 정적 검사합니다.
- **알 수 없는 리스너:** 기록용 더미 서버가 `Authorization`을 받지 않아야 하고, 앱 시작·종료 후에도 살아 있어야 합니다.
- **증명 검사:** 다른 포트로 중계한 증명은 거부, 구버전(401) 서버는 알 수 없음으로 판정, 같은 프로젝트·같은 버전 서버는 재사용하며 앱 종료 뒤에도 살아 있어야 합니다.

---

## 5. 개발 문서 탐색·읽기(M2)

### 5.1 범위와 공식성

- **범위:** `origin + path_prefix`이며 기존 `url_in_scope`를 씁니다. 리디렉션이 범위를 벗어나면 `redirect_out_of_scope`로 기록하고 거부합니다. 등록부가 명시한 범위 사이의 리디렉션(예: 문서 도메인 이전)만 허용합니다.
- **공식성 표시:**
  - `registry_verified`: 등록부에 있고 근거·검증 날짜가 있음
  - `user_supplied_unverified`: 사용자가 `root_url`을 지정
  - 검색 엔진 결과만으로 "공식"이라고 표시하지 않습니다.

### 5.2 등록부 `src/local_crawler/devdocs_sites.json`

- **필드:** `id`, `name`, `publisher`, `aliases`, `scopes`, `official_basis`(근거 URL·확인 방법·날짜), `discovery`(`llms_txt`, `sitemap`), `markdown_alternate`(형식·검증 여부), `versioning`(`rolling_current` 또는 `path_segment` 규칙·별칭), `verification`(robots 확인 시각, 허용 여부, 표본 질의 통과, 근거 경로)
- **포함 조건:** robots가 크롤러 UA에 문서 경로를 허용하고, 탐색 경로 하나 이상이 작동하며, 표본 질의가 통과한 사이트만 넣습니다.
- **필수 2곳:**
  - Claude Code 공식 문서: 부모가 Firecrawl로 썼던 공식 URL을 공식 제품 페이지 연결로 재확인합니다.
  - **버전 경로가 있는** 문서 사이트 1곳: 예컨대 Python 공식 문서의 `/3/` 별칭과 `/3.x/` 명시 경로를 확인합니다. 검증에 실패하면 다른 버전형 공식 문서로 바꿉니다.
- **확대:** 최대 6곳까지는 같은 검증을 통과할 때만 추가합니다.

### 5.3 탐색(제한)

| 단계 | 한도 |
| --- | --- |
| `llms.txt` | 범위 루트와 출처 루트, 각 ≤ 1 MiB, 링크 ≤ 2,000 |
| `sitemap.xml` | 색인 1단계, 하위 ≤ 5개, URL ≤ 5,000, 합계 ≤ 10 MiB |
| 시드 페이지 링크 | 기존 `links`, 범위 내부만 |

- 탐색은 robots와 공개 주소 검사를 거칩니다. 중복 제거 후 범위 밖 URL은 버립니다.
- 한도에 닿으면 `truncated: true`와 그 원인을 돌려줍니다.
- 이 모듈로 `crawl_docs`의 sitemap 색인 미지원(`service.py:1427`)도 해소합니다.

### 5.4 표현 선택과 원문 충실성

1. **Markdown 원문 우선.** 다음 신호 중 하나가 있고 **같은 범위**일 때만 받습니다.
   - llms.txt 항목이 `.md`를 가리킴
   - HTTP `Link`나 `<link rel="alternate" type="text/markdown">`
   - 등록부가 검증한 규칙

   받은 뒤 다음을 확인합니다.
   - 응답 MIME이 `text/markdown`, `text/x-markdown`, `text/plain` 중 하나
   - 본문이 HTML이 아님
   - 제목 줄 존재

   통과하면 `engine: "markdown-source"`로 **바이트 그대로**(UTF-8 엄격, BOM만 제거) 저장합니다. MDX 컴포넌트 태그도 그대로 남기고 경고로 알립니다.
2. **그 밖에는 기존 HTML 추출을 씁니다.** 추가로 *색인에서만* 잡음 구역을 뺍니다.
   - 2 KB 이상의 JSON 형태 블록(`__NEXT_DATA__`, `self.__next_f` 등)
   - 연속된 링크 목록(내비게이션)
   - base64 덩어리

   저장 원문은 바꾸지 않고, 뺀 구역의 개수만 `excluded_regions`로 보고합니다.
3. **코드와 표:** 코드 펜스와 표는 구간 경계에서 쪼개지 않습니다.

### 5.5 구간 색인과 질의

- **구간:** 저장 Markdown에서 코드 펜스 밖의 ATX·setext 제목으로 나눕니다. 각 구간은 `heading_path`, `char_range`, 코드·표 개수를 가집니다. 불변식은 **`stored[start:end] == section.text`**이며 검사로 고정합니다. `(url, sha256)` 키의 프로세스 LRU 캐시를 쓰고, 스키마는 바꾸지 않습니다.
- **질의 토큰:** 낱말, 플래그(`--autocompact`), 환경 변수(`UPPER_SNAKE`), 점·하이픈 식별자, 숫자 표기입니다. 숫자 정규화(`1M ↔ 1000000 ↔ 1,000,000 ↔ 1 million`)는 `query_normalization`으로 공개합니다.
- **점수:** 구간 BM25(k1 1.2, b 0.75)에 제목 일치 ×2, 정확한 식별자 일치 가산을 더합니다. 최고점의 0.25배 미만이나 최소 점수 미만은 버리고, 남은 구간이 없으면 `no_relevant_sections`입니다.
- **앵커:** HTML의 `id`로 확인한 경우에만 `anchor.verified=true`를 붙이고, 그 밖에는 제목 경로와 문자 범위만 줍니다.

### 5.6 응답과 상태

- **`query_docs`:**
  - `status`: `ok`|`partial`|`no_relevant_sections`|`blocked`|`error`
  - `scope`, `discovery`
  - `pages[]`:
    - 페이지별 `status`: `read`|`cached`|`robots_disallowed`|`http_error`|`too_large`|`unsupported`|`redirect_out_of_scope`|`not_selected`
    - 출처 정보: `representation`, `retrieved_at`, `cache_age_seconds`, `http_last_modified`, `http_etag`, `content_sha256`, `version_label`, `canonical_url`
  - `sections[]`: 원문, `truncated`, `continue{url, offset}`, `matched_terms`
  - `not_selected_candidates`(다음 5개), `as_of{earliest, latest}`, `limits`, `warnings`
- **`map_docs`:** 인자가 없으면 등록부 요약을 돌려주고, 범위를 지정하면 `entries[]`(url, title, description, source, lastmod)와 `next_offset`, `truncated`를 돌려줍니다.

### 5.7 예산과 보호

- 탐색 요청 ≤ 8회, 페이지 읽기 ≤ `max_pages`(기본 5, 최대 8), 전체 ≤ 90초, 응답 ≤ 48 KiB입니다.
- 문서 크기 상한은 `max_download`, 캐시는 `ttl_hours`(기본 24, 0이면 새로 취득)를 따릅니다.
- robots·Crawl-delay·공개 주소·다운로드 상한과 HTTP의 Bearer·Origin 보호는 그대로 유지합니다.
- 브라우저 렌더링은 쓰지 않습니다(정적 전용).

### 5.8 Claude Code 수용 과제(`docs/benchmarks/devdocs-v1/`)

- **제품 실행 전에 고정합니다**(명세 해시 기록).
  - **질문 4개:**
    - Q1 모델 지정 방법
    - Q2 effort 설정과 허용 값(`xhigh` 포함 여부)
    - Q3 자동 압축 창 1M 설정(`--autocompact`, `CLAUDE_CODE_AUTO_COMPACT_WINDOW`)
    - Q4 실제 안전 임계값이 명목 창보다 먼저 올 수 있다는 공식 서술(있다면)
  - **독립 근거:** 각 주장의 짧은 원문 구절(≤ 200자)을 다음 두 곳에서 가져옵니다.
    - **E1:** 설치된 CLI 2.1.337의 `--help` 출력(버전·해시 기록, 비밀값 없음)
    - **E2:** 부모가 앞서 Firecrawl로 취득해 둔 공식 페이지(URL·시각·해시). E2가 보존되어 있지 않으면 "근거 미보유"로 표시하고, E1과 등록부의 독립 수동 취득분만 씁니다.
- **실행 모드는 분리해 기록합니다.**
  - (A) 알려진 URL 모드
  - (B) 사이트만 준 탐색 모드
  - (C) 캐시 재실행(네트워크 0)
- **통과 기준:**
  - 고정 구절 재현율: A는 Q1–Q3 100%, B는 핵심 주장 3/3. Q4는 발견·미발견만 보고합니다.
  - 출처 정보 완비 100%.
  - 응답 크기: 호출당 ≤ 48 KiB.
  - 잡음: JSON·내비게이션 비율 ≥ 30%인 구간 0개, 금지 표지 문자열 0건.
  - 지연: A ≤ 30초, B ≤ 60초, C ≤ 3초. B의 요청 수 ≤ 12.
  - 버전 추적: 각 구간에 취득 시각이 있고, ETag·Last-Modified 제공 여부를 기록합니다.
- **차이 보고:** 문서(E2)·CLI(E1)·제품 사이의 불일치는 원문 그대로 보고하고 해석하지 않습니다.

### 5.9 Firecrawl과의 관계

의존성을 넣지 않고 위임 경로도 두지 않습니다. 비교는 **같은 페이지에서의 응답 크기와 잡음 비율에 대한 서술 비교**로만 합니다. 스크린샷, LLM 추출, 상호작용, 프록시, 봇 우회는 제공하지 않는다고 문서에 명시합니다.

---

## 6. 장문·EPUB·자료원(M3·M4)

### 6.1 원본 보존 `originals.py`

- **저장:** `<db 폴더>/originals/<sha[:2]>/<sha256>.<ext>`와 사이드카 JSON(url, final_url, MIME, fetched_at, 크기, 허용된 헤더)
- **쓰기:** 임시 파일에 쓰고 해시를 재확인한 뒤 `os.replace`합니다. 이미 있는 해시는 덮어쓰지 않습니다.
- **대상:** PDF·DOCX·EPUB만 보존합니다(`CRAWLER_KEEP_ORIGINALS=off`로 끌 수 있음). 자동 삭제는 없고, `doctor`가 전체 크기를 보고합니다.
- **보관 payload:** `original{sha256, size, stored}`, 그리고 이전 원본 목록 `previous_originals`(최대 10개)를 남깁니다.

### 6.2 PDF 창

- **문법:** `pages`는 `"N"` 또는 `"A-B"`이며 1 ≤ A ≤ B ≤ 3000, 창 길이 ≤ 300입니다. 여러 범위는 지원하지 않습니다. 쪽 수보다 큰 B는 잘라 내고 경고합니다.
- **동작 표:**

| 경우 | 동작 |
| --- | --- |
| `pages` 없음, 쪽 수 ≤ 300 | **기존 전체 경로 그대로**(출력 동일성 회귀 검사) |
| `pages` 없음, 300 < 쪽 수 ≤ 3000 | 1–300쪽 창. `coverage.status="partial"`, `next_pages="301-600"`. 기존의 오류가 정직한 부분 성공으로 바뀌며 문서에 명시합니다. |
| `pages` 지정 | 창 추출. 응답 `document.markdown`은 창 텍스트(60k 상한)이고, `page_window`는 정규화한 문자열을 반향합니다. |
| 쪽 수 > 3000 | `document_too_long` 오류 |

- **창 추출:** `extract_pdf_window(content, first, last)`가 기존 쪽 함수와 지표를 재사용합니다. 스트림·폼 예산은 창마다 적용합니다. 문서 단위 품질(`content_scope`, `body_usable`, `text_page_coverage_ratio`)은 추출한 쪽 집합에서 다시 계산하고, `document_coverage_ratio`를 추가합니다.
- **상태 의미:** `full_text`는 전체 쪽 추출이 끝나기 전에는 참이 아닙니다. `read_paper`의 `read`는 창 본문 증거를 뜻하며, `coverage`가 부분임을 항상 함께 표시합니다.

### 6.3 보관 병합의 원자성 `Archive.merge_document_window(...)`

- **한 연결, 한 트랜잭션(`BEGIN IMMEDIATE`):** 기존 행을 읽은 뒤 다음 중 하나를 고르고, 기존 `_save_values`로 페이지와 FTS를 같은 트랜잭션에서 교체합니다.
  - 원본 해시가 같음 → 쪽을 병합합니다(같은 쪽은 새 추출 개정으로 교체, `page_revisions` 기록).
  - 원본 해시가 다름 → 새 캡처로 시작하고, 이전 원본을 기록합니다.
- **병합 Markdown 형식:** 쪽 오름차순 `## Page N` 블록입니다. 비어 있는 범위는 `[Pages A-B not extracted]` 한 줄로 표시해 하니스의 `## Page N` 판정과 겹치지 않게 합니다. payload에는 `page_index{N:[start,end]}`, `windows[]`, `page_count`, `coverage`를 둡니다.
- **문서 전체 상한:** 6,000,000자입니다. 넘으면 해당 창을 거부하고 사유를 표시합니다.
- **검토 판정:** Markdown 해시가 바뀌므로 `reviewed_extractions`의 판정은 승계되지 않습니다. 의도한 동작입니다.
- **스키마 변경 없음:** 운영 DB에 숨은 이전이 생기지 않습니다.

### 6.4 읽기

- `read_archive(url, pages="A-B" | chapters="A-B")`는 `page_index`나 `chapter_index`로 잘라 48 KiB 안에서 돌려줍니다. 응답은 `pages_returned`, `missing_pages`, `next_pages`를 포함합니다.
- `read_archive`는 읽기 전용입니다. 아직 추출하지 않은 쪽은 `parse_document`나 `read_paper`의 `pages`를 쓰라고 안내합니다. 그 호출은 보존된 원본이 유효하면 네트워크 없이 추출합니다.

### 6.5 EPUB `epub.py` + `zip_safety.py`

- **식별:** MIME `application/epub+zip`이거나, ZIP 첫 항목 `mimetype`이 같은 값일 때 EPUB으로 봅니다.
- **ZIP 안전 검사:**

| 항목 | 기준 |
| --- | --- |
| 항목 수 | ≤ 10,000 |
| 항목별 해제 크기 | ≤ 32 MiB |
| 전체 해제 크기 | ≤ 256 MiB |
| 항목별 압축률 | ≤ 200 |
| 거부하는 경로 | 절대·드라이브·`..`·역슬래시·NUL, 대소문자만 다른 중복 이름 |
| 그 밖에 거부 | 암호화 비트, 중첩 ZIP 해제 |
| 처리 방식 | 디스크에 풀지 않고 메모리에서 읽기 |

- **DRM:** `META-INF/encryption.xml`이 콘텐츠 문서를 대상으로 하면 `drm_or_encrypted_unsupported`로 거부합니다. 글꼴 난독화만 있으면 허용합니다.
- **파싱:** `container.xml` → OPF(defusedxml) 순서로 읽어 메타데이터(dc:title, creator, language, identifier, date, publisher)와 manifest, spine을 얻습니다. 목차는 EPUB3 nav와 EPUB2 NCX를 모두 지원합니다. href는 OPF 기준 POSIX 정규화 후 내부에 있는지 확인합니다.
- **본문:** spine의 XHTML을 선언된 인코딩으로 해독하고, 구조 변환기(`_SourceMarkdownConverter` 계열)로 제목·목록·표·코드·각주(`epub:type`)를 보존합니다. 이미지는 대체 텍스트와 참조만 남기고, ruby는 원문 그대로 둡니다(한계로 명시).
- **출력:** 장마다 `## [Chapter i] 제목`, `chapter_index`, `linear="no"` 표시를 둡니다. 합계 6M자를 넘으면 `partial`과 `chapters` 창으로 이어 읽습니다. 텍스트는 정규화하거나 교정하지 않습니다.

### 6.6 UI 연결

UI의 "문서 읽기" 화면에서 URL을 입력하거나 inbox 파일을 고르고, 쪽·장 범위 입력, 범위 이동, 범위 표시, 원본 해시, 품질 경고를 보여 줍니다.

### 6.7 HAL 실연동

- **검색 경로:** `hal.py`에 관련도 검색 경로를 추가합니다(`sort=score desc`, `start=0`, `files_only=False`, 커서 없음). 기존 수확 경로와 테스트는 유지합니다.
- **`scholarly.py`:**
  - `KNOWN_SOURCES`와 공급자 목록에 `hal`을 넣습니다.
  - `normalize_identifier`가 `hal:hal-…`과 `https://hal.science/<id>(vN)`을 받도록 하고, `_RESOLVE_SOURCES["hal"]`을 추가합니다.
  - `fileMain`은 `repository_pdf` 단계의 원문 후보로 넣습니다(robots 준수, 접근·재사용 미검증 표시 유지).
- **기본·분야 라우팅 편입은 하지 않습니다.** 순위 게이트가 필요하므로 선택 후속입니다. 라우팅 설명에는 "HAL은 `sources`로 지정"이라고 안내합니다.

### 6.8 `export_citations(items[1..50], format, resolve=True)`

- **메타데이터 우선순위:** 해석된 공급자 레코드 > 보관된 `bibliographic_source`(출처 정보 포함) > 페이지에서 추출한 값
  - 페이지 추출값만 있으면 `misc`·`online`으로 내보내고, 보고서에 `metadata_basis: page_extracted_unverified`를 표시합니다.
- **기존 보호 유지:** `identity_conflict`·`ambiguous_url`이면 `ambiguous`로 두고 서지를 합성하지 않습니다(PR #7의 보호 유지).
- **필드 생성 금지:** 연도만 아는데 월·일을 만들거나 저자를 추정하지 않습니다.
- **형식 규칙:** BibTeX(중괄호 이스케이프, UTF-8, 결정적 키와 a/b 접미), RIS(TY…ER), CSL-JSON(구조화 이름은 공급자가 줄 때만, 아니면 `literal`). 출력은 256 KiB 이하입니다.

### 6.9 `explore_citations(identifier, direction, limit≤50, cursor, year_from/to)`

- **방식:** OpenAlex 1단계입니다.
  - 참고문헌: 시드의 `referenced_works`를 50개 묶음으로 조회하고 원래 순서를 유지합니다.
  - 피인용: `cites:` 필터와 커서를 씁니다.
- **응답:** `reported_count`, `returned`, `next_cursor`, 그리고 "공급자 색인 기준·출판사 기탁 의존·비망라" 안내입니다. 기존 OpenAlex 키 경로(`providers/openalex.py:418`)를 재사용합니다.

### 6.10 분야 `auto`

알 수 없는 분야는 `auto`로 라우팅하고 `routing.requested_discipline`과 `routing.discipline_note`를 남깁니다. 유효한 입력의 결과는 바뀌지 않습니다.

### 6.11 실연동 전 공식 확인 목록(확인 날짜·URL·요약을 근거에 기록)

- **HAL:** 검색 API 매개변수(`sort`, `fl`, `fq`), 이용 원칙, hal.science 파일 경로의 robots
- **OpenAlex:** `cites:` 필터, `referenced_works`, 커서, 키·요금 정책(2026 기준)
- **doi.org:** 콘텐츠 협상(BibTeX·CSL) 이용 조건
- **Claude Code 문서:** 공식 도메인 근거, robots, llms.txt, Markdown 대체본, 이용 조건
- **버전형 문서 사이트:** robots, sitemap, 버전 경로 규칙
- **EPUB 실제 표본(선택):** 공개 도메인·CC0 배포처의 robots와 약관. 사용자 개인 파일은 쓰지 않습니다.

---

## 7. 파일 소유·의존성·검증

### 7.1 소유(충돌 방지: 작업자는 `service.py`와 `server.py`를 수정하지 않음)

| 담당 | 파일 |
| --- | --- |
| **부모(핵심)** | `desktop/**`; `server.py`(신원 증명, 도구 21개, REST·CLI, 지침 문구, 독점 바인딩); `service.py` 연결; `config.py`; `pyproject.toml`; `windows/setup.ps1`(`-AppShortcuts`); `.env.example`; `ci.yml`; `scripts/smoke_transports.py`, `smoke_desktop.py`, `e2e_web_ui.py`, `windows_icon_test.py`, `make_app_icon.py`; `tests/test_desktop_*.py`, `test_transports.py`; 문서 |
| **Sol H1 개발 문서** | `devdocs.py`, `devdocs_sites.json`, `markdown_source.py`, `network.py`(`FetchResult.headers` 허용 목록만), `tests/test_devdocs*.py`, `tests/fixtures/devdocs/`, `scripts/benchmark_devdocs.py`, `docs/benchmarks/devdocs-v1/` |
| **Sol H2 장문** | `documents.py`(창 함수), `epub.py`, `zip_safety.py`, `originals.py`, `archive.py`(`merge_document_window`만), `response_projection.py`(pages·chapters), `tests/test_longdoc_*.py`, `test_epub*.py`, 합성 EPUB 생성기 |
| **Sol H3 자료원** | `hal.py`, `scholarly.py`(HAL 등록·분야 auto), `citations_export.py`, `citation_graph.py`, `providers/openalex.py`(보조 함수), 관련 테스트와 fixture |

각 작업자는 공개 함수 시그니처, 오류 코드, 테스트, 연결 메모를 넘기고 부모가 연결합니다. fixture의 출처는 `tests/fixtures/NOTICE.md`에 적습니다. 제품은 어떤 모델 API도 자동 호출하지 않습니다.

### 7.2 의존 순서

- **Phase 0 →** P1(부모 데스크톱 핵심) ∥ H1 ∥ H2 ∥ H3
- **→** 부모 연결(도구, REST, CLI, UI 화면)
- **→** 실제 소량 대조
- **→** Windows 아이콘 검사
- **→** 최종 게이트

`network.py`(H1)와 `archive.py`(H2)는 서로 다른 작업자만 만지므로 충돌이 없습니다.

### 7.3 검사 행렬

| 계층 | 내용 | 실행 위치 |
| --- | --- | --- |
| 회귀 | 전체 pytest(Windows 로컬 0 skip, Ubuntu CI에서는 Windows 전용 검사만 skip하고 개수 기록), Ruff `src tests` + 변경 스크립트 | 로컬, CI |
| 합성 통합 | 가짜 fetcher로 개발 문서 사이트(Mintlify형 HTML + 400 KB 내장 JSON + 내비게이션, llms.txt 3,000링크, sitemap 색인 10개, robots 거부, 범위 밖 리디렉션); 900쪽 PDF 창·동시 병합·원본 재사용; EPUB 2·3과 악성 ZIP; HAL·OpenAlex·Crossref 응답; 내보내기 골든 | pytest |
| 실제 소량 대조 | §5.8 Claude 과제; 버전형 사이트 1질의; HAL 질의 3·해석 2; DOI 5건과 doi.org 대조; OpenAlex 시드 2; 보충 명세의 실제 336쪽 창 2개; (선택) 공개 EPUB 1권 | 부모, 별도 DB |
| 아이콘 기반 UI | `windows_icon_test.py`: 임시 프로젝트와 임시 바로가기 폴더에 설치 → `os.startfile(.lnk)` → 상태·포트·세션 소비 이벤트·로그 가림·동시 5회·점유 포트·강제 종료 후 재시작·종료 바로가기. 이어서 **실제 설치 바로가기**로 실제 프로젝트에서 읽기 전용 작업만 수행하고, 전후 8765 점유 상태를 기록하며, 앱은 종료합니다. | 부모, Windows |
| UI E2E | `e2e_web_ui.py`(Playwright, 선택 의존성, pytest 밖): 부트스트랩 → 검색 → 읽기 → 쪽 이동 → 문서 질의 → 내보내기 → 종료, 합성 백엔드 | 부모 |
| 기존 전송 | `smoke_transports.py`: 21개 도구, 증명 경로(Host·Origin), Bearer·Origin·로컬 파일·413, 네트워크 없는 신규 도구 호출(등록부 목록, 캐시 문서 질의, 보관 항목 내보내기) | 로컬, **CI 추가** |
| 데스크톱 스모크 | `smoke_desktop.py --open none --bootstrap-out <임시>`: 브라우저 역할을 httpx로 대신해 보안 검사 실행 | 로컬, CI(양 OS) |
| wheel·새 venv | CI 필수 자원에 `devdocs_sites.json`, `desktop/static/*`, `desktop/assets/app.ico`, gui-script 진입점 추가; 새 venv에 wheel 설치 후 데스크톱 스모크 | CI, 로컬 |

### 7.4 근거 등급(결과 문서의 열로 분리)

모든 결과는 다음 다섯 등급을 따로 적습니다. 정적 검사 통과나 HTTP 200을 품질 인증으로 쓰지 않습니다.

1. **찾은 메타데이터**
2. **확보한 본문**
3. **추출한 구조**(쪽·장·구간·코드·표)
4. **원문 대조**(독립 근거와 일치·불일치)
5. **과학적·내용 타당성**(이번에는 평가하지 않음)

---

## 8. 단계와 마일스톤

### Phase 0 — 기준과 고정(부모)

1. 브랜치와 base(`ad4287e`)를 확인합니다. `git worktree list`와 `git stash list`도 확인합니다(§2.4).
2. 8765·8766의 리스닝 여부를 OS 조회(`Get-NetTCPConnection`)로만 기록합니다. **HTTP 요청은 보내지 않습니다.**
3. 기준 코드에서 Ruff, pytest, 스모크를 실행해 이 환경의 기준 수치를 기록합니다(과거 기록인 2,331 pass를 대신 쓰지 않습니다).
4. `tmp/web-app-expansion-20261206/`을 만들고 이 계획을 저장합니다. §5.8 명세와 E1을 캡처하고 E2 위치와 해시를 기록해 고정 해시를 남깁니다.

### Phase 1 — 병렬 구현

- **부모:** `instance`·`host`·`session`·`proxy`·`logs`·`winapi`·바로가기, `server.py`의 증명 경로와 독점 바인딩, §4.9 보안 검사, 최소 UI(상태, 보관함 검색·읽기, 종료).
- **H1·H2·H3:** §7.1의 모듈과 단위 검사.
- **R1 검토 요청(데스크톱 보안 핵심):** 고정 SHA, 보안 검사 결과, `smoke_desktop`, 임시 바로가기 아이콘 검사, 한계를 보냅니다. P1/P2를 고친 뒤에 다음 단계로 갑니다.

### Phase 2 — 연결(부모)

- 도구 4개를 `TOOL_NAMES`·REST·CLI(`docs-map`, `docs-query`, `export-citations`, `explore-citations`, `--pages`·`--chapters`)에 연결하고, `pages`·`chapters` 인자를 추가합니다.
- MCP 지침과 도구 설명을 갱신하고, 도구 수 하드코딩을 정리합니다.
- UI 화면을 완성합니다: 학술(자료원 상태, HAL, 읽기, 내보내기, 탐색), 웹·공공·뉴스, 개발 문서, 문서 읽기(URL·inbox, 쪽·장), 보관함, 상태.

### Phase 3 — 실제 소량 대조(부모)

- §6.11의 공식 확인을 먼저 하고, §7.3의 실제 소량 대조를 별도 DB와 별도 출력으로 실행합니다.
- 공급자 장애, 인증 문제, robots 거부는 실패 원인별로 보존하고, 의미 있는 "결과 없음"과 섞지 않습니다.

### Phase 4 — Windows와 E2E(부모)

아이콘 검사(임시 환경 → 실제 설치), UI E2E, 새 venv wheel 검사를 실행합니다.

- **R2 검토 요청(기능 묶음 통합):** 고정 SHA, 전체 pytest·스모크, §5.8과 Phase 3 근거, 장문·EPUB 대조, 한계를 보냅니다. P1/P2를 고친 뒤 재검토합니다.

### Phase 5 — 문서와 최종 게이트(부모)

- **새 문서:**
  - `docs/WEB_APP.md`: 사용, 보안 모델, 8765 관계, 문제 해결
  - `docs/benchmarks/web-app-expansion-20261206.md`: 결과, 등급별 표, 한계
- **갱신 문서:** README(도구 21개, 앱, 개발 문서, 장문, EPUB, HAL, 내보내기·탐색, 한계), `CURRENT_STATE`(4항목), `MAINTENANCE`(증상표에 `desktop`, `devdocs`, `epub`, `originals`, 인용 추가), `IMPROVEMENT_PLAN`(웨이브 상태 §2.3 반영), `DEVELOPMENT`(데스크톱 검사와 스모크 CI), `CLOUD_CONNECTION`(앱과 8765, 신원 증명 경로 예외), `tests/fixtures/NOTICE.md`.
- **PR:** 만들기만 하고 **병합하지 않습니다.** "배포 시 서버 재시작과 ChatGPT Plugins Refresh 필요"를 명시합니다.
- **R3 최종 검토:** 고정 SHA와 전체 근거를 보냅니다. 확인된 P1/P2가 0이 되고 재검토를 승인받으면 완료입니다.

### Phase 6 — 선택: 8분과 표본 평가

대규모 평가를 할 때만 `configs/evaluation-agents.json`과 평가 계약에 따라 8개 분과 검토자를 유지합니다. 분과당 장문 창, 자료원·인용 과제 2–3개를 고정 SHA에서 수행합니다. 개발 단계의 협업 구성이며 제품 기능이 아닙니다. 의미적 인증으로 확대 해석하지 않습니다.

### 검토 패키지 형식(R1–R3 공통)

- `review-request.md`: 범위, 고정 SHA, 변경 파일 통계, 바뀐 동작
- `checks.json`: 명령, pass·skip·fail 수, 소요 시간
- 근거 JSON 경로
- **실제 한계와 미검증 항목**
- 열린 질문

**판정 기준:** P1은 보안 경계 위반, 보존 자료 손실, 거짓 성공 표시, 기존 보호 회귀입니다. P2는 필수 흐름의 오동작, 수용 근거 누락, 오해를 부르는 상태 표시입니다. P3은 다듬기입니다.

### 근거 경로(기존 `tmp/`·`docs/research/` 근거는 보존하고 덮어쓰지 않음)

`tmp/web-app-expansion-20261206/{baseline, r1-desktop, r2-capabilities, r3-final, live, windows-icon, e2e}/`

각 폴더에 `sha.txt`, 검사 요약, JSON 근거, 비밀값 검사 결과를 둡니다. 오래 남길 요약은 위 두 문서에만 짧게 적습니다.

### 운영 경계

- 운영 DB·`.env`·터널 설정은 변경하지 않습니다(스키마 변경 없음).
- 실제 프로젝트 아이콘 검사에서는 읽기 전용 작업만 합니다.
- 그때 8765가 비어 있어 앱이 바인딩했다면 근거에 기록하고, 검사 후 앱을 종료해 원래 상태로 되돌립니다.
- 바로가기 설치는 사용자가 이미 허가했으므로 그대로 진행합니다.

---

## 9. 미해결 질문과 조건부 중단

- **지금 사용자에게 물을 필수 질문은 없습니다.** 실행 경험, 포트 정책, 범위는 위에서 정했습니다.
- **다음 경우에만 멈추고 보고합니다.**
  1. Claude Code 공식 문서의 robots가 크롤러 UA의 문서 경로를 막는 경우. 우회하지 않고 `blocked_by_policy`로 기록합니다. 대체 공식 표현(llms.txt나 Markdown이 허용되는지)도 막혀 있으면 수용 과제를 어떻게 처리할지 사용자에게 묻습니다.
  2. HAL·OpenAlex·doi.org의 공식 조건이 계획한 사용을 허용하지 않는 경우. 해당 기능을 출시에서 빼고 보고합니다.
  3. 실제 프로젝트 검사 중 8765의 운영 서버나 터널에 영향을 줄 수밖에 없는 상황.
- **알려진 위험:**
  - 두 uvicorn 서버를 한 루프에서 운영하는 일: 종료 조정 검사 필요
  - ctypes COM 가상 함수 표 순서: 다시 읽어 검증하는 검사로 고정
  - 외부 구버전 서버와 공존할 때 요청 간격이 이중으로 계산되는 문제: 배너로 공개
  - 원본 보존으로 인한 디스크 증가: `doctor` 보고, 끄기 설정

---

## 부록 A. 신규·확장 도구 계약(요약)

```text
map_docs(site=None, root_url=None, filter="", limit=100, offset=0, ttl_hours=24)
query_docs(query, site=None, root_url=None, urls=None[≤10], max_pages=5[1..8],
           max_sections=6[1..10], max_chars_per_section=4000[500..12000], ttl_hours=24)
export_citations(items[1..50], format="bibtex"|"ris"|"csl_json", resolve=True)
explore_citations(identifier, direction="both"|"references"|"cited_by", limit=20[1..50],
                  cursor=None, year_from=None, year_to=None)
read_paper(..., pages=None)        parse_document(url_or_path, pages=None, chapters=None)
scrape_url(..., pages=None)  # PDF만     read_archive(..., pages=None, chapters=None)
search_literature / resolve_paper: sources에 "hal", 식별자 hal:… / hal.science URL
REST: /api/docs/map, /api/docs/query, /api/citations/export, /api/citations/explore
신원 증명(사전 인증 예외 1개): GET /.well-known/local-research-crawler/instance?nonce=
데스크톱: python -m local_crawler.desktop launch|stop|status|install-shortcuts|uninstall-shortcuts
          [--project-dir] [--ui-port] [--backend-port] [--open default|none] [--bootstrap-out(검사 전용)]
```

공통 응답 규칙: 부분 성공은 `status`와 `coverage`로 명시합니다. 출처 정보(URL, 최종 URL, 취득 시각, 해시)를 항상 포함하고, 응답 예산을 지키며, 오류는 `_safe_error` 수준으로 가립니다.