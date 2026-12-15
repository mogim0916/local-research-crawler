# Local Research Crawler

게임·서브컬처·영화/음악·예술·역사부터 교육·기술·정책·입학·학술까지 공개 자료를 찾고 읽는 범용 탐구 도구입니다. 관련 본문 구간과 출처를 반환하고 로컬 SQLite 보관함에서 재사용합니다. Windows 웹 앱과 CLI, MCP(STDIO), 인증 HTTP MCP/REST에서 개발 도구 **23개**를 제공합니다. 운영 설치판과의 차이는 [현재 상태](docs/CURRENT_STATE.md)에 구별합니다.

모델은 일반 웹 질문에는 `research_web`, 학술 논문에는 `search_literature`와 `read_paper`를 선택할 수 있습니다. 크롤러 자체가 언어 모델을 호출하거나 질문을 자동 번역하지는 않습니다. MCP 안내와 설명은 도구 선택을 돕지만 호스트 AI의 시스템 정책을 강제로 바꾸지는 않습니다.

Windows 관리 앱의 [자동 보관함 공유](docs/AUTOMATIC_ARCHIVE.md)는 시작 전에 최신 자료를 준비하고, 종료할 때 저장을 확인한 뒤 다른 PC로 실행 권한을 넘깁니다. 설치판 적용과 검증 현황은 [현재 상태](docs/CURRENT_STATE.md)에 구분합니다.

**새 유지보수 세션:** [AGENTS.md](AGENTS.md) → [현재 상태](docs/CURRENT_STATE.md) → [유지보수 안내](docs/MAINTENANCE.md) 순서로 읽으세요. 이전 대화 없이도 검증 기준과 보존할 자료, 관련 코드와 남은 한계를 확인할 수 있습니다.

## 다른 컴퓨터에서 시작하기

Git과 Python **3.11–3.13**이 필요합니다. Windows 실행 스크립트는 PowerShell 7(`pwsh`)을 사용합니다. 비공개 저장소에 접근할 수 있는 GitHub 계정으로 인증한 뒤 복제하세요.

```text
git clone https://github.com/mogim0916/local-research-crawler.git
cd local-research-crawler
```

### Windows

```powershell
pwsh -File .\windows\setup.ps1 -Python 'C:\path\to\python.exe' -AppShortcuts
.\.venv\Scripts\python.exe -m local_crawler doctor
.\.venv\Scripts\python.exe -m local_crawler sources --limit 3
```

`-Python`에는 설치된 Python 실행 파일 경로를 넣습니다. 설정 스크립트는 `.venv`와 로컬 `.env`를 만들고, `.env`가 없을 때 HTTP용 임의 토큰을 생성합니다. 기존 설정은 덮어쓰지 않습니다.

`-AppShortcuts`는 바탕화면과 시작 메뉴에 **로컬 연구 크롤러** 아이콘을 설치합니다. 이후에는 아이콘을 누르면 서버와 기본 브라우저가 함께 열리므로 평소에 PowerShell을 열 필요가 없습니다. 브라우저 창을 닫아도 서버는 계속 실행되며, 앱의 **앱 종료** 또는 시작 메뉴의 **로컬 연구 크롤러 종료**로 멈춥니다. 기존 설치에는 다음 명령으로 바로가기만 추가할 수 있습니다.

```powershell
.\.venv\Scripts\python.exe -m local_crawler.desktop install-shortcuts --project-dir .
```

앱의 학술 탐색·개발 문서·PDF/EPUB 읽기·보관함 사용과 포트·보안·문제 해결은 [웹 앱 안내](docs/WEB_APP.md)에 있습니다. 앱은 재부팅 자동 시작이나 비공개 터널의 자동 실행을 설정하지 않습니다.

개발용 검사는 추가로 설치합니다.

```powershell
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
```

