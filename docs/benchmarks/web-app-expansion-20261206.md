# 웹 앱·자료 확장 검증 기록

진행 중이며 출시 판정이 아니다. 범위와 고정 수용 기준은 [계획](../WEB_APP_EXPANSION_PLAN.md)에 있다.

## 기준과 첫 검토

- 기준 `ad4287e`: 이 PC에서 pytest 2,331 pass·0 skip, Ruff, STDIO·HTTP 스모크 17개 도구 통과. 근거 `tmp/web-app-expansion-20261206/baseline/`.
- Phase 1: 전체 pytest 2,542 pass·0 skip(94.88초), 의존성 경고 4개. 이후 바로가기 경로 보호 추가 후 데스크톱 관련 37 pass. Ruff·기존 전송 17개 도구 통과. 확장 모듈은 이 시점에 공개 서비스로 연결되지 않았다.
- 격리 프로젝트의 실제 Shell 링크에서 5회 단독 실행·5회 동시 실행·종료를 확인했다. 초기 최장 15.156초와 후속 측정은 각각 보존한다. 바로가기 경로 보호 후 중앙값 2.188초·최장 2.484초, R1 수정 후 중앙값 2.343초·최장 3.125초였다. 실제 브라우저 렌더링·사용자 바탕화면 설치는 아직 미검증이다.
- HTTP 역할의 데스크톱 스모크 통과: 부트스트랩·세션·인증·Origin·보관함·중복 실행·종료. 운영 8765 서버·DB·터널은 변경하지 않았다.

근거: `tmp/web-app-expansion-20261206/r1-desktop/`. 일부 실패한 초기 하니스와 수정 근거도 보존한다. Windows venv의 실행 리디렉터 PID와 실제 호스트 PID가 달라, PID 등치 대신 생성시각·서명된 소유 증명으로 검사하도록 하니스를 고쳤다.

## 계획에서 구체화한 점

- 같은 버전의 다른 소스·설정을 재사용하지 않도록 패키지 내용 해시와 설정의 HMAC을 소유 증명에 포함했다. 설정값은 응답하지 않는다.
- 원본 파일은 완성된 임시 파일을 fsync·해시 검증한 뒤 배타적 hard link로 공개한다. 같은 해시의 동시 저장도 기존 원본을 덮어쓰지 않는다. 이 방식의 NTFS 동시 저장 검사 통과.
- Known Folder 자체의 정상 리디렉션은 따르며, 그 아래 바로가기 파일·앱 폴더의 심볼릭 링크·정션은 거절한다.

## R1 지적과 수정

읽기 전용 독립 검토는 P1 없음·P2 4개로 재검토를 요청했다. 부모가 서버 교체 시 인증값 전달을 재현하고, 같은 TCP 연결에서 소유 증명과 요청을 수행하도록 고쳤다. `httpcore.AsyncHTTPConnection`을 요청마다 새로 만들고 풀·재연결·재시도를 사용하지 않는다. 증명 직후 닫힘·잘못된 주소·과대·압축 응답은 인증값 전송 전에 실패한다. 백엔드 401/403은 UI 세션 만료와 분리해 502로 보고한다.

나머지 수정은 POSIX 재바인딩 옵션 복원, idle 세션 LRU 회수와 진행 중 요청 보호, inbox 경계 검사 추가다. Windows 고정 임시 포트에서 실제 서버의 keep-alive 종료(10초) 후 중지·즉시 재시작(2.234초)이 통과했다. Windows TIME_WAIT 문제는 재현되지 않았고 독점 바인딩을 유지한다. POSIX 실제 OS 실행은 CI에서 확인할 예정이다.

