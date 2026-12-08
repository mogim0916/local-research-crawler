# 기관·공식 사이트 확장 요청 대조 — 2026-12-08

상태: E26까지 중간 대조. 최종 동결·전체 검사·독립 검토는 대기다. 아래 구현 근거는 전체 사이트 품질 보장을 뜻하지 않는다. 요청 출처는 부모의 작업 지시다.

| ID | 요청·보존 조건 | 상태 | 확인할 근거 |
| --- | --- | --- | --- |
| R01 | 검색 가능 범위를 실질적으로 확대 | 구현·제한검증/최종대기 | 새21개+기존2=23프로필·technology/policy/admissions·bounded하위탐색/seed예약·명시scope·한글NFC/infix/별칭. 재생29과제중24질의구간은의미성공률아님. |
| R02 | 검색 metadata와 구별되는 원문 크롤링 보강 | 구현·제한검증/최종대기 | 문서질의 PDF/DOCX/EPUB/HWPX·HTMLform·첨부filename·즉시이동/PDFjs/GoogleMarkdown/AppleDocC·원본보존. XML/ZIP/문서budget·binary거절 유지. raw원문대조범위와정확offset/hash를구별. |
| R03 | MIT·Stanford 등 교육기관 공식 자료 | 제한검증/최종대기 | OCW개요/과제·CS229/PDF본문 재생과제한HTML구절대조. 모든강좌·모든쪽/수식·전체교육기관성공아님. |
| R04 | OpenAI·Anthropic·Google·Microsoft·Microsoft Learn·Amazon·Nvidia·Apple·WebKit 등 공식 자료와 약관 찾기 | 제한검증/최종대기 | 각공식문서/정책profile·실제원문표본. NVIDIA metadata-only·약관수집허가아님·광고/계정/상업약관적용성구별·WebKit정책본문대조미확인. Google/Apple초기실패와후속보완보존. |
| R05 | 한국 대학 공식·입시 관련 사이트에서도 유용하게 작동 | 일부해결·잔여제한/최종대기 | SNU PDF·연세유효본문·MMU HWPX 제한추출, KU서울/세종범위분리+암호화PDF거절·KAIST정적모집요강구간0/JS·POST미해결·Adiga metadata-only. 학년도/전형/최신판미인증. |
| R06 | 입시정보·대학 예측의 자료 수집 목적과 예측 모델을 구별 | 요청 확인 | 합격 확률 모델·예측 정확도 인증을 요청하지 않았음을 유지하고 결과 주장을 제한. |
| R07 | 지정 Claude Code Opus 5.5/xhigh/Autocompact 1M 읽기 전용 계획·통합 검토 | 계획 확인·검토 대기 | E15 actual모델·1M·Read/Glob/Grep·65턴success 직접 확인. 계획은 코드승인과 다름. |
| R08 | 기록자 자체 audit·고정 패킷·직접 fresh GPT-6 Astra/Max 독립 최종 검토 전달 | 동결 대기 | 최종 구현 동결 뒤 fork none/model gpt-6-astra/reasoning max로 직접 생성. 첫 전달에는 Claude 결론·지적 제외. |
| R09 | Antigravity Gemini Neon/Extra High 세 번째 독립 검토 | 지정 preflight 확인·코드검토 대기 | E17 actual `gemini-4-neon-xhigh` READY/SUCCESS 확인. 도구호출0·코드리뷰 아님. session 보호/실제 리뷰·완료·판정은 별도 확인. |
| R10 | 재현·관련 검사·도구/전송 변경 시 smoke | 대기 | 고정 코드의 검사 로그·pass/skip·Ruff·필요한 전송 스모크, 합성 자료 사용. |
| R11 | 원문·증거·운영 환경·비밀값 보존 | 기록자 준수 | 기록자 세 파일만 수정, 금지 경로 미열람. 부모 수행 범위는 영수증으로 별도 대조. |
| R12 | 전체 목표·부분 구현·차단·미검증을 구별한 정직한 전달 | 대기 | 최종 요청 대조와 알려진 한계. 성공 횟수·HTTP 성공만으로 일반 성능 인증 금지. |

최종 판정은 구현 목록·고정 소스·실제 실행 근거를 대조한 뒤 적는다. 현재 대기 항목을 완료나 실패로 집계하지 않는다.