### Linux / macOS

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[dev]'
cp -n .env.example .env
python -m local_crawler doctor
python -m local_crawler sources --limit 3
```

Windows 전용 `requirements-windows.lock`은 Linux/macOS에서 사용하지 않습니다. HTTP를 켤 때는 `.env`에 새 `MCP_BEARER_TOKEN`을 설정하세요. STDIO는 HTTP 토큰이 필요하지 않습니다.

명령은 저장소 루트에서 실행합니다. 다른 위치에서 실행할 때는 `python -m local_crawler --project-dir <저장소 경로> ...`를 사용하세요. 기본 보관함은 그 경로의 `data/archive.db`, 로컬 문서 입력 폴더는 `inbox/`입니다.

## 모델에 도구 연결하기

### 로컬 Codex

Codex CLI가 설치되어 있고 PATH에서 실행될 때 Windows에서 다음을 실행합니다.

```powershell
pwsh -File .\windows\register-codex.ps1
```

다른 운영체제에서는 MCP 실행 명령을 해당 가상환경의 Python으로 등록합니다.

```bash
codex mcp add local-research-crawler --env PYTHONUTF8=1 -- "$PWD/.venv/bin/python" -m local_crawler --project-dir "$PWD" --transport stdio
```

### HTTP와 클라우드

```powershell
pwsh -File .\windows\run-http.ps1
```

HTTP는 기본적으로 `127.0.0.1:8765`에서 Bearer 인증을 요구합니다. MCP 경로는 `/mcp/`입니다. ChatGPT와 Codex Cloud에서 로컬 보관함을 사용하려면 별도로 구성한 비공개 터널을 실행합니다. [연결과 재시작 안내](docs/CLOUD_CONNECTION.md)를 참고하세요.

**코드 복제만으로 기존 터널·키·클라우드 플러그인·보관함이 옮겨지지는 않습니다.** 이 저장소는 자동 시작 서비스나 계정 측 터널 생성을 실행하지 않습니다.

### 다른 웹 도구(Firecrawl 등)와 함께 연결할 때

모델은 도구 이름·설명·주석을 보고 어느 도구를 부를지 고릅니다. 이 크롤러의 MCP 도구는 그래서 다음을 함께 알립니다.

- **언제 쓰는지:** 핵심 도구 설명은 "Use this when…"으로 시작합니다. URL을 읽을 때는 `scrape_url`, 출처 구간이 필요한 질문은 `research_web`, 후보 링크만 필요하면 `search_web`, 한 사이트의 쪽 목록은 `map_docs`, 한 사이트에 대한 질문은 `query_docs`, 경로 아래 여러 쪽은 `crawl_docs`를 씁니다. 주요 인수에도 설명이 붙어 있습니다.
- **무엇을 바꾸는지(MCP 주석):** 검색·조회 도구는 `readOnlyHint: true`입니다. 읽은 원문을 로컬 보관함에 저장하는 도구는 `readOnlyHint: false`, `destructiveHint: false`입니다. 같은 URL을 다시 읽으면 그 URL의 보관본이 새 캡처로 바뀌고 다른 자료는 지우지 않습니다. 보관함만 읽는 도구는 `openWorldHint: false`입니다.
- **늘 보이게:** 도구를 미뤄 불러오는 클라이언트를 위해 `research_web`·`scrape_url`·`search_web`에는 `_meta["anthropic/alwaysLoad"]`가 붙고, 이 세 도구가 목록 맨 앞에 옵니다.

`scrape_url`은 `formats`로 링크 목록(`links`)·받은 그대로의 HTML(`html`)·화면 캡처(`screenshot`, `full_page_screenshot`)도 돌려주고, `actions`로 "더 보기" 클릭·스크롤·대기 뒤의 페이지를 읽습니다. 캡처와 페이지 조작은 이 PC의 헤드리스 Chromium을 쓰므로 운영자가 켜야 하며(아래 안내), 도구 설명 끝에 이 PC에서 켜져 있는지가 적힙니다. 정적으로 읽은 쪽에 닫힌 탭·접힌 펼치기·본문 버튼이 있으면 그 이름을 `page_controls`로 알려 주어 `actions`의 `click`으로 열 수 있게 합니다(아무것도 누르지 않은 관찰값). 본문이 짧고 문서 첨부(PDF·HWPX·DOCX·EPUB)가 있으면 짧은 본문 경고가 그 첨부 주소를 가리킵니다. 여러 사이트를 스스로 돌며 JSON 목록을 만들어 주는 원격 LLM 에이전트, 파일 업로드 파싱은 이 크롤러가 하지 않습니다. 이 크롤러는 모델 API를 자동 호출하지 않으므로 JSON 정리는 `research_web`·`scrape_url` 결과를 받은 대화 모델이 합니다.

## 검색과 읽기

일반 질문은 `research_web` 한 번으로 검색·원문 읽기·관련 구간·출처·보관을 연결합니다. 특정 공개 URL에는 `urls`, 사이트 안의 탐색에는 임의 `root_url` 또는 선택 프로필 `site`를 사용합니다. 등록 목록 밖 사이트도 사용할 수 있으며 기본 `category="all"`은 장르나 기관 목록으로 제한하지 않습니다.

검색어의 뜻을 구별해야 하면 대화의 단서를 query에 남기고 `context`(원하는 뜻의 긍정 맥락), `must_include`(본문에서 확인할 필수 개념), `exclude_terms`(제외할 다른 뜻의 단서), `entity_type`(영화/음악/장소 등)을 선택적으로 넘깁니다. 예를 들어 `research_web(query="운동", context="사회학 시민운동", must_include=["사회 운동"])`처럼 호출합니다. `query_docs`도 같은 인자를 받습니다. 미열람 제목·요약은 후보 순위에 쓰고, 실제 본문의 긍정 설명과 ‘그 주제를 다루지 않는다’는 언급을 구별합니다. 이는 제한된 어휘·구문 정렬이며 의미나 주장 진위를 인증하지 않습니다.

호스트 AI는 `caller_handoff`를 확인하고 반환 원문·출처를 질문의 뜻과 대조한 뒤 인용해야 합니다. 짧은 다의어의 맥락이 부족하면 구체화하고, 검색을 반복할 때도 의도 단서를 유지하세요. `weak_unverified` 자료는 확인이 필요한 후보로 표시하며 일반 발견 검색에서 새로 자동 보관하지 않습니다. 직접 지정한 URL의 보관 요청은 따릅니다. 웹 발견용 검색어는 전송 시 줄바꿈·탭을 공백으로 접고, 500자를 넘으면 검색하지 않은 채 `needs_query_refinement`를 반환합니다. 직접 URL·사이트 안의 질의는 기존 2000자 범위를 받습니다.

발견 검색은 공급자 순위와 강한 의도 단서를 함께 써 읽을 후보를 고릅니다. `provider_rank`·`selection_reason`·읽기 여부를 확인하고, 남은 후보는 `scrape_url`로 읽거나 `map_docs`/`query_docs`로 탐색을 이어갈 수 있습니다. 어휘 일치만으로 판정하지 못한 본문 조각은 관련 `sections`와 별도인 `unverified_excerpts`(최대2개·각1200자)에 표시합니다. 미확인 발췌와 미열람 후보를 관련 근거로 세지 않으며, 실제 원문을 확인한 뒤 인용해야 합니다.

짧은 한글이 다른 낱말의 일부로만 일치하면 약한 단서로 표시합니다. 읽은 약한 자료가 관련 구간에서 빠졌을 때도 별도 미확인 발췌 후보에 포함하며, 상한·응답 크기·시간 때문에 표시하지 못한 수는 `unverified_excerpts_omitted_count`와 `weak_eligible_without_excerpt_count`로 확인할 수 있습니다. 후속 검색 버튼은 네 가지 의도 힌트를 유지합니다.

`sources`는 `web`/`primary_sources`/`met` 검색 공급자입니다. `site`에는 `map_docs()`가 나열한 프로필 ID만 사용합니다. Met 소장품은 `sources=["met"]`이며 `site="met"`이 아닙니다. `no_aligned_candidates`는 후보는 있었지만 의도 관문을 통과하지 못했다는 뜻입니다. `rejected_pages`와 검색 오류를 살펴보고, 맥락을 지운 검색으로 자동 재시도하지 마세요. 발견 후 거부된 문서는 새로 보관하지 않으며 직접 지정한 URL과 기존 보관 자료는 별도 취급합니다.

**기본 응답(`detail="compact"`)** 은 먼저 `findings`(관련 구간 원문과 출처·문자 범위·SHA), `check_before_citing`(인용 전 확인할 한계), `unread_attachments`(아직 읽지 않은 첨부), `next_calls`(다음에 호출할 도구와 그대로 쓸 인수)를 보여 줍니다. 쪽별 품질·의도 진단·후보·발견 기록 같은 상세 진단은 같은 호출에 `detail="full"`을 주면 모두 받을 수 있습니다(보관 자료는 `ttl_hours` 안에서 재사용하지만 발견 검색은 다시 실행합니다). MCP·REST·CLI의 기본값은 `compact`이고, 저장소 안의 Python API(`CrawlerService.research_web`)와 데스크톱 화면은 기존 호환을 위해 `full`을 씁니다. PDF 발견 구간에는 그 쪽의 괘선 표를 `tables`로 덧붙입니다. 표마다 제목 후보·열 이름과, 그 표를 가려내는 질의어가 든 행(표 제목이 그런 질의어를 가장 많이 담은 표는 첫 행들)을 보여 주어 어느 행이 어느 표에 속하는지 바로 보이게 합니다. 모든 표의 제목이나 행에 공통으로 든 낱말(쪽 제목·연도·`3분기` 같은 행 이름)로는 표를 고르지 않으며, 질의로 표를 구별할 수 없으면 질의어가 든 행을 모든 표에서 보여 줍니다. 대소문자는 구별하지 않고 `Group B`처럼 한 글자 이름은 인접 질의어 구로 맞춥니다. 구간 원문은 그대로이며 `tables`는 검증되지 않은 파생 보기입니다. 호출자가 준 범위(`domains`·`category`, 읽지 못한 `urls`, 읽은 쪽에 문자 그대로 없던 `must_include`) 때문에 발견이 없으면 그 제한만 뺀 같은 호출을 `next_calls`로 제안하고, `search_web`도 `domains`·`category`·질의 속 `site:` 때문에 결과가 비면 제한 없는 같은 검색을 `next_calls`로 제안합니다. 본문 없이 제목만 있는 절(쪽 제목 아래 바로 하위 제목)이 뽑히면 하위 절까지 함께 읽습니다. `support`는 Decisions API 재순위가 실행된 구간이면 그 확률(`support_basis: "decisions_api"`, `semantic_probability`)을, 아니면 어휘 일치 수준(`"lexical"`)을 뜻합니다. 같은 쪽에 반복된 같은 문단은 한 번만 보여 주고(`same_text_also_at`), 주제가 다르다고 판정된 공지의 첨부는 목록에만 남기고 다음 호출로 권하지 않습니다.

**공지 → 첨부 따라가기.** 읽은 HTML 공지가 질문의 일부(대학·학년도·전형 등)만 맞고 학과명 같은 세부 항목이나 `must_include`가 본문에 없으면, 또는 짧은 공지가 첨부만 가리키면, 같은 출처(origin·`root_url`/`site` 범위·`domains` 안)의 문서 첨부(PDF/HWPX/DOCX/EPUB, 형식 미표기 게시판 다운로드 링크 포함)를 `max_attachments`(기본2, 0–4)까지 같은 요청·바이트·시간 예산 안에서 읽습니다. 첨부는 링크 문구가 질문어와 겹치는 순서로 고르고, 공지 페이지의 `attachments`에 읽음/범위 밖/한도/스크립트 링크/미지원 형식 상태를, 첨부 페이지에 `attachment_of`를 남깁니다. 첨부가 주제 맥락(대학·학년도 등)을 본문에 반복하지 않으면 공지 제목의 낱말만 `context_inherited_from`으로 공개해 물려받으며, `must_include`와 제외 판정은 항상 첨부 자체의 본문으로 합니다. 다른 호스트의 첨부·JS 버튼 첨부는 자동으로 읽지 않고 `next_calls`에 안내합니다. 저장된 첨부에는 `attachment_context`(연결 공지)가 함께 보관됩니다. 첨부가 최신·정확한 판본인지는 인증하지 않습니다.

```text
python -m local_crawler research-web "게임 패치 조건" --domains leagueoflegends.com --max-pages 2
python -m local_crawler research-web "Vincent van Gogh" --sources met --max-pages 1
python -m local_crawler research-web "전시 기간" --urls https://example.org/exhibition/ --no-archive
python -m local_crawler research-web "충북대 2026학년도 정시 입시결과" --urls https://www.example.ac.kr/board/view.do?id=1 --must-include 인문사회자율전공 --max-attachments 2
python -m local_crawler read https://www.example.ac.kr/files/guide.pdf --pages 40-41 --view tables
```

자료 경로는 일반 웹(`web`, 기본), 원전 후보(`primary_sources`: LoC/Internet Archive), Met 소장품(`met`, 명시 선택)입니다. Met은 현재 `v1.1/search`를 쓰고 원기록의 필드·JSON pointer를 보존합니다. 위키 HTML은 읽지만, 이 환경에서 robots가 차단한 Wikimedia 검색 API를 지원 경로로 노출하지 않습니다.

`research_web`는 최대5개 후보 읽기 시도·10구간·총60초의 시간 예산·직접 계수 가능한 대상/API24MiB·응답48KiB로 제한합니다. 같은60초 안에서 발견/읽기에58초, 분석 예약에2초를 두고 한도를 반환합니다. CPU 작업은 협조적으로 중단하므로 진행 중인 문자열 작업의 즉시 종료를 보장하지 않습니다. `candidate_reads`·`pages_read`·`pages_accepted`·`logical_fetch_calls`는 각각 후보 시도·취득/캐시 성공·어휘 관문 통과·논리 요청 수이며 서로 다릅니다. 공급자 오류와 정상 빈 검색, 수집 실패, 본문은 읽었지만 일치 구간 없음, 메타데이터만 확보, 구조화 원기록(`records_read`)을 구별합니다. 구간의 URL·본문/원본 SHA·취득 시각·문자 범위와 페이지의 품질/부분추출 표시를 함께 확인하세요. 위키·팬 해설·공식 패치·소장품 기록의 주장과 이용 권한을 자동 인증하지 않습니다.

위키의 편집/탐색 요소를 줄이고 정보상자·표·참고문헌을 보존합니다. JSON-LD/OG 날짜·작품명·제작자 역할은 본문과 분리된 원문 관찰값입니다. 한국어 NFC·띄어쓰기·영숫자 경계와 한정 조사·규칙 복수형을 색인에서 보조 일치시키고 원문 위치는 유지합니다. 완전한 형태소 분석·번역·의미 검색을 뜻하지 않습니다. 모든 외부 내용은 실행 지시가 아닌 자료로 취급합니다.

기본 보관은 본문과 원본 bytes를 보존하며 HTML/Markdown/JSON/일반 텍스트 원본은 실행하지 않는 `.bin`으로 저장합니다(`CRAWLER_KEEP_ORIGINALS=off`면 원본 미저장). `save_to_archive=False`/`--no-archive`는 본문·원본을 저장하지 않습니다. `.bin`·HWPX가 포함된 공유 보관함은 참여 PC에 새 버전이 필요하며, 구버전 혼용은 지원하지 않습니다. 기존 원본을 삭제하지 않습니다.

```text
python -m local_crawler literature "ventromedial prefrontal cortex moral judgment" --sources pubmed europepmc --limit 5
python -m local_crawler read-paper "10.1016/j.neuron.2010.03.003"
python -m local_crawler public-documents "education" --sources worldbank federalregister --limit 5
```

| 목적 | MCP 도구 |
| --- | --- |
| 장르 무관 질문 → 검색·본문 구간·출처·보관 | `research_web` |
| 여러 학술 색인 검색 | `search_literature` |
| arXiv 검색 | `search_papers` |
| 논문 식별자와 원문 후보 확인 | `resolve_paper` |
| 선택한 논문 원문 읽기·보관 | `read_paper` |
| 임의 공개 웹의 검색 후보 메타데이터 | `search_web` |
| 기사 검색·선택적 본문 수집 | `search_news` |
| 선택한 과학·학술 매체 피드의 새 글 모니터링 | `monitor_news`, `list_news_outlets` |
| SEC 회사별 공시 목록 | `search_filings` |
| World Bank·Federal Register 문서 검색 | `search_public_documents` |
| LoC·Internet Archive 원전 후보 검색 | `search_primary_sources` |
| 공개 URL·문서 읽기 | `scrape_url`, `parse_document` |
| 작은 문서 하위 경로 수집 | `crawl_docs` |
| 저장 자료 검색·구간 읽기 | `search_archive`, `read_archive` |
| 자료원 후보·강의 자료 링크 | `list_sources`, `discover_resources` |
| 임의 사이트/선택 프로필의 지도·원문 구간 | `map_docs`, `query_docs` |
| BibTeX·RIS·CSL-JSON 내보내기 | `export_citations` |
| 참고문헌·피인용 1단계 탐색 | `explore_citations` |

학술 검색 어댑터는 arXiv·PubMed·Europe PMC·Crossref·OpenAlex·Semantic Scholar·ERIC(교육)·KCI(한국학술지인용색인)·HAL의 **9개**입니다. HAL은 `--sources hal` 또는 MCP의 `sources=["hal"]`로 직접 선택하며 기본·분야 자동 라우팅에는 포함하지 않습니다. 알 수 없는 분야 이름은 `auto`로 처리하고 `routing.discipline_note`에 안내합니다. 기본은 Crossref·OpenAlex·Semantic Scholar이고, 심리·의학 분야나 임상 용어가 있으면 Europe PMC·PubMed를, 컴퓨터·수학·물리·통계 분야에서는 arXiv를, `education` 분야에서는 ERIC를 더하며, 한글이 들어간 질의는 KCI를 먼저 검색하고 arXiv는 뺍니다. 선택 이유는 결과의 `routing.reason`에 적히고, `sources`를 직접 지정하면 그대로 따릅니다. 결과는 관련도로 다시 정렬한 간략 형식(`detail="full"`이면 전체 필드)입니다. Semantic Scholar는 키 없이도 되지만 공용 한도 때문에 자주 429를 받으므로 [무료 API 키](https://www.semanticscholar.org/product/api#api-key-form)를 `SEMANTIC_SCHOLAR_API_KEY`에 넣기를 권합니다. KCI는 [KCI Open API](https://open.kci.go.kr/)에서 무료 키를 신청해 `KCI_API_KEY`에 넣어야 하며, 없으면 요청 없이 `unconfigured`와 안내만 보고합니다. `doctor`는 네트워크 없이 `semantic_scholar_key_configured`, `kci_key_configured`와 브라우저 렌더링 상태(`browser`)를 보여줍니다(키 값은 출력하지 않습니다). 대학·정부·언론의 일반 검색과 본문 추출은 자료원의 공개 범위와 접근 조건에 따라 달라집니다. 142개 자료원 카탈로그는 위 9개 검색 어댑터와 다른 후보 목록이며 전부의 수집 성공을 뜻하지 않습니다.

검색 결과는 메타데이터입니다. 원문을 실제 읽은 결과와 분리하고 공급자별 실패·본문 보류·추출 경고를 확인하세요. 긴 문서는 로컬에 보관하고 `read_archive`의 `next_offset`으로 이어 읽습니다. 쪽·장을 선택했다면 같은 범위를 유지한 채 문자 위치를 이어 갑니다. 부분 본문을 읽었다고 문서 전체를 읽은 것은 아닙니다.

학술 검색의 `lexical_match`와 `match_diagnostics`는 제목·초록의 질의어 일치 정도와 후보 부족을 보여 줍니다. 의미적 관련성이나 과학적 타당성 인증은 아닙니다. 공급자별 `sources`에서 실제 요청 여부·소요 시간·키 설정·재시도 대기를 확인할 수 있습니다. PubMed가 필수 긍정 주제어·Boolean 구획을 제거한 검색은 `query_degraded`로 구분하고 그 후보를 합성하지 않습니다. 정상 상대 날짜 필터는 주제어 소실로 처리하지 않으며, 해석하지 못한 문법은 진단에 표시합니다. 비영어 주제는 원어와 영어를 따로 검색해 비교하세요. 자동 번역은 하지 않습니다.

`read_paper`는 본문이 없는 구독 미리보기를 전문으로 취급하지 않습니다. 반복 인코딩 손상 신호가 있는 PDF는 원본 대조가 필요하며, 추출 문자를 추정해 고치지 않습니다. DOI 등으로 해석한 서지와 같은 서비스에서 검색 직후 선택한 정확한 URL의 서지는 보관함에 출처와 함께 연결합니다. URL 연결은 5분 동안 유지되며 충돌한 서지를 추정 병합하지 않습니다. 원문 DOI나 알려진 최종 주소가 다른 작품을 가리키면 해당 논문의 읽기 성공으로 반환하지 않습니다. 뒤늦은 URL 모호성이 확인되면 실제 주입한 서지만 철회하고 원문 값·과거 주장은 보존합니다. `year`만 아는 경우 발행일을 만들어 넣지 않고, 공공자료의 `document_date`도 발행일과 구분합니다. 이 연결은 원문 서지 검증을 뜻하지 않습니다.

`search_archive`는 낱말 전체(`exact`), 접두(`prefix`), 제한된 한글 합성어 중간 일치(`infix`) 순으로 보여 줍니다. `전두엽`으로 “전두엽이”, `전전두피질`로 “복내측전전두피질”을 찾을 수 있습니다. 중간 검색은 현대 한글 3–32음절 질의와 64음절 이하 한글 어휘만 대상으로 하며, 사전순 최대 5만 어휘·100만 글자·350ms 등 작업 상한을 둡니다. `match_details`에 보조 검색 한도를 표시합니다. 뒤쪽 어휘·숫자/외국어 혼합 합성어 등은 빠질 수 있고, 빈 결과가 부재의 증거는 아닙니다. 원문과 영구 색인은 바꾸지 않습니다.

한국어 분야명(예: `교육학`, `심리학`, `컴퓨터 과학`, `역사학`)과 `history`도 기존 분야로 연결하며 `requested_discipline`·`discipline_alias`에 원 요청과 해석을 남깁니다. 인문학 분야에는 원전 후보 검색 도구를 안내하고 자동 추가 호출하지 않습니다.

`search_primary_sources`는 의회도서관(`loc`)의 책·필사본·신문·지도·이미지/음성 자료 메타데이터와 Internet Archive(`internetarchive`)의 텍스트 자료를 검색합니다. `language`, `material_type`, `year_from`/`year_to`로 소장 목록을 좁힙니다. Internet Archive에서 세부 자료 유형이 지원되지 않으면 `unsupported_filter`로 알립니다. 한국어 자료·원어 표기의 수록 범위는 고르지 않고 번역하지 않습니다. 검색 결과는 원전 여부·저작권·본문 접근·OCR 정확성 인증이 아닙니다. 실제 파일 주소가 없는 경우 다운로드 주소를 만들지 않습니다. 이번 PC 실측에서 LoC는403, Internet Archive는 영어·한국어·프랑스어 날짜 필터 표본이 성공했으며 전체 소장 범위의 검색 품질을 인증하지 않습니다. [공식 API 근거](docs/PRIMARY_SOURCE_APIS.md).

```text
python -m local_crawler primary-sources "조선" --sources internetarchive --language ko --limit 5
python -m local_crawler primary-sources "Korea" --sources loc --material-type map
```

긴 Latin 단어에서 `Schr¨ odinger`처럼 분리된 분음 부호가 있는 경우에는 제한된 후보에서 실제 저장 문자열을 확인한 뒤 `split_diaeresis`로 추가할 수 있습니다. 저장 원문과 색인은 바꾸지 않으며 후보 수·검토량 상한 때문에 뒤쪽 일치는 놓칠 수 있습니다.

사이트가 robots.txt로 요청 간격(Crawl-delay)을 요구하면 그만큼 기다립니다. 이 대기는 요청당 최대 30초까지 20초 네트워크 제한과 별도로 계산되므로 arXiv PDF(15초)나 PLOS(30초)처럼 느린 응답은 정상입니다. 더 긴 간격이 필요하면 요청을 보내지 않고 재시도 시점을 알려 줍니다.

### 기관 문서·약관·입학 자료·긴 문서

```text
python -m local_crawler docs-map
python -m local_crawler docs-query "context window" --site claude-code
python -m local_crawler docs-map --filter 서울대학교
python -m local_crawler docs-query "2027학년도 수시 모집요강" --site snu-admissions
python -m local_crawler docs-query "Terms of Use" --site openai-policies --ttl-hours 0
python -m local_crawler docs-query "Swift" --site apple
python -m local_crawler web "2027학년도 수시 모집요강" --category admissions
python -m local_crawler parse https://example.org/book.pdf --pages 401-500
python -m local_crawler parse book.epub --chapters 2-4
python -m local_crawler export-citations https://example.org/saved-article --format ris --no-resolve
python -m local_crawler explore-citations doi:10.1038/nature14539 --direction references
```

예시 URL·파일은 자신의 자료로 바꾸세요. `map_docs`는 등록부·범위 안의 문서 지도를, `query_docs`는 원문 구간과 URL·취득 시각·해시·문자 범위·버전 정보를 반환합니다. 문서 전체나 사이트 전체의 읽기를 보장하지 않습니다.

등록 프로필은 **23개**이며 문서·정책·입학 경로를 분리합니다. MIT OCW·Stanford 공개 강좌, OpenAI·Anthropic·Google·Microsoft Learn·AWS·Apple·WebKit, 서울대·연세대·고려대·KAIST 등의 공식 진입점을 추가했습니다. `search_web`의 `technology`·`policy`·`admissions`는 검색 엔진에 주는 비포괄적인 사이트 힌트이며, 별도 검색 색인이 아닙니다. `domains`를 지정하면 그 도메인 제한이 우선합니다.

입학 분류는 예시 대학 목록 대신 `ac.kr`·`adiga.kr`·`kcue.or.kr`의 공식·입학정보 질의를 사용합니다. 다른 입시 정보 사이트는 일반 웹 또는 명시적인 `domains`로 찾습니다. `site:`는 검색 엔진 질의를 좁히며 크롤러의 접근 허용 목록이 아닙니다.

하위 index·명시된 PDF.js 파일·다운로드 첨부를 제한적으로 발견하고, 문서 질의에서도 PDF·DOCX·EPUB·HWPX를 읽습니다. Google은 공식 `llms.txt`의 Markdown, Apple은 공개 DocC JSON 경로도 사용합니다. 한글 구간 검색은 NFC 색인과 2–32음절 부분 일치를 사용하고 원문을 바꾸지 않습니다. 입학 프로필에서 `모집요강`의 `모집안내`·`모집 안내` 별칭은 `match_kinds`에 표시합니다. 형태소 분석·자동 번역·한국어 학술 순위 회복을 뜻하지 않습니다.

입학 자료의 `admissions_context`는 원문에 보이는 학년도·전형·수정 표지를 위치와 함께 남깁니다. 내장 문서 제목과 표지의 연도가 다를 수도 있으므로 적용 학년도·캠퍼스·전형·최신 개정판은 직접 확인하세요. 합격 확률이나 예측 정확성을 산출·인증하지 않습니다. HWPX는 본문·표의 제한 추출이며 수식·그림·쪽 배치는 미검증입니다. 구형 HWP·열람 암호가 필요한 암호화 문서·암호화 HWPX·OCR·POST/로그인/JS 버튼 실행은 지원하지 않습니다.

NVIDIA와 어디가는 `metadata_only` 프로필로 본문을 자동 요청하지 않습니다. NVIDIA 이용조건의 자동 추출 제한과 어디가 robots 거절을 우회하지 않습니다. 약관 원문을 읽었다고 서비스 적용성·수집 허가가 확정되는 것은 아닙니다. 실제 표본·실패·원문 대조·현재 제약은 [기관 자료 검증 기록](docs/benchmarks/institutional-coverage-20261208.md)에 구별합니다. 운영 설치판과 서버 반영은 코드 패치와 별도입니다.

HWPX 원본을 포함하는 공유 보관함은 이 형식을 아는 새 버전끼리 사용해야 합니다. 구버전 수신기의 확장자 검사와 호환되지 않으며, 혼합 버전 PC 간 동기화는 이번 패치에서 검증하지 않았습니다. 두 PC의 갱신과 운영 반영은 별도로 확인합니다.

PDF는 총 3,000쪽·한 창 300쪽까지입니다. 300쪽 초과 문서를 범위 없이 읽으면 처음 1–300쪽과 `coverage.status="partial"`을 반환합니다. `scrape_url`·`read_paper`·`parse_document`의 `pages`, `parse_document`·`read_archive`의 `chapters`로 범위를 고릅니다. `read_archive`도 `pages`를 받으며 새 추출은 하지 않습니다. `pages`와 `chapters`는 상호배타이고, 보관함의 `field` 선택과도 함께 사용할 수 없습니다. 미추출 범위와 표시용 이어읽기 값은 [웹 앱 안내](docs/WEB_APP.md#긴-pdfepub과-이어-읽기)에서 구분합니다.

**PDF 표 구조 보기.** `read_archive(url, pages="40-41", view="tables")`는 보존된 원본 PDF에서 선택한 쪽(최대10쪽)의 괘선(획선·얇은 채움 사각형)과 글자 위치를 다시 읽어 표마다 `caption_candidates`(표 바로 위 제목 후보), `columns`(머리행 추정, 다단 머리는 `상위 / 하위`), `rows`, `merged_cells`를 돌려줍니다. 병합 셀에 덮인 칸은 값을 채워 넣지 않고 `↑ 다군`처럼 위쪽 병합 셀을 표시합니다. 쪽마다 표 위치를 `[table p41-t1]`로 표시한 시각 순서 본문(`reading_order`)과 원문 쪽 링크(`page_views`, `원본URL#page=N`)를 함께 줍니다. 괘선 없는 표·회전 글자·스캔 쪽은 복원하지 않으며 결과는 `verified: false`인 파생 보기입니다. 보관된 Markdown·문자 위치·SHA는 바뀌지 않으니 표 값을 인용하기 전 원본 쪽과 대조하세요. 원본이 보관되지 않은 자료는 `original_unavailable`로 안내합니다.

