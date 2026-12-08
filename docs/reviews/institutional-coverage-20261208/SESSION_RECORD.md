# 기관·공식 사이트 확장 세션 기록 — 2026-12-08

상태: 초기 기록. 제품 구현·검사·최종 검토는 아직 확인하지 않았다. 이 파일은 요청·계획·실제 수행·관찰·미확인을 구별해 누적한다.

## 요청과 역할

부모가 전달한 사용자 요청은 검색 가능한 범위를 실질적으로 넓히고 원문 크롤링을 보강하는 것이다. MIT·Stanford 등 교육기관, OpenAI·Anthropic·Google·Microsoft·Microsoft Learn·Amazon·Nvidia·Apple·WebKit 등 AI 작업에 필요한 공식 자료·약관, 한국 대학 공식·입시 관련 사이트를 포함한다. 입시정보와 대학 예측 자료로 활용하려는 목적이며 **모델 예측 정확도 인증이나 합격 확률 모델 구현을 요청한 것은 아니다.** 기록자가 사용자 전체 원문을 별도로 조회한 것은 아니며 이 범위의 출처는 부모의 작업 지시다.

Claude Code Opus 5.5 / xhigh / Autocompact 1M를 읽기 전용 계획·통합 검토자로 지정한다. 최종 구현 동결 신호를 받은 뒤 기록자가 직접, 대화 이력을 전달하지 않은 GPT-6 Astra / Max 독립 검토자를 생성하고 사용자 요청·고정 코드·독립 실행 근거를 전달한다. **첫 Astra 검토에 Claude의 결론·지적을 전달하지 않는다.** 세 번째 Antigravity Gemini Neon / Extra High 검토는 부모가 실제 호출 경로를 확인 중이며 호출·완료·판정을 확인하기 전에는 성공이나 대체 모델 결과로 기록하지 않는다.

기록자는 제품 코드와 `CURRENT_STATE`를 수정하지 않는다. 수정 허용 파일은 이 폴더의 `SESSION_RECORD.md`, `REQUEST_COVERAGE.md`, `REVIEW_HANDOFF.md` 세 개다. `.env`, `.tools`, `data`, inbox, 운영 DB는 열지 않는다. 이후 기록 마감에는 요청 대비 자체 audit, 고정 리뷰 패킷 발행, 기록자 직접 Astra 작업자 전달을 포함한다.

## 기준과 직접 확인

- 작업 경로: `C:\Users\machu\로컬 크롤러 개발`.
- 초기 HEAD: `e4d437e75ed0f53d7af0b2a5cb59bf977ffc1ad1`.
- 브랜치: `feature/institutional-site-coverage-20261208`.
- 2026-12-08 10:56 KST 재조회에서 `git status --short` 출력은 비어 있었다.
- `AGENTS.md`, `docs/CURRENT_STATE.md`, 관련 `docs/MAINTENANCE.md`를 읽었다. 이전 제품의 CI·검토·실제 운영 연결은 이번 변경의 검증이 아니다.
- PowerShell 7.6.9를 확인했다. `python --version` 출력으로는 신뢰할 수 있는 버전 문자열이 확인되지 않아 Python 환경은 미확인으로 남긴다.

## 사건 기록

