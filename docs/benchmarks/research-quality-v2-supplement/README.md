# 연구 품질 벤치마크 v2 보충 명세

`spec/history.json`은 독립 저자(Claude)가 작성한 역사 분야 과제다. 구현 세션에서 수정하지 않는다. `spec/SHA256SUMS`는 받은 원본의 SHA-256을 기록한다.

역사 검색 질의 5개(영어 4개, 중국어 1개), 원문·학습 페이지 과제, 장문 문서 2개를 담는다. 역사 명세를 실행하거나 판정 묶음을 만들 때는 `--lenient-counts`를 쓴다. [같은 PC 측정 절차](../research-quality-v1/README.md#같은-pc에서-기준선과-후보-측정)

`--phases longdoc`는 DOI·URL의 각 쪽 범위를 별도 결과에 기록한다. 상태·쪽수·실제 범위·시간·문자 수와 응답의 잘림 여부(`response_truncated`)를 기록한다. 마지막 쪽 제목은 응답의 문서 URL로 찾은 보관함 전체 본문에서 확인한다. 보관 레코드가 없으면 제목 확인 값은 `null`이다. Wave 2 전에는 기존 `read_paper`가 `pages` 인자를 받지 않아 해당 창이 실패로 기록된다. 로컬 수용 시험용 합성 창은 `skipped_synthetic`으로 집계한다.
