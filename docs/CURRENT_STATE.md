# 현재 상태

갱신: **2026-12-15 KST**. 필요한 과거 근거만 아래 경로에서 추가로 읽는다.

## 2026-12-15 실사용 종단 시험으로 찾은 막다른 길 정리 (같은 브랜치, 기준 `e8e9634`)

- **요청:** 새 예산 $20. 모델이 실제로 도구를 여러 번 불러 답하게 해서 막히는 곳을 고친다.
- **방법(임시 하네스, 스크립트·결과 미저장):** 실제 FastMCP 서버(메모리 내 클라이언트), 실제 discovery 코드 뒤의 가짜 검색 엔진, 합성 페이지, 로컬 서버에 연결한 실제 Chromium으로 19개 과제를 풀게 했다. 과제는 6개 분야 질문, URL 요약·연락처·원본 HTML·링크·사이트 목록·문서 질문, 후속 질문, 속설 검증, Load more·캡처·탭·JS 셸, 첨부만 있는 공지 URL이다.
- **찾은 문제 → 변경:**
  - 호출자가 좁힌 범위 때문에 결과가 비면 `next_calls`가 비어 모델이 기억으로 답했다. 원인은 추측한 `domains`·`category`·질의 속 `site:`, 404인 추측 `urls`, 문자 그대로 일치해야 하는 `must_include`였다. → `research_web` compact와 `search_web`이 그 제한만 뺀 같은 호출을 제안한다.
  - 정적 Markdown에서 탭·버튼 이름이 빠져 열어 볼 탭을 몰랐다. → 추출 결과에 `page_controls`(관찰만, 12개)와 안내 경고를 넣었다.
  - 본문 없는 h1 절만 유일한 발견으로 나오고 표(h2 아래)는 빠졌다. → 제목만 있는 절은 하위 절까지 읽고, 겹치는 절은 다시 내지 않는다.
  - 짧은 공지의 경고가 JS만 의심해서 첨부 PDF를 따라가지 않았다. → 문서 첨부가 있으면 경고가 그 주소를 가리킨다.
  - 설명 변경: `scrape_url` 첫 문단에 로컬 실행·키/크레딧 없음·인용 정보를 앞세웠다. `must_include`(문자 일치, 없으면 탈락)와 `urls`(추측 주소는 실패하기 쉬움) 설명도 정확히 했다.
- **검증(Ubuntu Linux / Python 3.13.18, 합성 자료):**
  - 신규 회귀 9건은 변경 전 실패를 확인했다. 전체 pytest **5,128 pass / 122 skip**, Ruff, `smoke_transports.py`(23도구), `smoke_desktop.py` 통과.
  - 종단 실호출: `gpt-6.3-astra` 첫 실행 15/16 → 최종 18/18, `gpt-6.2-sol` 18/18, `gpt-6-luna` 16/18. Luna 실패 둘 중 첨부 건은 이후 수정으로 통과했고, 하나는 '가상' 표시 합성 출처를 믿지 않은 정직한 거절이다.
  - 도구 선택은 같은 설정도 실행마다 크게 흔들렸다. 이전 기록의 연구 질문 17/20은 재측정에서 7·8이었다. 최종 설명의 Astra 결과는 경합 49/76, Firecrawl 전용 5/12, 연구 질문만 반복하면 8·10이다.
  - `category` 설명에 preset 호스트(미국·영국 정부 등)를 적으면 Astra가 한국어 연구 질문을 Firecrawl로 보냈다(20회 중 2~6). 그래서 설명은 원래대로 두고 빈 결과의 재시도 제안으로 대신했다.
  - API 사용은 공개 정가 기준 약 $11.8(새 $20 중, 누적 약 $18.6)이다. 실제 청구액은 OpenAI 대시보드에서 확인한다.
- **남은 한계:**
  - `category` preset은 여전히 미국·영국 중심이다(한국 정부 preset 없음).
  - 일반 기사·위키·스토어 URL 요약은 Astra가 절반가량 Firecrawl을 고른다.
  - 실제 공개 사이트에서 종단 시험은 하지 않았다.

