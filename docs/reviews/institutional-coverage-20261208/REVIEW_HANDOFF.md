# 기관·공식 사이트 확장 독립 리뷰 인계 — 2026-12-08

상태: **R1 고정 패킷 발행·기록자 자체 audit·fresh Astra/Max 직접 전달·정확CI132 확인 완료. Astra 첫 검토 request_changes/P2 4건.** 제품 `98c6c6fc6982e1b46016ee9fa8f88ddaf3f7a858`이며 PR #11 draft는 부모 보고다. 수정 후 코드 승인·최종 전달을 완료로 미리 세지 않는다.

R2수정·부모통합은진행됐고새전체검사/고정패킷/삼자후속판정은대기다. 수정후보재생29/24·보존110재사용·새네트워크0·offset/hash오류0을확인했다. 추가비등록부산대검색1회metadata와별도PDF1취득(92쪽103197자/원본bytes확인·정밀대조미실시)을분리한다. R1증거를R2전체검증으로전용하지않는다.

이후삼자첫검토는모두완료했고ClaudeP2 3건·AstraP2 4건·GeminiP1 1/P2 5건이모두request_changes였다. 독립성관문완료뒤통합을허용했으며[요청대조](REQUEST_COVERAGE.md)에11개추적그룹을남겼다. GeminiP1의CPython전개주장은정적가설로분리해부모가작은안전재현후채택/반박할예정이다. R1snapshot/원판정은보존하고R2고정신호전Astra재호출은하지않는다.

## 첫 독립 검토에 전달할 범위

작업 경로는 `C:\Users\machu\로컬 크롤러 개발`, 초기 기준은 `e4d437e75ed0f53d7af0b2a5cb59bf977ffc1ad1`, 브랜치는 `feature/institutional-site-coverage-20261208`이다. `AGENTS.md`와 `docs/CURRENT_STATE.md`를 먼저 읽고 이번 고정 변경·실제 검사 근거를 별도로 판단한다. `.env`·`.tools`·`data`·inbox·운영 DB는 읽거나 변경하지 않는다.

사용자 목표는 검색 가능 범위와 원문 크롤링을 실질적으로 넓혀 MIT·Stanford 같은 교육기관, OpenAI·Anthropic·Google·Microsoft·Microsoft Learn·Amazon·Nvidia·Apple·WebKit 같은 공식 AI/개발 자료와 약관, 한국 대학 공식·입시 관련 사이트에서 유용하게 쓰는 것이다. 입시정보·대학 예측의 근거 수집 목적이며 합격 확률 모델 구현이나 예측 정확도 인증 요청은 아니다.

최종 구현 동결 신호 뒤 기록자가 GPT-6 Astra / Max를 `fork_turns="none"`, `model="gpt-6-astra"`, `reasoning_effort="max"`로 직접 생성했다. 작업자 ID는 `/root/institutional_recorder/astra_independent_r1`이다. 첫 전달에는 사용자 요청·고정 코드·독립 실행 근거만 넣고 다른 검토자의 계획·결론·지적은 넣지 않았다. 현재 원기록 대신 고정 snapshot만 읽도록 명시해 삼자 첫 검토 독립성을 보존했다. 생성/전달과 코드리뷰 완료/승인은 다르다.

## 고정 코드와 패킷

- 기준 `e4d437e75ed0f53d7af0b2a5cb59bf977ffc1ad1` → 고정 제품 `98c6c6fc6982e1b46016ee9fa8f88ddaf3f7a858`.
- 별도 snapshot: `C:/Users/machu/crawler-review-20261208/r1`의 `MANIFEST.json`, `changes.diff`, `src/`, 변경 `tests/`, 실행 스크립트와 `QA/`.
- 원 manifest: `tmp/institutional-coverage-20261208/review-packet-r1/manifest.json`, SHA256 `681ea9cee937aa5489adebe5edeeb5a4dc824b942c8de747eefd8ac050521d67`.
- 중립 실제작업기록: 부모추가허용으로기록자가작성·직접전달한 `tmp/institutional-coverage-20261208/astra-independent-r1/NEUTRAL_HANDOFF.md`, SHA `a2d7d917fab2fe181b43e3a839292f806411e815c7d4c322a08b77953b948ae6`. 요청12목록·초기재현→정찰→구현→실패/수정→고정QA·미완만담았고다른모델계획/리뷰결론/지적은미포함이다.
- 기록자가320파일의 snapshot·작업트리 SHA를 각각 직접 재계산해 불일치0을 확인했다. manifest의 CRLF→LF 정규화 차이 표시는18파일이다(초기 부모 설명10과 구별). snapshot은 실제 검사한 작업트리 bytes를 보존하며 내용 불일치가 아니다.
- 구현은23프로필(기존2+새21), 검색3분류/22도구, bounded 탐색과seed예약, 첨부/MIME/bytes/헤더분류, HTML form/JS diagnostics, Google 공식Markdown·Apple DocC, 문서질의 PDF/DOCX/EPUB/HWPX와 원본/offset/hash보존, 한글NFC/infix/입학별칭, HWPX bundle보존이다. 학술 ranking 변경과 예측모델 구현은 없다.

