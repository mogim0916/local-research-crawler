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