## 2026-12-15 Firecrawl에만 있던 페이지 기능: 링크·원본 HTML·화면 캡처·클릭/스크롤 (같은 브랜치, 기준 `2d3d663`)

- **요청:** Firecrawl만 하던 일을 이 크롤러도 하게 하고, 사용자가 자주 쓰는 `gpt-6.3-astra`로도 도구 선택을 시험한다.
- **변경(도구 수 23 그대로, 기본 응답 불변):** `scrape_url`에 `formats`(`markdown`·`links`·`html`·`screenshot`·`full_page_screenshot`)와 `actions`(`click` 선택자/보이는 글자, `scroll`, `wait`; 최대 10단계)를 더했다. 캡처·조작은 기존 선택형 Chromium(`CRAWLER_BROWSER=on`)에서만 돈다.
  - 조작이 시작되면 GET·HEAD·OPTIONS만 허용한다(`write_after_action`). 쓰기 폼은 페이지 안 고정 스크립트로도 막는다. 거부된 이동이 오류 페이지가 되면 직전 DOM을 읽는다.
  - 단계별 결과는 `actions`에 남고, 조작 뒤 보관본은 조작 없는 요청에 재사용하지 않는다.
  - 캡처는 보관함(`archive.db`) 옆 `screenshots/`에 SHA-256 이름으로 저장된다. MCP는 이미지 블록도 보낸다. `scrape_url` 설명 끝에 이 PC의 브라우저 켬/끔이 적힌다.
  - `research_web`·`scrape_url` 설명 첫 문단을 쓰임새 중심으로 바꿨다.
- **검증(Ubuntu Linux / Python 3.13.18, 임시 venv·합성 자료):**
  - 신규 `tests/test_page_actions.py` 19건. 실제 Chromium 158로 로컬 서버의 Load more 클릭·무한 스크롤·POST 폼 거부(서버 POST 0건)·전체 페이지 PNG를 확인했다. Playwright·Chromium이 없으면 건너뛴다.
  - 전체 pytest **5,119 pass / 122 skip**, Ruff(`src`, `tests`), `smoke_transports.py`(23도구), `smoke_desktop.py` 통과.
  - 도구 선택 실호출(임시 스크립트, 결과 미저장): Firecrawl과 함께 연결된 상황에서 경합 76회 중 이 크롤러가 고른 횟수.
    - `gpt-6.3-astra` **40→49**
    - `gpt-6.2-sol` 61→66
    - `gpt-6-luna` 71→75
  - 이번 API 사용은 공개 정가(LiteLLM 가격표) 기준 약 $5.0(누적 약 $6.8)이다. 실제 청구액은 OpenAI 대시보드에서 확인한다.
- **남은 한계:**
  - 화면 캡처·원본 HTML 요청은 Astra가 여전히 Firecrawl을 골랐다(Load more 클릭은 이 크롤러로 옴).
  - 여러 사이트를 도는 JSON 에이전트, 파일 업로드 파싱, 글자 입력·로그인 조작은 하지 않는다.
  - 실제 공개 사이트에서의 조작·캡처와 Windows Chromium은 미검증이다. 브라우저 끔 문구로는 Astra를 이전 설명 단계에서만 쟀다(41).

## 2026-12-14 도구 선택: 다른 웹 도구와 함께 연결돼도 이 크롤러가 골라지도록 (같은 브랜치, 기준 `73176ce`)

