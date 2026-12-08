# 기관·공식 사이트 확장 세션 기록 — 2026-12-08

상태: **R2 삼자 request_changes·CI134 Windows1fail 뒤 R3 수정·소스 동결, 전체QA/새패킷 대기.** R3 docs188pass/HWPX84pass·소유SHA는확인했으나새전체/정확CI/후속검토완료는아니다. R1/R2고정소스·판정·실패·반례·원snapshot은보존한다. 전체사이트·현재입시적용성은인증하지않았다.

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
| E28 | 최종 구현 R1 동결·hold 해제 | 부모 신호·HEAD/clean/manifest 직접 확인 | 정확98c6c6fc…7a858·basee4d437e·PR11draft는부모보고. `review-packet-r1/manifest.json` SHA681ea9ce…21d67을직접확인. 별도snapshot `C:/Users/machu/crawler-review-20261208/r1`은src/tests/diff/QA용. 제품은세첫판정까지수정금지,기록자3md만갱신허용. |
| E29 | 고정 제품 source/QA 직접 대조 | 직접 SHA 재계산·로그/receipt 확인 | manifest320파일의snapshot와실제작업트리SHA모두일치·불일치0. LF정규화차이표시는직접집계18파일(부모초기10설명정정전달),내용불일치아님. 최종전체4191pass/7skip/경고6/342.62초. final재생29/24·offset/hash불일치0·122재사용·새native0·source전후동일. 최종wheelSHA8cecacce…936ca·106src동일receipt확인,옛67e3wheel은호환fix전별도. 전송22/desktop22receipt·Node25로그확인;Ruff통과는부모보고. CI132진행중으로완료라세지않음. |
| E30 | 기록자가 fresh Astra/Max 직접 생성·독립 패킷 전달 | 실제 spawn 도구 수행 | `collaboration.spawn_agent(task_name=astra_independent_r1,fork_turns=none,model=gpt-6-astra,reasoning_effort=max)` 성공·작업자 `/root/institutional_recorder/astra_independent_r1`. 요청목록·구현목록·고정src/변경tests/diff/MANIFEST/QA·보호/미완을전달. Claude계획/결론·Gemini결론·원기록열람금지,현재snapshot만보도록명시. 독립합성재현은tmp별도허용·제품/운영/비밀값쓰기금지. 생성과전달완료이며코드리뷰완료/승인아님. |
| E31 | 기록자 R1 자체 요청 audit·리뷰 인계 발행 | 수행 | 요청12항목에서실제구현/고정QA/원문제한·차단/운영미반영·세검토진행을대조. 원문경로/구절대조와전체품질을구별하며KAIST·암호화·metadata-only제한유지. 새확정기록-제품불일치0,독립코드판정은별도대기. `REQUEST_COVERAGE.md`·`REVIEW_HANDOFF.md`에fixed패킷/시작문구/남은판정기록. |
| E32 | 정규화 계수의 범위 명확화 | 부모 설명+manifest집계 | 18은snapshot전체정규화차이이고부모10은src/runtime만대조한수였다. 두계수를같은범위수정/내용차이로해석하지않음. 전체320bytes일치는유지. |
| E33 | 지정 Claude·Gemini 첫 코드리뷰 시작 | invocation/settings/초기모델·canary 직접 확인 | `claude-review-r1/planning-invocation.json`:같은b42d계획sessionresume·Opus5.5/xhigh/1M·ReadGlobGrep·strictMCP·snapshotadd-dir·45turn상한,완료미확인. `gemini-review-r1/{invocation.json,settings.json,stdout.jsonl}`:actual init gemini-4-neon-xhigh·xhigh·고정snapshot·other결론false·global변경false,완료미확인. 이전canary로그의read_file/write_file/run_command는각명시deny실패를직접확인해E17설정효력우려를좁혀해소. provider내부session/log까지무디스크격리라주장하지않음. 세첫판정공유0은부모보고이며Astra에도추가결론미전달. |

