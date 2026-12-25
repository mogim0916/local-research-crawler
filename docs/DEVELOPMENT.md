# 개발 안내

## 구조

| 경로 | 역할 |
| --- | --- |
| `src/local_crawler/server.py` | CLI, MCP STDIO, 인증 HTTP 진입점 |
| `service.py` | 검색·추출·보관 흐름 |
| `network.py` | 공개 주소 검증, 리디렉션, robots, 크기·속도 제한 |
| `scholarly.py`, `providers/` | 학술 색인 검색과 식별자 확인 |
| `devdocs.py`, `markdown_source.py`, `devdocs_sites.json` | 범위 안의 개발 문서 탐색·구간 검색·출처·버전 |
| `extraction.py`, `source_*.py`, `jats.py`, `documents.py` | 본문·구조 추출 |
| `epub.py`, `xml_package.py`, `originals.py` | EPUB 장·ZIP/XML 보호(모든 ZIP 문서 공용)·불변 원본 보존 |
| `hwpx.py`, `docc.py`, `document_types.py`, `site_navigation.py`, `admissions.py` | 제한 HWPX·공개 Apple DocC·첨부 형식·명시 이동·입학 표지 관찰 |
| `citations_export.py`, `citation_graph.py` | 서지 내보내기·OpenAlex 1단계 탐색 |
| `archive.py`, `response_projection.py` | SQLite FTS5 보관, 응답 구간 제한 |
| `desktop/` | Windows 바로가기, 앱 수명주기, 별도 UI·고정 프록시·세션·로그 |
| `sources.json`, `reviewed_extractions.json` | 패키지에 포함하는 자료원·검토 판정 |
| `scripts/` | 수집·원문 대조·오프라인 재처리·검증용 개발 도구 |
| `tests/` | 합성 입력 및 작은 fixture 기반 회귀 |

실행 설정은 현재 작업 디렉터리의 `.env`만 읽는다. CLI의 `--project-dir`로 작업 디렉터리를 지정할 수 있다. 새로운 clone에는 개인 보관함이나 계정 인증값이 없다.

## 설치와 검사

Python 3.11–3.13의 가상환경에서 저장소 루트를 기준으로 실행한다.

```text
python -m pip install -e ".[dev]"
python -m local_crawler doctor
python -m local_crawler sources --limit 3
python -m ruff check src tests
python -m pytest -q
python -m pip wheel --no-deps . -w dist
```

Windows 초기 설치는 `windows/setup.ps1`와 `requirements-windows.lock`을 사용한다. Linux/macOS는 `pyproject.toml`로 설치하며 Windows lock을 사용하지 않는다.

CI는 비밀값과 대량 코퍼스 없는 새 checkout에서 Windows·Ubuntu / Python 3.12를 검사하도록 구성되어 있다. pytest·Ruff 외에 STDIO/HTTP 전송과 격리 데스크톱 스모크를 실행하며, wheel을 새 가상환경에 설치해 데스크톱 스모크를 실행한다. 설정된 작업과 실제 해당 커밋의 CI 성공은 구별한다. CI 통과는 다른 Python 버전 전체나 모든 사이트 접근을 검증했다는 뜻은 아니다.

wheel에는 `sources.json`, `reviewed_extractions.json`, `devdocs_sites.json`, `desktop/static/`의 HTML·JS·CSS, `desktop/assets/app.ico`와 GUI 진입점 `local-crawler-app`이 포함되어야 한다. Windows 바로가기는 프로젝트의 `.venv/Scripts/pythonw.exe -X utf8 -m local_crawler.desktop`을 사용한다.

일부 실제 원문 회귀는 개발 PC의 `data/research-expansion/`에 의존한다. 해당 자료가 없는 clone에서는 이유를 표시하고 skip한다. 코드가 필요로 하는 합성 fixture와 `docs/research/expansion/optimization/concentration-family-taxonomy.json`은 Git에 포함한다. 실제 자료를 일부만 반입하면 연관된 증거 파일이 없어 실패할 수 있으므로 코퍼스 재현은 일관된 별도 snapshot에서 수행한다.

기관 사이트의 명시적 실측은 `scripts/verify_institutional_coverage.py --spec docs/benchmarks/institutional-coverage-20261208/spec.json --output tmp/<새폴더>`로 실행한다. `.env`를 읽지 않고 격리 DB·요청/용량 상한을 사용하며 일반 설치 검사에는 포함하지 않는다. `scripts/replay_institutional_coverage.py --captured <보존실측폴더> --spec <spec> --output tmp/<새폴더>`는 기본 네트워크0회다. 보존 폴더를 여러 번 지정할 수 있으며, `--allow-new-native`는 없는 URL만 별도 예산으로 새 취득하므로 명시적으로 사용할 때만 켠다. 원문·구간 해시 일치와 의미·학년도·최신판 판정을 구별한다.

## 연결 검사

`doctor`와 `sources`는 네트워크 없이 설정과 패키지 자료원을 확인한다. HTTP는 최소 32자 이상의 유효한 `MCP_BEARER_TOKEN`을 요구한다.

`windows/check-http.ps1`은 인증 거절·정상 호출, MCP 도구 목록, **기존 보관 본문**을 확인한다. 빈 보관함에서는 `archive_missing` 또는 `archive_has_no_public_body`가 나올 수 있다. 이 검사는 문서를 한 건 수집하거나 일관된 보관함을 반입한 뒤 사용한다. 이 검사만으로 클라우드 연결을 검증하지 않는다.

