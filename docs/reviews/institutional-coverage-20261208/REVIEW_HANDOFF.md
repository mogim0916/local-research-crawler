# 범용·질의 의도 통합 검토 인계 — 2026-12-08

첫 통합 검토 기준은 **`f16b2a458b1baab3af232aece0e0a9dfb1d5666d`**다. 기록자가 직접 생성·인계한 fresh GPT-6 Astra/Max는 **request_changes/P1 0·P2 네 묶음, 목표 부분 달성**으로 판정했다. 별도 UI 범위 payload 결함은 작업트리에서 수정했으며, 그 뒤의 코드는 이 첫 판정 범위가 아니다. Gemini 첫 판정도 request_changes/P1 3·P2 4였지만, 이 중 병합 stale SHA 주장은 f16 합성3문서의 fresh/cache/restart 검증에서 재현되지 않았다. 다른 지적은 실제 반례를 바탕으로 수정 중이다. 아직 전체 코드 승인이나 목표 완료로 세지 않는다.

Claude 첫 시도는 실제 지정 모델로 실행했으나 5시간 사용량 제한으로 종료됐다. 최종 검토서는 없으며 같은 모델·설정으로 15:50 KST reset 뒤 재개할 예정이다. 첫 시도의 `subtype=success`와 달리 `exit=1`, `is_error=true`였으므로 완료·승인으로 세지 않는다. 원 출력은 보존한다.

## 사용자 목적과 범위

게임·서브컬처·대중문화부터 예술·역사와 기존 학술·교육·기술·정책·한국 입학 자료까지, AI가 자연스럽게 우리 크롤러를 먼저 고를 만큼 유용한 탐색과 원문 읽기가 목적이다. 최신 R15는 ‘사회 운동’에서 lat pulldown 같은 다른 의미의 결과가 나온 경험을 바탕으로 질의 의도·다의어 해결을 지정 Gemini Neon/Extra High에게 집중시킨 요청이다.

당시 호출 인자·도구·버전·후보·원문은 주어지지 않았다. 현재 합성 반례가 과거 live 사건의 정확한 복원이라는 뜻은 아니다. 일반 웹/문서 경로의 보완과 기존 한국어 학술 순위의 미해결 문제도 구별한다. 입시자료는 판단의 근거 수집 대상이며 개인 합격확률 모델이나 예측 정확도 인증을 구현하지 않는다.

요청 R01~15의 현재 대조는 [REQUEST_COVERAGE.md](REQUEST_COVERAGE.md), 실제 실패·수정·모델 호출과 시점별 근거는 [SESSION_RECORD.md](SESSION_RECORD.md)에 있다. Gemini 상세 계획을 먼저 완료하고 채택한 뒤 개발했다. 계획 본문은 fresh 독립 검토의 첫 입력에서 제외했다.

## 고정 소스와 직접 전달한 패킷

| 항목 | 현재 기준 |
| --- | --- |
| 비교 기준 | `e4d437e75ed0f53d7af0b2a5cb59bf977ffc1ad1` |
| immutable source | `C:/Users/machu/crawler-review-20261208/universal-intent-r1` |
| source MANIFEST SHA | `bb86283aa42de1611001f3c89c4f9bd601bf24ce311308678e59e0608ab54ec5` |
| 직접 감사 | source345개 snapshot/작업트리와 runtime114개 SHA 모두 일치 |
| 별도 QA | `C:/Users/machu/crawler-review-20261208/universal-intent-r1-QA` |
| QA MANIFEST SHA | `b094ad71c90a44c60e49df52ebcfd6864fdb2c97716e64643042d0a6bb5e5a0e`,13파일 재계산 일치 |
| 전송 추가 영수증 SHA | `1c814442c1b328fc42bcf389d9c7afc52e21ba7f56a84b0c15963489cd1d336b` |
| 중립 인계 | `tmp/universal-crawler-20261208/astra-universal-r1/NEUTRAL_HANDOFF.md` |
| 중립 인계 SHA | `2b4162285cdf06e116648fbe7644be27906f536af14d1b276fcc570bb1a6f20d` |

