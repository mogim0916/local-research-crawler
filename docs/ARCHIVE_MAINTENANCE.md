# 보관함 유지보수

Windows PowerShell 7에서 이미 준비한 합성 DB나 검증용 복사본의 경로를 지정한다. 운영 DB에 적용하기 전 HTTP·STDIO 서버와 다른 보관함 작성 작업을 종료한다. 현재 버전의 서버는 보관함 옆 `.maintenance-lock` 파일을 사용하며, 실행 중인 서버가 있으면 색인 적용을 거부한다. 이전 버전의 서버는 이 파일을 사용하지 않으므로 종료 여부를 따로 확인한다. 이 파일은 프로세스가 보유한 SQLite 잠금이 기준이며, 파일이 남아 있어도 잠금이 유지되지는 않는다.

## 중간 일치 색인

SQLite 3.34 이상과 FTS5 trigram이 필요하다. 기본 검색 결과가 없을 때, 한글·한자·가나를 포함하고 모든 검색어가 세 글자 이상인 질의에 적용한다. `--apply`는 SQLite backup API로 만든 백업 경로와 보관 본문 해시를 출력한다. 색인을 제거하면 기본 검색과 저장 문서는 그대로 사용할 수 있다.

```powershell
$testArchive = 'C:\crawler-test\archive.sqlite'
python -m local_crawler archive reindex --db $testArchive
python -m local_crawler archive reindex --db $testArchive --apply
python -m local_crawler archive reindex --db $testArchive --remove --apply
```

## 메타데이터 변경 제안

보존 원문 경로와 해시가 있는 JSON을 넘긴다. `captures`의 각 항목에 `url`, `raw_path`(`--raw-root` 기준 상대 경로), `raw_sha256`을 넣는다. 확장자가 없는 파일은 `format`에 `html`, `pdf`, `docx`, `epub` 중 하나를 넣는다. 보관본의 `raw_sha256`과 원문 바이트가 일치할 때만 변경을 제안한다. `--apply`는 새 JSON 보고서를 만들며, 보관함은 읽기 전용이다. 보고서에는 바꿀 필드, 전후 값, 원문 근거와 미확인 이유가 들어간다.

```powershell
python -m local_crawler archive metadata-report --db $testArchive --manifest 'C:\crawler-test\captures.json' --raw-root 'C:\crawler-test\raw'
python -m local_crawler archive metadata-report --db $testArchive --manifest 'C:\crawler-test\captures.json' --raw-root 'C:\crawler-test\raw' --apply --output 'C:\crawler-test\metadata-review.json'
```

## 선택형 하이브리드 검색

기본값은 `CRAWLER_SEMANTIC=off`다. 선택 기능은 FastEmbed 0.7.4 계열(Apache-2.0)과 384차원 multilingual-e5-small 모델(MIT)을 사용한다. ONNX 및 토크나이저 파일은 약 487 MB다. 아래 모델 다운로드는 설치 시 한 번 직접 실행한다. 프로그램은 지정된 로컬 파일로만 임베딩한다. [FastEmbed](https://github.com/qdrant/fastembed/tree/v0.7.4) · [모델 카드](https://huggingface.co/intfloat/multilingual-e5-small)

```powershell
python -m pip install -e '.[semantic]'
$localModel = Join-Path $env:LOCALAPPDATA 'LocalCrawler/models/multilingual-e5-small'
hf download intfloat/multilingual-e5-small onnx/model.onnx config.json tokenizer.json tokenizer_config.json special_tokens_map.json --revision 614241f622f53c4eeff9890bdc4f31cfecc418b3 --local-dir $localModel
$env:CRAWLER_SEMANTIC = 'on'
$env:CRAWLER_SEMANTIC_MODEL = $localModel
python -m local_crawler archive embed --db $testArchive
python -m local_crawler archive embed --db $testArchive --apply
```

벡터는 보관 DB 옆 `archive-vectors.sqlite`에 URL·문자 시작 위치와 함께 들어간다. 다시 만들거나 제거할 때 기존 벡터 파일을 백업한다. 같은 보관함을 쓰는 서버에서 `search_archive(query, mode="hybrid")`를 호출하면 키워드·벡터 순위를 RRF로 합친다. 본문이 바뀐 벡터는 건너뛴다. 색인·모델이 없거나 기능이 꺼져 있으면 응답의 `notes`에 이유를 적고 키워드로 검색한다. 색인을 되돌릴 때는 아래 명령을 쓴다.

```powershell
python -m local_crawler archive embed --db $testArchive --remove --apply
```