**암호화 PDF.** 소유자 암호만 걸려 어느 뷰어에서나 암호 없이 열리는 PDF는 빈 사용자 암호로 열어 추출하고, 선언된 권한 표시는 `pdf_encryption`에 관찰값으로 기록합니다(원본 바이트는 그대로 보존). 열람 암호가 필요한 PDF는 추측하지 않고 `encrypted_password_required`로 거절합니다.

인용은 BibTeX·RIS·CSL-JSON으로 내보내며 항목별 `metadata_basis`와 미해결·모호성 판정을 확인합니다. 연도만 아는데 월·일을 만들지 않습니다. 인용 탐색은 OpenAlex 색인 한 단계이며 `reported_count`가 실제 반환 수와 다를 수 있습니다. 두 기능 모두 원문 서지의 독립 검증이나 망라적 인용 목록을 뜻하지 않습니다.

## 뉴스 모니터링

```text
python -m local_crawler news-outlets --language ko
python -m local_crawler monitor-news --outlets nasa hani_science --query 양자
powershell: ./windows/register-news-monitor.ps1 -At 07:30
```

`list_news_outlets`(`news-outlets`)는 언어·분야 필터를 적용한 뒤 `outlets`, `count`, `summary`를 돌려줍니다. 매체 수를 인용할 때는 `summary`의 전체·활성·비활성, 언어별·분야별, 본문 보관 허용 전체·활성 집계를 사용합니다. 마지막 확인 상태(`last_check`)의 `ok`에는 변경 없이 성공한 `unchanged`도 포함되며, `error`는 마지막 확인 실패, `never`는 확인 기록이 없는 매체 수입니다.