도구나 전송 경로를 바꾸면 다음을 확인한다. 근거 경로는 실행마다 새로 정해 이전 실패·성공 기록을 보존한다.

```text
python -m pytest -q tests/test_transports.py tests/test_expansion_interfaces.py
python -m pytest -q tests/test_research_hanbit_workflow.py tests/test_archive_content_identity.py tests/test_visual_source.py
node --test services/pc-lock-coordinator/core.test.mjs services/pc-lock-coordinator/archive.test.mjs tests/desktop-transfer.test.cjs tests/desktop-archive.test.cjs tests/desktop-read-attempts.test.cjs
python scripts/smoke_transports.py --output tmp/new-transport-run/receipt.json
python scripts/smoke_desktop.py --evidence-dir tmp/new-desktop-run
```

전송 스모크는 임시 프로젝트의 합성 DB로 **26개 도구** 목록과 등록부·캐시 문서 질의·`resolve=False` 인용 내보내기·`read_source_image`의 성공 및 거절 응답을 확인한다. 보관 PDF 쪽의 MCP 픽셀, 일괄 읽기와 경로 필터, HTML 선택 필드도 합성 자료로 검사한다. 고정 지문은 [공개 웹 읽기 평가](benchmarks/PUBLIC_READING.md)를 따른다. Bearer·Origin·로컬 경로·64 KiB 요청 제한과 신원 증명 Host/Origin 보호도 확인한다. 외부 사이트와 키 준비 상태에 의존하지 않는다. 데스크톱 스모크는 실제 루프백 포트와 별도 상태 폴더를 쓰며 운영 서버·보관함을 대상으로 실행하지 않는다. 신원 증명은 빌드 해시를 포함하므로 다른 작업자의 제품 소스 수정이 멈춘 시점에 실행한다.

## 아이콘·브라우저 검증

Windows에서는 아래 첫 명령으로 격리 폴더의 실제 Shell 링크를 실행해 시작·중복 실행·종료를 확인한다. 사용자 바탕화면의 실제 설치 검사는 그 뒤 별도로 수행하며 운영 8765의 전후 상태와 읽기 전용 작업 범위를 남긴다. 점유된 운영 서버를 검사 편의상 중지하지 않는다.

```text
python scripts/windows_icon_test.py --evidence-dir tmp/new-icon-run
python scripts/e2e_web_ui.py --evidence-dir tmp/new-browser-run
```

`e2e_web_ui.py`는 격리 프로젝트·합성 fetcher·실제 앱을 준비하고 기본 브라우저를 연다. 화면 검사를 자동 완료했다고 판정하는 도구는 아니다. 생성된 `instructions.json`에 따라 실제 브라우저에서 세션 교환·주소의 시작 코드 제거·보관함·인용 내보내기·개발 문서 구간·PDF 쪽 재추출·EPUB 장·종료를 조작하고 관찰 근거를 별도로 남긴다. `--open none`은 브라우저를 열지 않고 준비만 한다. 생성된 시작 URL·세션 값은 공개 보고서에 넣지 않는다.

브라우저 시나리오의 원문은 합성이다. 실제 네트워크 수용 과제는 [확장 실행 계획](WEB_APP_EXPANSION_PLAN.md)의 고정 질의·별도 DB·공식 접근 조건에 따라 따로 수행한다. 문서 수·HTTP 200·문자 해시 일치를 내용의 과학적 타당성으로 확대하지 않는다. 사용법·설정과 이어 읽기 응답 계약은 [웹 앱 안내](WEB_APP.md)를 따른다.

## 추출 품질 변경

1. 원문과 추출 결과를 비교해 재현 가능한 차이를 확인한다.
2. 필요한 구조를 담은 작은 합성 입력이나 출처가 명확한 최소 fixture를 만든다.
3. 특정 저장 문장을 덮어쓰기보다 파서의 일반 규칙을 수정한다.
4. 해당 회귀와 관련 검사를 실행한다. 네트워크 성공, 본문 확보, 의미·시각 품질 판정을 구별한다.
5. 실제 코퍼스 재처리가 필요하면 별도 출력 디렉터리와 revision을 만들고 기존 원문·판정을 보존한다.

`reviewed_extractions.json`은 URL과 Markdown SHA256이 일치하는 추출물에 한정해 경고·보류 판정을 적용한다. 새 문서의 품질 인증이나 원문 텍스트 교정 기능이 아니다. 패키지 자원에는 과거 개인화·검토 provenance가 남아 있으며 외부 공개 전에는 별도로 검토해야 한다.

## 수집 실험과 자료 관리

`scripts/collect_expansion_corpus.py` 등은 대량 네트워크 호출과 로컬 기록을 만들 수 있는 개발 도구다. clone 직후의 일반 설치·검증 과정에 포함하지 않는다. 각 명령의 `--help`, 입력 manifest, 출력 경로, 요청 제한과 중단 조건을 먼저 확인한다. 기존 증거를 대상으로 재처리 기본 명령을 실행하지 않는다.

개발 원본·보관 DB·실험 산출물은 Git에서 제외하며 작은 정책 taxonomy와 평가 계약만 예외로 포함한다. `.env`, 키, 터널 인증값을 코드·로그·PR에 넣지 않는다. 새 fixture의 출처와 변형 범위는 [fixture NOTICE](../tests/fixtures/NOTICE.md)에 기록한다.

코드 수정 후에는 [기여와 리뷰 안내](../CONTRIBUTING.md)에 따라 브랜치에서 PR을 만든다. 필요한 검사만 실행하고 이미 통과한 대량 코퍼스 검증을 단순 문서 변경 때문에 반복하지 않는다.
