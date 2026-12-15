"use strict";
const $ = id => document.getElementById(id);
const results = $("results");
const pdfHold = "pdf_visual_fidelity_unverified";
const sessionKey = "lrc-ui-session";
let token = sessionStorage.getItem(sessionKey);
let status = null;
let pending = 0;
let activePane = "web";
let appStopped = false;
let shutdownRequested = false;
let statusTimer = null;
let renderSeq = 0;
let statusInFlight = false;
let lastBannerKey = null;
let lastStatusCardKey = null;
let lastFormDisabled = null;
const sources = [["crossref","Crossref"],["openalex","OpenAlex"],["semanticscholar","Semantic Scholar"],["arxiv","arXiv"],["pubmed","PubMed"],["europepmc","Europe PMC"],["eric","ERIC"],["kci","KCI"],["hal","HAL"]];
const catalogOps = new Set(["map_docs","list_sources","list_news_outlets"]);
const scholarlyOps = new Set(["search_literature","search_papers","resolve_paper","explore_citations"]);
const allowedUnverifiedReasons = new Set(["partial_term_only","metadata_only_match","short_compound_only","bare_meaning_unverified","partial_meaning_support","weak_nonadjacent_context"]);
const blockedUnverifiedReasons = new Set(["missing_must_include","excluded_by_intent","topical_denial_conflict","unverified_bare_context"]);
const silentStatuses = new Set(["ok","read","cached","no_aligned_candidates","needs_query_refinement"]);
const silentWarnings = new Set([pdfHold,"ambiguous_query_intent","needs_query_refinement"]);
const entityKindLabels = {film_tv:"영화·TV",game:"게임",book_comics:"책·만화",music:"음악",art_heritage:"미술·문화유산",place:"장소",person_org:"인물·단체",concept_event:"개념·사건",any:"구분되지 않은 유형"};
const unverifiedReasonLabels = {short_compound_only:"짧은 어휘 접두·복합어만 일치",bare_meaning_unverified:"단독 키워드 문맥 미확인",partial_meaning_support:"질문 개념 일부만 확인됨",weak_nonadjacent_context:"질문 어휘가 떨어져 있음",partial_term_only:"일부 검색어만 본문에 존재",metadata_only_match:"제목·메타데이터만 일치"};
function node(tag, text, cls) { const e = document.createElement(tag); if (text !== undefined) e.textContent = String(text); if (cls) e.className = cls; return e; }
function clear(e) { e.replaceChildren(); }
function error(message) { if(appStopped)return;const e=$("error");e.textContent=String(message);e.hidden=false;e.tabIndex=-1;e.focus({preventScroll:true});e.scrollIntoView({block:"center"}); }
function switchPane(name) { if(appStopped)return;renderSeq++;activePane = name; document.querySelectorAll(".pane").forEach(e => { e.hidden = e.id !== "pane-" + name; }); document.querySelectorAll("nav button").forEach(e => e.classList.toggle("selected", e.dataset.pane === name)); clear(results); $("error").hidden = true; }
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
async function run(op, args, selection) { const seq = ++renderSeq; try { const data = await api(op,args); if(!appStopped && seq === renderSeq)render(data,op,args,selection); } catch (e) { if(!appStopped && seq === renderSeq)error(e.message); } }
function optional(obj, key, value) { if (value !== "" && value !== null && value !== undefined) obj[key] = value; return obj; }
function intentArgs(prefix) { const a={};optional(a,"context",$(prefix+"-context").value.trim());for(const key of ["must_include","exclude_terms"]){const values=$(prefix+"-"+key.replaceAll("_","-")).value.split(/\r?\n/).map(v=>v.trim()).filter(Boolean);if(values.length)a[key]=values;}const kind=$(prefix+"-entity-type").value;if(kind&&kind!=="any")a.entity_type=kind;return a; }
function copiedIntentArgs(args) { const a={};for(const key of ["context","must_include","exclude_terms","entity_type"]){const value=args[key];if(value!==undefined)a[key]=Array.isArray(value)?[...value]:value;}return a; }
function number(id) { return $(id).value === "" ? null : Number($(id).value); }
function selectedId(item) { return (item.doi ? "doi:"+item.doi : null) || (item.identifiers?.doi ? "doi:"+item.identifiers.doi : null) || item.id || item.url || item.landing_url || item.fulltext_url; }
function graphId(item) { return item.identifiers?.openalex || (item.doi ? "doi:"+item.doi : null) || (item.identifiers?.doi ? "doi:"+item.identifiers.doi : null) || (/^(?:openalex:|https:\/\/openalex.org\/W|doi:10\.)/.test(item.id || "") ? item.id : null); }
function citationFormat() { return $("citation-format").value; }
function card(item, op) {
  const c = node("article", undefined, "result-card");
  const parts = [node("h3", item.title || item.name || item.url || item.id || "자료")];
  const sink = { append(...items) { parts.push(...items); } };
  const meta = node("div", undefined, "meta");
  const metaParts = [];
  for (const text of [item.year || item.published_at, item.source_engine || item.source, item.language, item.status]) if (text) metaParts.push(node("span", text, "tag"));
  if (metaParts.length) meta.append(...metaParts);
  parts.push(meta);
  const authors = item.authors || item.authors_display; if (authors) parts.push(node("p", Array.isArray(authors) ? authors.join(" · ") : authors, "small"));
  if (item.abstract || item.snippet || item.description) parts.push(node("p", String(item.abstract || item.snippet || item.description).slice(0,900), "abstract"));
  if (op === "search_archive" && item.excerpt_omission_reason === pdfHold) {
    parts.push(node("p", "PDF는 보관함에서 추출 텍스트를 읽을 수 있어요. 인용하기 전에는 원본 페이지를 확인해 주세요.", "notice"));
  }
  const url = item.url || item.landing_url || item.fulltext_url || item.scopes?.[0]; if (url) external(sink,url);
  const actions = node("div", undefined, "actions"); const actionParts = []; const id = selectedId(item);
  const catalog = catalogOps.has(op);
  if (op === "map_docs") {
    if (item.scopes) actionParts.push(button("이 문서 범위 선택",()=>{$("docs-site").value=item.id;$("docs-root").value="";switchPane("docs");}));
    else if (url) actionParts.push(button("이 문서에서 질문 찾기",()=>run("query_docs",{...docScope(),...intentArgs("docs"),urls:[url],query:$("docs-query").value || item.title || "overview"})));
  } else if (!catalog && (url || id)) {
    const scholarly = scholarlyOps.has(op);
    actionParts.push(button(op === "search_archive" ? "보관 본문 읽기" : "원문 읽기",()=>run(op === "search_archive" ? "read_archive" : scholarly ? "read_paper" : "scrape_url", op === "search_archive" ? {url} : scholarly ? {identifier:id} : {url})));
  }
  if (id && !catalog) {
    actionParts.push(button("인용 내보내기", () => run("export_citations", {items:[id],format:citationFormat()}), "quiet"));
    const seed=graphId(item);if (seed) actionParts.push(button("인용 탐색", () => run("explore_citations", {identifier:seed,direction:"both",limit:20}), "quiet"));
  }
  if (actionParts.length) actions.append(...actionParts);
  parts.push(actions); details(sink,"출처·접근 정보", {identifiers:item.identifiers, provenance:item.provenance, open_access:item.open_access, source_url:url});
  c.append(...parts); return c;
}
function archiveDigest(value) {
  return typeof value === "string" && /^[0-9a-f]{64}$/.test(value);
}
function quotationHeld(row) {
  const reasons = [pdfHold, "html_encoding_unverified", "legacy_html_visibility_unverified"];
  return row.quote_eligible === false || row.evidence_kind === "pdf_extracted_unverified" ||
    row.quality?.cache_source_revalidation || row.same_body_as_archive === false ||
    [row.section_omission_reason, row.quote_omission_reason, row.omission_reason].some(r => reasons.includes(r));
}
function archiveActions(actions, row, data, args, unverified = false) {
  const {url, read_archive_hint: hint, content_sha256: digest, char_range: span} = row;
  if (args.save_to_archive === false || row.archive_saved !== true || !publicDocumentUrl(url) ||
      quotationHeld(row) || !Array.isArray(span) || span.length !== 2) return;
  const [start, end] = span;
  if (!Number.isSafeInteger(start) || !Number.isSafeInteger(end) || start < 0 || end <= start) return;
  if (hint != null && typeof hint !== "object") return;
  const page = data.pages?.find(p => p.url === url);
  if (page && (page.archive_saved === false || quotationHeld(page) ||
      (page.content_sha256 && page.content_sha256 !== digest))) return;
  const total = page?.total_chars ?? row.total_chars;
  if (total !== undefined && (!Number.isSafeInteger(total) || end > total)) return;
  const following = row.continue;
  const continues = following && following.url === url && following.offset === end &&
    (!following.reader || following.reader === "read_archive");
  const canContinue = end !== total && (following ? continues : total > end);
  const pinned = hint && ("expected_content_sha256" in hint || "max_chars" in hint);
  if (pinned) {
    const limit = Math.max(100, end - start);
    if (hint.url !== url || hint.offset !== start || hint.max_chars !== limit || limit > 40000 ||
        !archiveDigest(digest) || hint.expected_content_sha256 !== digest ||
        typeof row.text !== "string" || [...row.text].length !== end - start) return;
    const request = {url, offset: start, max_chars: limit, expected_content_sha256: digest};
    const selection = {start, end, text: row.text, unverified};
    actions.append(button(unverified ? "미확인 조각 다시 읽기" : "보관 구간 다시 읽기",
      () => run("read_archive", request, selection)));
    if (canContinue) {
      actions.append(button("보관 본문 이어 읽기",
        () => run("read_archive", {url, offset: end, expected_content_sha256: digest})));
    }
  } else if (unverified && !hint && !page && total === undefined && !following) {
    // Older responses supplied only a continuation, never a reopening request.
    actions.append(button("보관 본문 이어 읽기", () => run("read_archive", {url, offset: end})));
  } else if (unverified && canContinue && hint?.url === url && hint.offset === end && archiveDigest(digest)) {
    actions.append(button("보관 본문 이어 읽기",
      () => run("read_archive", {url, offset: end, expected_content_sha256: digest})));
  }
}
function matchesSelection(value, args, selection) {
  if (args.expected_content_sha256 && value.content_sha256 !== args.expected_content_sha256) return false;
  if (!selection) return true;
  const {start, end, text} = selection;
  const offset = value.offset;
  if (quotationHeld(value) || offset !== args.offset || offset < start || offset >= end ||
      typeof value.markdown !== "string" || !value.markdown ||
      !Number.isSafeInteger(value.content_chars) || value.content_chars < end) return false;
  const chars = [...value.markdown];
  const stop = offset + chars.length;
  return (value.next_offset ?? value.content_chars) === stop &&
    chars.slice(0, end - offset).join("") === [...text].slice(offset - start, stop - start).join("");
}
function documentView(parent, value, wrapper, op, args, selection) {
  const parts = [];
  const sink = { append(...items) { parts.push(...items); } };
  const nextParts = [];
  parts.push(node("h2", value.title || "읽은 문서"));
  if (wrapper?.status) parts.push(node("p", "읽기 상태: " + wrapper.status, "small"));
  const coverage = value.coverage || wrapper?.coverage;
  if (coverage) parts.push(node("p", "추출 범위: " + (coverage.status === "complete" ? "전체 범위" : "일부 범위") + " · " + JSON.stringify(coverage), "warning"));
  warning(sink, value.warnings); if (value.quality?.body_usable === false) parts.push(node("p","추출 품질이 보류된 문서입니다. 원본을 대조하세요.","warning"));
  if (value.url || value.final_url) external(sink,value.final_url || value.url);
  if (value.extraction_status === "pdf_text_layer_unverified" && value.quote_eligible === false) {
    parts.push(node("p", "아래는 원본과 대조하지 않은 PDF 추출 텍스트예요. 인용하기 전에는 원본 페이지에서 문장, 표, 수식을 확인해 주세요.", "notice"));
  }
  const archived = op === "read_archive";
  const url = (archived && args.url) || value.url || wrapper?.url;
  const next = node("div",undefined,"actions");
  const range = {};
  if (archived && args.field != null) range.field = args.field;
  optional(range, "pages", archived ? args.pages : value.page_window);
  optional(range, "chapters", archived ? args.chapters : value.chapter_window);
  if (archiveDigest(value.content_sha256)) range.expected_content_sha256 = value.content_sha256;
  let body = value.value_json ?? value.markdown;
  let offset = value.next_offset;
  if (selection) {
    // A read has a 100-character minimum and may also stop early at 48 KiB.
    body = [...body].slice(0, selection.end - value.offset).join("");
    offset = value.offset + [...body].length;
    parts.push(node("p", "보관 추출문에서 다시 읽은 문자 범위 [" + value.offset + ", " + offset + ")", "small"));
    if (selection.unverified) parts.push(node("p", "관련성을 확인하지 않은 조각이에요. 인용 전에 원문을 대조해 주세요.", "warning"));
  } else if (offset === undefined && value.truncated && body) {
    offset = (value.offset || 0) + [...body].length;
  }
  if (body) parts.push(node("pre", body));
  if (url && Number.isSafeInteger(offset) && offset > (value.offset || 0) &&
      (value.content_chars === undefined || offset < value.content_chars)) {
    const request = {url, offset, ...range};
    if (selection && offset < selection.end) {
      request.max_chars = Math.max(100, selection.end - offset);
      nextParts.push(button("나머지 구간 다시 읽기", () => run("read_archive", request, selection)));
    } else {
      const label = selection ? "보관 본문 이어 읽기" : value.view === "field" ? "다음 필드 구간" : "다음 본문 구간";
      nextParts.push(button(label, () => run("read_archive", request)));
    }
  }
  const extract=(r)=>{if(url.startsWith("file:")){const name=op==="inbox_parse"?args.name:decodeURIComponent(new URL(url).pathname.split("/").pop());run("inbox_parse",{name,...r});}else run("parse_document",{url_or_path:url,...r});};
  for(const kind of ["pages","chapters"]){
    const missing=value["missing_"+kind];
    const requested=missing?.length ? (missing[0]===missing[missing.length-1]?String(missing[0]):missing[0]+"-"+missing[missing.length-1]) : value["next_extraction_"+kind] || (op!=="read_archive" ? value["next_"+kind] : null);
    if(url && requested)nextParts.push(button((kind==="pages"?"PDF 쪽 추출 · ":"EPUB 장 추출 · ")+requested,()=>extract({[kind]:requested})));
  }
  if(url && !selection?.unverified && !quotationHeld(value))nextParts.push(button("인용 내보내기",()=>run("export_citations",{items:[wrapper?.paper?selectedId(wrapper.paper):url],format:citationFormat()}),"quiet"));
  if (nextParts.length) next.append(...nextParts);
  parts.push(next); details(sink,"수집·구조·품질 정보",{original:value.original,coverage, content_sha256:value.content_sha256,page_window:value.page_window,chapter_window:value.chapter_window,fetched_at:value.fetched_at,bibliographic_link:value.bibliographic_link,quality:value.quality});
  parent.append(...parts);
}
function intentNotice(data, target=results) {
  const d=data.intent_diagnostics;const ambiguous=d?.clarification_needed||(Array.isArray(data.warnings)&&data.warnings.includes("ambiguous_query_intent"));
  if(data.status==="needs_query_refinement")target.append(node("p","검색어가 길어 웹 검색을 시작하지 않았어요. 원하는 뜻과 핵심 개념을 유지해 더 짧게 적거나, 읽을 주소·사이트 범위를 지정해 주세요.","notice"));
  else if(ambiguous)target.append(node("p","질문이 여러 뜻으로 읽힐 수 있어요. 찾으려는 의미를 긍정 맥락이나 대상 유형에 덧붙여 주세요.","notice"));
  else if(data.status==="no_aligned_candidates")target.append(node("p","관련 구간으로 확인한 자료가 없었어요. 미확인 조각이나 남은 후보를 원문에서 살펴보세요. 핵심어는 유지하고 필요하면 질문을 더 구체적으로 적어 주세요.","notice"));
  else if(d?.alignment_confidence==="low")target.append(node("p","자료가 찾으려는 뜻과 맞는지 한 번 더 확인해 주세요. 필요하면 맥락이나 꼭 확인할 구절을 덧붙일 수 있어요.","notice"));
  if(data.truncated&&Array.isArray(data.warnings)&&data.warnings.includes("response_byte_limit"))target.append(node("p","응답 크기 한도(48 KiB)를 넘어 우선순위가 낮은 항목을 줄였어요. 남은 본문은 continue, read_archive 또는 scrape_url로 이어서 확인하세요.","notice"));
  if(data.status==="metadata_only")target.append(node("p","메타데이터만 관찰되었거나 허용되어 전체 본문은 가져오지 않았어요.","notice"));
  const handoff=data.caller_handoff||d?.caller_handoff;if(handoff){target.append(node("p","인용 전에 반환된 본문과 출처가 찾으려는 뜻에 맞는지 확인해 주세요. 자동 진단만으로 의미를 확인한 것은 아니에요.","notice"));if(Number.isInteger(handoff.unread_candidates_count)&&handoff.unread_candidates_count>0)target.append(node("p","아직 읽지 않은 후보가 "+handoff.unread_candidates_count+"개 있어요. 접근 제한이나 중복으로 건너뛴 후보가 포함될 수 있어요.","small"));if(Number.isInteger(handoff.unverified_excerpts_count)&&handoff.unverified_excerpts_count>0)target.append(node("p","어휘 근거를 확인하지 못한 원문 조각이 "+handoff.unverified_excerpts_count+"개 있어요. 아래 접힘 안내에서 살펴보세요.","small"));if(Number.isInteger(handoff.unverified_excerpts_omitted_count)&&handoff.unverified_excerpts_omitted_count>0)target.append(node("p","표시 한도나 처리 제한으로 보여 드리지 못한 미확인 원문 조각이 "+handoff.unverified_excerpts_omitted_count+"개 있어요. 후보 주소에서 원문을 이어 확인해 주세요.","small"));details(target,"인용 전 확인할 사항",handoff);}
  if(d?.observed_senses?.length){const c=node("details");const cParts=[node("summary","뜻을 구분할 때 참고할 자료"),node("p","자료의 제목·기록 유형을 참고한 관찰이며, 질문의 뜻을 확정한 것은 아니에요.","small")];for(const sense of d.observed_senses.slice(0,4)){const label=typeof sense.label==="string"&&sense.label.trim()?sense.label:typeof sense.title==="string"&&sense.title.trim()?sense.title:typeof sense.entity_type==="string"?"기록에 표시된 유형: "+(Object.hasOwn(entityKindLabels,sense.entity_type)?entityKindLabels[sense.entity_type]:sense.entity_type):null;if(label)cParts.push(node("p",label));}c.append(...cParts);target.append(c);}
  details(target,"질문과 자료를 비교한 정보",d);details(target,"질문에 맞지 않아 제외한 자료",data.rejected_pages);
}
function publicDocumentUrl(raw) {
  try {
    const url = new URL(raw);
    if (["https:", "http:"].includes(url.protocol) && !url.username && !url.password) return url.href;
  } catch (_) {}
  return null;
}
function pdfReadNotice(data, target) {
  const pages = (data.pages || []).filter(page => page.section_omission_reason === pdfHold);
  const heldCandidates = (data.candidates || []).filter(candidate =>
    candidate.fetched === true && candidate.snippet_omission_reason === pdfHold);
  const warnings = Array.isArray(data.warnings) ? data.warnings : [];
  if (!pages.length && !heldCandidates.length && !warnings.includes(pdfHold)) return false;

  const box = node("section", undefined, "result-card");
  box.append(node("h2", "PDF 원문 확인 안내"),
    node("p", "PDF에서 추출한 텍스트는 원본 페이지와 대조해야 해서 자동 발췌를 보류했어요. 추출 텍스트로 내용을 찾아보고, 인용하기 전에는 원본 페이지를 확인해 주세요.", "notice"));
  const shown = new Set();
  for (const page of [...pages, ...heldCandidates]) {
    const hint = page.read_document_hint;
    const url = publicDocumentUrl(hint?.url_or_path || page.url);
    if (!url || shown.has(url)) continue;
    shown.add(url);
    const args = {url_or_path: url};
    optional(args, "pages", hint?.pages);
    const source = publicDocumentUrl(page.final_url || page.response_url) || url;
    const actions = node("div", undefined, "actions");
    if (page.title) actions.append(node("span", page.title));
    actions.append(button("PDF 추출 텍스트 읽기", () => run("parse_document", args)));
    external(actions, source);
    box.append(actions);
  }
  if (!shown.size) {
    box.append(button("문서 읽기 열기", () => switchPane("documents")));
  }
  target.append(box);
  return true;
}
function unverifiedExcerpts(data, args, target=results) {
  if(!Array.isArray(data.unverified_excerpts))return;
  const excerpts=data.unverified_excerpts.filter(e=>e&&!blockedUnverifiedReasons.has(e.reason)&&allowedUnverifiedReasons.has(e.reason)).slice(0,2);if(!excerpts.length)return;
  const box=node("details",undefined,"unverified-excerpts");
  const boxParts=[node("summary","어휘 근거 미확인 · "+excerpts.length+"개"),node("p","이 원문 조각은 관련 구간으로 확인되지 않았어요. 실제 뜻과 질문의 관계를 추가로 확인하기 전에는 인용하지 마세요.","warning")];
  for (const e of excerpts) {
    const c = node("article", undefined, "result-card");
    const cParts = [];
    const cSink = { append(...items) { cParts.push(...items); } };
    cParts.push(node("h3", e.title || e.url || "원문 조각"));
    external(cSink, e.url);
    cParts.push(node("pre", e.text || ""));
    if (e.support_level === "weak_unverified") cParts.push(node("p", "미확인 어휘 단서가 있지만 관련 구간으로 확정된 것은 아니에요. 뜻이 맞는지 원문을 읽고 확인해 주세요.", "warning"));
    if (e.reason) cParts.push(node("p", "보류 사유: " + (Object.hasOwn(unverifiedReasonLabels,e.reason) ? unverifiedReasonLabels[e.reason] : e.reason), "small"));
    cParts.push(node("p", e.archive_saved === true ? "보관함에 저장된 자료예요." : e.archive_saved === false ? "이번에 읽은 원문은 보관함에 저장하지 않았어요." : "이 응답에서는 보관 여부를 확인하지 못했어요.", "small"));
    details(cSink, "원문 대조 정보", {url:e.url, char_range:e.char_range, content_sha256:e.content_sha256,
      raw_sha256:e.raw_sha256, archive_saved:e.archive_saved, support_level:e.support_level,
      semantic_truth_verified:e.semantic_truth_verified, reason:e.reason, omission_reason:e.omission_reason,
      weak_short_terms:e.weak_short_terms});
    const url = publicDocumentUrl(e.url);
    const actions = node("div", undefined, "actions");
    const actionParts = [];
    const actionSink = { append(...items) { actionParts.push(...items); } };
    if (url) {
      actionParts.push(button("원문 더 읽고 확인", () => run("scrape_url", {url})));
      archiveActions(actionSink, e, data, args, true);
      const query = args.query || data.query;
      if (typeof query === "string" && query.trim()) {
        actionParts.push(button("이 사이트에서 더 찾기", () => run("query_docs", {...copiedIntentArgs(args), query, root_url:new URL(url).origin + "/"})));
      }
    }
    if (actionParts.length) actions.append(...actionParts);
    c.append(...cParts, actions);
    boxParts.push(c);
  }
  box.append(...boxParts);target.append(box);
}
function readSummary({limits, read_recovery}, target) {
  if (!limits) return;
  const counts = [];
  function count(label, value, cap, unit) {
    if (Number.isInteger(value)) counts.push(label + " " + value + (Number.isInteger(cap) ? "/" + cap : "") + unit);
  }
  count("읽기 시도", limits.candidate_reads, limits.read_attempt_limit, "회");
  count("문서 확보", limits.pages_read, limits.capture_page_limit, "건");
  count("추가 후보에서 확보", limits.recovered_page_count, null, "건");
  count("논리 요청", limits.logical_fetch_calls, limits.max_logical_fetch_calls, "회");
  if (!counts.length) return;
  target.append(node("p", counts.join(" · ")),
    node("p", "보관 자료 재사용 등으로 읽기 시도와 실제 통신 횟수는 다를 수 있어요. 확보한 문서에는 메타데이터만 있거나 인용을 보류한 자료도 포함돼요.", "small"));
  const stops = {
    page_selection_limit: "문서 수 한도", read_attempt_limit: "읽기 시도 한도",
    logical_request_limit: "논리 요청 한도", download_byte_limit: "다운로드 용량 한도",
    total_timeout: "시간 한도", candidate_pool_exhausted: "이번 범위에서 더 시도할 후보 없음",
  };
  const reason = read_recovery?.stop_reason;
  if (Object.hasOwn(stops, reason)) target.append(node("p", "읽기 종료 사유 · " + stops[reason], "small"));
  details(target, "후보별 읽기 기록", read_recovery);
}
function buildRenderNodes(sink, data, op, args, selection) {
  warning(sink,Array.isArray(data.warnings)?data.warnings.filter(v=>!silentWarnings.has(v)):data.warnings);intentNotice(data,sink);
  if (data.status && !silentStatuses.has(data.status)) sink.append(node("p","상태: "+data.status,"warning"));
  if (op === "export_citations" && data.content) {
    const ext = {bibtex:"bib",ris:"ris",csl_json:"json"}[data.format] || "txt";
    sink.append(node("h2","인용 내보내기 · "+(data.exported ?? "")),node("pre",data.content));
    sink.append(button("파일 내려받기",()=>{const u=URL.createObjectURL(new Blob([data.content],{type:data.mime_type || "text/plain"})); const a=node("a");a.href=u;a.download="citations."+ext;document.body.append(a);a.click();a.remove();setTimeout(()=>URL.revokeObjectURL(u),1000);}));
    details(sink,"내보내기 판정",data.items); return;
  }
  if (op === "research_web") readSummary(data, sink);
  if (data.sections) {
    for (const s of data.sections) {
      const c = node("article", undefined, "section-card");
      const cParts = [];
      const cSink = { append(...items) { cParts.push(...items); } };
      const {text, ...source} = s;
      cParts.push(node("h2", Array.isArray(s.heading_path) ? s.heading_path.join(" › ") : s.title || "관련 구간"));
      external(cSink, s.url || s.source_url);
      cParts.push(node("pre", text || ""));
      if (s.truncated) cParts.push(node("p", "이 구간은 일부만 표시됐어요. 구간 출처에서 범위를 확인해 주세요.", "warning"));
      const actions = node("div", undefined, "actions");
      const actionParts = [];
      archiveActions({ append(...items) { actionParts.push(...items); } }, s, data, args);
      if (actionParts.length) {
        actions.append(...actionParts);
        cParts.push(actions);
      }
      details(cSink, "구간 출처", source);
      c.append(...cParts);
      sink.append(c);
    }
    const hasPdfHold = pdfReadNotice(data, sink);
    if (!data.sections.length && !hasPdfHold && data.status !== "needs_query_refinement") sink.append(node("p","질문과 관련된 구간을 찾지 못했습니다. 표현이나 문서 범위를 바꿔 보세요.","empty"));
    unverifiedExcerpts(data,args,sink);
    if (op === "research_web") {
      const filteredPages=data.limits?.decision_section_filter_omitted_pages_count;
      if(Number.isInteger(filteredPages)&&filteredPages>0)sink.append(node("p","읽은 자료 "+filteredPages+"개에서 재순위 평가로 관련 구간 후보가 모두 제외됐어요. 필요한 자료는 원문을 열어 확인해 주세요.","notice"));
      if (data.failed_urls?.length) { sink.append(node("h2", hasPdfHold ? "읽기 또는 분석이 완료되지 않은 자료" : "읽지 못한 자료")); for (const failed of data.failed_urls) { const c=node("article",undefined,"result-card");const cParts=[];const cSink={append(...items){cParts.push(...items);}};external(cSink,failed.url);warning(cSink,failed.error || failed.reason || failed.status || "읽기 실패");details(cSink,"실패 정보",failed);c.append(...cParts);sink.append(c); } }
      if (data.candidates?.length) { sink.append(node("h2","검색 후보 · 본문 확보와 별도"));for (const candidate of data.candidates) sink.append(card(candidate,"search_web")); }
      details(sink,"탐구 경로와 자료 신뢰",{routing:data.routing,content_trust:data.content_trust,status:data.status});
      details(sink,"구조화 원문 정보",data.structured_metadata);
      details(sink,"전체 품질 관찰",data.quality);
    }
    details(sink,"탐색·수집 상태",{pages:data.pages,discovery:data.discovery,limits:data.limits,as_of:data.as_of,warnings:data.warnings}); return;
  }
  if (data.document || data.markdown || op === "read_archive") { documentView(sink,data.document || data,data,op,args,selection); details(sink,"읽기 시도와 판정",data.attempts); return; }
  if (data.references || data.cited_by) {
    for (const [key,label] of [["references","참고문헌"],["cited_by","피인용 문헌"]]) {const branch=data[key];if(!branch)continue;sink.append(node("h2",label+" · 반환 "+(branch.returned??branch.results?.length??0)+" / 색인 보고 "+(branch.reported_count??"미확인")));warning(sink,branch.warnings);for(const item of branch.results||[])sink.append(card(item,op));}
    if(data.next_cursor)sink.append(button("다음 인용 묶음",()=>run("explore_citations",{...args,identifier:args.identifier||graphId(data.seed)||data.seed?.id,direction:data.direction||"both",limit:data.limit_per_direction||20,cursor:data.next_cursor})));
    details(sink,"인용 색인 범위",{status:data.status,seed:data.seed,next_cursor:data.next_cursor}); return;
  }
  const list = Array.isArray(data) ? data : data.results || data.entries || data.outlets || data.sources || data.sites;
  if (Array.isArray(list)) { for (const item of list) sink.append(card(typeof item === "string"?{title:item}:item,op)); if (!list.length) sink.append(node("p","조건에 맞는 결과가 없습니다. 자료원 상태도 함께 확인하세요.","empty")); }
  else sink.append(node("pre",JSON.stringify(data,null,2)));
  details(sink,"자료원·검색 진단", {status:data.status,sources:!Array.isArray(data.sources)?data.sources:undefined,routing:data.routing,match_diagnostics:data.match_diagnostics,discovery:data.discovery,truncated:data.truncated});
}
function render(data, op, args={}, selection) {
  if (op === "read_archive" && !matchesSelection(data, args, selection)) {
    error("보관한 추출문이나 요청한 구간을 확인할 수 없어 표시하지 않았어요.");
    return;
  }
  clear(results);
  const out = [];
  const sink = { append(...items) { out.push(...items); } };
  buildRenderNodes(sink, data, op, args, selection);
  if (out.length) results.append(...out);
}
async function refreshStatus() {
  if (statusInFlight || appStopped) return;
  statusInFlight = true;
  try { const nextStatus=await api("status");if(appStopped)return;status=nextStatus; $("connection").textContent=(status.status==="ready"?"준비됨 · v"+status.version:({preparing:"보관함 준비 중",starting:"시작 중",stopping:"보관함 저장·종료 중",archive_error:"준비 확인 필요",archive_pending:"저장·반납 확인 필요",stopped:"종료됨"}[status.status]||status.status));
    const sync=status.archive_sync;
    const bannerKey = JSON.stringify(sync ? [status.status, status.banners || [], status.archive_error || null, sync.message || null, sync.unpublished_original_count || 0, sync.done || 0, sync.total || 0, Boolean(sync.conflict)] : [status.status, status.banners || []]);
    if (bannerKey !== lastBannerKey) {
      lastBannerKey = bannerKey;
      const bannerNodes = [];
      for(const b of status.banners||[])bannerNodes.push(node("p",b,"notice"));
      if(sync){
        bannerNodes.push(node("p",sync.message||"보관함 상태를 확인하고 있습니다.","notice"));
        if(Number.isInteger(sync.unpublished_original_count)&&sync.unpublished_original_count>0)bannerNodes.push(node("p",`수집 중 남은 미게시 임시 파일 ${sync.unpublished_original_count}개는 이 PC에 보존했어요. 보관함의 정상 원본과 구분하며 자동 삭제하거나 전송하지 않습니다.`,"notice"));
        if(Number.isFinite(sync.total)&&sync.total>0){const progress=node("progress");progress.max=sync.total;progress.value=sync.done||0;progress.setAttribute("aria-label","보관함 준비·저장 진행률");bannerNodes.push(progress,node("span",`${sync.done||0} / ${sync.total}`,"small"));}
        if(status.archive_error)bannerNodes.push(node("p",status.archive_error,"warning"));
        if(sync.conflict&&status.status==="preparing"){bannerNodes.push(node("p","두 보관함을 모두 보존했습니다. 사용할 자료를 선택하세요.","warning"));for(const [choice,label] of [["remote","원격 최신본으로 시작"],["local","이 PC 판본을 새 최신본으로 올리기"]])bannerNodes.push(button(label,async()=>{try{await api("archive_resolve",{choice});await refreshStatus();}catch(e){error(e.message);}}));}
        if(["preparing","stopping"].includes(status.status))bannerNodes.push(button("동기화 취소",async()=>{try{await api("archive_cancel");await refreshStatus();}catch(e){error(e.message);}}));
      }
      const bannersEl = $("banners"); clear(bannersEl);
      if (bannerNodes.length) bannersEl.append(...bannerNodes);
    }
    if(sync){
      const disabled = status.status !== "ready";
      if (disabled !== lastFormDisabled) {
        lastFormDisabled = disabled;
        document.querySelectorAll(".pane form button,.pane form input,.pane form select,.pane form textarea").forEach(e=>{e.disabled=disabled;});
        webMode();
      }
      $("shutdown").textContent=["archive_pending","archive_error"].includes(status.status)?"화면 닫고 복구 기록 보존":"앱 종료";
      if(status.status==="stopped"){showShutdown();return;}
    }
    $("connection-export-form").hidden = status.connection_transfer_available !== true;
    const statusCardKey = JSON.stringify([status.status, status.version, status.backend_connected, status.backend_mode, status.ui_port, status.backend_port, status.browser_rendering, status.openai_decisions, status.openai_decisions_mode, status.openai_web_search, status.openai_web_search_mode, status.ddgs_search, status.web_search_policy, status.tunnel_checked, status.tunnel_ready, status.shared_execution, status.keys_configured]);
    if (statusCardKey !== lastStatusCardKey) {
      lastStatusCardKey = statusCardKey;
      const c=$("status-card");clear(c);const cardParts=[];const cardSink={append(...items){cardParts.push(...items);}};const d=node("dl");const dlParts=[];for(const [label,value] of [["앱 상태",({ready:"준비됨",starting:"시작 중",stopping:"종료 중",stopped:"종료됨"}[status.status]||status.status)],["앱 버전",status.version],["백엔드 연결",(status.backend_connected===false?"연결 재확인 필요":({owned_ephemeral:"앱 전용 서버",owned_8765:"앱이 시작한 원격 연결 서버",reused:"신원을 확인한 기존 서버"}[status.backend_mode]||status.backend_mode))],["UI 주소","127.0.0.1:"+status.ui_port],["백엔드 포트",status.backend_port],["원문 자바스크립트 렌더링",status.browser_rendering?"사용":"꺼짐"],["의미 재순위 (Decisions API)",status.openai_decisions?(status.openai_decisions_mode==="on"?"사용":"사용 (자동)"):(status.openai_decisions_mode==="off"?"꺼짐 (비활성 설정)":"꺼짐 (OpenAI 키 미설정)")],["OpenAI 웹 검색",status.openai_web_search?"사용 (API 과금 가능)":(status.openai_web_search_mode==="on"?"꺼짐 (OpenAI 키 미설정)":"꺼짐")],["DDGS 웹 검색",status.ddgs_search?"사용":"꺼짐"],["웹 검색 정책",({fallback:"필요 시 다음 공급자",parallel:"병렬"}[status.web_search_policy]||status.web_search_policy)],["터널 상태",status.tunnel_checked?(status.tunnel_ready?"앱 연결 준비됨":"연결 확인 필요"):"이 화면에서 확인하지 않음"],["컴퓨터 전환",status.shared_execution?"다른 PC로 옮기기 전에 이 앱을 종료하세요":"공유 연결 미설정"]])dlParts.push(node("dt",label),node("dd",value));d.append(...dlParts);cardParts.push(d);details(cardSink,"자료원 키 설정 여부",status.keys_configured);c.append(...cardParts);
    }
  } catch(e){if(!appStopped){$("connection").textContent=shutdownRequested?"종료 결과 미확인":"연결 확인 필요";error(shutdownRequested?"앱 연결이 닫혔습니다. 보관함 저장·권한 반납의 완료는 확인하지 못했습니다. 다음 실행에서 복구 상태를 확인하세요.":e.message);}}
  finally {statusInFlight = false; if(status?.archive_sync&&!appStopped){clearTimeout(statusTimer);statusTimer=setTimeout(refreshStatus,500);}}
}
for(const [id,label] of sources){const l=node("label"),i=node("input");i.type="checkbox";i.value=id;l.append(i,document.createTextNode(label));$("source-options").append(l);}
document.querySelectorAll("nav button").forEach(b=>b.addEventListener("click",()=>switchPane(b.dataset.pane)));
$("research-form").addEventListener("submit",e=>{e.preventDefault();const args={query:$("research-query").value,discipline:$("research-discipline").value||"auto",limit:number("research-limit"),open_access_only:$("research-oa").checked};const chosen=[...$("source-options").querySelectorAll("input:checked")].map(i=>i.value);if(chosen.length)args.sources=chosen;optional(args,"year_from",number("research-from"));optional(args,"year_to",number("research-to"));run("search_literature",args);});
$("identifier-form").addEventListener("submit",e=>{e.preventDefault();const a={identifier:$("paper-identifier").value};optional(a,"pages",$("paper-pages").value);run("read_paper",a);});
function attemptRange() {
  const pages = number("web-max-pages");
  const range = Number.isInteger(pages) && pages >= 1 && pages <= 5 ? pages + "~" + (2 * pages) : null;
  const hint = range ? "총 읽기 시도 횟수는 " + range + "회로 설정할 수 있어요." : "최대 문서 수를 1~5 사이의 정수로 입력해 주세요.";
  if ($("web-attempt-range").textContent !== hint) $("web-attempt-range").textContent = hint;
  return range;
}
$("web-max-pages").addEventListener("input", attemptRange);
function webMode(){attemptRange();const research=$("web-kind").value==="research_web";$("web-research-options").hidden=!research;$("web-research-options").querySelectorAll("input,textarea,select").forEach(e=>{e.disabled=!research||(status?.archive_sync&&status.status!=="ready");});$("web-limit-control").hidden=research;webSourceMode();$("web-query").maxLength=research?2000:$("web-kind").value==="search_filings"?200:$("web-kind").value==="search_news"?300:500;}
function webSourceMode(){const scoped=["web-urls","web-root","web-site"].some(id=>$(id).value.trim());const source=$("web-sources");source.disabled=$("web-kind").value!=="research_web"||scoped||Boolean(status?.archive_sync&&status.status!=="ready");source.title=scoped?"주소나 사이트 범위를 입력하면 그 범위에서 읽어요. 자료 경로는 검색할 때만 선택합니다.":"검색할 자료 경로를 선택하세요.";source.setAttribute("aria-description",source.title);}
for(const id of ["web-urls","web-root","web-site"])$(id).addEventListener("input",webSourceMode);
$("web-kind").addEventListener("change",webMode);webMode();
$("web-form").addEventListener("submit",e=>{e.preventDefault();const op=$("web-kind").value;const a={};a[op==="search_filings"?"company":"query"]=$("web-query").value;if(op==="research_web"){Object.assign(a,intentArgs("web"));a.max_pages=number("web-max-pages");
  const raw = $("web-max-read-attempts").value.trim();
  const range = attemptRange();
  if (!range || (raw && (!/^\d+$/.test(raw) || Number(raw) < a.max_pages || Number(raw) > 2 * a.max_pages))) {
    $("web-research-options").open = true;
    error(range ? "최대 읽기 시도 횟수를 비워 두거나 " + range + " 사이의 정수로 입력해 주세요." : $("web-attempt-range").textContent);
    return;
  }
  if (raw) a.max_read_attempts = Number(raw);
  a.max_sections=number("web-max-sections");a.max_chars_per_section=number("web-section-chars");a.ttl_hours=number("web-ttl");a.save_to_archive=$("web-archive").checked;a.include_candidates=$("web-candidates").checked;const urls=$("web-urls").value.split(/\r?\n/).map(v=>v.trim()).filter(Boolean);if(urls.length)a.urls=urls;optional(a,"root_url",$("web-root").value.trim());optional(a,"site",$("web-site").value.trim());if(!a.urls&&!a.root_url&&!a.site)a.sources=[$("web-sources").value];optional(a,"language",$("web-language").value);}else a.limit=number("web-limit");if(["research_web","search_web"].includes(op)){a.category=$("web-category").value;const domains=$("web-domains").value.split(",").map(v=>v.trim()).filter(Boolean);if(domains.length)a.domains=domains;}if(op==="search_news")a.fetch_body=false;run(op,a);});