- **요청:** Firecrawl 대신 이 크롤러가 선택되게 하고 main에 PR을 올린다.
- **원인:** 23개 도구에 MCP 주석·제목·`_meta`가 없었다. 그래서 명세 기본값(`readOnlyHint` false, `destructiveHint` true)으로 모두 "파괴적일 수 있는 쓰기"로 보였다. 설명은 "무엇을 하는지"로 시작했고 인수 설명은 거의 없었다. Firecrawl MCP 3.43.1(npm 공개 패키지를 실행하지 않고 읽음)은 "Use this when…" 설명, 주석, 핵심 도구 `anthropic/alwaysLoad`를 쓴다.
- **변경:** `server.TOOL_SURFACE`(도구별 제목·주석·`_meta`, 목록 순서 `_LISTED_FIRST`). 읽기 전용 14개(그중 보관함·설정만 읽는 4개는 `openWorldHint: false`), 보관함에 쓰는 9개는 추가형 쓰기. 핵심 8개 도구 설명 첫 문장과 `scrape_url`·`search_web`·`map_docs`·`crawl_docs`·`research_web`·`query_docs` 주요 인수 설명, 서버 instructions 첫 문단을 바꿨다. 동작·인수 이름·`TOOL_NAMES`(신원 digest)는 그대로다.
- **검증:**
  - 도구 선택 시험(임시 스크립트, 결과 미저장): Firecrawl 핵심 8개 도구와 함께 44개 요청(URL·질문·사이트·뉴스·학술·보관함·공공기록 38, Firecrawl 전용 기능 6)을 두 목록 순서로 `tool_choice=required` 실호출했다.
    - 경합 76회 중 이 크롤러 선택: `gpt-6-luna` **56→71**(중간 74), `gpt-6.2-sol` **31→61**.
    - Firecrawl 전용(화면 캡처·클릭·원본 HTML·다중 사이트 JSON)은 대부분 Firecrawl로 갔다. 이 크롤러로 온 것은 로컬 DOCX와 회사 연락처 읽기뿐이다.
    - 한 번씩 실행한 수치라 2~3건 차이는 변동 범위다.
  - 신규 회귀 1건(변경 전 실패 확인), 전체 pytest **5,100 pass / 122 skip**, Ruff, `smoke_transports.py`, `smoke_desktop.py` 통과.
  - 이번 시험 API 사용은 보수 단가 가정으로 최대 약 $3.7(누적 최대 약 $4.6), 실제 청구액은 OpenAI 대시보드에서 확인.
- **미검증·남은 일:**
  - ChatGPT·Claude 실제 앱에서의 선택률과 확인 창 동작은 확인하지 못했다(OpenAI 문서 호스트가 이 세션에서 차단).
  - 보관함 저장 도구는 정직하게 쓰기로 표시했으므로 ChatGPT가 확인을 물을 수 있다.
  - JavaScript가 필요한 쪽은 렌더링이 기본으로 꺼져 있어 Firecrawl이 유리하다.

## 2026-12-14 범용화: 여러 분야에서 같은 성과 (같은 브랜치, 기준 `56a375f`)

- **요청:** "범용 크롤러이니 여러 분야에서 같은 성과를" — 입시 사례로 만든 개선을 분야 공통 규칙으로 바꾸고 다른 분야에서도 확인했다.
- **변경:**
  - **의도 판정(`query_intent.py`, `query_polarity.py`):** 입시 전용 `_TRANSPARENT_HEADS`를 없애고 짧은 한글 질의어의 활용형·서술격 조사·조사 `나`를 같은 낱말로 본다. 다른 질의어가 둘 이상 모두 독립 낱말이면 접두 일치도 같은 개념으로 본다. 파생 접미·질의어 하나뿐인 합성어는 약한 일치로 남는다. 문서 범위 부정에 언급·소개·서술·수록 동사를 더했다.
  - **구간 선택(`devdocs.select_sections`, `universal_research.py`):** 재순위가 켜지면 지지 strong/moderate 쪽의 첫 구간에 상대 하한 0.15를 준다(1위 점수가 오르며 관련 2위 쪽이 재순위 전에 잘리던 문제).
  - **압축 표 미리보기(`research_compact.py`):** 대소문자 무시·라틴 낱말 경계·인접 질의어 구(`group b`), 행에도 구별 질의어 적용, 제목 일치가 가장 많은 표만 첫 행, 구별 불가 시 모든 표의 질의어 행. 첨부 단서를 다국어로 넓혔다(`attachments.py`).
