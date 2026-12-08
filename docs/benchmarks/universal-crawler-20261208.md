# 범용 웹 탐구 검증 기록

상태: **구현·통합 검사 진행 중**, 최종 삼자 검토 전. 기준은 기관 확장 기반 `6b3e02c`이고 새 기능의 과거 CI 대용을 하지 않는다. [상세 계획](../plans/UNIVERSAL_CRAWLER_20261208.md)과 [고정18과제](universal-crawler-20261208/spec.json)를 구별한다. 원문·실패·출력은 Git에 없는 `tmp/universal-crawler-20261208/`에 보존한다.

## 네이티브 취득과 원문 재생

| 근거 | 실제 범위 |
| --- | --- |
| `recon/` | 자체 검색6질의·대상8 logical호출·1,229,992B. LoL 목록·영/한 위키·Met JSON과403/429/범위 실패. 처음 wrapper의 scope 검사 오류는 원 실패를 보존하고 네트워크0 재생으로 정정 |
| `api-gates/` | 공식 문서/프로토콜·LoL26.23/26.22 개별 본문 등8호출·1,020,031B. 한국/영어 Wikimedia API는 robots 차단, HTML 읽기와 구별 |
| `api-gates/met-search-live-01/` | 추가 승인1호출·49B. 현재 Met `v1.1/search`의 실제 total116/3개 ID. 은퇴한 `v1/search`를 사용하지 않음 |
| `evaluation-followups/` | 별도3호출·redirect 포함77,852B. Met335538 원기록·Ghibli 작품 설명·Gutenberg 원문 텍스트. 최종 본문 bytes77,555와 구별 |

위 계수는 합계20 logical대상 호출이며 검색6질의의 내부 트래픽·robots/redirect 전체 홉을 계수한 값이 아니다. source bytes와 실제 전송/추정 charge는 각 원 영수증을 따른다. HTTP200·문서 길이·자료원 수를 품질 인증으로 세지 않는다. Firecrawl 자료 수집은 사용하지 않았다.

Met은 공식 API 문서·키 없는 실제 객체/현재 검색 응답을 확인한 명시 선택 경로다. `records_read`는 구조화 원기록 확보이며 기사 전문이 아니다. 작품 제작연도·eBook 발행/갱신·웹 취득 시각·출판 시각도 구별한다. API의 공개영역 필드는 해당 레코드 관찰값이며 포괄적인 이용허가 판단이 아니다.

## 계약 평가와 품질 한계

`scripts/eval_universal.py`의 고정18과제는 정찰 뒤 선택한 대표 공학 평가이며 블라인드·사전등록·전수 조사가 아니다. 네이티브 원본10개·보존 거부4개·합성2개·검색 메타데이터2개를 구별한다. Met 검색에서 반환된3개 ID 중 실제 확보한 것은335538 원기록 한 개이며, 미보유2개는 **fixture gap**으로 표시하고 실제 사이트 실패로 세지 않는다.

개발 재생은18개 계약 검사를 통과했다. 본문/원본 SHA·문자 범위, 수치/부정어, 표 셀, JSON pointer/타입, 비영속0저장, source 오류와 정상 빈 결과, 거부 미재시도를 검사한다. 처음 Hokusai 표 대조가 pipe Markdown만 허용해 실패한 것은 평가기 문제였다. 실제 안전한 HTML 표의 셀은 보존됐고, 원 cell명세를 유지한 채 두 표 형식을 비교하도록 수정했다. 최초 실패도 보존했다. `semantic_assessment`는 모든 과제에서 `not_assessed`이며18/18 답변 정확도라는 뜻이 아니다.

## 도구 선택과 실제 여정

`tool-choice/`는 실제22/23개 로컬 MCP 카탈로그와 같은7개 관련 Firecrawl 공개 도구 설명·같은18질문을 제공한 통제 평가다. 양쪽 모두 입력 schema를 제외하고 설명과 로컬 server instructions를 제공했다. 원문 전체·packet SHA·독립 Sol/High 판단을 보존했다.

기존 조건 local8/18, 새 조건 local18/18을 관찰했다. 새 조건은 일반 질문에 `research_web`, 알려진 전체 URL에 `scrape_url`, 사이트 지도에 `map_docs`, 보관/학술/인용/원전에는 해당 전용 도구를 골랐다. **각 조건 평가자1명·반복 없음·실제 카탈로그 도구 실행0회**다. 완전한 호스트 도구 집합·호스트 정책·지연·추출 품질·Firecrawl 실제 성능의 비교가 아니다. 모든 AI가 먼저 선택한다는 보장은 하지 않는다.

