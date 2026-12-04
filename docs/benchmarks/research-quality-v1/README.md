# 연구 품질 벤치마크 v1 (2026-12-03)

학술 조사·연구 검색·과학 뉴스 모니터링에서 크롤러가 실제로 쓸 만한지 재기 위한 고정 과제와 결과다. 원문 본문은 저장하지 않았고, 서지 메타데이터·점수·판정만 둔다.

## 방법

- **과제(`spec/`)**: 8개 분과(심리·수학·컴퓨터과학·철학·교육·자연과학·사회과학·글쓰기/언어) 검토자가 측정 전에 고정했다. 분과마다 검색어 5개(영어 4·한국어 1)와 질의별 핵심 논문 2–4편(DOI는 Crossref/OpenAlex로 확인), 원문 확보 시험 12편(공개·그린 사본·폐쇄 혼합), 강의 페이지 3개다. `news.json`은 과학·학술 언론 30곳의 피드·robots·이용 조건 조사 결과다. `SHA256SUMS`로 측정 중 과제가 바뀌지 않았음을 확인했다.
- **실행**: `scripts/benchmark_research_quality.py run`으로 같은 과제를 각 코드 버전에 적용했다. 클라우드 샌드박스의 프록시를 거친 시험용 연결(DNS 고정 우회)이라 `http://` 링크와 일부 사이트 차단은 환경 제약이다. 두 버전이 같은 조건에서 측정됐다.
- **블라인드 판정**: `packets`가 버전별 상위 10개 결과를 섞고 불투명 ID를 붙인 뒤, 같은 분과 검토자가 0/1/2로 채점했다. `score`가 P@10·nDCG@10을 계산한다. 1차 묶음에서는 하니스 버그로 새 버전의 저자명이 글자 단위로 깨져 보여 버전 구별 단서가 될 수 있었다(관련성 판정은 제목·초록 위주). 3차 묶음에서는 고쳤다.
- **과적합 방지**: 구현 담당은 이 과제를 보지 않고 자체 개발 질의로 검증했다. 다만 2·3차 순위 조정은 이 과제의 집계 실패 양상(제목 단어 편중, 일반어 매칭)을 보고 설계했으므로 결과에 약한 낙관 편향이 있을 수 있다.

## 결과 요약

| 지표 | 기준선 `fa1eb3f` | 최종 |
| --- | --- | --- |
| 블라인드 nDCG@10 (전체 40질의) | 0.800 | **0.855** (`b9992e6`) |
| 블라인드 nDCG@10 영어 32질의 | 0.784 | **0.871** |
| 블라인드 nDCG@10 한국어 8질의 | **0.863** | 0.794 |
| 블라인드 P@10 | 0.873 | **0.895** |
| 핵심 논문 재현율@10 | 10.6% | **28.5%** |
| 중복 작품 비율 | 5.8% | **1.8%** |
| 검색 응답 토큰(추정) | 7,817 | **1,949** |
| 검색 지연 | 4.8초 | **2.6초** |
| 원문 확보(본문 5천 자 이상 또는 구조화 본문, 공개·그린 80편) | 54편(67.5%) | **56편(70.0%)** (`b9efaa2`) |
| 랜딩 페이지·초록을 원문으로 보고 | 4건 | **0건** |
| 확보 불가 16편을 읽었다고 보고 | 1건 | **0건** |
| 강의 페이지 | 24/24 | 24/24 |
| 뉴스 피드 정상 / 본문 추출 | 29/30 · 78% | 29/30 · 78% |

- 3차 조정(`424a89a`: 질의어 희소도 가중·arXiv 자동 추가)은 nDCG 0.849, 재현율 26.7%, 지연 4.0초로 2차보다 나쁘거나 같아 되돌렸다(`scorecard-rejected-round3-search-424a89a.md`).
- 한국어 질의 하락의 주원인은 KCI 키 없이 Crossref/OpenAlex의 큰 후보군을 단어 일치로 재정렬할 때 일반어("한국어", "표현", "원인", "논쟁")만 맞는 기록이 섞이는 것이다. 특히 한국어 컴퓨터과학 질의가 0.88→0.29로 떨어졌다. KCI 키가 있으면 한국어 질의는 KCI를 먼저 조회한다(미측정).
- Semantic Scholar는 키 없이 40질의 중 32회 요청 제한으로 실패했다. 키 사용 시 결과는 미측정이다.

## 재현

```text
python scripts/benchmark_research_quality.py run --spec docs/benchmarks/research-quality-v1/spec --out <출력> --label <이름> [--phases search,fulltext,pages,news] [--news-bodies all]
python scripts/benchmark_research_quality.py packets --spec ... --runs <출력>:<이름1>,<출력>:<이름2> --out <묶음>
python scripts/benchmark_research_quality.py score --packets <묶음> --judgments <판정> --out <점수>
```

실제 사이트에 수백 건을 요청하므로 운영 보관함과 다른 DB(`--out` 아래 `bench.db`)를 쓰고, 일반 설치 검사처럼 자주 실행하지 않는다.

## 같은 PC에서 기준선과 후보 측정

