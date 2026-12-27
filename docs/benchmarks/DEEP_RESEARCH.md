# 심층 조사 평가

[고정 자료](deep-research-v1.json)에는 한국어와 영어로 각각 20개씩 직접 작성한 질문과 합성 문서가 있다.
전체 40문항 중 32건은 검색으로 시작하고 8건은 지정한 주소만 읽는다. 27건은 여러 페이지의 근거가 필요하다.
필수 사실은 한국어 40개와 영어 41개다. 125개 주소 가운데 10개는 robots.txt가 차단한다.
UTF-8로 읽고 줄 끝을 LF로 통일한 SHA-256이 아래 값과 다르면 측정을 중단한다.

`c524e4186fac4e902d8c8903f3f9da87a0bf34527a9741165f148b9f087067e3`

## 실행

저장소 루트에서 프로젝트 개발 환경의 Python으로 실행한다. 결과 경로는 덮어쓴다.

```powershell
Remove-Item -LiteralPath Env:OPENAI_API_KEY -ErrorAction SilentlyContinue
$env:PYTHONPATH = (Join-Path (Get-Location).Path 'src')
$env:PYTHONUTF8 = '1'
python -B -m pytest -p no:cacheprovider -q tests/test_eval_deep_research.py
python -B scripts/eval_deep_research.py --mode evidence --output tmp/evidence.json
python -B scripts/eval_deep_research.py --mode model --output tmp/model.json
(Get-Content -Raw -Encoding UTF8 -LiteralPath tmp/evidence.json | ConvertFrom-Json).evidence.summary
(Get-Content -Raw -Encoding UTF8 -LiteralPath tmp/model.json | ConvertFrom-Json).model.direct
```

`--mode`를 생략하면 두 방식을 차례로 실행한다. 방식별로 `summary`는 전체, `direct`는 주소 지정 8건,
`cases`는 문항별 관찰값과 판정이다. 실행 오류·집계 누락·규칙 위반·미열람 인용이 있으면 종료 코드는 1이다.

## 확인하는 것

- 문항마다 임시 보관함과 서비스를 새로 만든다. 검색은 해당 문항의 제목·요약·주소만 반환한다.
  실제 수집기에 합성 DNS 응답, robots.txt, HTML과 일반 텍스트를 연결하고 외부 소켓과 DNS 조회를 막는다.
  브라우저, 외부 검색, 실제 모델을 사용하지 않는다. 문항당 한도는 검색 3회, 페이지 6개, 90초, 0달러다.
- `evidence`는 모델 없이 선별한 구간을 채점한다. 같은 주소의 필수 근거 문장이 온전히 들어 있어야
  해당 사실을 찾은 것으로 센다. `facts_found / facts`는 문항별로 중복을 뺀 사실 수의 비율,
  `passages_with_fact / passages`는 필수 사실을 하나 이상 포함하는 구간의 비율이다.
  `tasks_with_fact / tasks`는 사실을 하나 이상 찾은 문항의 비율이다.
- `model` 대역에는 실제 호출에 쓰는 입력만 전달한다. 질문과 단어가 가장 많이 겹치는 줄을 복사하고
  그 줄의 번호를 제출한다. 필수 사실 목록은 채점기만 읽는다. 이 경로는 계획·검색·선택·기록·판정·검토·작성과
  보관본 대조가 연결되는지 검사한다. `tasks_with_claim`과 `claims`는 문항 수와 주장 수다.
  대역의 승인으로 주장의 의미나 실제 모델의 정확성을 판정할 수 없다.
- 두 방식 모두 수집기가 실제로 요청하고 보관한 공개 본문 전체를 원문과 비교한다. 주소와 제목, 인용 허용 여부,
  SHA-256, 시작 포함·끝 제외 글자 범위를 확인하고 `read_archive_hint`를 재실행해 같은 문장을 읽는다.
  대역의 경우 답변의 각 문장과 출처 표시도 복사한 주장과 대조한다.
  `unread_citations`와 인용 집계 불가 문항 수 `unscored`는 모두 0이어야 한다.

이전 주소 지정 8건에서는 본문 요청 20회가 성공해도 열람으로 집계된 자료가 없었다.
문장 선별에서 후보를 얻어야 저장하는 순서였기 때문이다. 이제 공개 범위와 인용 제한을 검사한 뒤
질문과의 관련성을 판단하기 전에 저장한다. `direct.requests`와 `direct.archived`를 함께 확인한다.

이 평가는 고정 자료에서 근거에 도달하고 원문을 다시 열 수 있는지 보여 준다.
실제 웹의 검색 품질, 과학적 타당성, 모델의 답변 품질과 유료 서비스 비용은 별도로 확인해야 한다.

## 실제 웹 평가

[질문 40건](deep-research-live-v1.json)은 한국어 20건과 영어 20건이다. 문항마다 답에 꼭 들어가야 할 내용을 미리 적었고 모두 123가지다. 4건은 JSON Schema에 맞춘 값을, 2건은 지정한 주소만 읽은 답을 요구한다. 엔진을 조율하기 전에 써서 고정했다. UTF-8 파일의 SHA-256은 아래와 같다.

`8f4cf13643ce72b32a7aceee4d886f4f703ea5b45152c8b4c747ff146afd10d8`

웹과 검색 결과는 고정할 수 없으므로 다시 돌리면 수치가 조금 달라진다. 모델 요금이 들어 `--usd`로 하루 한도를 정한다.

```powershell
python scripts/eval_research_live.py run docs/benchmarks/deep-research-live-v1.json tmp/live/answers.jsonl --usd 5
python scripts/eval_research_live.py judge tmp/live/answers.jsonl tmp/live/verdicts.jsonl
python scripts/eval_research_live.py report tmp/live/verdicts.jsonl
```

- **읽지 않은 자료의 인용:** 답에 붙은 인용문을 이번 실행의 보관함에서 다시 찾는다. 글자 하나라도 다르면 `quotes_that_are_not_in_the_archive`에 나온다.
- **지지율:** 답을 쓰지 않은 다른 모델이 주장과 답의 문장을 하나씩 채점한다. 인용문과 보관본에서 그 앞뒤 600자, 페이지 제목과 날짜만 본다. 날짜·숫자·이름·조건 가운데 하나라도 근거에 없으면 `partly`이고 지지로 세지 않는다.
- **끝낸 비율:** 같은 모델이 필수 내용이 모두 들어 있고 다른 도구를 더 쓸 필요가 없는지 판단한다.

채점 모델도 틀릴 수 있다. 채점 모델과 별도로 Claude가 읽은 표본의 결과를 [로드맵](../ROADMAP.md#6단계)에 적는다.