Pythonw 경고 로그·인자 오류 알림, 종료 확인, 수신 주소의 서명 포함, 두 번째 실행의 URL 검증도 보완했다. 스모크는 venv 리디렉터를 거치지 않고 직접 생성한 프로세스를 검증·종료한다. 유지된 Windows 프로세스 핸들이 있어도 종료한 프로세스를 살아 있다고 판단하지 않도록 고쳤다. 첫 실패 하니스의 PID 5460은 생성시각을 대조했으며 현재 살아 있지 않다. 기존 증거는 삭제하지 않았다.

수정 후 전체 검사 2,631 pass·2 skip(Windows 파일 심볼릭 링크 권한 부족)이었으며, 마지막 프로세스 생존 판정·전송의 기본 포트 처리까지 고정한 코드에서 전체 검사를 다시 수행 중이다. 실제 정션 경계 검사는 통과했다. 데스크톱/전송 스모크 17개 도구와 인증 연결 검사 10개가 통과했다. 근거는 `r1-desktop/{fixes,integrated,pinned-after.txt,direct-owner-smoke3}`다. 새 기능 연결 전 R1 재검토가 남아 있다.

## R1 재검토와 통합

코드 `0682520`에서 전체 pytest **2,632 pass·2 skip·경고 4개**, Ruff, 데스크톱 및 17도구 전송 스모크가 통과했다. skip은 Windows 파일 심볼릭 링크 생성 권한 부족이며 실제 디렉터리 정션 검사는 통과했다. 독립 R1 재검토는 **approve**, P2 4개 모두 closed였다. 검토자는 읽기 전용으로 코드·근거를 확인했으며 검사를 직접 실행한 것으로 표시하지 않는다. 근거: `r1-desktop/claude-round2/`.

통합 `8751e08`에서 도구 **21개**, REST·CLI·웹 UI에 개발 문서·장문·EPUB·HAL·인용 내보내기/탐색을 연결했다. 관련 서비스 검사 185개와 STDIO·HTTP 21도구 및 데스크톱 스모크가 통과했다. 전체 검사 첫 실행은 2,735 pass·2 skip·1 fail였다. 기존 robots TTL 검사의 실제 짧은 sleep이 Windows에서 일찍 깨어나는 재현을 보존하고, 검사에만 가상 단조 시계를 주입했다. 네트워크 145개 검사가 통과했으며 새 전체 결과는 아래 후속 기록으로 확인한다. 최초 실패 로그를 삭제하지 않았다(`r2-capabilities/pytest.txt`, `network-clock-after.txt`).

## 개발 문서 실제 대조

고정 과제 [devdocs-v1](devdocs-v1/queries.json)를 변경하지 않고 실제 `CrawlerService`와 별도 DB로 실행했다. 최초 B(사이트 발견)의 Q1/Q3 누락은 원 응답을 보존한 뒤 일반 질의 토큰·제목/경로 가중치·중복 표현 읽기 순서를 개선했다. 문법 단어만인 Python 질의와 인용한 식별자도 별도로 확인했다(관련 검사 65 pass). 정답 URL이나 질의를 코드에 특별 처리하지 않았다.

수정 후 A(알려진 URL)·B(사이트 발견)·C(같은 보관본, 네트워크 금지)에서 필수 Q1–3이 각각 **3/3**이었다. 응답 약 19–24 KiB, A 최장 9.25초, B 최장 10.72초·호출당 최대 11 HTTP 요청, C 0.25–0.28초·네트워크 0회였다. 모든 반환 구간의 원 보관 Markdown 오프셋·해시·취득 시각을 대조했다. 이는 세 과제의 관찰이며 모든 질의의 관련도나 완전성을 인증하지 않는다. 근거: `live/devdocs-integrated/`(최초 실패 포함), `live/devdocs-integrated-fixed/{receipt.json,gate-summary.json}`, `r2-capabilities/H1-relevance/`.

