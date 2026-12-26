# Local Research Crawler

게임·서브컬처·영화/음악·예술·역사부터 교육·기술·정책·입학·학술까지 공개 자료를 찾고 읽는 범용 탐구 도구입니다. 관련 본문 구간과 출처를 반환하고 로컬 SQLite 보관함에서 재사용합니다. 개발판의 MCP(STDIO·인증 HTTP)는 도구 **32개**를 제공합니다. Windows 웹 앱과 CLI, 인증 REST에서도 검색과 본문 읽기를 사용할 수 있습니다. 보관한 HTML의 내장 PNG와 PDF 한 쪽을 픽셀로 받으려면 MCP를 사용하세요. 운영 설치판과의 차이는 [현재 상태](docs/CURRENT_STATE.md)에 구별합니다.

모델은 일반 공개 웹 질문에는 먼저 `research_web`를 한 번 호출하고, 학술 논문은 `search_literature`로 찾은 뒤 `read_paper`로 읽습니다. 이미 아는 공개 URL의 본문에는 `scrape_url`을 사용합니다. 발견 검색은 질문을 자동 번역하지 않습니다. 선택형 OpenAI 웹 검색은 기본 `off`이며 기존 OpenAI 키가 있어도 명시적으로 켜야 합니다. `research_web`는 `CRAWLER_DECISIONS_API`가 `auto`(기본값) 또는 `on`이고 `OPENAI_API_KEY`가 설정되면 OpenAI Decisions로 관련도와 단어의 뜻을 재평가할 수 있습니다. MCP 안내와 설명은 호스트 AI의 도구 선택을 돕습니다. [공개 웹 검색 설정과 외부 전송 범위](docs/WEB_SEARCH.md)를 확인하세요.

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

## 검색과 읽기