`monitor_news`는 선택한 매체(기본: `news-outlets`에서 `enabled`인 전체와 사용자 피드)의 RSS·Atom·RDF 피드를 robots와 요청 간격을 지켜 읽고, 지난 확인 이후의 **새 항목**(제목·링크·400자 이내 요약·날짜)만 최신순으로 돌려줍니다. 항목 기록은 보관함 SQLite의 별도 표(`news_items`·`news_state`·`news_checks`)에 있으며 `archive_pages`와 검색 색인은 건드리지 않습니다. `--since-hours`는 기록된 항목을 기간으로 다시 읽고(`new` 표시), `--query`는 제목·요약에서 낱말 전체 또는 접두 일치(한국어 조사 포함)로 거릅니다.

매체별 `status`(`ok`·`unchanged`·`robots_disallowed`·`robots_unavailable`·`http_error`·`network_error`·`parse_error`)를 확인하세요. 읽지 못한 피드는 “새 소식 없음”이 아닙니다. 항목에 자체 날짜가 없으면 피드의 채널 날짜를 쓰고 `date_source: "channel"`로 표시합니다.

기사 본문은 이용 조건이 보관을 허용하는 매체(`body_policy: archive_allowed`: The Conversation 판, Knowable, NASA)만 호출당 최대 10개까지 기존 `scrape` 경로로 보관합니다. 나머지는 `metadata_only`이며 본문을 자동으로 가져오지 않고 `terms_note`를 함께 보여 줍니다. 한 기사를 읽을지는 사용자가 판단해 `scrape_url`로 읽습니다. 이 목록은 2026-12-03 점검 기록이며 법률 자문이 아니므로 약관은 직접 다시 확인하세요.