공식성은 발행기관 페이지가 가리키는 문서 호스트·robots·제한된 발견과 표본 구간을 확인한 상태다. Claude Code와 Python만 등록했다. Python 3.14 `asyncio-task` 알려진 URL에서 정확한 여섯 구간·26,011바이트·2 HTTP 요청을 확인했다. Python 루트 sitemap은 판본 진입점과 최상위 링크 26개를 발견했으나 **루트의 `asyncio` 필터는 0개**였다. 깊은 API 문서는 정확한 판본 URL/좁은 root를 주는 편이 낫다. 전체 사이트 수집·전체 공식 문서 검수라는 뜻은 아니다. 근거: `live/{official-publishers,policies,python-versioned,python-map}/`.

## 장문·학술 실제 대조

- 실제 공개 336쪽 PDF를 공식 랜딩의 다운로드 링크에서 안전 수집했다(SHA256 `a911699703e3677f93c831b20dbbe53897e74fbb89ab5b93ccb6c83a5f930747`). 고정 원본의 오프라인 서비스 재생에서 1–300쪽 12.92초, 301–336쪽 1.63초, 두 번째 원본 다운로드 0회, 같은 archive/FTS 한 행·최초 취득 시각 유지·336쪽 완료를 확인했다. 실제 네트워크 취득과 오프라인 재생을 구별한다. 기존 프랑스어·수학 PDF의 기본/명시 창 문자열·해시·손상 신호도 유지됐다. 원본 300·301·336쪽을 렌더링해 일부 각주·연도·숫자·부정어·발음 구별 부호를 대조했으며 전체 시각 검수나 과학적 타당성 인증은 아니다. 근거: `live/{longdoc-original,longdoc-replay,longdoc-visual}/`.
- HAL 실제 검색 3개·판본 해석 2개, OpenAlex 실제 시드 2개의 1홉 탐색은 응답 성공이었다. HAL 본문 추가 시도는 **needs_review / insufficient_evidence**였으므로 본문 확보 성공으로 세지 않는다. 근거: `live/{research-workflows,hal-body}/`.
- DOI 5개를 독립 CSL-JSON 응답과 대조하고 총 15개 내보내기 레코드를 확인했다. 하니스의 선택값 대조는 통과했지만, **DOI-5의 공급자 간 저자·날짜·URL·판본 주장 차이는 미해결**이었다(`comparison_requires_review`). 독립 R2가 충돌 보고 누락과 근거 없는 병합 venue 내보내기를 확인했고 아래에서 수정한다. 모든 서지 필드가 독립적으로 확정됐다는 뜻은 아니다. 원래 하니스의 doi.org robots 리디렉션 거절·예산 소진도 보존하고 정확한 HTTPS `www.doi.org` robots 경로만 허용해 후속 실행했다. 기존 응답 재사용은 SHA로 확인했으며 전체를 새 취득한 것으로 세지 않는다. 온라인/인쇄 날짜 차이와 연도만 제공된 정밀도는 보존했다. 근거: `live/{workflow-conditions.json,doi-policy,doi-followup}/`.

EPUB·자료원 API 회귀 fixture는 합성이다. 실제 EPUB 서적 전체·그래프 전체·자료원별 일반 품질 검증으로 확장 해석하지 않는다.

## 실제 브라우저와 실행 경계

격리 DB의 실제 Chrome에서 보관함 읽기, BibTeX 다운로드, inbox PDF 2–3쪽과 미추출 쪽 추가, EPUB 장 선택, 개발 문서 구간을 확인했다. `<script>` 원문은 텍스트로 표시됐고 부트스트랩 값은 주소에서 제거됐다. 내려받은 합성 BibTeX 160바이트의 해시도 대조했다. 이는 네이티브 화면 조작으로 관찰한 결과이며 E2E 스크립트가 화면 단계를 자동 판정한 것은 아니다. 근거: `e2e/native-browser/{browser-review.json,download-review.json,server-receipt.json}`.

