# 다음 리뷰 세션 인계 — 검색 개선 2026-12-07

상태: revision-1(E24까지) 이후 사건 누적. 최종 제품·품질 점수·승인·요청 대조를 포함한 완료 패킷은 아니다.

## 먼저 읽을 것

1. 저장소 `AGENTS.md`와 `docs/CURRENT_STATE.md`.
2. 같은 폴더의 `SESSION_RECORD.md`와 `REQUEST_COVERAGE.md`.
3. 아래에 추가될 실행 계획·최종 diff·실제 검사·Claude 호출 및 판정 근거.

## 요청과 기준

PR #9 이후 검색 결과를 개선하고, 특히 한국어와 학문 분야·언어·자료 유형 지원 확대의 미진한 부분을 보완한다. 부모가 전달한 모델 역할은 Claude Code Opus 5.5 / Extra High 읽기 전용 계획·검토(Autocompact 1M), root 개발이며 GPT-6.1 Sol / High 보조 작업이 허용된다.

초기 기준은 `1675efbd2fe6b3ccf6588d8be4c86127dd4a3e4d`, 초기 브랜치는 `feature/shared-archive-20261207`, 초기 작업 트리는 깨끗했다. 별도 `feature/korean-search-expansion-20261207` 생성은 직접 확인했고 최종 제품 커밋은 미확정이다.

## 확정된 산출물과 근거

Claude 계획은 `tmp/search-improvement-20261207/claude-plan/{planning-invocation.json,plan.md}`로 직접 확인했다. 실제 Opus5.5·xhigh·Read/Glob/Grep·1M, 21턴·exit0·success다. 코드 검토 승인은 아직 없다. `docs/SEARCH_IMPROVEMENT_PLAN.md`에서 K1 한국어 순위, K2 분야별칭, S1 3음절 TEMP 중간검색, S2 원전 metadata/언어·형식필터/22도구를 선정했다. 처음 LoC만 연결했다가 실제403 뒤 IA도 추가했고 한국고전 전용API는 후속·UI는 제외다. S1 빈 list 경고 한계를 문서화한다.

읽기 전용 진단은 `tmp/search-improvement-20261207/diagnosis/`의 report/reproduce/results에 있다. 합성21사례의 오류를 실제 질의 오류율로 일반화하지 않는다. 부모는 K1/K2 관련117 pass 뒤 추가회귀 포함135 pass·Ruff를 보고했으며 최종 제품·전체/전송 검사는 미완이다. 기준1675efb의 당일45질의 검색 평가를 시작했고 실제 품질 결과는 아직 없다. replay 순위 효과와 live 공급자 지연을 구분한다. 이전 PR의 검사·승인을 이번 변경의 근거로 사용하지 않는다.

추가 직접 확인: `checks/related-r1.txt`는 291 pass·경고4(앞선135 포함), `ruff-r1.txt`는 통과다. S1의 `archive-korean/validation.json`은 74 pass와 확장176 pass·1 skip·3 fail, 동일 실패3건의 짧은 임시 경로3 pass를 구분한다. 합성8천문서 성능은 `archive-korean/run-20261207-195952/report.json`에 있으며 p95 0.1272~0.1393초·자료/DB SHA 유지다. 운영 규모나 설치판 성능은 미측정이다.

`live-primary/receipt.json`에서 LoC 실제3회는 모두403·0건·본문 미판독으로 실패했다. 우회하지 않고 IA 공식 계약을 확인하여 추가했으며 tracked 계획에도 반영됐다. `live-archive/receipt.json`의 첫3회 중 영어·한국어는 각3건 성공하고 프랑스어 날짜 필터는 오류였다. 별도 진단1회로 날짜 문법 오류를 확인·수정한 뒤 `date-fixed-response.json`에서 프랑스어3건 성공을 확인했다. IA 총5회(첫3+오류 진단/수정 확인2), LoC3회다. 본문은 읽지 않았으며 원전성·권리·의미 관련성을 인증하지 않는다. 평가45질의의 언어는 v1 영어32/한국어8 + 역사 영어4/중국어1이다.