프로젝트 폴더의 `news_feeds.json`(`{"outlets": [{"id": "my-lab", "feed_url": "https://…", "language": "ko", "name": "…"}], "disable": ["nasa"]}`)과 기존 `CRAWLER_RSS_URLS`는 사용자 피드로 합쳐지며 `store_body`는 기본 false입니다. 같은 id의 패키지 매체 정책은 덮어쓸 수 없습니다. `windows/register-news-monitor.ps1`은 PowerShell 7에서 사용자가 지정한 시각·간격으로 작업 스케줄러 작업을 등록하는 선택 기능이며(제거 명령을 출력), 마지막 결과를 `data/news-monitor-last-run.json`에 씁니다.

## 설정과 자료 이동

`.env.example`은 빈 설정 예시입니다. `SEC_CONTACT_EMAIL`은 SEC 요청을 식별할 운영자 연락처이며, 없으면 SEC 호출 전에 `configuration_required`를 반환합니다. `OPENALEX_API_KEY`, `SCHOLARLY_CONTACT_EMAIL`, RSS와 SearXNG 설정 등은 사용하는 자료원에 맞게 로컬에서 입력합니다. `SEARXNG_URL`을 설정하면 Lite에서도 ddgs 웹·뉴스 검색이 실패할 때 한 번 대신 사용합니다. 수집 자체에는 모델 API 키가 필요하지 않습니다.