기록자가 `fork_turns=none`, `model=gpt-6-astra`, `reasoning_effort=max`로 직접 생성한 작업자는 **`/root/institutional_recorder/universal_independent_r1`**다. 옛 R1/R2 자식은 재사용하지 않았다. 첫 입력은 R01~15·실제 구현/실패 수정·고정 소스·QA·한계만 담고, 새 Gemini 계획·현재 다른 검토 결론·실시간 원기록·heldout 라벨은 제외했다.

검토자는 고정 소스와 별도 QA를 읽고 합성 표적 재현만 별도 임시 사본에서 실행할 수 있다. 제품/snapshot 수정, 운영 `.env`·`.tools`·DB·inbox·원문·개인계정 접근, 외부 요청, 의존성 설치, 원본 저장소에서의 제품 실행과 기존 자료 삭제는 금지했다. 코드 승인과 목표 달성/미해결을 따로 보고하도록 요청했다.

## 구현과 검증의 현재 경계

`research_web`를 추가해 개발 도구는23개다. 기존22개를 유지하며 검색/직접 URL/사이트에서 안전 읽기·관련 구간·출처·원본·보관·실패를 연결한다. web/primary_sources/met 공급자와 등록 site profile을 구별한다. wiki/infobox, JSON-LD/OG 관찰, Met 구조화 원기록, Gutenberg 텍스트와 요청별 reader/budget를 연결했다.

R15는 context/must_include/exclude_terms/entity_type, 후보 선택 전 정렬, 제한된 검증 읽기, 문서/구간 수용·모호성·저장 정책을 보완한다. 전달되지 않은 맥락이나 별칭을 만들어 내거나 외부 모델 API를 자동 호출하는 기능은 아니다. 문자·구절·구조 일치, metadata/structured record, 실행 통과를 의미적 진실로 인증하지 않는다.

- 전체 Python 검사는 **4699pass·8skip·경고6·372.06초**다. 뒤에 UI 관찰값의 title/entity_type와 label 불일치를 한 번 보완했으므로 그 전체 결과를 JS 수정 뒤의 동일 전체 실행으로 표현하지 않는다.
- 보완 뒤 실제 STDIO/REST/HTTP MCP23에서 context/must_include·본문 SHA/offset·0fetch/0B를 확인했고, 격리 desktop23과 Node25테스트/구문 검사를 통과했다. Node 버전은 v24.22.3,25는 테스트 수다. 새 UI 계약 검사는1pass/경고4/4.40초다.
- 최종 wheel03은114runtime bytes와 일치한다. SHA는 `61832e6ac0e2509c82fcb48a8f38b85b504e184f36be8fa3f352fa7b7e6e84bf`다. wheel02는 JS 보완 전 패키지다.
- 정확 f16의 **CI140/run48001308659는 진행 중**이다. 기관 core CI136과 범용 V1 b7bf664의 CI138 성공을 R15 최종 검증으로 대신하지 않는다.
- 동결18개 재생은 engineering contract18/18이며 semantic은 모두 not_assessed다. 원7/18 실패는 지연 저장 전 관측 사본을 읽은 runner 오류였고, 저장 완료 DB 재조회와11개 본문/raw 대조로 정정했다. spec·원본·원 실패는 보존했다.
- holdout은12사례·36문서를3조건으로 실행했다. 원문/hash/offset·exit0과 독립 의미 판정은 다르다. 첫 집계는 부모 보고 기준 새 기본값 recall5/15 대 옛11/15, irrelevant12/17 대11/22로 악화했다. 새 host11/15·9/20은 인자가 달라 인과 비교가 아니다. 기록자는 분모 정의/판정 원문을 아직 확인하지 않았다. 별도 조건 blind 판정 고정과 mapping 미열람을 구별하며, 수정 후 같은12개 재생은 새 blind가 아니다.
- 설명만 보는18질의 선택 평가는 local-first A8/B18이었다. 각 조건 judge1명·실도구0·반복0이다. 실제 보존 MCP 여정은3질문/5call이며 첫 Met profile 오호출→목록 조회→provider 회복을 숨기지 않았다. 자연 호스트 전체의 선택이나 Firecrawl 우열을 보장하지 않는다.

## 한계·운영과 다음 최소 행동