브라우저 종료 확인 단계에서 컴퓨터 사용 도구의 URL 안전 검사가 중단되어 **GUI 종료 결과는 미확인**이다. 사용자가 확인창을 취소했고, 소유한 격리 서버는 서명된 native control CLI로 정상 종료했다. 이후 화면 조작을 재개하거나 다른 UI 자동화로 우회하지 않았다. HTTP 종료·CLI 종료 회귀와 이 GUI 관찰의 한계는 구별한다.

운영 8765 서버·DB·`.env`·터널은 변경하지 않았다. 기존 서버의 소유 증명을 확인할 수 없으면 bearer를 보내지 않고 앱 전용 임시 포트를 사용한다. 운영 원격 연결에 새 21개 도구가 보이려면 별도 서버 갱신과 ChatGPT Plugins Refresh가 필요하다.

## 남은 검증

통합 후 전체 pytest **2,748 pass·2 skip·경고 4개(103.45초)**, 지정 범위 Ruff·JS 구문·STDIO/HTTP 21도구·데스크톱 스모크가 통과했다(`r2-capabilities/final-checks/`). 새 venv에 wheel을 실제 설치하고 site-packages의 0.4.0 로딩·JSON/정적 자산/GUI 진입점·데스크톱 스모크·pip check를 확인했다(`r3-final/wheel/`).

사용자 바탕화면·시작 메뉴의 바로가기 3개를 설치하고 COM 재읽기에서 대상·인자·작업 폴더·소유 표시·아이콘을 확인했다. 사용자가 아이콘을 눌러 준비 화면을 확인했으며, 부모도 서명된 native 상태에서 0.4.0·연결됨·앱 전용 백엔드를 확인했다. 확인 후 앱만 서명된 native control로 종료했다. 기존 8765/PID 7636은 유지됐다. 근거: `r3-final/user-shortcuts/`. 최초 검사 하니스가 native `status`를 내부 `state`로 잘못 읽은 오류도 기록했으며 제품 수정은 없었다.

격리된 임시 포트 두 개를 더미 리스너로 점유한 채 앱을 띄워 인증 헤더 전송 0회와 리스너 보존을 확인했다. 부모가 생성한 정확한 호스트 프로세스만 강제 종료한 뒤 2.19초 만에 재실행·정상 종료됐다. 운영 포트 대신 동일 코드 경로의 임시 포트를 썼다(`r3-final/occupied-crash/`). 통합 R2·최종 R3 독립 검토, Windows·Ubuntu CI와 PR 전달이 남아 있다.

## R2 통합 검토·수정

`816db07`에서 읽기 전용 독립 R2는 **request_changes**, P1 없음·P2 5개였다. 이전 코드 278개 파일의 SHA가 검토 전후 같았음을 확인했다. 문서 회귀 13 실패·1 통과, 인용 회귀 13 실패·2 통과와 실제 보존 DOI-5 응답으로 재현했다. 초기 실패·원 테스트·수정 근거는 `r2-capabilities/{document-fixes,citation-fixes}/`에 별도로 보존했다.

1. 범위 없는 캐시 읽기는 마지막 추출 창 대신 처음부터 최대 300단위를 선택한다. 작은 문서의 모든 창이 합쳐진 경우 전체 범위를 반환한다.
2. legacy PDF의 0자 metrics는 이미 검사한 빈 쪽으로 색인한다. 보관 원문을 채우거나 OCR하지 않는다. 새 쪽 병합에서도 빈 쪽을 미추출로 바꾸지 않는다.
3. 인용 내보내기에 선택값과 원 공급자 주장 간 정확한 차이를 보고한다. 같은 DOI와 venue를 명시한 근거가 없는 병합 venue는 값·이유를 보고하고 내보내기에서 생략한다. 저자 표기나 날짜를 교정하지 않는다. 보존 resolve 2개×3형식의 오프라인 재생을 확인했다.
4. 창 없는 PDF/DOCX·로컬/URL 저장도 같은 writer transaction에서 이전 원본·캡처·추출 이력을 보존한다. 캐시만으로 재추출한 옛 원본이 동시 취득된 새 원본을 덮는 것도 거절한다.
5. 단순 창 추가에는 이전 payload 전체를 반복 보관하지 않는다. 실제 기존 내용 변경과 적용이 끝난 해시 연결 검토의 근거는 보존한다. 합성 10쪽/10창에서 payload **152,178→24,440바이트**, 전체 스냅숏 **9→0개**였다. 실제 3,000쪽의 최대 읽기 지연/용량은 측정하지 않았다.

