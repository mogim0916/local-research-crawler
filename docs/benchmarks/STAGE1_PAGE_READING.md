# 1단계 페이지 읽기 비교: 방법

이 문서는 방법만 적습니다. 측정 결과는 아직 없습니다.

## 실행

```powershell
$env:PYTHONPATH = "src"
python scripts/bench_page_reading.py run --urls docs/benchmarks/stage1-page-reading/urls.tsv --out tmp/page-bench `
  --arms static,auto --browser-executable "C:\Program Files\Google\Chrome\Application\chrome.exe"
python scripts/bench_page_reading.py report --out tmp/page-bench --seed 1
```

- 입력은 `id, url, stratum, language, source` 머리글이 있는 UTF-8 TSV입니다. 잘못된 행이나 중복 id가 있으면 시작하지 않습니다.
- 같은 명령을 다시 실행하면 끝난 (id, 대상) 쌍은 건너뛰고 `not_attempted` 만 다시 시도합니다.
  실패 상태도 끝난 결과이므로, 다시 재려면 새 `--out` 폴더를 씁니다.
- 여러 번에 나눠 실행하려면 `--shard 1/4` 처럼 지정합니다. 호스트 단위로 나누므로 같은 호스트가 두 묶음에 들어가지 않습니다.
- 한 `--out` 폴더의 같은 묶음을 동시에 두 번 실행하지 않습니다(잠금 파일 없음).
- `.env` 는 읽지 않습니다. 임시 DB를 쓰고 원본 보관은 끕니다.

## 비교 대상

| 대상 | 내용 |
| --- | --- |
| `static`, `auto`, `dynamic` | `CrawlerService.scrape_url`, `ttl_hours=0`. 기본은 static 과 auto |
| `firecrawl-local` | `--firecrawl-local <실행 파일>`, `FIRECRAWL_CLOUD=off`. 경로가 없으면 건너뜀 |
| `firecrawl-cloud` | `--firecrawl-cloud --max-credits N` 과 환경 변수 `FIRECRAWL_API_KEY` 가 모두 필요 |

- `firecrawl-local` 의 호출 형식은 확인하지 못해 `scrape {url}` 로 가정했습니다. `--firecrawl-local-args` 로 바꿉니다.
  표준 출력이 `{`로 시작하면 JSON(`data.markdown`, `metadata.statusCode`)으로, 아니면 Markdown으로 읽습니다.
  비밀처럼 보이는 이름의 환경 변수는 넘기지 않고, 빈 작업 폴더에서 실행합니다. `.bat`/`.cmd` 는 받지 않습니다.
- 클라우드는 `proxy: basic`(스텔스 없음), `maxAge: 0`, `onlyMainContent: true`, PDF 최대 5쪽입니다.
  호출 전에 5크레딧을 예약하고 응답의 `creditsUsed` 로 정산합니다. 보고가 없으면 5를 그대로 셉니다.
  상한은 출력 폴더의 `credits-*.jsonl` 합계에 적용됩니다. 동시에 도는 묶음끼리는 서로의 새 지출을 보지 못하므로
  병렬 실행 때는 상한을 나눠 주거나 순서대로 실행합니다. 실제 청구액은 계정에서 확인합니다.

## 예의와 한계

- 모든 대상보다 먼저 공개 주소와 robots.txt 를 확인합니다. 거부되면 어떤 읽기 도구도 호출하지 않습니다.
- 호스트당 동시 1건, 호출 사이 최소 1.5초(`--interval`), 호스트당 URL 상한(`--max-per-host`, 기본 20),
  전체 동시 실행(`--concurrency`), URL·대상당 제한 시간(`--timeout`), 전체 예산(`--budget-seconds`), Ctrl+C.
- 브라우저의 하위 요청에는 이 간격이 적용되지 않습니다. 외부 Firecrawl 내부의 요청과 리디렉션은 통제하지 못합니다.
  다른 호스트로 리디렉션되면 내장 읽기는 수집기의 자체 간격을 따릅니다.
- 여러 번의 실행(shard) 사이에도 다른 호스트를 거친 리디렉션까지는 조율하지 않습니다.
- `seconds` 에는 수집기의 대기 시간과 `auto` 렌더 전 간격이 포함되므로 속도 비교에 쓰지 않습니다.
  대상 순서가 고정이라 원격 캐시 영향도 배제하지 못합니다.

## 상태

분모는 선택한 URL 전체이며, (URL, 대상)마다 상태는 하나입니다.

| 상태 | 뜻 |
| --- | --- |
| `ok` | 본문이 기준(`--thin-chars`, 공백 제외 200자) 이상. 정확성 판정 아님 |
| `thin` | 본문이 없거나 기준 미만(자리표시 문구 제외) |
| `robots_denied` | robots 거부, robots 확인 불가, 허용 범위를 넘는 Crawl-delay |
| `challenge` | 봇 확인·CAPTCHA 감지(풀거나 우회하지 않음) |
| `login` | HTTP 401, 또는 짧은 본문이 로그인 주소·안내인 경우 |
| `http_4xx`, `http_5xx` | 대상 서버의 오류 |
| `timeout`, `dns`, `tls` | 이름 그대로 |
| `network_error` | 연결 실패, 리디렉션 오류, 불완전 응답 |
| `refused` | 비공개 주소, 크기 한도 |
| `unsupported_type`, `parse_error`, `render_error` | 형식, 추출, 렌더링 실패 |
| `internal_error` | 예상 못 한 예외. 예외 종류와 발생 위치만 기록 |
| `not_attempted` | 호스트 상한, 시간 예산, 중단, 크레딧 상한, 클라우드 계정 거절 |

로그인과 challenge 판정, 유료 장벽은 휴리스틱의 한계가 있습니다. 유료 장벽은 따로 분류하지 않아 `ok` 나 `thin` 이 될 수 있습니다.
`auto` 에서 브라우저 재시도가 실패해 정적 결과를 유지하면 행의 `rendering` 이 `static` 입니다.

## 지표와 검토

- 글자, 단어(한자·가나는 글자 단위), 제목, 표, 링크, 링크 글 비율, 반복 줄, 대체 문자(U+FFFD), 남은 자리표시 문구.
- 상호 포함률: 한 대상의 문장 중 다른 대상에서 발견되는 비율. NFKC, Markdown 표기 제거, 공백·문장부호 무시(소수점 유지).
  8자 미만 문장은 제외합니다. 비교할 문장이 없으면 값이 없습니다. 둘 다 같은 잡음을 담아도 높게 나옵니다.
- 긴 본문은 앞부분만 셉니다(지표 200만 자, 포함률 50만 자·3,000문장).
- `report.json`, `report.md`: 전체·층·언어별 분모와 상태, 짝 비교 건수, 가장 크게 다른 페이지.
- `review/review.md`: 대상 이름을 가리고 순서를 `--seed` 로 섞은 본문 앞 4,000자. 정답표는 `review-key.json` 이므로
  검토를 마치기 전에는 열지 않습니다. 형식 차이로 대상이 짐작될 수는 있습니다.

## 저장물

본문은 `<out>/pages/<sha256>.md`, 검토 본문은 `<out>/review/` 에 두며 두 폴더는 스스로 Git에서 제외됩니다.
본문은 외부에서 온 신뢰할 수 없는 자료이며 저장소에 커밋하지 않습니다. 결과 행과 보고서에는 본문이 없습니다.

## 결과

판정과 수치는 [로드맵의 1단계](../ROADMAP.md#1단계)에 있습니다. 측정 코드는 `829ccbb`, 표본은 층화 1,000건, 측정일은 2026-12-23입니다.
`ok`는 HTML 표시와 링크 주소를 뺀 보이는 글자 수로 두 도구에 똑같이 판정했습니다.