NVIDIA/Adiga metadata-only, 암호화 PDF/HWPX 거절, KAIST JS/POST, 구형 HWP/OCR/영상·음성 전사, 자동 번역·의미 임베딩, 전 사이트 품질과 현재 입시 적용성은 미지원 또는 미인증이다. HWPX는 limited/full_text:false이며 일부 구절/셀만 원문 대조했다. 메타데이터의 학년도·캠퍼스·전형·개정·역할·약관 적용성을 자동 확정하지 않는다.

운영 설치판/서버/프로필/DB/원문/`.env` 미갱신은 부모 보고다. 기록자는 금지 경로를 열지 않았다. 운영 설치판21도구와 개발23도구, 코드 변경과 재시작/Plugins Refresh/실제 원격 호출을 구별한다. PR11은 이미 draft로 생성됐으며 draft 유지·추가 PR/ready/merge 미수행은 부모 보고다.

다음은 정확 CI140·의미 판정 근거와 Claude 동일 모델 재개를 확인하고, 실제 반례 기반 수정이 끝난 새 고정 소스의 QA·독립 후속 검토를 연결하는 일이다. 타당한 필수 지적은 새 소스 기준으로 수정·재검증하고, 최종 요청 audit와 중립 후속 패킷을 갱신한다. 아직 끝나지 않은 검토자에게 다른 현재 판정을 보내지 않는다.

Astra 최종 보고서는 `tmp/universal-crawler-20261208/astra-universal-r1/REPORT.md`(SHA `a11cacbfe10e31519296a1ae7e71535471e805f96412bcb9cd3483b77ee3964f`)와 `INDEPENDENT_REVIEW_RECEIPT.json`(SHA `5a6d96b8b941d8fc2412f989e32d9495e843eef92853fc71128a9cd689fece63`)이다. 핵심단서 없는 strong/high 승격, sparse 정답 회복 누락, 등록scope 재요청 예산, 기존 입학alias 손실을15개 합성 호출로 재현했다. 표적433검사는 통과했으나 누락 generator로 문서창 검사 수집은 실패해 범위를 분리했다. 원실패·모델독립성·전후소스/QA/사본 무결성은 영수증에 있다.

## 보존한 이전 단계

기관 R1/R2의 반례·request_changes, 압축 방어의 안전64KiB 재현, 실제 구런타임 CI134 실패와 CI136 통과, 모델 timeout/중단/동일 설정 재개, 범용 selftest22→23 수정, API/UI/runner의 의미 있는 실패는 모두 SESSION_RECORD에 누적했다. 원문과 영수증은 아래에 보존한다.

- 기관 원문·검증·옛 검토: `tmp/institutional-coverage-20261208/`
- HWPX 안전 재현: `tmp/r1-fix-prep/hwpx-safety/`
- 범용 개발·원문·평가·현재 검토: `tmp/universal-crawler-20261208/`
- R15 현재 합성 원인 진단: `tmp/query-intent-diagnosis/`
- 원래 source snapshots: `C:/Users/machu/crawler-review-20261208/`의 각 고정 폴더

이전 계획·판정과 이번 제품의 실제 검사·승인을 섞지 않는다. 자료를 지우거나 기존 근거를 새 성공으로 덮어쓰지 않는다.

Gemini 원문은 `review-r1/gemini/review.md`(SHA `10fb1db921072ed85a0039bac4253bb46d0477a05206d14cc306d4373e3bb6d5`)에 보존한다. 정적 “확인”은 실제 재현으로 간주하지 않는다. 병합SHA 비재현 근거는 `merge-review-verification/REPORT.md`와 `receipt.json`이며 기존 archive 원자 갱신을 유지하고 제품 수정 없이 확인했다. 후속 수정에서 ranking.py/scholarly.py/archive.py 변경0은 부모 보고이고, 옛 기관 단계 archive 수정 이력과 구별한다.

현재 후속 R2 개발은 끝났다는 부모 보고이며 전체 검사는 진행 중이다. 표적 engine83/관련348/추가28/UI59는 합산하지 않는다. 새 commit/패킷 전 기록 세 파일은 HOLD한다. Claude는 reset 뒤 새 R2에서 미완 첫 검토를 이어가고, Astra는 기록자가 동결 신호 후 같은 fresh 자식에게 직접 중립 인계한다. 새 독립 저자의12자료는 완전질의10·caller_context_gap2로 준비 중이며 옛12 재생과 다른 평가다. 아직 새 입력/기대값이나 새 모델 판정을 열람하지 않았다.