`checks/transports-r1.json`의 STDIO/루프백HTTP 각22도구·합성보관함·인증/Origin 거부 등은 통과했다. r1 이후 IA 날짜 수정·서비스 후속 변경이 있어 최종 고정 검사와 구별한다. 부모가 시작한 전체pytest r1 역시 변경 중 실행이므로 최종 제품 전체 통과로 사용하지 않는다. 최종 관련/필요한 전체 검사·Claude 코드 검토·블라인드 품질 점수는 대기한다.

부모의 GitHub 재조회상 PR8/9는 모두 merged이나 origin/main은 PR8의 `ad8f583`까지만이며 PR9는 이전 feature에 병합됐다. 새 PR은 shared-archive 위 stack 후보이며 최종 base/head는 미확정이다.

체크포인트 `0ce30e079bc2e9d84df555509d511bb0cfbb3836`는 직접 확인했고, 부모는 push와 [draft PR10](https://github.com/mogim0916/local-research-crawler/pull/10), base `feature/shared-archive-20261207`를 보고했다. CI119/run47807634342와 블라인드/최종모델 판정은 대기한다. `claude-review-1/`에서 계획과 같은 세션·Opus5.5/xhigh/1M 읽기 전용 resume 설정을 직접 확인했다.

`checks/full-r1.txt`의 전체 3,804 pass·7 skip·경고6(341.83초)는 실행 중 코드 변경으로 최종 head 전체 검증이 아니다. 후속 API `primary-r2.txt`는162 pass·경고4, desktop r1 자체는22도구·보안·수명주기·로그 통과다. desktop 뒤 잘못된 파일 읽기로 난 셸exit1과 smoke 결과를 구별한다. 운영 서버·배포·키·DB는 변경 없다고 부모가 보고했다.

`claude-review-1/review.md`의 실제 R1 판정은 request_changes(P2 3개)다. 기능어 필수화, S1사전 앞50,000어휘 편향 고지, S2입력오류 분류가 수정 대상이었다. 부모가 수정했고 `checks/review-fixes-r2.txt`에서498 pass·경고4, `english-differential.json`에서 합성영어200/200 동일 출력, S1 `r2-validation.json`에서75 pass·새성능 p95 .1140~.1349초·보존을 직접 확인했다. S1은 편향 제거 대신 명확한 한계 표시(선택b)를 택했으며 후순위 어휘를 놓칠 수 있다. 수정본 승인·최종고정검사는 대기다.

K1 첫후보의 `benchmark/first-candidate-gate-summary.json`은 **불합격**이다. 동일pool KO nDCG .811179→.823599·EN동일·전체 .908528→.911012·역사무관10%/recall동일이지만 사전절대KO .863을 충족하지 못했다. liveKO .907517은 공급자 가용성 변화(OpenAlex34→10성공, 역사5→0)와 섞여 순위 효과로 쓰지 않는다. 현재 후속 계획자 판단이 진행 중이며 K1채택/새변형은 미정이다. 기준을 조용히 낮추거나 첫후보의 부분 향상을 합격으로 바꾸지 않는다.

## 리뷰 때 구별할 것

- 코드가 지원하는 동작과 실제 공급자 응답·운영 호출 성공.
- 한국어 재현 사례의 개선과 분야·언어 전체의 일반 품질 주장.
- 메타데이터 검색, 원문 확보, 추출 구조, 원문 일치, 과학적 타당성.
- 모델 지정, 실제 호출 설정, 완료 여부, 검토 판정과 그 판정이 읽은 코드 기준.
- 로컬 제품 변경, 설치판, 설치, 실행 프로세스 갱신, 원격 호출.

## 남은 일

부모가 전달하는 사건·증거를 누적하고, 최종 코드·실제 검증·검토 판정을 요청별로 대조한다. E04~E08 시점 부모는 운영 DB·서버·설정 변경 없음과 정리 없음, 현재 여유 공간 약118GB를 보고했다. 과거 상태 문서의 공간 기록과 시점이 다르다. 기록자 자신도 운영 환경을 수정하지 않았다. `.env`나 비밀값을 읽지 말고 합성 자료로 검증한다.
