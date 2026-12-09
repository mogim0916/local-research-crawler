"use strict";
const $ = id => document.getElementById(id);
const results = $("results");
const sessionKey = "lrc-ui-session";
let token = sessionStorage.getItem(sessionKey);
let status = null;
let pending = 0;
let activePane = "web";
let appStopped = false;
let shutdownRequested = false;
let statusTimer = null;
const sources = [["crossref","Crossref"],["openalex","OpenAlex"],["semanticscholar","Semantic Scholar"],["arxiv","arXiv"],["pubmed","PubMed"],["europepmc","Europe PMC"],["eric","ERIC"],["kci","KCI"],["hal","HAL"]];
function node(tag, text, cls) { const e = document.createElement(tag); if (text !== undefined) e.textContent = String(text); if (cls) e.className = cls; return e; }
function clear(e) { e.replaceChildren(); }
function error(message) { if(appStopped)return;const e=$("error");e.textContent=String(message);e.hidden=false;e.tabIndex=-1;e.focus({preventScroll:true});e.scrollIntoView({block:"center"}); }
function switchPane(name) { if(appStopped)return;activePane = name; document.querySelectorAll(".pane").forEach(e => { e.hidden = e.id !== "pane-" + name; }); document.querySelectorAll("nav button").forEach(e => e.classList.toggle("selected", e.dataset.pane === name)); clear(results); $("error").hidden = true; }
function button(text, action, cls="secondary") { const e = node("button", text, cls); e.type = "button"; e.addEventListener("click", action); return e; }
function external(parent, raw) { try { const u = new URL(raw); if (!["https:","http:"].includes(u.protocol)) return; const a = node("a", "원문 사이트 · " + u.hostname, "source-link"); a.href = u.href; a.target = "_blank"; a.rel = "noopener noreferrer"; parent.append(a); } catch (_) {} }
function details(parent, label, value) { if (value === undefined || value === null) return; const d = node("details"); d.append(node("summary", label), node("pre", JSON.stringify(value, null, 2))); parent.append(d); }
function warning(parent, values) { if (!values) return; for (const text of (Array.isArray(values) ? values : [values]).slice(0,12)) parent.append(node("p", typeof text === "string" ? text : JSON.stringify(text), "warning")); }
async function api(op, args={}) {
  if (!token) throw new Error("앱 아이콘을 다시 눌러 연구실을 여세요.");
  pending++; $("activity").textContent = "자료를 확인하고 있습니다…"; $("error").hidden = true;
  try {
    let r;try{r=await fetch("/ui/api/" + encodeURIComponent(op), {method:"POST", headers:{"Content-Type":"application/json","X-LRC-Session":token}, body:JSON.stringify(args), credentials:"omit"});}catch(_){if(!appStopped)$("connection").textContent="연결 끊김";throw new Error("앱 서버에 연결할 수 없어요. 종료된 화면이라면 바탕화면·시작 메뉴의 앱 아이콘으로 다시 열어 주세요.");}
    const data = await r.json();
    if (!r.ok) { if (r.status === 401) { token = null; sessionStorage.removeItem(sessionKey); } throw new Error(data.error || "작업을 완료하지 못했습니다."); }
    return data;
  } finally { pending--; $("activity").textContent = pending ? "자료를 확인하고 있습니다…" : ""; }
}
async function run(op, args) { try { const data = await api(op,args); if(!appStopped)render(data,op,args); } catch (e) { error(e.message); } }
function optional(obj, key, value) { if (value !== "" && value !== null && value !== undefined) obj[key] = value; return obj; }
function intentArgs(prefix) { const a={};optional(a,"context",$(prefix+"-context").value.trim());for(const key of ["must_include","exclude_terms"]){const values=$(prefix+"-"+key.replaceAll("_","-")).value.split(/\r?\n/).map(v=>v.trim()).filter(Boolean);if(values.length)a[key]=values;}const kind=$(prefix+"-entity-type").value;if(kind&&kind!=="any")a.entity_type=kind;return a; }
function copiedIntentArgs(args) { const a={};for(const key of ["context","must_include","exclude_terms","entity_type"]){const value=args[key];if(value!==undefined)a[key]=Array.isArray(value)?[...value]:value;}return a; }
function number(id) { return $(id).value === "" ? null : Number($(id).value); }
function selectedId(item) { return (item.doi ? "doi:"+item.doi : null) || (item.identifiers?.doi ? "doi:"+item.identifiers.doi : null) || item.id || item.url || item.landing_url || item.fulltext_url; }
function graphId(item) { return item.identifiers?.openalex || (item.doi ? "doi:"+item.doi : null) || (item.identifiers?.doi ? "doi:"+item.identifiers.doi : null) || (/^(?:openalex:|https:\/\/openalex.org\/W|doi:10\.)/.test(item.id || "") ? item.id : null); }
function citationFormat() { return $("citation-format").value; }
function card(item, op) {
  const c = node("article", undefined, "result-card"); c.append(node("h3", item.title || item.name || item.url || item.id || "자료"));
  const meta = node("div", undefined, "meta");
  for (const text of [item.year || item.published_at, item.source_engine || item.source, item.language, item.status]) if (text) meta.append(node("span", text, "tag"));
  c.append(meta);
  const authors = item.authors || item.authors_display; if (authors) c.append(node("p", Array.isArray(authors) ? authors.join(" · ") : authors, "small"));
  if (item.abstract || item.snippet || item.description) c.append(node("p", String(item.abstract || item.snippet || item.description).slice(0,900), "abstract"));
  const url = item.url || item.landing_url || item.fulltext_url || item.scopes?.[0]; if (url) external(c,url);
  const actions = node("div", undefined, "actions"); const id = selectedId(item);
  const catalog = ["map_docs","list_sources","list_news_outlets"].includes(op);
  if (op === "map_docs") {
    if (item.scopes) actions.append(button("이 문서 범위 선택",()=>{$("docs-site").value=item.id;$("docs-root").value="";switchPane("docs");}));
    else if (url) actions.append(button("이 문서에서 질문 찾기",()=>run("query_docs",{...docScope(),...intentArgs("docs"),urls:[url],query:$("docs-query").value || item.title || "overview"})));
  } else if (!catalog && (url || id)) {
    const scholarly = ["search_literature","search_papers","resolve_paper","explore_citations"].includes(op);
    actions.append(button(op === "search_archive" ? "보관 본문 읽기" : "원문 읽기",()=>run(op === "search_archive" ? "read_archive" : scholarly ? "read_paper" : "scrape_url", op === "search_archive" ? {url} : scholarly ? {identifier:id} : {url})));
  }
  if (id && !["map_docs","list_sources","list_news_outlets"].includes(op)) {
    actions.append(button("인용 내보내기", () => run("export_citations", {items:[id],format:citationFormat()}), "quiet"));
    const seed=graphId(item);if (seed) actions.append(button("인용 탐색", () => run("explore_citations", {identifier:seed,direction:"both",limit:20}), "quiet"));
  }
  c.append(actions); details(c,"출처·접근 정보", {identifiers:item.identifiers, provenance:item.provenance, open_access:item.open_access, source_url:url}); return c;
}
function documentView(parent, value, wrapper, op, args) {
  parent.append(node("h2", value.title || "읽은 문서"));
  if (wrapper?.status) parent.append(node("p", "읽기 상태: " + wrapper.status, "small"));
  const coverage = value.coverage || wrapper?.coverage;
  if (coverage) parent.append(node("p", "추출 범위: " + (coverage.status === "complete" ? "전체 범위" : "일부 범위") + " · " + JSON.stringify(coverage), "warning"));
  warning(parent, value.warnings); if (value.quality?.body_usable === false) parent.append(node("p","추출 품질이 보류된 문서입니다. 원본을 대조하세요.","warning"));
  if (value.url || value.final_url) external(parent,value.final_url || value.url);
  if (value.markdown) parent.append(node("pre",value.markdown));
  const next = node("div",undefined,"actions"); const url = value.url || wrapper?.url;
  const range={};optional(range,"pages",value.page_window);optional(range,"chapters",value.chapter_window);
  const offset=value.next_offset ?? (value.truncated && value.markdown ? [...value.markdown].length : null);
  if (url && offset !== null) next.append(button("다음 본문 구간",()=>run("read_archive",{url,offset,...range})));
  const extract=(r)=>{if(url.startsWith("file:")){const name=op==="inbox_parse"?args.name:decodeURIComponent(new URL(url).pathname.split("/").pop());run("inbox_parse",{name,...r});}else run("parse_document",{url_or_path:url,...r});};
  for(const kind of ["pages","chapters"]){
    const missing=value["missing_"+kind];
    const requested=missing?.length ? (missing[0]===missing[missing.length-1]?String(missing[0]):missing[0]+"-"+missing[missing.length-1]) : value["next_extraction_"+kind] || (op!=="read_archive" ? value["next_"+kind] : null);
    if(url && requested)next.append(button((kind==="pages"?"PDF 쪽 추출 · ":"EPUB 장 추출 · ")+requested,()=>extract({[kind]:requested})));
  }
  if(url)next.append(button("인용 내보내기",()=>run("export_citations",{items:[wrapper?.paper?selectedId(wrapper.paper):url],format:citationFormat()}),"quiet"));
  parent.append(next); details(parent,"수집·구조·품질 정보",{original:value.original,coverage, page_window:value.page_window,chapter_window:value.chapter_window,fetched_at:value.fetched_at,bibliographic_link:value.bibliographic_link,quality:value.quality});
}
function intentNotice(data) {
  const d=data.intent_diagnostics;const ambiguous=d?.clarification_needed||(Array.isArray(data.warnings)&&data.warnings.includes("ambiguous_query_intent"));
  if(data.status==="needs_query_refinement")results.append(node("p","검색어가 길어 웹 검색을 시작하지 않았어요. 원하는 뜻과 핵심 개념을 유지해 더 짧게 적거나, 읽을 주소·사이트 범위를 지정해 주세요.","notice"));
  else if(ambiguous)results.append(node("p","질문이 여러 뜻으로 읽힐 수 있어요. 찾으려는 의미를 긍정 맥락이나 대상 유형에 덧붙여 주세요.","notice"));
  else if(data.status==="no_aligned_candidates")results.append(node("p","관련 구간으로 확인한 자료가 없었어요. 미확인 조각이나 남은 후보를 원문에서 살펴보세요. 핵심어는 유지하고 필요하면 질문을 더 구체적으로 적어 주세요.","notice"));
  else if(d?.alignment_confidence==="low")results.append(node("p","자료가 찾으려는 뜻과 맞는지 한 번 더 확인해 주세요. 필요하면 맥락이나 꼭 확인할 구절을 덧붙일 수 있어요.","notice"));
  if(data.truncated&&Array.isArray(data.warnings)&&data.warnings.includes("response_byte_limit"))results.append(node("p","응답 크기 한도(48 KiB)를 넘어 우선순위가 낮은 항목을 줄였어요. 남은 본문은 continue, read_archive 또는 scrape_url로 이어서 확인하세요.","notice"));
  if(data.status==="metadata_only")results.append(node("p","메타데이터만 관찰되었거나 허용되어 전체 본문은 가져오지 않았어요.","notice"));
  const handoff=data.caller_handoff||d?.caller_handoff;if(handoff){results.append(node("p","인용 전에 반환된 본문과 출처가 찾으려는 뜻에 맞는지 확인해 주세요. 자동 진단만으로 의미를 확인한 것은 아니에요.","notice"));if(Number.isInteger(handoff.unread_candidates_count)&&handoff.unread_candidates_count>0)results.append(node("p","아직 읽지 않은 후보가 "+handoff.unread_candidates_count+"개 있어요. 원문을 더 읽거나 사이트 안에서 질문을 이어갈 수 있어요.","small"));if(Number.isInteger(handoff.unverified_excerpts_count)&&handoff.unverified_excerpts_count>0)results.append(node("p","어휘 근거를 확인하지 못한 원문 조각이 "+handoff.unverified_excerpts_count+"개 있어요. 아래 접힘 안내에서 살펴보세요.","small"));if(Number.isInteger(handoff.unverified_excerpts_omitted_count)&&handoff.unverified_excerpts_omitted_count>0)results.append(node("p","표시 한도나 처리 제한으로 보여 드리지 못한 미확인 원문 조각이 "+handoff.unverified_excerpts_omitted_count+"개 있어요. 후보 주소에서 원문을 이어 확인해 주세요.","small"));details(results,"인용 전 확인할 사항",handoff);}
  if(d?.observed_senses?.length){const c=node("details");c.append(node("summary","뜻을 구분할 때 참고할 자료"),node("p","자료의 제목·기록 유형을 참고한 관찰이며, 질문의 뜻을 확정한 것은 아니에요.","small"));const kinds={film_tv:"영화·TV",game:"게임",book_comics:"책·만화",music:"음악",art_heritage:"미술·문화유산",place:"장소",person_org:"인물·단체",concept_event:"개념·사건",any:"구분되지 않은 유형"};for(const sense of d.observed_senses.slice(0,4)){const label=typeof sense.label==="string"&&sense.label.trim()?sense.label:typeof sense.title==="string"&&sense.title.trim()?sense.title:typeof sense.entity_type==="string"?"기록에 표시된 유형: "+(Object.hasOwn(kinds,sense.entity_type)?kinds[sense.entity_type]:sense.entity_type):null;if(label)c.append(node("p",label));}results.append(c);}
  details(results,"질문과 자료를 비교한 정보",d);details(results,"질문에 맞지 않아 제외한 자료",data.rejected_pages);
}
function unverifiedExcerpts(data,args) {
  if(!Array.isArray(data.unverified_excerpts))return;
  const allowed=["partial_term_only","metadata_only_match","short_compound_only","bare_meaning_unverified","partial_meaning_support","weak_nonadjacent_context"];
  const blocked=["missing_must_include","excluded_by_intent","topical_denial_conflict","unverified_bare_context"];
  const reasonLabels={short_compound_only:"짧은 어휘 접두·복합어만 일치",bare_meaning_unverified:"단독 키워드 문맥 미확인",partial_meaning_support:"질문 개념 일부만 확인됨",weak_nonadjacent_context:"질문 어휘가 떨어져 있음",partial_term_only:"일부 검색어만 본문에 존재",metadata_only_match:"제목·메타데이터만 일치"};
  const excerpts=data.unverified_excerpts.filter(e=>e&&!blocked.includes(e.reason)&&allowed.includes(e.reason)).slice(0,2);if(!excerpts.length)return;
  const box=node("details",undefined,"unverified-excerpts");box.append(node("summary","어휘 근거 미확인 · "+excerpts.length+"개"),node("p","이 원문 조각은 관련 구간으로 확인되지 않았어요. 실제 뜻과 질문의 관계를 추가로 확인하기 전에는 인용하지 마세요.","warning"));
  for(const e of excerpts){const c=node("article",undefined,"result-card");c.append(node("h3",e.title||e.url||"원문 조각"));external(c,e.url);c.append(node("pre",e.text||""));if(e.support_level==="weak_unverified")c.append(node("p","미확인 어휘 단서가 있지만 관련 구간으로 확정된 것은 아니에요. 뜻이 맞는지 원문을 읽고 확인해 주세요.","warning"));if(e.reason)c.append(node("p","보류 사유: "+(Object.hasOwn(reasonLabels,e.reason)?reasonLabels[e.reason]:e.reason),"small"));const saved=e.archive_saved===true;c.append(node("p",saved?"보관함에 저장된 자료예요.":e.archive_saved===false?"이번에 읽은 원문은 보관함에 저장하지 않았어요.":"이 응답에서는 보관 여부를 확인하지 못했어요.","small"));details(c,"원문 대조 정보",{url:e.url,char_range:e.char_range,content_sha256:e.content_sha256,raw_sha256:e.raw_sha256,archive_saved:e.archive_saved,support_level:e.support_level,semantic_truth_verified:e.semantic_truth_verified,reason:e.reason,omission_reason:e.omission_reason,weak_short_terms:e.weak_short_terms});let url=null;try{const u=new URL(e.url);if(["https:","http:"].includes(u.protocol))url=u.href;}catch(_){}const actions=node("div",undefined,"actions");if(url){actions.append(button("원문 더 읽고 확인",()=>run("scrape_url",{url})));if(saved){const offset=Array.isArray(e.char_range)&&Number.isInteger(e.char_range[1])&&e.char_range[1]>=0?e.char_range[1]:0;actions.append(button("보관 본문 이어 읽기",()=>run("read_archive",{url,offset})));}const query=args.query||data.query;if(typeof query==="string"&&query.trim())actions.append(button("이 사이트에서 더 찾기",()=>run("query_docs",{...copiedIntentArgs(args),query,root_url:new URL(url).origin+"/"})));}c.append(actions);box.append(c);}
  results.append(box);
}
function render(data, op, args={}) {
  clear(results); warning(results,Array.isArray(data.warnings)?data.warnings.filter(v=>!["ambiguous_query_intent","needs_query_refinement"].includes(v)):data.warnings);intentNotice(data);
  if (data.status && !["ok","read","cached","no_aligned_candidates","needs_query_refinement"].includes(data.status)) results.append(node("p","상태: "+data.status,"warning"));
  if (op === "export_citations" && data.content) {
    const ext = {bibtex:"bib",ris:"ris",csl_json:"json"}[data.format] || "txt";
    results.append(node("h2","인용 내보내기 · "+(data.exported ?? "")),node("pre",data.content));
    results.append(button("파일 내려받기",()=>{const u=URL.createObjectURL(new Blob([data.content],{type:data.mime_type || "text/plain"})); const a=node("a");a.href=u;a.download="citations."+ext;document.body.append(a);a.click();a.remove();setTimeout(()=>URL.revokeObjectURL(u),1000);}));
    details(results,"내보내기 판정",data.items); return;
  }
  if (data.sections) {
    for (const s of data.sections) { const c=node("article",undefined,"section-card");c.append(node("h2",Array.isArray(s.heading_path)?s.heading_path.join(" › "):s.title || "관련 구간")); external(c,s.url || s.source_url); c.append(node("pre",s.text || "")); if(s.truncated)c.append(node("p","이 구간은 표시 한도에서 잘렸습니다. 이어 읽기 정보를 확인하세요.","warning")); details(c,"구간 출처",s);results.append(c); }
    if (!data.sections.length&&data.status!=="needs_query_refinement") results.append(node("p","질문과 관련된 구간을 찾지 못했습니다. 표현이나 문서 범위를 바꿔 보세요.","empty"));
    unverifiedExcerpts(data,args);
    if (op === "research_web") {
      if (data.failed_urls?.length) { results.append(node("h2","읽지 못한 자료")); for (const failed of data.failed_urls) { const c=node("article",undefined,"result-card");external(c,failed.url);warning(c,failed.error || failed.reason || failed.status || "읽기 실패");details(c,"실패 정보",failed);results.append(c); } }
      if (data.candidates?.length) { results.append(node("h2","검색 후보 · 본문 확보와 별도"));for (const candidate of data.candidates) results.append(card(candidate,"search_web")); }
      details(results,"탐구 경로와 자료 신뢰",{routing:data.routing,content_trust:data.content_trust,status:data.status});
      details(results,"구조화 원문 정보",data.structured_metadata);
      details(results,"전체 품질 관찰",data.quality);
    }
    details(results,"탐색·수집 상태",{pages:data.pages,discovery:data.discovery,limits:data.limits,as_of:data.as_of,warnings:data.warnings}); return;
  }
  if (data.document || data.markdown || (op==="read_archive" && data.missing_pages?.length) || (op==="read_archive" && data.missing_chapters?.length)) { documentView(results,data.document || data,data,op,args); details(results,"읽기 시도와 판정",data.attempts); return; }
  if (data.references || data.cited_by) {
    for (const [key,label] of [["references","참고문헌"],["cited_by","피인용 문헌"]]) {const branch=data[key];if(!branch)continue;results.append(node("h2",label+" · 반환 "+(branch.returned??branch.results?.length??0)+" / 색인 보고 "+(branch.reported_count??"미확인")));warning(results,branch.warnings);for(const item of branch.results||[])results.append(card(item,op));}
    if(data.next_cursor)results.append(button("다음 인용 묶음",()=>run("explore_citations",{...args,identifier:args.identifier||graphId(data.seed)||data.seed?.id,direction:data.direction||"both",limit:data.limit_per_direction||20,cursor:data.next_cursor})));
    details(results,"인용 색인 범위",{status:data.status,seed:data.seed,next_cursor:data.next_cursor}); return;
  }
  const list = Array.isArray(data) ? data : data.results || data.entries || data.outlets || data.sources || data.sites;
  if (Array.isArray(list)) { for (const item of list) results.append(card(typeof item === "string"?{title:item}:item,op)); if (!list.length) results.append(node("p","조건에 맞는 결과가 없습니다. 자료원 상태도 함께 확인하세요.","empty")); }
  else results.append(node("pre",JSON.stringify(data,null,2)));
  details(results,"자료원·검색 진단", {status:data.status,sources:!Array.isArray(data.sources)?data.sources:undefined,routing:data.routing,match_diagnostics:data.match_diagnostics,discovery:data.discovery,truncated:data.truncated});
}
async function refreshStatus() {
  try { const nextStatus=await api("status");if(appStopped)return;status=nextStatus; $("connection").textContent=(status.status==="ready"?"준비됨 · v"+status.version:({preparing:"보관함 준비 중",starting:"시작 중",stopping:"보관함 저장·종료 중",archive_error:"준비 확인 필요",archive_pending:"저장·반납 확인 필요",stopped:"종료됨"}[status.status]||status.status)); clear($("banners")); for(const b of status.banners||[])$("banners").append(node("p",b,"notice"));
    if(status.archive_sync){
      const sync=status.archive_sync;
      $("banners").append(node("p",sync.message||"보관함 상태를 확인하고 있습니다.","notice"));
      if(Number.isInteger(sync.unpublished_original_count)&&sync.unpublished_original_count>0)$("banners").append(node("p",`수집 중 남은 미게시 임시 파일 ${sync.unpublished_original_count}개는 이 PC에 보존했어요. 보관함의 정상 원본과 구분하며 자동 삭제하거나 전송하지 않습니다.`,"notice"));
      if(Number.isFinite(sync.total)&&sync.total>0){const progress=node("progress");progress.max=sync.total;progress.value=sync.done||0;progress.setAttribute("aria-label","보관함 준비·저장 진행률");$("banners").append(progress,node("span",`${sync.done||0} / ${sync.total}`,"small"));}
      if(status.archive_error)$("banners").append(node("p",status.archive_error,"warning"));
      if(sync.conflict&&status.status==="preparing"){$("banners").append(node("p","두 보관함을 모두 보존했습니다. 사용할 자료를 선택하세요.","warning"));for(const [choice,label] of [["remote","원격 최신본으로 시작"],["local","이 PC 판본을 새 최신본으로 올리기"]])$("banners").append(button(label,async()=>{try{await api("archive_resolve",{choice});await refreshStatus();}catch(e){error(e.message);}}));}
      if(["preparing","stopping"].includes(status.status))$("banners").append(button("동기화 취소",async()=>{try{await api("archive_cancel");await refreshStatus();}catch(e){error(e.message);}}));
      document.querySelectorAll(".pane form button,.pane form input,.pane form select,.pane form textarea").forEach(e=>{e.disabled=status.status!=="ready";});webMode();
      $("shutdown").textContent=["archive_pending","archive_error"].includes(status.status)?"화면 닫고 복구 기록 보존":"앱 종료";
      if(status.status==="stopped"){showShutdown();return;}
    }
    $("connection-export-form").hidden = status.connection_transfer_available !== true;
    const c=$("status-card");clear(c);const d=node("dl");for(const [label,value] of [["앱 상태",({ready:"준비됨",starting:"시작 중",stopping:"종료 중",stopped:"종료됨"}[status.status]||status.status)],["앱 버전",status.version],["백엔드 연결",(status.backend_connected===false?"연결 재확인 필요":({owned_ephemeral:"앱 전용 서버",owned_8765:"앱이 시작한 원격 연결 서버",reused:"신원을 확인한 기존 서버"}[status.backend_mode]||status.backend_mode))],["UI 주소","127.0.0.1:"+status.ui_port],["백엔드 포트",status.backend_port],["원문 자바스크립트 렌더링",status.browser_rendering?"사용":"꺼짐"],["의미 재순위 (Decisions API)",status.openai_decisions?(status.openai_decisions_mode==="on"?"사용":"사용 (자동)"):(status.openai_decisions_mode==="off"?"꺼짐 (비활성 설정)":"꺼짐 (OpenAI 키 미설정)")],["터널 상태",status.tunnel_checked?(status.tunnel_ready?"앱 연결 준비됨":"연결 확인 필요"):"이 화면에서 확인하지 않음"],["컴퓨터 전환",status.shared_execution?"다른 PC로 옮기기 전에 이 앱을 종료하세요":"공유 연결 미설정"]])d.append(node("dt",label),node("dd",value));c.append(d);details(c,"자료원 키 설정 여부",status.keys_configured);
  } catch(e){if(!appStopped){$("connection").textContent=shutdownRequested?"종료 결과 미확인":"연결 확인 필요";error(shutdownRequested?"앱 연결이 닫혔습니다. 보관함 저장·권한 반납의 완료는 확인하지 못했습니다. 다음 실행에서 복구 상태를 확인하세요.":e.message);}}
  finally {if(status?.archive_sync&&!appStopped){clearTimeout(statusTimer);statusTimer=setTimeout(refreshStatus,500);}}
}
for(const [id,label] of sources){const l=node("label"),i=node("input");i.type="checkbox";i.value=id;l.append(i,document.createTextNode(label));$("source-options").append(l);}
document.querySelectorAll("nav button").forEach(b=>b.addEventListener("click",()=>switchPane(b.dataset.pane)));
$("research-form").addEventListener("submit",e=>{e.preventDefault();const args={query:$("research-query").value,discipline:$("research-discipline").value||"auto",limit:number("research-limit"),open_access_only:$("research-oa").checked};const chosen=[...$("source-options").querySelectorAll("input:checked")].map(i=>i.value);if(chosen.length)args.sources=chosen;optional(args,"year_from",number("research-from"));optional(args,"year_to",number("research-to"));run("search_literature",args);});
$("identifier-form").addEventListener("submit",e=>{e.preventDefault();const a={identifier:$("paper-identifier").value};optional(a,"pages",$("paper-pages").value);run("read_paper",a);});
function webMode(){const research=$("web-kind").value==="research_web";$("web-research-options").hidden=!research;$("web-research-options").querySelectorAll("input,textarea,select").forEach(e=>{e.disabled=!research||(status?.archive_sync&&status.status!=="ready");});$("web-limit-control").hidden=research;webSourceMode();$("web-query").maxLength=research?2000:$("web-kind").value==="search_filings"?200:$("web-kind").value==="search_news"?300:500;}
function webSourceMode(){const scoped=["web-urls","web-root","web-site"].some(id=>$(id).value.trim());const source=$("web-sources");source.disabled=$("web-kind").value!=="research_web"||scoped||Boolean(status?.archive_sync&&status.status!=="ready");source.title=scoped?"주소나 사이트 범위를 입력하면 그 범위에서 읽어요. 자료 경로는 검색할 때만 선택합니다.":"검색할 자료 경로를 선택하세요.";source.setAttribute("aria-description",source.title);}
for(const id of ["web-urls","web-root","web-site"])$(id).addEventListener("input",webSourceMode);
$("web-kind").addEventListener("change",webMode);webMode();
$("web-form").addEventListener("submit",e=>{e.preventDefault();const op=$("web-kind").value;const a={};a[op==="search_filings"?"company":"query"]=$("web-query").value;if(op==="research_web"){Object.assign(a,intentArgs("web"));a.max_pages=number("web-max-pages");a.max_sections=number("web-max-sections");a.max_chars_per_section=number("web-section-chars");a.ttl_hours=number("web-ttl");a.save_to_archive=$("web-archive").checked;a.include_candidates=$("web-candidates").checked;const urls=$("web-urls").value.split(/\r?\n/).map(v=>v.trim()).filter(Boolean);if(urls.length)a.urls=urls;optional(a,"root_url",$("web-root").value.trim());optional(a,"site",$("web-site").value.trim());if(!a.urls&&!a.root_url&&!a.site)a.sources=[$("web-sources").value];optional(a,"language",$("web-language").value);}else a.limit=number("web-limit");if(["research_web","search_web"].includes(op)){a.category=$("web-category").value;const domains=$("web-domains").value.split(",").map(v=>v.trim()).filter(Boolean);if(domains.length)a.domains=domains;}if(op==="search_news")a.fetch_body=false;run(op,a);});
$("list-sources").addEventListener("click",()=>run("list_sources",{}));$("list-news").addEventListener("click",()=>run("list_news_outlets",{}));
function docScope(){const a={};if($("docs-root").value)a.root_url=$("docs-root").value;else if($("docs-site").value)a.site=$("docs-site").value;return a;}
$("docs-form").addEventListener("submit",e=>{e.preventDefault();const a={...docScope(),...intentArgs("docs"),query:$("docs-query").value};const urls=$("docs-urls").value.split(/\r?\n/).map(s=>s.trim()).filter(Boolean);if(urls.length)a.urls=urls;run("query_docs",a);});
$("docs-map").addEventListener("click",()=>run("map_docs",{...docScope(),filter:$("docs-query").value,limit:100}));$("docs-registry").addEventListener("click",()=>run("map_docs",{}));
function rangeArgs(){const a={};optional(a,"pages",$("document-pages").value);optional(a,"chapters",$("document-chapters").value);return a;}
$("document-form").addEventListener("submit",e=>{e.preventDefault();if(!$("document-url").value){error("문서 URL을 입력하세요.");return;}run("parse_document",{url_or_path:$("document-url").value,...rangeArgs()});});
$("inbox-list").addEventListener("click",async()=>{try{const d=await api("inbox_list");clear($("inbox-files"));for(const name of d.files||[]){const o=node("option",name);o.value=name;$("inbox-files").append(o);}if(!d.files?.length)$("inbox-files").append(node("option","선택할 문서가 없습니다."));}catch(e){error(e.message);}});
$("inbox-parse").addEventListener("click",()=>run("inbox_parse",{name:$("inbox-files").value,...rangeArgs()}));$("inbox-open").addEventListener("click",()=>run("open_inbox",{}));
$("archive-form").addEventListener("submit",e=>{e.preventDefault();run("search_archive",{query:$("archive-query").value,limit:20});});
$("refresh-status").addEventListener("click",refreshStatus);$("open-logs").addEventListener("click",()=>run("open_logs",{}));
$("connection-export-form").addEventListener("submit",async e=>{e.preventDefault();const password=$("connection-password").value;$("connection-password").value="";try{const data=await api("connection_export",{password});const url=URL.createObjectURL(new Blob([data.activation],{type:"application/octet-stream"}));const a=document.createElement("a");a.href=url;a.download=data.filename;document.body.append(a);a.click();a.remove();setTimeout(()=>URL.revokeObjectURL(url),1000);}catch(err){error(err.message);}});
function showShutdown(){appStopped=true;$("connection").textContent="종료 요청됨";document.querySelectorAll(".pane").forEach(e=>{e.hidden=true;});document.querySelectorAll("button,input,select,textarea").forEach(e=>{e.disabled=true;});clear($("banners"));$("error").hidden=true;$("activity").hidden=true;clear(results);results.append(node("h1",status?.archive_error?"복구 기록을 보존하고 종료했어요":status?.archive_sync?"보관함 저장과 앱 종료를 마쳤어요":"앱 종료를 요청했어요"),node("p",status?.archive_error||"서버가 종료됩니다. 다시 사용하려면 바탕화면·시작 메뉴의 앱 아이콘으로 열어 주세요.","intro"));document.querySelector("main footer").textContent="이 탭은 닫아도 괜찮아요.";results.tabIndex=-1;results.focus({preventScroll:true});results.scrollIntoView({block:"start"});sessionStorage.removeItem(sessionKey);token=null;}
$("shutdown").addEventListener("click",async()=>{const message=status?.remote_connections_stop_with_app?"이 앱의 원격 연결도 종료될 수 있습니다. 앱을 종료할까요?":"앱 서버를 종료할까요?";if(!confirm(message))return;try{await api("shutdown",{confirm_remote_disconnect:status?.remote_connections_stop_with_app===true});if(status?.archive_sync){shutdownRequested=true;$("connection").textContent="보관함 저장·종료 중";await refreshStatus();}else showShutdown();}catch(e){error(e.message);}});
(async()=>{try{const url=new URL(location.href);const code=url.searchParams.get("b");if(code){url.searchParams.delete("b");history.replaceState(null,"",url.pathname+url.search);const r=await fetch("/ui/api/session",{method:"POST",headers:{"Content-Type":"application/json"},credentials:"omit",body:JSON.stringify({code})});const d=await r.json();if(!r.ok)throw new Error(d.error||"앱 시작 코드를 확인하세요.");token=d.session;sessionStorage.setItem(sessionKey,token);}await refreshStatus();}catch(e){$("connection").textContent="앱 아이콘으로 열기";error(e.message);}})();