| E34 | 정확 R1 CI132 양OS 전단계 성공 | jobs/실행로그 직접 확인 | `qa/ci132-jobs.json` run47974316596:Ubuntu/Windows각17단계completed/success·실패0. 각실로그의checkout98c6c6f·Lint통과·Ubuntu4076pass/122skip/경고6/105.71초,Windows4155pass/43skip/경고6/382.95초·Node25를직접확인. 전송22/desktop/wheel+cleanvenv전단계성공도jobs와부모확인. 최초패킷CI진행중문구는당시상태로보존하며snapshot수정없음·Astra추가결론전달없음. skip은원문부재/플랫폼제한이며전코퍼스품질통과아님. |

| E35 | 중립 실제 작업기록 추가 발행·Astra 직접 전달 | 부모 추가파일허용·작성/메시지 실제 수행 | 초기inline에요청/구현/실패수정/QA를담았으나초기재현→정찰경과보강을위해 `astra-independent-r1/NEUTRAL_HANDOFF.md` 작성·SHA a2d7d917…948ae6·자식에직접경로전달. 요청12목록·합성재현/native정찰/실패수정/고정QA·실제CI·미완범위만포함,타모델계획내용/첫판정/지적0. 원SESSION열람금지는유지·snapshot/제품변경0. |

| E36 | 중간 QA 실패·재실행 의미 보완 | 추가notes 직접 확인·제품불변은부모보고 | `qa/interim-check-notes.md`:수동archivebundle초기2fail은긴Windows임시경로rglob비교3sidecar누락(정확원인미확정)와새fixture fetched_at누락. fixture수정/짧은새임시경로54pass/1skip을분리,원본수리/보호우회없음. 최초wheel no-build-isolation hatchling없음→표준격리빌드성공·기존venv변경없음,최초transports잘못된arg는argparse거절→정확output인자로22도구성공. 최종제품QA와초기실패를소급혼합하지않음. |

| E37 | 첫 검토 산출물 한 곳 도착 | 부모보고·판정내용 타검토자미전달 | `claude-review-r1/review.md` 경로보존. 기록자는현재본문을읽지않고Astra/Gemini에전달하지않음. 세첫판정완료전제품98동결·Astra원SESSION열람금지유지. 실제모델완료메타/구체판정대조는독립성보존뒤추가확인. |

| E38 | Astra 독립 첫 코드검토 완료 | 자식최종응답·report/receipt 직접 확인·evidence4SHA재계산일치 | `astra-independent-r1/{INDEPENDENT_REVIEW.txt,review.json,probe_results.json,review_receipt.json}`:request_changes/P2 4개(구간추가후content_sha256stale·긴한글문단infix누락·기존2001entryEPUB회귀·custom-rootHWPX URLroute거절). 직접합성반례4·초기관련294pass/1skip/2fail·Windows임시이름경로를분리한동일2사례2pass(1.21초),유일사례296pass/1skip로구별. 초기실패/여러path재시도보존. source315SHA불일치0·외부시도0·제품수정0·전체/native/전송독립재실행아님. 실제spawn설정gpt-6-astra/max/forknone·자식런타임별도조회불가명시. 다른검토자출력미열람. 부모에보고했으며Gemini/Claude에직접내용전달0. |

| E39 | 삼자 독립 첫판정 완료·통합 허용 | 부모신호·두추가report/invocation 직접 확인 | ClaudeR1actualOpus5.5/xhigh/1M·ReadGlobGrep·62턴·exit0/success·P2 3건request_changes(직접검사0). GeminiR1actualgemini-4-neon-xhigh/xhigh·read_fileonly·SUCCESS/exit0·856.3803702초·P1 1/P2 5건request_changes(정적검토·직접검사0). AstraP2 4건과모두완료뒤원문공유/통합허용,그전서로첫판정전달0. 부모R1동결해제·수정착수,원R1snapshot/판정보존·R2신호전Astra재호출금지. |
| E40 | 중복 통합 이슈 대장 | 세report 대조 수행 | `REQUEST_COVERAGE.md`에13개원판정의복합/중복을11개추적그룹으로정리. 원검토등급과독립합성재현/정적가설/부모검증을구별. GeminiP1의CPython무제한전개주장은정적추정이며작은안전실재현전확정취약점으로세지않음. 코드승인/전체목표는별도유지·수정완료아직미확인. |

