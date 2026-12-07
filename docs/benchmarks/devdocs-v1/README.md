# 개발 문서 구간 질의 검증

`queries.json`은 제품 실행 전에 부모가 고정한 명세이며 구현에서 변경하지 않는다.
벤치마크는 설정 조사 근거를 찾는지 측정하며 내용의 과학적 타당성이나 Firecrawl과의 기능 동등성을 인증하지 않는다.

보존 바이트 재현(네트워크 없음):

```text
python scripts/benchmark_devdocs.py --receipt tmp/web-app-expansion-20261206/baseline-docs/receipt.json --output tmp/web-app-expansion-20261206/H1/offline-benchmark
```

출력 폴더는 새 폴더여야 한다. 원래 receipt·raw·실패를 수정하지 않는다. 보존되지 않은 llms.txt·sitemap·env-vars는 명시적인 미보유 실패로 남기며 탐색 통과로 계산하지 않는다.
실제 소량 실행은 부모가 등록부의 공식 연결·robots·탐색·표본 질의를 확인한 뒤 `--live`를 명시하여 별도 출력에서 수행한다. 스크립트는 `.env`·운영 DB를 읽지 않는다.

각 모드·질의의 응답 원본과 시간, 실제 요청 수, 구절 재현, UTF-8 응답 크기, 출처 필드 존재를 기록한다. 출처 필드가 있어도 ETag/Last-Modified가 `null`이면 제공되지 않은 것이며 검증자 값이 있었다고 세지 않는다. C 모드는 같은 프로세스 캐시를 사용한다. 공식 문서·CLI 근거의 불일치는 원문을 대조하여 따로 보고한다.

합성 회귀는 `tests/test_devdocs.py`에서 정적 scope·robots 전달, Markdown 엄격 UTF-8과 원문 오프셋, sitemap/llms 한도, HTML 대체 경로, 검증자 보존, 캐시 무요청과 응답 예산을 검사한다. 합성 fixture는 실제 벤더 문서의 현재 동작을 인증하지 않는다.