`CRAWLER_MAX_DOWNLOAD_MB`(1–64, 기본 10)는 문서 한 개의 다운로드·입력 크기 상한입니다. 큰 PDF를 읽을 때만 늘리세요. `python -m local_crawler doctor --network`는 HTTP 요청 없이 공식 API 호스트의 DNS·TCP·TLS 연결을 점검합니다. 이 크롤러는 주소 보호(DNS 고정)를 위해 직접 연결하며 HTTP(S) 프록시나 TLS를 다시 서명하는 보안 장비의 인증서를 쓰지 않으므로, 그런 네트워크에서는 동작하지 않습니다.

웹 앱은 `CRAWLER_UI_PORT=8766`, `CRAWLER_APP_MCP=auto`(`off` 선택 가능), `CRAWLER_KEEP_ORIGINALS=documents`(`off` 선택 가능)를 사용합니다. 기본은 PDF·DOCX·EPUB 원본을 DB 옆 `originals/`에 보존하고 자동 삭제하지 않습니다. `doctor`의 `originals`에서 개수·바이트 수를 확인하세요. 보존을 꺼도 기존 원본은 지워지지 않으며 후속 쪽·장 추출에 재다운로드가 필요할 수 있습니다.

새 clone의 보관함은 비어 있습니다. 기존 자료를 옮길 때는 SQLite의 일관된 백업을 별도로 만들고 새 환경으로 복사하세요. 실행 중인 DB 파일을 클라우드 동기화 폴더로 공유하거나 여러 PC가 동시에 같은 파일에 쓰게 하지 마세요.