| E41 | R2 검색범위 수정 | diff/소유4SHA 직접 확인·검사는작업자보고 | admissions특정4교→ac.kr/adiga/kcue,미등록부산대·상업검색명시override회귀·UI공식/입학정보,techclaude.com/ai.google.dev추가·google.com통합·총10힌트. scope_note에engine site:힌트와명시domains의로컬필터구별. 작업자85pass/경고4/5.48초·Ruff/diffcheck·외부/운영0보고,4SHA직접일치. I04수정후통합검사/재검토대기·전체R2동결아님. |

| E42 | R2 문서router 3개 수정·기존반례재사용 | receipt/소유3SHA 재계산 직접 확인 | `r2-document-routing-validation/receipt.json`:EPUB할당10000/centraldir2MiB·marker후순위/압축호환·HWPXcustomcontainer·PDF선행공백/BOM1KiB. 기존158cafe5…4f1bfEPUB원입력재사용성공·공개scrape/query형식6회귀·관련98pass/경고1/5.76초·Ruff/diffcheck. 소유3SHA일치;의존SHA/명령도보존. 작업자초기신규20개14fail/6pass보존보고,최종과구별. I03/I07/I09수정후통합/재검토대기·외부/운영0. |

| E43 | R2 공통 안전 HTML 트리/이동 수정 | receipt/로그·소유3SHA 직접 재계산(2불일치) | `navigation-validation/receipt.json`/pytest-final/ruff-final:43pass/경고1·공통decoder재사용→명시UTF8 HTMLParser(no_network/recover/huge_treefalse)·binary선거절·empty/comment/ParserError→None/[]·UTF32/16/CP949/UTF8/한글URL/XHTML회귀. 재계산site_navigation일치,html_tree receipt e6db9d85→현재b9a6a2e1/test receipt282665c7→현재c3534fb9는불일치라부모/작업자에확인요청·동시후속수정가능성미확정. 초기도중37pass4fail은devdocs동시전환중import/호출불일치로보존했다는작업자설명,최종과분리. network/operating0·URL조립/JS실행/경계완화없음. 43pass를현재최종제품검증으로전용하지않고전체통합/재검토대기. |

| E44 | E43 SHA 차이 원인·최신재검증 연결 | 최신receipt/3SHA 재계산 직접 확인 | 작업자는부모추가요청remove_comments=True일치작업중이어서차이가생겼다고설명. `navigation-validation/receipt-r2.json`에현재b9a6a2e1/c3534fb9·site_navigation포함3SHA일치·safe24pass(1.20초)/combined43pass(2.10초)·Ruff새-r2로그연결을직접확인. 이전receipt/실패/불일치관찰은보존하고새코드검사로분리. I08소유최신검증연결은해소,전체통합/독립R2판정대기. |

| E45 | R2 HWPX 압축 방어 안전재현·강화 | receipt/README/primaryspy·소유3SHA 재계산 직접 확인 | 실제경로 `tmp/r1-fix-prep/hwpx-safety/`(기관폴더밖동명tmp). 64KiB합성만사용:CPython3.12.16 oldread65536inflate→선언100clip/CRC통과,단순bounded도4096inflateclip. 따라서초기G추정중실제전개/선언차이는작은반례로확인했고GiBOOM실행은하지않음. 수정은EOCD/ZIP64/실제central레코드2000/2MiB선검사·memberdecoder clamp/counter·40MiB누적·양수bounded읽기·CRC/size/eof/ratio거절·stored/DEFLATE한정·globalfactory미변경. `r2-final-receipt.json` 전용79pass0.40초/Ruff·고정반례출력101후거절/호출자반환0·3SHA일치. native재생MMU제한추출/3문단5셀·Ajou암호화거절/rawSHA유지. literal따옴표보존+<>&escape변경·이전76검사receipt도보존·외부/운영0. I01수정후독립R2판정대기. |