별도 fresh Sol/High의 실제 in-process MCP 여정은 `journey/agent-01/`에 있다. 알려진 후보를 준3질문에서 실제 MCP5회(J1 게임1회·J2 소장품3회·J3 원전1회)로 요청 근거를 확보했다고 평가했다. J2의 첫 `map_docs(site='met')` 오선택 실패와 목록 조회 뒤 `research_web(sources=['met'])` 회복을 보존한다. 소스 변경/소켓 시도/새 네이티브 요청은0이다. 이는 후보가 주어진 보존 원문 여정이며 검색 엔진의 실시간 발견이나 실제 호스트 전체 라우팅을 확인한 것은 아니다.

## 자동 검사와 인계

- 표적 순수/서비스/전송/UI·보관 검사와 실제23도구 STDIO/REST/HTTP MCP·격리 Desktop·Node25개 검사를 확인했다. `qa/transport-r2/`는 설치검사 수정 후113개 런타임 파일과 연결되며 Node는 같은 JS bytes의 앞선 결과를 재사용한다.
- 첫 전체 검사4,621pass/8skip/4fail은 설치검사의 고정22조건 때문이었다. 23조건과 실제 `research_web` 오프라인 캐시·최소 MCP 인자·본문/offset/해시 검사를 넣고 관련47개를 다시 통과했다. 이후 전체4,626pass/8skip/경고6·363.54초와113개 런타임 bytes가 같은 wheel을 확인했다(`qa/pytest-integrated-02.log`, `qa/wheel-integrated-02-receipt.json`). 이는 검색 의도 R15 수정 전 V1 근거이며 새 의미 개선의 검증으로 쓰지 않는다.
- 같은 V1 체크포인트 `b7bf664`의 [CI138](https://github.com/mogim0916/local-research-crawler/actions/runs/47996896038)은 양 OS의17단계를 통과했다. Windows Python3.12는4,591pass/43skip/경고6·332.32초, Ubuntu는4,512pass/122skip/경고6·156.55초다. 원 로그는 `qa/ci138/`에 보존하며 이후 R15 변경의 검증과 구별한다.
- 최종 source freeze·wheel 전 파일 바이트 확인·fresh Astra/Max 직접 중립 인계·Claude/Gemini 최종 검토는 아직 완료로 세지 않는다. [기록자 인계](../reviews/institutional-coverage-20261208/REVIEW_HANDOFF.md)에 실제 커밋/판정/남은 일을 연결한다.
- NVIDIA·어디가 metadata-only, 일부403/429·robots·JS/로그인·암호화·HWP/OCR/영상전사 미지원, 학술 한국어 순위 미해결, 최신판/주장 진위/장르 전수 품질 미인증을 유지한다. 운영 설치판·터널·원격 Plugins Refresh는 변경하지 않았다. 공유 `.bin`/HWPX는 새 버전 참여 PC가 필요하다.

## R15 의도·다의어 우선 개선

사용자의 사회 ‘운동’→랫풀다운 경험은 당시 실제 호출/버전이 미확인인 보고다. 현재 V1의 독립 합성 진단에서는 전체 ‘사회 운동’ query를 보존해도 공급자 후보 순서·문서별 단어 하나의 OR 채택으로 랫풀다운이 먼저 반환됐고, max_pages1에서는 그것만 남았다. 영화 곡성/곡성군, 다크 드라마/다크모드, 음악 밴드/우주 문맥도 같은 경로를 재현했다. 정상 신체 운동·‘사회적’ 헬스·비교/부정 설명을 단순 금지어로 제거해서는 안 된다.

`tmp/query-intent-diagnosis/{REPORT.md,results.json,summary.json,reproduce.py}`는 네트워크0·관련 소스6SHA 전후 동일인 합성 근거다. 사용자 지정 Gemini Neon/xhigh의 집중 계획은 `query-plan-r1/`에 별도 보존하며,335파일 작업트리 snapshot과 부모6b3e02c를 구별한다. 이 의미 개선·hard-negative/recall 평가와 최종 삼자 검토는 아직 완료되지 않았다.

지정 모델의18분 timeout 원 시도 후 같은 대화·모델·읽기 전용 설정의 `query-plan-r1-resume1/`에서 상세 계획을 받았다. 그 뒤 후보/문서/공동 구간 정렬과 의도4인자·모호성/거부 진단을 구현했다. `intent-dev/pytest-full-01.log`는4,699pass/8skip/경고6·372.06초, 엔진46개·관련 통합294개·인터페이스138개는 각각 해당 로그/receipt를 따른다. 뒤에 발견한 UI `observed_senses` 필드 표시는 별도 표적 검사와 새 JS 검증 대상이며 Python 전체 검사와 시점을 구별한다.

고정18과제의 R15 개발 첫 재생은7/18이었다. 모두 저장 전 `_page` 관측 사본에서 original 참조를 읽은 평가기11건 오류였다. 관측 사본은 보존하고, 저장 완료 후 실제 DB 본문 SHA=관측 SHA=반환 SHA와 실제 원본 bytes를 따로 확인하도록 수정한 두 번째 재생은18/18이다. 명세·원문 입력은 불변이며 의미 판정은 여전히 `not_assessed`다. 근거는 `evaluation/intent-deferred-save-harness-fix-receipt.json`과 `intent-development-01/02/`에 있다.

별도 `intent-native-dev/`는 V1으로 검색4질의·후보21건·본문6 logical호출/676,128bytes를 확보했다(5추출·1 robots차단). 붙여 쓴 사회운동 질의의 공급자 오류도 보존했다. 이 표본의 실제 검색에서는 오의미 혼입을 관찰하지 못했고, 정상 신체 운동 표본을 사회 질의에 교차한 음성 대조와 구별한다. 구현 후 실시간 개선의 증거로 쓰지 않는다.

12질문·36문서의 별도 **합성 held-out**은 입력/잠정 라벨을 다른 에이전트가 작성하고, 별도 판정자가 저자 라벨·코드를 보지 않고 판정했다. 저자의 test_kind 노출과 단일 AI 판정의 한계가 있다. 구현자/Gemini는 동결 전 입력/라벨을 열지 않으며, 다른 fresh 호스트는 질문/대화와 실제 MCP 카탈로그만 보고 호출 인자를 작성했다. 원 제출 질의의 V1/R15 기본 경로와 호스트가 맥락을 보존한 새 호출을 분리 평가한다. 실행/의미 판정 결과는 아직 대기다.

### f16 동결 평가와 R2 수정

f16b2a4의 [CI140](https://github.com/mogim0916/local-research-crawler/actions/runs/48001308659)은 양OS17단계 통과였다. Windows4,664pass/43skip/경고6·319.27초, Ubuntu4,585pass/122skip/경고6·173.43초다. 정확 동결18과제도 계약18/18·114소스 불변·네트워크0이며 의미 판정은 `not_assessed`다. `qa/ci140/`와 `evaluation/final-intent-r1/`에 보존한다.

별도 합성12질문의 원저자/독립 gold36개는 일치했지만 전문가 인증은 아니다. 문서별 중복 구간을 제거한 결과는 다음과 같았다. 미확정 의미 문서는 분모에서 따로 분리했다.

| f16 평가 조건 | 관련 문서 recall | 무관 문서/반환 비모호 문서 | 침입 발생 질문 |
| --- | --- | --- | --- |
| V1 원 제출 질의 |11/15|11/22|11/12|
| f16 같은 원 제출 질의 |5/15|12/17|10/12|
| f16 호스트가 질문/대화를 보고 만든 호출 |11/15|9/20|9/12|

기본 호출의 recall과 침입 비율이 악화했으므로 개선 성공으로 판정하지 않는다. 호스트 조건은 인자가 달라 코드만의 인과 효과가 아니다. 조건 이름을 숨긴 별도 평가자는 각36옵션을 먼저 고정 판정했고, 이후 조인한 의미 점수 합계는 V1 2/24·f16 기본2/24·호스트5/24였다. 이 점수는 반환 문서 recall과 다른 지표다. `intent-evaluation/`의 원지표·매핑/출력 SHA·고정 판정을 보존하며 같은12개를 재실행해도 새 블라인드 평가가 되지 않는다.

Gemini 첫 정적 검토는 P1 3/P2 4, fresh Astra/Max의 첫 독립 검토는 P2 4묶음 수정 요청이었다. 이 숫자를 고유 확정 버그 수로 합하지 않는다. Gemini의 ‘창 병합 stale SHA’ 주장은 f16 PDF301/310·EPUB301의 fresh/cache/restart9경로에서 비재현이며, `archive.py`의 원자적 해시 갱신이 이미 막는다. `merge-review-verification/`에 반증을 보존하고 해당 코드 수정은 하지 않았다. Claude 첫 시도는 정확 모델/1M 설정으로 읽던 도중 계정5시간 사용량 제한에 걸려 판정 없이 종료됐다.

R2는 원 독립 개념 분모와 한정 조사·복수형/숫자 표기 일치, 문장 주변 대조·부수 언급 보호, 점수순 sparse 후보·남은 예산 회복, 등록 scope 이동의 별도 요청 예산, 입학 프로필 별칭, 실제 UI payload, 수용 페이지 기준 metadata-only 판정 및 오류/후보 진단을 수정한다. 원문·query는 바꾸지 않고 한정 색인 별칭만 사용한다. `intent-dev/r2-f16-counterexamples.log`는 f16 원 실패를, 올바른 입학 scope로 정정한 별도 로그는 실제 별칭 실패를 보존한다. 새 엔진83·통합348·추가28·UI59 검사는 통과했으며 전체·최종동결 재생·새 source 검토는 별도 확인한다.

R2 `31a419a` 첫 전체는4,753pass/8skip/경고6·2fail·373.61초였다. 기존 `test_devdocs_relevance.py`의 질문 문법이 정확한 flag보다 앞서는 후보 선택과 백틱 `is` 식별자 우선 구간 두 회귀를 고쳐 관련235개를 다시 통과했다. `intent-dev/r2-pytest-full.log`와 `r2-grammar-recovery.log`를 구별한다. 이때 새 평가 자료는 별도 fresh 저자가 source·기존 자료·판정·인터넷을 읽지 않고10개 완전 질의/2개 caller 맥락 누락의12사례·36문서로 작성했다. 동결 전 개발자에게 개별 입력/정답을 공개하지 않으며, 후자의 숨은 뜻 복원을 기본 엔진의 능력으로 인증하지 않는다.

### R3~R5 검증과 남은 의미 손실

R2b `51b15a6` 전체4,755pass/8skip, CI144 양OS 통과 뒤에도 새12질의에서 관련 재현율이 악화했다. R3b `e494e5d`는 별도 새12질의의 완전10개에서7/13→5/13으로 감소했고, 잃은5문서 중4개는 미취득·1개는 어휘 관문 거부였다. 코드 검사는4,959pass/8fail/8skip, CI148 양OS 같은8fail였다. 원 실패는 보존했다. 관련도/상태 보완과 지정 Gemini의 집계 기반 재계획 뒤 R4 `d68ece7`은 전체5,020pass/8skip/경고6·380.57초와 원문·전송·설치 계약을 통과했으나, 삼자 검토 모두 수정 요청이었다.

R4 새20질의·60문서는 독립 저자2명과 별도 gold 판정자가 source freeze 전에 고정했다. root·Gemini는 개별 입력/정답을 열지 않고 집계만 받았다. 관련 문서/무관 문서는 기준14/23·14개→기본12/23·10개였으며, 완전16질의는11/19·12개→10/19·8개였다. 빠진 관련2문서는 별도 미확인 발췌로 반환됐다. 인수가 다른 호스트 조건은 전체12/23·6개, 맥락 누락4질의는4/4·무관0으로 분리한다. 미확인 발췌나 미열람 metadata를 관련 재현율로 더하지 않는다. 조건을 가린 sections-only 판정은8/40→13/40→22/40점이며 문서 재현율과 단위가 다르다. 실제23도구/별도6합성질의의 fresh AI 여정은11회 MCP·선택본문21/명시적 비본문1·독립11/12점, 근거 범위 초과1건이었다. Firecrawl 선택지가 없는 좁은 시험으로 전역 우선 사용/실웹 품질을 인증하지 않는다.

R5 `96227c7`은 삼자 P2의 실제 반례 네 경로를 수정했다. 짧은 한글의 접두 일치가 높은 어휘 확신/자동 보관으로 승격되지 않게 하고 정상 합성 표기를 보존했으며, 실제 UI 후속 검색의 의도4인자·첫 취득 timeout 상태/시도 수·사이트맵 정렬을 보완했다. 전체 **5,060pass/8skip/경고6·391.15초**, 세 전송23도구·Desktop23·Node25·관련102개·wheel116파일·새 venv 실제 설치/CLI 시작·종료가 통과했다. 고정18계약/기관29재생/병합PDF·EPUB9경로도 통과했다. 근거는 `intent-short-concepts-r5/`, `qa/intent-transport-r5/`, `qa/wheel-intent-r5/`, `qa/wheel-clean-r5/`, `evaluation/final-intent-r5/`, `merge-review-verification-r5out/`와 기관 `replay-universal-r5-01/`이다. metadata·원기록·미확인 조각과 의미 `not_assessed`를 구별한다.

같은20질의의 R5 **회귀 재생**은 기본 관련12→10/23, 무관10/모호5 유지였다. 추가 손실2개는 실제 취득·eligible이지만 `strong/phrase_match`→`weak/short_compound_only`로 바뀌어 sections와 unverified 모두0이었다. 개별 사례/정답을 열지 않은 채 `intent-regression-r5-evaluation/AGGREGATE.json`·`LOSS-OUTPUT-TRACE.json`의 기계 관측으로 후속 보완을 계획한다. 호스트 조건은 변화0이다. 이 결과를 새 블라인드 평가나 관련 재현율 개선으로 부르지 않는다.

CI150은 계정 수준 제한으로 양OS 작업 시작0이었다. R5 [CI152](https://github.com/mogim0916/local-research-crawler/actions/runs/48033148350)도 양OS steps/logs가 없으며 새 Linux 통과가 아니다. 운영 설치판21도구·서버·DB·`.env`는 유지한다. 한국어 학술 B1·OCR·자동 번역·전 장르/언어/사이트 의미 품질과 운영 규모는 미해결이다. 보존 실패/개별 판정/동결본·호출·해시 근거는 로컬 `tmp/universal-crawler-20261208/`에 남긴다.

### R6 동결본 — 약한 자료의 정직한 노출

코드 `3749614c526e527412f0fdc8d97cd63e0624d07b`는 지정 Gemini의 R6 상세 계획을 받은 뒤 축A만 적용했다. 약한 문서가 구간 선택에서 빠지면 하드 거부와 구별해 별도 발췌 후보로 노출하고, 이미 구간이 있는 URL은 중복하지 않는다. 후보 우선순위·2개/각1,200자·48KiB 절단과 실제 누락 수량을 보고한다. 확신을 다시 올리는 축B는 채택하지 않았다. 기존 네 P2 수정과 강제 제외·원문·보관·보안을 유지한다. 원 red6건, 개발 중 Counter import/검사 경로 오류, 추가 하니스의 파일명/잘못된 direct-status 가정은 각각 원형을 보존했고 제품 결함과 구별했다.

- 로컬 Windows/Python3.12.16 전체 **5,069pass/8skip/경고6·390.19초**. Ruff·JS 구문, 실제23도구의 STDIO/REST/HTTPMCP·Desktop23·Node25 통과. 관련111개는 전체와 중복이므로 합산하지 않는다. 새 weak 발췌의 실제 saved true/false·원문 구간/SHA/quality·다섯 수량·페이지 상태를 세 전송에서 확인했다.
- 새 wheel116파일/아이콘과 source/snapshot 일치. **기존 R5 격리venv를 R6 wheel로 갱신**해 의존성 불변/pipcheck·실제 site-packages116·격리 packagedCLI 시작/health23/종료/포트폐쇄·Desktop23을 확인했다. R6 새 venv 생성이라고 부르지 않는다. 운영 `.venv`·설치·서버·DB는 유지했다.
- 고정18계약18/18(의미18건 `not_assessed`), 기관29의110회 재사용/native0·24과제43구간/40본문SHA/4원본, PDF301/PDF310/EPUB301×fresh/cache/restart9경로의 DB/응답/range/원본/FTS/coverage 불일치0·캐시6회0fetch를 확인했다. 새 weak 누락 경로의 일반 의미 품질을 이 계약으로 인증하지 않는다.
- 같은20질의의 R5→R6 관련 구간은 두 조건 모두20/20질의 text/URL/range/content+rawSHA가 같다. 기본 related R/I/A는10/10/5, host는12/6/2다. 별도 unverified R/I/A는 기본4/4/6·host1/3/0이고, **새 weak2개만** 직접 조인하면 기본R2/I0, hostR0/I2다. 기본의 추가 관련 손실2개는 unverified에 노출됐으며 related 복귀는0이다. 약한 적격 중 발췌도 없는 문서 수는 두 조건0이었다. `limits`/handoff 합계 다섯 값은 기본14/14/0/2/0, host4/4/0/2/0이며, 이는20질의 합계이고 개별 응답은 최대2조각이다. `sections`와 `unverified` 교집합0이며 합집합을 관련 재현율로 세지 않는다.
- 마지막 fixed6/full23catalogue 여정은 R5 source의11actualMCP/사용5도구/본문18+qualified metadata1이며, 별도 fresh 판정11/12점·근거19개 관련/unsupported1옵션2주장·범위초과1옵션을 보존한다. R6/실웹/전23기능/Firecrawl 선호의 검증으로 바꾸지 않는다.

동결 source357파일 manifest SHA `c353aae645af489c01a0998b87cca44b27265d0302efa4a3b686ee0451707fd6`, runtime116 별도 map SHA `1c2e9bb15d7dcc1bad88127c540a81b2fd523a433b2a1fd05abd2749f42417fb`, QA19파일 manifest 실제 bytes SHA `4c6f37da343a27b901711dbace083bed3fad4f0ac2604ea39e2cc35898e76a25`다. `review-r6/`, `qa/intent-transport-r6/`, `qa/wheel-intent-r6/`, `qa/wheel-upgrade-r6/`, `evaluation/final-intent-r6/`, `merge-review-verification-r6out/`, `intent-regression-r6-evaluation/`와 기관 `replay-universal-r6-01/`을 따른다. [CI154](https://github.com/mogim0916/local-research-crawler/actions/runs/48037250897)는 양OS steps/logs=null/테스트 시작0이며, 새 Linux 통과가 아니다.

### 같은 R6 코드·QA의 삼자 최종 판정

| 검토자 | 실제 설정·검토 범위 | 코드 판정 | 열린 P1/P2 |
| --- | --- | --- | --- |
| Claude Code | Opus5.5/xhigh/Autocompact1M, 같은 대화 재개·Read/Glob/Grep만·17turn·exit0/is_error=false | approve_with_nits | 0/0 |
| Antigravity Gemini | Neon/xhigh, 주 계획 대화 재개·read_file만·13turn·SUCCESS/exit0 | approve_with_nits | 0/0 |
| 기록자 직접 인계 Astra | 최초 fresh gpt-6-astra/max/fork-none의 독립 후속, 타현재결론/원계획/개별gold 미열람·격리 검사616pass/경고4·29.92초 | approve | 0/0 |

Astra는 원15호출·실제 UI 후속4힌트·timeout1시도·새 약한 적격 우선순위/2개상한/NFD/중복/0자동저장·실제56,246→45,013bytes 절단과 계수를 확인했다. 실제 소스·scratch357/116·QA19 전후 불일치0·외부 socket/DNS0이며 내부 loopback은 별도213건이다. 자신의 F1~4/UI P2/시도수 지적을 해당 결함 범위에서 닫았다. Claude·Gemini의 현재 판정을 전달하기 전에 Astra의 판정이 고정됐다. Gemini는 계획자 겸 검토자이며 fresh 독립 첫 검토로 세지 않는다. Gemini가 R6에서 언급한 R4 네 지적은 통합 네 항목이며, 원 작성자 수(Claude1/Gemini2/Astra1)와 구별한다.

비차단 의견은 띄어진 짧은 개념쌍의 과신·`정의`/`도`/`만` 휴리스틱·다중 공급자 순위 결합·극단적 마감의 저장 결과 표시·메타데이터 설명/극단적 절단 UI 안내에 남는다. 새 필수 수정은 없으며 승인 후 런타임을 다시 바꾸지 않았다. 전체 의미 목표·Firecrawl 우선 선택·CI/Linux·운영 반영은 미완으로 유지한다. 최종 기록 변경은 문서만이며 검증 런타임과 구별한다.

각 보고서 실제 bytes SHA는 Claude `7274608d39667887c5e4a2744d62df179d1e4da086873dc074f34573436b7dd1`, Gemini `7702e26ac8561a1f15f57a28808fdc6a2ab0e8fb5e2696081cf53284b62700eb`, Astra `0adf282a83573ae1651c397b6f76b6edc5c1129fdc5f3b7a24a44e7224c369c5`다. Astra receipt `570e4a39ab508185bab807847b2bafa375dffd183a0a68a18c05138b1c75fc13`, 부모 최종 packet 감사 `b034a185b7e2fa60869f3e96fd4234c0ea2c205992731e83c2217e0aa5af33da`를 연결한다. 보고서는 `review-r6/{claude,gemini}/review.md`와 `astra-universal-r6/{REPORT.md,INDEPENDENT_REVIEW_RECEIPT.json}`에 원형 보존한다.