새 문서 회귀 14개와 인접 86개, 인용·인터페이스 98개 검사가 통과했다. 빈 쪽 회귀 두 검사는 수정 후 정상 cache-hit 때문에 merge를 거치지 않게 되어, 원본 사본을 남기고 TTL 0의 새 취득으로 실제 병합을 강제하도록 보완했다. 검사 약화나 원 실패 삭제는 하지 않았다.

첫 수정 전체 검사는 2,793 pass·2 skip·2 fail이었다. 범위 없는 작은 PDF까지 새 창 투영을 강제해 기존 60,000자 응답 및 동시 갱신된 legacy 보관본 경로에 영향을 줬다. 창 색인이 없는 작은 PDF의 기본 경로를 유지하도록 보완했고 관련 115개 검사는 통과했다. 초기 전체 실패는 `r2-capabilities/round2-checks/`에 보존한다. 후속 전체 결과와 구별한다.

`df5ea34`에서 전체 pytest **2,795 pass·2 skip·경고 4개(105.55초)**, Ruff·JS·21도구 전송·데스크톱을 통과했고 검사 동안 소스/검사/스크립트 281개 파일 SHA가 유지됐다(`r2-capabilities/compatible-checks/`). 실제 336쪽 고정 원본 재생도 첫 창 11.97초·둘째 1.67초, 추가 네트워크 0회·이력/FTS 유지로 재통과했다(`live/longdoc-replay-r2-fixed/`). 격리 venv에 수정 wheel을 재설치해 데스크톱·21도구 전송·pip check를 확인했다(`r3-final/wheel-compatible/`).

부모의 인접 검사에서 보존 이력이 작은 PDF의 기본 응답에 통째로 포함되는 경로도 확인했다(합성 이력 1 MB의 응답 1,000,199바이트). 원문은 보관함에 두고 기본 응답에는 개수와 `read_archive(field=...)` 참조만 제공하도록 수정했다. 새 3개 회귀의 최초 실패와 수정 후 관련 **156 pass**, Ruff는 `r2-capabilities/history-response/`에 보존한다. 이 추가 변경은 직전 전체 검사와 구별하며 최신 CI로도 확인한다.

첫 push CI `47601801068`: Ubuntu **2,707 pass·43 skip**, 전체 단계 통과. Windows **2,708 pass·42 skip** 뒤 전송 하니스가 비-venv 실행 파일 위치를 잘못 찾아 실패했다. clone에 없는 원문·플랫폼 검사 skip은 로컬 검증과 구별한다. 하니스의 실행 파일 경로를 `sysconfig` 설치 scheme으로 수정했으며 재CI는 후속 기록으로 확인한다. 관련 원 로그는 `r3-final/ci-run67-*-logs.json`에 있다. 전체 수정 후 검사·R2 재검토·R3·새 CI·PR은 진행 중이다.