| ID | 사건 | 구분 | 근거·한계 |
| --- | --- | --- | --- |
| E01 | 부모가 사용자 범위·역할·보존·삼자 첫 검토 독립성 전달 | 요청 수신 | 부모의 작업 지시. 실제 구현·모델 호출의 근거가 아님. |
| E02 | 지침·현재 상태·Git 기준·환경 조회 | 직접 확인 | HEAD e4d437e·대상 브랜치·빈 status·PowerShell 7.6.9. Python 버전은 미확인. |
| E03 | 기록 파일 세 개 초기 작성 | 수행 | 현재 기록. 구현 동결 전까지 Astra 생성 대기. |
| E04 | Claude 계획 호출 설정 확인 | 직접 확인·완료 미확인 | `tmp/institutional-coverage-20261208/claude-plan/{planning-invocation.json,planning-request.md,launch-settings.json}`. 01:58:28Z 시작, `claude-opus-5-5`·xhigh·Autocompact1M·Read/Glob/Grep·safe/restricted·strict empty MCP·dontAsk. compact 환경은 자식에만 적용·global 설정 변경 없음. 호출 완료·실제 모델 응답·계획 결론은 아직 확인하지 않음. |
| E05 | 전달 프롬프트로 구체적 보존 조건 재확인 | 문서 직접 확인 | 한국어·표·학년도·전형·공지 수정·첨부 provenance 보존, robots/인증/CAPTCHA/403·주소/다운로드 제한 유지. 예시는 폐쇄 allowlist가 아니며 대량 수집·입시 개인 조언은 제외. HWPX/다운로드 endpoint의 실제 격차는 조사 대상, 구현 채택 여부 미확정. 개발22/운영21 도구와 기존 한국어 학술 순위 미해결을 구별. |
| E06 | 기존 동작의 합성 진단 | 보고서 직접 확인 | `tmp/institutional-coverage-20261208/diagnosis/report.md`: form 본문 소실, extensionless 첨부 누락, 문서 판별·bounded deep discovery·PDF query·학년도/전형 query·crawl 첨부 scope의 구체적 격차. `.venv/Scripts/python.exe`로 합성 실행·운영/네트워크 접근 없음. PATH python은 Store alias였다는 진단이며 정확한 Python 버전은 여전히 미확인. |
| E07 | 수정 전 공개 URL 표본 수집 | 결과 JSON 직접 확인 | `baseline/results.json` 14행: 11행 `extracted`, 3행 failed(Learn/WebKit 404, Adiga robots 거절). 11행 중 연세대 chars0·고려대109자로 원문 성공이라 세지 않음. MIT1117·Stanford6424·OpenAI21756·Anthropic16224·Google34679·Microsoft21513·Amazon321078·Apple19921·서울대2771자. 기존 원문 확보와 새 검색/크롤링 개선을 구별하며 대량 문자수는 품질 인증이 아님. raw/page 증거가 같은 폴더에 보존됨. |
| E08 | HTML 게시판·첨부 후보 보조 구현 | diff 직접 확인·검사는 작업자 보고 | `extraction.py` form unwrap·generic controls 제거·label 유지, HTTP 첨부의 명시 filename/label/download hint와 미검증 provenance 추가. HWP unsupported·JS/pseudoURL 제외·기존 typed resource 계약 유지. 새 `tests/test_institutional_html.py`를 직접 읽음. 작업자는 관련3파일140 pass·경고1·Ruff 통과·운영/네트워크0 보고, 실행 로그는 아직 미수신. 부모 통합·최종 동결 전임. |
| E09 | 지정 세 번째 검토용 CLI 파일 준비 | manifest 직접 확인·호출 미확인 | `gemini-connection/cli/manifest.json`의 Antigravity CLI1.5.25 download metadata 확인. 바이너리 준비가 Gemini Neon/Extra High 선택·인증·실제 코드 리뷰 실행·완료를 증명하지 않음. |
| E10 | HTML 작업자 검증·기존 원문 재추출 보존 확인 | 작업자 보고 | 140 pass/Ruff는 도구 응답만 있고 파일 로그 없음, 기록 때문에 반복하지 않음. 보존 baseline 재추출 MIT1117자/Stanford6424자 및 resource13/17·서울대2771자 동일 보고. 연세0→0은 빈 body+meta-refresh 이동 raw라 본문 없음이라고 설명. 작업자 소유2파일 동결은 전체 제품 동결과 구별하며 Astra는 아직 생성하지 않음. |
| E11 | 공식 자료원 제한 탐색 완료 | 보고서 직접 확인 | `recon/report.md`:15자료원/30metadata URL·검색16회·페이지응답21개(호출 수는 보고서 기준). Firecrawl 탐색·읽기와 제품 SafeFetcher 구별. Learn/WebKit의 유효 경로·서울대 학년도/개정판·연세 실제 landing/수시 guide·고려대 PDF 후보·KAIST API형 첨부·어디가 차단을 구별. NVIDIA 자동추출 관련 제한은 metadata_only/terms_review_required 권고이며 법적 결론·허가 인증 아님. |
| E12 | 기관 profile·추가 제품 작업 진행 | 파일 존재 직접 확인·통합 미완 | `profiles.json`, 제품 diff에 devdocs/service/registry·새 document_types/hwpx/site_navigation 존재. 보존 profile은 pending 검증·명시 scope/seed/policy basis를 가지며 실제 크롤링 성공과 다름. HWPX/첨부/검색의 최종 채택·검사는 아직 확인하지 않음. |
| E13 | 제한형 HWPX reader 구현 | 코드·검사명 직접 확인·실행은 작업자 보고 | 소유 `hwpx.py`/`test_hwpx.py` 동결. manifest/spine 순서·문단·HTML표/병합/중첩, ZIP/XML/출력 예산·XXE/암호화/중첩패키지 거절, 항상 quality limited·full_text:false. 수식/그림/각주/머리말 생략 진단·실행/OCR/페이지 렌더 없음. 작업자49 pass(0.31초)·Ruff/diff check·운영접근0 보고. 공식 Hancom 고정commit 근거는 코드에 기재됐으나 기록자가 새로 웹 조회하지 않음. 실제 대학 HWPX 대조는 미검증. |
| E14 | 공식 기술·약관·입학 검색 경로 추가 | diff/검사명 직접 확인·실행은 작업자 보고 | `discovery.py` technology/policy/admissions presets와 scope_note, server MCP/REST/CLI enum·설명, desktop select 연결. 비포괄 출발점·명시 domains 우선·metadata/약관허가/입시요건 검증 구분을 확인. 작업자 관련2파일69 pass·경고4·Ruff·외부/운영0 보고. 도구22 유지, root 통합 smoke는 아직 대기. |
| E15 | Claude 계획 완료 | invocation 직접 확인 | 02:11:20Z 완료·actual `claude-opus-5-5`·xhigh/1M·CLI2.1.337·65턴·exit0·success·is_error:false·Glob/Grep/Read. `plan.md`는 계획이며 코드 승인 아님. 첫 Astra에는 계획 결론/지적을 전달하지 않음. |
| E16 | 계획과 구현 선택 차이 | 부모 설명·제품 일부 직접 확인 | 계획의 검색 category 유지 권고와 달리 root가 opt-in technology/policy/admissions를 사용성 근거로 채택, 기존 all 기본값 유지. 서울대 고정 학년도 seed는 checked20261208/pending으로 최신 인증하지 않음. 학술 ranking은 변경하지 않을 예정. 이 차이는 계획 무조건 이행을 구현 완료 기준으로 삼지 않는다는 설명이며 최종 요청 대조가 필요함. |
| E17 | Gemini 지정 모델 preflight 실제 성공 | stdout/stderr 직접 확인 | `gemini-connection/preflight.stdout.jsonl`: init actual `gemini-4-neon-xhigh`, READY·SUCCESS·6.252053초·1턴·도구호출0. 코드 읽기/리뷰/승인 아님. 부모는 CLI hash/signValid·계정 models 존재·session 설정만 사용을 보고. stderr에 plan mode 무효 경고가 있어 기록자가 실제 tool명과 deny alias의 적용 확인을 부모에게 요청함; 변경/유출 사건을 관찰한 것은 아님. |
| E18 | 디스크 불확실성 정정 | 부모 실측 보고 | 현재 free112GB로 이전 문서의1GB미만 상태와 시점을 분리. 기록자가 디스크 실측을 직접 실행하지 않았으며 정리 수행을 의미하지 않음. |
| E19 | HTML 후속 보강과 보존 검증 | 로그/receipt·소유2파일SHA 재계산 직접 확인 | `html-validation/{pytest-final.log,ruff-final.log,source-and-baseline.json}`:236 pass·경고1·11.89초/Ruff통과. 소유SHA extraction `a2ac0e1f…b642b`, test `7041117d…91f1f` 직접일치 확인. form 본문판정·비본문form제거 진단, bounded unresolved JS 후보(실행/URL추측 없음), 짧은 executable 오류페이지 거절·코드문자열 오탐방지·기존CP949 똠보존 회귀. 보존11raw재생 markdown/자원수동일은 receipt확인·네트워크0, 연세0/고려109는 여전히 본문성공아님. 앞선140pass 도구보고와 합산하지 않음. |
| E20 | 문서 형식·응답 헤더 안전 분류 | receipt·소유4파일SHA 재계산 직접 확인 | `document-format-validation/receipt.json`:Windows .venv Python3.12.16·관련201 pass·기존PySocks경고1·4.45초/Ruff통과, 합성 bytes/MockTransport·실외부/운영0. 기록자 재계산4SHA일치. RFC5987/UTF8/CP949 Content-Disposition filename과raw헤더 보존·bytes우선 분류·bounded ZIP sniff·HWP/OLE/기타binary 거절. filename/MIME는 힌트이며 원문정체성/정확도 인증아님. 초기 import collection실패도 receipt보존. service/devdocs 통합·실대학첨부는 별도임. |
| E21 | 실제 HWPX 진단·OPF 호환 수정·제한 대조 | receipt/README·소유2SHA 재계산 직접 확인 | `native-run-01/hwpx-real-diagnosis/final-product-receipt.json`:canonical OPF trailing slash와명시 slashless변형·mixed거절로수정, no monkeypatch 실제제품52 pass(0.25초)/Ruff exit0. hwpx SHA `48c8e47b…e8c42`/test `72707c89…d7798` 일치. 목포해양대 11,716자·13표·137셀·limited/full_text:false, 미리선택3문단/동일index5셀의 원XML문자열 대조 성공. 셀수일치는배치인증아님. 내장제목2024/본문표지2027을교정·동일시하지않음. 아주대 AES256-CBC14선언 암호화원본 거절 유지·Preview대체/복호화없음. 첫진단 namespace실패/메모리probe·공백/HTML경계비교수정도보존. 추가외부/운영0은이재생범위이며 원다운로드는별도임. |
| E22 | 첫 제품 native 제한 표본 결과 | receipt 직접 확인·최종제품검증 아님 | `native-run-01/receipt.json`:29사례·02:22:33Z·실행전후11소스SHA동일, logical SafeFetcher호출89/cache29/24,683,343B(robots/redirect 내부hop 제외). metadata_only NVIDIA/Adiga는호출0. 실패는아주암호화·목포해양대수정전namespace·Google개발·Apple문서; Learn/WebKit/연세유효경로·SNU PDF 등은추출됨. 서울대/고려대/KAIST site질의는추출있어도 relevant_sections0, 완전성/질의성공인증아님. 비블라인드·사전등록아님·과학/의미대조미실시·운영보관함접근false. E21 후속수정으로옛11SHA를현재제품검증에전용하지않음. |
| E23 | 독립 보존 원문 대조 QA | 보고서 직접 확인 | `source-comparison/report.md`/checks.json:제품재추출을정답으로쓰지않고HTML11표본31구절·제목·SNUbaseline동일행5셀/병합속성 대조, SNU PDF는Poppler물리1/5쪽시각확인·5일정행/3부정제한문구 확인. source report의content_extracted23은menu/null/0건을포함해의미성공23아님. Yonsei326자공통팝업·KAIST소개/정책도모집요강아님. 고른구절밖완전성/전체표/수식/과학미인증. WebKit정책원문은이run에없음·OpenAI선택문서는광고약관. 새외부/운영0, 원문근거로후속탐색보완을제안했으며최종성공으로소급하지않음. |
| E24 | 중간 전송·desktop·wheel QA | receipt 직접 확인·최종동결연결 대기 | `qa/transports-receipt.json`:02:42:48Z WindowsPython3.12.16·STDIO/루프백HTTP22도구통과·합성/외부요청0. `qa/desktop/receipt.json` UI보호/archive/single-instance/경계/종료/로그통과. `qa/wheel-receipt.json` wheel SHA67e3ac29…dfd4a·새6모듈/registry/UI포함·등록23·docc wheel직접import·환경미로드/외부0. 정확최종HEAD/manifest연결은아직미확인, 운영설치/원격호출아님. |
| E25 | 후속 취득·현재제품 오프라인 재생 | 최종04receipt 직접 집계·취득합계는부모/문서 보고 | `replay-run-04/receipt.json`:11:39:52KST·source전후동일·보존응답122재사용·new_native0·운영접근false,29과제중일치구간24·offset/hash불일치0·metadata_only2 직접집계. 2암호화거절(AjouHWPX/KU PDF)·KAIST질의구간0과구별. 문서/부모는native01+추가02/03=116 logical·40,691,999B(기준선14+Google1+Apple2별도)를보고. 재생은최신웹검증·의미정답24/29가아님. |
| E26 | 통합 범위·잔여제한 문서화 | benchmark문서 직접 확인·최종동결전 | `docs/benchmarks/institutional-coverage-20261208.md`:23프로필(기관/색인수와다름),bounded탐색/seed예약·즉시HTML이동·PDFjs literal·Google공식Markdown·Apple DocC·문서질의/원본보존·NFC한글infix/명시별칭. 학년도/전형/개정은관찰값·최신적용판미인증,광고약관등선택주의·NVIDIA/Adiga metadata-only·KU암호화·KAIST JS/POST미해결·구형HWP/OCR등명시. 제품수정정지는부모보고이며exact freeze신호/전체QA결과는대기. |
| E27 | 첫 전체검사 실패·호환 수정·재검사 착수 | 부모 보고·최종판정 대기 | 첫전체4186 pass/7skip/3fail은주입fetcher optional headers 호환문제. `_fetch_result` optionalfield정규화후관련132 pass·filename/finalURL히트보강31 pass 보고. `qa/pytest-full-02.log`와`replay-final-01` 진행중,옛전체를통과로바꾸지않음. PR초안/CI후보체크포인트를위해기록자3파일저장후hold요청수신. Astra생성금지는유지하며전체QApass뒤최종동결신호대기. |

## 운영 경계와 남은 확인

기록자는 운영 설정·서버·설치판·보관함을 읽거나 변경하지 않았다. 제품 코드 작성, 합성 검사, 공개 웹 원문 확보, 운영 반영, 실제 원격 호출을 각각 구별한다. 사이트 이름을 등록하거나 HTTP 응답을 받았다는 이유만으로 검색 품질·원문 품질·입시 판단의 정확성을 인증하지 않는다.

구현 목록·자료원별 실제 검색/원문 결과·검사·고정 source hash·모델 실제 호출·잔여 제한은 부모의 사건과 보존 근거를 받은 뒤 직접 재조회해 추가한다. 최종 자체 audit과 독립 리뷰 패킷은 아직 미발행이다.
