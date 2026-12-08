# 기관·공식 사이트 확장 요청 대조 — 2026-12-08

상태: **E89까지 범용 V1 WIP 전체4626pass/8skip·실23도구/desktop·wheel113 체크포인트, R15 집중 계획 진행 중이다.** 현재합성진단/선택설명평가/실MCP여정과의미전략최종완료는구별한다. R01~15·실패·보호경계를보존하고fresh최종삼자판정을미리완료로세지않는다.

| ID | 요청·보존 조건 | 상태 | 확인할 근거 |
| --- | --- | --- | --- |
| R01 | 검색 가능 범위를 실질적으로 확대 | 구현·제한검증/최종대기 | 새21개+기존2=23프로필·technology/policy/admissions·bounded하위탐색/seed예약·명시scope·한글NFC/infix/별칭. 재생29과제중24질의구간은의미성공률아님. |
| R02 | 검색 metadata와 구별되는 원문 크롤링 보강 | 구현·제한검증/최종대기 | 문서질의 PDF/DOCX/EPUB/HWPX·HTMLform·첨부filename·즉시이동/PDFjs/GoogleMarkdown/AppleDocC·원본보존. XML/ZIP/문서budget·binary거절 유지. raw원문대조범위와정확offset/hash를구별. |
| R03 | MIT·Stanford 등 교육기관 공식 자료 | 제한검증/최종대기 | OCW개요/과제·CS229/PDF본문 재생과제한HTML구절대조. 모든강좌·모든쪽/수식·전체교육기관성공아님. |
| R04 | OpenAI·Anthropic·Google·Microsoft·Microsoft Learn·Amazon·Nvidia·Apple·WebKit 등 공식 자료와 약관 찾기 | 제한검증/최종대기 | 각공식문서/정책profile·실제원문표본. NVIDIA metadata-only·약관수집허가아님·광고/계정/상업약관적용성구별·WebKit정책본문대조미확인. Google/Apple초기실패와후속보완보존. |
| R05 | 한국 대학 공식·입시 관련 사이트에서도 유용하게 작동 | 일부해결·잔여제한/최종대기 | SNU PDF·연세유효본문·MMU HWPX 제한추출, KU서울/세종범위분리+암호화PDF거절·KAIST정적모집요강구간0/JS·POST미해결·Adiga metadata-only. 학년도/전형/최신판미인증. |
| R06 | 입시정보·대학 예측의 자료 수집 목적과 예측 모델을 구별 | 요청 확인 | 합격 확률 모델·예측 정확도 인증을 요청하지 않았음을 유지하고 결과 주장을 제한. |
| R07 | 지정 Claude Code Opus 5.5/xhigh/Autocompact 1M 읽기 전용 계획·통합 검토 | 계획·첫검토 확인·후속필요 | E15계획65턴success·E39동일sessionresume실제Opus5.5/1M/ReadGlobGrep62턴success·P2 3건request_changes. 계획/완료/코드승인을구별. |
| R08 | 기록자 자체 audit·고정 패킷·직접 fresh GPT-6 Astra/Max 독립 최종 검토 전달 | 수행 확인·R2후속판정대기 | R1forknone/gpt-6-astra/max직접생성·타모델계획/결론미전달·4반례request_changes보존. E49~50 R2source326/QA100SHA직접일치·새중립기록작성·동일지정자식directfollowup전달완료. |
| R09 | Antigravity Gemini Neon/Extra High 세 번째 독립 검토 | 지정실제첫검토 확인·후속필요 | E17preflight와E39코드리뷰분리. actualgemini-4-neon-xhigh/xhigh·read_fileonly·SUCCESS/exit0/856.380초·P1 1/P2 5건request_changes. 다른모델대체없음·정적미실행을구별. |
| R10 | 재현·관련 검사·도구/전송 변경 시 smoke | 기관R3core QA/정확CI136 확인·새범위미검증 | E62 core전체4339/7skip·source328/QA126동일·전송/desktop22·Node25·wheel107동일. E66CI136양OS17단계성공·Ubuntu4224/122skip·실Windows3.12.10 4303/43skip·각경고6. CI134원실패보존·새범용기능검증으로대용안함. |
| R11 | 원문·증거·운영 환경·비밀값 보존 | 기록자 준수 | 기록자 세 파일만 수정, 금지 경로 미열람. 부모 수행 범위는 영수증으로 별도 대조. |
| R12 | 전체 목표·부분 구현·차단·미검증을 구별한 정직한 전달 | R1대조 확인·최종판정대기 | 24질의구간≠의미정확도,메뉴/null/암호화/metadata-only/KAIST미해결·학년도/캠퍼스/전형/개정판비인증·운영미반영을명시. 독립코드승인과전체지원완료분리. |
| R13 | 게임·서브컬처·대중문화·예술·역사까지 전방향 탐구, AI가 우리 크롤러를 자연스럽게 먼저 사용 | 범용V1 WIP검증·R15/최종판정대기 | research_web23도구·wiki/구조화/Met/텍스트·full4626/8skip·실전송/desktop23·wheel113·선택A8/B18설명평가/실MCP3질문5call을구별. 첫J2오류/회복과fixturegap보존·전체사이트/자연호스트선택/의미품질인증아님. |
| R14 | 새 범위의 상세 계획은 지정 Gemini Neon/Extra High가 맡고 이어 개발 | 지정상세계획완료·채택문서/개발시작확인 | E68actualgemini-4-neon-xhigh/xhigh/read_fileonly4턴SUCCESS·E70 `docs/plans/UNIVERSAL_CRAWLER_20261208.md` 상태채택/구현시작. 코드성공·최종삼자판정과별도. 새승인gate요청아님. |
| R15 | 지정 Gemini Neon/Extra High가 검색 의도·다의어 해결에 집중; ‘사회 운동→lat pulldown’ 경험과 문화 영역 우려 | 집중 계획 진행·현재 합성 진단 확인·구현/평가 대기 | E86은 full query의 wrong-first 가능성을 현재 fixture로 확인했으며 역사 live 복원은 아니다. 사회 쿼리 삭제는 관찰하지 않았다. E88의 계획 snapshot335는 uncommitted copy이며6b는parent다. 바른 운동/사회적 건강/부정 비교 양성과 학술/웹 경로를 구별한다. |