`7b95b9f`의 [CI #70](https://github.com/mogim0916/local-research-crawler/actions/runs/47604789853)는 **Windows 2,758 pass·42 skip·경고 4(122.01초)**, **Ubuntu 2,757 pass·43 skip·경고 4(49.35초)** 및 두 OS의 모든 후속 단계가 통과했다. STDIO/HTTP 21도구, 데스크톱 수명주기, wheel 자산·GUI 등록, 새 venv wheel 설치/스모크까지 포함한다. 보존 이력의 기본 응답 분리도 이 코드에 포함된다. 근거: `r3-final/{ci-run70-complete.json,ci-run70-windows-logs.json,ci-run70-ubuntu-logs.json}`. 이전 실패/중간 CI와 구별한다.

같은 코드의 Claude R2 round2는 실제 Opus 5.5·1M context로 23turn을 읽은 뒤 구독 5시간 한도로 중단됐다. CLI `is_error=true`이므로 `result_type=success` 문자열을 승인으로 해석하지 않는다. 최종 검토 보고서는 생성되지 않았다(`r2-capabilities/claude-round2/`). 사용자 최종 지정에 따라 오늘 **2026-12-06 13:50 KST** 재개한다. R2 재검토·R3·PR 전달을 완료로 표시하지 않는다.

## 기록 기반 의도 대조와 후속 근거

사용자가 요청한 별도 기록 담당자는 공개 발화·[작업 기록](../SESSION_RECORD_20261206.md)·[24개 의도](../SESSION_INTENTS_20261206.json)를 소스와 직접 대조했다. `crawl_docs`의 sitemap-index 지원이 없다는 잠정 판단은 함수 후반 구현을 확인해 철회했고, 별도로 **중첩 발견 오류/상한의 진단 전파 누락**을 확인했다. 부모가 합성 성공 1개·실패 3개로 구별해 재현한 후 `sitemap_discovery`와 경고를 전달하도록 수정했다(`d4a2506`). 관련 136개 통과, 최신 로컬 전체 **2,802 pass·2 skip·경고 4(106.37초)**·Ruff·JS·21도구 전송·데스크톱 통과다. 이 검사 범위의 파일 282개 해시가 유지됐다. 근거: `r3-final/{intent-discovery-fix,current-source-checks}/`.

`d4a2506`의 [CI #71](https://github.com/mogim0916/local-research-crawler/actions/runs/47606036670)은 **Windows 2,762 pass·42 skip·경고 4(136.24초)**, **Ubuntu 2,761 pass·43 skip·경고 4(62.21초)**와 각 OS의 전송·데스크톱·wheel·새 venv 설치까지 통과했다(`r3-final/ci-run71-*`).

EPUB 정량 수용 근거도 추가했다. 직접 작성한 정적 XHTML 원 노드의 공백 외 문자를 독립 Markdown/HTML 파서로 대조해 EPUB2·3 각각 3장 **1,404/1,404자(1.0000)**, 숫자·부정어·코드·MathML·ruby 등 별도 정확 대조 42개를 통과했다. ZIP 순서와 다른 spine 순서도 일치했다. 이는 정적 합성 입력의 재현 가능한 방법이며 브라우저 가시성·CSS 레이아웃·실제 서적 전체의 검수나 과학적 타당성 인증이 아니다(`r3-final/epub-visible-text/receipt.json`).

GUI 종료의 최초 미확인은 그대로 보존한다. 후속 사용자 시험의 첫 “화면 변화 없음”도 옛 root 정리 상태와 같은 시각/인스턴스여서 성공으로 세지 않았다. 종료 요청 뒤 큰 안내·작업 중지와 연결 오류 가시성을 보완한 `92b19b7`에서 **부모가 CLI `--open none`으로 새 서버 준비 → 사용자가 실제 설치 아이콘 재클릭으로 새 탭 열기 → GUI 종료·큰 안내 확인 → 부모가 해당 프로세스 종료와 UI/앱 전용 포트 폐쇄 확인**을 수행했다. 마지막 시험을 새 콜드 스타트나 자동 브라우저 검증으로 세지 않는다. 기존 8765/PID 7636은 유지됐다. 관련 Python 검사 36개·JS 구문 통과, GUI 서버 build ID와 해당 asset SHA 일치다(`r3-final/user-shortcuts/{gui-shutdown-confirmed.json,gui-shutdown-source-binding.json}`). 컴퓨터 사용 도구를 재개하거나 우회하지 않았다. 새 asset 포함 최신 CI와 Claude 승인 여부는 후속 기록으로 확인한다.

`92b19b7`의 [CI #72](https://github.com/mogim0916/local-research-crawler/actions/runs/47607671653)는 **Windows 2,762 pass·42 skip·경고 4(119.46초)**, **Ubuntu 2,761 pass·43 skip·경고 4(42.89초)** 및 전체 전송·데스크톱·wheel/새 venv 단계를 통과했다(`r3-final/ci-run72-*`). 이전 원문 155개·암호화 원본 24개의 SHA도 모두 유지됐다(`preservation-final-source.json`). 기록 기반 의도 점검의 승인 대기·PR 전달은 이 CI 성공과 구별한다.

## R2 재개와 보존 추가 수정

사용자 지정 시각 13:50 KST에 실제 재개했다. 같은 Claude 세션의 54turn 읽기 전용 검토는 원래 P2 5개를 닫았지만, 확장자 없는 URL의 PDF→HTML→HTML 갱신에서 이미 보존한 refs/captures가 사라지는 신규 **R2b-P2-1**로 `request_changes`였다. `keep_originals=off`에서는 추출물까지 잃는다. 같은 SHA의 창 없는 재추출이 직전 현재값을 남기지 않는 인접 P3-A도 함께 확인했다(`r2-capabilities/claude-round2-resumed/`).

`4760c23`은 원본 없는 두 행 사이에도 이전 근거를 이어 주고, 같은 원본의 실제 본문 변경·무효화된 해시 연결 검토에는 직전 추출본을 보존한다. 단순 창 추가·동일 본문/메타데이터만 변경·빈 쪽의 생성 제목만 달라지는 경우에는 전체 스냅숏을 늘리지 않는다. 정확한 이전 helper를 격리 pytest 메모리에 넣은 두 재현은 `previous_originals` 누락으로 실패했다. 처음 fixture 인자 오류 2건과 실제 P3-A 실패 3건도 구별해 보존했다. 수정 후 관련 **177 pass**, Ruff 통과다(`r2-capabilities/history-final-fix/`).

첫 전체 검사 **2,802 pass·2 skip·5 fail·경고 4(107.82초)**는 합성 scheduler dispatch 검사에서 실패했다. 실제 디스크 여유가 운영의 10GB 중단선 아래여서 정상적으로 dispatch를 멈춘 결과였다. 원문·근거를 삭제하거나 운영 중단선을 낮추지 않았다. `7a53c35`에서 해당 합성 검사에만 모듈 범위의 여유 공간을 주입했고, 독립 minimum-free 중단 검사는 유지했다(관련 **50 pass**). 후속 전체 **2,807 pass·2 skip·경고 4(107.49초)** 및 Ruff·JS·STDIO/HTTP 21도구·데스크톱 통과, 파일 283개 SHA 유지다(`r3-final/history-final-checks/`). 두 skip은 Windows 파일 symlink 권한이며 실제 정션 검사는 통과했다. [CI #74](https://github.com/mogim0916/local-research-crawler/actions/runs/47611601237)는 `4760c23`의 Windows·Ubuntu 모든 단계 성공이다. 마지막 test-only 변경의 CI #75와 독립 재검토는 별도로 확인한다.

[CI #75](https://github.com/mogim0916/local-research-crawler/actions/runs/47612250758)는 `7a53c35`에서 Windows **2,767 pass·42 skip·경고 4(110.48초)**, Ubuntu **2,766 pass·43 skip·경고 4(62.13초)** 및 각 OS 전송21·데스크톱·wheel·새 venv 모든 단계가 통과했다(`r3-final/ci-run75-*`, `ci-source-7a53c35.json`). 사용자 최신 지시에 따라 최종 검토는 대화 이력을 상속하지 않은 **GPT-6 Astra / Max와 새 Claude Opus 5.5 / xhigh**에게 같은 고정 코드와 Session recorder 기록을 제공한다. 기존 세션을 재개하는 검토와 구별하며 아직 두 새 판정은 없다.

## 새 맥락 두 독립 검토와 수정

동일한 clean `66001f3`·341개 파일 hash·기록 패킷을 대화 이력 없는 GPT-6 Astra/Max와 새 Claude 세션에 제공했다. 초기 판정 전 서로 결론을 전달하지 않았고 기록/public 전사도 동결했다. Claude(97turn·Opus5.5·1M context·Read/Glob/Grep·명령/검사 미실행)는 **approve**, Astra는 **request_changes**, 신규 P2 **ASF-1·2**였다. 두 검토자 모두 이전 보존 수정은 확인했다. 고정 341개 파일 SHA/clean 상태는 검토 뒤에도 같았다. 보고서·모델 호출은 `r3-final/{fresh-review,astra-fresh}/`에 원문 그대로 보존한다.

- ASF-1: 넓은 범위에서 redirect된 캐시를 좁은 범위에서 재사용할 때 최종 주소가 범위 밖이어도 본문을 반환했다. root의 메모리/저장 callback 재적재 합성 재현 2개가 실패했다. 새 네트워크 접근·SSRF라고 해석하지 않는다.
- ASF-2: complete PDF 캐시에서 빈 1쪽을 선택해도 다른 쪽 본문으로 `read`를 판정했다. 같은 partial 캐시 control은 거절했다(1 fail·1 pass). 원문 손상이나 과학적 내용 오류가 아닌 선택 범위와 판정 근거의 불일치다.

`4f5b099`은 캐시 final/canonical 주소를 현재 scopes에 다시 대조하고, PDF 창의 본문 근거를 실제 반환된 창에서 판정한다. 전체 품질·identity·cover·검토 hold 및 complete의 명시적 `full_text=False` 거절은 유지한다. complete/partial/창 병합 후의 빈 창과 본문 창, 유효 캐시의 무네트워크 재사용을 함께 검사했다. 확대 최초 **9 fail·39 pass(6.19초)**, 수정 관련 **175 pass·경고 4(18.13초)**, 원 최소 재현 **4 pass(1.15초)**다(`r3-final/cache-scope-reproduction/`). EPUB의 직접 bs4 의존성도 명시했고 사용 안내에 원본 재사용 TTL(기본24시간/지정 최대720시간)과 `query_docs` HTML/Markdown·PDF 별도 쪽 읽기 범위를 적었다.

수정 코드 전체는 **2,820 pass·2 skip·경고 4(108.56초)**, Ruff·JS·21도구 실제 전송·데스크톱을 통과했고 283개 검사 파일의 SHA가 유지됐다(`r3-final/astra-fixed-checks/`). 기존 개발 문서 receipt에도 `code_head`와 `source_file_sha256`가 존재한다. Claude의 “없음” 관찰은 이 실제 키와 구별한다. 과거 registry hash는 당시 `registry-at-start.json`과 일치하며 이후 공식 확인/발견 주석 변경으로 현재와 다르다. 원 보고서와 receipt는 수정하지 않는다.

새 코드에서 고정 공식 문서 과제를 다시 실제 실행했다. A/B/C 필수 각각 **3/3**, 응답 **19,208–24,233바이트**, A 최장 **9.578초**, B 최장 **10.750초·호출당 최대11 HTTP**, C **0.282–0.297초·네트워크0회**, 총 HTTP27회였다. 원문 offset/hash/출처·원 registry/소스 SHA가 현재 `4f5b099`과 일치했다(`live/devdocs-postreview/{receipt.json,gate-summary.json}`). 정량 noise 대조는 하니스 기준이며 전체 사이트/모든 질의의 품질 인증은 아니다. CI #77과 두 수정본 재검토·최종 의도 대조·PR은 후속 판정으로 확인한다.