$("list-sources").addEventListener("click",()=>run("list_sources",{}));$("list-news").addEventListener("click",()=>run("list_news_outlets",{}));
function docScope(){const a={};if($("docs-root").value)a.root_url=$("docs-root").value;else if($("docs-site").value)a.site=$("docs-site").value;return a;}
$("docs-form").addEventListener("submit",e=>{e.preventDefault();const a={...docScope(),...intentArgs("docs"),query:$("docs-query").value};const urls=$("docs-urls").value.split(/\r?\n/).map(s=>s.trim()).filter(Boolean);if(urls.length)a.urls=urls;run("query_docs",a);});
$("docs-map").addEventListener("click",()=>run("map_docs",{...docScope(),filter:$("docs-query").value,limit:100}));$("docs-registry").addEventListener("click",()=>run("map_docs",{}));
function rangeArgs(){const a={};optional(a,"pages",$("document-pages").value);optional(a,"chapters",$("document-chapters").value);return a;}
$("document-form").addEventListener("submit",e=>{e.preventDefault();if(!$("document-url").value){error("문서 URL을 입력하세요.");return;}run("parse_document",{url_or_path:$("document-url").value,...rangeArgs()});});
$("inbox-list").addEventListener("click",async()=>{try{const d=await api("inbox_list");clear($("inbox-files"));const opts=[];for(const name of d.files||[]){const o=node("option",name);o.value=name;opts.push(o);}if(!opts.length)opts.push(node("option","선택할 문서가 없습니다."));$("inbox-files").append(...opts);}catch(e){error(e.message);}});
$("inbox-parse").addEventListener("click",()=>run("inbox_parse",{name:$("inbox-files").value,...rangeArgs()}));$("inbox-open").addEventListener("click",()=>run("open_inbox",{}));
$("archive-form").addEventListener("submit",e=>{e.preventDefault();run("search_archive",{query:$("archive-query").value,limit:20});});
$("refresh-status").addEventListener("click",refreshStatus);$("open-logs").addEventListener("click",()=>run("open_logs",{}));
$("connection-export-form").addEventListener("submit",async e=>{e.preventDefault();const password=$("connection-password").value;$("connection-password").value="";try{const data=await api("connection_export",{password});const url=URL.createObjectURL(new Blob([data.activation],{type:"application/octet-stream"}));const a=document.createElement("a");a.href=url;a.download=data.filename;document.body.append(a);a.click();a.remove();setTimeout(()=>URL.revokeObjectURL(url),1000);}catch(err){error(err.message);}});
function showShutdown(){appStopped=true;$("connection").textContent="종료 요청됨";document.querySelectorAll(".pane").forEach(e=>{e.hidden=true;});document.querySelectorAll("button,input,select,textarea").forEach(e=>{e.disabled=true;});clear($("banners"));$("error").hidden=true;$("activity").hidden=true;clear(results);results.append(node("h1",status?.archive_error?"복구 기록을 보존하고 종료했어요":status?.archive_sync?"보관함 저장과 앱 종료를 마쳤어요":"앱 종료를 요청했어요"),node("p",status?.archive_error||"서버가 종료됩니다. 다시 사용하려면 바탕화면·시작 메뉴의 앱 아이콘으로 열어 주세요.","intro"));document.querySelector("main footer").textContent="이 탭은 닫아도 괜찮아요.";results.tabIndex=-1;results.focus({preventScroll:true});results.scrollIntoView({block:"start"});sessionStorage.removeItem(sessionKey);token=null;}
$("shutdown").addEventListener("click",async()=>{const message=status?.remote_connections_stop_with_app?"이 앱의 원격 연결도 종료될 수 있습니다. 앱을 종료할까요?":"앱 서버를 종료할까요?";if(!confirm(message))return;try{await api("shutdown",{confirm_remote_disconnect:status?.remote_connections_stop_with_app===true});if(status?.archive_sync){shutdownRequested=true;$("connection").textContent="보관함 저장·종료 중";await refreshStatus();}else showShutdown();}catch(e){error(e.message);}});
(async()=>{try{const url=new URL(location.href);const code=url.searchParams.get("b");if(code){url.searchParams.delete("b");history.replaceState(null,"",url.pathname+url.search);const r=await fetch("/ui/api/session",{method:"POST",headers:{"Content-Type":"application/json"},credentials:"omit",body:JSON.stringify({code})});const d=await r.json();if(!r.ok)throw new Error(d.error||"앱 시작 코드를 확인하세요.");token=d.session;sessionStorage.setItem(sessionKey,token);}await refreshStatus();}catch(e){$("connection").textContent="앱 아이콘으로 열기";error(e.message);}})();