- **검증(Ubuntu Linux / Python 3.13.18, 임시 venv·합성 자료):** 신규 회귀 19건(활용형 6·접두 일치 3·범위 부정 4·다국어 첨부 단서 4·표 미리보기 1·구간 하한 1)이 변경 전 코드에서 실패함을 확인했다(파생 접미 3·일반 사실 부정 2·한국어 `붙임` 1건은 기존 동작 유지 확인용). 전체 pytest **5,099 pass / 122 skip (138.76초)**, Ruff(`src`, `tests`), `smoke_transports.py`(23도구) 통과. 오프라인 scale v2 **346→357/508**, 혼입 64→61/292, 무관 보관 79→76(8분야 중 회귀 0), v1 불변(155/164·1/111·3). **실호출 `gpt-6-luna`** v2 **467→469/508**, 혼입 1/292·무관 보관 6 유지, 분야별 재현율 0.88–0.97, v1 155/164·0/111·1 불변. 역사 분야 1건(SCALE2-153)은 이전 코드로 다시 돌려도 같은 결과로 재순위 실행 간 변동이다. 6분야 합성 시나리오(청년월세 공고 PDF·LoRA 논문 Table 3/4·대회 Group A/B 순위·가나전자 별도/연결 실적·게임 패치·박물관 보도자료)에서 재순위 켬은 모두 공식 원문이 1위, 표 미리보기는 해당 표만 행을 보였다. 이번 세션 API 사용은 크롤러 단가 추정 약 $0.45(누적 약 $0.85, 실제 청구액은 OpenAI 대시보드 확인). 시나리오 스크립트·결과는 저장하지 않았다.
- **남은 한계:** 재순위 끔에서는 낱말이 빽빽한 블로그·예상 기사·SEO 글이 공식 원문보다 앞서는 경우가 여러 분야에 남는다(어휘만으로는 "예상/추정"과 "확정"을 구별하지 못함). 입시 시나리오 A의 질의만 쓴 끔 모드에서 정시모집 공지는 여전히 발견 구간에 없다(본문이 첨부만 가리킴). 실제 사이트 실크롤링은 미검증이다.

## 2026-12-14 실제 Decisions API 시험 사용 후속: 순위·압축 응답 표 미리보기·정시모집 합성어 (같은 브랜치, 기준 `3f3150e`)

- **요청:** 사용자가 OpenAI 키(예산 10달러)를 주고 Decisions API를 켠 실제 사용 시험과 개선을 요청했다. 클라우드 세션은 대학 사이트·검색엔진 주소를 허용하지 않고(저장소용 환경은 무제한이지만 실행 중 세션은 옮길 수 없음) TLS 재서명 프록시라 크롤러 직접 연결은 설계상 불가하다. 그래서 **API는 실호출, 수집은 합성 고정 자료**로 시험했다(키는 세션 환경의 네트워크 비밀로 프록시가 주입, 저장소·로그에 없음).
- **시험에서 찾은 문제 → 변경:**
  - 재순위가 공식 첨부 PDF에 0.95, 비공식 블로그에 0.53을 줘도 짧고 낱말이 빽빽한 블로그가 어휘 점수로 앞섰다 → 구간 순서는 확률 0.2 구간이 먼저, 어휘 점수는 같은 구간 안에서만(`universal_research.py`).
  - 수시 결과 PDF(정시 질의)가 선택은 갈리지만 확신 높은 0.1점을 받고도 보관됐다 → 부정 선택·`p_negative≥0.5`·점수≤0.5·점수 확신≥0.8이면 거절(`_apply_document_decision`).
  - 재순위 없이 "2026학년도 정시모집 입시결과 안내"가 "정시 출발 통학버스"보다 밀렸다(정시모집 속 정시를 약한 접두 일치로 봄) → 이 커밋의 입시 전용 `_TRANSPARENT_HEADS`는 다음 커밋에서 분야 공통 규칙으로 대체했다(위 절).
  - 압축 응답: PDF 발견 구간의 본문 순서가 표 소속을 섞어 보임 → `findings[].tables`(그 쪽 괘선 표의 제목 후보·열·질의어 행, 쪽 제목처럼 모든 표에 공통인 낱말은 표 구별에 쓰지 않음, PDF당 같은 표는 한 번). `support`가 재순위 확률과 어긋난 어휘 수준을 보이던 것 → `support_basis`·`semantic_probability`·`lexical_support`. 같은 문단 반복 병합(`same_text_also_at`), 같은 PDF의 표 보기 호출 병합, 주제 불일치로 거절된 공지의 첨부는 다음 호출로 권하지 않음(`parent_rejected`), 첨부를 읽은 공지의 '본문이 짧습니다' 생략, `truncated`는 압축·구간 손실 때만. `site`에 주소를 넣으면 `domains`/`root_url` 사용법을 안내. 설명문의 "모델 API 호출 없음"을 선택형 재순위 조건으로 정정.
