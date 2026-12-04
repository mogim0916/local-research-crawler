# Local Research Crawler

논문·대학 학습 자료·기사·정부 공개 문서를 찾고, 원문을 읽어 로컬 SQLite 보관함에 저장하는 연구용 도구입니다. CLI, 로컬 MCP(STDIO), 인증된 HTTP MCP를 제공합니다.

모델에게 “전두엽과 도덕적 추론의 관련성을 조사해줘”처럼 질문하면 모델이 검색어와 자료원을 선택할 수 있습니다. 크롤러 자체가 언어 모델을 호출하거나 질문을 자동 번역하지는 않습니다.

**새 유지보수 세션:** [AGENTS.md](AGENTS.md) → [현재 상태](docs/CURRENT_STATE.md) → [유지보수 안내](docs/MAINTENANCE.md) 순서로 읽으세요. 이전 대화 없이도 검증 기준과 보존할 자료, 관련 코드와 남은 한계를 확인할 수 있습니다.

## 다른 컴퓨터에서 시작하기

Git과 Python **3.11–3.13**이 필요합니다. Windows 실행 스크립트는 PowerShell 7(`pwsh`)을 사용합니다. 비공개 저장소에 접근할 수 있는 GitHub 계정으로 인증한 뒤 복제하세요.

```text
git clone https://github.com/mogim0916/local-research-crawler.git
cd local-research-crawler
```

### Windows

```powershell
pwsh -File .\windows\setup.ps1 -Python 'C:\path\to\python.exe'
.\.venv\Scripts\python.exe -m local_crawler doctor
.\.venv\Scripts\python.exe -m local_crawler sources --limit 3
```

`-Python`에는 설치된 Python 실행 파일 경로를 넣습니다. 설정 스크립트는 `.venv`와 로컬 `.env`를 만들고, `.env`가 없을 때 HTTP용 임의 토큰을 생성합니다. 기존 설정은 덮어쓰지 않습니다. 개발용 검사는 추가로 설치합니다.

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

```text
python -m local_crawler literature "ventromedial prefrontal cortex moral judgment" --sources pubmed europepmc --limit 5
python -m local_crawler read-paper "10.1016/j.neuron.2010.03.003"
python -m local_crawler public-documents "education" --sources worldbank federalregister --limit 5
```

| 목적 | MCP 도구 |
| --- | --- |
| 여러 학술 색인 검색 | `search_literature` |
| arXiv 검색 | `search_papers` |
| 논문 식별자와 원문 후보 확인 | `resolve_paper` |
| 한 논문의 참고문헌·인용한 논문(OpenAlex) | `explore_citations` |
| 참고문헌 내보내기(BibTeX·RIS·CSL-JSON·APA) | `export_citations` |
| 1차 사료·고전 원문 찾기(위키문헌·인터넷 아카이브) | `search_primary_sources` |
| 선택한 논문 원문 읽기·보관 | `read_paper` |
| 대학·언론·정부 사이트 발견 | `search_web` |
| 기사 검색·선택적 본문 수집 | `search_news` |
| 선택한 과학·학술 매체 피드의 새 글 모니터링 | `monitor_news`, `list_news_outlets` |
| SEC 회사별 공시 목록 | `search_filings` |
| World Bank·Federal Register 문서 검색 | `search_public_documents` |
| 공개 URL·문서 읽기 | `scrape_url`, `parse_document` |
| 작은 문서 하위 경로 수집 | `crawl_docs` |
| 저장 자료 검색·구간 읽기 | `search_archive`, `read_archive` |
| 자료원 후보·강의 자료 링크 | `list_sources`, `discover_resources` |