| E46 | R2 부모통합·새 전체검사/후보 준비 | 부모보고·재생receipt 직접집계 | 전worker동결/부모통합완료·공통html_tree추출141관련pass·README/benchmark수정·혼합구버전bundle제한/NOTICE중복수정은부모보고. `replay-r2-final-01/receipt.json`:12:35:29KST·source전후동일·보존110재사용·새native0·29과제24질의구간/offsethash오류0직접집계. `qa/r2/pytest-full.log`진행중·현재전체통과아님. |
| E47 | 비등록 한국대학 실제 검색·PDF취득 | 두receipt 직접 확인 | `r2-live-discovery/pusan-metadata.json`:검색1회·본문요청0·부산대공식PDF/입학처포함metadata5건(5건은부모보고·대표행직접확인),source6d7aee2f. 별도`pusan-source/receipt.json`:PDF1logical취득·92쪽103197자·원본bytes확인·정밀원문대조not_yet_assessed. 원래29과제재생/정찰계수와합산하지않음. |
| E48 | R2 후보체크포인트용 기록 HOLD | 부모요청·수행 | 소유3md를E47까지저장후잠시수정중지. R2전체pass/manifest/새동결신호전Astra재호출금지. R1snapshot/원판정/실패근거유지. |

| E49 | R2 고정·HOLD 해제·새제품 직접 감사 | HEAD/clean/manifest/326+100SHA 재계산·로그 직접 확인 | 정확59f1df8562726826e4278cc80e163dfe8f64e4e3·snapshotr2·manifestSHA ea80c3d1…c685c. source/doc/test326 snapshot/작업트리와QA100SHA불일치0·정규화18. 전체4314pass/7skip/경고6/351.29초·Ruff/Node25·전송22/desktop22receipt·관련docs168/1warn8.42초/windows81/1warn13.24초확인. 107runtime최종wheelSHA6e73f395…e9b6c3. 좁은archive writerlock내문서metadata SHA수정은부모승인범위·학술검색메서드미변경. CI134진행중·R1CI132로대용안함. |
| E50 | R2 중립 인계·동일 Astra/Max 직접 후속 | 파일작성/hash·followup 도구 실제 수행 | 부모새neutral파일명시허용후 `astra-independent-r2/NEUTRAL_HANDOFF.md` SHA ce9e2f2a…fe3f69 작성. 요청12/실제경과/13복합판정→11그룹/안전HWPX확정/새manifest·QA·미완을전달,다른R2판정0. 기록자가기존gpt-6-astra/max/forknone자식 `/root/institutional_recorder/astra_independent_r1`에direct followup_task. 새r2snapshot만·제품/운영쓰기/외부금지·새짧은tmp합성재현허용. 원반례4폐쇄와새regression/코드승인vs목표제한구별요청. 호출완료가판정완료아님. |
| E51 | 나머지 R2 통합 수정과 검증 연결 | 부모수정보고·diff/검사명/로그 대조 | I02/I05/I06/I10/I11등전11그룹수정은부모보고. `test_devdocs_r2_regressions.py`의status/긴복합어NFC·숫자·alias·HTMLtable/timeout/sourcebody·scope/anchor회귀와 `test_devdocs_document_windows.py`의301단위PDF/EPUB양순서/갱신/재시작/cache/redirect회귀명·관련168/81로그를직접확인. 제품fix동작독립전수재현은Astra등R2판정대기이며로그통과만으로닫지않음. |