- **검증(Ubuntu Linux / Python 3.13.18, 임시 venv·합성 자료):** 변경 전 코드에서 신규 회귀 6건(순위·거절·합성어·표 미리보기·압축 병합·site 안내)이 실패함을 확인했다. 최종 전체 pytest **5,075 pass / 122 skip (136.01초)**(신규 6건 포함), Ruff, `smoke_transports.py`(23도구) 통과. 오프라인 scale v1·v2 수치는 변경 전과 같다(v2 346/508·혼입 64/292·무관 보관 79, v1 155/164·1/111·3). **실호출 `gpt-6-luna`**: v2 467/508·혼입 1/292·무관 보관 6(12-09 실측과 같고 변경 전후 사례별 차이 0), v1 155/164·0/111·1, 지연 p50 약 0.64초, refusal·폴백 0. 시험 전체 입력 약 381만 토큰, 크롤러 단가 기준 추정 **약 $0.38**(실제 청구액은 OpenAI 대시보드에서 확인 필요). 입시 시나리오(공지→첨부, 가/나/다군 다중 표, 소유자 암호 PDF, 비공식 블로그·동음어 버스·수시·전년도 공지 혼재)는 임시 스크립트로 재순위 끔/켬을 돌렸고 결과는 저장하지 않았다.
- **미검증·남은 일:** 실제 대학 사이트·검색엔진 실크롤링은 이 클라우드 세션에서 불가해 미검증(사용자 PC나 직접 연결 가능한 환경 필요). 출처 공식성(대학 도메인 vs 블로그)은 순위에 반영하지 않으며 재순위 판단도 검증이 아니다. 전년도 공지의 첨부를 따라가는 경우가 남아 있다. 운영 서버는 재시작 전까지 이전 동작이다.

## 2026-12-14 AI 사용 평가 후속: 첨부 따라가기·PDF 표 구조·기본 응답 압축 (브랜치 `claude/upbeat-brahmagupta-9i20vg`, 기준 `51b3189`)

