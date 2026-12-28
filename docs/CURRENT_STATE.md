# 현재 상태

**2026-12-28 KST 갱신**. 필요한 과거 근거만 아래 경로에서 추가로 읽는다.

## 2026-12-28 설치한 앱을 이 PC 전용으로 쓰기 (브랜치 `feat/this-pc-only`)

- 설치한 앱은 여러 PC가 번갈아 쓰는 방식으로만 돌아서, 뒤에서 오래 도는 기능을 모두 막고 있었다. `CRAWLER_APP_SHARING=off`이면 실행 권한을 묻지 않고 사이트 전체 수집, `/v2`, 예약된 변경 확인, 여러 번에 나눈 페이지 조작을 모두 쓴다. 기본값은 지금까지와 같은 `on`이다. 사용법은 [설치 안내](WINDOWS_INSTALL.md#사용-방식-고르기)에 있다.
- **시작** — `open_archive`는 기존 DB의 헤더와 자료 표를 확인한다. 잠금은 약 10초까지 기다리고 롤백이 필요할 때만 SQLite가 쓰기 모드로 복구한다. 동기화 기록 없이 `archive/versions`에 보관함만 남아 있으면 새 DB를 만들지 않는다. 전용 모드에서는 `--archive-seed`를 무시한다.
- **공유 모드** — 최초 게시 때 최종 사본에도 자료가 있는지 확인한다. `pending`과 `publishing` 모두 서버와 대조해 확정된 작업은 반영하고 끊긴 전송은 재개한다. 충돌 때 사용자가 고른 판본은 뉴스 기록만 있어도 그대로 게시한다.
- **전용 백업** — 모르는 판본을 덮어쓰거나 기존 자료를 빈 사본으로 바꾸지 않는다. 이전 manifest가 없으면 서버 사본을 받아 검증한다. 대조하지 못하면 전체 사본을 만들고 예전 원본이 빠질 수 있다고 알린다. 복사 중 원본이 사라지면 최대 두 번 더 시도하며 빠진 수를 알린다. 연결 오류·429·5xx 때 반복할 수 있는 요청은 약 2분까지 재시도한다. 409 본문이 오지 않으면 다시 보내지 않는다.
- **전용 복구** — 서버가 확정한 사본은 동기화 기록 쓰기가 실패해도 저장으로 표시하고 권한을 반납한다. 다음 시작이나 백업 때 기록을 맞추되 이전 사본 확인만으로 새 백업을 성공으로 표시하지 않는다. 재시작 때 권한 상태로 저장을 추정하지 않는다. 반납 실패 시 약 1분·5분·15분 간격으로, 이후 매시간 게시 없이 재시도한다. 권한 요청에 응답이 없었다면 반납에 성공해도 약 1분 뒤나 다음 시작 때 한 번 더 권한을 받아 돌려준다. 새 백업은 진행 중인 반납을 기다린다. 종료 때는 잠시 기다리고 미확인 권한의 증명을 남긴다.
- **모델 비용** — `ModelLedger.reserve`는 다른 프로세스가 장부에 쓰고 있으면 호출 기한 안에서 최대 약 10초까지 쓰기 잠금을 기다린다. `BEGIN IMMEDIATE`에서 일찍 반환된 `SQLITE_BUSY`만 다시 시도한다.
- **정리** — `LibraryStore.cleanup`은 설정한 보관함과 활성 보관함, 게시 대기 중인 작업을 보존한다. 새 사본을 만들기 전에 남은 임시 사본과 참조 없는 작업 암호문을 정리한다.
- **ChatGPT 연결** — 전용 모드는 터널을 시작할 때마다 `/mcp` 전용 키를 새로 만든다. `DesktopHost._maintain_tunnel`은 약 30초마다 준비 상태를 확인하고 세 번 연속 준비되지 않으면 연결을 다시 시작한다. 앱을 닫을 때 터널 종료도 잠시 기다린다. 보관함 열쇠는 로그에서 가린다.
- **로그인 위치:** 로그인 상태는 보관함 판본이 아니라 작업 폴더의 `data`에 둔다. 두 방식에서 위치가 같다.
- 앱을 닫을 때 취소한 작업이 쓰던 데이터베이스까지 닫습니다. Windows에서 자체 검사 폴더를 지우거나 이전 보관함의 이름을 바꿀 때 파일이 사용 중으로 남는 문제를 고쳤습니다(`tests/test_sqlite_lifetimes.py`, `tests/test_desktop_backup.py`).
- 합성 자료로 전용 백업부터 새 PC의 공유 복원과 원본·검색 대조까지 확인했다(`tests/test_desktop_recovery.py`, `tests/test_desktop_backup.py`). 데스크톱·보관함·관리 실행·모델·SQLite 수명 검사 45개 파일에서 1,009건 통과, Windows 사용자 보호(DPAPI) 관련 34건 실패, 심볼릭 링크 6건 건너뜀이다. 실패한 34건은 메모리 대역에서 통과했다. 화면 검사 11건과 `test_processes_share_one_limit` 30회가 통과했다. 실제 Windows 계정과 배포 터널은 재확인이 필요하다.

## 2026-12-28 설치한 앱에서 찾은 결함 두 건 (브랜치 `fix/archive-new-document-kinds`)

- 새 앱을 실제로 설치한 뒤 공유 보관함의 저장을 시험하다 찾았다. 최종 회귀 검사에는 새 문서 종류를 넣은 저장 시험과 PC를 번갈아 쓰는 시험이 없었다.
- **문서 종류:** 3단계에서 더한 문서(HWP, 스프레드시트, 이미지 등 확장자 34개)의 원본이 하나라도 보관되면 앱을 종료할 때 공유 보관함을 저장하지 못했다. 이제 원본 저장소가 아는 종류를 모두 저장하고 복원한다(`archive_bundle.py`의 `_ORIGINAL`). 암호를 정해 내보내는 파일도 같은 규칙을 쓴다.
- **이 PC의 기록:** 다른 PC가 저장한 판본을 받으면 변경 확인 목록, 비교용 사본, 모델 비용 기록, 조사 기록이 앱에서 보이지 않았다. 하루 모델 비용 한도도 0에서 다시 시작했다. 이제 보관함 폴더와 상관없이 작업 폴더의 `data`에 둔다(`Settings.local_dir`).
- **구버전과 함께 쓰기:** 구버전 앱은 새 문서 종류가 든 판본을 받지 않고 시작을 멈춘다. 자기 자료는 그대로 두며, 새 버전으로 바꾸면 이어서 열린다.
- 시험은 `tests/test_archive_bundle.py`, `tests/test_archive_sync.py`, `tests/test_archive_host.py`에 있다. 앱에서 되지 않는 기능은 [설치 안내](WINDOWS_INSTALL.md#사용-방식-고르기)에 모았다.

## 2026-12-27 최종 회귀 검사 (브랜치 `fix/final-regression`)

- 1~6단계를 모두 합친 `main`을 1단계·시작 시점과 비교하고, 잃은 본문을 찾아 고쳤다. 수치와 판정은 [로드맵](ROADMAP.md#최종-회귀-검사)에 있다.
- **본문 고르기:** 이어지는 `<article>`을 끝까지 읽고(`html_select.py`의 `_later_parts`, `html_regions.py`의 `_continued`), 토론이 본문이면 댓글을 남기고, 글이 든 버튼은 글로 옮긴다(`html_state.py`가 표시하고 `extraction.py`가 바꾼다). 이름 뒤에 번호가 붙은 상자는 메뉴로 보지 않는다. 시험은 `tests/test_lost_passages.py`에 있다.
- **PDF:** 자기 글자 모양이나 작은 그림 위에 놓인 투명한 글자는 보이는 글이다(`pdf_layout.py`의 `_pictured_lines`). 그 밖의 투명한 글자는 지금까지처럼 숨긴 글로 다룬다.
- **접속:** `http` 주소가 전혀 답하지 않으면 `https`로 한 번 시도한다. 한 글자라도 답이 오면 바꾸지 않는다. `SafeFetcher._chain`의 `kind`가 쪽 읽기, robots.txt 읽기, 규칙 확인을 구분하고, `check_robots`는 실제로 열어도 되는 주소를 돌려준다. 시험은 `tests/test_network_upgrade.py`와 `tests/test_network_robots.py`에 있다.
- **확인 화면:** 사람인지 묻는 화면을 본문으로 저장하던 결함을 고쳤다. 규칙은 `html_visibility.py`의 `_check_interstitial`(저장 직전, 정적·브라우저 공통)과 `browser.py`의 `detect_challenge`(브라우저를 멈출 때)에 있다. 정적 응답에 글이 없고 브라우저에서 확인 화면이나 로그인 화면을 만나면 그 이유를 그대로 알린다(`page_scrape.py`의 `maybe_render`).
- **판정:** 실제 1,000건에서 본문을 읽은 쪽은 650건으로 Firecrawl Local(676건)에 못 미친다. 정책상 읽지 않는 쪽을 빼면 650건 대 643건이다. 처음 보는 124쪽의 눈가림 비교는 48승 49패 27무로 사실상 대등하지만 기준에는 한 쪽 모자란다.
- **검사:** 전체 시험 18,968건 통과, 69건 건너뜀, 예상된 실패 1건. 새 환경에 설치한 프로그램으로 MCP·REST·v2·명령창·앱과 공식 SDK 35건을 확인했다.
- **Windows 앱:** 묶음에 브라우저와 글자 인식을 골라 넣을 수 있다(`scripts/build_windows_portable.py --extra browser --extra ocr`). 정식 빌드가 자체 검사 48항목을 통과했다. 설치된 앱은 바꾸지 않았고, 관리 터널 연결은 새 묶음으로 확인하지 않았다.
- 30일 실사용, 실제 계정 로그인, 검색 공급자 키, 운영 설치판 반영은 사용자가 할 일로 남는다.

## 2026-12-27 6단계 심층 조사·검색·전환 도구 (브랜치 `feat/stage6-research`)

- [심층 조사](../README.md#여러-자료를-대조하는-심층-조사)를 MCP `deep_research`, 인증 REST `POST /api/deep-research`, v2 `agent`와 주소 없는 `extract`, 명령창 `deep-research`, Windows 앱의 웹 탐구에 연결했다. MCP 도구는 35개다. 모델은 기본으로 꺼져 있고, 켜지 않으면 관련 구절만 보여 준다.
- **읽는 순서:** `deep_research.py`(흐름과 한도) → `research_steps.py`(모델에게 묻는 단계) → `research_pages.py`(한 쪽을 읽고 보관하고 인용할 줄 고르기) → `value_check.py`(숫자·날짜·지시문 대조). 진행 중인 조사와 v2 작업은 `agent_runs.py`에 있다.
- **판정:** 실제 웹 40건에서 주장 지지율 95.9%(기준 90%), 읽지 않은 자료의 인용 0건으로 기준을 달성했다. 필요한 내용을 모두 담아 끝낸 과제는 17건(42.5%)이다. 완료로 표시된 답도 빠진 내용이 없는지 확인해야 한다. 수치와 측정 방법은 [로드맵](ROADMAP.md#6단계)에 있다.
- 무료 검색은 모든 언어에서 Yahoo·Startpage·Wikipedia에만 묻는다. 응답하지 않는 엔진 때문에 영어 검색이 시간 제한에 걸리던 문제가 없어졌다.
- [Naver·Kakao·Brave](SEARCH_PROVIDERS.md)는 키를 설정했을 때만 쓴다. 형식은 공식 문서와 대조했지만 실제 키로 부르지는 않았다. 모델 비용 한도로는 검색 요금을 막을 수 없다.
- [전환 안내](FIRECRAWL_MIGRATION.md), 설치 점검 `migration-check`, 직접 적는 사용 장부 `usage-ledger`를 추가했다. 장부는 자동으로 기록하지 않는다.
- 페이지가 스스로 부르는 스크립트와 데이터에는 robots.txt를 적용하지 않는 것이 기본이다. 적용하려면 `CRAWLER_BROWSER_ROBOTS=all`로 설정한다.
- 화면 밖으로 밀어 두거나 크기를 0으로 만들어 숨긴 글은 본문과 조사 근거에서 뺀다. 조사 도중에 인용이 제한된 것을 알게 된 저장본도 인용에서 제외한다.
- 취소한 변경 확인이 뒤늦게 추출을 시작하거나 기록을 저장하던 문제를 고쳤다.
- 30일 실사용, 실제 계정 로그인, 검색 공급자 키, 운영 설치판 반영은 사용자가 할 일로 남는다.

## 2026-12-27 5단계 화면 조작·로그인·변경 확인 (브랜치 `feat/stage5-actions-sign-in-watch`)

- 공개 화면을 이어 보는 `interact_page`와 변경 확인을 관리하는 `manage_monitors`를 추가했다. MCP 도구는 총 34개다. 사용법은 [README](../README.md#공개-페이지를-이어-보기), 기준과 측정 결과는 [로드맵](ROADMAP.md#5단계)에 있다.
- `/v2/scrape`에서 `actions`와 `changeTracking`을 지원한다. 화면 작업과 변경 비교는 따로 요청한다. `/v2/browser`, `/v2/interact`, `/v2/scrape/{id}/interact`는 JSON으로 지정한 화면 작업만 받는다. 세션을 다른 프로그램이 제어할 주소는 제공하지 않는다. `/v2/monitor`의 여덟 경로와 인증 REST, MCP, 앱은 같은 서버의 공개 설정과 확인 기록을 공유한다.
- 앱의 **로그인해서 읽기**와 터미널의 `login`만 이 PC의 로그인 상태에 접근한다. 계정 정보와 본문은 일반 보관함으로 이동하지 않는다. 세션 정보는 Windows 계정으로 보호하며 다른 PC에 복사할 대상에서 제외한다. 로그인한 본문에서는 세션 값과 주소의 인증값을 가린다. 다시 로그인이 필요한 화면은 안내와 함께 보여 주고 프로필을 갱신하지 않는다.
- 변경이 보이면 몇 초 뒤 한 번 더 읽어 저절로 달라지는 부분을 가려낸다. 조회수 같은 관심 수치, 상대 시각, 방문 식별자, 같은 사이트의 다른 글로 가는 링크는 빼고 비교한다. 모의 시험에서 거짓 알림이 9%라 기준(2%)에는 **미달**이다. 처음 보는 실제 페이지에서는 1.8%였다.
- 시간대를 생략하면 앱·CLI·MCP·내부 API는 이 PC의 시간대, v2는 UTC를 쓴다. 이를 위해 `tzlocal`(MIT)과 Windows용 시간대 자료 `tzdata`(Apache-2.0)를 의존성에 추가했다.
- 일반 서버는 시작할 때 예약을 재개하고 종료할 때 진행 중인 확인을 정리한다. 절전 중 여러 번 놓친 확인은 한 번으로 합친다. 공유 실행 모드에서는 자동 확인과 오래 열어 두는 공개 탭을 끈다. 외부 알림에 필요한 별도 헤더는 재시작 뒤 다시 지정한다.
- 실제 사용자 계정의 로그인과 Windows 알림 전달은 확인하지 않았다. 제품 설정과 설치된 앱은 변경하지 않았다.

## 2026-12-26 4단계 구조화 추출 (브랜치 `feat/stage4-extraction`)

- v2의 다섯 추출 형식, `/v2/extract`, MCP `extract_data`(도구 총 32개), CLI `extract`가 같은 근거 검사를 쓴다. 기본 모델은 꺼져 있다. 설정·지원 범위는 [README](../README.md#근거가-있는-값-추출하기), 저장과 복구는 [유지보수 안내](MAINTENANCE.md)에 있다.
- 페이지 본문이 같아도 추출에 필요한 구조화 자료가 다르면 두 페이지를 모두 남긴다. 비공개·접근 제한 구역의 정보는 추출 요청과 응답에서 제외한다. 일반 페이지 본문 해시와 기존 작업 파일 형식은 그대로다.
- 합성 자료와 로컬 모델 대역으로 HTTP·강제 종료 후 복구·CLI·MCP를 검사했다. 공식 SDK 추출 9건과 로컬 업로드·형식 6건, 실제 전송(stdio·HTTP, 도구 32개)을 확인했다. 공개 페이지 최종 측정과 비용은 [로드맵](ROADMAP.md#4단계)에 별도로 기록한다.
- 하루 한도에 도달한 작업은 다른 페이지에서 준비 중이던 모델 호출도 새로 시작하지 않는다. 이미 모델이 받은 요청은 끝날 수 있다. 잘못 저장된 추출 요청을 만나면 그 작업에만 실패를 표시하고 다른 작업은 재개한다.
- 채점기는 목록 순서를 맞춘 뒤 정답과 일치한 값만 근거 누락 집계에서 뺀다. 본문·제목·구조화 자료와 대조하는 검사와 페이지 속 지시문 검사는 각각 유지한다.
- 네트워크·문서, HTML, 표·그림 공개 범위, 데스크톱 실행 잠금과 연결에서 순환 참조 다섯 묶음을 정리했다. 남은 한국어·질의 처리 모듈 15개는 6단계 대상이다.
- Windows에서 469개 검사 파일을 5묶음으로 나눠 함께 실행했다. 17,229건 통과, 68건 건너뜀, 기존 예상 실패 1건이다. PC 부하로 제한 시간을 넘긴 9건은 단독으로 다시 실행해 모두 통과했다. 웹 앱의 자바스크립트 검사 60건, 전송 검사(stdio·HTTP, 도구 32개), 공식 SDK 검사 27건과 Ruff도 통과했다.

## 2026-12-25 3단계 문서 읽기와 글자 인식 (브랜치 `feat/stage3-documents`)

- **추가:** HWP, DOC, PPT, XLS·XLSX·XLSB, ODT·ODS·ODP, PPTX, RTF, CSV·TSV, 이미지 읽기. 한국어·영어 글자 인식(선택 설치 `ocr`). PDF는 글자의 좌표로 단, 제목, 표를 다시 짠다. 읽을 수 있는 형식은 [README](../README.md#읽을-수-있는-문서)에 있다.
- **구조:** 형식마다 `parse(bytes) -> dict` 하나이며 목록은 `document_formats.py`에만 있다. 공용 부품은 `document_base.py`(결과와 한도), `xml_package.py`(ZIP·XML 보호), `ole_file.py`(옛 오피스 파일), `native_process.py`(PDFium과 OCR을 돌리는 별도 프로세스)다. PDF는 `documents.py` → `pdf_pages.py`(쪽마다 알맞은 방법 고르기) → `pdf_layout.py`·`ocr*.py` 순서다.
- **판정:** 기준 4개의 수치는 [로드맵](ROADMAP.md)의 3단계에 있다.
- **검사:** 로컬 전체 테스트 16,889건 통과, 68건 건너뜀. 이 가운데 2건은 함께 돌릴 때 시간 제한에 걸려 따로 다시 돌려 통과했다. 화면 코드 테스트 60건, 실제 글자 인식으로 돌린 테스트 205건, 실제 전송(stdio·HTTP)과 데스크톱 앱 확인, 공식 Firecrawl SDK 19개 항목 통과. 설치용 앱은 시험 빌드의 자체 검사를 통과했다(공식 터널 파일은 대역을 써서 확인하지 못했다).
- **다음:** 4단계 구조화 추출(브랜치 `feat/stage4-extraction`).

## 2026-12-24 2.5단계 리팩터링 (브랜치 `refactor/root-causes`)

- **바꾼 것:** 페이지를 얻고, 해석하고, 고르고, 쓰고, 저장하는 길을 하나로 모았다. 잘못된 전제와 고친 방식, 전후 수치는 [로드맵](ROADMAP.md)의 2.5단계에 있다.
- **읽는 순서:** `acquire.py`(응답과 형식) → `page_source.py`(한 번만 해석) → `extraction.py`·`html_select.py`(본문 고르기) → `html_render.py`(Markdown) → `page_scrape.py`(설명·저장). 사이트맵은 `site_map_reader.py`, 요청 예산은 `read_budget.py`, 문서 형식은 `document_formats.py`에만 있다.
- **달라진 동작:** 제목이 없는 일반 텍스트는 주소 전체 대신 파일 이름을 제목으로 쓴다(`url_filename_fallback`). v2의 `includeFrames`, `storeInCache=false`를 지원한다. v2 선택자의 `:has()`, `:hover` 같은 의사 클래스는 400으로 답한다.
- **판정:** 기준 7개 가운데 5개 통과, 링크와 큰 페이지 응답 시간은 **미달**.
- **검사:** 로컬 전체 테스트 16,148건 통과, 66건 건너뜀. 이 가운데 1건은 함께 돌릴 때 시간 제한(15초)에 걸려 따로 다시 돌려 통과했다. 화면 코드 테스트 58건, `smoke_transports`, `smoke_desktop` 통과.
- **다음:** 3단계 문서 읽기와 한국어 OCR(브랜치 `feat/stage3-documents`).

## 2026-12-23 2단계 사이트 크롤과 v2 호환 API (브랜치 `feat/stage2-site-crawl`)

- **추가:** 이어 할 수 있는 크롤 작업(`crawl_engine.py`, `job_store.py`의 `jobs.db`), 사이트맵 읽기, 중복·함정 판별, 증분 재수집, `/v2` 호환 API와 웹훅, 크롤 도구 4개(모두 31개), CLI `crawl start`, 웹 앱의 사이트 수집 화면.
- **판정:** 1만 쪽 크롤을 다섯 번 강제 종료해도 누락·중복 0건. 공식 SDK는 주소와 키만 바꿔 핵심 호출 11개를 통과. 발견 URL 비교 수치는 [로드맵](ROADMAP.md)에 있다.
- **함께 고친 것:** DNS64 네트워크에서 IPv4 전용 사이트를 모두 비공인 주소로 막던 문제(`network.connectable_addresses`), 큰 사이트맵이 서버를 멈추던 문제(`CrawlEngine.discover`).
- **알려진 빈틈:** 사이트맵과 지도 만들기가 느리다(파일을 하나씩, 호스트마다 1초 간격). 재시작하면 진행 중이던 작업의 웹훅은 다시 붙지 않는다. `&`를 이스케이프하지 않은 사이트맵은 그 자리에서 멈춘다.
- **다음:** 3단계 전에 여러 번 덧댄 코드의 잘못된 전제를 고치는 리팩터링(브랜치 `refactor/root-causes`).

## 2026-12-23 1단계 페이지 읽기 (브랜치 `feat/stage1-page-reader`)

- **목표와 단계:** Firecrawl 완전 대체. 전체 계획과 수치는 [로드맵](ROADMAP.md)에 있다.
- **추가:** 설치된 Chrome으로 읽기(`auto`·`dynamic`), 연결을 공인 주소로 제한하는 프록시, `capture_page`(도구 27개), 첫 화면·배치용 표·아이콘 처리, JSON·XML·CSV 원문, 읽기 한 번 동안만 쓰는 쿠키, gzip, 중간 인증서 보완, 선택 설정 `CRAWLER_CONTACT`.
- **판정:** 안전 기준 통과, Firecrawl Local 비교는 **미달**(1,000건 본문 642 대 682, 눈가림 57승 93패 50무). 브라우저 기본값은 `off`다.
- **검사:** 전체 자동 검사 약 14,180건 통과, CI 통과, `smoke_transports`·`smoke_desktop` 통과.
- **다음:** 2단계(사이트 크롤과 v2 호환 API). 1단계에서 진 이유 목록도 이어서 고친다.

## 2026-12-22 Wave 1–4 자율 분할 개발 (A 완료 후 B·C·D1·D2·E2·W3 통합, 브랜치 `codex/archive-busy-guidance`, 기준 `e575e8a`)

- **변경(미커밋 로컬 패치, 외부 푸시·병합·배포·운영 DB/터널 미접근):**
  - **B(평가기·판정표 v2):** `korean-evidence-audit-v2.tsv`(158행, v1 75행 보존)·`korean-evidence-contrast-v2.json`(19건) 추가. `scripts/_korean_grounding.py`, `_korean_audit.py`, `_korean_replay.py`, `eval_korean_evidence.py`, `eval_korean_quotations.py`에 `NA` 스탠스, `closed_time`, 비숫자·접두 부정, 한정어·단위, `'년'` 없는 연도·다중 표 제목·`index+2`/`※` 예외, `premise`/`requested_time` 분리 채점, `harmful_weak_exposure`/발췌 방해어 분리, `invalid` 덮어쓰기 방지, `--rubric`/`--strict-observed-sha`, **분모 0 → `None` (`미측정`)** 반영. 기존 동결 픽스처·`audit-v1.tsv` 무수정.
  - **C(블라인드 검토 후 비커버리지 오승격 수정):** `review-first.csv` 76행 단독 블라인드 판정과 `scale-index.csv` 조인 결과 라벨 불일치 `0/76`, 대상 `19/19` `무관/보류`. 반복 원인인 자기 부인·비커버리지 부정(`언급하지 않`, `전혀 관계가 없`, `무관`)을 `src/local_crawler/query_polarity.py`, `query_intent.py` 일반 규칙으로 보강(긍정 절 분리·이중부정 가드 포함).
  - **D1·W3-3(`devdocs.py`·`query_language.py`):** 교차 언어 구제 문서(`decision_semantic_alignment`)의 빈 `_scope_windows()`에 `weak`/`unconfirmed_scope` 후보 폴백 추가(오프라인 무변경), `※` 각주 부착 미바인딩 표의 각주 분리 및 `exclude_terms` 각주 해제 차단, `_LIGHT_VERB_ENDINGS`에 `하더라도` 추가(조사 `나`는 보류).
  - **D2·W3-1(`decision_rerank.py`·`_section_notes.py`·`scripts/_decision_inputs.py`·`query_intent.py`·`universal_research.py`):** Stage 3 `table_evidence` 전달, 표 구조 인식형 미리보기, 64 KiB 무절단 후미 드롭·`fallback_reasons` 명시, 키워드 없는 `※` 각주 보존/보류, 표 외부 숨김 HTML 블록(`hidden`/`display:none`/`aria-hidden`/`<template>` 등) `automatic_table_preview()` 마스킹, `preview_complete is False`일 때 `unrelated`/`off_sense_homonym` 하드 차단 대신 `weak`/`weak_unverified` 하향(`preview_complete=True` 하드 차단 유지).
  - **W3-2(`extraction.py`·`jats.py`·`service.py`, E2 621 URL 실웹 수집 발견):** Anubis·브라우저 확인 봇 챌린지 우회 없이 `ExtractionError / challenge`로 거부, `text/xml`·`application/xml`의 `<rss>`/`<feed>`를 `defusedxml` 안전 헤더 검사로 `unsupported_document_format:{kind}_feed` 분기(오프라인 480개 원본 재파싱: `dblp.org`×2, `ncbi.nlm.nih.gov/books/`×3, `base-search.net`×1, `admission.yonsei.ac.kr/seoul/` meta-refresh 빈 셸×1 정탐 거부, RSS 10/10 분기, 남은 `JatsParseError` 0건, 실제 기사 오차단 0건).
  - **신규 테스트:** `test_eval_korean_audit.py`/`grounding.py` 보강, `test_c_denial_promotion.py`, `test_cross_lingual_scope_fallback.py`, `test_decision_table_payload.py`, `test_wave3_hidden_and_truncated.py`, `test_wave3_note_and_inflections.py`, `test_live_crawl_edge_cases.py`, `test_korean_refutation_and_stance.py` 계약 갱신.
- **검증(Linux Python 3.12.16 · Node v22.23.5, `/tmp/lrc-a-venv`):**
  - `ruff check src tests scripts/_korean_*.py scripts/_decision_inputs.py scripts/eval_korean_*.py`: 통과.
  - `node --check app.js` + Node 5파일: **58 passed, 0 failed**.
  - `scripts/smoke_transports.py`(STDIO·HTTP 26도구) 및 `scripts/smoke_desktop.py`(26도구): 모두 통과.
  - 관련 통합 `pytest` 스위트(아래 A 포함): 첫 실행 `1,923 passed, 8 skipped, 1 xfailed, 1 failed`(`test_korean_refutation_and_stance.py:1411` 단언 불일치 — `decision_claim_contradiction` 우선) → 단언 보완 후 `test_korean_refutation_and_stance.py` **`23 passed`** 및 Ruff 통과 확인(총 **`1,924 passed, 8 skipped, 1 xfailed, 0 failed`**).
  - 오프라인 벤치마크 6종(`complete=True`, `errors=[]`, 불변식 5종 전부 `0`, `cap=500/3500` 동일): `quote-v1`(120/120, `hb4-1` 미보존을 `v2` 판정표가 `rev=8/7`로 정탐, `kr03` `sp=1`), `quote-v2`(252/252, `allow 72/72`, `hold 50/54`, `harmful_weak_exposure=0`), `control-v1`(60/60, `30/30`), `heldout-v2`(48/48, `24/24`), `contrast-v2`(38/38, `19/14`, `sp=0` → `미측정`), **`intent-scale` v2**: `relevant_doc_with_section` `348/508 → 352/508`, `unverified_only_rel` `120 → 118`, `irrelevant_doc_with_section` `63/292 → 59/292`, `irrelevant` 직접 근거 `19 → 15`(`relevant` `263` 무손실), `irr_archived` `78 → 74`.
  - 실웹 대규모 수집(E2, 공개 URL만·`robots=True`·`OPENAI_API_KEY` 해제, 격리 스크래치): 저장소 기반 **621 URL / 310 호스트** 완주(`ok=419`, `robots_denied=72`, `http_error=47`, `parse_error=45`, `unsupported_type=16`, `network_other=10`, `pre_http_blocked=6`, `timeout=6`, 처리되지 않은 예외 `0`, `raw_sha256` 480/480, `content_sha256` 419/419, `archive.db integrity_check=ok`). 실웹 표 49페이지(`>900자` 38건) D2 모의 전송 감사(W3-4): 예외·64 KiB 초과·좌표/해시 불일치·무경고 100자 절단 모두 `0`.
- **운영·자료:** 운영 보관함·`.env`·DB·터널 미접근. 모든 수집·벤치마크 증거는 대화 스크래치 `scratch/wave1~wave4_final/`에 보존했다.
- **남은 일:** ① W3-4가 실웹에서 포착한 fenced HTML 표(10페이지, 중도 태그 절단 6페이지 — `s1-010`, `s4-006` `pricing` 등)의 표 전용 미리보기 편입, ② C 잔여 `15`건(4개념·동음이의 8, 짧은 한글 5, 교차 언어 표면 중복 2), ③ D1 잔여(`query_language.py` `이었나`/`였다는`·`_weak_source_terms`, `_COMPARISON_RE`/부정 역방향 침범, 조사 `나`는 `SCALE2-150` 회귀 확인 전 보류), ④ `devdocs.py` `sections` 출력 내 표 외부 숨김 HTML 마스킹 및 `evaluate_document_alignment` 연결, ⑤ `kmooc.kr` 강의계획서 표 추출 원인 정밀 확인, ⑥ 평가기 G-8① 단일 복문 절 교차 풀링(`xfail`)·`contrast-v2` 잔여 4건, ⑦ 실제 Decisions API 실호출·전체 pytest·Windows EXE/브라우저·원격 CI 미검증.

## 2026-12-22 A · 공유 보관함 사용 중 안내 개선 (브랜치 `codex/archive-busy-guidance`, 기준 `e575e8a`)

- **변경:** `archive.mjs` v2 점유 거절(`409 {"error":"in_use","automatic_takeover":false}`)에 `holder`가 빠져 모호하게 표시되던 문제를 클라이언트 측 보완으로 해결했다(`services/pc-lock-coordinator/` 서버 계약은 그대로 유지해 기존 서버와 호환).
  - ① `src/local_crawler/desktop/ownership.py`: `claim()`이 `holder` 없는 `409 in_use`(`automatic_takeover` 미지정/거짓)를 받은 직후에만 기존 인증으로 읽기 전용 `GET /api/lock/status`를 3초 제한으로 1회 조회한다(`follow_redirects=False`, 16 KiB 상한, 중복 키/`NaN`/여분 필드·비정상 `generation`/`acquired_at` 거부). 허용된 `크롤러 PC-[0-9a-f]{4}` 형식만 표시하고 `acquired_at`은 노출하지 않으며, 이 PC와 이름이 같으면 중복·이전 기록 가능성을 구분해 안내한다. 조회 실패·시간 초과·확인 중 반납·비정상 응답은 일반 안내를 유지하며 상태 조회로 권한을 부여하거나 잠금을 풀지 않는다. `claim`/`status`의 HTTP `401`/`403`은 `OwnershipAuthenticationRejected`로 구별한다.
  - ② `src/local_crawler/desktop/static/app.js`: `archive_error`와 오류 문구가 함께 있을 때 준비 중 문구·임시 파일 안내·진행률(`0 / 1`)을 숨기고, 상태 카드에 한국어 상태 라벨(`preparing`/`archive_error`/`archive_pending`)과 검증된 `이 PC 표시`를 추가했다.
  - ③ `docs/WINDOWS_INSTALL.md`, `tests/test_archive_ownership.py`, `tests/test_archive_host.py`, `tests/desktop-archive.test.cjs`: 안내 절차 문서화와 모의 회귀 검사(정상 보유·동일 이름·비정상/누락 20케이스·시간 초과·확인 중 반납·인증 실패·두 기기 SQL/호스트 반납 후 재획득·로그 비노출·UI 배너/상태 카드)를 추가했다.
- **검증(Linux Python 3.12.16 / Node v22.23.5, 임시 `/tmp/lrc-a-venv`, 합성 자료·네트워크 차단):** 변경 전 재현(`claim` 1회만 수행·기기명 누락)과 신규 검사 실패(`pytest 27 failed, 42 passed`, `desktop-archive.test.cjs 1 failed, 20 passed`)를 먼저 확인했다. 변경 후 관련 8개 pytest 파일 총 157건 통과(첫 실행 156건 통과·테스트 내 `.rotation` 디렉터리 읽기 1건 실패 → `is_file()` 필터 수정 후 `test_archive_host.py` 7건 통과), `node --check`와 Node 5파일 **58건 통과**, `ruff check src tests` 통과, `scripts/smoke_desktop.py` 통과(26도구·보안·종료·로그 마스킹).
- **운영·자료:** 운영 보관함·계정·터널·`.env`·DB는 접근하거나 변경하지 않았다. 외부 푸시·병합·배포·서버 재시작은 수행하지 않았다.
- **남은 일:** 실제 Windows 설치판·EXE·브라우저 체감, 원격 조정 서비스 실호출, 전체 pytest 및 Windows/Ubuntu CI는 미검증이다. `archive_error`에서 화면을 닫을 때 기존 fail-closed 절차(`host.py:491-496`)상 `archive_pending` 확인을 한 번 더 거친다. `status`의 `401`/`403`은 인증 거절로 승격하므로 GET만 차단하는 비표준 프록시가 있다면 복구 확인으로 이어질 수 있다. 다음 인계 범위는 B~D다.

## 2026-12-21 PR #20 후속 개발과 배포 준비

- [#19 이후 계획](plans/POST_PR19_20261220.md)에 따라 한국어 작품·행사·표의 조건과 정정 범위, 보관함 재열람과 모델 응답 검증을 보완했다. [평가기 감사](benchmarks/POST19_EVALUATOR_AUDIT.md)와 [공개 HTML 비교](benchmarks/POST19_CRAWL4AI.md)를 구분한다. 비교한 두 길이에서 추가 직접 인용이 없어 Crawl4AI는 설치판 의존성에 포함하지 않았다.
- `506096c` 이후 숫자 범위가 있는 공개 저자 문장의 누락을 수정했다. 저장 HTML과 짧은 재구성본에서 동일한 구간을 약한 단서로 회복했고, 기존 공개 고정 자료 480회 판정은 유지됐다. 최신 관련 5파일 264건과 Ruff 통과. 과거 모델 실측·설치판 검사와 새 빌드 검증은 구분한다.
- 인용부호가 있는 통계 항목·주장의 확인과 반박을 작품명으로 오인하던 문제를 수정했다. 가려진 구간이 모두 공개 표로 설명될 때만 작품명 검사에서 제외한다. 숨은 이웃 문장과 비공개 셀을 포함해 표·작품 관련 5파일 331건과 Ruff 통과. 설치판과 병합 검증 기록은 로컬 `tmp/post19/rollout/`에 둔다.
- [사용 방법](WEB_SEARCH.md)에서 표의 단위와 각주, 원문 위치와 보류 사유를 확인한다. 최종 검토 기록은 로컬 `tmp/post19/signoff/SUMMARY.md`, 저자 회귀 대조는 `tmp/post19/signoff-fixes/work-range/`에 있다. 소스와 설치된 앱은 별개이며 기존 앱의 정상 종료 후 새 실행 파일을 사용한다.

## 2026-12-20 PR #19 이후 개발 계획

- [후속 계획과 Crawl4AI 비교 기준](plans/POST_PR19_20261220.md)을 작성했다. #19는 #18 브랜치에 병합됐고 조회 시점에 #18은 열려 있었다. 로컬 `1fba768`에서 관련 238건 통과, 두 Windows PR 검사의 대기시간 초과 값을 고정 시계로 별도 재현했다.
- 오프라인 인용 v2는 500자·3,500자에서 각각 문구 회수 72/72, 보류 문구 미노출 40/54였다. 나머지 14건은 모두 약한 구간이었다. 대기시간 수정, 한국어 조건 대조, Crawl4AI 실험 순으로 제안했다. 제품·운영 환경은 변경하지 않았다.

## 2026-12-20 R10 독립 검토 후속 수정·검증 (PR #18 후속, 브랜치 `feat/korean-evidence-r10-20261220`)

- **변경(기준 PR #18 `4976e4d`, 최종 트리 `src_sha12=9fd7445d6b22` [LF+경로 해시], 8개 코드/테스트 파일 + 본 문서):** R9 독립 검토 잔여 P2/P3 반영(`c2e6f11becaa`) 뒤 수행한 3자 R10 독립 검토 수렴 사항을 모두 보완했다. `semantic_truth_verified: False`와 동결 벤치마크 2종(`control-v1`, `heldout-v2` LF SHA-256 일치)은 건드리지 않았다.
  - ① `_korean_year_table.py`: 죽은 `_WIDE_UNIT_FAMILY_RE` 제거; `_html_table`/`_single_table`에서 대상 표 캡션을 직접 반환해 `O(N²)` `<caption>` 정규식 폴백 제거 및 HTML 엔티티 디코딩 일치; `_classified_conflict` 희소 추론 표에 `request.year not in years_seen` 보류 조건 추가(`h2-21` 유지); `_has_alt_stem_value`로 `col_stem` 주변 대체 수치 검사를 동일 단위 계열/쉼표·소수 수치로 정밀화(연도/표번호/쪽수 오보류 방지, `dropped_lines` 포함, 소수점 문장 분리 버그 `(?<!\d)\.(?!\d)|。` 수정); `_num_token_regex`의 0이 아닌 소수부 필수화.
  - ② `_korean_activity.py`: `all_narrative_mentions` 탐색 창을 `{0,120}` lookahead(`(?=(?:은|는|이|가)?[^\n.。]{0,120}?마감)`)로 바꿔 같은 줄 중복 마감 탐욕 누락 방지; `before_kind`를 불릿/여는 괄호(`(`)/단순 HTML 태그 허용 목록으로 전환(`- (단체)`, `- 【단체】`, `- 단체:` 보류, `<li>발권 마감: 16:30</li>` 보존).
  - ③ `query_intent.py`: `_mask_prose_markup_linear`에서 HTML5 비-void 규칙에 따라 중첩 `<template/>`를 계속 여는 태그로 계산(따옴표 내부 `/>` 누출 및 `oa + 256` 절단 제거)하고 `found_open`/`found_close` 단조 커서 캐싱으로 `O(N)` 보장; `is_known_decl`(`<!doctype`/`<?xml`) 이름 경계 검사; `allow_cross_para = tag_name in _RAW_HTML_BLOCK_TAGS or is_known_decl` 문단 경계 정책 단일화; `aborted_by_budget` 제거 후 모든 실패 경로에서 `_fail_on_budget` 시 `None` 반환.
  - ④ `universal_research.py`: `eligible`일 때만 `decision_contradiction_unresolved=True` 설정 및 `contradiction_weak_cap_from` 기록; `negative_block` 하드 차단 시 두 플래그 제거; 병합 후 하향 경로(`1288-1291`)에도 `contradiction_weak_cap_from` 기록.
  - ⑤ `scripts/eval_intent_scale.py` 및 테스트: `invariants` 5키 계약 유지 + 최상위 `report["archive_link_unavailable_cases"]` 추가; `test_r9_remaining_limits_regressions` 5개 분리 + Astra 부정 대조군 5건/중첩 `<template>` 스케일링(`perf_counter()`)/`tables=_parsed_tables(...)`/엔티티 캡션/아카이브 timeout 링크 철회 단정(`read_archive_hint`·`continue`·`suggested_next_tools`)/`archive_link_unavailable_cases` 단위 테스트 추가.
- **검증(Windows Python 3.12, 해시별 구분):**
  - **최종 수정본(`src_sha12=9fd7445d6b22`):** `ruff check src tests scripts/eval_korean_evidence.py scripts/eval_intent_scale.py` 통과; 관련 9개 pytest 파일 **`367 passed, 0 failed`**(`68.28s`); 오프라인 `v1 30/30·30/30`, `v2 D 18/18·11/18, E 12/12·12/12, F 18/18·12/12, G 24/24·5/12`, `control-v1 11/11·15/15·4/4`, `heldout-v2 11/11·11/11·2/2`(`failures: []`); `smoke_transports.py`(`stdio`/`http`, 26도구) 통과; `stress_public_reading.py --rounds 12`(`sqlite: ok`, `network_attempts: 0`, `5.922s`); 오프라인 593쪽 Wave-4 감지기(`ko_w4_r10_1_off`, 2,387건, `$0.00`, `invariants: {}`, `euckr_genuine_check: {"clean": 10}`): **`yrcol_mut_val 7/25`**, **`htable_mut_val 2/20`**, `yrcol_true 0/25`, `domtbl_true 0/118`, `htable_true 0/20`, `deadline_label_true 0/7` (**`9/9 = 100.0%`**, 오탐 `0`).
  - **R10 수정 전 라이브 실행(`src_sha12=c2e6f11becaa`, `eval_intent_scale` `source_bundle_sha256=63df4fef159a…`):** `v2 D–G`(`$0.018166`, 170호출, 거부·폴백 `0`: `D 18/18·11/18, E 12/12·12/12, F 18/18·12/12, G 24/24·12/12`), Astra 경계 4건(`missing_year` `inconclusive` `0.92`, `equiv_unit` `supports` `0.92`, `wrong_pop` `contradicts` `0.41`, `diff_year` `contradicts` `0.52`), `control-v1`(`11/11·15/15·4/4`, `stance 15/15`), `heldout-v2`(`10/11·11/11·2/2`, `stance 10/12`, `h2-18`만 잔여), `scale-v2`(`465/508=0.9154`, `subtle_negation_and_contrast 57/64=0.8906`, `irr_doc_sec 1/292`, 5종 불변식 `0`, `archive_link_unavailable_cases: 0`, `$0.117232`, 757호출, `p50=4562ms`/`p95=7094ms`, 타임아웃 폴백 11건), **Wave-4 실웹 재감사**(`ko_w4_r10_on.summary.json`, 593쪽/392호스트, 2,387건, 4,208호출, `$0.468299`, 거부·폴백·불변식 `0`: 감지기 `9/9=100.0%`; 강화 `v11b`로 R9 `72dccc3155fb` 대비 `supports->contradicts 65→35`, `contradicts->supports 43→34`, `true_probe_contradictions_count 14→9`, 단 보수화 트레이드오프로 `contradicts->inconclusive 447→561`, `contradicts->not_applicable 50→67`, `num_clean_flip delivered:medium 69→97`).
  - **PR #18(`4976e4d`) 원격 CI:** push run `50566309601`(ubuntu `6m6s`, windows `11m41s`) 및 PR run `50568616195`(ubuntu `5m50s`, windows `15m9s`) 양 OS 전부 통과.
- **독립 검토(R10 3자 무맥락 읽기 전용, 대상 `c2e6f11becaa` diff):** GPT-6.3 Astra `high`(`28,983`토큰, `124.5s`: P0 `0`/P1 `4`/P2 `6`/P3 `4`, `No`), Gemini `research`(P0 `0`/P1 `2`/P2 `3`/P3 `5`, `No`), 로컬 Claude Opus 5.5 `xhigh`(40턴, `648.3s`, `$4.5738`: P0 `0`/P1 `1`/P2 `4`/P3 다수, `No`). 위 수렴 P1/P2/P3를 `9fd7445d6b22`에 모두 반영했다.
- **남은 한계:** `9fd7445d6b22` 기준 전체 345파일 pytest(PR #19 원격 CI에서 확인 예정)·라이브 `gpt-6-luna` 스위트·Wave-4 라이브 재실행 및 R10.1 재검토 미실행; 강화 `v11b`의 `num_clean_flip` 보수화 트레이드오프; Astra 경계 `wrong_pop`/`diff_year`의 `contradicts` 과신(`0.41`/`0.52`); `_mask_prose_markup_linear`의 `4 * n` 상한은 실입력에서 거의 도달하지 않는 방어 상한; `heldout-v2` `h2-18`(동결 라벨 차이); 외부 `api.openai.com` 지연 급등 시 `scale-v2` 타임아웃 폴백; 운영 DB/설치판/터널 미검증.
- **근거 위치(저장소 외부 스크래치, `...\.gemini\antigravity\brain\d65ee34e-69ad-43f2-b319-7f31522194aa\scratch\`):** `review-round10.diff`, `gpt-astra-review-r10.md`, `claude-review-r10.md`, `v2_dg_on_r10.json`, `ctrl_v1_on_r10.json`, `heldout_v2_on_r10.json`, `scale_v2_on_r10.json`, `ko_w4_r10_on.summary.json`, `ko_w4_r10_1_off.summary.json` (Gemini R10: 서브에이전트 `8eea31c7-2479-4859-bd67-b729391d8059`).

## 2026-12-20 한국어 반박 회수·불일치 완화·입장 분리·Wave-4 실웹 검증 (PR #17 후속, 브랜치 `feat/korean-evidence-next-20261219`)

- **변경:** PR #17(`7a54bbc`) 이후 합성 대조군 2종(`docs/benchmarks/korean-evidence-control-v1.json`, 30건, LF SHA-256 `0dee1c39123191a84d8cfa3927b85f6a3af1b7038f7bd140fc95590f20aab86e`; `docs/benchmarks/korean-evidence-heldout-v2.json`, 24건, LF SHA-256 `fa7d9d1756e291d007beeef6a8802826eacf60e1deebdeac0cd63959518c0601` — 작성자 합성, 외부 블라인드 아님)과 평가기(`scripts/eval_korean_evidence.py`, `tests/test_eval_korean_evidence.py`, `scripts/eval_intent_scale.py`의 `warnings`/`archive_issues` 기록 보강)를 추가했다. 제품 11개 파일(`_korean_activity.py`, `_korean_claim.py`, `_korean_work_credit.py`, `_korean_year_table.py`, `_research_handoff.py`, `decision_rerank.py`, `devdocs.py`, `query_intent.py`, `query_polarity.py`, `service.py`, `universal_research.py`)과 테스트(`tests/test_universal_research.py`, `tests/test_korean_refutation_and_stance.py`) 최종 트리는 `src_sha12=6b22e6c0b6d8`(`scale-v2` 실행 시 `source=313413f10da3`)이며 `semantic_truth_verified: False`와 기존 `v1`/`v2` 픽스처는 변경하지 않았다:
  - ① `query_polarity._KO_WORK_TOPIC` 제목 화제 오염 해소, 반박·중립 확인 문장별 `sense_negation` 완화(`devdocs.py` 동기화, 공용 `_span_binds_to_req_titles`, `_authored_subset` 기존 `<` 계약 유지, 부정된 반박 마스킹 후 중립 확인 유지, `_REFUTATION_SOURCE_RE`).
  - ② `eligibility_conflict`/`deadline_time_conflict`/`year_table_conflict`(`HARD_REJECT_REASONS`): `split_fenced_and_blockquotes` 경계·생략 예외·`무효` 검사·`안내` 오탐 제거; **`_declared_request()` `columns.inferred and not action`**(`h2-21` 오프라인 해소, 제목 `# ...`의 `최다`/`선정` 등 요약 표는 `table_row_mismatch` 보류); **`_wide_annual_conflict()`**(HTML+Markdown `_pipe_tables`를 `prose_body`에서 재파싱해 오프셋 일치, 경쟁/중복/변형/미확정 표 즉시 보류, 양방향 정정·대체 수치(`num_pat`)·`천`/공백 무시 단위·콤마/`2000만원` 처리·접두 기관·비수치 추가 열(`분기`)·부호 단독 불일치 보류); **`_label_deadline_conflict()`**(비중복 공백 분기로 백트래킹 제거, 인라인 인용/코드/파이프 셀/한정형(`단체`)/요일·계절·회차·날짜/중첩 괄호/서술형 중복 마감/기관 불일치 보류, `_DEADLINE_QUOTE` 요청형 어미 강화, `_LABEL_ABSTAIN` 센티넬); `service.py:1627`에 `TimeoutError` 포착 추가.
  - ③ 단일 괄호 작품명 인용(`rp-0882` 계열): `_query_intent_payload`의 깨끗한 `core_terms` 전달, 오프라인 `partial_term_only` 국소 폴백의 `O(N)` 산문 마스킹(`_mask_prose_markup_linear` — HTML 태그 따옴표 속성 512자 상한 제거, `=` 직후·문단 내 따옴표 제한, `</pre   >` 공백 제한 제거, `<template>` 중첩 깊이 추적, 예산 소진 시 `None` fail-closed).
  - ④ Decisions API(`gpt-6-luna`, `doc_stance` 강화 `v11b` — 동일 대상·기간·범위·조건·등가 단위·비근사치 기준 수치 일치/불일치 판정): `_needs_claim_stance` NFC·`옮겨` 강화, `_is_yes_no_or_check_query`, 모순 처리 단조화(하드 차단 `0.65/0.70`·`yes_no 0.80/0.70`·`0.45/0.85`; 미완료 장문 및 **`req>=0.50 & stance>=0.50`**·`stance>=0.70` 모순은 `weak`/`weak_unverified` + `decision_contradiction_unresolved=True`로 하향), 승격 가드(`stance_needed and claim_stance is None`, `정정`의 `supports`, `supports<0.55`, `refute_or_correct+not_applicable` 차단).
  - ⑤ `tests/test_universal_research.py`: `test_timeout_retains_completed_page_and_cancels_remaining_fetch`의 Windows `0.2s` 타이머 완화(`1.0s` / `slow 10s`) 및 `started`/`cancelled` 이벤트 확인(단독 `5/5 PASS`).
- **검증(Windows Python 3.12, 로컬):**
  - **최종 트리(`src_sha12=6b22e6c0b6d8`):** `ruff` 통과, 관련 3개 테스트 파일 `118 passed`(직전 `2570c74c739c`의 8개 파일 중 `268 passed`·`test_r9_review_regressions` 링크 본문 단언 수정 후 재통과), 오프라인 `v1 30/30·30/30`, `v2 D 18/18·11/18, E 12/12·12/12, F 18/18·12/12, G 24/24·5/12`, `control-v1 11/11·15/15·4/4`, **`heldout-v2 11/11·11/11·2/2`**(`failures: []`, `h2-21` 해소). 라이브 **`v2 D–G`**(`$0.017553`, 165호출, 거부·폴백 0): `D 18/18·11/18`, **`E 12/12·12/12`**, **`F 18/18·12/12`**, **`G 24/24·12/12`**(`explained_holds: 12`, `misses: []`). 593쪽 실웹 감지기 재검증(`2570c74c739c`): **`yrcol_mut_val 7/25`**, **`htable_mut_val 2/20`**, `yrcol_true 0/25`, `domtbl_true 0/118`, `htable_true 0/20`, `deadline_label_true 0/7` (**`9/9 = 100.0%` 정밀도**, 오탐 `0`).
  - **직전 R9 수정본(`src_sha12=2570c74c739c`, `source=313413f10da3` — `nf19` 제목 한정 전):** `smoke_transports.py`(`stdio`·`http`, 26도구) 통과, `stress_public_reading.py --rounds 12`(`sqlite: ok`, `network_attempts: 0`, `8.672s`), 라이브 **`control-v1`**(`11/11·15/15·4/4`, `stance 15/15`), **`heldout-v2`**(`10/11·11/11·2/2`, **`stance 10/12`**, `h2-18`만 잔여), **`scale-v2`**(`464/508=0.913`, `default 360/395`, `host_hint 104/113`, `subtle_negation_and_contrast 56/64=0.875`, `irr_doc_sec 1/292`, `irr_arch 6`, `mp_secondary 8/8`; 외부 API 지연 `p50=4359ms`/`p95=7048ms`로 타임아웃 폴백 24건, 그리고 `SCALE2-006`의 `archive_truthfulness_errors: 5`가 `warnings: ['archive_link_unavailable']`·`archive_issues: archive_link_unavailable` 안전 철회임을 직접 입증).
  - **R9 검토 직전(`src_sha12=72dccc3155fb`, `source=cbb8de395338`):** 저장소 **전체 pytest 345개 파일** **`10,110 passed, 66 skipped, 0 failed`**(`1509.35s`), `smoke_transports.py`·`stress_public_reading.py` 통과, 유휴 `scale-v2`(`465/508=0.915`, `subtle_negation_and_contrast 57/64=0.8906`, 5종 불변식 전부 `0`, API 지연 타임아웃 폴백 29건), **Wave-4 실웹 재감사**(`ko_w4_r9_on.summary.json`, 593쪽/392호스트, 2,387건, `$0.453799`, 거부·폴백·불변식 `0`: `yrcol_mut_val 23/25 rejected`, `contradicts->not_applicable 121→50`, `contradicts->supports 49→43`, `num_clean_flip medium 109→69`, 이전 오라클 확인 실제 오류 226건 중 `50`건 해소, `*_true` 오차단 `0`).
  - **미검수 731건 블라인드 `gpt-6.3-astra` 오라클 감사(`w4_unaudited_oracle_audit.json`, 285,522토큰, `150.7s`):** 생성기 아티팩트 408(55.8%), 생성기 라벨 오류(모델 정답) 64(8.8%), 실제 모델 오류 226(30.9%, 90%+가 `conf<=0.47`의 `inconclusive` 회피; `num_clean_flip/true` 최다). (`v10` vs `v11b` A/B에서 `w4_ora_num` `0/40→14/40`; open wh-question 포함 `v11`은 `v2 G 9/12` 회귀로 폐기.)
- **독립 검토(R1–R9 누적, R5–R9 3자 무맥락 읽기 전용 병렬):** R9(`72dccc3155fb`; GPT-6.3 Astra `high`: P0 0/P1 3/P2 5/P3 2, Gemini `research`: P0 0/P1 3/P2 5, 로컬 Claude Opus 5.5 `xhigh`: P0 0/P1 1/P2 7)에서 수렴한 모든 P1/P2 결함을 `2570c74c739c`/`6b22e6c0b6d8`에 반영·재검증했고, `archive_truthfulness_errors` 일시 관찰이 저장 손상이 아니라 `service.py:1625-1641`의 `archive_link_unavailable` 안전 링크 철회임을 입증했다.
- **남은 한계:** `6b22e6c0b6d8` 반영 후 345파일 전체 pytest·Wave-4 라이브 `on` 재실행 및 R10 재검토 미실행; 외부 `api.openai.com` 지연 급등 시 `scale-v2` 타임아웃 폴백 발생(`p50~4.4s`); `heldout-v2` `h2-18`(동결 라벨 차이) 및 미추적 고정 벤치마크의 Git 이력 부재; 실웹 `elig_nat_flip` 자연형 자격 감지는 여전히 Decisions API 의존; `v11b` A/B를 강화 문구 버전으로 미재실행; 원격 CI·운영 DB/설치판/터널 미검증.
- **근거 위치(저장소 외부 스크래치, `...\.gemini\antigravity\brain\d65ee34e-69ad-43f2-b319-7f31522194aa\scratch\`):** `w4_unaudited_oracle_audit.json`, `ab_doc_stance_v11b.json`, `ko_w4_r9_on.summary.json`, `v2_dg_on_6b22.json`, `ctrl_v1_on_r9final.json`, `heldout_v2_on_r9final.json`, `scale_v2_on_r9final.json`, `scale_v2_on_r9_idle.json`, `gpt-astra-review-r9.md`, `claude-review-r9.md` (Gemini R9는 서브에이전트 `8437d9c5-32d4-45e3-877e-1436d4adaac8`).

## 2026-12-18 한국어 인용 재현과 다음 개발

- [인계 명세](plans/KOREAN_EVIDENCE_HANDOFF_20261218.md)에 #16 이후의 커밋 대조표, 실행 명령, 코드 위치와 다음 판정 기준을 모았다. 제품 소스는 12월 17일 기준과 같고, 합성 자료 D–G 126건과 `--suite v2` 재생을 추가했다.
- Windows Python 3.12에서 관련 검사 396건, Node 57건, Ruff, 로컬 전송 26개 도구 목록·선별 호출과 격리 데스크톱 검사를 통과했다. 합성 스트레스 12회 후 SQLite 무결성은 `ok`였다.
- 500자·3,500자에서 v1과 D–G의 기존 결과를 재현했다. G에서 필요한 구간은 23/24, 혼동 문구 보류는 1/12다. 다음에는 반박 요청 `g26`과 그림 작가 불일치 `g2`를 함께 점검한다. 실웹과 운영 환경은 이번 재현에 사용하지 않았다.

## 2026-12-17 수집·보관 신뢰성과 한국어 인용 (기준 `54ae654`)

- 제품 `4c3fb6a`에서 불완전한 응답을 거절하고, 늦은 저장과 동시 취소가 최신 보관본·파서 한도에 미치는 영향을 줄였다. 과거 HTML 재검사, 보류 판본의 자동 발췌 차단, 즉시 이동과 여러 본문 처리, 한국어 작품·행사·통계 인용 조건을 보완했다.
- Windows Python 3.12 전체 10,100건 통과·51건 건너뜀·실패 0건. Node 57건과 Ruff, 소스·새 wheel 전송 및 데스크톱, 응답 100건 대조와 Windows 시험 빌드를 확인했다. [실험과 한계](benchmarks/CRAWLER_RELIABILITY.md)에 재현 방법을 남겼다.
- 처음 본 한국어 36건에서 원하는 구간 23/24, 혼동 문구 보류 1/12였다. 약한 구간의 주장 검증과 반박 근거 회수가 남았다. 실제 여섯 질문의 지정 기관 구간은 첫 요청 4건, 두 주소 추가 후 재생 6건이며 직접 참고 가능한 구간은 3건이었다. 운영 설치판·터널·보관함은 그대로다.

## 2026-12-16 한국어 기관 원문 읽기 (기준 `3935159`)

- [기관을 지목한 질문](WEB_SEARCH.md#기관을-지목한-질문)에서 기관명과 주제에 맞는 후보를 먼저 검토한다. 소장품 제목·설명, 요일과 시간, 인용한 낱말, 단위와 표 라벨, 연혁 행을 원문과 대조한다. 추가 호출은 자동 실행하지 않는다.
- 제품 `63c259f`의 Windows Python 3.12 전체 검사 8,569건 통과·51건 건너뜀·실패 0건. Node 57건, Ruff, 소스와 새 wheel의 로컬 전송·데스크톱 검사, 오프라인 응답 100건 대조, Windows 시험 빌드를 확인했다. [실측과 재현 범위](benchmarks/KOREAN_SOURCE_READING.md)에 첫 관찰과 재생을 구분했다.
- 지정 URL 9개에서 질문의 핵심을 확인할 수 있는 구간이 5개에서 7개로 늘었다. 새 실웹 6문항에서는 지정 사이트 읽기 시도 5건·원문 확보 2건·구간 반환 1건이었다. 같은 자료로 연혁 표 개선 후 재생한 결과는 2건이며 모두 `weak`다. 접근 제한·지원하지 않는 페이지·주제를 알기 어려운 후보가 남았다. 운영 설치판·터널·보관함은 변경하지 않았다.

## 2026-12-16 한국어 공개 웹 검색 (기준 #16 `8ef971e`)

- [한국어 검색](WEB_SEARCH.md#한국어-자료-찾기)에 한글 자동 감지와 `language=ko`·`ko-KR`, DDGS 결과 형식 보완, 설정된 SearXNG 언어 전달을 추가했다. 조사·띄어쓰기·식별자·연도, 모바일 후보와 본문·참고문헌 선택을 보완했다.
- 제품 `e78c2b4`에서 Windows Python 3.12 전체 7,860건 통과·51건 건너뜀·실패 0건, Node 57건, Ruff, 소스·새 wheel의 STDIO 및 인증 HTTP 26도구 목록과 선택 호출, REST·격리 Chrome·Windows 시험 빌드를 확인했다. [표본·재현·한계](benchmarks/KOREAN_SEARCH.md)에 실웹과 합성 검사를 구분했다.
- 두 실웹 표본의 마지막 관찰에서 후보는 각각 10/10·8/8, 지정 사이트가 상위 5개에 있는 질문은 6/10·6/8이었다. 검색 응답 변동, 기관 사이트 본문 접근과 답변 근거 검증은 남아 있다. 운영 설치판·터널·보관함은 변경하지 않았다.

## 2026-12-16 공개 웹 읽기와 보관본 대조 (기준 #15 병합본 `03c09c7`)

- [계획](plans/FIRECRAWL_REPLACEMENT_20261216.md)에 따라 표·연도·인용 보류·첨부·검색 실패 진단, `batch_scrape`, HTML 항목 선택, 수집 경로 필터, [주소로 읽기와 PDF 쪽 대조](PUBLIC_READING.md)를 추가했다. **무텍스트 PDF를 처음 별도 저장하기 전에 공유 PC를 모두 갱신**한다. 구버전은 새 테이블이 있는 백업과 동기화 파일을 거부할 수 있다.
- 제품 `8f13b12`에서 Windows Python 3.12 전체 7,397건 통과·50건 건너뜀, Node 55건, Ruff, 소스·새 wheel의 STDIO와 인증 HTTP 각 26도구 목록 및 선택 호출, 격리 데스크톱, 합성 브라우저 흐름을 확인했다. 임시 Windows 빌드 자체 검사 43건과 산출물 검사도 통과했다. `7e0c24a`의 [평가 회귀](../tests/test_eval_public_reading.py) 3건은 별도로 통과했다.
- [검사와 비교 한계](benchmarks/PUBLIC_READING.md)를 참고한다. 실제 한국어 검색 안정성·접근 실패·독립 답변 품질·GPT의 자발적 선택은 남았다. 운영 설치판·터널·보관함은 바꾸지 않았고 실제 원격 호출은 확인하지 않았다.

## 2026-12-15 PR #14 후속 보완 (브랜치 `claude/upbeat-brahmagupta-9i20vg`, 기준 `32561d9`)

- **변경:** ① 주제가 문서 제목(H1)에만 있고 표 셀에는 없을 때 표 전체가 구간에서 빠지던 회귀를 막았다. 범위 지정(학년도 등)이 없고 숫자만이 아닌 값을 가진 표는 섹션에 그대로 남긴다(`devdocs._table_windows`, `_table_focus.has_text_values`). ② libxml 버전에 따라 잘못된 숫자 문자 참조가 사라지거나 U+FFFD로 바뀌는 차이를 같은 `invalid_character_reference` 경고로 묶었다(`html_encoding.py`). ③ `caller_handoff.next_if_needed`가 보류 PDF는 `parse_document`(`pages[i].read_document_hint`)로, 범위를 좁힌 웹 발견의 `no_results`는 범위를 푼 `research_web` 1회로 안내한다(`_research_handoff.py`, `universal_research.py`). ④ 403 등으로 거절된 같은 URL이 `failed_urls`에 두 번 나오지 않는다. ⑤ 한국어 질문의 `되는`·`않아도`를 기능어로 두고 `제출해야`→`제출` 같은 하다/되다 서술어의 명사를 보조 일치 형태로 더한다(`query_intent.py`, `query_language.py`). ⑥ `scrape_url`이 원본 없이 저장한 그림 페이지는 `research_web`가 한 번 다시 취득해 `read_source_image_hint`를 만든다.
- **검증(Linux, 임시 venv):** Python 3.13에서 `ruff check src tests`, `smoke_transports.py`(STDIO·HTTP 24도구), 전체 pytest **6,817 pass / 122 skip / 0 fail**를 통과했고, Python 3.12에서 관련 8파일 170건을 통과했다. 기준 `32561d9`의 전체 pytest는 Linux에서 `test_html_mixed_encoding` 4건이 실패했었다. 신규 회귀 검사는 `tests/test_table_section_fallback.py`, `tests/test_research_next_steps.py`, `tests/test_korean_predicates.py`, `tests/test_visual_source.py`의 재취득 사례다. 합성 웹과 실제 모델 API로 도구 선택 여정을 따로 확인했으나 일회성 비교라 결과는 저장하지 않았다. 실제 OpenAI 웹 검색과 Decisions 재순위는 프록시 전송을 주입한 테스트 하니스에서만 호출했으며 제품의 `trust_env=False`는 그대로다.
- **남은 일:** `read_source_image`는 인식된 작성 본문 안의 `data:` PNG만 다루고, `scrape_url`은 HTML 원본을 저장하지 않는다. `openai_search._MODEL_RATES`의 비용 추정 키 이름 확인, OpenAI 웹 검색의 인용되지 않은 출처 잡음, Windows·원격 CI 검증은 미확인이다.

## 2026-12-15 공개 웹 탐구와 인용 구간 재확인

- `345745c`의 검색·보관함·UI 최적화에 [공급자 설정, 선택형 읽기 복구, 보관본 해시 대조](WEB_SEARCH.md)를 통합했다. 합성 질문부터 표의 예외 문구와 보관본 재열람까지는 [한빛대 회귀 사례](../tests/test_research_hanbit_workflow.py)에서 확인한다.
- [로컬 검증](DEVELOPMENT.md)에서 Windows Python 3.12의 통합 관련 검사 300건, Node 36건, Ruff, STDIO·인증 HTTP 각 24개 도구 목록과 선택 호출, 소스와 wheel의 격리 데스크톱 검사를 통과했다. 전체 검사 결과는 해당 PR의 CI에서 확인한다.
- 짧은 발췌는 문장 끝의 부정어와 표의 행 이름을 놓칠 수 있다. 인용 전 해당 구간 전후를 대조한다. PDF 자동 인용은 보류한다. 실제 호스트의 자발적인 첫 도구 선택과 원격 운영 상태는 이번 로컬 검사 범위 밖이다.

## 2026-12-10 사이트·웹 UI·핵심 검색/보관함 경로 최적화 (브랜치 `perf/site-and-core-optimization-20261210`, 기준 `36d86a3`)

- **변경(기준 `36d86a3` 위 16개 제품 파일 + `tests/test_optimization_invariants.py`):**
  - **웹 UI·정적 자산(`desktop/static/app.js`, `app.css`, `desktop/ui_app.py`, `desktop/proxy.py`):** DOM 일괄 `append(...nodes)`, `renderSeq` stale 응답·탭 전환 가드, `refreshStatus()` 중복 폴링 방지(`statusInFlight`)·배너/상태카드/폼 상태 키 차분 갱신, `.result-card`/`.section-card` `content-visibility: auto`, 정적 자산 `(st_mtime_ns, st_size)` 메모리 캐시 및 보안 헤더 사전 인코딩, `OperationProxy.call`의 정상 응답 중복 `json.dumps` 제거(문자열 순회로 `\uXXXX` 이스케이프 비밀값 탐지 유지).
  - **HTTP 서버·패키지 캐시·검토 판정 인덱스(`server.py`, `sources.py`, `review_registry.py`, `corpus_review_overlay.py`, `devdocs.py`):** `/api/news/outlets`·`/api/archive/search`·`/api/archive/read`·`/api/sources` 4개 동기 라우트 `asyncio.to_thread` 오프로드 및 Bearer 토큰 사전 인코딩, `sources.json`·`devdocs_sites.json` `@lru_cache`, `reviewed_extractions.json` URL O(1) 인덱스(`_evidence` 몽키패치 자동 호환), `DevDocs._SizedCache(OrderedDict)` O(1) 바이트 추적(`repr()` 반복 전수 스캔 제거).
  - **질의 의도·문서 인덱싱·순위·투영·보관함·네트워크(`query_intent.py`, `query_language.py`, `korean_match.py`, `devdocs.py`, `ranking.py`, `response_projection.py`, `archive.py`, `network.py`):** 정규식/별칭 맵/언어 규칙 캐시, `exclude_terms` 미지정 시 `_exclusions` 조기 반환, `PreparedText`·`normalized=True`·`excluded_ranges` 재사용, `ranking.fold` ASCII 패스트패스, `response_projection` 증분 JSON 바이트 계산, `archive.py` 정규식 사전 컴파일·무변경 재직렬화 생략, `network.py` NAT64/이메일 상수화. 보안 경계(`Cache-Control: no-store`·CSP·Host/Origin/Bearer·robots/DNS 고정)·SQLite 스키마·원문/오프셋/SHA-256·23도구 계약은 변경하지 않았다.
- **검증(Ubuntu Linux / Python 3.12.16 / Node v22.23.5, 임시 `/tmp/lrc-opt-venv`):**
  - `ruff check src tests` 통과, `node --check` 통과, Node 테스트 **25 pass / 0 fail**, 전체 pytest **5,054 pass / 122 skip** (신규 불변량 테스트 9건 포함), 23도구 `smoke_transports.py`(STDIO·HTTP) 및 `smoke_desktop.py` 통과.
  - 동일 합성 워크로드 전·후 실측: `list_sources` 843.6→115.5 ms(7.3x), `annotate_reviewed_page` 167.5→18.2 ms(9.2x), `DevDocs._put` 656.8→26.5 ms(24.8x), `query_intent+select_sections` 107.7→61.6 s(1.75x), `ranking.fold+rank` 1,896→972 ms(1.95x), `response_projection` 226.5→46.8 ms(4.84x), `OperationProxy` 1,840→1,480 ms(1.24x). 오프라인 200질의 scale v2(`eval_intent_scale.py`, `decisions-api=off`, 261회/1,044문서) **44.29 s → 36.85 s**(-16.8%), 정확도·불변량 수치 100% 동일(`346/508`, `64/292`, 무관 보관 79, 불변량 오류 0).
- **운영·자료:** `perf/site-and-core-optimization-20261210` 브랜치 PR로 전달한다. `/tmp/lrc-opt-venv`와 `/tmp/` 임시 출력만 사용했으며 운영 설치판·서버·DB·`.env`·터널·`services/pc-lock-coordinator/`·기존 증거는 건드리지 않았다.
- **남은 일:** 실제 브라우저(Chromium/Edge) DOM 페인트·스크롤 체감 및 Windows 로컬 데스크톱/EXE 검증, 원격 Decisions API·운영 배포/재시작은 미검증이다.

## 2026-12-09 R8 Decisions API 재순위(기본 `auto`)·200질의 scale v2 실측 (PR #11)

- **변경(검증 코드 `82ce8b5`, R8 초기 `abb25ff` 후속; PR #11 base=`main`, draft 유지):**
  - OpenAI Decisions API(`POST /v1/decisions`, 기본 모델 `gpt-6-luna`) 3단계 재순위·의미 구분 클라이언트(`decision_rerank.py`, `universal_research.py`, `devdocs.py`, `query_intent.py`, `config.py`, `service.py`, `server.py`, `desktop/host.py`, `desktop/static/app.js`, `.env.example`)를 추가했다. **기본값은 `CRAWLER_DECISIONS_API=auto`**로 `OPENAI_API_KEY`가 설정되면 자동 활성화되며, 키 미설정 또는 `CRAWLER_DECISIONS_API=off`일 때는 외부 호출 0회로 R7 결정론 모드를 유지한다. 데스크톱 웹 UI 상태 카드에도 `의미 재순위 (Decisions API)` 활성·모드 표시를 추가했다.
  - 보안·무결성 보호: `openai_api_key`는 `repr=False`·`Redactor` 자동 등록·`doctor`/Desktop 상태에는 모드와 불리언만 노출한다. `httpx.AsyncClient(follow_redirects=False)`, 64 KiB `input_json` 상한, 30초 429/5xx 쿨다운 폴백, 프롬프트 인젝션 격리(`developer` 지침 + 알파벳 `ref_id` `cand_A`/`doc_A`/`sec_A`만 질문 문구에 참조하고 신뢰할 수 없는 제목·URL·본문은 `input_json.data`에만 배치), 하드 제약(`missing_must_include`·`excluded_by_intent`·`topical_denial_conflict`·`unverified_bare_context`)·`ambiguous_bare` 비자동보관·원문/offset/SHA-256 불변을 유지한다. `tests/conftest.py`에서 프로세스 환경의 `OPENAI_API_KEY`/`CRAWLER_DECISIONS_API`를 격리해 테스트의 의도치 않은 외부 호출을 차단했다. Windows 원클릭 데스크톱 실행기(`desktop/__main__.py`, `managed.py`, `packaging/windows/`)는 그대로 보존했으며, `desktop/instance.py`의 `EncodingWarning` 누락(`encoding="utf-8", errors="replace"`)을 함께 수정했다.
  - 200질의·800고유 문서 규모 벤치마크 `universal-intent-scale-v2`(`docs/benchmarks/universal-intent-scale-v2/spec.json`, SHA `a77fdfba…`, 8개 장르×25질의, 12개 계층: 신규 4계층 110질의 포함)와 `--decisions-api`·`--concurrency`·`--max-cost-usd` 지원 하니스(`scripts/eval_intent_scale.py`, `tests/test_decision_rerank.py`, `tests/test_eval_intent_scale.py`)를 추가했다.
- **검증(Ubuntu Linux / Python 3.12.16 / Node v22.23.5):**
  - **최종 코드 `82ce8b5` 검증(`OPENAI_API_KEY` 활성 셸 환경에서 실행):** Ruff(`src`, `tests`, 변경 스크립트), JS 구문(`node --check`), Node **25 pass/0 fail**, 엄격 `EncodingWarning` 4파일 **55 pass/1 skip**, 전체 pytest **5,045 pass / 122 skip (521.89초)**(격리로 실호출 0건), 23도구 `smoke_transports.py`(STDIO·HTTP), `smoke_desktop.py` 통과. 오프라인 `eval_intent_scale.py` 261회 평가(`network_attempts=0`, `346/508`) 및 `CRAWLER_DECISIONS_API` 미설정 `auto` 모드 1질의 실호출(`used=true`, `gpt-6-luna`) 확인. `local_crawler-0.4.0-py3-none-any.whl`(121파일, SHA `7962bc844e98fff756bbc4ef71caf7ea62564b7b24b86f8907e6e1a707b09faf`)의 **완전 새 clean venv** 설치·`pip check`·`local-crawler --help`·`smoke_desktop.py`·`smoke_transports.py`(23도구) 통과. (후속 `eval_intent_scale.py` `--src-dir` 하위 호환 6줄 보강 후 Ruff·관련 20건·오프라인 `ambiguous_bare` 재통과 확인.)
  - **200질의 scale v2 동일 소스(`abb25ff`, `a14dadf61ad0…`, 재순위 로직 `82ce8b5`와 동일) 비교(`default` 200 + `host_hint` 61 = 261회 평가 / 1,044문서 평가, 상세 [README](benchmarks/universal-intent-scale-v2/README.md)):**
    - `off`(어휘·구조 정렬) → `on`(실호출 `gpt-6-luna`): 검증 구간 재현율 **346/508(68.11%) → 467/508(91.93%)**(+23.82%p; 교차언어 15.15%→84.85%, 패러프레이즈 14.47%→80.26%, 미묘한 부정·대조 59.38%→90.62%, 4개념 동음어 함정 94.74%→100.00%), 오의미 구간 혼입 **64/292(21.92%) → 1/292(0.34%)**(`host_hint` 14/73→0/73, 12계층 중 11계층·8장르 중 7장르 0건), 무관 자동보관 **79→7**(`host_hint` 18→0), 다중 공급자 보조 열람 **8/8→8/8**, 5종 불변량 오류 **전 항목 0**.
    - 실호출 텔레메트리: 767회 호출, 1,140,743 입력 토큰(캐시 222), 추정 비용 `$0.114059`(평가당 `$0.000437`), 지연 p50 `1517.56 ms` / p95 `2019.75 ms`, refusal `0`, 일시적 `http_503` 1건을 30초 `cooling_down`으로 무중단 R7 폴백 처리. `unverified_excerpts`는 구간 재현율에 합산하지 않으며, 개발자 작성 합성 평가(`blind: false`, `semantic_truth_certification: false`)로서 실웹·블라인드 인증과 구별한다.
- **운영·자료:** [PR #11](https://github.com/mogim0916/local-research-crawler/pull/11)은 `draft`로 유지한다. 임시 격리 DB·`/tmp/` venv만 사용했으며 운영 설치판·서버(21도구)·DB·`.env`·터널·기존 증거는 건드리지 않았다.
- **남은 일:** 사용자 로컬 Windows PC 환경에서의 `pytest`/EXE 빌드/원클릭 데스크톱 실동작 확인, 로컬 `tmp/` 비공개 20질의 재측정, 실웹 블라인드 평가, 운영 배포/Plugins Refresh, 원격 GitHub Actions CI 확인은 미검증이다.

## 2026-12-09 R7 의도·재현율 보완과 Linux·clean venv 검증 (PR #11)

- **변경(검증 코드 `9a863ee`, PR #11 base=`main`):** R6 비차단 개선 과제와 다개념 재현율 저하 경로를 보완했다(`query_language.py`, `query_intent.py`, `devdocs.py`, `universal_research.py`, `desktop/static/app.js`, `tests/test_research_intent_r7.py`).
  - `도`/`만` 단일 한글 어미 절단을 제거(`경기도`·`해상도`·`그리스도`·`오스만` 등 보존)하고 복합 조사(`에서도`·`으로도`·`에서만`·`으로만`·`들도`·`들만`)와 영문+`도`/`만`만 허용했다. 원문 조사/서술어 연쇄(`에서의`·`과의`·`들의`·`이며`·`이나` 등)를 확장하되 파생 접미사(`인`·`적`·`장`·`화`) 경계는 유지했다. `"정의"`는 문맥 기반으로만 필터링해 `롤스의 정의`·`사회적 정의`·`정의란 무엇인가`는 보존하고 `도시 생태의 정의는 무엇인가`·`사회 운동의 정의`는 기존 계약을 유지했다.
  - 미보강 짧은 한글 쌍의 `title_context` 과신(제목 구절 또는 16자 이내 근접 요구)과 본문·구간 근접 과신(32자 창)을 차단했다. 3개념 이상·일반 다개념 질의는 문단 단위 근접(160자)과 본문 3개념 일치, 맥락/필수/유형 보강 3개념 부분 일치, 3+개념 풍부 스니펫 1어절 강등, 검증 문서 첫 구간 `0.15` 바닥, 다중 공급자(`web`+`met`/`primary_sources`) 지역 순위 기반 융합(비정상 `provider_local_rank` 방어 포함)을 추가했다.
  - 극단 마감 시 `originals.save` 전 마감 검사·`before_capture_save`의 원본 저장 여부 기록·병합 재평가 timeout(`merged_alignment_timeout`)에도 이미 DB에 저장된 페이지를 `archive_saved: true`로 `pages`/`failed_urls`에 누락 없이 투영한다. 웹 UI에 48 KiB 절단(`response_byte_limit`)·`metadata_only`·미확인 발췌 보류 사유 한국어 안내를 추가했다.
- **검증(Ubuntu Linux / Python 3.12.16 / Node v22.23.5, 코드 `9a863ee`):** Ruff(`src`, `tests`), JS 구문(`node --check`), Node **25 pass/0 fail**(CI 11건 포함), 관련 13파일 **428 pass**, 전체 pytest **5,025 pass / 122 skip / 6 warnings (458.67초)**(R7 신규 70건 및 7개 장르 합성 재현율 7/7·오의미 차단/약화 7/7 포함), 23도구 `smoke_transports.py`(STDIO·HTTP), `smoke_desktop.py` 통과. `local_crawler-0.4.0-py3-none-any.whl`(120파일, SHA `a1a25b444a1ea8f0cff6bf5f7cfc07637a1e062e0117247b4ddfd630d4bfc88e`) 자원·`local-crawler-app` 진입점 검증 및 **완전 새 clean venv** 설치·`pip check`·`smoke_desktop.py`·`smoke_transports.py`(23도구) 통과.
- **오프라인 규모 평가(`universal-intent-scale-v1`, 런타임 변경 없음):** 8개 장르·8개 진단 계층의 **60질의 / 240문서** 합성 명세(`docs/benchmarks/universal-intent-scale-v1/spec.json`, SHA `55362089…`)와 `NetworkGuard` 오프라인 하니스(`scripts/eval_intent_scale.py`, `tests/test_eval_intent_scale.py`)를 추가했다. 동일 표본 80회 평가(`default` 60 + `host_hint` 20, 320문서 평가)에서 R6(`3749614`)→R7(`9a863ee`)은 검증 구간 재현율 **140/164(85.37%)→155/164(94.51%)**(`host_hint` 36/40→40/40), 오의미 구간 혼입 **13/111(11.71%)→1/111(0.90%)**, 무관 자동보관 **10→3**, 다중 공급자 보조 열람 **1/4→4/4**였고 5종 불변량 오류는 모두 0이었다. `unverified_excerpts`는 구간 재현율에 합산하지 않으며, 개발자 작성 합성 오프라인 평가로서 블라인드 실웹·의미 진실성 인증과 구별한다. 4개념 질의의 2/4 일반어 일치(`SCALE-06`/`09`/`11`)는 R8 후보로 남긴다.
- **운영·자료:** [PR #10](https://github.com/mogim0916/local-research-crawler/pull/10)(PR #9 포함)을 `main`에 일반 병합(`f914a59`)했고, [PR #11](https://github.com/mogim0916/local-research-crawler/pull/11)의 base를 `main`으로 전환했다(draft 유지). 합성/격리 DB와 임시 `/tmp/` venv만 사용했으며 운영 설치판·서버(21도구)·DB·`.env`·터널·기존 증거는 건드리지 않았다.
- **남은 일:** 이 원격 Linux 클론에는 사용자 PC 로컬 `tmp/`의 비공개 20질의·정답·보존 원문이 없어 R7 기준 비공개 20질의 재측정, Windows 로컬 pytest/EXE 빌드, 최신 R7 전체 카탈로그 AI 여정, 운영 배포/Plugins Refresh는 미검증이다. 원격 GitHub Actions CI는 계정 수준 제한의 영향을 받을 수 있어 별도 확인이 필요하다.

## 2026-12-08 범용 탐구 확장

- **후속 패치의 구현·삼자 코드 검토를 마쳤으며, 전체 검색 품질 목표는 부분 달성이다.** 지정 Gemini Neon/xhigh의 읽기 전용 상세 계획 뒤 공급자 순위·의도 단서의 읽기 슬롯 배분, 별도 미확인 발췌, 후속 원문 안내를 구현했다. 짧은 한글의 접두 일치는 높은 확신/자동 보관으로 승격하지 않으며 UI 후속 탐색은 의도 네 인자를 보존한다. R5의 추가 관련2문서 누락은 Gemini 후속 계획의 축A로 보완해 별도 약한 발췌와 실제 생략 수량을 보고한다. [상세 계획](plans/UNIVERSAL_CRAWLER_20261208.md).
- 개발판 **23도구**의 `research_web`로 장르 무관 검색/직접 URL/임의 사이트→본문 구간·출처·보관을 연결한다. 위키 표/정보상자·JSON-LD/OG·Met 원기록·일반 텍스트·한국어 보조 일치를 지원한다. `context`/`must_include`/`exclude_terms`/`entity_type`, 긍정 설명과 주제 부정 분리, 불확실 자료의 비자동보관·호스트 인용 전 확인을 제공한다. `unverified_excerpts`는 관련 `sections`와 별개이며 미열람 후보/미확인 조각을 관련 근거로 합산하지 않는다.
- **R6 코드 `3749614`** 전체 **5,069pass/8skip/경고6·390.19초**, 실제23도구 전송·Desktop·Node25·관련111개·wheel116파일·R5 격리venv의 새wheel 갱신/실제CLI를 통과했다. 새 R6 venv 생성으로 세지 않는다. 고정18계약·기관29재생·병합문서9경로도 통과했다. 같은 source357/runtime116·QA19에서 Claude Opus5.5/xhigh/1M와 Gemini Neon/xhigh는 **approve_with_nits**, 기록자가 직접 인계한 독립 Astra/Max는 **approve**이며 열린 P1/P2=0이다. Astra는 관련616개와 별도 합성 입력을 실행했고 C/G는 명령 실행 없는 읽기 전용이다. CI154는 양OS steps/logs가 없으며 Linux 새 통과가 아니다. CI150의 계정 수준 제한 원인은 별도 확인했다.
- **의미 품질은 아직 완료로 세지 않는다.** 같은 합성20질의의 기본 관련 문서는 기준14/23→R4 12/23→R5/R6 10/23이며 무관 문서는14→10이다. R6는 R5 추가 손실2개를 별도 약한 발췌로 노출했고 관련 구간 복귀는0이다. 새 약한 발췌2개는 기본 조건에서 관련2·호스트 조건에서 무관2였으므로 의미 정확성 회복으로 부르지 않는다. 마지막 전체23도구/고정6질의 AI 여정은 R5의11호출·선택본문18/비본문1·독립11/12점·범위 초과1옵션/unsupported2주장이며 R6 호스트 증거가 아니다. 작은 합성 재생이며 Firecrawl 비교·전 장르 인증이 아니다. 원 실패와 이전 판정·개별 미공개 입력/정답을 보존한다.
- 직전 R3b의 고정18 원문 계약은18/18·기관29 원문 재사용은110회, 의미 판정은 `not_assessed`다. 이는 R4 통과가 아니다. 앞선 일본어 문자 판정 실패·전체/CI 실패·의미 평가·삼자 수정 요청도 보존한다. [검증 기록](benchmarks/universal-crawler-20261208.md), [세션 인계](reviews/institutional-coverage-20261208/REVIEW_HANDOFF.md)와 로컬 `tmp/universal-crawler-20261208/`를 따른다.
- [PR #11](https://github.com/mogim0916/local-research-crawler/pull/11)은 #10 대상 **draft**다. 삼자 승인과 전체 목표/원격CI 미완을 구별한다. 비차단 한계는 떨어진 짧은 개념쌍의 오의미 과신, 제한된 조사/불용어, 극단적 마감의 저장 결과 표시·응답 절단 안내 등이다. 운영 설치판/서버 **21도구**, `.env`·DB·터널·Plugins Refresh는 변경하지 않았다. 한국어 학술 순위 B1·자동 번역·OCR·전 사이트/전 장르 품질 인증은 미해결이며, `.bin`/HWPX 공유에는 참여 PC의 새 버전이 필요하다.

## 2026-12-08 기관·한국 입학 자료 후속

- PR #10 위의 `feature/institutional-site-coverage-20261208`에서 문서·정책·입학 프로필23개, 선택형 웹 분류3개, 한글 문서 부분 일치/입학 별칭, 안전한 첨부·PDF.js·HTML 이동, 제한 HWPX·공개 Apple DocC·Google Markdown을 구현했다. 학술 순위와 운영 설치판/서버21도구는 갱신하지 않았다.
- [검증 기록](benchmarks/institutional-coverage-20261208.md)에서29표본·질의 구간·원문 대조·메타데이터/암호화/JS 제한을 구별한다. R3 기반 `6b3e02c`는 전체4,339pass/7skip·전송/desktop22 및 [CI136](https://github.com/mogim0916/local-research-crawler/actions/runs/47984883974)의 Windows4,303pass/43skip·Ubuntu4,224pass/122skip를 통과했다. 이는 새 범용 코드의 검사 결과가 아니다.
- NVIDIA·어디가 자동 본문 요청은0회다. 고려대 표본 PDF/아주대 HWPX 암호화와 KAIST JS 의존 모집요강은 미지원/제한으로 유지한다. 학년도·전형·최신판·예측 정확성은 인증하지 않는다. 한국어 학술 관련도 회복도 별도 미해결이다.
- [PR #11](https://github.com/mogim0916/local-research-crawler/pull/11)은 #10 대상 draft다. 최종 삼자 코드 검토는 상단 R6에 포함해 완료했으며 CI154는 실행 단계가 없다. [세션 인계](reviews/institutional-coverage-20261208/REVIEW_HANDOFF.md)와 로컬 `tmp/institutional-coverage-20261208/`의 실패·수정·재생·QA 근거를 보존한다.
- R1 `98c6c6f`의 [CI132](https://github.com/mogim0916/local-research-crawler/actions/runs/47974316596)는 양OS 통과했으나 삼자 첫 검토는 모두 수정 요청이었다. R2 `59f1df8`의 [CI134](https://github.com/mogim0916/local-research-crawler/actions/runs/47981052379)는 Ubuntu4,199pass/122skip, Windows4,277pass/43skip/ZIP64호환1fail였다. R3에서 검증된 ZIP64 확장 읽기 view, 인라인 HTML 표 오인, 응답의 필수 품질/학년도 관찰 보존, 입학 복합 질의를 수정했다. 이전 검사·CI를 R3 통과로 사용하지 않는다.

## 프로그램과 운영

- [비공개 저장소](https://github.com/mogim0916/local-research-crawler), 기본 브랜치 `main`. 2026-12-09에 [PR #10](https://github.com/mogim0916/local-research-crawler/pull/10)(PR #9 포함)을 `main`에 병합(`f914a59`)했고, 현재 개발 브랜치 `feature/institutional-site-coverage-20261208`의 [PR #11](https://github.com/mogim0916/local-research-crawler/pull/11)(base=`main`, draft, R8 검증 코드 `82ce8b5`)을 진행 중이다.
- 검색 개발 코드는 CLI·MCP STDIO·인증 HTTP MCP/REST 도구 **23개**이며, 기존 첫 PC 설치판·관리 서버의 **21개**와 구별한다. 이번 패치는 운영 설치판·서버를 갱신하지 않았다. ChatGPT 도구 목록 캐시는 서버 갱신·Plugins Refresh·실제 새 도구 호출로 별도 확인한다. 상세 기능은 [README](../README.md)에 있다.
- 2026-12-02 운영 보관함의 본문·FTS는 각각 7,555행이었다. 최초 확장을 전달했으며 유지보수는 계속한다.
- 12-01~03 연결 확인 이후, 12-07 새 관리 설치판의 실제 ChatGPT 플러그인 `list_news_outlets` 호출(30곳)을 다시 확인했다. 새 도구는 ChatGPT Plugins의 Refresh가 필요하다([연결 안내](CLOUD_CONNECTION.md)). PC·HTTP 서버·비공개 터널이 실행 중이어야 한다. **Windows 앱 아이콘의 서버·터널 자동 실행은 구현됐으며 로그인·재부팅 자동 시작은 미설정**이다.
- HTTP 기본 주소는 `127.0.0.1:8765/mcp/`. PID·터널 health 포트는 실행마다 확인한다. 일반 사용자는 [독립 Windows 설치판](WINDOWS_INSTALL.md)을 사용한다. 저장소 개발용 설치 경로는 Python·PowerShell 7을 사용한다.

## 검증과 한계

- [기존 코드 CI](https://github.com/mogim0916/local-research-crawler/actions/runs/46785728425): Windows·Ubuntu / Python 3.12 각각 **1,344 passed, 42 skipped**. skip은 clone에 없는 원문 회귀이며 전체 자료 품질 통과를 뜻하지 않는다.
- 새 가상환경 설치와 wheel의 패키지 자료원·검토 판정 로딩을 확인했다. 새 변경은 관련 검사를 별도로 실행한다.
- OCR·영상 전사·의미 검색은 미지원. JS 렌더링은 선택 기능(`CRAWLER_BROWSER=on`, 기본 꺼짐)이다. PDF 수식·그림·복잡한 표는 원본 대조가 필요하다. 후보 등록·메타데이터·본문 확보·의미 검토를 구별한다.
- 대표 본문 7,254개 전체의 수동 검토나 출처·분과 균형을 인증하지 않았다. 상세 분포와 미확인은 보존 보고서에서 확인한다.
- 터널의 `server/discover` 400 관찰은 있으나 확인한 도구 호출은 성공했다. 정확한 원인은 미확정이다.

## 자료와 근거 위치

수집 원문·추출물·품질 검토·수정 기록은 보존한다. `data/`, 대량 `docs/research/`, `tmp/`, `.tools/`, `.env`는 GitHub 백업 대상이 아니다. 새 clone에 없는 파일을 삭제된 것으로 판단하지 않는다.

아래는 원래 개발 PC의 저장소 상대 경로다. 다른 PC에 없으면 근거 미보유로 표시한다.

| 목적 | 경로 |
| --- | --- |
| 전달 범위·품질 한계 | `docs/research/expansion/audits/goal-final-completion-audit-20261201.json` |
| 오류와 수정 이력 | `docs/research/expansion/optimization/repair-batch-status.md` |
| 모집단 분포 | `docs/research/expansion/audits/final1302-observed-coverage.json` |
| 메인 DB 반영·백업 | `docs/research/expansion/verification/final1302-main-import-38a0133f/receipt.json` |
| 원문·최종 replay | `data/research-expansion/raw/`, `data/research-expansion/replays/canonical-final1302-retry-20261201T025626Z/` |
| 자료원별 계획 | `docs/research/expansion/source-plan.json` |
| 연결 재점검 | `.tools/tunnel/post-reboot-request-verification-20261202.json` |
| 설치·이전 검증 | `.tools/github/repository-delivery-20261202.json` |
| 상세 운영 문서의 보존본 | `.tools/repository-originals-20261202/` |

## 2026-12-02 클라우드 점검 (브랜치 `claude/eager-ramanujan-xjhc14`)

- **변경(커밋 `b6b3d62` 이후 브랜치 이력):** PDF form 한도를 pypdf 기본값으로 맞추고 반복 form 파싱을 문서당 32 MiB로 제한(표본 arXiv 7편 중 4편 거부·3KB 악성 PDF 10분+ 점유 해소). robots 대기는 요청당 30초까지 20초 네트워크 예산과 별도이며 초과 시 보내지 않고 즉시 안내. 가짜 저자(`authority-control`) 제거. 보관함 검색은 낱말 일치 후 접두 일치(`match`)로 한국어 조사 대응. `CRAWLER_MAX_DOWNLOAD_MB`(1–64). `read_paper` PDF 제목에 해석된 논문 제목·출처 기록, PMCID 본문 없음 시 해석 후보로 재시도, PDF와 HTML 파싱 게이트 분리. NCBI 30초·Europe PMC 60초 장애 쿨다운(`cooling_down`). 뉴스 경고는 오류 유형만·`status`/`sources` 추가, ddgs 실패 시 설정된 SearXNG로 대체. Federal Register 차단 리다이렉트 감지, PLOS 빈 `Figures` 제목 제거. `doctor --network`(DNS·TCP·TLS, HTTP 없음)와 프록시·TLS 가로채기 오류 안내.
- **검증:** 클라우드 Linux/Python 3.13에서 ruff 통과, pytest **1,447 passed, 42 skipped**, `scripts/smoke_transports.py` 통과. 시험용 프록시 하니스(DNS 고정 우회) 실측: arXiv 1706.03762 읽기 17.2초·제목 "Attention Is All You Need", PLOS 첫 요청 성공(31초, 그중 30초는 Crawl-delay), Europe PMC 무응답 시 DOI resolve 41→20초, 표본 PDF 7편 모두 읽힘. 이 샌드박스는 TLS를 재서명해 실제 크롤러 직접 연결은 실패하며 `doctor --network`가 `untrusted_certificate`로 정확히 보고한다. skip된 원문 회귀·Windows·Federal Register 실제 차단 페이지는 미검증이다.
- **운영·자료:** 운영 보관함은 건드리지 않았다. PR #1로 main에 반영됐다. 기존 보관 행의 잘못된 `authors`·파일명 제목은 재수집 전까지 남는다. 코드 변경으로 `scripts/replay_expansion_corpus.py`의 기존 수집 재사용 증명은 설계대로 거부되므로 재처리가 필요하면 새로 실행한다.
- **남은 일:** 합성어 중간 검색(`전전두피질`)은 trigram 색인과 운영 DB 이전이 필요해 미구현. 프록시·TLS 가로채기 네트워크 지원은 주소 보호를 약화하므로 의도적으로 미지원. 복수형↛단수형(`transformers`↛`Transformer`)은 접두 일치 한계. JATS/PMC XML 자체 10 MiB 상한은 설정과 별개.

## 2026-12-03 연구 품질 개선 (같은 브랜치, 검색 순위 기준 `b9992e6`)

- **변경:** 8개 분과 고정 벤치마크와 하니스(`scripts/benchmark_research_quality.py`, 근거 `docs/benchmarks/research-quality-v1/`). 검색: 큰 후보군, 판본 병합, 주제 관문 안에서 관련도·영향력 교차 순위, 기본 compact 출력. 자료원: Semantic Scholar·ERIC·KCI(키 선택), 한국어 질의는 KCI 우선. 원문: 본문 증거 관문, 합법 사본 단계별 시도(최대 6회·75초), PMC/Europe PMC·AWS 데이터셋 경로, Springer Nature OA·CORE·OSF 공식 경로(`fulltext_sources.py`). 뉴스: `monitor_news`·`list_news_outlets`(30곳, 이용 조건상 본문 보관은 7곳만), Windows 예약 작업 스크립트. 선택형 Chromium 렌더링(`browser.py`). 3차 순위 조정(`424a89a`)은 블라인드 결과가 나빠 되돌렸다.
- **검증:** ruff·pytest **1,894 passed, 42 skipped**·`smoke_transports`(도구 17개) 통과. 블라인드 nDCG@10 0.800→0.855(영어 0.784→0.871, 한국어 0.863→0.794), 핵심 논문 재현율 10.6→28.5%, 중복 5.8→1.8%, 검색 토큰 7,817→1,949, 지연 4.8→2.6초. 원문 확보(본문 확인) 67.5→70.0%, 랜딩·초록 오보고 4→0, 확보 불가 오보고 1→0. Semantic Scholar·KCI·Springer·CORE 키 경로와 KCI 성공 응답 형식, Windows·실제 PC 네트워크는 미검증이다.
- **운영·자료:** PR #1로 main 반영(`c2a2162`), 사용자 PC 실행 서버가 새 도구를 제공함을 ChatGPT 호출로 확인, 운영 보관함 변경 없음. 사용자 PC의 CORE·Springer 키 입력 여부는 미확인, KCI 키는 승인 대기다. 키는 `.env`의 `SEMANTIC_SCHOLAR_API_KEY`, `KCI_API_KEY`, `SPRINGER_NATURE_API_KEY`, `CORE_API_KEY`(모두 선택). OSF 다운로드는 robots가 막지만 공식 API 문서·약관 근거로 허용한 판단이며 코드 주석에 인용했다.
- **남은 일:** 한국어 질의 품질은 기준선보다 낮다(KCI 키 없이 측정). KCI 키 등록 후 같은 벤치마크로 재측정하고, 개선이 없으면 한국어 질의의 공급자 순위 반영을 강화한다. 고전 원전(LeNet, Paxos, Friston 2010 등) 누락과 같은 단어 다른 분야 잡음이 남아 있다.

## 2026-12-04 개선 계획 A1 (브랜치 `improvement/a1-news-outlet-summary`, 기준 `6964e5a`)

- **변경** — `list_news_outlets`는 기존 `count`·`outlets`와 함께 언어·분야 필터를 적용한 행의 `summary`를 반환한다. 도구 설명에 집계 인용을 안내한다. 패키지 목록은 전체 30곳(활성 26곳), 본문 보관 허용 7곳(활성 3곳), 영어 24곳·한국어 6곳이다.
- **검증** — Windows/Python 3.12에서 ruff, `python -X utf8 -m pytest -q`(1,939 pass·0 skip), `scripts/smoke_transports.py`(STDIO·루프백 HTTP, 도구 17개) 통과. 기본 CP949 실행은 기존 벤치마크 검사 1건이 JSON 디코딩 오류로 실패했다. 필터·사용자 피드·마지막 확인 상태의 회귀 검사는 `tests/test_news_monitor.py`에 있다.
- **운영·자료** — 합성 DB와 임시 프로젝트로 검증했다. 운영 서버 재시작 및 운영 DB 쓰기 이력은 없다.
- **남은 일** — 배포 시 서버 재시작 + ChatGPT Plugins Refresh 필요. 운영 ChatGPT 호출은 미검증이다.

## 2026-12-04 벤치마크 인코딩 확인

- **변경** — `tests/test_benchmark_research_quality.py`의 기본 인코딩 읽기와 테스트용 표식 쓰기, `scripts/benchmark_research_quality.py`의 `git rev-parse` 출력 읽기에 UTF-8을 지정했다.
- **검증** — Windows/Python 3.12에서 기본 인코딩으로 `python -m pytest -q` 1,939건 통과, skip 0건, 의존성 경고 4건. `python -X warn_default_encoding -W error::EncodingWarning -m pytest -q tests/test_benchmark_research_quality.py`는 25건 통과, 경고·skip 0건. ruff도 통과했다.
- **운영·자료** — 임시 테스트 자료로 검증했다.
- **남은 일** — 없음.

## 2026-12-04 개선 계획 A2 (브랜치 `improvement/a2-korean-search-guidance`, 기준 `9c19170`)

- **변경** — MCP 서버 안내와 `search_literature` 설명에 한국어 질의·영어 번역 질의를 각각 검색하고 결과를 종합하라고 안내한다. KCI 키가 없을 때 국내 학술지 수록 범위가 제한된다는 점과 `sources`의 KCI 상태 확인도 추가했다.
- **검증** — Windows/Python 3.12에서 ruff, pytest(1,940 pass·0 skip), STDIO·루프백 HTTP 스모크(도구 17개) 통과. MCP 초기화와 도구 목록 응답을 검사했고, 두 안내 문구를 제외한 제품 코드의 구문 구조가 기준과 일치했다.
- **운영·자료** — 합성 자료와 임시 프로젝트에서 확인했다. 운영 서버 배포 전이다.
- **남은 일** — 배포 시 서버 재시작 + ChatGPT Plugins Refresh 필요. 실제 ChatGPT의 두 질의 호출과 검색 품질은 미검증이다.

## 2026-12-04 v0.4 Wave 0 (브랜치 `v04/wave0-foundation`, 기준 `9c19170`)

- **변경** — 개선 계획을 웨이브별로 정리하고, 하니스에 다국어 명세·저자 대조·`longdoc`를 추가했다. 독립 역사 보충 명세, 합성 PDF 생성기, [같은 PC 측정 절차](benchmarks/research-quality-v1/README.md#같은-pc에서-기준선과-후보-측정)를 추가했다.
  PR #6 검토를 반영해 마지막 쪽 표지를 보관본 전체에서 확인하고 `response_truncated`를 기록한다. 합성 창은 `skipped_synthetic`으로 집계한다. v0.4.1의 B1·C2 세부를 복원하고 공통 Ruff 범위를 `src`, `tests`, 변경 스크립트로 명시했다.
- **검증** — Windows/Python 3.12에서 pytest 1,959 pass·0 skip, 엄격 인코딩 하니스 검사 43 pass, STDIO·루프백 HTTP 스모크 통과. `src`, `tests`, 변경 스크립트의 ruff는 통과했고, 전체 `scripts`를 포함하면 기준 커밋에도 있던 `prepare_next_collection_tranche.py` E402 3건이 나온다. v1 40질의와 보충 5질의의 명세 해시·판정 묶음을 확인했다. 합성 900쪽 생성은 텍스트 0.088~0.100초, 빈 PDF 약 0.050초였다(각 3회).
  PR #5가 포함된 `origin/main` 병합(`1be2d99`) 후 전체 pytest 1,960 pass·0 skip, STDIO·루프백 HTTP 스모크(도구 17개) 재통과.
  검토 반영 후 전체 pytest 1,962 pass·0 skip, 엄격 인코딩 하니스 45 pass·0 warning, 지정 범위 Ruff, STDIO·루프백 HTTP 스모크(도구 17개) 통과. 60,000자 이후에 있는 표지의 회귀 검사와 합성 창 3개가 오류 집계에서 빠지는 것을 확인했다.
- **운영·자료** — 합성 자료와 임시 출력 경로를 썼다. 보충 명세의 실제 DOI 2창은 현재 `read_paper`의 `pages` 미지원으로 기록됐다.
- **남은 일** — Wave 0 검토·병합 뒤 Wave 1. 실제 장문 창은 Wave 2에서, 실제 검색 지연·품질은 해당 웨이브에서 측정한다.

## 2026-12-05 분과·언어별 실제 사용 평가

- **변경** — 사용자 지정 GPT-6.1 Sol / High 에이전트 8개가 8개 언어·32과제·64검색, 총 122회 도구 호출과 581건 메타데이터 판정을 수행했다. [우선 보완점과 재현 기준](benchmarks/usability-20261205.md)을 남겼다. 제품 코드는 기준 `4f50e99` 그대로다.
- **검증** — 보존 원문으로 Nature 초록/구독 미리보기의 `read` 오판정, KCI `No Data`→`request_rejected`와 키워드 대체 검색 중단, Purdue OWL 35자 추출 누락을 오프라인 재현했다. 계획·판정·155개 응답 원문 해시와 암호화 원본 24개를 대조했고 집계 오류 0건. 새 pytest·스모크·원격 운영 검사는 미실행이다. 분과 보고서/집계는 `docs/research/usability-20261205/`, 호출·원문·재현은 `tmp/user-study-20261205/`에 보존한다.
- **운영·자료** — 분과별 격리 DB를 사용했고 운영 서버·DB·설정 변경 없음. KCI 키 설정과 실제 검색 성공 3건을 확인했다. KCI 원문 응답의 키 반향이 일부 도구 출력에 나타났으며 읽기 사본은 마스킹, 정확한 원본은 사용자 DPAPI로 암호화·해시 검증해 보존했다. 해당 KCI 키 재발급 권고는 사용자에게 전달한다.
- **남은 일** — 본문 오판정과 KCI 빈 결과 처리를 먼저 수정한 뒤 다국어 질의 소실·저관련 후보 처리, 추출 누락/문자 손상, 서지 연결 순으로 진행한다. 공급자 장애가 섞인 작은 사용 표본이며 언어별 일반 성능·과학적 타당성을 인증하지 않는다.

## 2026-12-06 사용 평가 후 수정 (브랜치 `improvement/usability-fixes-20261205`)

- **변경** — [실행 계획](USABILITY_FIX_PLAN.md)을 먼저 작성하고 GPT-6.1 Sol / High 작업자 7개가 F1~F7을 구현, 부모가 검토했다. 본문 미리보기·KCI 빈 응답·PubMed 질의 소실·검색 진단/429·OWL 본문·PDF 손상 신호/검색·서지/옛 캐시를 수정해 [PR #7](https://github.com/mogim0916/local-research-crawler/pull/7)로 전달했다(병합 전). 제품 코드 기준 `413b433`, 상세는 [수정 결과](benchmarks/usability-fixes-20261206.md).
- **검증** — Windows/Python 3.12.16 전체 pytest **2,127 pass·0 skip**, Ruff, STDIO·루프백 HTTP 스모크(도구 17개) 통과. 의존성 경고 4건. 보존 원문 재현과 이전 응답 원문 155개·암호화 원본 24개 무결성을 확인했다. 로그·재현·부모 검토는 `tmp/usability-fixes-20261205/`에 보존한다.
- **운영·자료** — 합성/격리 DB를 사용했다. 운영 서버·터널·DB·`.env` 변경 없음. 도구 수·호출 인자는 유지한다. 배포는 서버 갱신과 분리해 확인해야 한다.
- **남은 일** — 실제 공급자 최신 검색/원격 호출·순위 품질 증가는 미검증이다. 프랑스어 PDF는 문자 복구 없이 구체적 손상을 표시하며 기존 저장물은 재추출해야 새 품질 표시가 붙는다. diaeresis 검색은 제한된 후보만 확인한다. 앞선 KCI 키 재발급 권고는 별도 사용자 작업이다.

## 2026-12-06 독립 추가 검토 (검토 기준 `9a399bb`)

- **변경** — 사용자 지정 GPT-6 Astra / Extra High 독립 검토자가 PR #7 전체 변경을 검토했다. 제품 수정 없이 **수정 후 재검토(request changes)**를 권고했다. 보고서는 로컬 `tmp/independent-review-20261206/astra/review.md`·`review.json`에 있다.
- **검증** — 기존 관련 검사 262건 통과, 새 최소 재현 6건 실패, 보존 입력 5사례 대조를 수행했다. 부모도 별도 복사본에서 동일 6건 실패로 5종 결함을 확인했고 검토 대상 31개 파일 해시가 유지됐음을 확인했다. 부모 확인은 `tmp/independent-review-20261206/parent-confirmation.json`에 남겼다. 이번에 전체 pytest·전송 스모크를 재실행하지 않았다.
- **운영·자료** — 합성·격리 DB와 보존 원문을 사용했다. 제품 코드·운영 서버·DB·설정·기존 근거 변경 없음. 이 기록과 리뷰 산출물만 로컬에 추가했다.
- **남은 일** — P1: 후속 새로고침 시 보존한 Nature 이전 capture 유실. P2: HTML의 다른 DOI를 놓친 서지 주입, 알려진 다른 최종 URL로 리디렉션된 본문에 원 요청 서지 연결, OR/NOT 포함 질의의 필수 AND 주제어 소실 미차단, 정상 U+0085 NEXT LINE을 손상으로 세는 PDF 오거부. ASTRA-01~05를 수정하고 새 6개 회귀를 통과시킨 뒤 재검토해야 한다. 실제 발생 빈도·최신 외부 공급자 동작은 미측정이다.

## 2026-12-06 독립 지적 수정·재검토 (PR #7)

- **변경** — [계획](INDEPENDENT_REVIEW_FIX_PLAN.md)에 따라 GPT-6.1 Sol / High 작업자 3개가 보존 이력·작품 동일성/주입 서지 철회·PubMed Boolean/상대 날짜·PDF 정상 C1 whitespace를 수정했다. 제품·검사 코드 기준 `cc070b0`, 상세는 [수정 결과](benchmarks/independent-review-fixes-20261206.md). 부모가 설계·통합을 맡고 GPT-6 Astra / Extra High가 고정 코드에서 독립 재검토한다.
- **검증** — Windows/Python 3.12.16 전체 pytest **2,331 pass·0 skip**(기존 의존성 경고 4), Ruff, STDIO·루프백 HTTP 스모크(도구 17개) 통과. 독립 재검토 **approve**, 이전 지적 10개 모두 closed·신규 지적 없음; 원 재현/대조 13개·관련 회귀 148개·독립 인접 검사 2개 통과. 보존 응답 155개·암호화 원본 24개 해시 일치. 근거는 로컬 `tmp/independent-review-fixes-20261206/`에 라운드별 보존하며 최종 head/CI는 `delivery.json`과 PR #7의 최신 검사를 확인한다.
- **운영·자료** — 합성/격리 DB와 보존 원문을 사용했다. 운영 서버·터널·DB·`.env` 변경 없음. 캐시 보완의 원 시각 유지와 TTL 0의 실제 새 취득은 구별한다.
- **남은 일** — 독립 검토의 미해결 P1/P2 없음. PR 병합·운영 배포는 별도이며 실제 공급자 최신 검색·운영 원격 호출·전체 코퍼스 재추출·문자 추정 복구는 수행하지 않았다.

## 2026-12-06 웹 앱·지원 범위 확장

- **변경** — [실행 계획](WEB_APP_EXPANSION_PLAN.md)에 따라 아이콘 실행기·보안 웹 UI, 개발 문서 지도/질의, PDF 3,000쪽의 300쪽 창·원본 보존, EPUB, 명시적 HAL, 세 형식 인용 내보내기·1홉 탐색을 21개 도구·REST·CLI에 연결했다. 개발 문서 관련도도 보존 입력으로 보완했다. 사용자 바탕화면·시작 메뉴의 앱/종료 바로가기를 설치하고 COM 재읽기를 확인했다([사용 안내](WEB_APP.md)).
- **검증** — `d4a2506`의 Windows/Python 3.12 전체 pytest **2,802 pass·2 skip·경고 4개**, Ruff, JS 구문, STDIO·HTTP 21도구, 데스크톱 스모크 통과. skip은 파일 symlink 권한 부족이며 정션 검사는 통과했다. 이후 UI 종료 안내 보완(`92b19b7`)은 관련 36개·JS 구문 및 사용자 실제 아이콘 재클릭/종료 관찰·해당 프로세스/포트 폐쇄로 확인했다. EPUB2/3 정적 합성 본문 유지율 각각 1.0000도 측정했다. 새 venv wheel·GUI 진입점·스모크, 공식 문서 A/B/C 각각 3/3, 실제 336쪽 창·학술 소량 대조의 범위/한계는 [검증 기록](benchmarks/web-app-expansion-20261206.md)에 있다. 로컬 근거는 `tmp/web-app-expansion-20261206/`에 보존한다.
- **검토** — 사용자 지정 Claude Code **Opus 5.5 / xhigh**, Autocompact **1M**이 계획과 읽기 전용 검토를 맡는다. R1 재검토는 approve·P2 4개 closed. 구독 한도 뒤 사용자 지정 **13:50 KST**에 재개한 R2는 원래 P2 5개를 닫았으나, PDF→HTML→HTML 갱신에서 이전 근거가 사라지는 신규 P2 1개를 확인했다. 같은 원본의 실제 재추출 변경 보존(P3-A)과 함께 `4760c23`에서 수정했다. 사용자 최신 지정에 따라 최종 검토는 **대화 이력을 상속하지 않은 GPT-6 Astra / Max와 새 Claude Opus 5.5 / xhigh**에게 같은 코드·기록 파일을 주어 독립적으로 맡긴다. 재검토·최종 검토·PR은 진행 중이다. [대화·작업 기록](SESSION_RECORD_20261206.md)과 [의도 목록](SESSION_INTENTS_20261206.json)을 별도 기록 담당자가 계속 갱신하고 최종 구현과 대조한다. 호출·원 재현은 로컬 `r2-capabilities/`에 보존한다.
- **마지막 수정 검사** — `7a53c35` 전체 **2,807 pass·2 skip·경고 4(107.49초)**, Ruff·JS·21도구 전송·데스크톱 통과, 검사 범위 283개 파일 해시 유지(`r3-final/history-final-checks/`). 직전 전체 검사의 합성 scheduler 5실패는 이 PC의 남은 공간이 운영 10GB 중단선 아래여서 발생했다. 운영 보호는 유지하고 합성 dispatch 검사에만 여유 공간을 주입했다. 원 실패·환경 수치·관련 50개 통과를 보존했다(`r2-capabilities/history-final-fix/`). [CI #75](https://github.com/mogim0916/local-research-crawler/actions/runs/47612250758)도 **Windows 2,767 pass·42 skip / Ubuntu 2,766 pass·43 skip**와 전송21·데스크톱·wheel·새 venv 검사를 모두 통과했다. clone 없는 원문·플랫폼 skip은 로컬 검사와 구별한다.
- **운영·남은 일** — 기존 8765 PID 7636·DB 수집 내용·`.env`·터널은 변경하지 않았다. 실제 앱의 임시 서버만 종료했다. 최초 GUI 안전 중단은 보존하고, 후속 종료는 사용자 관찰+OS 증거로 구별한다. Python 깊은 API 발견·HAL 본문·전체 문서 타당성은 인증하지 않았다. GUI 시험의 UI asset은 `92b19b7`에 결속되며 이후 보존 수정과 구별한다. 남은 두 새 독립 검토·기록 담당의 최종 의도 대조·PR 전달과 운영 원격 갱신은 별도이며 새 원격 도구에는 서버 재시작과 Plugins Refresh가 필요하다.
- **새 맥락 독립 검토 후 수정** — 같은 고정 `66001f3`에서 Claude는 approve였고 Astra는 신규 P2 2개로 request_changes였다. `4f5b099`에서 캐시 최종/canonical 주소의 현재 문서 범위 재검증과 complete PDF의 실제 선택 창 본문 판정을 수정했다. 관련 175개·원 최소 재현 4개 통과, 전체 **2,820 pass·2 skip·경고 4(108.56초)** 및 Ruff·JS·21도구 전송·데스크톱 통과(`r3-final/astra-fixed-checks/`). 최신 코드의 공식 문서 A/B/C도 각각 **3/3**, 원문 offset/hash/출처·registry/소스 SHA 일치·C 네트워크 0회로 재통과했다(`live/devdocs-postreview/`). 두 검토자의 수정본 재검토·최종 의도 대조·PR은 진행 중이다.

## 2026-12-06 다른 Windows PC와 공유 잠금 추가 (최종 검사 중)

- **요청·범위** — 다른 Windows PC에도 설치해 아이콘이 그 PC의 서버와 브라우저를 시작하고, 공유 잠금으로 한 PC만 자동 허용한다. 두 최근 사용자 발화는 상태 질문이며 공유 잠금 제거 지시는 아니다. [확정 실행 순서](WINDOWS_MULTI_PC_PLAN.md)와 [설치·복구 안내](WINDOWS_INSTALL.md)를 따른다.
- **현재 코드** — PR #8 개발 브랜치 제품 기준 `73a3b90`. 고정 입력은 `tmp/web-app-expansion-20261206/windows-portable/final-checks-73a3b90/source-files.json`의 343개 파일이다. frozen 설치/업데이트·설정만 암호화 이전·관리 터널·무만료 공유 슬롯·재시작 세대·요청별 확인·인증 복구·일시 장애 회복·Windows 종료 최선 노력 처리를 연결했다. 마지막에는 설정 없는 PC의 복구 버튼을 일반 첫 설정으로 보내는 한 줄과 테스트 기대를 수정했다.
- **검사** — 같은 제품 직전 `730e97a` 로컬 전체 3,176 pass·4 skip·경고4, 21도구 전송·desktop 통과 후 마지막 수정 관련 53개·Node11·Ruff를 통과했다. 정확한 `73a3b90` [CI93](https://github.com/mogim0916/local-research-crawler/actions/runs/47643483835)는 Windows **3,138 pass·43 skip**, Ubuntu **3,111 pass·70 skip**(각 경고4), Node11·21도구 전송·desktop·wheel·새 venv 검사를 모두 통과했다. 후보10의 실제 EXE25검사·privacy 2,277파일/합성3 hit0·동일 PC 한글/공백 경로 설치/재설치·COM4개·EXE25검사도 통과했다. 물리 PC 이전과 구별한다. 종합 근거는 `final-checks-73a3b90/artifact-final-validation-receipt.json`; CI89/91 원 실패는 보존한다.
- **계획·검토** — Claude Opus5.5/xhigh·Autocompact1M 계획을 18:50 KST에 같은 UUID로 재개해 완료했다. key digest만 바꿔 인수하는 제안은 지연된 옛 Worker 반례 뒤 planner가 철회했으며 key_epoch/강제 인수는 구현하지 않았다. 새 맥락 Astra/Max와 새 Claude Opus5.5/xhigh가 같은 e571/기록 사본에서 첫 검토를 독립 수행했다. 후속 코드 판정은 두 검토자 모두 **approve**, P3-07까지 폐쇄했다(Astra R4+부록, Claude R2/R3). recorder는 계속 가동하며 최종 의도 감사는 아직 하지 않았다.
- **실제 공유 서비스** — owner1명·그룹0·외부0의 [비공개 조정 Site](https://research-crawler-pc-lock-20261206.mogim0916.chatgpt.site)를 native private publication으로 게시했다. Site 소스 `92fc3e7`, 환경 revision1. 실제 API의 이중 인증/Origin 거절·두 논리 기기 동시 획득(1 owned/1 busy)·같은 기기 새 세대/옛 release 거절·다음 기기 획득/옛 verify 거절·정지 반납 후 active:false를 확인했다. 시험 proof는 사전 DPAPI 보관했고 남은 claim0이다(`hosted-api-20261206-01.json`). 두 번째 물리 PC나 크롤러 실행 검사는 아니다.
- **운영·남은 일** — 첫 PC의 보호 연결을 준비했으며 기존 명시적 터널 설정을 bounded parser로 읽었다. raw key는 기록하지 않았고 기존 runtime 키는 재사용하여 폐기한 것으로 주장하지 않는다. 후보10 프로그램 파일을 사용자 앱 폴더에 준비하고 기존 소유 바로가기3개의 정확한 bytes/COM을 보존했다. 아직 바로가기는 전환하지 않았다(`first-pc-handoff-73a3b90/receipt.json`). 기존 8765/PID7636 서버·터널·운영 `.env`·DB·inbox는 변경하지 않았다. 사용자에게 기존 수동 서버·터널의 정상 종료를 요청한 상태다. 종료 확인 뒤 일관된 DB 백업/사본 검사·아이콘 전환·관리 앱/터널 ready·Plugin 대표 호출·마지막 UI를 확인한다. 실제 두 번째 물리 PC는 미검증이다. 필수 전환과 recorder 최종 대조 전 PR은 draft로 유지한다.

## 2026-12-07 첫 PC 운영 전환과 최종 설치판 (개발·검토 완료)

- **운영 전환** — 사용자 정상 종료 보고 뒤 기존 8765 listener와 명명된 터널 프로세스가 없음을 확인했다. 단일 일관된 SQLite 백업과 그 사본의 새 Archive 적용을 검사했다. 원본 DB SHA 유지, 자료·FTS 각각 **7,599행**의 전체 값 SHA가 사본 적용 전후 같았다. 백업 DB의 물리 SHA 변화는 journal metadata와 구별한다. 근거·현재 유효 백업은 `tmp/web-app-expansion-20261206/windows-portable/first-pc-switch-20261207-03/receipt.json`과 같은 폴더의 `archive-consistent-validated.db`다. 기존 source 링크3개의 bytes/COM을 보존하고 frozen 링크4개를 설치했다. 보관 링크는 바탕화면 대신 `preserved-source-shortcuts/`에 이동·SHA 확인했다.
- **실패와 보존** — 첫 시도는 원본 약3GB와 두 사본의 필요 공간을 root가 먼저 계산하지 않아 두 번째 scratch 복사 중 diskfull로 중단됐다. 압축 중·후 첫 scratch에서 IOERR_READ가 관찰되어 유효 백업으로 인정하지 않았다. 실패 메타데이터와 가능한 SHA를 보존한 뒤 이번에만 만든 중복 미완성/미확정 scratch DB·sidecar만 정리했다. 원본·이전 자료·기존 증거는 삭제하지 않았다. 공간 회복은 Astra 읽기 전용 진단에서도 확인했지만 압축/여유 변화의 내부 원인은 미확정이다. 02는 공간 사전 검사에서 중단, 03은 압축 없는 사본 한 개와 SQLite 명시적 close·디스크 중단선으로 성공했다. 상세는 `first-pc-switch-20261207-01/`, `-02/`, `-03/`와 `astra-independent-round4/disk-diagnostic-20261207.*`에 남긴다.
- **실제 시작 오류** — 후보10의 첫 실제 실행은 백엔드가 열리기 전 `FileNotFoundError`로 종료됐다. 기기/claim 증명은 복구용 DPAPI에 유지했고 강제 해제하지 않았다. 원인은 기반 Python의 SSLContext 패치가 읽는 별도 공개 CA 정책 파일(906B, TRUSTED CERTIFICATE)이 frozen `_internal`에 누락된 것이다. native SSL/DLL 오류라는 초기 추정은 합성 대조 뒤 철회했다. 실제 키·네트워크 없는 frozen importer 대조는 `frozen-ssl-diagnostic/report.md`에 있다. 사용자의 메모장 관찰은 실행 성공이나 어떤 파일을 열었는지의 증거로 해석하지 않는다.
- **수정·최종 제품** — 제품 기준 **`2c02944`**, 고정 소스 346개(`final-checks-2c02944/source-files.json`). `59d58f0`에서 SSL sibling 공개 정책 파일을 AST로 제한 수집·원형 보존했다(PRIVATE KEY 거부, TRUSTED AUX 유지). 실제 시작에서 추가 발견한 Docket 동적 의존성 `burner_redis` 누락은 `31d4943`에서 수집하고 합성 실제 MCP lifespan 시작/종료를 selftest에 넣었다. `2c02944`는 selftest의 외부 `FASTMCP_`/`DOCKET_` 설정 입력을 격리·복원한다. 운영 앱 설정을 바꾸는 수정은 아니다. 원 실패와 좁은 회귀는 각 진단·검토 폴더에 보존한다.
- **검사·배포물** — 정확한 제품의 [CI99](https://github.com/mogim0916/local-research-crawler/actions/runs/47731334911)는 Windows **3,148 pass·43 skip**, Ubuntu **3,121 pass·70 skip**(각 경고4), Ruff·Node11·STDIO/HTTP21도구·desktop·wheel·새 venv를 통과했다. 후보13 ZIP SHA는 `cab4b973162fd4e67f4149b81d4b12e7522c7e9ea07b35d320497260d1c324f3`. 실제 EXE **30검사**, privacy **2,279파일·합성3·hit0**, 고정 소스/정확한 Git archive 일치를 확인했다(`final-checks-2c02944/artifact-final-validation-receipt.json`). selftest 차단은 Python socket API 범위이며 event-loop 내부 깨우기는 허용한다. native 네트워크 전체 관찰을 주장하지 않는다. 후보13 추가 이동 설치 사본은 공간 때문에 만들지 않았고, 같은 PC의 실제 사용자 설치로 별도 확인했다.
- **첫 PC 실제 확인** — 후보13의 사용자별 버전 설치·COM 바로가기4개·정책 파일 SHA를 확인한 뒤 관리 앱 **ready**, 자기 backend **8765**, tunnel **ready**, 공유 권한 **verified**를 확인했다. 정상 종료 후 자기 listener 폐쇄·확인된 release 뒤 DPAPI claim 정리·hosted slot `active:false`, 재실행 후 같은 ready 상태를 확인했다. 첫 lifecycle 하니스의 PID 퇴장 대기 부족 실패는 원본을 보존하고 대기 후 성공과 구별했다(`first-pc-lifecycle-20261207-01/`, `-02/`). 이후 실제 `재희의 연구 크롤러` 플러그인 namespace의 `list_news_outlets`가 30곳을 반환했다(`-02/native-plugin-catalog.json`). raw MCP 호출만으로 원격 전송 경로를 확정하지 않는다.
- **자료 보존·공간** — 실제 시작·종료·재실행 후에도 원본의 자료·FTS 각 **7,599행 전체 값 SHA**가 전환 전 유효 백업과 일치했다(`post-transition-archive-content-20261207.json`). 정상 WAL 활동이 있는 원본의 물리 DB SHA 일치를 주장하지 않는다. C 여유 공간은 1GB 미만으로 대량 수집에 부족하다. 공개 배포물 압축은 bytes 보존만 확인했으며 공간 확보 성공으로 기록하지 않는다. 추가 정리는 정확한 복구 bytes·SHA·복원 절차가 남는 이번 빌드의 중복 컴파일 캐시에 한정했다(`redundant-build-archive-cleanup*.json`). 원문·유효 백업·고유 증거·운영 환경은 보존했고 수집 10GB 중단선은 유지한다.
- **최종 검토·전달** — 대화 이력 없는 두 독립 첫 검토 이후 후속 폐쇄 확인까지 받았다. 최신 Astra/Max 부록은 관련 8검사와 원 반례 폐쇄로 **approve**; Claude Opus5.5/xhigh·Autocompact1M 최신 16turn 재검토도 `2c02944`와 recorder revision2 세 파일을 읽고 **approve**다(`astra-independent-round4/appendix-envclosure.*`, `claude-independent-env-closure-20261207/`). 당시 코드 승인과 이후 실제 실행 근거를 구별한다. recorder가 24항목을 직접 대조했고 새 확정 제품 불일치·필수 수정은 없다. [PR #8](https://github.com/mogim0916/local-research-crawler/pull/8)을 **ready for review로 전환했으며 미병합**이다(`pr8-ready-20261207.json`). 문서·기록 체크포인트 `73f6d53`의 [CI103](https://github.com/mogim0916/local-research-crawler/actions/runs/47734786282)도 성공했다. 사용자가 작업 완료를 지적한 뒤 root가 추가 수동 확인을 전달 필수 관문으로 잡았던 판단을 바로잡았다.
- **검증 한계** — 최신 frozen 아이콘의 최종 사용자 화면 관찰·Plugins Refresh 후 새 도구 호출·물리 두 번째 PC·실제 Windows 로그아웃은 미확인으로 남긴다. 추가 사용자 답변을 기다리는 작업이나 필수 수정으로 취급하지 않으며 성공으로 채우지도 않는다. 기존 runtime 키는 재사용했으므로 비참여 수동 실행 자격까지 폐기한 것으로 주장하지 않는다.

## 2026-12-07 보관 자료의 PC 간 이전 후속 작업 (진행 중)

- **요청·범위** — 사용자가 PR #8 병합을 맡고, 기존 사용에 영향을 주지 않는 별도 패치를 요청했다. 추가 답변에서 범위를 **다른 PC에서도 같은 보관 자료 사용**으로 확정했다. 브랜치는 `feature/shared-archive-20261207`; [실행 계획](SHARED_ARCHIVE_PLAN.md)을 따른다.
- **설계·구현** — Claude Opus5.5/xhigh·Autocompact1M가 같은 계획 세션에서 새 범위를 검토했다. 호출01은 지정 턴 수 제한으로 결론 없이 종료(구독 한도 아님), 호출02는 1turn·exit0·is_error=false로 완료했다. GPT-6.1 Sol/High의 보존 계약 확인 뒤 두 이전 방식에 공통인 새 `archive_bundle.py`를 구현했다. 암호화 snapshot/export와 검증/stage만 제공하며 현재 자료에 대한 자동 병합·교체·활성화는 하지 않는다. Windows 긴 DB/취득 파일 경로도 내부 I/O에서 처리하고 공개 URI는 보존한다.
- **운영·검증** — 설치판·서버·운영 `.env`·DB·원본은 유지한다. 부모 합성 검사에서 새 코어 **53 pass·1 skip(Windows symlink 권한)**, 기존 관련 네 묶음 **125 pass·경고4**, 새 두 파일 Ruff 통과. 초기 FTS 탐색·긴 경로 실패와 수정 후 결과를 `tmp/shared-archive-20261207/root-review/`에 구별해 보존한다. 앱 통합·새 지정 독립 최종 검토·배포·실제 대용량/두 번째 PC는 미완이며 이전 제품의 CI/검토로 새 코어를 승인하지 않는다.
- **자동 통합 진행** — 사용자의 **“자동으로 해줘”** 답변으로 방식 선택은 완료됐다. 기존 owner-private Site에 R2 저장소를 붙이는 경로를 조사하고 Claude 후속 계획을 호출했다(`claude-plan-03/`). native 조회의 소유자1·그룹0·외부0과 서비스 소스 `92fc3e7`의 `d1: DB/r2: null`을 확인했다. 별도 source checkout만 준비했고 아직 R2 binding 생성·게시본 수정·운영 자료 업로드는 하지 않았다. 자동 서비스·앱 통합, 호환성·복구·새 검토와 배포를 이어간다.
- **통합 코드와 검사 갱신** — 계획03(12turn)·04(1turn)는 Opus5.5/xhigh/1M로 완료됐다. DPAPI 자료 키·분할 암호문·v2 공유 서버·private journal·활성 DB·시작/종료 UI를 연결했다. 부모 첫 전체 **3,516 pass·6 skip·경고7(278.93초)**, Ruff·Node25·21도구 전송·desktop 통과. 추가 hash 취소 보강은 후속 관련 검사로 확인한다. built Worker 로컬 HTTP85회 A→B→A, 8MiB part·DB5표/원본9→12파일 원형 일치·commit 응답 유실 뒤 반납0/재개·active0을 확인했다(`tmp/shared-archive-20261207/local-wire/run-20261207-145726/receipt.json`). 실제 비공개 호스팅은 별도 합성 Site `appgprj_6b164acdc7408191a8d618ec16f117f3`를 준비 중이다. 운영 Site 게시·운영 자료 업로드·설치판 전환은 아직 없으며 fresh Astra/Max·fresh Claude 독립 검토와 배포가 남아 있다. 상세 [계획](SHARED_ARCHIVE_PLAN.md), [사용·복구 안내](AUTOMATIC_ARCHIVE.md).
- **검토 전 확정 근거** — pending hash 취소·수명주기·Host 관련 부모 **86 pass·1 skip** 후 seed guard 추가22개가 통과했다. 격리 owner-private Site version1/source `d137447`을 게시하고 실제 HTTPS90회/55.782초로 A→B→A·8MiB·실제 commit 응답4회 유실/반납0/복구·최종 active:false/남은 claim0을 확인했다(`local-wire/hosted-run-20261207-150520-999600/receipt.json`). 모두 합성 자료이며 물리 두 번째 PC 시험은 아니다. 새 설치판 selftest의 보관함 왕복도 검사하며 임시 정리의 긴 경로 실패는 `selftest-source*`에 보존한다. 기록 담당 tracked3파일은 fresh 검토용 revision-2로 동결하고 이후 사건은 별도 tmp delta에 누적한다.
- **독립 첫 검토와 수정** — 고정 `eb49022`의 fresh Astra/Max와 fresh Claude Opus5.5/xhigh(74turn)는 모두 request_changes였다. 새 PC의 없는 data 부모, 겹치는 첫 취득 sidecar의 로컬 선택, 원본 임시 파일/legacy 두 별칭, 다운로드 공간, 409 분류, R2 helper를 보완했고 부모 추가 재현의 portable seed 인자도 고쳤다. 첫 코드 [CI108](https://github.com/mogim0916/local-research-crawler/actions/runs/47762378607)은 Windows3489/43skip·Ubuntu3420/112skip(각 경고6)와 모든 단계 성공이지만 이후 수정을 검증한 것으로 쓰지 않는다. 임시 원본은 삭제·수리하지 않고 일반 hardlink 보호도 유지한다. 관련57/57/23/67/34개 검사는 [수정 기록](benchmarks/auto-archive-20261207.md)에 구별한다. 후보14 실제 EXE35×2/소스380/개인정보 검사도 offline 한정이며 최종 설치판이 아니다. 수정판 전체 검사·두 검토자의 후속 판정·새 EXE·실제 운영 Site 게시와 다음 실행 설치는 계속 진행한다. 운영 서버·프로필·DB·기존 증거는 그대로다.
- **R3 추가 보완** — `8a2b154`의 두 R2는 기존 지적을 닫았지만 pending 전 취소·임시 파일만 있는 seed와 없는 드라이브 탐색을 추가 지적했다. 전체 검사1fail/3585pass/7skip에서 Windows 동시 게시 비교 읽기 EACCES도 확인했다. 두 판정 뒤 atomic pending·실제 자료 seed·루트 종료 조건·제한된 EACCES 재시도를 고쳤다. 관련 **117 pass·1 skip(83.56초)**, 실제 200회×6스레드 실패55→0 및 원본18개 통과. source·자료·실패 증거는 보존한다. R3 전체/CI·두 후속 검토·후보16·운영 Site/아이콘 전환은 아직 진행 중이며 기록3파일 revision-2는 그대로 유지한다.
- **최종 코드·검증** — 제품 **`75472be977dfc432d4d9509684f17bb918cabfca`**. 두 R3 모두 **approve**, 열린 확정 지적 없음(Astra 관련35개·385/3파일 SHA 일치, Claude6turn 실제Opus5.5/xhigh/1M 정적 검토). 로컬 전체 **3,605 pass·7 skip·경고7(343.41초)**. [CI112](https://github.com/mogim0916/local-research-crawler/actions/runs/47769649829)는 Windows **3,569/43skip**, Ubuntu **3,490/122skip**(각 경고6), Node·21도구 전송·desktop·wheel·새 venv 전 단계 성공. 정확한 R3의 비공개 합성 HTTPS100회/61.047초·A→B→A·8MiB·실제 commit 응답 유실/복구·새 replica 부모 전후 부재·source7 SHA 유지·최종rev7/active:false/claim0 확인(`local-wire/hosted-run-20261207-161546-893000/receipt.json`).
- **설치와 운영 경계** — 후보16 EXE35×2/새archive5×2/privacy2279파일·합성3·hit0/source385·정확한Gitarchive·bootstrap10/embedded3/dry-run 무변경 통과. ZIP SHA `76c469a73ec707600a13eac72b109034bb2205435fb1e87cfd0da0afde04956e`(`artifact-validation-16/`). 기존 owner-private 조정 Site를 **version2/source `fb5e9c16`/env revision1**로 게시했고 소유자1·그룹0·외부0을 유지했다(`production-deployment-receipt.json`). 첫 PC에 release `91c17d2b…` 프로그램과 COM아이콘4개를 설치하고 이전 링크 bytes를 보존했다. **현재 앱은 종료·재시작하지 않았으며 전후 runtime 상태가 정확히 같고 ready/권한verified/터널true**다(`first-pc-next-launch-75472be/receipt.json`). 정상 종료 뒤 다음 아이콘 실행에서 최초 실제 자료 게시가 시작된다. 운영 프로필·DB는 열거나 바꾸지 않았고 실제3GB seed·물리2PC·운영 규모 성능은 미검증이다. Session recorder는 최종 D01 의도 대조를 진행하며 PR #9는 그 결과를 반영해 전달한다. PR #8은 사용자 병합 대상이며 마지막 조회에서 미병합이었다.
- **최종 기록·전달 판정** — Session recorder의 D01 최종 대조는 **12기준 중10확인/2제한검증, 새확정 불일치0·필수수정0**으로 납품가능이다. 이전24항목은 닫힌 기준을 유지한다. 최종 기록3파일은 `tmp/shared-archive-20261207/final-intent-audit-75472be/revision-1/manifest.json`에 다시 고정했고 실패·검토·수정 이력과 이전 packet은 보존했다. [후속 PR #9](https://github.com/mogim0916/local-research-crawler/pull/9)는 PR #8 뒤의 별도 변경이며 병합은 사용자가 진행한다. 실제 최초 seed·물리2PC 등 한계를 추가 사용자 답변이나 화면 확인 gate로 바꾸지 않는다. 현재 사용은 유지하고 다음 정상 실행에 새 버전을 적용한다.

## 2026-12-07 한국어 보관함 검색·원전 후보 탐색 (PR #10)

- **변경** — [계획](SEARCH_IMPROVEMENT_PLAN.md)에 따라 Claude Code Opus5.5/xhigh/Autocompact1M를 Read·Glob·Grep만 허용한 계획자·검토자로 호출하고 Codex가 개발했다. 한국어·역사 분야명과 compact 안내, TEMP FTS 어휘의 제한된 한글 중간 검색, `search_primary_sources`(LoC·Internet Archive, 22도구)를 MCP·REST·CLI·프록시에 연결했다. 기록자 파일3개는 [리뷰 인계](reviews/search-improvement-20261207/REVIEW_HANDOFF.md)에 있다.
- **순위 판정** — 8분과 독립 블라인드637항목, 고정40+역사5 및 두 보존 후보군 교차 재생으로 첫 후보·단1회 재시도를 검사했다. 같은 후보군 한국어 nDCG는0.81118→0.82360→0.83473으로 절대 기준0.863에 미달하여 **모두 기각**했다. `ranking.py`는 `1675efb`와 정확히 같은 bytes로 복구했고 한글 전용 순위 hooks도 뺐다. 한국어 학술 관련도 목표는 미해결이다. 공급자 장애·영어 불변·한국어 재현율 일부 손실과 절대 기준의 한계는 [검증 기록](benchmarks/search-improvement-20261207.md)에 구분한다.
- **검증** — 수정 후 관련156건·Ruff 통과. S1 재측정은8천 합성 문서에서p95 0.114–0.135초, 내용·스키마·물리SHA 보존. LoC 실제3회는403, IA는영어/한국어 표본과 날짜식 수정 후 프랑스어 표본에서 각3건 metadata를 확인했다(원문0). 최종 런타임 `7110551` 로컬 전체3,998 pass·7 skip·경고6(337.19초), 테스트 시계만 결정화한 `000594f`의 [CI129](https://github.com/mogim0916/local-research-crawler/actions/runs/47815199152)는 Windows3,962 pass/43skip·Ubuntu3,883 pass/122skip(각 경고6) 및 Ruff·Node·22도구 전송·desktop·wheel·새venv 전단계 성공이다. Windows CI127의 시계 반올림 테스트 실패·결정화와 새 CI는 구분한다. 지정 Claude R3는 같은 Opus5.5/xhigh/1M·읽기 전용으로12턴 최종 approve, 열린P1/P2=0이다. 근거는 `claude-closure-3/`에 있다. 근거는 `tmp/search-improvement-20261207/`에 보존한다.
- **운영·남은 일** — 운영 서버·터널·설치판·프로필·`.env`·DB·수집 원문은 그대로다. [PR #10](https://github.com/mogim0916/local-research-crawler/pull/10)을 ready for review로 전환했고 미병합이다. 최종 검사·지정 검토·기록 인계를 완료했으며 설치판 반영은 별도다. 형태소/의미 검색·번역·OCR·한국 고전 전용 API·운영 규모 infix 재현율/지연은 미지원·미측정이며, 사전순 첫5만 어휘 이후는 놓칠 수 있다. 새 학술 순위는 더 큰 독립 한국어 질의군·공급자 조건을 맞춘 후속 설계가 필요하다.

## 다음 작업

새 요청의 범위에 맞춰 [유지보수 안내](MAINTENANCE.md)에서 진입점을 찾는다. 개선 작업 후보와 순서·완료 기준은 [개선 계획](IMPROVEMENT_PLAN.md)에 있다. 자동 시작·별도 서버 배포·추가 형식은 후속 후보이며 자동 실행할 작업 목록이 아니다.