기관core의반례/수정/QA와새범용목표구현은다르다. 기존기관전수·입시최신적용성·KAIST JS/POST·암호화·NVIDIA/어디가본문제한은유지하고새R13의게임/문화/예술/역사탐구와실제에이전트첫사용목표도평가해야한다. 이미만든PR11은draft유지이며사용자의새범위요청을새PR생성이나ready/merge완료로채우지않는다. 최종삼자검토/직접Astra전달은새범위통합뒤진행한다.

## 삼자 첫 검토의 중복 통합 대장

세첫판정은모두완료뒤통합했다. Claude(C) P2 3건, Astra(A) P2 4건, Gemini(G) P1 1/P2 5건으로원판정13개다. 일부원판정은여러하위문제를묶었으므로아래11개그룹은단순고유버그수/확정취약점수가아니다. C/G는정적검토·직접명령0, A는독립합성반례4개를실행했다. 원문은각`claude-review-r1/review.md`, `astra-independent-r1/INDEPENDENT_REVIEW.txt`, `gemini-review-r1/review.md`에보존한다.

| ID | 통합 대상·원 판정 | 현재 근거/상태 | 폐쇄 때 확인할 결과 |
| --- | --- | --- | --- |
| I01 | HWPX ZIP 읽기/중앙dir 예산; G P1-1 | E45안전64KiB재현으로선언100전65536inflate/CRC통과확인. 수정79pass/3SHA일치·101출력후거절/반환0·독립R2판정대기. GiBOOM실행아님. | memberdecoder clamp/실제누적40MiB·local/HTTP진입·EOCD/ZIP64/실제central할당선검사·stored/DEFLATE범위와회귀. |
| I02 | 문서 unsupported/parser limit 상태 오분류; C P2-1·G P3-5 | E51부모수정/회귀명·관련168pass·R2전체4314pass·독립폐쇄대기. | HWP/gzip/암호화HWPX/parserlimit의status/error_code일관성. |
| I03 | 기존허용2001entry EPUB router 거절; C P2-2·A F3·G P2-3a | A독립반례확인→E42소유3SHA/receipt98pass·기존입력재사용성공,통합/재검토대기. | EPUB할당10000/centraldir2MiB·각형식parser한도구별·공개URL서비스회귀. |
| I04 | admissions preset이예시대학만site제한; C P2-3 | E41diff/소유4SHA직접일치·85pass보고、E47실검색1회부산대metadata5건/별도PDF1취득92쪽103197자·정밀대조미실시,후속판정대기. | ac.kr/adiga/kcue범위·미등록부산대defaultREST/MCP·명시jinhakoverride/all상업검색보존·UI/scope_note일치후속판정. |
| I05 | 문서창덮어쓰기·stale해시·프로세스cache·원요청URL; A F1·G P2-2·C P3 | A원반례보존→E51부모수정/관련81pass·R2전체4314pass·독립폐쇄대기. | parse↔query양방향PDF/EPUB창병합·complete보존·현재본문SHA/offset·같은프로세스cache갱신·요청/최종URL별도. |
| I06 | 긴한국어문단infix/NFC발췌누락; A F2·G P2-4하위 | A원반례보존→E51부모수정/긴복합어NFC회귀/관련168pass·독립폐쇄대기. | 짧은/긴본문동일한정규화·부분일치·정확원문offset유지. |
| I07 | customcontainer HWPX URLroute거절; A F4·G P2-3b | A독립재현→E42수정/공개scrape/query회귀·통합/재검토대기. | container→book.hpf가공개URL에서제한파서로연결·악성root거절유지. |
| I08 | 빈/주석/UTF32 HTML ParserError·한글URL/anchordecode; G P2-1·C XHTML P3 | E43중간2SHA차이→E44 remove_comments추가수정설명·최신receipt3SHA일치/combined43pass·전체통합/R2판정대기. | binary선거절·빈본문정상실패·공통decode·ParserError포착·CP949/UTF32/한글링크원형·XHTML회귀·최종SHA연결. |
| I09 | BOM/공백prefix PDF binary오분류; G P2-3c | E42선행ASCII공백/BOM1KiB수정·공개경로회귀·통합/재검토대기. | 파서허용PDF와router일치·HTML속PDF문자오판정거절. |
| I10 | HTML표block절단/table_count0; G P2-4 | E51부모수정/nested/oversized/count회귀명·관련168pass·독립폐쇄대기. | nested/빈줄/긴표보호·codefence오탐방지·잘린표명시·실제반환count. |
| I11 | multi-scope seed HTTP redirect allowed_scopes누락; G P2-5 | E51부모수정/registeredcrossscope회귀명·관련168pass·독립폐쇄대기. | 등록scope사이redirect성공·밖scope차단·중복/예산보호유지. |
| I12 | inline-code HTML table리터럴을EOF표로오인; A R2-P2-1 | E54원반례보존→E59소유2SHA/188pass·R3수정후독립폐쇄대기. | inlinecode/comment리터럴과진짜표/펜스구별·원문offset/뒤heading보존. |
| I13 | 응답budget이반환본문의필수추출제한metadata삭제; A R2-P2-2 | E54 원반례 보존 → E59 section 연결 quality 수정/188pass, R3 독립 폐쇄 대기. | 응답상한내본문별최소품질/full_text/보류경고보존·해당본문/metadata함께절제. |
| I14 | CPython3.12.10 ZIP64extensible호환; 정확CI134 | E58privateview/격리module/84pass뒤E66실제Windows3.12.10 CI136전체통과로호환실패폐쇄확인. 통합코드최종리뷰는새범위뒤예정. | 원본SHA/검사상한보존·직접parser호환과publicrouter보수거절범위구별. |
| I15 | 입학별칭이복합질의의실제전형본문제외/표지로발췌; C R2-P2-2 | E56정적원지적보존→E59복합질의/phrasealias수정·188pass·R3독립폐쇄대기. | 단일별칭오탐억제와독립구체질의어일치보존·학년도만일치거절·원문offset회귀. |
| I16 | metadata_projection이입학관찰dict내용삭제/list타입변형; G R2-P2-1 | E57실보존QA원지적→E59listatomicprojection수정·188pass·R3독립폐쇄대기. | 학년도/전형text·field·char_range와list계약유지·예산내의미있는partial/provenance표시·실제관찰구조회귀. |

R1의11그룹은각R2검토가원지적제품폐쇄를확인했고R2새5추적그룹(I12~16)은미해결이다. AstraR2는원4건직접closed/새P2 2,ClaudeR2원3건closed/P2 3,GeminiR2원6건제품closed/P2 2로모두request_changes다. 3개의ZIP64반복/정적vs실재현/품질소실서로다른경로를구별한다. 세R2가완료한뒤통합을허용했으며P3·중단·실패·원snapshot을보존한다. 기록자는제품을수정하지않는다.