학술 색인은 arXiv·PubMed·Europe PMC·Crossref·OpenAlex·Semantic Scholar·ERIC(교육)·KCI(한국학술지인용색인)를 지원합니다. 기본은 Crossref·OpenAlex·Semantic Scholar이고, 심리·의학 분야나 임상 용어가 있으면 Europe PMC·PubMed를, 컴퓨터·수학·물리·통계 분야에서는 arXiv를, `education` 분야에서는 ERIC를 더하며, 한글이 들어간 질의는 KCI를 먼저 검색하고 arXiv는 뺍니다. 선택 이유는 결과의 `routing.reason`에 적히고, `sources`를 직접 지정하면 그대로 따릅니다. 결과는 관련도로 다시 정렬한 간략 형식(`detail="full"`이면 전체 필드)입니다. Semantic Scholar는 키 없이도 되지만 공용 한도 때문에 자주 429를 받으므로 [무료 API 키](https://www.semanticscholar.org/product/api#api-key-form)를 `SEMANTIC_SCHOLAR_API_KEY`에 넣기를 권합니다. KCI는 [KCI Open API](https://open.kci.go.kr/)에서 무료 키를 신청해 `KCI_API_KEY`에 넣어야 하며, 없으면 요청 없이 `unconfigured`와 안내만 보고합니다. `doctor`는 네트워크 없이 `semantic_scholar_key_configured`, `kci_key_configured`와 브라우저 렌더링 상태(`browser`)를 보여줍니다(키 값은 출력하지 않습니다). 대학·정부·언론의 일반 검색과 본문 추출은 자료원의 공개 범위와 접근 조건에 따라 달라집니다. 142개 자료원 카탈로그는 후보 목록이며 전부의 수집 성공을 뜻하지 않습니다.

`explore_citations`는 DOI·OpenAlex ID·arXiv·PMID·정확한 제목으로 논문 하나를 찾아 참고문헌(`references`)과 그 논문을 인용한 글(`cited_by`)을 방향별 최대 50개, 인용 수나 연도순으로 돌려줍니다(CLI `citations`). 제목이 애매하면 `ambiguous`와 후보를, OpenAlex에 없으면 `not_indexed`를, 참고문헌 목록이 비어 있으면(책에서 흔함) `references_status: "none_listed"`를 실패와 구별해 보고합니다. 인용 관계는 OpenAlex 색인 그대로라 빠진 것이 있을 수 있습니다.

`export_citations`는 DOI·arXiv·PMID·PMCID·OpenAlex ID·보관한 URL을 최대 50개 받아 BibTeX·RIS·CSL-JSON·APA로 돌려줍니다(CLI `export`). DOI가 있으면 등록 기관(Crossref·DataCite 등)이 DOI 콘텐츠 협상으로 만든 서지를 그대로 쓰고, 기관이 답하지 않거나 DOI가 없으면 저장된 메타데이터로 직접 만들어 `generated_locally`로 표시합니다. 직접 만든 항목은 권·호·쪽·대소문자를 원문과 대조해야 합니다. 서평으로 보이는 기록에는 경고가 붙고, BibTeX 키는 한 번 내보낼 때 겹치지 않게 바꿉니다.

`search_primary_sources`는 연구 논문이 아니라 원전의 판본·전사본·스캔을 찾습니다(CLI `primary`). 위키문헌은 질의 문자로 언어판을 고르고(한자 zh, 한글 ko, 가나 ja, 그 밖 en; `language`로 바꿀 수 있음), 인터넷 아카이브는 텍스트 자료를 찾으며 한중일 문자 질의는 제목·저자 필드로 좁힙니다. 결과의 `read_url`을 `scrape_url`로 읽습니다. `archive.org/details/<id>`를 주면 항목의 파일 목록에서 업로더 원본 텍스트를 먼저, 없으면 아카이브가 만든 텍스트(대개 교정 안 된 OCR, 경고 표시)를 고릅니다. 대출 전용 책은 `unavailable: "lending_only"`로 표시하고 받지 않으며, `rights`는 자료원이 준 값 그대로입니다. 위키문헌 API는 연락처 없는 요청에 분당 한도가 낮아 `rate_limited`가 날 수 있습니다(결과 없음과 구별). Project Gutenberg(정책 페이지 점검 중)와 ctext(자동 다운로드 금지)는 넣지 않았습니다.

`search_literature(foundational=true)`는 본 결과와 별도로, 상위 OpenAlex 결과 10개 가운데 둘 이상이 함께 인용한 기초 문헌을 최대 5편 붙입니다(`foundational`, `co_cited_by`; 추가 요청 2회 이내). 참고문헌 정보가 부족하면 억지로 채우지 않고 `foundational_status`로 알립니다. 서평으로 보이는 기록에는 `book_review`(전체 형식에서는 `likely_book_review`·`review_signals`)가 붙습니다. 메타데이터 신호일 뿐 본문을 읽은 판정이 아닙니다.

순위 변경 시험 설정 `CRAWLER_RANKING_V04=on`(기본 꺼짐)을 켜면 숫자만 맞는 결과(예: 질의의 `1919`)를 주제 일치로 세지 않고, 학술지 호·권 같은 묶음 기록과 제목이 정확히 `Front Matter`·`Table of Contents` 같은 기록을 빼며(`excluded_by_reason`), 서평에 작은 감점을 주고, 기초 문헌 목록을 기본으로 붙입니다. 블라인드 측정을 통과한 뒤 기본값으로 바꿀 예정입니다.

검색 결과는 메타데이터입니다. 원문을 실제 읽은 결과와 분리하고 공급자별 실패·본문 보류·추출 경고를 확인하세요. 긴 문서는 로컬에 보관하고 `read_archive`의 `next_offset`으로 이어 읽습니다.

`search_archive`는 낱말 전체가 일치하는 결과를 먼저 보여 주고, 남는 자리를 접두 일치로 채웁니다. `전두엽`으로 “전두엽이”를 찾을 수 있으며 `match`는 `exact`·`prefix`를 구분합니다. 이 두 검색에 결과가 없으면 영어 복수형의 어간(`stem_prefix`)이나 설치된 한·중·일 중간 일치 색인(`trigram`)을 사용합니다. 로컬 벡터 색인을 직접 만들면 `mode="hybrid"`로 의미 검색을 결합할 수 있습니다. [보관함 유지보수와 선택 기능](docs/ARCHIVE_MAINTENANCE.md)

사이트가 robots.txt로 요청 간격(Crawl-delay)을 요구하면 그만큼 기다립니다. 이 대기는 요청당 최대 30초까지 20초 네트워크 제한과 별도로 계산되므로 arXiv PDF(15초)나 PLOS(30초)처럼 느린 응답은 정상입니다. 더 긴 간격이 필요하면 요청을 보내지 않고 재시도 시점을 알려 줍니다.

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

`.env.example`은 빈 설정 예시입니다. `SEC_CONTACT_EMAIL`은 SEC 요청을 식별할 운영자 연락처이며, 없으면 SEC 호출 전에 `configuration_required`를 반환합니다. `CRAWLER_CONTACT`(선택, 기본 비어 있음)에 이메일이나 https 주소를 넣으면 위키문헌·위키백과·archive.org 요청의 User-Agent에만 붙어 Wikimedia API 한도가 높아집니다. `OPENALEX_API_KEY`, `SCHOLARLY_CONTACT_EMAIL`, RSS와 SearXNG 설정 등은 사용하는 자료원에 맞게 로컬에서 입력합니다. `SEARXNG_URL`을 설정하면 Lite에서도 ddgs 웹·뉴스 검색이 실패할 때 한 번 대신 사용합니다. 수집 자체에는 모델 API 키가 필요하지 않습니다.

`CRAWLER_MAX_DOWNLOAD_MB`(1–64, 기본 10)는 문서 한 개의 다운로드·입력 크기 상한입니다. PDF로 확인된 응답(`Content-Type`이 PDF이거나 본문 앞 1KiB에 `%PDF-`)만 별도의 `CRAWLER_MAX_PDF_DOWNLOAD_MB`(10–512, 기본 128)를 쓰고, 확인된 순간 한 번 더 긴 수신 시간을 받습니다. `CRAWLER_PROVIDER_TIMEOUT_S`(2–60, 기본 8)는 학술 자료원 하나의 검색 대기 상한입니다. 넘으면 그 자료원만 `timeout`으로 표시하고 나머지 결과를 돌려줍니다. 응답의 `sources[].seconds`로 자료원별 소요 시간을 확인할 수 있습니다. 키 없는 Semantic Scholar는 연속 429마다 쉬는 시간을 60초에서 두 배씩 늘립니다(최대 10분). `python -m local_crawler doctor --network`는 HTTP 요청 없이 공식 API 호스트의 DNS·TCP·TLS 연결을 점검합니다. 이 크롤러는 주소 보호(DNS 고정)를 위해 직접 연결하며 HTTP(S) 프록시나 TLS를 다시 서명하는 보안 장비의 인증서를 쓰지 않으므로, 그런 네트워크에서는 동작하지 않습니다.

새 clone의 보관함은 비어 있습니다. 기존 자료를 옮길 때는 SQLite의 일관된 백업을 별도로 만들고 새 환경으로 복사하세요. 실행 중인 DB 파일을 클라우드 동기화 폴더로 공유하거나 여러 PC가 동시에 같은 파일에 쓰게 하지 마세요.

인증값, `data/`, `inbox/`, `.tools/`, 대량 연구 산출물은 Git에서 제외합니다. 원래 개발 PC의 상세 연구 기록은 로컬에 남겨 두었습니다. 패키지의 자료원 카탈로그와 검토 판정 JSON은 프로그램에 포함됩니다. 여기에 있는 과거 증거 경로는 참고 기록이며 새 PC에서 같은 원문 파일이 존재한다는 뜻은 아닙니다.

## 긴 PDF·EPUB·스캔 문서

- **PDF 주소가 HTML을 돌려주면** PDF로 억지 해석하지 않고 HTML로 읽어 `fallback: "html_instead_of_pdf"`와 경고를 붙입니다. `read_paper`는 그 페이지가 실제 본문일 때만 `read`로 셉니다. Cloudflare·Anubis(예: Érudit) 같은 봇 확인 페이지는 풀지 않고 `blocked`로 보고하며 저장하지 않습니다. Zenodo 레코드 페이지에서는 파일 목록에 있는 그 레코드의 PDF만 따라갑니다.
- **긴 PDF는 쪽 창으로 읽습니다.** 한 번에 최대 300쪽(`CRAWLER_PDF_WINDOW_PAGES`, 25–300)이며 문서 전체 상한은 `CRAWLER_MAX_PDF_PAGES`(300–5000, 기본 2000)입니다. `scrape_url`·`parse_document`·`read_paper`에 `pages="301-600"`(또는 `"301"`, `"301-"`)을 주고, 결과의 `next_pages`를 따라 이어 읽습니다. 창보다 넓은 범위는 한 창으로 줄여 읽습니다.
  - 결과에는 `page_count`, `page_window`, `next_pages`(없으면 끝까지 읽음), `complete`(요청한 창을 끝까지 처리했는지), `failed_pages`가 있습니다. 쪽 제목은 원본 PDF의 절대 쪽 번호(`## Page 301`)입니다.
  - 창마다 스트림·출력·양식 예산과 시간 예산(`CRAWLER_PDF_WINDOW_SECONDS`, 10–600, 기본 120)을 새로 씁니다. 예산을 넘으면 그 쪽에서 멈추고 `truncated_reason`을 표시하며 `next_pages`는 멈춘 쪽부터 시작합니다. 한 쪽이 실패하면 그 쪽만 `failed_pages`에 적고 계속하며, 실패가 많으면 `many_failed_pages`로 검토 필요를 표시합니다. 300쪽 이하 문서를 `pages` 없이 읽을 때는 예전처럼 문서 전체 기준으로 판정합니다.
  - 같은 URL의 창들은 **보관 레코드 하나**에 쪽 순서대로 합쳐집니다. 이미 저장된 쪽은 새로 읽은 쪽으로 바꾸지 않습니다. PDF의 SHA-256이 저장된 창과 다르면 합치지 않고 `archive.reason: "source_changed"`로 알려 주며, `ttl_hours=0`으로 다시 읽으면 새 판으로 바꿉니다. `read_archive(url, page=N)`은 N쪽 제목으로 바로 이동하고, 아직 읽지 않은 쪽이면 읽을 `pages` 범위를 알려 줍니다. `search_archive` 결과에는 `stored_pages`(예: `1-600 of 912`)가 붙습니다.
  - 긴 PDF의 원본은 다음 창을 위해 `raw-cache/`(기본 DB 옆, `CRAWLER_RAW_CACHE_DIR`)에 보관합니다. 크기 `CRAWLER_RAW_CACHE_MB`(0–8192, 기본 1024, 0이면 끔)와 기간 `CRAWLER_RAW_CACHE_TTL_H`(1–720, 기본 24)를 넘으면 오래된 것부터 지웁니다. 다시 쓸 때 SHA-256을 확인하며, 이 캐시는 재생성 가능한 임시 사본이지 증거 보관이 아닙니다.
- **EPUB**(공개 도서에 흔한 형식)을 읽습니다. spine 순서대로 장을 `## Chapter N: 제목`으로 이어 붙이며 이미지·스타일·각주 위치는 재현하지 않습니다. ZIP 항목 수·해제 크기·압축비·경로·암호화를 먼저 검사하고 DRM 도서는 거부합니다. EPUB은 한 번에 전체를 읽습니다(`pages`는 PDF 전용, 최대 800만 자).
- **스캔 PDF OCR은 선택 기능이며 기본 꺼짐입니다.** 텍스트 층이 빈 쪽만 그림으로 그려 Tesseract로 읽습니다. OCR 글자는 교정하지 않으므로 숫자·부정어·수식이 틀릴 수 있고, 창의 절반 이상이 OCR이면 `ocr_text`로 검토 필요를 표시합니다.

```text
python -m pip install -e ".[ocr]"     # pypdfium2 + pytesseract
CRAWLER_OCR=on                        # .env: 켜기 (기본 off)
CRAWLER_OCR_LANGS=eng+kor+chi_sim     # 설치한 Tesseract 언어 데이터 이름
python -m local_crawler doctor        # "ocr"에 패키지·실행 파일·버전·언어 표시
```

Tesseract 실행 파일과 언어 데이터는 따로 설치합니다([Tesseract 설치 안내](https://tesseract-ocr.github.io/tessdoc/Installation.html)). PATH에 없으면 `CRAWLER_TESSERACT_PATH`에 실행 파일 경로를 적습니다. 창당 OCR 쪽 수는 `CRAWLER_OCR_MAX_PAGES`(1–300, 기본 50), 해상도는 `CRAWLER_OCR_DPI`(150–400, 기본 300)입니다.

## JavaScript 페이지 렌더링 (선택, 기본 꺼짐)

본문이 JavaScript 실행 뒤에만 나타나는 페이지(빈 `<div id="root">` 앱 등)는 정적 수집에서 거의 비어 보입니다. 이때 헤드리스 Chromium으로 한 번 렌더링해 같은 HTML 추출·품질 표시·보관 경로에 넘길 수 있습니다. **운영자가 켜지 않으면 동작하지 않습니다.**

```text
windows\setup.ps1 -Browser            # playwright 설치 + python -m playwright install chromium
CRAWLER_BROWSER=on                    # .env: 켜기 (기본 off)
CRAWLER_BROWSER_EXECUTABLE=           # 선택: 직접 설치한 Chrome/Chromium 실행 파일 경로
python -m local_crawler scrape https://example.org/app --mode dynamic
```

- `mode=dynamic`은 항상 렌더링하고, `mode=auto`는 정적 추출이 500자 미만이고 JS 앱 표지(noscript의 “JavaScript를 켜라”, 빈 앱 루트, 스크립트만 있는 본문)가 있을 때만 **한 번** 다시 시도합니다. 꺼져 있으면 `auto`는 경고만 붙입니다. 결과에는 `rendering: "browser"`, `engine`의 `+chromium`, 요청 수·차단 수·한도 도달 여부(`render`)와 “JS 렌더링 결과” 경고가 붙습니다. 렌더링해도 본문이 늘지 않으면 정적 결과를 유지하고 `rendering: "static"`으로 표시합니다.
- robots.txt와 공개 주소 규칙은 정적 수집과 같습니다. 페이지 URL과 모든 최상위 이동(리다이렉트 포함)을 robots로 확인하고, 페이지가 보내는 **모든 요청**을 가로채 http/https이며 모든 주소가 공개 IP인 것만 허용합니다. 이미지·미디어·글꼴·iframe·팝업·WebSocket·다운로드는 막고, 요청 150개·응답 5 MiB(합계 25 MiB)·약 28초를 넘기면 중단하거나 일부만 읽었다고 표시합니다. 매 렌더링은 쿠키·저장소가 없는 새 컨텍스트이며 서비스 워커·권한·대화상자는 거부합니다. 사용자 에이전트는 크롤러의 정직한 표시를 그대로 보냅니다(클라이언트 힌트에는 Chromium 버전이 보일 수 있음).
- 봇 확인(Cloudflare 등)·접근 거부 페이지는 풀거나 우회하지 않고 중단합니다. HTTP 403·429나 robots 거부 뒤에 브라우저로 다시 시도하지 않습니다. 대량 수집(`crawl_docs`)에서는 브라우저를 쓰지 않습니다. 한 번에 한 페이지만 렌더링하며 브라우저는 처음 쓸 때 시작해 서버 종료 때 닫습니다.
- **알려진 한계:** 정적 수집은 검증한 IP로 연결을 고정(DNS 고정)하지만 Chromium은 DNS를 스스로 조회하므로, 요청 전 주소 검사와 실제 연결 사이에 악의적 DNS가 주소를 바꿀 수 있습니다(DNS 재바인딩). 그래서 기본 꺼짐이며, 신뢰할 수 있는 네트워크의 PC에서 읽을 이유가 있는 페이지에만 켜세요. 렌더링된 DOM은 서버가 보낸 원본 HTML과 다를 수 있고 접근성·스크롤·클릭 같은 상호작용 뒤의 내용은 읽지 않습니다.

## 검증과 유지보수

```text
python -m ruff check src tests
python -m pytest -q
```

GitHub Actions는 Windows·Ubuntu에서 설치, 정적 검사, 테스트, wheel 빌드를 수행합니다. 로컬 대량 수집 자료가 필요한 회귀는 자료가 없으면 skip되며, 일반 검사는 외부 사이트 대량 수집을 시작하지 않습니다. 변경은 브랜치와 Pull Request로 검토할 수 있습니다.

검색 순위·원문 확보·뉴스 품질은 8개 분과 고정 벤치마크와 블라인드 판정으로 비교합니다. 과제·점수·재현 방법은 [연구 품질 벤치마크 v1](docs/benchmarks/research-quality-v1/README.md)에 있습니다. 실제 사이트에 많은 요청을 보내므로 필요할 때만 별도 DB로 실행하세요.

[개발 안내](docs/DEVELOPMENT.md) · [기여와 리뷰](CONTRIBUTING.md) · [분과별 평가자 구성](configs/evaluation-agents.json)

## 추출의 한계

HTML·PDF·DOCX·EPUB·JATS·텍스트를 지원합니다. 스캔 PDF OCR은 위 선택 기능을 켠 경우에만 동작합니다. 로그인·페이월 우회, 영상 자동 전사는 포함하지 않습니다. JavaScript 렌더링은 아래 선택 기능을 켠 경우에만 가능합니다. PDF의 수식·도표·다단 문서 읽기 순서와 그림의 의미는 별도 원문 확인이 필요합니다. 보관함 중간 일치와 하이브리드 검색은 별도의 색인을 만들어 사용합니다.

확장 개발에서는 7,254개 대표 본문을 평가 모집단으로 보존하고 오류를 파서·저장소 개선과 회귀 사례로 연결했습니다. 이 수치는 모든 문서의 수동 품질 인증이나 출처 균형 보장을 뜻하지 않으며 원문 코퍼스는 이 저장소에 포함하지 않습니다.