| E52 | 정확R2 CI134 실패/성공 분리·Astra 사실전달 | jobs/실로그 직접 확인·메시지 수행 | `qa/r2/ci134-{jobs,windows-logs,ubuntu-logs}.json`의structuredContent확인. Ubuntu4199pass/122skip/경고6/151.37초전단계success. WindowsPython3.12.10의ZIP64extensible단1fail/4277pass/43skip/경고6/354.79초·Badcentraloffset→hwpx_invalid_package,Run testsfailure뒤후속단계skip. 로컬3.12.16통과를CI통과로대체하지않음. 부모는읽기전용호환진단중·제품R2고정. 기록자가Astra에실제CI사실/3파일경로만추가전달했고다른R2판정은전달0. |

| E53 | 두 R2 외부검토 중단·동일설정 재개 | observation/launcher수정/invocation 직접 확인 | `claude-review-r2`/`gemini-review-r2`의interruption-observation:04:02:38Z wrapper/CLI부재·stdout최종03:49·result/최종보고서없음·실exit불명. 완료/승인으로세지않고원stdout보존. Gemini첫준비는CP949로UTF8설정읽기실패→실제native요청전UTF8재작성,제품/global변경0(`launcher-correction.txt`). 04:03:21Z `*-review-r2-resume1`로동일Opus5.5/xhigh1M/읽기전용·동일GeminiNeonxhigh/읽기전용 재개invocation확인. 실제CI134실패만전달·AstraR2지적미전달/제품59고정은부모보고. |

| E54 | Astra R2 최종판정·기존4폐쇄/새2반례 | 최종응답/JSON/receipt·보고서SHA 직접 확인 | `astra-independent-r2` reportSHA4c3a7e48…21a6e·request_changes/P2 2개:devdocs241 inline-code<table>를EOF표로오인(6620자관련절0/escaped대조1),devdocs94 응답budget으로HWPX5본문반환하면서pages0/full_text·limited품질·미검증경고전부소실(statusok/48561B). 기존4반례모두closed·HWPX안전출력101후거절/반환0·관련8파일276pass/경고3·source321/QA100SHA오류0·실행전후불변·외부0·제품0·다른R2미열람. Windows3.12.10ZIP64호환open은별도CI근거로기재. 부모에최종전달했고진행중두R2검토자에지적내용전달0. |

| E55 | R3수정착수 기준·R2snapshot 독립성 보존 | 부모상태/판단 보고 | 부모가Astra새2P2/정확CI호환을R3수정대상으로채택. 실제외부resume1프로세스CIM관찰은부모보고·원중단시도완료로세지않음. 처음두R2판정전제품수정중지를자체관문으로뒀으나별도r2snapshot불변을근거로R3worktree수정을지금허용:리뷰는계속59snapshot,다른R2판정미제공·후속R3고정/QA별도. R3패킷에누락합성EPUBgenerator를추가할예정이며R2검토하니스누락을제품버그로세지않음. HWPX구zipfile격리모듈진단은host3.12.16에서공식3.12.10module만사용한것(전체구런타임시험아님);실제품수정/정확CI는후속근거대기. |

| E56 | Claude R2 resume 완료·새복합질의지적 | report/invocation 직접 확인 | `claude-review-r2-resume1` 실제Opus5.5/xhigh/1M·같은계획session·ReadGlobGrep·3턴·exit0/success·P2 3개request_changes. ZIP64CI/inline표는기존R2와중복,모집요강+지역균형복합질의의별칭gate/발췌집중은새정적지적I15. 원C R1P2 3건모두closed·다른정적수정확인/잔여P3는report보존·직접실행0. 페이지품질dict절제의C비차단폐쇄와A의필수품질소실실반례는범위가달라I13을닫지않음. GeminiR2완료전구체내용전달0. |

