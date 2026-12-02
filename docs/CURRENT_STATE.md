# 현재 상태

갱신: **2026-12-02 KST**. 필요한 과거 근거만 아래 경로에서 추가로 읽는다.

## 프로그램과 운영

- [비공개 저장소](https://github.com/mogim0916/local-research-crawler), 기본 브랜치 `main`, 버전 **0.3.0**. 운영 코드 기준은 `1b0668a26a8d24d7764607c21e1a007b354fcaf3`; 이후 문서 변경은 Git 이력으로 확인한다.
- CLI·MCP STDIO·인증 HTTP MCP/REST에 도구 15개를 제공한다. 학술 색인·대학·언론·정부 자료의 검색, 본문 추출, 로컬 보관과 구간 읽기를 지원한다. 상세 기능은 [README](../README.md)에 있다.
- 2026-12-02 운영 보관함의 본문·FTS는 각각 7,555행이었다. 최초 확장을 전달했으며 유지보수는 계속한다.
- 12-01 ChatGPT Chat·웹 Work·Codex Cloud 호출을 확인했고, 12-02 원격 검색·본문 읽기를 재확인했다. PC·HTTP 서버·비공개 터널이 실행 중이어야 한다. **자동 시작은 미설정**이다.
- HTTP 기본 주소는 `127.0.0.1:8765/mcp/`. PID·터널 health 포트는 실행마다 확인한다. Windows 실행기는 PowerShell 7을 사용한다.

## 검증과 한계

- [기존 코드 CI](https://github.com/mogim0916/local-research-crawler/actions/runs/46785728425): Windows·Ubuntu / Python 3.12 각각 **1,344 passed, 42 skipped**. skip은 clone에 없는 원문 회귀이며 전체 자료 품질 통과를 뜻하지 않는다.
- 새 가상환경 설치와 wheel의 패키지 자료원·검토 판정 로딩을 확인했다. 새 변경은 관련 검사를 별도로 실행한다.
- OCR·JS 렌더링·영상 전사·의미 검색은 미지원. PDF 수식·그림·복잡한 표는 원본 대조가 필요하다. 후보 등록·메타데이터·본문 확보·의미 검토를 구별한다.
- 대표 본문 7,254개 전체의 수동 검토나 출처·분과 균형을 인증하지 않았다. 상세 분포와 미확인은 보존 보고서에서 확인한다.
- 터널의 `server/discover` 400 관찰은 있으나 확인한 도구 호출은 성공했다. 정확한 원인은 미확정이다.

## 자료와 근거 위치

수집 원문·추출물·품질 검토·수정 기록은 보존한다. `data/`, 대량 `docs/research/`, `tmp/`, `.tools/`, `.env`는 GitHub 백업 대상이 아니다. 새 clone에 없는 파일을 삭제된 것으로 판단하지 않는다.

아래는 원래 개발 PC의 저장소 상대 경로다. 다른 PC에 없으면 근거 미보유로 표시한다.

| 목적 | 경로 |
| --- | --- |
| 전달 범위·품질 한계 | `docs/research/expansion/audits/goal-final-completion-audit-20261201.json` |
| 오류와 수정 이력 | `docs/research/expansion/optimization/repair-batch-status.md` |
| 모집단 분포 | `docs/research/expansion/audits/final1302-observed-coverage.json` |
| 메인 DB 반영·백업 | `docs/research/expansion/verification/final1302-main-import-38a0133f/receipt.json` |
| 원문·최종 replay | `data/research-expansion/raw/`, `data/research-expansion/replays/canonical-final1302-retry-20261201T025626Z/` |
| 자료원별 계획 | `docs/research/expansion/source-plan.json` |
| 연결 재점검 | `.tools/tunnel/post-reboot-request-verification-20261202.json` |
| 설치·이전 검증 | `.tools/github/repository-delivery-20261202.json` |
| 상세 운영 문서의 보존본 | `.tools/repository-originals-20261202/` |

## 다음 작업

새 요청의 범위에 맞춰 [유지보수 안내](MAINTENANCE.md)에서 진입점을 찾는다. 자동 시작·별도 서버 배포·추가 형식은 후속 후보이며 자동 실행할 작업 목록이 아니다. 현재 문서 정리는 운영 기능이나 배포를 바꾸지 않았다.
