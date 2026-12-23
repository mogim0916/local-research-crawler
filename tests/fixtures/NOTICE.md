# 회귀 fixture 출처

## 검색 의도·다의어 (2026-12-08)

`test_query_intent.py`와 `test_research_intent.py`의 사회/신체 운동·작품/장소·일반명사·비교/부정문·메타데이터/본문 불일치 자료는 직접 합성했다. 실제 사용자 검색 실패의 원문이나 작품 사실을 복제한 자료가 아니다. 개발에 쓰지 않은 별도 합성12질문·36문서와 제한된 네이티브 개발 표본은 로컬 `tmp/universal-crawler-20261208/`에 구별 보존하며 전체 웹의 의미 품질을 인증하지 않는다.

## 원전 후보 검색 (2026-12-07)

`test_primary_sources.py`와 `test_primary_archive.py`의 응답은 공식 API 문서의 필드 구조를 따라 직접 합성했다. 실제 책·필사본 원문을 복제한 fixture가 아니다. 접근·형식 근거는 [PRIMARY_SOURCE_APIS](../../docs/PRIMARY_SOURCE_APIS.md)에 있다. 실제 검색 응답·403·날짜 요청 실패와 수정 후 응답은 로컬 `tmp/search-improvement-20261207/live-primary/`, `live-archive/`에 구분 보존한다.

두 HTML 파일은 Federal Register 공개 문서에서 추출기 회귀 검증에 필요한
본문 구조를 보존한 자료다. 전체 웹페이지·자산·스크립트를 배포하지 않는다.
원문 SHA256은 각 파일 첫 주석에 있으며 fixture 파일 자체의 해시와 다르다.

