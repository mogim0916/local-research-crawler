# 기관·공식 사이트 확장 독립 리뷰 인계 — 2026-12-08

상태: **게임·서브컬처·대중문화·예술·역사까지 전방향 탐구와 자연스러운 첫 사용을 위한 지정 Gemini 상세 계획을 채택해 구현 중이다.** 기관 R3 core6b3e02c는확장목표의최종승인제품이아니다. wiki/구조화순수helper관련검증과제품통합/범용실측은구별한다. PR11draft유지·추가PR/ready/merge/운영갱신미수행은부모보고다.

현재 R15 구현의 commit 동결을 준비한다. 개발 통합294검사와 개발 계약18/18은 독립 의미 평가가 아니다. 새 wheel은114runtime(query_intent·아이콘 포함) bytes일치/SHA `a76676020a8184caaef9a2eeec8f018291416b970795cd8d631766141546a400`를 확인했지만 전체 pytest는 아직 결과 대기다. sourcefreeze 뒤3조건holdout·가린의미판정·최종fresh삼자검토를 이어가며 지금은 기록HOLD/새Astra0을 유지한다.

그뒤 R15 전체4699pass/8skip/경고6/372.06초를 확인했다. 이후 observed_senses의 title/entity_type와 UI의 label 읽기 불일치를 보완 중이라는 부모 보고를 받았다. 전체4699와 위 wheel02는 JS 수정 전 근거다. 새 UI/Node·전송/desktop·wheel03·최종commit 정확CI를 따로 연결하며, 아직 최종fresh검토는 시작하지 않았다.

현재 범용 V1 WIP은 full4626pass/8skip/경고6/363.54초·실23도구전송/desktop·wheel113(app.ico포함) SHA `caa68290fdfa47a25d40308757257415e5a897a6d4ac757efb435d1a342932b5`로검증했다. R15전략구현전WIP commit이며최종승인제품이아니다. 원full01 4fail/4621pass와selftest수정을보존했다. 최종freshAstra는R15후실제freeze까지생성하지않는다.

V1 WIP commit은 `b7bf6644906670e5609b35b339400c8d3f041548`(43변경파일)이며HEAD/clean을기록자가확인했다. push/CI138(run47996896038)착수는부모보고·최종CI상태는아직미확정이다. R15계획도착뒤개발하고새통합QA/동결후최종삼자검토로이어간다. 별도heldout저자합성은현재작성중이며12×3단위/실평가결과를아직단정하지않는다.