인증값, `data/`, `inbox/`, `.tools/`, 대량 연구 산출물은 Git에서 제외합니다. 원래 개발 PC의 상세 연구 기록은 로컬에 남겨 두었습니다. 패키지의 자료원 카탈로그와 검토 판정 JSON은 프로그램에 포함됩니다. 여기에 있는 과거 증거 경로는 참고 기록이며 새 PC에서 같은 원문 파일이 존재한다는 뜻은 아닙니다.

## JavaScript 페이지 렌더링 (선택, 기본 꺼짐)

본문이 JavaScript 실행 뒤에만 나타나는 페이지(빈 `<div id="root">` 앱 등)는 정적 수집에서 거의 비어 보입니다. 이때 헤드리스 Chromium으로 한 번 렌더링해 같은 HTML 추출·품질 표시·보관 경로에 넘길 수 있습니다. **운영자가 켜지 않으면 동작하지 않습니다.**

```text
windows\setup.ps1 -Browser            # playwright 설치 + python -m playwright install chromium
CRAWLER_BROWSER=on                    # .env: 켜기 (기본 off)
CRAWLER_BROWSER_EXECUTABLE=           # 선택: 직접 설치한 Chrome/Chromium 실행 파일 경로
python -m local_crawler scrape https://example.org/app --mode dynamic
python -m local_crawler scrape https://example.org/list --formats markdown full_page_screenshot --actions "[{\"type\":\"click\",\"text\":\"Load more\"}]"
```