| E57 | Gemini R2 resume 완료·삼자R2통합 허용 | report/invocation 직접 확인 | 실제gemini-4-neon-xhigh/xhigh·read_fileonly·같은a960session·3턴·SUCCESS/exit0·P2 2건request_changes(P1 0). ZIP64CI와새metadata_projection이MMU/Yonsei관찰dict/list내용/타입을소실하는I16지적;원G R1 6건제품수정closed·직접실행0/QA정적대조. 시작04:03:21.143892→종료04:07:57.232709실벽시계276.088817초. provider duration3933.3002256은이번attempt벽시계가아니며대화누적처럼보이나필드정확의미미확정,65분R2호출로세지않음. 세R2완료뒤내용통합허용·원중단/재개/판정모두보존. |

| E58 | R3 ZIP64 호환 수정·정밀 경계 확인 | README/receipt·소유3SHA 재계산 직접 확인 | `qa/r3/hwpx-zip64-compat/`:host3.12.16에서공식old3.12.10zipfile격리모듈로원실패재현,제품metadata/실제CDcaps후확장end만privateview에서제거/size44·원member/CD/offset/rawSHA보존·classic객체재사용·global/version분기없음. old/current4positive+12negative·constructor전거절/84pass0.40초/Ruff·3SHA일치(5405b440/3c689bd4/3903a22a). 실제MMU3문단5셀/137셀13표limited·Ajou암호화거절보존. 전체oldruntime/정확새CI는아직미검증,공개routerZIP64보수거절은그대로라직접parser호환과분리. 새외부/운영접근0은작업자/receipt범위. I14수정후R3통합/재검토대기. |

| E59 | R3 docs 4그룹 수정·범위별 QA | 소유2SHA 재계산·로그 직접 확인 | `r3-docs/focused-tests-final.log`188pass/경고1/9.22초·Ruff통과,새20회귀·devdocsSHA893dcce3/testSHA12a93770일치. literal-table/진짜block표구별,반환section연결필수qualitycontext와48KiB,복합입학질의/phrasealias,학년도전형listatomicprojection은작업자수정보고·새tests/diff로R3재검토예정. 초기새검사/두번째로그는보존,최종과분리. 외부/운영0·전체QA/replay/후속판정은아직대기. I12/I13/I15/I16수정후검증단계이며독립폐쇄로미리세지않음. |

| E60 | R3 docs 중간실패/좁은재검사 보존 | 로그 직접 확인 | `r3-docs/new-tests-first.log`는test_actual_hwpx_budget의warnings KeyError로1fail/38pass·경고1/1.21초,`new-tests-second.log`는42pass·경고1/1.16초다. 최종188pass와합산하거나초기실패를삭제하지않음. 이단계의수정원인은별도작업자설명미수신이라추정하지않고원로그/최종SHA로연결. |

| E61 | R3 부모 source 동결·commit용 기록 HOLD | 부모요청·저장수행 | docs893dcce3/HWPX5405b440고정·새전체/replay29+추가3/native0·전송/desktop/wheel/QA는`qa/r3`에서진행중. 188/84좁은검증과전체최종을구별. CI병렬용commit을위해소유3md현상태저장후HOLD,부모새고정hash/패킷신호전AstraR3호출금지. CURRENT/benchmark는부모소유. |

## 운영 경계와 남은 확인

기록자는 운영 설정·서버·설치판·보관함을 읽거나 변경하지 않았다. 제품 코드 작성, 합성 검사, 공개 웹 원문 확보, 운영 반영, 실제 원격 호출을 각각 구별한다. 사이트 이름을 등록하거나 HTTP 응답을 받았다는 이유만으로 검색 품질·원문 품질·입시 판단의 정확성을 인증하지 않는다.

R1 첫판정독립성과R2수정·고정audit·직접후속전달은E39~51에서연결했다. E52정확CI134는Windows1fail이므로해당호환수정/새검증과R2후속판정·최종요청audit/전달이남아있다. 운영미반영은부모보고이며기록자가운영프로필/DB/서버를열어재검증한것은아니다.
