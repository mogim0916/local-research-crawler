# 현재 상태

갱신: **2026-12-04 KST**. 필요한 과거 근거만 아래 경로에서 추가로 읽는다.

## 프로그램과 운영

- [비공개 저장소](https://github.com/mogim0916/local-research-crawler), 기본 브랜치 `main`, 버전 **0.3.0**. 코드 기준은 PR #1 병합 `c2a2162`; 이후 문서 변경은 Git 이력으로 확인한다.
- CLI·MCP STDIO·인증 HTTP MCP/REST에 도구 17개를 제공한다(PR #1로 뉴스 모니터링 2개 추가). v0.4 브랜치는 `explore_citations`·`export_citations`·`search_primary_sources`를 더해 20개다. 학술 색인·대학·언론·정부 자료의 검색, 본문 추출, 로컬 보관과 구간 읽기를 지원한다. 상세 기능은 [README](../README.md)에 있다.
- 2026-12-02 운영 보관함의 본문·FTS는 각각 7,555행이었다. 최초 확장을 전달했으며 유지보수는 계속한다.
- 12-01 ChatGPT Chat·웹 Work·Codex Cloud 호출을 확인했고, 12-02 원격 검색·본문 읽기를 재확인했다. 12-03 사용자 PC에서 PR #1 반영 후 ChatGPT의 `list_news_outlets` 실제 호출(30곳)을 확인했다. 새 도구는 ChatGPT Plugins의 Refresh가 필요하다([연결 안내](CLOUD_CONNECTION.md)). PC·HTTP 서버·비공개 터널이 실행 중이어야 한다. **자동 시작은 미설정**이다.
- HTTP 기본 주소는 `127.0.0.1:8765/mcp/`. PID·터널 health 포트는 실행마다 확인한다. Windows 실행기는 PowerShell 7을 사용한다.

## 검증과 한계

- [기존 코드 CI](https://github.com/mogim0916/local-research-crawler/actions/runs/46785728425): Windows·Ubuntu / Python 3.12 각각 **1,344 passed, 42 skipped**. skip은 clone에 없는 원문 회귀이며 전체 자료 품질 통과를 뜻하지 않는다.
- 새 가상환경 설치와 wheel의 패키지 자료원·검토 판정 로딩을 확인했다. 새 변경은 관련 검사를 별도로 실행한다.
- OCR은 선택 기능(`CRAWLER_OCR=on`, 기본 꺼짐, v0.4 브랜치)이다. 영상 전사·의미 검색은 미지원. JS 렌더링은 선택 기능(`CRAWLER_BROWSER=on`, 기본 꺼짐)이다. PDF 수식·그림·복잡한 표는 원본 대조가 필요하다. 후보 등록·메타데이터·본문 확보·의미 검토를 구별한다.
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

## 2026-12-04 v0.4 Wave 1·2 (브랜치 `claude/eager-ramanujan-xjhc14`, PR #6 브랜치 위에 쌓음)

- **변경** — W1: 모르는 분야 값은 `auto`로 처리하고 역사·인문·CS 별칭을 추가했다(`discipline_fallback`). 원어·고전 검색 안내를 넣고 MediaWiki 편집 링크·내비 상자를 지웠다. 자료원별 검색 시간 상한 `CRAWLER_PROVIDER_TIMEOUT_S`와 `sources[].seconds`를 추가하고, 키 없는 Semantic Scholar의 429 쿨다운을 60→600초로 늘렸다. Undark 피드 실패 원인을 기록했다.
  W2: 긴 PDF를 300쪽 창으로 읽는다(`pages`, `next_pages`, 문서 상한 2000쪽). 창들은 SHA-256이 같을 때만 보관 레코드 하나로 합치고, `read_archive(page=N)`으로 이동한다. PDF 전용 다운로드 상한(128MiB)과 원본 캐시(`raw-cache/`)를 추가했다. EPUB 읽기와 선택형 OCR(기본 꺼짐, `[ocr]` extra)도 추가했다. 300쪽 이하 PDF를 `pages` 없이 읽으면 기존처럼 문서 전체로 판정한다.
- **검증** — 클라우드 Linux/Python 3.13에서 ruff, pytest **2,068 pass·42 skip**, STDIO·루프백 HTTP 스모크(도구 17개)를 통과했다.
  - 합성 900쪽: 3창 연결, 역순 병합 동일, 2001쪽 거부, 시간 예산 부분 결과, 원본 변경 시 `source_changed`를 확인했다.
  - Columbia 학위논문 336쪽(로컬 파일): 1–300쪽 7.8초·650,778자, 301–336쪽 1.0초·82,089자, `read_archive(page=336)` 이동.
  - 실제 Tesseract 5.3.4: 이미지 전용 PDF 1쪽을 0.87초·신뢰도 94로 읽었다. 원문의 `'`가 `’`로 인식됐고 교정하지 않았다.
  - 미검증: Windows·사용자 PC, 실제 네트워크 PDF 다운로드(샌드박스 TLS 재서명), 실제 EPUB 파일(Gutenberg 점검 중), 중국어·한국어 OCR 품질, 검색 지연 측정.
- **운영·자료** — 운영 보관함·서버는 바꾸지 않았다. 도구 입력이 바뀌었으므로 배포 시 **HTTP 서버 재시작 + ChatGPT Plugins Refresh**가 필요하다. `raw-cache/`는 재생성 가능한 캐시다.
- **남은 일** — 사용자 PC에서 `read_paper("10.7916/d8-m4ej-pe03", pages="301-336")` 실측과 v1 40질의 지연 측정. EPUB 장 단위 창은 하지 않았다(전체 읽기, 최대 800만 자). Wave 3는 블라인드 측정 통과 후 병합한다.

## 2026-12-04 v0.4 Wave 3 (같은 브랜치, 블라인드 측정 전)

- **변경** — 순위를 바꾸는 규칙은 `CRAWLER_RANKING_V04`(기본 `off`) 뒤에 넣었다. 켜면 숫자로만 된 질의어(`1919`)를 주제 일치에서 빼고, Crossref 공식 유형 목록(30종, 12-04 확인)의 학술지·호·권·시리즈 기록과 제목이 정확히 `Front Matter`·`Contents` 같은 기록을 제외하며(`excluded_by_reason`), 서평에 임시 감점 0.8을 주고, 기초 문헌 목록을 기본으로 붙인다.
  항상 켜짐: 서평 신호(`likely_book_review`·`review_signals`, 간략 형식 `book_review`)와 서평-원저 버전 병합 금지, OpenAlex `biblio`·Crossref `page`의 `page_range`, `search_literature(foundational=...)`, 새 도구 `explore_citations`(CLI `citations`, REST `/api/literature/citations`). 하니스는 본 목록과 본 목록+기초 문헌의 핵심 문헌 재현율을 따로 집계한다.
- **검증** — 클라우드 Linux/Python 3.13에서 ruff, pytest **2,129 pass·42 skip**, STDIO·루프백 HTTP 스모크(도구 18개) 통과. 응답 모양과 OpenAlex 제약(OR 값 100개, `cites:`, `referenced_works`)은 실제 호출로 확인했다. 크롤러 자체 연결은 샌드박스 TLS 재서명 때문에 막혀, 시험용 프록시 fetcher를 주입해 실제 OpenAlex를 호출했다.
  - `explore_citations("10.1038/nature14539")` 0.9초: 참고문헌 84·인용 107,327, LSTM·VGG·LeNet / PINN·AlphaGo 순.
  - 기초 문헌: "working memory training transfer" 0.8초·추가 요청 2회·5편, "Benedict Anderson nationalism print capitalism"은 `no_shared_references`.
  - 서평: 실제 OpenAlex는 서평 다수를 `article`로 두고 원저자를 공저자로 붙인다. 같은 제목이 다른 저자로 2건 이상이거나 원저·선언된 서평이 같이 있으면 잡는다. 결과에 서평 사본이 하나뿐이면(예: "Imagined Communities Anderson"의 Reid 서평 2위) 잡지 못한다. 짧은 고인용 논문 오탐을 피하려는 선택이다.
  - 미검증: 블라인드 nDCG·지연 측정, 사용자 PC 네트워크.
- **운영·자료** — 운영 보관함·서버는 바꾸지 않았다. 새 도구가 있으므로 배포 시 **HTTP 서버 재시작 + ChatGPT Plugins Refresh**가 필요하다. 설정을 켜지 않으면 기존 순위와 같다(서평 표시·`page_range` 필드만 추가).
- **남은 일** — [벤치마크 안내](benchmarks/research-quality-v1/README.md)의 같은 PC 측정(후보는 `CRAWLER_RANKING_V04=on`)과 블라인드 판정. 통과하면 기본값을 켜고, 실패한 하위 항목은 커밋 단위로 되돌려 다시 잰다. 서평 감점 값과 연도 가산점(현재 없음)은 측정으로 정한다.

## 2026-12-04 v0.4 Wave 4-3 참고문헌 내보내기 (같은 브랜치)

- **변경** — 새 도구 `export_citations`(CLI `export`, REST `/api/literature/export`): 식별자 최대 50개를 BibTeX·RIS·CSL-JSON·APA로 낸다. DOI(arXiv는 DataCite DOI)는 `doi.org` 콘텐츠 협상으로 등록 기관의 서지를 받고, 리디렉션은 HTTPS·443·등록 기관 호스트 목록 안에서만 따른다(`network.fetch_doi_citation`). 실패하거나 DOI가 없으면 OpenAlex 일괄 조회 1회나 보관 페이지 메타데이터로 직접 만들고 `generated_locally`로 표시한다. CSL-JSON은 초록·참고문헌 목록을 빼고, APA의 HTML 표시는 평문으로, URL 모양 BibTeX 키는 저자·연도 키로 바꾼다.
- **검증** — ruff, pytest **2,152 pass·42 skip**, STDIO·루프백 HTTP 스모크(도구 19개) 통과. 시험용 프록시 fetcher로 실제 호출: DOI 3건+arXiv 1건이 APA 1.9초·BibTeX 0.5초에 모두 협상 성공. 크롤러 자체 연결로 하는 실제 호출과 Crossref 429 상황은 사용자 PC에서 확인이 필요하다.
- **운영** — 새 도구이므로 배포 시 HTTP 서버 재시작 + ChatGPT Plugins Refresh가 필요하다. 운영 보관함은 읽기만 한다.

## 2026-12-04 v0.4 Wave 4-2 1차 사료 (같은 브랜치)

- **변경** — 새 도구 `search_primary_sources`(CLI `primary`, REST `/api/primary-sources`): 위키문헌 Action API 검색과 인터넷 아카이브 `advancedsearch.php`. `scrape_url("https://archive.org/details/<id>")`는 metadata API로 파일을 골라 읽는다(업로더 원본 텍스트 → 텍스트 PDF → EPUB → 파생 OCR 텍스트, 대출 전용·비공개·암호화 파일 제외). 선택 설정 `CRAWLER_CONTACT`(기본 비어 있음)는 Wikimedia·archive.org 요청의 User-Agent에만 붙는다.
- **약관 확인(12-04, 근거는 `primary_sources.py` 머리말)** — 위키문헌 robots.txt는 `/w/`를 막지만 Wikimedia Robot policy가 Action API 이용 규칙을 따로 정해, OSF처럼 검색 호출 하나만 정확한 API 주소로 범위를 묶어 robots 예외로 보낸다. 본문은 정책 권고대로 `/wiki/제목`을 robots를 지키며 읽는다. 인터넷 아카이브는 robots가 허용하고 bots 안내가 자동 접근 조건(UA·429 준수)을 밝힌다. Project Gutenberg는 사이트 점검(503)으로 정책을 확인하지 못해, ctext는 자동 다운로드 금지와 기관 구독 API라서 넣지 않았다.
- **검증** — ruff, pytest **2,177 pass·42 skip**, 스모크(도구 20개) 통과. 시험용 프록시 fetcher 실제 호출: 아카이브 "狂人日記" 0.6초 2건(제목 필드), Gutenberg 사본을 원본 `.txt`로 읽음, 라틴어 『Leviathan』(1670) 2.7초에 OCR 경고와 함께 읽음, "Imagined Communities"의 대출 전용 3건 표시. 위키문헌은 샌드박스 공용 IP에서 첫 요청부터 429라 `rate_limited`·쿨다운만 확인했다.
- **남은 일** — 사용자 PC에서 `search_primary_sources("狂人日记", language="zh")` → 위키문헌 결과 → `scrape_url`로 편집 링크 없는 본문 확인. 429가 잦으면 `CRAWLER_CONTACT` 설정을 안내한다. Gutenberg 정책 재확인.

## 2026-12-04 v0.4 Wave 4-1 원문 경로 (같은 브랜치)

- **변경** — 주소가 `.pdf`·`.docx`·`.epub`인데 HTML(또는 `application/pdf`로 잘못 표시된 HTML)이 오면 PDF 파서 대신 HTML로 읽고 `fallback: "html_instead_of_pdf"`와 경고를 남긴다(`parse_document`는 이유를 밝힌 오류). Anubis 작업증명 봇 확인 페이지를 차단 페이지로 인식한다(풀지 않음, `blocked`, 저장 안 함). Zenodo 레코드 어댑터는 `citation_pdf_url`이 같은 레코드의 파일 표에 있을 때만 PDF 링크로 인정한다.
- **자료원 확인(12-04, 샌드박스 IP)** — Érudit: robots는 허용하지만 기사 HTML과 PDF 모두 Anubis 확인 페이지라, 예전의 "Input is not a PDF"는 이 페이지를 PDF로 해석한 결과였다. Zenodo: robots가 `/api`는 막고 레코드·파일은 허용, 랜딩→PDF 실제 확인(17쪽 1.7초; 그 PDF는 글꼴 인코딩이 깨져 `suspect_text_extraction`로 정직하게 보류). PhilArchive: robots는 허용(`use=reference`)하지만 기록·PDF 모두 403이라 추가하지 않음. OAPEN·DOAB: robots는 `/rest`·핸들을 허용하지만 REST와 랜딩이 403이라 추가하지 않음. 둘 다 사용자 PC에서 재확인한다.
- **검증** — ruff, pytest **2,187 pass·42 skip**. 실제 Érudit·Zenodo 페이지 바이트로 감지·링크 추출을 확인했다(시험용 프록시 fetcher).
- **남은 일** — 사용자 PC에서 PhilArchive(phil-f7)·OAPEN 응답 재확인, v1 `fulltext` 단계 재측정(철학 4/12 기준).

## 2026-12-04 v0.4 Wave 4-4 뉴스 본문

- **변경** — 일반 뉴스 HTML에서 명시적인 `articleBody`를 우선하고, 구독·동의·공유·광고 표시가 붙은 구조만 제거한다. 벤치마크는 기사 본문 실패 유형을 기록한다.
- **검증** — Windows/Python 3.12에서 관련 검사 133건 통과, skip 0. 합성 예제에서 본문 누락과 배너 혼입을 재현하고 수정 뒤 문장·수치·부정어 보존을 확인했다. robots·403·추출 실패 집계도 합성 결과로 확인했다.
- **운영·자료** — 합성 HTML만 사용했다. 이전 기준표(46/59, 보일러플레이트 15줄)에는 과거 13건의 개별 실패 기록이 없어 재분류하지 못했다.
- **남은 일** — 개별 실행 자료 확보 후 과거 실패를 분류하고, 필요한 범위만 실제로 재측정한다.

## 2026-12-04 v0.4 Wave 5 보관함 (같은 브랜치, 기준 `7f606ee`)

- **변경** — 기존 검색이 비었을 때 영어 복수형 어간과 선택 설치한 한·중·일 trigram 색인을 사용한다. `archive reindex`는 명시적 적용 전 백업을 만들고 본문 해시·행 수를 확인한다. `archive metadata-report`는 보존 원문 해시가 보관 기록과 맞을 때만 별도 보고서에 변경을 제안한다. 선택형 `archive embed`와 `search_archive(mode="hybrid")`는 분리형 로컬 벡터 색인과 RRF를 쓰며 기본은 꺼져 있다.
- **검증** — Windows/Python 3.12.16에서 Ruff, pytest 2,240 pass·1 skip(기존 OCR 선택 의존성 미설치), STDIO·루프백 HTTP 스모크(도구 20개) 통과. 합성 DB에서 서버 잠금, 백업, 색인 생성·검색·제거, 복구 보고서, 오래된 벡터 제외, 재생성 실패 시 기존 벡터 보존, CLI·MCP·REST 입력을 확인했다. Windows용 FastEmbed 0.7.4를 임시 경로에 설치해 import와 모델 등록 API를 확인했다. 가짜 임베딩 200×384개로 색인 0.128초·검색 0.095초를 측정했다. 실제 모델 추론 시간은 미측정이다.
- **운영·자료** — 합성 자료에만 적용했다. [유지보수 절차](ARCHIVE_MAINTENANCE.md)에 운영 전제와 되돌리기를 남겼다. 도구 입력이 바뀌었으므로 배포 시 HTTP 서버 재시작 + ChatGPT Plugins Refresh가 필요하다.
- **남은 일** — 운영 반영은 별도 결정. 모델 파일의 설치·실제 추론, 뉴스 실측과 Wave 3 블라인드 측정은 미검증이다.

## 다음 작업

새 요청의 범위에 맞춰 [유지보수 안내](MAINTENANCE.md)에서 진입점을 찾는다. 개선 작업 후보와 순서·완료 기준은 [개선 계획](IMPROVEMENT_PLAN.md)에 있다. 자동 시작·별도 서버 배포·추가 형식은 후속 후보이며 자동 실행할 작업 목록이 아니다. 현재 문서 정리는 운영 기능이나 배포를 바꾸지 않았다.