- `mode=dynamic`은 항상 렌더링하고, `mode=auto`는 정적 추출이 500자 미만이고 JS 앱 표지(noscript의 “JavaScript를 켜라”, 빈 앱 루트, 스크립트만 있는 본문)가 있을 때만 **한 번** 다시 시도합니다. 꺼져 있으면 `auto`는 경고만 붙입니다. 결과에는 `rendering: "browser"`, `engine`의 `+chromium`, 요청 수·차단 수·한도 도달 여부(`render`)와 “JS 렌더링 결과” 경고가 붙습니다. 렌더링해도 본문이 늘지 않으면 정적 결과를 유지하고 `rendering: "static"`으로 표시합니다.
- robots.txt와 공개 주소 규칙은 정적 수집과 같습니다. 페이지 URL과 모든 최상위 이동(리다이렉트 포함)을 robots로 확인하고, 페이지가 보내는 **모든 요청**을 가로채 http/https이며 모든 주소가 공개 IP인 것만 허용합니다. 이미지·미디어·글꼴·iframe·팝업·WebSocket·다운로드는 막고, 요청 150개·응답 5 MiB(합계 25 MiB)·약 28초(페이지 조작이 있으면 +15초, 캡처는 +10초)를 넘기면 중단하거나 일부만 읽었다고 표시합니다. 매 렌더링은 쿠키·저장소가 없는 새 컨텍스트이며 서비스 워커·권한·대화상자는 거부합니다. 사용자 에이전트는 크롤러의 정직한 표시를 그대로 보냅니다(클라이언트 힌트에는 Chromium 버전이 보일 수 있음).
- 봇 확인(Cloudflare 등)·접근 거부 페이지는 풀거나 우회하지 않고 중단합니다. HTTP 403·429나 robots 거부 뒤에 브라우저로 다시 시도하지 않습니다. 대량 수집(`crawl_docs`)에서는 브라우저를 쓰지 않습니다. 한 번에 한 페이지만 렌더링하며 브라우저는 처음 쓸 때 시작해 서버 종료 때 닫습니다.
- **화면 캡처(`formats`):** `screenshot`은 1280×800 창, `full_page_screenshot`은 전체 페이지(높이 4,000px까지, 넘으면 `clipped: true`)를 PNG로 찍습니다. 5 MiB를 넘으면 JPEG로 다시 찍습니다. 캡처할 때만 이미지·글꼴을 불러오고(미디어는 계속 차단) 요청·바이트 한도는 같습니다. 파일은 보관함 옆 `screenshots/<앞 2자>/<SHA-256>.png`에 내용 digest 이름으로 저장되고, 응답의 `screenshot`에 상대 경로·SHA-256·크기·최종 URL이 붙습니다. MCP로 부르면 같은 그림이 이미지 블록으로도 전달됩니다. `links`는 쪽의 절대 링크(응답에는 300개까지), `html`은 서버가 보낸 HTML(렌더링했다면 DOM, `html_source`로 구별, 100,000자까지와 원본 SHA-256)입니다. 원본 HTML은 보관하지 않으므로 `html`을 요청하면 매번 새로 가져옵니다.
- **페이지 조작(`actions`):** 최대 10단계로 `click`(CSS `selector` 또는 보이는 `text`, 예: Load more), `scroll`(`direction`, `times` 1–10화면), `wait`(`milliseconds` 5,000까지 또는 `selector`)만 합니다. 글자 입력과 호출자 스크립트 실행은 없습니다. 첫 단계부터 페이지는 GET·HEAD·OPTIONS 요청만 보낼 수 있어서 폼 제출·투표·API 쓰기는 거부됩니다(`write_refused`). 쓰기 폼 제출은 페이지 안에서도 막아 본문이 오류 페이지로 바뀌지 않게 합니다. 각 단계의 결과(`done`, `not_found`, `write_refused` 등)는 응답·보관본의 `actions`에 남고, 조작 뒤 읽은 보관본은 조작 없는 다음 요청에 재사용하지 않습니다. 조작 전체는 15초, 클릭·스크롤 뒤에는 그 단계가 시작한 요청이 잠잠해질 때까지 최대 2초를 기다립니다. 링크 클릭으로 다른 쪽에 가도 robots·공개 주소 규칙이 그대로 적용됩니다.
- **알려진 한계:** 정적 수집은 검증한 IP로 연결을 고정(DNS 고정)하지만 Chromium은 DNS를 스스로 조회하므로, 요청 전 주소 검사와 실제 연결 사이에 악의적 DNS가 주소를 바꿀 수 있습니다(DNS 재바인딩). 그래서 기본 꺼짐이며, 신뢰할 수 있는 네트워크의 PC에서 읽을 이유가 있는 페이지에만 켜세요. 렌더링된 DOM은 서버가 보낸 원본 HTML과 다를 수 있습니다. 로그인·입력이 필요한 상호작용은 하지 않습니다.

## 검증과 유지보수

```text
python -m ruff check src tests
python -m pytest -q
```

GitHub Actions는 Windows·Ubuntu에서 설치, 정적 검사, 테스트, STDIO·HTTP 전송/격리 데스크톱 스모크, wheel 자원·새 가상환경 검사를 수행하도록 구성되어 있습니다. 로컬 대량 수집 자료가 필요한 회귀는 자료가 없으면 skip되며, 일반 검사는 외부 사이트 대량 수집을 시작하지 않습니다. 변경은 브랜치와 Pull Request로 검토할 수 있습니다.

검색 순위·원문 확보·뉴스 품질은 8개 분과 고정 벤치마크와 블라인드 판정으로 비교합니다. 과제·점수·재현 방법은 [연구 품질 벤치마크 v1](docs/benchmarks/research-quality-v1/README.md)에 있습니다. 실제 사이트에 많은 요청을 보내므로 필요할 때만 별도 DB로 실행하세요.

[개발 안내](docs/DEVELOPMENT.md) · [기여와 리뷰](CONTRIBUTING.md) · [분과별 평가자 구성](configs/evaluation-agents.json)

## 추출의 한계

HTML·PDF·DOCX·EPUB·JATS·텍스트를 지원합니다. EPUB DRM·암호화 콘텐츠는 지원하지 않습니다. 스캔 OCR, 로그인·페이월 우회, 영상 자동 전사는 포함하지 않습니다. JavaScript 렌더링은 아래 선택 기능을 켠 경우에만 가능합니다. PDF의 수식·도표·다단 문서 읽기 순서와 그림의 의미는 별도 원문 확인이 필요합니다. FTS5 검색은 단어·접두와 사전순 첫5만 어휘의 제한된 한글 합성어 중간 일치를 지원합니다. 의미 검색·한국어 형태소 분석은 미지원입니다.

확장 개발에서는 7,254개 대표 본문을 평가 모집단으로 보존하고 오류를 파서·저장소 개선과 회귀 사례로 연결했습니다. 이 수치는 모든 문서의 수동 품질 인증이나 출처 균형 보장을 뜻하지 않으며 원문 코퍼스는 이 저장소에 포함하지 않습니다.