개발판의 **웹 탐구**는 검색어에 한글이 있으면 한국어 자료를 우선하도록 검색 서비스에 요청합니다. 영문 검색어를 쓸 때는 **언어 힌트**에 `ko`를 넣으세요. 기본 Lite 검색에는 별도 API 키가 필요 없습니다. [한국어 검색 사용법](docs/WEB_SEARCH.md#한국어-자료-찾기) · [공개 질문 18개로 확인한 범위](docs/benchmarks/KOREAN_SEARCH.md)

개발판의 **주소로 읽기**에서 여러 URL을 순서대로 읽거나 HTML의 링크·표를 골라 보고 사이트의 일부 경로만 수집할 수 있습니다. [사용법과 한도](docs/PUBLIC_READING.md) · [#15와 비교한 검사 결과](docs/benchmarks/PUBLIC_READING.md)

**보관함을 공유한다면** 텍스트 없는 PDF를 `allow_visual_only=True`로 처음 저장하기 전에 모든 PC를 함께 갱신하세요. 구버전은 새 테이블이 있는 백업과 동기화 자료를 거부할 수 있습니다.

일반 질문은 `research_web` 한 번으로 검색·원문 읽기·관련 구간·출처·보관을 연결합니다. 이미 아는 공개 URL의 본문은 `scrape_url`로 읽고, 선택한 URL들의 관련 구간은 `research_web(urls=…)`로 찾습니다. 사이트 안의 탐색에는 임의 `root_url` 또는 선택 프로필 `site`를 사용합니다. 등록 목록 밖 사이트도 사용할 수 있으며 기본 `category="all"`은 장르나 기관 목록으로 제한하지 않습니다.

검색어의 뜻을 구별해야 하면 대화의 단서를 query에 남기고 `context`(원하는 뜻의 긍정 맥락), `must_include`(본문에서 확인할 필수 개념), `exclude_terms`(제외할 다른 뜻의 단서), `entity_type`(영화/음악/장소 등)을 선택적으로 넘깁니다. 예를 들어 `research_web(query="운동", context="사회학 시민운동", must_include=["사회 운동"])`처럼 호출합니다. `query_docs`도 같은 인자를 받습니다. 미열람 제목·요약은 후보 순위에 쓰고, 실제 본문의 긍정 설명과 ‘그 주제를 다루지 않는다’는 언급을 구별합니다. 기본 정렬은 어휘·구문 단서를 사용하며, `research_web`에서 활성화된 모델은 후보와 확보한 본문·구간의 의미 및 관련도를 재평가할 수 있습니다. 필수 개념이나 제외 조건을 무시하거나, 주제를 다루지 않는다고 명시한 문서를 우선할 수 없습니다. 주장 진위 확인과 미열람 원문 확인은 별도입니다.

호스트 AI는 `caller_handoff`를 확인하고 반환 원문·출처를 질문의 뜻과 대조한 뒤 인용해야 합니다. 짧은 다의어의 맥락이 부족하면 구체화하고, 검색을 반복할 때도 의도 단서를 유지하세요. `weak_unverified` 자료는 확인이 필요한 후보로 표시하며 일반 발견 검색에서 새로 자동 보관하지 않습니다. 직접 지정한 URL의 보관 요청은 따릅니다. 웹 발견용 검색어는 전송 시 줄바꿈·탭을 공백으로 접고, 500자를 넘으면 검색하지 않은 채 `needs_query_refinement`를 반환합니다. 직접 URL·사이트 안의 질의는 기존 2000자 범위를 받습니다.

발견 검색은 공급자별 결과 순서와 강한 의도 단서를 함께 써 읽을 후보를 고릅니다. `provider_rank`·`selection_reason`·읽기 여부를 확인하고, 남은 후보는 `scrape_url`로 읽거나 `map_docs`/`query_docs`로 탐색을 이어갈 수 있습니다. 어휘 일치만으로 판정하지 못한 본문 조각은 관련 `sections`와 별도인 `unverified_excerpts`(최대2개·각1200자)에 표시합니다. 미확인 발췌와 미열람 후보를 관련 근거로 세지 않으며, 실제 원문을 확인한 뒤 인용해야 합니다.

짧은 한글이 다른 낱말의 일부로만 일치하면 약한 단서로 표시합니다. 읽은 약한 자료가 관련 구간에서 빠졌을 때도 별도 미확인 발췌 후보에 포함하며, 상한·응답 크기·시간 때문에 표시하지 못한 수는 `unverified_excerpts_omitted_count`와 `weak_eligible_without_excerpt_count`로 확인할 수 있습니다. 후속 검색 버튼은 네 가지 의도 힌트를 유지합니다.

`sources`는 `web`/`primary_sources`/`met` 검색 공급자입니다. `site`에는 `map_docs()`가 나열한 프로필 ID만 사용합니다. Met 소장품은 `sources=["met"]`이며 `site="met"`이 아닙니다. `no_aligned_candidates`는 후보는 있었지만 의도 관문을 통과하지 못했다는 뜻입니다. `rejected_pages`와 검색 오류를 살펴보고, 맥락을 지운 검색으로 자동 재시도하지 마세요. 발견 후 거부된 문서는 새로 보관하지 않으며 직접 지정한 URL과 기존 보관 자료는 별도 취급합니다.

```text
python -m local_crawler research-web "게임 패치 조건" --domains leagueoflegends.com --max-pages 2
python -m local_crawler research-web "Vincent van Gogh" --sources met --max-pages 1
python -m local_crawler research-web "전시 기간" --urls https://example.org/exhibition/ --no-archive
```

자료 경로는 일반 웹(`web`, 기본), 원전 후보(`primary_sources`: LoC/Internet Archive), Met 소장품(`met`, 명시 선택)입니다. Met은 현재 `v1.1/search`를 쓰고 원기록의 필드·JSON pointer를 보존합니다. 위키 HTML은 읽지만, 이 환경에서 robots가 차단한 Wikimedia 검색 API를 지원 경로로 노출하지 않습니다.

`research_web`의 `max_pages`는 기본 3개, 최대 5개입니다. `max_read_attempts`를 생략하면 이 수만큼만 후보 읽기를 시도합니다. 추가 읽기를 허용할 때만 시도 한도를 늘리세요. 예를 들어 `--max-pages 2 --max-read-attempts 4`로 실행하면 읽기에 실패했을 때 같은 후보군에서 다음 자료를 시도합니다. 페이지 2개를 확보하거나 읽기 4회를 시도하면 멈추며, 후보나 공통 예산이 먼저 소진될 수도 있습니다.

한 번에 최대 10구간, 논리 요청 24회, 직접 계수하는 다운로드 24 MiB, 응답 48 KiB로 제한합니다. 총 60초 중 발견과 읽기에 58초, 분석에 2초를 배정합니다. 진행 중인 문자열 처리는 마감 뒤에 끝날 수 있습니다.

`limits`에서 후보 읽기 시도(`candidate_reads`), 취득·캐시 성공(`pages_read`), 관련성 검사를 통과한 페이지(`pages_accepted`), 논리 요청(`logical_fetch_calls`)을 구별하세요. 페이지를 확보해도 질문에 답하는 본문 구간이 없을 수 있습니다. 인용 전에는 `sections`의 문맥과 URL·취득 시각·문자 범위·본문 및 원본 해시·부분 추출 여부를 확인하세요. 자료의 주장과 이용 권한은 별도 확인이 필요합니다.

위키의 편집/탐색 요소를 줄이고 정보상자·표·참고문헌을 보존합니다. JSON-LD/OG 날짜·작품명·제작자 역할은 본문과 분리된 원문 관찰값입니다. 한국어 NFC·띄어쓰기·영숫자 경계와 한정 조사·규칙 복수형을 색인에서 보조 일치시키고 원문 위치는 유지합니다. 완전한 형태소 분석·번역·의미 검색을 뜻하지 않습니다. 모든 외부 내용은 실행 지시가 아닌 자료로 취급합니다.

기본 보관은 본문과 원본 bytes를 보존하며 HTML/Markdown/JSON/일반 텍스트 원본은 실행하지 않는 `.bin`으로 저장합니다(`CRAWLER_KEEP_ORIGINALS=off`면 원본 미저장). `save_to_archive=False`/`--no-archive`는 본문·원본을 저장하지 않습니다. `.bin`과 PDF·DOCX·EPUB 이외의 문서가 포함된 공유 보관함은 참여 PC에 새 버전이 필요하며, 구버전 혼용은 지원하지 않습니다. 기존 원본을 삭제하지 않습니다.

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
| 공개 URL·HTML 항목 선택·문서 읽기 | `scrape_url`, `parse_document` |
| 질문 없이 지정 URL 1~5개 읽기 | `batch_scrape` |
| 같은 사이트 경로 포함·제외 수집(50쪽까지, 바로 응답) | `crawl_docs` |
| 페이지에서 값과 근거 추출 | `extract_data` |
| 사이트 전체·긴 URL 목록 수집 작업(이어 하기 가능) | `start_crawl`, `crawl_status`, `cancel_crawl`, `list_crawl_jobs` |
| 저장 자료 검색·구간 읽기 | `search_archive`, `read_archive` |
| 보관된 공개 HTML의 내장 PNG·PDF 한 쪽 검토 | `read_source_image`, `read_pdf_page` |
| 자료원 후보·강의 자료 링크 | `list_sources`, `discover_resources` |
| 임의 사이트/선택 프로필의 지도·원문 구간 | `map_docs`, `query_docs` |
| BibTeX·RIS·CSL-JSON 내보내기 | `export_citations` |
| 참고문헌·피인용 1단계 탐색 | `explore_citations` |

학술 검색 어댑터는 arXiv·PubMed·Europe PMC·Crossref·OpenAlex·Semantic Scholar·ERIC(교육)·KCI(한국학술지인용색인)·HAL의 **9개**입니다. HAL은 `--sources hal` 또는 MCP의 `sources=["hal"]`로 직접 선택하며 기본·분야 자동 라우팅에는 포함하지 않습니다. 알 수 없는 분야 이름은 `auto`로 처리하고 `routing.discipline_note`에 안내합니다. 기본은 Crossref·OpenAlex·Semantic Scholar이고, 심리·의학 분야나 임상 용어가 있으면 Europe PMC·PubMed를, 컴퓨터·수학·물리·통계 분야에서는 arXiv를, `education` 분야에서는 ERIC를 더하며, 한글이 들어간 질의는 KCI를 먼저 검색하고 arXiv는 뺍니다. 선택 이유는 결과의 `routing.reason`에 적히고, `sources`를 직접 지정하면 그대로 따릅니다. 결과는 관련도로 다시 정렬한 간략 형식(`detail="full"`이면 전체 필드)입니다. Semantic Scholar는 키 없이도 되지만 공용 한도 때문에 자주 429를 받으므로 [무료 API 키](https://www.semanticscholar.org/product/api#api-key-form)를 `SEMANTIC_SCHOLAR_API_KEY`에 넣기를 권합니다. KCI는 [KCI Open API](https://open.kci.go.kr/)에서 무료 키를 신청해 `KCI_API_KEY`에 넣어야 하며, 없으면 요청 없이 `unconfigured`와 안내만 보고합니다. `doctor`는 네트워크 없이 `semantic_scholar_key_configured`, `kci_key_configured`와 브라우저 렌더링 상태(`browser`)를 보여줍니다(키 값은 출력하지 않습니다). 대학·정부·언론의 일반 검색과 본문 추출은 자료원의 공개 범위와 접근 조건에 따라 달라집니다. 142개 자료원 카탈로그는 위 9개 검색 어댑터와 다른 후보 목록이며 전부의 수집 성공을 뜻하지 않습니다.

검색 결과는 메타데이터입니다. 원문을 실제 읽은 결과와 분리하고 공급자별 실패·본문 보류·추출 경고를 확인하세요. 긴 문서는 로컬에 보관하고 `read_archive`의 `next_offset`으로 이어 읽습니다. 쪽·장을 선택했다면 같은 범위를 유지한 채 문자 위치를 이어 갑니다. 부분 본문을 읽었다고 문서 전체를 읽은 것은 아닙니다.

저장한 인용 구간을 다시 확인하려면 해당 구간의 `read_archive_hint`를 그대로 `read_archive`에 넘기세요. 예를 들어 문자 범위가 `[648, 703)`이면 CLI에서 `python -m local_crawler read URL --offset 648 --max-chars 100 --expected-content-sha256 HASH`로 열어 처음 55자를 비교합니다. `URL`과 `HASH`는 힌트의 `url`과 `expected_content_sha256`으로 바꾸세요. [다시 열기와 이어 읽기](docs/WEB_SEARCH.md#저장한-구간-다시-열기)에서 해시와 위치를 확인하는 방법을 설명합니다.

학술 검색의 `lexical_match`와 `match_diagnostics`는 제목·초록의 질의어 일치 정도와 후보 부족을 보여 줍니다. 의미적 관련성이나 과학적 타당성 인증은 아닙니다. 공급자별 `sources`에서 실제 요청 여부·소요 시간·키 설정·재시도 대기를 확인할 수 있습니다. PubMed가 필수 긍정 주제어·Boolean 구획을 제거한 검색은 `query_degraded`로 구분하고 그 후보를 합성하지 않습니다. 정상 상대 날짜 필터는 주제어 소실로 처리하지 않으며, 해석하지 못한 문법은 진단에 표시합니다. 비영어 주제는 원어와 영어를 따로 검색해 비교하세요. 자동 번역은 하지 않습니다.

`read_paper`는 본문이 없는 구독 미리보기를 전문으로 취급하지 않습니다. 반복 인코딩 손상 신호가 있는 PDF는 원본 대조가 필요하며, 추출 문자를 추정해 고치지 않습니다. DOI 등으로 해석한 서지와 같은 서비스에서 검색 직후 선택한 정확한 URL의 서지는 보관함에 출처와 함께 연결합니다. URL 연결은 5분 동안 유지되며 충돌한 서지를 추정 병합하지 않습니다. 원문 DOI나 알려진 최종 주소가 다른 작품을 가리키면 해당 논문의 읽기 성공으로 반환하지 않습니다. 뒤늦은 URL 모호성이 확인되면 실제 주입한 서지만 철회하고 원문 값·과거 주장은 보존합니다. `year`만 아는 경우 발행일을 만들어 넣지 않고, 공공자료의 `document_date`도 발행일과 구분합니다. 이 연결은 원문 서지 검증을 뜻하지 않습니다.

공개 HTML의 그림이 질문에 필요하면 `research_web` 또는 `scrape_url(include_source_images=True)` 응답의 `visual_unread`와 `read_source_image_hint`를 확인하세요. 힌트의 URL·취득 원본 SHA-256·자산 ID를 함께 넘기면 현재 보관본에서 원본 PNG 한 장을 검토용 MCP ImageContent로 받습니다. 취득 출처, 그림 해시·크기·HTML 위치·제목 경로와 작성자가 선언한 대체문구·캡션도 함께 제공됩니다. 응답의 `delivered_for_review`는 픽셀 전달을 뜻하며 글자 인식(OCR)이나 본문 인용 검증이 아닙니다. `read_archive(field="embedded_images")`에는 그림 목록의 메타데이터가 있습니다.

저장된 공개 정적 HTML과 현재 본문 범위를 확인하며, 파일 입력과 새 다운로드는 사용하지 않습니다. 저장을 끄거나 원본을 확인할 수 없으면 `visual_unavailable`을 반환합니다. 최초 지원 범위는 PNG 한 장, 원본 이미지 192 KiB, 최대 한 변 4096픽셀·총 400만 픽셀, MCP 결과 256 KiB입니다. 일반 텍스트 응답 한도는 48 KiB입니다. JPEG·GIF·APNG·SVG 및 지원 범위 밖 PNG 청크는 픽셀 응답을 보류합니다. 인증된 REST `/api/archive/source-image`는 메타데이터만 반환합니다. 로컬 MCP와 오프라인 모의 Responses 전달을 검증했으며, 실제 ChatGPT 호스트의 픽셀 전달은 미확인입니다. PDF 인용 보류는 아래 안내를 따릅니다.

`search_archive`는 낱말 전체(`exact`), 접두(`prefix`), 제한된 한글 합성어 중간 일치(`infix`) 순으로 보여 줍니다. `전두엽`으로 “전두엽이”, `전전두피질`로 “복내측전전두피질”을 찾을 수 있습니다. 중간 검색은 현대 한글 3–32음절 질의와 64음절 이하 한글 어휘만 대상으로 하며, 사전순 최대 5만 어휘·100만 글자·350ms 등 작업 상한을 둡니다. `match_details`에 보조 검색 한도를 표시합니다. 뒤쪽 어휘·숫자/외국어 혼합 합성어 등은 빠질 수 있고, 빈 결과가 부재의 증거는 아닙니다. 원문과 영구 색인은 바꾸지 않습니다. 보관된 PDF는 검색어와 일치하면 주소를 보여 주고 본문 발췌는 보류합니다. `read_archive`로 저장된 추출 텍스트를 읽을 수 있습니다.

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
python -m local_crawler parse 스캔.pdf --pdf-mode ocr
python -m local_crawler parse 공문.hwp
python -m local_crawler parse book.epub --chapters 2-4
python -m local_crawler export-citations https://example.org/saved-article --format ris --no-resolve
python -m local_crawler explore-citations doi:10.1038/nature14539 --direction references
```

예시 URL·파일은 자신의 자료로 바꾸세요. `map_docs`는 등록부·범위 안의 문서 지도를, `query_docs`는 원문 구간과 URL·취득 시각·해시·문자 범위·버전 정보를 반환합니다. 문서 전체나 사이트 전체의 읽기를 보장하지 않습니다.

텍스트를 추출할 수 있는 일반 PDF도 `research_web`의 `sections`와 `unverified_excerpts`, `query_docs`의 자동 구간에서는 보류합니다. `read_document_hint`에 표시된 PDF는 `parse_document`나 `scrape_url`로 직접 읽을 수 있습니다. `read_pdf_page_hint`가 있으면 MCP `read_pdf_page`에서 원하는 쪽을 열고 인용 전에 추출 텍스트와 대조하세요. 그림 전달로 자동 인용 보류가 해제되지는 않습니다.

등록 프로필은 **23개**이며 문서·정책·입학 경로를 분리합니다. MIT OCW·Stanford 공개 강좌, OpenAI·Anthropic·Google·Microsoft Learn·AWS·Apple·WebKit, 서울대·연세대·고려대·KAIST 등의 공식 진입점을 추가했습니다. `search_web`의 `technology`·`policy`·`admissions`는 검색 엔진에 주는 비포괄적인 사이트 힌트이며, 별도 검색 색인이 아닙니다. `domains`를 지정하면 그 도메인 제한이 우선합니다.

입학 분류는 예시 대학 목록 대신 `ac.kr`·`adiga.kr`·`kcue.or.kr`의 공식·입학정보 질의를 사용합니다. 다른 입시 정보 사이트는 일반 웹 또는 명시적인 `domains`로 찾습니다. `site:`는 검색 엔진 질의를 좁히며 크롤러의 접근 허용 목록이 아닙니다.

하위 index·명시된 PDF.js 파일·다운로드 첨부를 제한적으로 발견하고, 문서 질의에서도 [지원하는 문서](#읽을-수-있는-문서)를 읽고, 확인한 PDF는 직접 읽기 경로를 안내합니다. Google은 공식 `llms.txt`의 Markdown, Apple은 공개 DocC JSON 경로도 사용합니다. 한글 구간 검색은 NFC 색인과 2–32음절 부분 일치를 사용하고 원문을 바꾸지 않습니다. 입학 프로필에서 `모집요강`의 `모집안내`·`모집 안내` 별칭은 `match_kinds`에 표시합니다. 형태소 분석·자동 번역·한국어 학술 순위 회복을 뜻하지 않습니다.

입학 자료의 `admissions_context`는 원문에 보이는 학년도·전형·수정 표지를 위치와 함께 남깁니다. 내장 문서 제목과 표지의 연도가 다를 수도 있으므로 적용 학년도·캠퍼스·전형·최신 개정판은 직접 확인하세요. 합격 확률이나 예측 정확성을 산출·인증하지 않습니다. 한글 문서(HWP·HWPX)의 그림과 쪽 배치는 옮기지 않습니다. 암호화 문서와 POST/로그인/JS 버튼 실행은 지원하지 않습니다.

NVIDIA와 어디가는 `metadata_only` 프로필로 본문을 자동 요청하지 않습니다. NVIDIA 이용조건의 자동 추출 제한과 어디가 robots 거절을 우회하지 않습니다. 약관 원문을 읽었다고 서비스 적용성·수집 허가가 확정되는 것은 아닙니다. 실제 표본·실패·원문 대조·현재 제약은 [기관 자료 검증 기록](docs/benchmarks/institutional-coverage-20261208.md)에 구별합니다. 운영 설치판과 서버 반영은 코드 패치와 별도입니다.

PDF·DOCX·EPUB 이외의 문서 원본을 포함하는 공유 보관함은 이 형식을 아는 새 버전끼리 사용해야 합니다. 구버전 수신기의 확장자 검사와 호환되지 않으며, 혼합 버전 PC 간 동기화는 이번 패치에서 검증하지 않았습니다. 두 PC의 갱신과 운영 반영은 별도로 확인합니다.

PDF는 총 3,000쪽·한 창 300쪽까지입니다. 300쪽 초과 문서를 범위 없이 읽으면 처음 1–300쪽과 `coverage.status="partial"`을 반환합니다. `scrape_url`·`read_paper`·`parse_document`의 `pages`, `parse_document`·`read_archive`의 `chapters`로 범위를 고릅니다. `read_archive`도 `pages`를 받으며 새 추출은 하지 않습니다. `pages`와 `chapters`는 상호배타이고, 보관함의 `field` 선택과도 함께 사용할 수 없습니다. 미추출 범위와 표시용 이어읽기 값은 [웹 앱 안내](docs/WEB_APP.md#긴-pdfepub과-이어-읽기)에서 구분합니다.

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

`.env.example`은 빈 설정 예시입니다. `SEC_CONTACT_EMAIL`은 SEC 요청을 식별할 운영자 연락처이며, 없으면 SEC 호출 전에 `configuration_required`를 반환합니다. `CRAWLER_CONTACT`에 이메일이나 웹 주소를 적으면 방문하는 모든 사이트가 User-Agent에서 그 값을 볼 수 있습니다. 비워 두면 보내지 않지만, 위키백과처럼 연락처 없는 자동 수집을 거절하는 사이트는 읽지 못할 수 있습니다. `OPENALEX_API_KEY`, `SCHOLARLY_CONTACT_EMAIL`, RSS와 SearXNG 설정 등은 사용하는 자료원에 맞게 로컬에서 입력합니다. `SEARXNG_URL`로 운영자가 지정한 SearXNG를 연결할 수 있습니다. 일반 웹 발견의 공급자 순서와 선택형 OpenAI 웹 검색 설정은 [공개 웹 검색](docs/WEB_SEARCH.md)을 참고하세요. 수집과 `query_docs`는 모델 API 키 없이 작동합니다. `query_docs`는 재순위가 켜진 환경에서도 모델을 호출하지 않습니다.

`research_web`의 모델 재순위가 활성화되면 설정된 OpenAI Decisions 엔드포인트(`CRAWLER_DECISIONS_BASE_URL` 아래 `/decisions`)로 질문과 의도 단서, 후보 URL·제목·스니펫(최대 15개), 확보한 문서 미리보기(최대 5개, 각각 2,000자 이내)와 구간 발췌(최대 12개, 각각 900자 이내)를 단계별로 전송할 수 있습니다. 요청마다 `input_json`은 64 KiB 이내입니다. `CRAWLER_DECISIONS_API=off`이거나 키가 없으면 Decisions 요청을 보내지 않습니다. 재순위 요청이 실패하면 해당 단계는 결정론적 정렬을 유지하며, 활성 상태에서 `decision_api`로 실제 사용 여부와 폴백 사유를 확인할 수 있습니다.

`CRAWLER_MAX_DOCUMENT_MB`(1–64, 기본 50)는 문서 한 개, `CRAWLER_MAX_DOWNLOAD_MB`(1–64, 기본 10)는 웹페이지·JSON 등 나머지 응답 한 개의 크기 상한입니다. 응답이 문서인지는 실제로 받은 첫 부분으로 판단합니다. `python -m local_crawler doctor --network`는 HTTP 요청 없이 공식 API 호스트의 DNS·TCP·TLS 연결을 점검합니다. 이 크롤러는 주소 보호(DNS 고정)를 위해 직접 연결하며 HTTP(S) 프록시나 TLS를 다시 서명하는 보안 장비의 인증서를 쓰지 않으므로, 그런 네트워크에서는 동작하지 않습니다.

웹 앱은 `CRAWLER_UI_PORT=8766`, `CRAWLER_APP_MCP=auto`(`off` 선택 가능), `CRAWLER_KEEP_ORIGINALS=documents`(`off` 선택 가능)를 사용합니다. 기본은 문서 원본을 DB 옆 `originals/`에 보존하고 자동 삭제하지 않습니다. `doctor`의 `originals`에서 개수·바이트 수를 확인하세요. 보존을 꺼도 기존 원본은 지워지지 않으며 후속 쪽·장 추출에 재다운로드가 필요할 수 있습니다.

새 clone의 보관함은 비어 있습니다. 기존 자료를 옮길 때는 SQLite의 일관된 백업을 별도로 만들고 새 환경으로 복사하세요. 실행 중인 DB 파일을 클라우드 동기화 폴더로 공유하거나 여러 PC가 동시에 같은 파일에 쓰게 하지 마세요.

인증값, `data/`, `inbox/`, `.tools/`, 대량 연구 산출물은 Git에서 제외합니다. 원래 개발 PC의 상세 연구 기록은 로컬에 남겨 두었습니다. 패키지의 자료원 카탈로그와 검토 판정 JSON은 프로그램에 포함됩니다. 여기에 있는 과거 증거 경로는 참고 기록이며 새 PC에서 같은 원문 파일이 존재한다는 뜻은 아닙니다.

## 사이트 전체 크롤과 Firecrawl 호환 API

사이트 하나나 긴 URL 목록은 뒤에서 도는 작업으로 읽습니다. 상태는 보관함 옆 `jobs.db`에 저장하므로 프로그램이 꺼져도 남은 쪽부터 이어 합니다.

```text
python -m local_crawler crawl start https://example.org/docs/ --limit 500 --include "^/docs/"
python -m local_crawler crawl start --urls-file urls.txt
python -m local_crawler crawl status 작업ID
python -m local_crawler crawl export 작업ID --output result.md
```

- 웹 앱의 **사이트 수집** 화면과 MCP 도구 `start_crawl`·`crawl_status`·`cancel_crawl`·`list_crawl_jobs`도 같은 작업을 다룹니다.
- 처음 준 주소의 아래 경로만 읽습니다. 사이트 전체는 `--entire-domain`, 같은 도메인의 다른 호스트는 `--subdomains`, 바깥 링크 한 단계는 `--external`로 넓힙니다. 쪽수를 정하지 않으면 100쪽에서 멈춥니다.
- `--incremental`은 지난 작업 뒤 바뀌지 않은 쪽을 다시 받지 않습니다.
- robots.txt와 `Crawl-delay`를 지키고, 로그인·봇 확인·유료벽은 알리기만 합니다. 동시 요청 수와 간격은 `.env.example`의 `CRAWLER_MAX_CONCURRENCY`, `CRAWLER_PER_HOST_CONCURRENCY`, `CRAWLER_CRAWL_INTERVAL_MS`로 정합니다.

HTTP 서버(`--transport http`)는 Firecrawl v2와 같은 모양의 주소도 제공합니다. 공식 SDK에서 주소와 키만 바꾸면 됩니다. 키 자리에는 이 서버의 `MCP_BEARER_TOKEN`을 넣습니다.

```python
from firecrawl import Firecrawl
client = Firecrawl(api_key="MCP_BEARER_TOKEN 값", api_url="http://127.0.0.1:8765")
client.crawl("https://example.org/docs/", limit=50)
```

- 되는 것: `scrape`, `crawl`(시작·상태·오류·취소·진행 중 목록), `batch/scrape`, `map`, `search`(20개까지), `extract`(시작·상태), `parse`([아래 문서](#읽을-수-있는-문서)는 50 MB, HTML·TXT는 기본 10 MB까지)와 `parse/formats`, 웹훅.
- PDF 옵션: `parsers: [{"type": "pdf", "mode": "auto|fast|ocr", "maxPages": 1~300, "pages", "blocks", "pageMarkers"}]`을 `scrape`·`parse`·크롤·일괄 작업에서 씁니다. 글자 인식을 했는지와 읽지 못한 쪽은 `warning`과 `metadata.ocr`에 나옵니다. `blocks`의 신뢰도 값은 계산하지 않으므로 `null`입니다. PDF를 base64로 돌려받는 `parsers: []`는 오류로 알립니다.
- 아직 안 되는 것: 주소 없는 추출·추출 중 웹 검색, `actions`·`interact`, `monitor`, `agent`, 프록시·위치 지정, 크롤·일괄 작업의 `storeInCache=false`. 결과가 달라질 수 있는 옵션은 무시하지 않고 오류로 알리며, 없는 기능의 주소는 501로 답합니다.

### 근거가 있는 값 추출하기

```python
schema = {"type": "object", "properties": {"name": {"type": "string"}}}
page = client.scrape("https://example.org/", formats=[{"type": "json", "schema": schema}])
print(page.json, page.warning)
```

추출 모델의 기본값은 `CRAWLER_LLM=off`입니다. 이때는 추출을 위해 페이지를 외부로 보내지 않습니다. 페이지에 게시자가 넣은 구조화 자료에서 이름이 맞는 필드만 채웁니다. v2에서 모델이 필요한 형식은 `MODEL_OFF`로 거절합니다. 스키마를 준 `json`은 먼저 페이지에서 찾고, 값을 모두 확인할 수 없으면 단일 요청은 오류를, 크롤·일괄 작업은 경고를 돌려줍니다. MCP의 `extract_data`는 확인한 값까지 돌려줍니다.

모델을 쓰려면 프로젝트 설정에 `CRAWLER_LLM=on`을 넣고 서버를 다시 시작하세요. 기본 OpenAI 서버에는 `OPENAI_API_KEY`가 필요합니다. 입력과 출력 토큰에 따라 요금이 들며 하루 예상 비용 한도는 기본 1달러입니다(`CRAWLER_LLM_DAILY_USD`, UTC 기준). 요청한 항목이 절반 이상 비면 빈 항목만 한 번 더 물으므로 한 쪽에 두 번 호출할 수 있습니다. `python -m local_crawler model-usage`로 사용량을 봅니다. 이 컴퓨터에서 Ollama를 쓴다면 `CRAWLER_LLM_BASE_URL=http://127.0.0.1:11434/v1`과 `CRAWLER_LLM_MODEL`에 설치한 구조화 출력 지원 모델 이름을 지정하세요. 로컬 호출 비용은 0달러로 기록합니다.

모델이 켜져 있고 추출을 요청한 경우에만 해당 모델 서버로 공개 페이지의 주소·제목·선택한 글·구조화 자료, 업로드에서 읽은 글, 요청 문장과 스키마를 보냅니다. `null`은 근거를 확인하지 못했거나 형식에 맞지 않아 비운 값입니다. `metadata.evidence`는 근거, `metadata.missing`은 빠진 이유입니다. `said`는 검증되지 않은 모델 응답입니다. 원문에 있다는 것만으로 사실이 입증되지는 않습니다.

| v2 요청 | 지원하는 입력과 결과 |
| --- | --- |
| `scrape`, `batch/scrape`, `parse`의 `formats`와 `crawl`, `search`의 `scrapeOptions.formats` | `summary`는 요약, `json`은 `schema` 또는 `prompt`로 추출한 값, `question`은 `question`에 대한 `answer`, `highlights`는 `query`와 관련된 원문입니다. `query` 형식은 `prompt`와 `mode`(`freeform`·`directQuote`)를 받아 `answer`로 답합니다. |
| 본문 범위 | 값·질문은 공개 화면 전체, 요약·인용은 본문을 기본으로 읽습니다. `onlyMainContent`나 선택자를 지정하면 그 범위를 사용합니다. 문서는 전체를 읽습니다. |
| `POST /v2/extract`, `GET /v2/extract/{id}` | `urls`의 주소와 `/*` 경로를 합쳐 최대 100쪽을 읽고 하나의 결과로 합칩니다. `schema` 또는 `prompt`, `systemPrompt`, `showSources`, `ignoreInvalidURLs`, `allowExternalLinks`, `formats`를 뺀 `scrapeOptions`를 받습니다. `sources`의 키는 JSON 포인터입니다. |

명령줄에서는 `python -m local_crawler extract https://example.org/ --schema fields.json`처럼 씁니다. 표준 입력은 `--schema -`, 문장 요청은 `--prompt "도시 이름을 찾아 주세요"`입니다. MCP와 인증된 REST(`POST /api/extract-data`)에서는 주소를 최대 10개 넣습니다. 기본 45초 안에 끝나지 않으면 `job_id`로 `crawl_status`를 호출하세요.

여러 쪽을 읽는 작업은 저장한 답을 재사용합니다. 외부 모델이 처리한 직후 답을 저장하기 전에 프로그램이 중단되면, 재개하면서 같은 호출에 요금이 다시 들 수 있습니다. 실제 페이지 150쪽에서 잰 [정확도](docs/ROADMAP.md#4단계)도 참고하세요.

## 읽을 수 있는 문서

웹 주소, `inbox/` 폴더의 파일, API로 올린 파일을 같은 방식으로 읽어 Markdown으로 바꿉니다. 파일 이름보다 실제 내용으로 형식을 알아봅니다. 한 파일은 50 MB까지입니다.

| 문서 | 확장자 | 옮기는 것 |
| --- | --- | --- |
| PDF | `pdf` | 본문, 제목, 표. 한 번에 300쪽까지 `pages`로 나눠 읽음 |
| 한글 | `hwp`, `hwpx` | 본문, 표, 각주·미주 |
| Word·OpenDocument·RTF | `docx`, `docm`, `doc`, `dot`, `odt`, `rtf` | 제목, 본문, 목록, 표, 각주 |
| 발표 자료 | `pptx`, `pptm`, `ppsx`, `ppt`, `pps`, `pot`, `odp` | 슬라이드 순서대로 글, 표, 발표자 노트 |
| 표 계산 | `xlsx`, `xlsm`, `xls`, `xlsb`, `ods` (추가 설치 `sheets`) | 시트별 표와 저장된 계산 결과 |
| 표 텍스트 | `csv`, `tsv` | 표 |
| 전자책 | `epub` | 장 순서대로 본문. `chapters`로 나눠 읽음 |
| 이미지 | `png`, `jpg`, `tif`, `gif`, `bmp`, `webp`, `jp2`, `avif` 등 (추가 설치 `ocr`) | 그림 속 글자 |

문서 안의 그림과 도형, 매크로, 쪽 배치는 옮기지 않습니다. 매크로는 실행하지도 않습니다. 암호가 걸렸거나 작성자가 글자 복사를 금지한 문서는 열지 않고 이유를 알립니다. 인쇄나 편집만 막은 PDF는 읽습니다. 옮기지 못한 내용이 있으면 결과의 `warnings`를 확인하세요.

### 스캔 문서와 이미지의 글자 인식(OCR)

글자 정보가 없는 스캔 PDF와 이미지는 글자 인식을 설치해야 읽습니다. 저장소 폴더에서 한 번만 실행하세요. 두 번째 명령이 모델 약 45 MB를 내려받습니다. 그 뒤의 인식은 이 컴퓨터 안에서만 하며 문서를 밖으로 보내지 않습니다.

```text
python -m pip install -e ".[sheets,ocr]"      # 패키지로 설치했다면 pip install "local-crawler[ocr]"
python -m local_crawler.ocr_models
python -m local_crawler doctor                # "ocr"의 ready가 true면 준비 끝
```

PDF를 읽는 방법은 `pdf_mode`(명령줄은 `--pdf-mode`)로 고릅니다.

- `auto`(기본): 글자 정보가 있으면 그대로 읽고, 없는 쪽만 글자 인식을 합니다.
- `fast`: 글자 정보만 읽습니다. 가장 빠르지만 스캔한 쪽은 비어 있습니다.
- `ocr`: 모든 쪽을 그림으로 보고 읽습니다. 글자 정보가 깨진 PDF에 쓰세요.

스캔한 쪽만 들어 있는 HWPX도 읽습니다. 제한 시간 안에 앞쪽 그림부터 읽고, 몇 장까지 읽었는지 `warnings`에 알립니다.

글자 인식은 숫자와 비슷한 글자를 틀릴 수 있습니다. 금액·날짜·이름은 원본과 대조하세요. 도구 한 번은 약 50초 안에 답하므로 긴 스캔은 일부만 읽을 수 있습니다. 결과의 `ocr`에 인식한 쪽, 읽지 못한 쪽과 이유가 있고, `ocr.next_pages`를 `pages`에 넣어 다시 부르면 이어서 읽습니다.

## JavaScript 페이지 렌더링 (선택, 기본 꺼짐)

본문이 JavaScript 실행 뒤에만 나타나는 페이지(빈 `<div id="root">` 앱 등)는 정적 수집에서 거의 비어 보입니다. 이때 헤드리스 Chromium으로 한 번 렌더링해 평탄화(`flatten_rendered_html`)한 뒤 같은 HTML 추출·품질 표시·보관 경로에 넘길 수 있습니다. **운영자가 켜지 않으면 동작하지 않습니다.**

```text
windows\setup.ps1 -Browser            # playwright 설치 + python -m playwright install chromium
CRAWLER_BROWSER=off                   # .env: off (기본), auto (설치 시 사용, 없으면 off), on (필수)
CRAWLER_BROWSER_EXECUTABLE=           # 선택: 직접 설치한 Chrome/Chromium 실행 파일 경로
CRAWLER_BROWSER_CONCURRENCY=3         # 선택: 동시 렌더링 상한 (1-6, 기본 3)
python -m local_crawler scrape https://example.org/app --mode dynamic --wait-for-selector ".content"
python -m local_crawler capture-page https://example.org/app --output page.png --full-page
```

- `CRAWLER_BROWSER`는 `off`(기본), `auto`, `on`을 받습니다. `on`은 브라우저가 필수이며 없으면 `mode=dynamic`이 오류로 실패합니다. `auto`는 설치된 Playwright/Chromium 또는 시스템 Chrome이 감지되면 사용하고, 없으면 안내와 함께 `off`처럼 동작합니다. `doctor`는 브라우저를 실행하지 않고 감지 상태·실효 모드·동시성·이그레스 프록시 가능 여부를 정직하게 보고합니다.
- `scrape_url`·`/api/scrape`·CLI `scrape`는 선택적 `wait_for_selector`, `wait_ms`(0–30,000), `scroll`, `include_frames`, `mobile` 옵션을 받습니다. HTML 렌더링에만 허용되며 `mode=static`, 문서(`.pdf`/`.docx`/`.epub`/`.hwpx`), `pages`, `include_source_images=true`와 함께 쓸 수 없습니다. 서로 다른 렌더링 옵션으로 저장된 캐시는 다른 옵션 요청에 재사용하지 않습니다.
- `mode=dynamic`은 항상 렌더링하고, `mode=auto`는 `decide_render`가 `strong` 판정을 낸 경우에만 브라우저로 한 번 다시 시도합니다. 렌더링 결과는 단순 길이가 아니라 내용으로 정적 추출과 비교하며, 쿠키/동의 화면·오류 페이지·탐색 메뉴뿐인 결과나 정적 본문 대부분을 잃은 결과는 버리고 사유와 함께 정적 추출을 유지합니다. 정적 추출이 빈 페이지 오류를 냈더라도 `strong` 판정이면 브라우저가 한 번 기회를 얻습니다. HTTP 오류·robots 거부·봇 확인 뒤에는 절대 브라우저를 쓰지 않습니다.
- 결과에는 `rendering: "browser"`, `engine`의 `+chromium`, 요청 수·차단 수·한도 도달·사용한 옵션·안정화 사유(`settle_reason`)·선택자 발견 여부(`selector_found`)·iframe 포함/생략·shadow root·제거 요소·`partial` 여부(`render`)와 경고가 기록됩니다. `batch_scrape`와 `crawl_docs`는 정적 계약을 유지하며 브라우저를 쓰지 않습니다.
- `capture_page(url, full_page=False, mobile=False)`는 보관함이나 원본 저장소에 쓰지 않고 PNG 한 장을 촬영합니다. MCP는 PNG 이미지와 메타데이터(응답 256 KiB 상한)를 반환하고, REST `/api/capture-page`는 메타데이터만 반환하며, CLI `capture-page --output`은 기존 파일·심볼릭 링크를 절대 덮어쓰지 않고 새 파일에 저장합니다(2 MiB 상한). robots·공개 주소 규칙은 같습니다.
- **알려진 한계:** 정적 수집은 검증한 IP로 연결을 고정(DNS 고정)합니다. 브라우저 렌더링의 이그레스 프록시(`render_egress.EgressProxy`)가 연결되면 브라우저 연결도 검증한 공개 IP로 고정되지만, 구형 `browser.py` 단독 경로에서는 Chromium 자체 DNS 조회로 인한 DNS 재바인딩 위험이 남습니다. 봇 확인(Cloudflare 등)·접근 거부 페이지는 풀거나 우회하지 않고 중단합니다. 사용자 에이전트는 크롤러의 정직한 표시를 그대로 보냅니다.

## 검증과 유지보수

```text
python -m ruff check src tests
python -m pytest -q
```

GitHub Actions는 Windows·Ubuntu에서 설치, 정적 검사, 테스트, STDIO·HTTP 전송/격리 데스크톱 스모크, wheel 자원·새 가상환경 검사를 수행하도록 구성되어 있습니다. 로컬 대량 수집 자료가 필요한 회귀는 자료가 없으면 skip되며, 일반 검사는 외부 사이트 대량 수집을 시작하지 않습니다. 변경은 브랜치와 Pull Request로 검토할 수 있습니다.

검색 순위·원문 확보·뉴스 품질은 8개 분과 고정 벤치마크와 블라인드 판정으로 비교합니다. 과제·점수·재현 방법은 [연구 품질 벤치마크 v1](docs/benchmarks/research-quality-v1/README.md)에 있습니다. 실제 사이트에 많은 요청을 보내므로 필요할 때만 별도 DB로 실행하세요.

[개발 안내](docs/DEVELOPMENT.md) · [기여와 리뷰](CONTRIBUTING.md) · [분과별 평가자 구성](configs/evaluation-agents.json)

## 추출의 한계

HTML·JATS·텍스트와 [위 표의 문서](#읽을-수-있는-문서)를 지원합니다. DRM·암호화 콘텐츠는 지원하지 않습니다. 로그인·페이월 우회와 영상 자동 전사는 포함하지 않습니다. 글자 인식(OCR)은 따로 설치하며 틀릴 수 있습니다. JavaScript 렌더링은 아래 선택 기능을 켠 경우에만 가능합니다. PDF의 수식·도표·다단 문서 읽기 순서와 그림의 의미는 별도 원문 확인이 필요합니다. FTS5 검색은 단어·접두와 사전순 첫5만 어휘의 제한된 한글 합성어 중간 일치를 지원합니다. 의미 검색·한국어 형태소 분석은 미지원입니다.

확장 개발에서는 7,254개 대표 본문을 평가 모집단으로 보존하고 오류를 파서·저장소 개선과 회귀 사례로 연결했습니다. 이 수치는 모든 문서의 수동 품질 인증이나 출처 균형 보장을 뜻하지 않으며 원문 코퍼스는 이 저장소에 포함하지 않습니다.