Wave 3을 병합하기 전에, Wave 0이 병합된 `main`을 기준선으로 쓴다. 기준선과 후보를 같은 PC·같은 날에 실행한다. 기준선과 후보 모두 같은 하니스의 핵심 문헌 저자 대조를 적용한다. 위 클라우드 수치는 참고값이다.

Windows PowerShell 7에서 **후보 브랜치의 저장소 폴더**를 열고 실행한다. 동일한 Python과 각 worktree의 `src`를 사용한다. 출력은 저장소 바깥에 모은다.

```powershell
$candidateRoot = (Get-Location).Path
$benchPython = (Resolve-Path -LiteralPath '.venv/Scripts/python.exe').Path
$benchRoot = Join-Path (Split-Path -Parent $candidateRoot) ('crawler-bench-' + (Get-Date -Format 'yyyyMMdd-HHmmss'))
$baselineRoot = "$benchRoot-base-worktree"
git fetch origin main
if ($LASTEXITCODE) { throw '기준 브랜치 가져오기 실패' }
git worktree add --detach "$baselineRoot" origin/main
if ($LASTEXITCODE) { throw '기준 worktree 만들기 실패' }

$benchSpecs = @(
    @{ Name = 'v1'; Path = 'docs/benchmarks/research-quality-v1/spec'; Flags = @() }
    @{ Name = 'history'; Path = 'docs/benchmarks/research-quality-v2-supplement/spec'; Flags = @('--lenient-counts') }
)
$benchEntrypoint = @'
from pathlib import Path
import runpy
import sys

sys.path.insert(0, str(Path("src").resolve()))
runpy.run_path("scripts/benchmark_research_quality.py", run_name="__main__")
'@
foreach ($benchRun in @(@{ Label = 'base'; Root = $baselineRoot }, @{ Label = 'cand'; Root = $candidateRoot })) {
    Push-Location -LiteralPath $benchRun.Root
    # Wave 3 ranking rules run only with this setting; the baseline keeps them off.
    $env:CRAWLER_RANKING_V04 = if ($benchRun.Label -eq 'cand') { 'on' } else { 'off' }
    try {
        foreach ($benchSpec in $benchSpecs) {
            $benchFlags = $benchSpec.Flags
            $benchOut = Join-Path $benchRoot "$($benchRun.Label)-$($benchSpec.Name)"
            & $benchPython -c $benchEntrypoint run --spec $benchSpec.Path @benchFlags --out $benchOut --label $benchRun.Label --phases search
            if ($LASTEXITCODE) { throw "검색 측정 실패 ($($benchRun.Label), $($benchSpec.Name))" }
        }
    } finally {
        Pop-Location
        Remove-Item Env:CRAWLER_RANKING_V04 -ErrorAction SilentlyContinue
    }
}

foreach ($benchSpec in $benchSpecs) {
    $benchFlags = $benchSpec.Flags
    $baseOut = Join-Path $benchRoot "base-$($benchSpec.Name)"
    $candOut = Join-Path $benchRoot "cand-$($benchSpec.Name)"
    $packetOut = Join-Path $benchRoot "packets-$($benchSpec.Name)"
    & $benchPython scripts/benchmark_research_quality.py packets --spec $benchSpec.Path @benchFlags --runs "${baseOut}:base,${candOut}:cand" --out $packetOut
    if ($LASTEXITCODE) { throw "판정 묶음 생성 실패 ($($benchSpec.Name))" }
}
$benchRoot
```

구현에 참여하지 않은 세션에 `packets-v1`·`packets-history`의 질의 자료와 `reviewer_notes`를 건넨다. `mapping.json`, 버전 이름, 브랜치, 커밋은 판정을 마칠 때까지 채점 담당 세션에 건네지 않는다. 완성된 JSON 판정 파일은 각각 `judgments-v1`, `judgments-history`에 둔다.

```powershell
foreach ($benchName in @('v1', 'history')) {
    $packetOut = Join-Path $benchRoot "packets-$benchName"
    $judgmentDir = Join-Path $benchRoot "judgments-$benchName"
    $scoreOut = Join-Path $benchRoot "scores-$benchName"
    & $benchPython scripts/benchmark_research_quality.py score --packets $packetOut --judgments $judgmentDir --out $scoreOut
    if ($LASTEXITCODE) { throw "채점 실패 ($benchName)" }
}
```

Wave 3의 순위 규칙(숫자 전용 질의어 제외, 비논문 기록 제외, 서평 감점, 기초 문헌 기본 사용)은 `CRAWLER_RANKING_V04` 하나로 켜고 끈다. 같은 브랜치에서 `off`/`on`만 바꿔 비교해도 된다. 기초 문헌은 본 목록을 바꾸지 않으며 `scorecard`의 `mean_landmark_recall_with_foundational`로 따로 집계된다. 하위 항목 하나만 빼서 다시 재려면 해당 커밋(`W3-1..3`, `W3-4/W3-5`)을 되돌린 후보를 만든다.

판정 기준은 v1 nDCG@10 하락 0.01 이내, 보충 역사 과제의 무관 판정 비율 감소, 본 목록과 기초 문헌을 합친 핵심 문헌 재현율 증가, 평균 지연 증가 1초 이내다.