| 파일 | 원문 식별자 | 포함 범위 |
| --- | --- | --- |
| `federal_register_2025_00636_excerpt.html` | [FR Doc. 2025-00636](https://www.federalregister.gov/d/2025-00636) | 선택한 preamble 필드, authority 문단 10개, 첫 복합 표, 별표 구조 2개, 서명과 끝부분 |
| `federal_register_2026_10779.html` | [FR Doc. 2026-10779](https://www.federalregister.gov/d/2026-10779) | 해당 저장본의 본문 fragment |

발췌와 HTML 정리는 테스트용이다. fixture의 텍스트를 최신 법령·정책 확인에
사용하지 않는다. 정부 문서 호스팅 여부만으로 인용된 제3자 자료의 권리까지
판단하지 않으며, 새 원문을 추가할 때는 해당 출처의 이용 조건을 따로 확인한다.

## 뉴스 피드 fixture (`news/`)

`news/` 아래 XML·HTML은 `news_monitor`의 RSS 2.0·Atom·RSS 1.0(RDF)·날짜 없는 한국어 RSS·피드가 아닌 HTML 응답
처리를 시험하려고 직접 합성한 자료다. 실제 언론사의 기사 제목·본문·피드를 복사하지 않았고 `example` 도메인과
가상 문구만 쓴다. 서술 내용은 사실이 아니며 실제 매체의 형식 차이(추적 파라미터, 상대 링크, 채널 날짜만 있는 피드,
HTML 요약 속 script)를 재현하는 용도로만 사용한다.

## 학술 API 응답 fixture (`scholarly_apis/`)

Semantic Scholar·ERIC·KCI provider 시험용이다. 본문·제목·초록은 모두 합성한 문구이며 실제 논문이나
저자의 텍스트를 복사하지 않았다. 응답 구조와 오류 형식은 2026-12-03에 실제 호출·공식 명세로 확인했다.

| 파일 | 형식 근거 |
| --- | --- |
| `semantic_scholar_search.json`, `semantic_scholar_paper.json` | 필드 구성은 실제 `GET /graph/v1/paper/DOI:...` 응답(200)과 공식 swagger로 확인. 값은 합성 |
| `semantic_scholar_429.json` | 키 없는 검색에서 받은 실제 HTTP 429 본문 그대로 |
| `eric_search.json` | `api.ies.ed.gov/eric/` 실제 응답의 필드명과 HTML 엔티티(`&quot;`, `&apos;`) 이스케이프 형태. 값은 합성 |
| `eric_syntax_error.json` | 괄호가 닫히지 않은 질의에 대한 실제 응답(HTTP 200, `error` 객체)을 줄인 것 |
| `kci_invalid_key.xml` | 미등록 키 요청에 대한 실제 응답(`key`는 REDACTED로 바꿈) |
| `kci_search.xml`, `kci_detail.xml`, `kci_empty.xml` | **키가 없어 성공 응답을 직접 받지 못했다.** KCI Open API 명세서(`openDataView.kci` 번호 1·21)의 요소·속성 이름으로 합성했으며 실제 응답과의 차이는 키 확보 후 확인해야 한다 |

KCI 데이터 이용허락은 저작자표시·비영리다. 이 자료는 시험용이며 재배포 대상이 아니다.

### 2026-12-05 사용 평가 회귀

- `scholarly_apis/kci_no_data.xml`은 로컬 평가에서 관찰한 HTTP 200 `No Data` 응답의 XML 구조만 재현한 합성 자료다. `total`이 없는 빈 결과를 시험하며 질의는 합성어로 바꾸고 키 반향과 실제 논문 정보는 넣지 않았다. 실제 검색 수록 범위·관련도를 인증하지 않는다. 로컬 재현 근거는 `tmp/usability-fixes-20261205/F2/replay.json`에 있다.
- `test_usability_fulltext.py`의 Nature DOM은 DOI `10.1038/nbt.3127`의 보존 HTML 구조를 최소화해 합성했다(원 HTML SHA256 `f4fc87ae3cca95b51dc0422d816bee18e0b3e09515e3e2e2125ed6099878dc3a`). 템플릿 판정에 필요한 역할/선택자·canonical/DOI·미리보기 UI 문구를 유지하며 초록·인용·그림 캡션·논증 문단은 합성했다. 실제 논문 본문·그림·스크립트는 포함하지 않았다. 로컬 대조는 `tmp/usability-fixes-20261205/F1/nature-reclassification.json`에 보존한다.
- `scholarly_apis/pubmed_query_loss.json`은 2026-12-05 보존 ESearch 응답에서 질의 변환·누락어·날짜 필터의 구조를 줄인 자료다. 수백만 건의 전체 검색 결과가 아닌 질의 소실 신호만 재현하며 후속 EFetch 논문·OA 응답은 합성했다. 원문 SHA·필드 대조·변경 전후 호출 수는 `tmp/usability-fixes-20261205/F3/replay-receipt.json`에 있다. 실제 논문 본문이나 운영 키는 포함하지 않는다.
- `purdue_owl_revision_synthetic.html`은 [Purdue OWL 수업](https://owl.purdue.edu/owl/graduate_writing/thesis_and_dissertation/genre_analysis_reverse_outline.html)의 중첩 article·main·본문 구획 구조를 모방한 합성 HTML이다(원문 SHA256 `ec83ce0dc27cda35cfa11021618b77f41a0c683d4a794921c5ea0ad96c079ad3`). 원래 수업명·식별 속성 외 설명·메뉴·인쇄 문구·자료 링크는 합성했으며 원 수업 본문·PDF·영상·이미지·스크립트를 복사하지 않았다. 두 번째 URL/제목 지원은 합성 검사이며 실제자료 대조는 위 한 페이지에 한정한다. 근거는 `tmp/usability-fixes-20261205/F5/summary.json`에 있다.
- `test_pdf_legacy_encoding.py`는 기존 합성 Unicode PDF 생성기로 만든 CMap/문자열만 사용한다. `test_archive_split_diaeresis.py`의 문서도 합성했다. 실제 PDF는 커밋하지 않고 원문·추출·렌더 일부 대조와 해시를 `tmp/usability-fixes-20261205/F6/report.json`에 보존한다.

### 독립 검토 후 회귀 (2026-12-06)

- `test_independent_preservation_identity.py`의 Nature/논문 HTML·본문·DOI·리디렉션과 DB 이력은 합성 입력이다. 원문 DOI를 검사에 수동 주입하지 않고 실제 HTML 파서부터 검증한다. 다운로드한 새 원문 fixture는 포함하지 않는다. 독립 최초 실패는 `tmp/independent-review-20261206/astra/`, 수정 후 사본과 재현은 `tmp/independent-review-fixes-20261206/R1/`에 보존한다.
- `test_pubmed.py`의 ASTRA-04 두 사례와 추가 Boolean 구획·동의어·MeSH·필드·인용구·DOI·미지원 문법 검사는 합성 질의/응답이다. 실제 논문 본문·키는 포함하지 않는다. [공식 PubMed Help](https://pubmed.ncbi.nlm.nih.gov/help/#combining-search-terms-with-boolean-operators-and-or-not)의 왼쪽 우선·괄호 규칙을 2026-12-06에 확인했다. 최초 실패와 수정 후 재생·지원 범위는 `tmp/independent-review-fixes-20261206/R2/`에 있다.
- PDF NEL 회귀는 기존 `unicode_fixture` 생성기를 재사용한 합성 ToUnicode 입력이며 새 외부 fixture를 추가하지 않았다. 보존 프랑스어·수학 PDF의 문자열 불변 대조는 `tmp/independent-review-fixes-20261206/R3/`에 있다.
- 재검토 후 `test_pubmed.py`의 상대 날짜·필드 별칭·주제어/날짜 조합은 합성 질의와 응답이다. [공식 상대 날짜 문법](https://pubmed.ncbi.nlm.nih.gov/help/#searching-for-a-relative-date-range), `dp`/`pdat` 별칭과 발행일 필터를 2026-12-06에 확인해 비교용 주제어 구분에만 사용했다. 요청·날짜·translation은 재작성하지 않으며 최신 실검색을 인증하지 않는다. 최초 실패 사본·수정 후 replay·문서 근거는 `tmp/independent-review-fixes-20261206/R2-round2/`에 있다.
- `test_independent_bibliography_boundaries.py`는 합성 HTML과 생성 PDF로 새 서비스·만료·TTL 경로, 요청/최종 URL의 늦은 모호성, 실제 주입값만의 철회, 옛 제목 출처, FTS/수집시각 보존과 저장 실패 원자성을 확인한다. 새 다운로드 fixture는 없으며 최초 실패의 변경 없는 사본과 수정 후 기록은 `tmp/independent-review-fixes-20261206/R1-round2/`에 보존한다.
- 같은 검사의 추가 10개 사례는 거절된 과거 주장과 원문 DOI가 일치하는 후속 요청, 원문 ID의 모호성, 수정된 공급자 표시값의 비승격을 확인한다. 모두 합성이며 전후 재현은 `tmp/independent-review-fixes-20261206/R1-round3/`에 있다. 캐시 보완의 원 수집시각 유지와 TTL 0의 새 취득시각은 구분한다.

## 공식 오픈액세스 원문 API fixture (`fulltext_sources/`)

`fulltext_sources.py` 시험용이다. 제목·ID·라이선스 본문·식별자는 모두 합성했으며 실제 논문이나 저자의 텍스트를
복사하지 않았다. 응답 구조는 2026-12-03에 확인했다.

| 파일 | 형식 근거 |
| --- | --- |
| `springer_401.json` | 키 없는 `api.springernature.com/openaccess/jats` 호출의 실제 HTTP 401 본문 그대로 |
| `springer_oa_jats_hit.xml`, `springer_oa_jats_empty.xml` | **키가 없어 성공 응답을 직접 받지 못했다.** Springer Nature 개발자 문서(Open Access API·Full Text API 예시)의 `response/apiMessage/query/records` 봉투와 JATS `article` 구조로 합성했으며, `result` 요소와 DOI 위치(`article-id[@pub-id-type="doi"]`)는 추정이다. 키 확보 후 실제 응답과 대조해야 한다 |
| `core_search_hit.json`, `core_search_no_download.json`, `core_search_empty.json` | `api.core.ac.uk/v3/search/outputs/?q=doi:"..."` 실제 응답의 필드명(`downloadUrl`, `fulltextStatus`, `license`, `dataProvider`)과 `fulltextStatus: disabled`·빈 `downloadUrl` 사례를 따랐다. 값은 합성이며 `license` 값은 실제에서 `""`·`attached` 같은 비정규 문자열도 관찰됐다 |
| `osf_preprint.json`, `osf_file_pdf.json`, `osf_file_docx.json`, `osf_license.json`, `osf_404.json` | `api.osf.io/v2/preprints/`·`files/`·`licenses/`의 `?format=jsonapi` 실제 응답 구조를 줄인 것. ID·파일명·해시는 합성. `osf_404.json`은 오류 본문 형태만 흉내 낸 합성 |

OSF 다운로드 경로, Springer Nature 이용 조건(OA 콘텐츠는 해당 라이선스를 따름)과 CORE 약관 요약은
`fulltext_sources.py` 머리 주석에 출처와 함께 적었다. fixture는 시험용이며 재배포 대상이 아니다.

## 웹 앱·자료 확장 (2026-12-06)

- `devdocs/model-config.md`는 자체 작성한 합성 문서다. 실제 공식 문서 원문은 Git에 넣지 않고 로컬 검증 근거에 보존한다.

- `citations/records.json`, `expected.json`은 합성 메타데이터 10개와 세 형식의 기대 문자열 30개다. 실제 논문·개인정보·외부 본문은 포함하지 않는다. HAL·인용 그래프 API 검사 응답도 합성이다.
- 장문 PDF·EPUB·ZIP·원본 저장 검사의 문서와 `generate_synthetic_epub.py` 출력은 코드로 생성한 합성 자료다. 수치·부정어·코드·표·각주·ruby·MathML 보존을 검사한다.
- 데스크톱 검사는 임시 프로젝트·가짜 키·합성 보관함을 사용한다. `desktop/assets/app.ico`는 `scripts/make_app_icon.py`로 자체 생성한 문서·돋보기 그림이다.
- `test_devdocs_relevance.py`는 자체 작성한 검색 후보·본문으로 문법 단어와 명시한 식별자의 순위를 확인한다. 실제 공식 문서 HTML/Markdown은 로컬 대조에만 보존하며 이 fixture로 복제하지 않는다. 장문·인용 서비스 통합 검사와 `scripts/e2e_web_ui.py`의 PDF·EPUB·보관함·내보내기도 합성 자료다.
- R2 독립 검토의 `test_r2_document_regressions.py`, `test_r2_citation_conflicts.py`, `test_devdocs_cache_boundaries.py`도 생성 PDF/EPUB·합성 API/발견 응답만 쓴다. 실제 DOI-5 응답·이전 실패 로그는 로컬 `tmp/web-app-expansion-20261206/r2-capabilities/`에 보존하고 Git fixture에 복제하지 않았다. 빈 PDF 쪽은 원문 텍스트를 만들어 채우지 않으며 추출 완료와 텍스트 존재를 구분한다.
- `test_crawl_discovery_diagnostics.py`의 sitemap index·하위 URL·robots/timeout·상한 입력은 모두 합성이다. 기존 index 성공 경로와 진단 누락을 구분해 재현했으며 외부 사이트나 운영 보관함을 사용하지 않았다.
- `test_document_history_refresh.py`는 확장자 없는 합성 PDF→HTML 반복 갱신과 빈 쪽·메타데이터만 바뀐 재처리를 확인한다. 실제 서비스/격리 DB를 사용하며 원 함수의 변경 전 재생은 로컬에서 정확한 Git 소스와 함수 SHA를 보존했다. 창의 새 단위 추가와 실제 기존 본문 교체를 구별한다.

## 기관·한국 입학 자료 확장 (2026-12-08)

- `test_institutional_html.py`, `test_institutional_coverage.py`, `test_document_types.py`, `test_attachment_headers.py`, `test_hwpx.py`, `test_docc.py`, `test_site_search_interfaces.py`는 코드로 만든 HTML·ZIP/XML·DocC JSON·문서·가짜 HTTP 응답을 사용한다. 실제 기관 문서 원문·계정·학생 개인정보는 포함하지 않는다.
- 실제 교육·정책·입학 문서, HWPX·PDF, Apple DocC·Google Markdown 원본과 실패·대조 기록은 로컬 `tmp/institutional-coverage-20261208/`에 보존한다. 새 clone의 합성 검사 통과를 실제 자료 품질 통과로 간주하지 않는다.

- R2 회귀의 대형 EPUB·301쪽/장 문서·압축 크기 위조·Unicode HTML·긴 한글/HTML표 입력도 합성 자료다. 압축 안전 재현은 64KiB 입력으로 제한하며 GiB급/OOM 실행은 하지 않는다. 원문 캡처는 Git에 넣지 않는다.

## 범용 웹 탐구 확장 (2026-12-08)

- `test_wiki_extraction.py`, `test_structured_metadata.py`, `test_heritage_api.py`, `test_korean_matching.py`, `test_devdocs_generic_depth.py`, `test_robot_sitemap_hints.py`, `test_universal_research.py`, `test_research_web_interfaces.py`, `test_web_originals.py`는 직접 작성한 HTML·JSON·텍스트·가짜 HTTP/DOM·임시 보관함을 사용한다. 실제 계정·운영 보관함·게임/영화 전체 원문은 fixture에 포함하지 않는다.
- 실제 위키·게임 패치·작품 설명·공개 원기록·역사 텍스트와403/429/robots 실패는 `tmp/universal-crawler-20261208/`에 보존한다. 고정 평가 명세의 짧은 원문 구절·필드/셀 관찰과 전체 원본은 구별한다. 새 clone의 합성 통과를 외부 자료원 전체의 의미 품질 통과로 확대하지 않는다.

## Firecrawl v2 호환 표면 (`firecrawl_v2_surface.json`, 2026-12-23)

공개된 Firecrawl v2 API 설명과 공식 Python SDK `firecrawl-py` 4.63.0(MIT)이 실제로 보내는 요청에서 옵션 이름,
주소와 메서드 목록, SDK 요청 본문의 모양만 옮긴 자료다. 설명 문장, 예시 응답, 서버 코드는 넣지 않았다.
`test_api_v2.py`가 모든 옵션이 "적용·힌트·미지원" 중 하나로 분류되고 모든 주소가 응답하는지 확인할 때 쓴다.