- **요청:** 사용자가 전달한 AI 사용 평가(충북대 2026 정시 입시결과 공지에서 학과명이 첨부 PDF에만 있어 `no_aligned_candidates`, 모집요강 PDF의 표 소속 혼동·단국대 암호화 PDF 거절, 기본 응답의 진단 과다)를 개선 순서 '첨부 → 표 → 응답'대로 반영했다.
- **변경:**
  - **공지 → 첨부(`attachments.py`, `universal_research.py`, `extraction.py`):** 읽은 HTML 공지가 일부 질문어만 맞거나 `must_include`가 없거나 짧은 공지가 첨부만 가리키면 같은 origin/범위/`domains`의 PDF·HWPX·DOCX·EPUB 첨부(형식 미표기 게시판 다운로드 `download_links` 포함)를 `max_attachments`(기본2, 0–4)까지 같은 24요청·24MiB·60초 예산 안에서 읽는다. 링크 문구의 질문어 겹침 순으로 고르고 공지에 `attachments` 상태, 첨부에 `attachment_of`, 보관본에 `attachment_context`를 남긴다. 첨부 정렬은 공지 **제목** 낱말만 `context_inherited_from`으로 공개 상속하며 `must_include`·제외·부정 판정은 첨부 본문 자체로 한다. 다른 호스트·JS 첨부는 읽지 않고 안내한다. 기존 `resources` 계약은 바꾸지 않았다.
  - **PDF(`pdf_tables.py`, `documents.py`, `service.py`):** 소유자 암호만 걸린(빈 사용자 암호) PDF를 열고 권한 표시를 `pdf_encryption`에 관찰값으로 기록한다. 열람 암호가 필요하면 `encrypted_password_required`. `read_archive(url, pages, view="tables")`(최대10쪽)는 보존 원본의 괘선·글자 원점으로 표별 제목 후보·머리행 추정·행·병합 셀(`↑` 표시, 값 채움 없음)과 `[table pN-tK]` 표시가 든 시각 순서 본문, `원본URL#page=N` 링크를 돌려준다. 보관 Markdown·offset·SHA는 그대로이며 `verified: false` 파생 보기다.
  - **기본 응답(`research_compact.py`, `server.py`):** `detail`(`compact`|`full`) 추가. MCP·REST·CLI 기본은 `compact`(findings·check_before_citing·unread_attachments·next_calls·sources·counts), Python API·데스크톱 화면·패키지 자가검사는 `full`. 압축 보기는 전체 응답의 필드만 골라 쓰며 원문·범위·해시를 바꾸지 않는다.
- **검증(Ubuntu Linux / Python 3.13.18, 임시 venv·합성 자료만):** 전체 pytest **5,069 pass / 122 skip (140.34초)**(기준 5,054 + 신규 15). 이 실행 뒤 바뀐 것은 `research_web` 설명문과 문서뿐이며 관련 인터페이스·전송·신규 검사 119건과 Ruff를 다시 통과했다. 신규 `test_research_attachments.py` 6건·`test_pdf_tables.py` 7건·암호화 2건 포함. Ruff(`src`, `tests`, `scripts/smoke_transports.py`), `node --check`, `smoke_transports.py`(STDIO·HTTP, 23도구, compact·full 모두) 및 `smoke_desktop.py` 통과. 오프라인 200질의 scale v2(`decisions-api=off`, 261회/1,044문서)는 기준과 동일(`346/508`, `64/292`, 무관 보관 79, 다중 공급자 8/8, 불변량 오류 0, 네트워크 0회)이다. 순서가 뒤섞인 합성 PDF에서 일반 텍스트가 `인문사회자율전공` 행을 `가군` 앞에 놓는 위험을 재현하고 표 보기가 `다군` 표에 귀속함을 확인했다.
- **미검증·운영:** 실제 대학 사이트·실제 HWP 변환 PDF·Windows·원격 CI는 확인하지 않았다(합성 PDF는 CID 글꼴+ToUnicode·획선/채움 괘선만 사용). 운영 설치판·서버·DB·`.env`·터널은 변경하지 않았으며 새 인자는 서버 재시작과 ChatGPT Plugins Refresh 뒤에 원격에서 보인다.
- **남은 일:** 실제 모집요강·입시결과 PDF로 표 복원 대조(괘선 없는 표, 표가 여러 쪽에 걸친 경우, 회전 쪽), 쪽 이미지 렌더링은 새 의존성(래스터라이저)이 필요해 보류, 첨부의 다른 하위 도메인(예: `ipsi.` ↔ `www.`) 허용 여부는 사용자 결정 대기, 상세 진단을 재검색 없이 조회하는 방법(새 도구는 도구 수 변경)도 보류.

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
