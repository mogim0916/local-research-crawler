# 기관·공식 사이트 확장 독립 리뷰 인계 — 2026-12-08

상태: 초기 인계 골격. 최종 코드와 실행 근거는 아직 고정되지 않았고 Astra 검토자는 아직 생성하지 않았다.

## 첫 독립 검토에 전달할 범위

작업 경로는 `C:\Users\machu\로컬 크롤러 개발`, 초기 기준은 `e4d437e75ed0f53d7af0b2a5cb59bf977ffc1ad1`, 브랜치는 `feature/institutional-site-coverage-20261208`이다. `AGENTS.md`와 `docs/CURRENT_STATE.md`를 먼저 읽고 이번 고정 변경·실제 검사 근거를 별도로 판단한다. `.env`·`.tools`·`data`·inbox·운영 DB는 읽거나 변경하지 않는다.

사용자 목표는 검색 가능 범위와 원문 크롤링을 실질적으로 넓혀 MIT·Stanford 같은 교육기관, OpenAI·Anthropic·Google·Microsoft·Microsoft Learn·Amazon·Nvidia·Apple·WebKit 같은 공식 AI/개발 자료와 약관, 한국 대학 공식·입시 관련 사이트에서 유용하게 쓰는 것이다. 입시정보·대학 예측의 근거 수집 목적이며 합격 확률 모델 구현이나 예측 정확도 인증 요청은 아니다.

최종 구현 동결 신호 뒤 기록자가 GPT-6 Astra / Max를 `fork_turns="none"`, `model="gpt-6-astra"`, `reasoning_effort="max"`로 직접 생성한다. 첫 전달에는 사용자 요청·고정 코드·독립 실행 근거만 넣고 다른 검토자의 결론·지적은 넣지 않는다. 삼자 첫 검토의 독립성을 보존한다. 지정 세 번째 Antigravity Gemini Neon / Extra High의 실제 경로·실행 여부는 별도 확인하며 결과를 지어내거나 대체하지 않는다.

## 최종 동결 때 채울 내용

- 정확한 제품 HEAD·변경 파일 목록·source SHA와 직접 재계산 결과.
- 요청별 실제 구현 경로와 metadata/원문/첨부/차단을 나눈 실행 결과.
- 고정 코드 검사·pass/skip·Ruff·도구 전송·필요한 UI/패키지 검사와 한계.
- 운영 반영·재시작·실제 원격 호출 여부와 보호한 자료 경계.
- 기록자 자체 요청 audit 결과·미해결 항목·독립 리뷰 작업자에게 보낸 실제 패킷.

현재는 위 내용이 미확인이다. 이 골격과 요청 대조표는 최종 승인 근거가 아니다.