## 실제 검증과 한계

`tmp/institutional-coverage-20261208/qa/pytest-full-02.log`는 **4191 pass·7skip·경고6·342.62초**다. 첫 전체의4186pass/7skip/3fail은주입fetcher optionalheaders 호환문제로 보존하고 수정 후 최종검사와 구별한다. STDIO/루프백HTTP22도구·격리desktop22의receipt·Node25로그를 직접 읽었다. Ruff통과는 부모보고다. 최종 `qa/wheel-final-receipt.json`은106소스 bytes일치·제품commit일치·wheel SHA `8cecacce1d56be8521a96cbf66aa4c7db30159dca58706478a14d931d84936ca`를 확인한다. 옛 `wheel-receipt.json`은 호환fix 전이라 최종판으로 쓰지 않는다.

`replay-final-01/receipt.json`에서29과제 중24개가 질의어/명시별칭 일치구간을 반환했고 offset/hash불일치0이다. 보존응답122회 재사용·새logical fetch0·실행전후제품SHA동일을 직접 확인했다. 새웹접근·최신판·의미정확도24/29 인증이 아니다. 취득은 native01+추가02/03의116logical/40,691,999B와 기준선/별도조사를 분리한다. 내부robots/redirect hop은 logical계수에 포함하지 않는다.

원문대조는 HTML11표본31구절, SNUbaseline공지5셀, Poppler PDF표지/5일정/3제한구절, MMUHWPX3문단/5셀 등의 제한된 확인이다. 메뉴·null·0건·KAIST소개문을 모집요강 확보로 세지 않는다. NVIDIA/Adiga는 본문요청0 metadata-only, AjouHWPX/KU PDF는 암호화거절, KAIST 정적모집요강 질의구간0/JS·POST미해결이다. MMU HWPX는 limited/full_text:false이고 내장제목2024/본문2027불일치를 원형보존한다. 학년도·캠퍼스·전형·개정과 적용약관을 구분해야 하며 전체사이트·전체표/수식·과학적타당성·현재입시적용성은 미인증이다.

운영 설치판/서버/프로필/DB/원문·.env 미변경은 부모보고이고 기록자는 금지경로를 열지 않았다. 개발22도구와 운영21도구를 구별한다. 이번 코드 변경이 운영 재시작·Plugins Refresh·실제 원격 호출을 완료했다는 뜻은 아니다.

## 독립 검토 시작 문구

고정 snapshot 전달 뒤 정확 [CI132](https://github.com/mogim0916/local-research-crawler/actions/runs/47974316596)의 양OS각17단계success를 `qa/ci132-jobs.json`/두실로그로확인했다. Ubuntu4076pass/122skip/경고6/105.71초,Windows4155pass/43skip/경고6/382.95초·Lint·Node25·전송22·desktop·wheel/cleanvenv전단계성공이다. 최초패킷의CI진행중표시는당시정확한상태이며snapshot수정이나다른검토결론전달없이독립리뷰를계속한다.

> `C:/Users/machu/crawler-review-20261208/r1`의 AGENTS/CURRENT_STATE를 먼저 읽고 MANIFEST·changes.diff·src·변경tests·검증스크립트·독립QA만으로 고정98c6c6f를 검토해 주세요. 사용자 요청은 공식교육/개발/약관/한국입학자료의 검색과원문읽기확대이며 합격확률모델/정확도인증이 아닙니다. 운영/계정/비밀값·다른검토자의계획/결론·현재docs/reviews원기록은 열지마세요. P1/P2마다file:line·trigger·재현·영향·최소수정방향, 실제실행/미실행, code승인과사용자미완범위를 구별해 보고해 주세요. 합성독립재현만별도tmp에허용하고제품은수정하지마세요.

R1 자체 요청 audit의 기록-제품연결과 코드승인은다르다. Astra첫판정은 `astra-independent-r1/{INDEPENDENT_REVIEW.txt,review.json,probe_results.json,review_receipt.json}`의 **request_changes/P2 4건**이다. 구간추가후stale본문해시,긴한국어문단infix누락,기존2001entryEPUB회귀,custom-rootHWPX URLroute거절을독립재현했다. 최초관련294pass/1skip/2fail과Windows임시경로를분리한동일2사례2pass를보존했고source315SHA오류0·외부시도0·제품수정0이다. 자식은다른검토출력미열람을명시했고spawn설정gpt-6-astra/max/forknone과런타임별도조회불가를구별했다. 지정다른모델의실제코드리뷰완료/판정도확인전성공으로기록하지않으며타모델로대체하지않는다. 첫검토결론을아직끝나지않은검토자에게보내지않는다. 이후수정은새소스기준·새검증·후속패킷으로분리한다.