이후 정확 [CI138](https://github.com/mogim0916/local-research-crawler/actions/runs/47996896038)의 두 OS17단계 성공을 jobs와 실제 로그로 확인했다. Windows4591pass/43skip/경고6/332.32초, Ubuntu4512pass/122skip/경고6/156.55초다. 이는 V1 근거이며 R15 개선 성공이 아니다. R15 첫 Gemini 호출은18분 print timeout/exit3로 미완료였고 같은 모델·대화·읽기 전용 설정으로 재개했다. 로컬 wrapper quoting 실패는 별도로 보존했다.

별도 holdout은12사례·36문서이며 저자 잠정 라벨을 독립 정답으로 단정하지 않는다. 새 judge에게는 저자 라벨 없이 inputs만 전달됐고, 부모·구현자·Gemini·기록자는 freeze 전 내용을 열지 않는 조건을 유지한다. 개발용 native probe와 이 holdout을 혼합하지 않는다. 새 fresh Astra의 첫 패킷은 최종 source freeze 뒤 실제 허용된 요청·코드·QA로만 작성한다.

R15 집중계획의 `tmp/universal-crawler-20261208/query-plan-r1/snapshot-binding.json`은335파일 uncommitted 범용통합코드를명시한다. native invocation의6b3e02c는parent/base일뿐범용코드를담은commit이아니다. 실제GeminiNeon/xhigh계획은진행중이며 `tmp/query-intent-diagnosis/REPORT.md`의현재합성wrong-first/작은예산독점반례와역사사용자사례를구별한다. 표면어블랙리스트는바른운동/건강/부정비교글을망가뜨릴수있어양성경계도평가한다.

최신 R15는 지정 Gemini Neon/Extra High에게 질의 의도·다의어 문제 해결을 우선 집중시키라는 요청이다. ‘사회 운동’에서 lat pulldown 같은 운동기구 결과가 나온 경험은 사용자 보고이며 현재 재현/원인은 아직 확인하지 않았다. 단순 띄어쓰기 개선과 의미 구분을 혼동하지 않는다. 새 집중 계획·전략 구현·의미 양성/부정 평가 뒤 최종 삼자검토를 진행하며, **fresh 범용 Astra는 아직 생성하지 않았다. 첫 중립 목록은 R01~15**로 갱신한다. 옛 학술순위 미해결·기존 요청/보호경계는 유지한다.

R15 지정 계획은 첫 timeout 뒤 같은 Gemini 대화로 재개해05:57:27Z에 SUCCESS로 완료했다(이번 재개 벽시계143.031472초, 도구 호출0). 채택 계획에 개발 판단의 보완점을 분리해 적었고, optional context/must_include/exclude_terms/entity_type와 provider/site 구분의 API·UI 전달은138관련검사/6SHA로 확인했다. 핵심 정렬 통합·의미 평가·최종 검토는 아직 남아 있다. 인자 호환성을 동일 순위 보장이나 의미 정확도 인증으로 표현하지 않는다.

실제 J2 여정의 첫 `map_docs(site=met)` 오류→catalogue→Met `research_web` 회복은 부모 보고로 보존한다. 모든 질문이 첫 호출부터 성공한 것으로 바꾸지 않는다. 설명만 보는 한 judge의 8→18 선택평가와 실제 도구 호출/본문 근거는 따로 판단한다. 새 API provider와 등록 site profile을 구별하는 사용성도 최종 확인할 대상이다.

## 현재 범위와 다음 인계

기존기관/한국어/입학/원문보존/기록자/Astra직접인계·최종Claude+Astra+Gemini검토는유지한다. 새요청원문은SESSION_RECORD E63아래에보존했다. R13은비학술질문에서도범용검색→원문→정확구간/출처가실제로유용해에이전트의첫선택이되기쉽게하는목표이며호스트AI선택강제/전인터넷품질보장은아니다. R14에따라이번새설계는옛Claude계획이아닌실제지정Gemini상세계획을먼저받고개발한다. 별도사용자승인관문은요청하지않았다.

`universal-plan-r1/request.md`/invocation/actualinit을기록자가읽었다. actualgemini-4-neon-xhigh/xhigh·같은a960conversation·read_fileonly허용·계획snapshot `C:/Users/machu/crawler-review-20261208/universal-plan`/6b3e02c·MANIFEST SHA `08d1fef94564b24354d08d908f29295f140b9d79857f2e3234131b91b4a06bda`. 현재계획완료/새구현/승인은미확인이다. 최종삼자검토는새범위통합뒤로미뤘고**AstraR3는호출하지않았다.**

그뒤지정Gemini상세계획은actual같은모델/xhigh/read_fileonly·4턴SUCCESS로완료했다. `universal-plan-r1/plan.md`/invocation에8절계획·시작/종료벽시계421.751066초가있고provider duration4987.829를이번wall로세지않는다. root의채택상세계획파일과구체gap보완후개발할예정이며계획완료를새구현성공으로세지않는다. 범용정찰`tmp/universal-crawler-20261208/recon/`은우리도구6검색/8logical본문·Firecrawl0·오류/빈필터결과·차단·목록/본문차이·JSON제품거절·위키제한대조를보존한grounding이며전방향지원인증이아니다.

새범용구현의실제동결뒤에는기록자가**fresh GPT-6 Astra/Max/fork-none**을직접생성한다. 옛통합문맥이있는R1/R2자식은새목표첫검토에재사용하지않는다. 첫중립패킷에는요청R01~14·실제구현·고정소스·QA만주고Gemini새계획내용·다른범용첫판정·이실시간전체기록은보내지않는다. 현재는새agent생성0이며부모ready/freeze신호를기다린다. 지정Claude/Gemini통합검토와세첫판정의독립성을함께유지한다.

기관 R3 core의별도snapshot `C:/Users/machu/crawler-review-20261208/r3`/manifest SHA `c196e60b0e429f0f9c9c340a02216b9eebed9675935a59d22fc79943c3e17932`은source328/QA126SHA를직접재계산해불일치0이다. 전체4339pass/7skip/경고6/355.57초·Ruff/Node25/전송22/desktop22·wheel107runtime SHA `1cce3d9c92c49cc3474c409e1a3d91ffec9e2382410cc6f6f17b6c2c912bf50f`를확인했다. CI136Ubuntu성공/Windows대기는부모보고이며새범위의검증으로쓰지않는다.

추가3입학복합질의의3nonempty는사후어휘회귀다. 실제top2는표지+지역균형제목/연락처/양식이므로최선답·의미관련도·현재적용성성공으로세지않는다. MMU/Yonsei학년도/전형관찰list복구는응답계약복구다. 기존R1/R2실패·반례·판정·원snapshot과아래역사는모두보존한다.

그뒤정확core [CI136](https://github.com/mogim0916/local-research-crawler/actions/runs/47984883974)의양OS17단계success를실로그/jobs로직접확인했다. Ubuntu4224pass/122skip/경고6/146.71초·실WindowsPython3.12.10 4303pass/43skip/경고6/311.90초,Node25/전송22/desktop/wheel/cleanvenv모두성공이다. 따라서ZIP64 CI134원실패는실제구런타임에서도새코드로통과했다. 새범용확장은아직계획중이므로이CI를그성공근거로전용하지않는다.

현재 R3의 docs/HWPX 수정 소스를 동결해 새 전체QA/재생/패키지 검사를 진행한다. 기록자는188/84 관련검사·소유SHA를 확인했으며 새 전체·정확CI·후속판정은 아직 미확인이다. commit용 기록HOLD를 유지하고 새hash/패킷 신호 뒤 Astra/Max를 직접 후속 호출한다. 아래R2/R1패킷은 역사로 보존한다.

세 R2 후속은 모두 완료했다. Claude는 P2 3건, Astra는 P2 2건, Gemini는 P2 2건으로 모두 request_changes이며 원 R1 지적의 제품 폐쇄를 확인했다. R3 대상은 inline-table 리터럴·필수 추출 품질 보존·ZIP64 구런타임 호환·입학 복합질의·학년도/전형 metadata projection의 5개 추적 그룹이다. 개별 등급·중복·정적/실제 재현은 요청 대장에 분리했다. R3 작업트리 수정과 진행 중이었던 R2 불변 snapshot 검토를 구별한다.

R2전체4314pass/7skip/경고6/351.29초·source326+QA100SHA불일치0·Ruff/Node25/전송22/desktop22를기록자가확인했다. 수정후보재생29/24·보존110재사용·새네트워크0·offset/hash오류0이다. 추가비등록부산대검색1회metadata와별도PDF1취득(92쪽103197자/원본bytes확인·정밀대조미실시)을분리한다. R1증거를R2전체검증으로전용하지않는다.

삼자첫검토는ClaudeP2 3건·AstraP2 4건·GeminiP1 1/P2 5건이모두request_changes였고완료뒤통합을허용했다。[요청대조](REQUEST_COVERAGE.md)의11추적그룹은13복합/중복원판정과구별한다. HWPX압축문제는이후실제CPython3.12.16/64KiB안전반례로선언전초과inflate를확인했고새decoder101생산후거절/79검사로강화했다. GiB/OOM실행은하지않았으며원가설/실패/수정근거를모두보존한다.

## 현재 R2 패킷과 직접 후속 전달

- 제품 `59f1df8562726826e4278cc80e163dfe8f64e4e3`, 새snapshot `C:/Users/machu/crawler-review-20261208/r2`. `MANIFEST.json`, `revision-r2.diff`, `changes.diff`, `src/`, 변경tests, `QA/`를리뷰기준으로삼는다.
- `tmp/institutional-coverage-20261208/review-packet-r2/manifest.json` SHA `ea80c3d13f0a91f3697efced9e009fd95218b412323bf8e6b884970a9bdc685c`. 기록자직접재계산 source326/QA100모두일치·정규화차이18파일내용동일.
- 새중립기록 `tmp/institutional-coverage-20261208/astra-independent-r2/NEUTRAL_HANDOFF.md` SHA `ce9e2f2a3ec3be3dd8fc4bbd7b14736abd40bd61ad02813471c3d50e2afe3f69`. 요청12·실제경과·복합11그룹·안전HWPX실재현·새QA/미완만담았고다른R2판정은없다.
- 기록자가기존forknone/gpt-6-astra/max자식 `/root/institutional_recorder/astra_independent_r1`에직접followup_task했다. 같은모델설정·새r2snapshot·합성새짧은tmp만허용·제품/운영/외부금지를유지한다. 기존4반례폐쇄와새regression,code승인과사용자목표제한을구별하도록요청했다.
- 최종R2wheel107runtime SHA `6e73f39569b1e351221ce6e285b2783c0b80f15a6f1ac2e0e6618c46cee9b6c3`. `QA/qa/r2/`의전체/Ruff/Node/전송/desktop및 `QA/r2-docs/`168pass·`QA/r2-windows/`81pass로그를확인했다. 정확CI134/run47981052379는동결시진행중·R1CI132로대용하지않는다.

`archive.py`는부모승인하에writerlock내문서창metadata해시를좁게갱신했고학술검색메서드는변경하지않았다. 원문/자료/운영보존·metadata-only/암호화/KAIST/최신판제한은동일하다. 후속판정은아직미수신이다. 아래R1패킷은역사이며최신제품검증과구별한다.

패킷이후실제CI134를확인했다:Ubuntu4199pass/122skip/경고6/151.37초전단계성공,WindowsPython3.12.10의 `test_bounded_zip64_extensible_data_remains_supported` 1fail/4277pass/43skip/경고6/354.79초다. Windows후속단계는skip이며전체green이아니다. 실로그는`qa/r2/ci134-*`에보존했고이실제사실만Astra에추가전달했다. 로컬3.12.16통과와호환진단/향후수정은구별한다.

AstraR2최종은 `astra-independent-r2/INDEPENDENT_REVIEW.txt`(SHA `4c3a7e48ff10db965af932f92cc008b1d310c3687673197a9b1fa2660e121a6e`)/review.json/review_receipt.json에보존했다. 기존4반례는직접closed,새P2는inline-code `<table>`의EOF표오인·응답budget의HWPX필수추출제한metadata소실이다. 관련276pass/경고3·source321+QA100SHA오류0·외부/제품0,다른R2판정미열람을명시했다. 정확CI구런타임호환은open별도다. 두외부R2wrapper는result없이중단돼원stdout/관찰을보존했고동일지정모델/세션/읽기전용으로재개했다. 중단을코드판정완료나승인으로세지않는다.

부모는 별도 R2 snapshot을 그대로 보존하며 작업트리에서 R3 수정을 시작하도록 허용했다. 진행 중인 두 검토자는 계속 59f1df8을 검토하고 다른 R2 판정을 받지 않는다. R3 코드·검사·새 고정 패킷과 후속 판정은 따로 확인한다. 다음 패킷의 합성 EPUB generator 추가는 검토 하니스 누락 보완이며 제품 버그로 세지 않는다.

Gemini R2 완료의 실제 벽시계는04:03:21.143892→04:07:57.232709,276.088817초다. provider duration3933.30은이번attempt벽시계가아니며정확필드의미를단정하지않는다. 최종report/invocation은`gemini-review-r2-resume1/`,Claude는`claude-review-r2-resume1/`에보존했다. 같은지정모델/읽기전용·타R2결론미제공후각판정완료를구별한다.

## 첫 독립 검토에 전달할 범위

작업 경로는 `C:\Users\machu\로컬 크롤러 개발`, 초기 기준은 `e4d437e75ed0f53d7af0b2a5cb59bf977ffc1ad1`, 브랜치는 `feature/institutional-site-coverage-20261208`이다. `AGENTS.md`와 `docs/CURRENT_STATE.md`를 먼저 읽고 이번 고정 변경·실제 검사 근거를 별도로 판단한다. `.env`·`.tools`·`data`·inbox·운영 DB는 읽거나 변경하지 않는다.

사용자 목표는 검색 가능 범위와 원문 크롤링을 실질적으로 넓혀 MIT·Stanford 같은 교육기관, OpenAI·Anthropic·Google·Microsoft·Microsoft Learn·Amazon·Nvidia·Apple·WebKit 같은 공식 AI/개발 자료와 약관, 한국 대학 공식·입시 관련 사이트에서 유용하게 쓰는 것이다. 입시정보·대학 예측의 근거 수집 목적이며 합격 확률 모델 구현이나 예측 정확도 인증 요청은 아니다.

최종 구현 동결 신호 뒤 기록자가 GPT-6 Astra / Max를 `fork_turns="none"`, `model="gpt-6-astra"`, `reasoning_effort="max"`로 직접 생성했다. 작업자 ID는 `/root/institutional_recorder/astra_independent_r1`이다. 첫 전달에는 사용자 요청·고정 코드·독립 실행 근거만 넣고 다른 검토자의 계획·결론·지적은 넣지 않았다. 현재 원기록 대신 고정 snapshot만 읽도록 명시해 삼자 첫 검토 독립성을 보존했다. 생성/전달과 코드리뷰 완료/승인은 다르다.

## 고정 코드와 패킷

- 기준 `e4d437e75ed0f53d7af0b2a5cb59bf977ffc1ad1` → 고정 제품 `98c6c6fc6982e1b46016ee9fa8f88ddaf3f7a858`.
- 별도 snapshot: `C:/Users/machu/crawler-review-20261208/r1`의 `MANIFEST.json`, `changes.diff`, `src/`, 변경 `tests/`, 실행 스크립트와 `QA/`.
- 원 manifest: `tmp/institutional-coverage-20261208/review-packet-r1/manifest.json`, SHA256 `681ea9cee937aa5489adebe5edeeb5a4dc824b942c8de747eefd8ac050521d67`.
- 중립 실제작업기록: 부모추가허용으로기록자가작성·직접전달한 `tmp/institutional-coverage-20261208/astra-independent-r1/NEUTRAL_HANDOFF.md`, SHA `a2d7d917fab2fe181b43e3a839292f806411e815c7d4c322a08b77953b948ae6`. 요청12목록·초기재현→정찰→구현→실패/수정→고정QA·미완만담았고다른모델계획/리뷰결론/지적은미포함이다.
- 기록자가320파일의 snapshot·작업트리 SHA를 각각 직접 재계산해 불일치0을 확인했다. manifest의 CRLF→LF 정규화 차이 표시는18파일이다(초기 부모 설명10과 구별). snapshot은 실제 검사한 작업트리 bytes를 보존하며 내용 불일치가 아니다.
- 구현은23프로필(기존2+새21), 검색3분류/22도구, bounded 탐색과seed예약, 첨부/MIME/bytes/헤더분류, HTML form/JS diagnostics, Google 공식Markdown·Apple DocC, 문서질의 PDF/DOCX/EPUB/HWPX와 원본/offset/hash보존, 한글NFC/infix/입학별칭, HWPX bundle보존이다. 학술 ranking 변경과 예측모델 구현은 없다.

## 실제 검증과 한계

`tmp/institutional-coverage-20261208/qa/pytest-full-02.log`는 **4191 pass·7skip·경고6·342.62초**다. 첫 전체의4186pass/7skip/3fail은주입fetcher optionalheaders 호환문제로 보존하고 수정 후 최종검사와 구별한다. STDIO/루프백HTTP22도구·격리desktop22의receipt·Node25로그를 직접 읽었다. Ruff통과는 부모보고다. 최종 `qa/wheel-final-receipt.json`은106소스 bytes일치·제품commit일치·wheel SHA `8cecacce1d56be8521a96cbf66aa4c7db30159dca58706478a14d931d84936ca`를 확인한다. 옛 `wheel-receipt.json`은 호환fix 전이라 최종판으로 쓰지 않는다.

`replay-final-01/receipt.json`에서29과제 중24개가 질의어/명시별칭 일치구간을 반환했고 offset/hash불일치0이다. 보존응답122회 재사용·새logical fetch0·실행전후제품SHA동일을 직접 확인했다. 새웹접근·최신판·의미정확도24/29 인증이 아니다. 취득은 native01+추가02/03의116logical/40,691,999B와 기준선/별도조사를 분리한다. 내부robots/redirect hop은 logical계수에 포함하지 않는다.

원문대조는 HTML11표본31구절, SNUbaseline공지5셀, Poppler PDF표지/5일정/3제한구절, MMUHWPX3문단/5셀 등의 제한된 확인이다. 메뉴·null·0건·KAIST소개문을 모집요강 확보로 세지 않는다. NVIDIA/Adiga는 본문요청0 metadata-only, AjouHWPX/KU PDF는 암호화거절, KAIST 정적모집요강 질의구간0/JS·POST미해결이다. MMU HWPX는 limited/full_text:false이고 내장제목2024/본문2027불일치를 원형보존한다. 학년도·캠퍼스·전형·개정과 적용약관을 구분해야 하며 전체사이트·전체표/수식·과학적타당성·현재입시적용성은 미인증이다.

운영 설치판/서버/프로필/DB/원문·.env 미변경은 부모보고이고 기록자는 금지경로를 열지 않았다. 개발22도구와 운영21도구를 구별한다. 이번 코드 변경이 운영 재시작·Plugins Refresh·실제 원격 호출을 완료했다는 뜻은 아니다.

## 독립 검토 시작 문구

고정 snapshot 전달 뒤 정확 [CI132](https://github.com/mogim0916/local-research-crawler/actions/runs/47974316596)의 양OS각17단계success를 `qa/ci132-jobs.json`/두실로그로확인했다. Ubuntu4076pass/122skip/경고6/105.71초,Windows4155pass/43skip/경고6/382.95초·Lint·Node25·전송22·desktop·wheel/cleanvenv전단계성공이다. 최초패킷의CI진행중표시는당시정확한상태이며snapshot수정이나다른검토결론전달없이독립리뷰를계속한다.

> `C:/Users/machu/crawler-review-20261208/r1`의 AGENTS/CURRENT_STATE를 먼저 읽고 MANIFEST·changes.diff·src·변경tests·검증스크립트·독립QA만으로 고정98c6c6f를 검토해 주세요. 사용자 요청은 공식교육/개발/약관/한국입학자료의 검색과원문읽기확대이며 합격확률모델/정확도인증이 아닙니다. 운영/계정/비밀값·다른검토자의계획/결론·현재docs/reviews원기록은 열지마세요. P1/P2마다file:line·trigger·재현·영향·최소수정방향, 실제실행/미실행, code승인과사용자미완범위를 구별해 보고해 주세요. 합성독립재현만별도tmp에허용하고제품은수정하지마세요.

R1 자체 요청 audit의 기록-제품연결과 코드승인은다르다. Astra첫판정은 `astra-independent-r1/{INDEPENDENT_REVIEW.txt,review.json,probe_results.json,review_receipt.json}`의 **request_changes/P2 4건**이다. 구간추가후stale본문해시,긴한국어문단infix누락,기존2001entryEPUB회귀,custom-rootHWPX URLroute거절을독립재현했다. 최초관련294pass/1skip/2fail과Windows임시경로를분리한동일2사례2pass를보존했고source315SHA오류0·외부시도0·제품수정0이다. 자식은다른검토출력미열람을명시했고spawn설정gpt-6-astra/max/forknone과런타임별도조회불가를구별했다. 지정다른모델의실제코드리뷰완료/판정도확인전성공으로기록하지않으며타모델로대체하지않는다. 첫검토결론을아직끝나지않은검토자에게보내지않는다. 이후수정은새소스기준·새검증·후속패킷으로분리한다.
