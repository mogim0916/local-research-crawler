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
let readingList = null;
const deepKey = "lrc-research-run";
let deepId = sessionStorage.getItem(deepKey);
let deepBusy = Boolean(deepId), deepTimer, deepSeq = 0, deepScope = {};
const deepPrices = {low:"0.05", medium:"0.10", high:"0.30"};
let webSearchReady = false;
const keyedProviders = ["naver", "kakao", "brave"];
let readerBusy = false;
let invalidReaderControl = null;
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
function switchPane(name) {
  if (appStopped) return;
  if (activePane === "login" && name !== "login") leaveLogin();
  if (activePane === "status" && name !== "status" && status?.solo) clearLocalCopy();
  if (activePane === "monitors") { monitorEpoch++; monitorBusy = false; }
  renderSeq++;
  readingList = null;
  activePane = name;
  document.querySelectorAll(".pane").forEach(e => { e.hidden = e.id !== "pane-" + name; });
  document.querySelectorAll("nav button").forEach(e => {
    e.classList.toggle("selected", e.dataset.pane === name);
    e.setAttribute("aria-current", e.dataset.pane === name ? "page" : "false");
  });
  clear(results);
  $("error").hidden = true;
  if (name === "crawl") crawlJobsOpen(); else crawlJobsStop();
  resumeDeep();
  if (name === "login" && !loginAttempt) refreshProfiles();
  if (name === "monitors") refreshMonitors();
}
function button(text, action, cls="secondary") { const e = node("button", text, cls); e.type = "button"; e.addEventListener("click", action); return e; }
function external(parent, raw, label) {
  const href = publicDocumentUrl(raw);
  if (!href) return;
  const a = node("a", label || "원문 사이트 · " + new URL(href).hostname, "source-link");
  a.href = href;
  a.target = "_blank";
  a.rel = "noopener noreferrer";
  parent.append(a);
}
function details(parent, label, value) { if (value === undefined || value === null) return; const d = node("details"); d.append(node("summary", label), node("pre", JSON.stringify(value, null, 2))); parent.append(d); }
function warning(parent, values) { if (!values) return; for (const text of (Array.isArray(values) ? values : [values]).slice(0,12)) parent.append(node("p", typeof text === "string" ? text : JSON.stringify(text), "warning")); }
async function api(op, args={}, quiet=false, keepalive=false) {
  if (!token) throw new Error("앱 아이콘을 다시 눌러 연구실을 여세요.");
  // Recheck the actual route, even if the form was submitted without a button.
  if (!webSearchReady && (op === "search_web" || (op === "research_web" && args.sources?.includes("web")) ||
      (op === "deep_research" && !args.run_id && !args.only_urls)))
    throw new Error("검색 서비스 설정을 확인할 수 없어 검색을 시작하지 않았어요.");
  // Polling must not flash the activity line or dismiss an error the user is still reading.
  if (!quiet) { pending++; $("activity").textContent = "자료를 확인하고 있습니다…"; $("error").hidden = true; }
  try {
    let r;try{r=await fetch("/ui/api/" + encodeURIComponent(op), {method:"POST", headers:{"Content-Type":"application/json","X-LRC-Session":token}, body:JSON.stringify(args), credentials:"omit", keepalive});}catch(_){if(!appStopped)$("connection").textContent="연결 끊김";throw new Error("앱 서버에 연결할 수 없어요. 종료된 화면이라면 바탕화면·시작 메뉴의 앱 아이콘으로 다시 열어 주세요.");}
    let data;
    try { data = await r.json(); }
    catch (_) { throw new Error("앱에서 받은 응답을 읽지 못했습니다. 다시 시도해 주세요."); }
    if (!r.ok) {
      if (r.status === 401) {
        token = null;
        sessionStorage.removeItem(sessionKey);
        if (status?.solo) clearLocalCopy();
        if (activePane === "login") {
          leaveLogin(false);
          error("앱 세션이 만료되었습니다. 앱 아이콘을 다시 누르세요.");
        }
      }
      throw Object.assign(new Error(data.error || "작업을 완료하지 못했습니다."),{status:r.status});
    }
    return data;
  } finally { if (!quiet) { pending--; $("activity").textContent = pending ? "자료를 확인하고 있습니다…" : ""; } }
}
async function run(op, args, selection) { const seq = ++renderSeq; try { const data = await api(op,args); if(!appStopped && seq === renderSeq)render(data,op,args,selection); } catch (e) { if(!appStopped && seq === renderSeq)error(e.message); } }
function optional(obj, key, value) { if (value !== "" && value !== null && value !== undefined) obj[key] = value; return obj; }
function intentArgs(prefix) { const a={};optional(a,"context",$(prefix+"-context").value.trim());for(const key of ["must_include","exclude_terms"]){const values=$(prefix+"-"+key.replaceAll("_","-")).value.split(/\r?\n/).map(v=>v.trim()).filter(Boolean);if(values.length)a[key]=values;}const kind=$(prefix+"-entity-type").value;if(kind&&kind!=="any")a.entity_type=kind;return a; }
function copiedIntentArgs(args) { const a={};for(const key of ["context","must_include","exclude_terms","entity_type"]){const value=args[key];if(value!==undefined)a[key]=Array.isArray(value)?[...value]:value;}return a; }
function number(id) { return $(id).value === "" ? null : Number($(id).value); }
function selectedId(item) { return (item.doi ? "doi:"+item.doi : null) || (item.identifiers?.doi ? "doi:"+item.identifiers.doi : null) || item.id || item.url || item.landing_url || item.fulltext_url; }
function graphId(item) { return item.identifiers?.openalex || (item.doi ? "doi:"+item.doi : null) || (item.identifiers?.doi ? "doi:"+item.identifiers.doi : null) || (/^(?:openalex:|https:\/\/openalex.org\/W|doi:10\.)/.test(item.id || "") ? item.id : null); }
function citationFormat() { return $("citation-format").value; }
function card(item, op, args = {}, pages = []) {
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
  const url = item.url || item.landing_url || item.fulltext_url || item.scopes?.[0];
  const webCandidate = op === "search_web";
  const permitted = !webCandidate || inResearchScope(url, args);
  if (url && permitted) external(sink,url);
  if (webCandidate && !item.fetched) parts.push(node("p", item.read_attempted ? "본문을 확보하지 못했어요." : "미열람 · 검색 정보만 표시해요.", "small"));
  if (webCandidate && item.snippet_omission_reason === pdfHold) parts.push(node("p","PDF 자동 인용 보류 · 원본 페이지를 확인하세요.","warning"));
  if (webCandidate && item.snippet_omission_reason === "pdf_no_extracted_text") parts.push(node("p",reasonLabel(item.snippet_omission_reason),"warning"));
  const actions = node("div", undefined, "actions"); const actionParts = []; const id = selectedId(item);
  const catalog = catalogOps.has(op);
  if (op === "map_docs") {
    if (item.scopes) actionParts.push(button("이 문서 범위 선택",()=>{$("docs-site").value=item.id;$("docs-root").value="";switchPane("docs");}));
    else if (url) actionParts.push(button("이 문서에서 질문 찾기",()=>run("query_docs",{...docScope(),...intentArgs("docs"),urls:[url],query:$("docs-query").value || item.title || "overview"})));
  } else if (webCandidate && permitted && args.save_to_archive !== false &&
      !item.followup_blocked_reason && !item.snippet_omission_reason) {
    const page = item.fetched === true && pages.find(row => row.url === url);
    const pin = page && !quotationHeld(page) && archivePin(page,url);
    if (pin) {
      actionParts.push(button("보관 추출문 확인", () => run("read_archive",pin,{
        total:page.total_chars,hold:"검색 후보에서 연 추출문이에요. 질문과의 관련성과 인용 범위를 직접 대조하세요.",
      })));
    } else if (!item.read_attempted && !item.fetched) {
      actionParts.push(button("원문 읽고 보관", () => run("scrape_url", {url})));
    }
  } else if (!catalog && !webCandidate && (url || id)) {
    const scholarly = scholarlyOps.has(op);
    actionParts.push(button(op === "search_archive" ? "보관 본문 읽기" : "원문 읽기",()=>run(op === "search_archive" ? "read_archive" : scholarly ? "read_paper" : "scrape_url", op === "search_archive" ? {url} : scholarly ? {identifier:id} : {url})));
  }
  if (id && !catalog && !webCandidate && !quotationHeld(item)) {
    actionParts.push(button("인용 내보내기", () => run("export_citations", {items:[id],format:citationFormat()}), "quiet"));
    const seed=graphId(item);if (seed) actionParts.push(button("인용 탐색", () => run("explore_citations", {identifier:seed,direction:"both",limit:20}), "quiet"));
  }
  if (actionParts.length) actions.append(...actionParts);
  parts.push(actions); details(sink,"출처·접근 정보", {identifiers:item.identifiers, provenance:item.provenance, open_access:item.open_access, source_url:url});
  c.append(...parts); return c;
}
function archiveDigest(value) {
  return typeof value === "string" && value.length === 64 && /^[0-9a-f]{64}$/.test(value);
}
function quotationHeld(row) {
  const reasons = [pdfHold, "html_encoding_unverified", "legacy_html_visibility_unverified"];
  return row.quote_eligible === false || row.evidence_kind === "pdf_extracted_unverified" ||
    row.quality?.cache_source_revalidation || row.same_body_as_archive === false ||
    row.extraction_status === "pdf_text_layer_unverified" ||
    [row.section_omission_reason, row.quote_omission_reason, row.omission_reason, row.excerpt_omission_reason].some(r => reasons.includes(r));
}
function archiveActions(actions, row, data, args, unverified = false) {
  const {url, read_archive_hint: hint, content_sha256: digest, char_range: span} = row;
  const clipped = row.quote_omission_reason === "incomplete_sentence";
  const headingOnly = row.quote_omission_reason === "heading_only_match";
  const reviewOnly = clipped || headingOnly;
  if (args.save_to_archive === false || row.archive_saved !== true || !inResearchScope(url, args) ||
      quotationHeld(reviewOnly ? {...row, quote_eligible:undefined} : row) ||
      !Array.isArray(span) || span.length !== 2) return;
  const [start, end] = span;
  if (!Number.isSafeInteger(start) || !Number.isSafeInteger(end) || start < 0 || end <= start) return;
  if (hint != null && typeof hint !== "object") return;
  const page = data.pages?.find(p => p.url === url && p.content_sha256 === digest) ||
    data.pages?.find(p => p.url === url);
  if (data.pages?.length && !page) return;
  if (args.urls?.length && !args.urls.some(input => matchesInput(page?.requested_url || url,input))) return;
  if (page && (page.archive_saved === false || quotationHeld(page) ||
      (page.content_sha256 && page.content_sha256 !== digest))) return;
  const total = page?.total_chars ?? row.total_chars;
  if (total !== undefined && (!Number.isSafeInteger(total) || end > total)) return;
  const following = row.continue;
  const continues = following && following.url === url && following.offset === end &&
    (!following.reader || following.reader === "read_archive") &&
    (following.expected_content_sha256 === undefined || following.expected_content_sha256 === digest);
  const canContinue = end !== total && (following ? continues : total > end);
  const pinned = hint && ("expected_content_sha256" in hint || "max_chars" in hint);
  if (reviewOnly && (!pinned || page?.archive_saved !== true ||
      page.content_sha256 !== digest || !Number.isSafeInteger(total))) return;
  if (pinned) {
    const limit = Math.max(100, end - start);
    if (hint.url !== url || hint.offset !== start || hint.max_chars !== limit || limit > 40000 ||
        !archiveDigest(digest) || hint.expected_content_sha256 !== digest ||
        typeof row.text !== "string" || [...row.text].length !== end - start) return;
    const request = {url, offset:start, max_chars:limit, expected_content_sha256:digest};
    if (headingOnly) {
      const selection = {start, end, text:row.text, total, hold:holdMessage(row.quote_omission_reason)};
      actions.append(button("제목과 본문 대조", () => run("read_archive", request, selection)));
      return;
    }
    if (clipped) {
      const sentence = row.sentence_char_range;
      if (!Array.isArray(sentence) || sentence.length !== 2 || !sentence.every(Number.isSafeInteger)) return;
      const [left, right] = sentence;
      if (left < 0 || right > total || Math.max(start, left) >= Math.min(end, right)) return;
      const sentenceRequest = {...request, offset:left, max_chars:windowSize(right-left)};
      const selection = {start:left, end:right, text:row.text, checkStart:start, sentence:true, total};
      actions.append(button("보관본에서 문장 확인", () => run("read_archive", sentenceRequest, selection)));
      return;
    }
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
function windowSize(length) { return Math.min(40000, Math.max(100, length)); }
function matchesSelection(value, args, selection) {
  if (selection?.deep && (typeof value?.markdown !== "string" || value.markdown.length > 2 * args.max_chars ||
      accessHeld(value))) return false;
  if (!args.expected_content_sha256) return !selection;
  if (value.content_sha256 !== args.expected_content_sha256 ||
      (value.url !== undefined && value.url !== args.url) || value.offset !== (args.offset ?? 0)) return false;
  if (args.field == null ? value.value_json !== undefined : value.field !== args.field) return false;
  const body = args.field != null ? value.value_json : value.markdown;
  const offset = value.offset;
  if (!Number.isSafeInteger(offset) || offset < 0 || typeof body !== "string" ||
      !Number.isSafeInteger(value.content_chars) || value.content_chars < offset ||
      (selection?.total !== undefined && selection.total !== value.content_chars)) return false;
  const chars = [...body];
  const stop = offset + chars.length;
  if (chars.length > (args.max_chars ?? 12000) || stop > value.content_chars ||
      (value.next_offset ?? value.content_chars) !== stop || (!chars.length && stop < value.content_chars)) return false;
  if (!selection?.end) return true;
  const {start, end, text, checkStart = start} = selection;
  if (quotationHeld(value) || offset < start || offset >= end || value.content_chars < end) return false;
  // A sentence may begin before the returned fragment or span several reads.
  // Compare the overlap in code points, preserving every original character.
  const expected = [...text];
  const from = Math.max(offset, checkStart), to = Math.min(stop, end, checkStart + expected.length);
  return from >= to || chars.slice(from-offset, to-offset).join("") === expected.slice(from-checkStart, to-checkStart).join("");
}
function documentView(parent, value, wrapper, op, args, selection) {
  const parts = [];
  const sink = { append(...items) { parts.push(...items); } };
  const nextParts = [];
  parts.push(node("h2", value.title || "읽은 문서"));
  if (wrapper?.status) parts.push(node("p", "읽기 상태: " + wrapper.status, "small"));
  const coverage = value.coverage || wrapper?.coverage;
  if (coverage) parts.push(node("p", "추출 범위: " + (coverage.status === "complete" ? "전체 범위" : "일부 범위") + " · " + JSON.stringify(coverage), "warning"));
  if (value !== wrapper) warning(sink, value.warnings);
  if (value.quality?.body_usable === false) parts.push(node("p","추출 품질이 보류된 문서입니다. 원본을 대조하세요.","warning"));
  if (value.url || value.final_url || args.url) external(sink,value.final_url || value.url || args.url);
  if (value.extraction_status === "pdf_text_layer_unverified" || value.quote_omission_reason === pdfHold) {
    parts.push(node("p", "PDF 자동 인용 보류 · 원본과 대조하지 않은 PDF 추출 텍스트예요. 이 화면에서 원본 페이지 이미지를 확인하지 않았어요. 인용 전 문장, 표, 수식을 원본과 대조하세요.", "notice"));
  } else if (selection?.hold || quotationHeld(value)) {
    parts.push(node("p", selection?.hold || "자동 인용 보류 · 추출 상태와 원문을 대조하세요.", "notice"));
  }
  if (value.ocr?.notice) parts.push(node("p", value.ocr.notice, "notice"));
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
  if (selection?.end) {
    // A read has a 100-character minimum and may also stop early at 48 KiB.
    body = [...body].slice(0, selection.end - value.offset).join("");
    offset = value.offset + [...body].length;
    parts.push(node("p", "보관 추출문에서 다시 읽은 문자 범위 [" + value.offset + ", " + offset + ")", "small"));
    if (selection.sentence) parts.push(node("p", offset < selection.end ?
      "문장이 더 이어져요. 나머지를 확인하기 전까지 인용을 보류하세요." :
      "요청한 문장의 끝까지 도달했어요. 앞부분과 조건을 함께 대조하세요.", "notice"));
    if (selection.unverified) parts.push(node("p", "관련성을 확인하지 않은 조각이에요. 인용 전에 원문을 대조해 주세요.", "warning"));
  } else if (offset === undefined && value.truncated && body) {
    offset = (value.offset || 0) + [...body].length;
  }
  if (body) parts.push(node("pre", body));
  else if (quotationHeld(value)) parts.push(node("p", "표시할 추출 텍스트가 없어요. 원본에서 확인해 주세요.", "warning"));
  if (url && Number.isSafeInteger(offset) && offset > (value.offset || 0) &&
      (value.content_chars === undefined || offset < value.content_chars)) {
    const request = {url, offset, ...range};
    if (selection?.end && offset < selection.end) {
      request.max_chars = windowSize(selection.end - offset);
      nextParts.push(button(selection.sentence ? "나머지 문장 확인" : "나머지 구간 다시 읽기", () => run("read_archive", request, selection)));
    } else {
      const label = selection?.end ? "보관 본문 이어 읽기" : value.view === "field" ? "다음 필드 구간" : "다음 본문 구간";
      const context = selection?.hold ? {hold:selection.hold,total:selection.total} : undefined;
      nextParts.push(button(label, () => run("read_archive", request, context)));
    }
  }
  const extract=(range)=>{const r=args.pdf_mode&&!range.chapters?{...range,pdf_mode:args.pdf_mode}:range;if(url.startsWith("file:")){const name=op==="inbox_parse"?args.name:decodeURIComponent(new URL(url).pathname.split("/").pop());run("inbox_parse",{name,...r});}else run("parse_document",{url_or_path:url,...r});};
  for(const kind of ["pages","chapters"]){
    const missing=value["missing_"+kind];
    const requested=missing?.length ? (missing[0]===missing[missing.length-1]?String(missing[0]):missing[0]+"-"+missing[missing.length-1]) : value["next_extraction_"+kind] || (op!=="read_archive" ? value["next_"+kind] : null);
    if(url && requested)nextParts.push(button((kind==="pages"?"PDF 쪽 추출 · ":"EPUB 장 추출 · ")+requested,()=>extract({[kind]:requested})));
  }
  if(url && value.ocr?.next_pages)nextParts.push(button("글자 인식 이어서 하기 · "+value.ocr.next_pages+"쪽",()=>extract({pages:value.ocr.next_pages})));
  if(url && !selection?.unverified && !selection?.hold && !selection?.sentence && !quotationHeld(value))nextParts.push(button("인용 내보내기",()=>run("export_citations",{items:[wrapper?.paper?selectedId(wrapper.paper):url],format:citationFormat()}),"quiet"));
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
// Reject credentials and obvious local targets before turning source text into
// a link. The server independently checks DNS, redirects and access policy.
const secretQuery = /^(?:api_key|apikey|access_token|authorization|token|key|x-api-key|x_api_key|password|passwd|secret|sessionid|auth|sig|signature|x-(?:amz|goog)-(?:signature|credential))$/i;
function publicDocumentUrl(raw, allowQuery = false) {
  if (typeof raw !== "string" || raw.length > 4096 || !/^https?:\/\/[^/?#]+/i.test(raw) ||
      /[\s\\\x00-\x1f\x7f\u202a-\u202e\u2066-\u2069]/u.test(raw) || /[@%]/.test(raw.split("/")[2].split(/[?#]/)[0])) return null;
  try {
    const url = new URL(raw);
    if (url.username || url.password || url.port === "0") return null;
    const host = url.hostname.replace(/\.$/, "");
    if (host.startsWith("[")) {
      if (!/^\[[23][0-9a-f]{3}:/.test(host) || /^\[(?:2002:|2001:(?::|db8:))/.test(host)) return null;
    } else if (!host.includes(".") || host.includes("..") || /\.(?:localhost|local|internal|lan|home|arpa|onion)$/.test(host) ||
        /^(?:0|10|127|169\.254|172\.(?:1[6-9]|2\d|3[01])|192\.168|100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7])|198\.1[89]|22[4-9]|2[34]\d|25\d)\.[\d.]+$/.test(host)) return null;
    if (!allowQuery) for (let key of url.searchParams.keys()) {
      for (let i=0; i<5 && key.includes("%"); i++) key = decodeURIComponent(key);
      if (secretQuery.test(key)) return null;
    }
    return url.href;
  } catch (_) {}
  return null;
}
function inResearchScope(raw, args) {
  const href = publicDocumentUrl(raw);
  if (!href) return false;
  const url = new URL(href);
  if (args.domains?.length && !args.domains.some(domain => {
    const name = domain.toLowerCase().replace(/\.$/, "");
    return url.hostname === name || url.hostname.endsWith("." + name);
  })) return false;
  return !args.root_url || underPrefix(raw, args.root_url);
}
function underPrefix(raw, prefix) {
  if (!publicDocumentUrl(raw) || !publicDocumentUrl(prefix)) return false;
  const url = new URL(raw), root = new URL(prefix);
  const path = value => decodeURIComponent(value.pathname).replace(/\/+$/, "");
  try {
    const child = path(url), parent = path(root);
    return url.origin === root.origin && !/[%\\]|(?:^|\/)\.\.?(?:\/|$)/.test(child) &&
      (child === parent || child.startsWith(parent + "/"));
  } catch (_) { return false; }
}
// Only compare against the submitted address. Never reconstruct an archive
// key from a redirect or reserialize the query for a follow-up request.
function matchesInput(raw, submitted) {
  if (!publicDocumentUrl(raw) || !publicDocumentUrl(submitted)) return false;
  const url = new URL(submitted);
  url.hash = "";
  url.search = url.search.slice(1).split("&").filter(part => {
    let key = part.split("=")[0];
    try { key = decodeURIComponent(key); } catch (_) { return true; }
    return !/^(?:utm_|fbclid$|gclid$)/i.test(key);
  }).join("&");
  return url.href === publicDocumentUrl(raw);
}
function archivePin(row, submitted) {
  const {read_archive_hint:hint, content_sha256:digest} = row;
  const url = row.url ?? (row.url_in_read_archive_hint === true ? hint?.url : null);
  if (row.archive_saved !== true || row.archive_issue || row.same_body_as_archive === false ||
      row.quality?.cache_source_revalidation || !matchesInput(url, submitted) ||
      !archiveDigest(digest) || hint?.url !== url || hint.offset !== 0 ||
      hint.expected_content_sha256 !== digest || !Number.isSafeInteger(row.total_chars) || row.total_chars < 0) return null;
  return {url, offset:0, expected_content_sha256:digest};
}
function displaySource(target, url, finalUrl) {
  if (publicDocumentUrl(url)) external(target, url, url);
  if (finalUrl !== url && publicDocumentUrl(finalUrl)) {
    const end = node("p", "최종 주소 · ", "small");
    external(end,finalUrl,finalUrl);
    target.append(end);
  }
}
function holdMessage(reason) {
  const labels = {
    [pdfHold]:"PDF 자동 인용 보류 · 이 화면에서 원본 페이지를 대조하지 않았어요.",
    html_encoding_unverified:"자동 인용 보류 · 원문의 문자 인코딩을 확인해 주세요.",
    reviewed_extraction_hold:"자동 인용 보류 · 추출 검토에서 문제가 발견됐어요.",
    context_truncated:"자동 인용 보류 · 본문이 잘려 조건이나 결론이 빠졌을 수 있어요.",
    possible_js_shell:"자동 인용 보류 · 자바스크립트가 필요한 페이지일 수 있어요.",
    navigation_only:"자동 인용 보류 · 이동 안내만 확인했어요.",
    heading_only_match:"자동 인용 보류 · 제목에서만 질문과의 관련성을 확인했어요. 본문에 답이 있는지 대조하세요.",
    limited_extraction:"자동 인용 보류 · 본문을 일부만 추출했어요.",
  };
  return Object.hasOwn(labels,reason) ? labels[reason] : "자동 인용 보류 · 원문과 추출 상태를 확인하세요.";
}
function pinActions(target, row, pin, hold) {
  if (!pin) return;
  const context = {hold, total:row.total_chars};
  const actions = node("div", undefined, "actions");
  actions.append(button("보관 추출문 확인", () => run("read_archive",pin,context)));
  if (typeof row.markdown === "string" && row.next_offset > 0 && row.next_offset < row.total_chars &&
      row.next_offset === [...row.markdown].length && row.truncated === true &&
      (row.char_range ? row.char_range[0] === 0 && row.char_range[1] === row.next_offset :
        row.start === 0 && row.end === row.next_offset)) {
    const next = {...pin, offset:row.next_offset};
    actions.append(button("보관 본문 이어 읽기", () => run("read_archive",next,context)));
  }
  target.append(actions);
}
const readReasons = {
  robots_disallowed:"robots.txt에서 접근을 허용하지 않아요.", robots_unavailable:"robots.txt를 확인하지 못했어요.",
  invalid_public_url:"공개 주소로 확인되지 않았어요.", access_denied:"접근 거절", login_required:"로그인이 필요해요.",
  source_host_stopped:"앞선 접근 제한으로 같은 사이트의 읽기를 중단했어요.", challenge:"접근 확인이 필요해요.",
  http_error:"서버 요청 실패", network_error:"연결 실패", redirect_out_of_scope:"허용 범위 밖으로 이동했어요.",
  unsupported_format:"지원하지 않는 형식", encrypted_document:"암호로 보호된 문서",
  pdf_no_extracted_text:"PDF에서 텍스트를 추출하지 못했어요. 자동 인용을 보류하세요.",
  metadata_only:"메타데이터만 허용돼요.", js_shell:"자바스크립트로 불러오는 페이지예요.",
  too_large:"허용 크기를 넘었어요.", parser_limit:"추출 한도", budget_exhausted:"처리 한도",
  unsupported:"지원하지 않는 자료", cached_html_source_scope_unavailable:"보관한 페이지의 공개 범위를 확인할 수 없어요.",
  total_timeout:"전체 시간 한도", timeout:"응답 시간 초과", download_byte_limit:"다운로드 용량 한도",
  page_character_limit:"주소당 글자 수 한도", response_byte_limit:"응답 크기 한도(48 KiB)",
  logical_request_limit:"읽기 요청 한도", http_request_limit:"HTTP 요청 한도", http_body_byte_limit:"HTTP 본문 용량 한도",
  save_failed:"보관 실패", archive_link_unavailable:"같은 보관본을 다시 열 수 없어요.",
  max_pages:"문서 수 한도", max_depth:"깊이 한도", queue_limit:"대기 목록 한도", sitemap_url_limit:"사이트맵 주소 수 한도",
  excluded:"제외 경로", not_included:"포함 경로 밖", outside_prefix:"수집 범위 밖", ambiguous_path:"불명확한 경로", invalid_url:"주소 오류",
};
function reasonLabel(reason) { return Object.hasOwn(readReasons,reason) ? readReasons[reason] : String(reason); }
function batchView(target, data, args) {
  const pages = data.pages || [], limits = data.limits || {};
  const saved = args.save_to_archive !== false && data.save_to_archive !== false;
  const counts = [];
  if (Number.isInteger(limits.http_requests)) counts.push("HTTP 요청 " + limits.http_requests + "회");
  if (Number.isInteger(limits.http_body_bytes)) counts.push("본문 수신 " + limits.http_body_bytes.toLocaleString("ko") + "바이트");
  if (Number.isFinite(limits.elapsed_seconds)) counts.push(limits.elapsed_seconds + "초");
  target.append(node("h2","주소별 읽기 결과 · " + pages.length + "개"),
    node("p",[saved ? "저장 선택 · 각 주소의 보관 상태를 확인하세요." : "저장하지 않음 · 보관본으로 이어 읽을 수 없어요.",...counts].join(" · "), "small"));
  if (limits.limits_reached?.length) target.append(node("p","적용된 한도 · " + limits.limits_reached.map(reasonLabel).join(" · "), "notice"));
  const states = {read:"추출문", held:"자동 인용 보류", failed:"읽기 실패", unread:"미열람", duplicate:"중복"};
  for (const [index,row] of pages.entries()) {
    const item = node("article",undefined,"result-card");
    const state = Object.hasOwn(states,row.status) ? states[row.status] : "상태 미확인";
    const url = row.url ?? (row.url_in_read_archive_hint === true ? row.read_archive_hint?.url : null);
    const attempted = row.read_attempted === false ? " · 요청 전" : "";
    item.append(node("h3",(index+1) + ". " + state + (row.title ? " · " + row.title : "")));
    displaySource(item,url,row.final_url);
    if (row.status === "duplicate" && Number.isInteger(row.duplicate_of) && row.duplicate_of >= 0 && row.duplicate_of < index)
      item.append(node("p", (row.duplicate_of + 1) + "번 주소와 중복돼요. 해당 결과를 확인하세요.", "small"));
    if (row.reason) item.append(node("p",reasonLabel(row.reason) + (row.http_status_code ? " · HTTP " + row.http_status_code : "") + attempted, "warning"));
    if (row.status === "read" || row.status === "held") {
      const pin = saved && index === row.index && archivePin(row,args.urls?.[index]);
      const hold = row.status === "held" || quotationHeld(row) || row.truncated ? holdMessage(row.quote_omission_reason) : null;
      const storage = row.archive_issue ? reasonLabel(row.archive_issue) : row.archive_saved === true ?
        "추출문 보관" : row.archive_saved === false ? "추출문 미보관" : "추출문 보관 여부 미확인";
      const facts = [storage];
      if (typeof row.raw_original_stored === "boolean") facts.push(row.raw_original_stored ? "원본 보관" : "원본 미보관");
      if (row.visual_unread) facts.push("그림 미열람");
      if (row.needs_review) facts.push("추출 검토 필요");
      if (row.warning_count) facts.push("주의 " + row.warning_count + "건");
      if (row.merged_archive_text) facts.push("기존 보관본과 합침");
      if (row.title_truncated) facts.push("제목 일부 생략");
      if (row.evidence_kind === "metadata_observation") facts.push("메타데이터");
      if (row.evidence_kind === "structured_record") facts.push("구조화된 기록");
      item.append(node("p",facts.join(" · "),"small"));
      if (hold) item.append(node("p",hold,"notice"));
      if (row.status === "read" && typeof row.markdown === "string") {
        item.append(node("p", (row.truncated ? "일부 표시 · " : "") + [...row.markdown].length +
          "자 / 추출문 " + row.total_chars + "자", "small"),node("pre",row.markdown));
      }
      if (row.next_extraction_pages || row.next_extraction_chapters) item.append(node("p",
        "추가 추출이 필요한 " + (row.next_extraction_pages ? "쪽 · " + row.next_extraction_pages : "장 · " + row.next_extraction_chapters), "warning"));
      pinActions(item,row,pin,hold);
      if (row.archive_saved && !pin) item.append(node("p","주소와 보관본 해시를 함께 확인할 수 없어 이어 읽기를 제공하지 않아요.", "warning"));
      details(item,"추출 시각과 본문 해시",{fetched_at:row.fetched_at,content_sha256:row.content_sha256,char_range:row.char_range});
    }
    target.append(item);
  }
  details(target,"시간과 요청 한도",data.limits);
}
function pdfReadNotice(data, target, args) {
  const pages = (data.pages || []).filter(page => page.section_omission_reason === pdfHold ||
    page.quote_omission_reason === pdfHold || page.evidence_kind === "pdf_extracted_unverified");
  const heldCandidates = (data.candidates || []).filter(candidate =>
    candidate.fetched === true && candidate.snippet_omission_reason === pdfHold);
  const warnings = Array.isArray(data.warnings) ? data.warnings : [];
  if (!pages.length && !heldCandidates.length && !warnings.includes(pdfHold)) return false;

  const box = node("section", undefined, "result-card");
  box.append(node("h2", "PDF 원문 확인 안내"),
    node("p", "PDF 자동 인용 보류 · 이 화면에서는 원본 페이지 이미지를 대조하지 않아요. 추출 텍스트는 참고용이며, 인용하기 전에 원본에서 문장과 표를 확인해 주세요.", "notice"));
  const shown = new Set();
  for (const page of [...pages, ...heldCandidates]) {
    const hint = page.read_document_hint;
    const url = page.url;
    if (!inResearchScope(url,args) || shown.has(url)) continue;
    shown.add(url);
    const source = page.final_url || page.response_url || url;
    const actions = node("div", undefined, "actions");
    if (page.title) actions.append(node("span", page.title));
    if (args.save_to_archive === false) {
      actions.append(node("span","저장하지 않는 설정이라 새로 추출하지 않아요.","small"));
    } else if (page.read_archive_hint) {
      const pin = archivePin(page,url);
      if (pin) actions.append(button("보관된 PDF 추출문 확인", () =>
        run("read_archive",pin,{hold:holdMessage(pdfHold),total:page.total_chars})));
    } else if ((!hint || hint.url_or_path === url) && inResearchScope(source,args) &&
        (!hint?.pages || /^[1-9]\d{0,3}(-[1-9]\d{0,3})?$/.test(hint.pages))) {
      const request = {url_or_path:url};
      optional(request,"pages",hint?.pages);
      actions.append(button("PDF 추출 텍스트 읽기", () => run("parse_document",request)),
        node("span","추출문을 보관하며 새 요청이 발생할 수 있어요.","small"));
    }
    external(actions, inResearchScope(source,args) ? source : url);
    box.append(actions);
  }
  if (!shown.size) {
    box.append(button("문서 읽기 열기", () => switchPane("documents")));
  }
  target.append(box);
  return true;
}
function attachmentLeads(data, args, target) {
  const shown = new Set();
  const box = node("section",undefined,"result-card");
  box.append(node("h2","첨부 문서 후보 · 미열람"),
    node("p", "본문에서 링크만 찾았어요. 문서의 내용은 읽기 전에 인용하지 마세요.", "warning"));
  if (args.save_to_archive === false) box.append(node("p","저장을 꺼 두어 문서 추출과 보관을 요청하지 않아요.", "small"));
  for (const page of data.pages || []) {
    const from = page.final_url || page.url;
    if (!inResearchScope(from,args) || quotationHeld(page)) continue;
    for (const link of page.document_links || []) {
      const url = link?.url;
      if (link?.content_read !== false || link.discovery_basis !== "static_html_anchor_href" ||
          !inResearchScope(url,args) || url.length > 1024 || /[?#]/.test(url) || shown.has(url) ||
          new URL(url).origin !== new URL(from).origin) continue;
      const extension = /\.([a-z0-9]{2,5})$/i.exec(new URL(url).pathname)?.[1].toLowerCase();
      if (!extension || extension !== link.format_hint) continue;
      shown.add(url);
      const item = node("div",undefined,"reader-item");
      item.append(node("h3",extension.toUpperCase() + " · " + (link.link_text || "첨부 문서")),
        node("p",url,"reader-address"),node("p","링크를 찾은 페이지 · " + from,"small"));
      if (args.save_to_archive !== false) {
        const read = button("첨부 문서 읽고 보관", () => run("parse_document",{url_or_path:url}));
        read.setAttribute("aria-label","첨부 문서 읽고 보관 · " + (link.link_text || url));
        item.append(read);
      }
      box.append(item);
    }
  }
  if (shown.size) target.append(box);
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
    if (inResearchScope(e.url,args)) external(cSink, e.url);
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
    if (url && inResearchScope(url,args)) {
      if (args.save_to_archive !== false) actionParts.push(button("원문 더 읽고 확인", () => run("scrape_url", {url})));
      archiveActions(actionSink, e, data, args, true);
      const query = args.query || data.query;
      if (typeof query === "string" && query.trim()) {
        cParts.push(node("p","‘이 사이트에서 더 찾기’를 누르면 새로 읽은 문서가 보관돼요.","small"));
        actionParts.push(button("이 사이트에서 더 찾기", () => run("query_docs", {...copiedIntentArgs(args), query, root_url:args.root_url || new URL(url).origin + "/"})));
      }
    }
    if (actionParts.length) actions.append(...actionParts);
    c.append(...cParts, actions);
    boxParts.push(c);
  }
  box.append(...boxParts);target.append(box);
}
const metadataLabels = {title:"제목",authors:"저자",published_at:"발행일",updated_at:"수정일",engine:"추출 방식",fetched_at:"수집 시각"};
const omissionLabels = {
  ...metadataLabels, missing_or_filtered_url:"누락되거나 제외된 주소", missing_link_inventory:"링크 목록 없음",
  inventory_limit:"링크 수 한도", unsafe_unmatched_or_unrendered_links:"공개 범위 또는 본문 위치 미확인",
  unsupported_pipe_table:"지원하지 않는 표기", table_parse_limit:"표 해석 한도", parser_limit:"본문 해석 한도",
  uncertain_visibility_or_structure:"표시 범위나 구조 미확인", table_size_limit:"표 크기 한도",
  ambiguous_layout:"셀 배치 불확실", filtered_url:"주소가 포함된 구간 제외", response_limit:"응답 한도"
};
// Only for the eye: the quote stays as it is archived, and is compared and read again in that form.
function readable(text) {
  const target = String.raw`\((?:[^()\s]|\([^()]*\))*(?:\s+"[^"]*")?\)`;
  const plain = text.replace(new RegExp(String.raw`!\[([^\]]*)\]` + target,"g"),"$1")
    .replace(new RegExp(String.raw`\[((?:[^\[\]]|\[[^\[\]]*\])*)\]` + target,"g"),"$1")
    .replace(/<\/?(?:a|b|br|em|i|mark|s|small|span|strong|sub|sup|u)(?:\s[^<>]*)?\/?>/gi,"").replace(/^#{1,6}\s+/gm,"").replace(/\*\*|__/g,"")
    .replace(/\\([\\`*_{}\[\]()#+\-.!~|>])/g,"$1").trim();
  return plain || text;
}
// Only lay out plain, rectangular cells. Keep richer markup and merged cells
// as source text rather than guessing their contents, headers or alignment.
function plainTable(row) {
  if (!row.rows?.length || typeof row.source !== "string" || !["html","markdown"].includes(row.format)) return null;
  const source = [...row.source];
  if (source.length !== row.end - row.start) return null;
  function cellText(span,tag) {
    if (!Array.isArray(span) || span.length !== 2 || !span.every(Number.isSafeInteger) ||
        span[0] < row.start || span[0] > span[1] || span[1] > row.end) return null;
    const raw = source.slice(span[0]-row.start,span[1]-row.start).join("");
    if (row.format === "markdown") return raw;
    const open = "<" + tag + ">", close = "</" + tag + ">";
    if (!raw.startsWith(open) || !raw.endsWith(close)) return null;
    const text = raw.slice(open.length,-close.length);
    return /[<&]/.test(text) ? null : text;
  }
  const table = node("table");
  if (row.caption_span) {
    const caption = cellText(row.caption_span,"caption");
    if (caption === null) return null;
    table.append(node("caption",caption));
  }
  const width = row.rows[0]?.cells?.length;
  if (!width) return null;
  for (const {cells} of row.rows) {
    if (cells?.length !== width) return null;
    const tr = node("tr");
    for (const [index,cell] of cells.entries()) {
      if (cell.rowspan !== 1 || cell.colspan !== 1 || cell.column !== index) return null;
      const tag = cell.header ? "th" : "td";
      const value = cellText(cell.span,tag);
      if (value === null) return null;
      tr.append(node(tag,value));
    }
    table.append(tr);
  }
  const view = node("div",undefined,"table-scroll");
  view.tabIndex = 0;
  view.setAttribute("role","region");
  view.setAttribute("aria-label","추출한 표");
  view.append(table);
  return view;
}
function fieldItem(box, key, row, index, data, pin, hold) {
  const link = key === "links";
  const item = node("article",undefined,"reader-item");
  const {start,end,read_archive_hint:hint} = row;
  const validRange = Number.isSafeInteger(start) && Number.isSafeInteger(end) && start >= 0 && start < end && end <= data.total_chars;
  if (link) {
    item.append(node("h3",row.label || "본문 링크"));
    if (row.content_read === false && publicDocumentUrl(row.url) && !/[?#]/.test(row.url)) {
      external(item,row.url,row.url);
    }
    if (row.context) item.append(node("pre",row.context));
  } else {
    item.append(node("h3","표 " + (index+1) + " · " + (row.format === "html" ? "HTML" : "Markdown")));
    const preview = validRange && plainTable(row);
    if (preview) {
      const source = node("details");
      source.append(node("summary","표의 추출 원문"),node("pre",row.source));
      item.append(preview,source);
    } else item.append(node("pre",row.source));
    details(item,"행·셀·머리글 위치",{caption_span:row.caption_span,rows:row.rows});
  }
  if (validRange) item.append(node("p","추출문 문자 범위 [" + start + ", " + end + ")", "small"));
  if (pin && validRange && hint?.url === pin.url && hint.offset === start &&
      hint.expected_content_sha256 === pin.expected_content_sha256) {
    const text = link ? "[" + row.label + "](" + row.url + ")" : row.source;
    if (typeof text === "string" && [...text].length === end-start) {
      const request = {...pin,offset:start,max_chars:windowSize(end-start)};
      item.append(button(link ? "보관본에서 링크 위치 확인" : "보관본에서 표 확인", () =>
        run("read_archive",request,{start,end,text,hold,total:data.total_chars})));
    }
  }
  box.append(item);
}
function fieldsView(target, data, args) {
  const pin = archivePin(data,args.url);
  const hold = "자동 인용 보류 · 원문과 추출 범위, 누락된 항목을 확인하세요.";
  const info = node("section",undefined,"result-card");
  info.append(node("h2",data.metadata?.title || "선택한 항목"),node("p",hold,"notice"));
  displaySource(info,data.url,data.final_url);
  info.append(node("p",pin ? "같은 추출문을 보관함에서 열 수 있어요." : "같은 보관본으로 연결되는 주소와 해시를 확인하지 못했어요.", "small"));
  if (data.truncated) info.append(node("p","일부 결과가 잘렸어요. 누락 사유와 표시 범위를 확인하세요.", "warning"));
  for (const [key,reasons] of Object.entries(data.omissions || {})) {
    if (!Array.isArray(reasons) || !reasons.length) continue;
    const title = Object.hasOwn(fieldLabels,key) ? fieldLabels[key] : "출처";
    const reasonsKo = reasons.map(reason => Object.hasOwn(omissionLabels,reason) ? omissionLabels[reason] : reason);
    info.append(node("p",title + " 누락 · " + reasonsKo.join(", "), "warning"));
  }
  pinActions(info,data,pin,hold);
  details(info,"본문 해시와 추출 기준",{content_sha256:data.content_sha256,total_chars:data.total_chars,scope:data.scope,omissions:data.omissions});
  target.append(info);
  for (const key of args.fields) {
    const box = node("section",undefined,"result-card");
    const value = data[key];
    if (key === "metadata") {
      box.append(node("h2","기본 정보"),node("p","페이지가 제공한 미검증 정보로, 본문 해시의 대조 범위에 포함되지 않아요.","small"));
      const list = node("dl");
      for (const [name,label] of Object.entries(metadataLabels)) {
        if (value?.[name]) list.append(node("dt",label),node("dd",Array.isArray(value[name]) ? value[name].join(" · ") : value[name]));
      }
      box.append(list);
    } else if (key === "markdown") {
      box.append(node("h2","본문 Markdown"));
      if (typeof value === "string") {
        box.append(node("p","표시 " + [...value].length + "자 / 추출문 " + data.total_chars + "자", "small"));
        if (value) box.append(node("pre",value));
      }
    } else {
      const items = Array.isArray(value) ? value : [];
      box.append(node("h2",fieldLabels[key] + " · " + items.length + "개"));
      if (key === "links") box.append(node("p","미열람 · 주소를 누르면 외부 사이트가 열려요. 보관본에서 확인하는 것은 링크가 적힌 위치예요.", "small"));
      if (!items.length) box.append(node("p","표시할 항목이 없어요. 원문에 없다고 단정할 수는 없어요.","small"));
      items.forEach((row,index) => fieldItem(box,key,row,index,data,pin,hold));
    }
    target.append(box);
  }
}
function crawlPin(row, args) {
  const prefix = args.url_prefix || args.start_url;
  if (!archiveDigest(row.content_sha256) || !Number.isSafeInteger(row.total_chars) || row.total_chars < 1) return null;
  for (const address of [row.url, row.final_url ?? row.url]) {
    if (!underPrefix(address, prefix) || !validPath(new URL(address).pathname)) return null;
    const matches = path => validPath(path, true) && underPrefix(address, new URL(path, prefix).href);
    if (args.exclude_paths?.some(matches) || (args.include_paths?.length && !args.include_paths.some(matches))) return null;
  }
  return {url:row.url, offset:0, expected_content_sha256:row.content_sha256};
}
function crawlView(target, data, args) {
  target.append(node("h2","경로별 수집 · 시도 " + data.attempted + "개 · 보관 " + data.saved + "개"),
    node("p","최대 500자까지 미리 보여 줘요. 보관 추출문을 열 때 본문 해시가 일치하는지 확인해요.", "small"));
  const filters = data.path_filter;
  if (filters) {
    if (filters.start_url_included === false) target.append(node("p","경로 조건에 따라 시작 주소는 읽지 않았어요.", "notice"));
    for (const [label,omitted] of [["문서 후보",filters.omitted_candidates],["하위 사이트맵",filters.omitted_sitemaps]]) {
      const counts = Object.entries(omitted || {}).map(([key,n]) => reasonLabel(key) + " " + n + "회");
      if (counts.length) target.append(node("p",label + " 건너뜀 · " + counts.join(" · ") + " (중복 포함)", "small"));
    }
    if (filters.limits_reached?.length) target.append(node("p","수집 범위 제한 · " + filters.limits_reached.map(reasonLabel).join(" · "), "warning"));
  }
  if (data.sitemap_discovery?.truncated) target.append(node("p","사이트맵을 일부만 확인했어요.","warning"));
  warning(target,data.warnings);
  details(target,"수집 조건과 사이트맵",{...args,path_filter:filters,sitemap_discovery:data.sitemap_discovery});
  if (!data.results?.length) target.append(node("p","수집한 문서가 없어요. 경로와 최대 깊이를 확인해 주세요.", "empty"));
  for (const row of data.results || []) {
    const item = node("article",undefined,"result-card");
    item.append(node("h3",row.title || row.url || "문서"));
    displaySource(item,row.url,row.final_url);
    if ("error" in row) item.append(node("p","읽기 실패 · " + row.error, "warning"));
    else {
      item.append(node("p",row.cached ? "보관본 재사용" : "보관함에 저장","small"));
      if (quotationHeld(row)) item.append(node("p",holdMessage(row.excerpt_omission_reason),"notice"));
      else if (row.excerpt) item.append(node("pre",row.excerpt));
      const pin = crawlPin(row, args);
      if (pin) pinActions(item, row, pin, quotationHeld(row) ? holdMessage(row.excerpt_omission_reason) : undefined);
      else if (row.title) item.append(button("보관함에 제목 입력", () => {
        switchPane("archive");
        $("archive-query").value = row.title;
        $("archive-query").focus();
      }));
    }
    target.append(item);
  }
}
function usageNotice(data, target) {
  const costs = [];
  let korean = false;
  const amount = value => Number.isFinite(value) && value >= 0 ? "$" + value.toFixed(6) : "금액 미확인";
  for (const row of data.discovery?.attempts || data.attempts || []) {
    if (row.backend === "korean_ordered" ||
        (row.provider === "searxng" && row.provider_metadata?.configured_language === "ko")) korean = true;
    if (row.provider === "openai_web_search" && row.request_dispatched === true)
      costs.push("웹 검색 " + amount(row.estimated_cost_usd));
  }
  if (korean) target.append(node("p","웹 검색 설정 · 한국어 우선", "small"));
  if (data.decision_api?.calls > 0) costs.push("의미 재순위 " +
    amount(data.decision_api.input_tokens > 0 ? data.decision_api.estimated_cost_usd : null));
  if (costs.length) target.append(node("p","API 비용 추정치 · " + costs.join(" · ") + " (실제 청구액과 다를 수 있어요)", "small"));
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
function discoveryFailure(data) {
  if (data.status !== "discovery_failed" && data.status !== "error") return "";
  const attempts = data.discovery?.attempts ?? data.attempts;
  if (!Array.isArray(attempts) || !attempts.length) return "";
  const reasons = [];
  const relative = attempts.reduce((sum, row) => {
    const n = row.candidate_counts?.relative_url;
    return Number.isSafeInteger(n) && n > 0 ? sum + n : sum;
  },0);
  if (relative) reasons.push("출처를 정할 수 없는 상대주소 " + relative + "건을 제외했어요.");
  else if (attempts.some(row => row.outcome === "invalid_response"))
    reasons.push("검색 응답에서 사용할 수 있는 후보를 확인하지 못했어요.");
  if (attempts.some(row => row.provider === "ddgs" && row.provider_metadata?.yahoo_temporary_error === true))
    reasons.push("Yahoo에서 일시적인 검색 오류를 알렸어요.");
  else if (attempts.some(row => row.outcome === "ambiguous_empty_or_error"))
    reasons.push("검색 서비스가 보낸 빈 결과와 오류를 구별할 수 없어요.");
  if (!reasons.length) reasons.push("검색을 완료하지 못했어요.");
  return reasons.join(" ") + " 이미 알고 있는 공개 주소가 있다면 그 페이지에서 직접 찾아보세요.";
}
function inDeepScope(url, args) {
  if (!inResearchScope(url,args)) return false;
  // Sign-in redirects can put credentials after #. Apply the query checks there too.
  const anchor = url.indexOf("#");
  if (anchor < 0) return true;
  const params = url.slice(anchor + 1).replace(/[?#]/g,"&");
  return Boolean(publicDocumentUrl(new URL(url).origin + "/?" + params));
}
function accessHeld(row, depth=0) {
  if (!row || typeof row !== "object") return false;
  return depth > 32 || row.private || row.sign_in != null || row.restricted || row.paywalled ||
    row.login_required || row.is_public === false || row.archive_saved === false || row.archive_issue ||
    row.body_usable === false || row.quote_omission_reason || quotationHeld(row) ||
    Object.values(row).some(child => accessHeld(child,depth+1));
}
function deepReadButton(label, request, selection) {
  const read = button(label,async () => {
    if (read.disabled || webLocked()) return;
    read.disabled = true;
    read.setAttribute("aria-busy","true");
    try { await run("read_archive",request,selection); }
    finally {
      read.setAttribute("aria-busy","false");
      read.disabled = webLocked();
    }
  },"secondary deep-read");
  read.disabled = archiveLocked();
  return read;
}
function deepView(target, data, args) {
  const pages = new Map(data.sources.filter(s => inDeepScope(s.url,args)).map(s => [s.id,s]));
  const link = (parent,id) => {
    const source = pages.get(id);
    if (source) external(parent,source.url,"[" + id + "]");
  };
  function quote(parent, item) {
    const source = pages.get(item.source_id), hint = item.read_archive_hint;
    if (!source) return;
    parent.append(node("blockquote",readable(item.quote)));
    link(parent,item.source_id);
    if (hint?.url !== source.url || hint.expected_content_sha256 !== source.content_sha256 ||
        !archiveDigest(source.content_sha256)) return;
    const [start,end] = item.char_range;
    const request = {url:source.url,offset:start,max_chars:windowSize(end-start),
      expected_content_sha256:source.content_sha256};
    parent.append(deepReadButton("보관 구간 다시 읽기",request,{deep:true,start,end,text:item.quote}));
  }
  target.append(node("h2",data.status === "evidence" ? "질문과 관련된 원문" :
    data.status === "insufficient" ? "답변할 근거가 부족해요" :
    data.status === "partial" ? "일부만 확인한 답변" : "조사 결과"));
  if (data.answer) {
    for (const line of data.answer.split(/\r?\n/)) {
      const answer = node("p");
      for (const part of line.split(/(\[S\d+\])/)) {
        if (pages.has(part.slice(1,-1)) && part.startsWith("[")) link(answer,part.slice(1,-1));
        else answer.append(node("span",part));
      }
      target.append(answer);
    }
    target.append(node("p","인용 표시를 눌러 원문에서 조건과 예외를 확인하세요.","small"));
  }
  for (const claim of data.claims) {
    const card = node("article",undefined,"result-card");
    card.append(node("h3",claim.id + " · " + claim.text));
    for (const item of claim.evidence) quote(card,item);
    target.append(card);
  }
  if (pages.size) target.append(node("h3","출처"));
  for (const s of pages.values()) {
    const card = node("article",undefined,"result-card");
    external(card,s.url,"[" + s.id + "] " + (s.title || s.url));
    card.append(node("p",s.published_at ? "발행 " + s.published_at : "읽은 날 " + s.fetched_at.slice(0,10),"small"));
    if (s.notice) card.append(node("p",s.notice,"notice"));
    for (const item of data.passages) if (item.source_id === s.id) quote(card,item);
    target.append(card);
  }
  for (const issue of data.conflicts)
    target.append(node("p","엇갈린 내용 · " + issue.about + " (" + issue.claims.join(", ") + ")","warning"));
  if (data.gaps.length) target.append(node("h3","남은 질문"));
  for (const gap of data.gaps) target.append(node("p",gap));
  warning(target,data.warnings);
  const u = data.usage;
  target.append(node("p","검색 " + u.searches + "회 · " + u.pages + "쪽 · " + u.seconds +
    "초 · 모델 호출 " + u.model_requests + "회 · $" + u.usd,"small"));
}
function deepArchive(target, data, args, selection) {
  // matchesSelection checked the overlapping code points. Discard any unrelated response fields.
  const text = [...data.markdown].slice(0,selection.end - args.offset);
  const offset = args.offset + text.length;
  target.append(node("h2","보관 구간 대조"),node("p","보관 추출문 문자 범위 [" + args.offset + ", " + offset + ")","small"));
  external(target,args.url,publicDocumentUrl(args.url));
  target.append(node("pre",text.join("")));
  if (offset < selection.end) {
    const next = {...args,offset,max_chars:windowSize(selection.end - offset)};
    target.append(deepReadButton("나머지 구간 다시 읽기",next,{...selection,total:data.content_chars}));
  }
}
function buildRenderNodes(sink, data, op, args, selection) {
  if (op === "read_archive" && selection?.deep) return deepArchive(sink,data,args,selection);
  if (op === "batch_scrape") return batchView(sink,data,args);
  if (op === "scrape_url" && args.fields) return fieldsView(sink,data,args);
  if (op === "crawl_docs") return crawlView(sink,data,args);
  const web = op === "research_web" || op === "search_web";
  const discoveryIssue = web && discoveryFailure(data);
  if (web) usageNotice(data,sink);
  if (discoveryIssue) sink.append(node("p",discoveryIssue,"notice"));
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
      if (inResearchScope(s.url || s.source_url,args)) external(cSink, s.url || s.source_url);
      if (s.quote_omission_reason === "incomplete_sentence") {
        cParts.push(node("p","문장이 잘려 자동 인용을 보류했어요. 조건이나 부정 표현이 빠졌을 수 있으니 문장의 처음부터 끝까지 확인하세요.","notice"));
      } else if (quotationHeld(s)) cParts.push(node("p",holdMessage(s.quote_omission_reason),"notice"));
      if (s.navigation_only) cParts.push(node("p","이동 안내만 확인했어요. 연결된 문서는 따로 읽어 주세요.", "warning"));
      else if (s.evidence_kind === "metadata_observation") cParts.push(node("p","메타데이터에서 찾은 정보예요. 본문을 따로 확인하세요.", "small"));
      if (s.archive_saved === false) cParts.push(node("p","보관하지 않은 추출문이에요.", "small"));
      cParts.push(node("pre", text || ""));
      if (s.truncated && s.quote_omission_reason !== "incomplete_sentence") cParts.push(node("p", "이 구간은 일부만 표시됐어요. 구간 출처에서 범위를 확인해 주세요.", "warning"));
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
    const hasPdfHold = pdfReadNotice(data, sink, args);
    if (!data.sections.length && !hasPdfHold && !discoveryIssue && data.status !== "needs_query_refinement") sink.append(node("p","질문과 관련된 구간을 찾지 못했습니다. 표현이나 문서 범위를 바꿔 보세요.","empty"));
    unverifiedExcerpts(data,args,sink);
    if (op === "research_web") {
      attachmentLeads(data,args,sink);
      const filteredPages=data.limits?.decision_section_filter_omitted_pages_count;
      if(Number.isInteger(filteredPages)&&filteredPages>0)sink.append(node("p","읽은 자료 "+filteredPages+"개에서 재순위 평가로 관련 구간 후보가 모두 제외됐어요. 필요한 자료는 원문을 열어 확인해 주세요.","notice"));
      if (data.failed_urls?.length) {
        sink.append(node("h2",hasPdfHold ? "읽기 또는 분석이 완료되지 않은 자료" : "읽지 못한 자료"));
        for (const failed of data.failed_urls) {
          const item = node("article",undefined,"result-card");
          if (inResearchScope(failed.url,args)) external(item,failed.url);
          const reason = failed.error_code || failed.status;
          if (Object.hasOwn(readReasons,reason)) warning(item,reasonLabel(reason));
          warning(item,failed.error || failed.reason || failed.status || "읽기 실패");
          details(item,"실패 정보",failed);
          sink.append(item);
        }
      }
      if (data.candidates?.length) {
        sink.append(node("h2","검색 후보 · 본문 확보와 별도"));
        for (const candidate of data.candidates) sink.append(card(candidate,"search_web",args,data.pages));
      }
      details(sink,"탐구 경로와 자료 신뢰",{routing:data.routing,content_trust:data.content_trust,status:data.status});
      details(sink,"구조화 원문 정보",data.structured_metadata);
      details(sink,"전체 품질 관찰",data.quality);
    }
    details(sink,"탐색·수집 상태",{pages:data.pages,discovery:data.discovery,limits:data.limits,as_of:data.as_of,warnings:data.warnings}); return;
  }
  if (data.document || typeof data.markdown === "string" || op === "read_archive" || op === "parse_document") { documentView(sink,data.document || data,data,op,args,selection); details(sink,"읽기 시도와 판정",data.attempts); return; }
  if (data.references || data.cited_by) {
    for (const [key,label] of [["references","참고문헌"],["cited_by","피인용 문헌"]]) {const branch=data[key];if(!branch)continue;sink.append(node("h2",label+" · 반환 "+(branch.returned??branch.results?.length??0)+" / 색인 보고 "+(branch.reported_count??"미확인")));warning(sink,branch.warnings);for(const item of branch.results||[])sink.append(card(item,op));}
    if(data.next_cursor)sink.append(button("다음 인용 묶음",()=>run("explore_citations",{...args,identifier:args.identifier||graphId(data.seed)||data.seed?.id,direction:data.direction||"both",limit:data.limit_per_direction||20,cursor:data.next_cursor})));
    details(sink,"인용 색인 범위",{status:data.status,seed:data.seed,next_cursor:data.next_cursor}); return;
  }
  const list = Array.isArray(data) ? data : data.results || data.entries || data.outlets || data.sources || data.sites;
  if (Array.isArray(list)) {
    for (const item of list) sink.append(card(typeof item === "string"?{title:item}:item,op,args));
    if (!list.length && !discoveryIssue) sink.append(node("p","조건에 맞는 결과가 없습니다. 자료원 상태도 함께 확인하세요.","empty"));
  }
  else sink.append(node("pre",JSON.stringify(data,null,2)));
  details(sink,"자료원·검색 진단", {status:data.status,sources:!Array.isArray(data.sources)?data.sources:undefined,routing:data.routing,match_diagnostics:data.match_diagnostics,discovery:data.discovery,attempts:op === "search_web" ? data.attempts : undefined,truncated:data.truncated});
}
function focusResults() {
  results.tabIndex = -1;
  results.focus?.({preventScroll:true});
  results.scrollIntoView?.({block:"start"});
}
function render(data, op, args={}, selection) {
  const deep = op === "deep_research";
  if (deep && accessHeld(data)) {
    clear(results);
    readingList = null;
    error("공개 범위를 확인할 수 없어 조사 결과를 표시하지 않았어요.");
    return;
  }
  if (op === "read_archive" && selection?.deep && !matchesSelection(data,args,selection)) {
    readingList = null;
    clear(results);
    error("공개 범위나 보관 구간과 인용문의 일치 여부를 확인할 수 없어 조사 결과를 닫았어요.");
    return;
  }
  if (data?.private || op?.startsWith("login_")) return;
  if (op === "read_archive" && !selection?.deep && !matchesSelection(data, args, selection)) {
    error("보관한 추출문이나 요청한 구간을 확인할 수 없어 표시하지 않았어요.");
    return;
  }
  clear(results);
  const out = [];
  const sink = { append(...items) { out.push(...items); } };
  const reader = op === "batch_scrape" || (op === "scrape_url" && args.fields) ||
    op === "crawl_docs" || deep;
  const detail = op === "read_archive" || op === "parse_document";
  if (reader || op === "research_web") readingList = {data,op,args};
  else if (!detail) readingList = null;
  else if (readingList) {
    const previous = readingList;
    out.push(button("읽기 결과로 돌아가기", () => {
      renderSeq++;
      $("error").hidden = true;
      render(previous.data,previous.op,previous.args);
      results.focus?.();
    }, "quiet"));
  }
  if (deep) deepView(sink,data,args);
  else buildRenderNodes(sink,data,op,args,selection);
  if (out.length) results.append(...out);
  if (reader || (readingList && detail)) focusResults();
}
function setText(id, text) {
  const field = $(id);
  if (field.textContent !== text) field.textContent = text;
}

function connectionRows() {
  if (status.solo) {
    const connection = !status.tunnel_checked ? "설정하지 않음" : status.tunnel_ready ? "연결됨" : "연결하는 중";
    return [["ChatGPT 연결", connection], ["사용 방식", "이 PC 전용"]];
  }
  return [
    ["터널 상태", status.tunnel_checked ? (status.tunnel_ready ? "앱 연결 준비됨" : "연결 확인 필요") : "이 화면에서 확인하지 않음"],
    ["컴퓨터 전환", status.shared_execution ? "다른 PC로 옮기기 전에 이 앱을 종료하세요" : "공유 연결 미설정"],
  ];
}

function localDay(date) {
  // Compare calendar dates, including days with a daylight saving change.
  return Date.UTC(date.getFullYear(), date.getMonth(), date.getDate()) / 86400000;
}

function backupTime(value, relative = false) {
  const date = new Date(value);
  if (!value || !Number.isFinite(date.getTime())) return "시간 확인 필요";
  const pad = n => String(n).padStart(2, "0");
  const day = `${date.getFullYear()}년 ${date.getMonth()+1}월 ${date.getDate()}일`;
  const time = `${day} ${pad(date.getHours())}:${pad(date.getMinutes())}`;
  if (!relative) return time;
  const days = localDay(new Date()) - localDay(date);
  if (days < 0) return time;
  return time + " (" + (days === 0 ? "오늘" : days === 1 ? "어제" : days + "일 전") + ")";
}

let backupAction = null;
let lastBackupKey = null;

function backupRunning() {
  return status?.solo && (backupAction?.op === "backup_start" ||
    ["preparing","uploading","cancelling","releasing"].includes(status.backup?.phase));
}

function backupLocked(phase) {
  return Boolean(backupAction) || phase === "cancelling" || phase === "releasing";
}

function backupMessage({phase, done, total, result}) {
  if (phase === "preparing") return "백업할 자료를 정리하고 있습니다. 몇 분 걸릴 수 있습니다.";
  if (phase === "cancelling") return "백업을 멈추고 있습니다.";
  if (phase === "uploading") {
    const mb = bytes => Math.round(bytes / 1_000_000);
    return `암호화한 자료를 올리고 있습니다. ${mb(done)} / ${mb(total)} MB`;
  }
  return result ? result.message + " · " + backupTime(result.at) : "";
}

function renderBackup() {
  const backup = status.backup;
  const key = JSON.stringify([backup, localDay(new Date()), Boolean(backupAction)]);
  if (lastBackupKey === key) return;
  lastBackupKey = key;
  $("backup-controls").hidden = !backup.available;
  $("backup-reason").hidden = backup.available;
  setText("backup-reason", backup.reason || "");
  if (!backup.available) return;

  const {phase, last_saved_at, done, total, result} = backup;
  setText("backup-last", last_saved_at ? "마지막 백업: " + backupTime(last_saved_at, true) : "아직 백업한 적이 없습니다.");
  $("backup-message").className = phase === "idle" && result?.kind === "failed" ? "warning" : "";
  setText("backup-message", backupMessage(backup));
  const progress = $("backup-progress");
  progress.hidden = phase !== "uploading";
  if (!progress.hidden) {
    progress.max = total;
    progress.value = done;
  }
  setText("backup-action", phase === "releasing" ? "권한 반납 중" : phase === "idle" ? "지금 백업" : "백업 멈추기");
  // Keep the same focusable control through the entire run.
  $("backup-action").setAttribute("aria-disabled", String(backupLocked(phase)));
}

async function changeBackup(event) {
  // A quick reply can change the label before the second click of a double-click.
  if (event?.detail > 1) return;
  const backup = status?.backup;
  if (!status?.solo || appStopped || !backup?.available || backupLocked(backup.phase)) return;
  backupAction = {op:backupRunning() ? "backup_cancel" : "backup_start", complete:false};
  setText("backup-error", "");
  renderBackup();
  try {
    await api(backupAction.op, {}, true);
  } catch (e) {
    setText("backup-error", e.message);
  }
  // A poll already in flight may still describe the state before the command.
  backupAction.complete = true;
  await refreshStatus();
}
$("backup-action").addEventListener("click", changeBackup);

let copySeq = 0;
function clearLocalCopy() {
  copySeq++;
  clear($("manual-copy"));
  setText("copy-message", "");
}

async function copyLocal(kind) {
  if (appStopped || activePane !== "status" || !status?.solo || !status.local_api) return;
  clearLocalCopy();
  const seq = copySeq;
  const isKey = kind === "key";
  let text;
  try {
    text = isKey ? (await api("local_api_key", {}, true)).key : status.local_api[kind + "_url"];
  } catch (e) {
    if (seq === copySeq) setText("copy-message", e.message);
    return;
  }
  if (seq !== copySeq) return;
  if (typeof text !== "string" || !text) {
    setText("copy-message", "복사할 값을 받지 못했습니다. 다시 시도해 주세요.");
    return;
  }
  try {
    await navigator.clipboard.writeText(text);
    if (seq === copySeq) setText("copy-message", isKey ? "키를 복사했습니다. 비밀번호처럼 다뤄 주세요." : "주소를 복사했습니다.");
  } catch {
    if (seq !== copySeq) return;
    const field = node("input");
    field.readOnly = true;
    field.autocomplete = "off";
    field.setAttribute("aria-label", isKey ? "API 키" : "주소");
    field.value = text;
    setText("copy-message", "자동으로 복사하지 못했습니다. 선택된 값을 직접 복사해 주세요.");
    $("manual-copy").append(field);
    field.focus();
    field.select();
  }
}
for (const kind of ["base","mcp","key"]) $("copy-" + kind).addEventListener("click", () => copyLocal(kind));

function renderStatusOptions(previous) {
  const solo = status.solo === true;
  if (previous?.connection_transfer_available !== status.connection_transfer_available || !previous)
    $("connection-export-form").hidden = status.connection_transfer_available !== true;
  if (!solo && !previous?.solo) return;
  if (solo !== previous?.solo || status.backup?.available !== previous?.backup?.available) {
    $("backup-card").hidden = !solo;
    const key = solo && status.backup?.available === true;
    $("transfer-intro").hidden = $("transfer-note").hidden = key;
    $("backup-key-intro").hidden = $("backup-key-note").hidden = !key;
  }
  const local = solo && status.local_api;
  if (solo !== previous?.solo || local?.base_url !== previous?.local_api?.base_url ||
      local?.mcp_url !== previous?.local_api?.mcp_url) {
    clearLocalCopy();
    $("local-api-card").hidden = !local;
    setText("local-base", local?.base_url || "");
    setText("local-mcp", local?.mcp_url || "");
  }
  if (solo) renderBackup();
}

function statusDelay() {
  if (status?.archive_sync) return 500;
  if (!token) return 0;
  if (backupRunning()) return 1000;
  if (status?.backup?.release_pending) return 10000;
  if (status?.solo && status.tunnel_checked) return status.tunnel_ready ? 30000 : 10000;
  return 0;
}

function shutdownMessage() {
  if (backupRunning()) return "백업 중입니다. 종료하면 진행 중인 전송을 멈춥니다. 이미 저장된 백업은 그대로입니다. 앱을 종료할까요?";
  return status?.remote_connections_stop_with_app ? "이 앱의 원격 연결도 종료될 수 있습니다. 앱을 종료할까요?" : "앱 서버를 종료할까요?";
}

async function refreshStatus() {
  if (statusInFlight || appStopped) return;
  statusInFlight = true;
  const afterBackup = backupAction?.complete;
  try {
    const quiet = status?.solo || (activePane === "web" && $("web-kind").value === "deep_research");
    const nextStatus = await api("status",{},quiet);
    if (appStopped) return;
    const modelChanged = status?.llm_enabled !== nextStatus.llm_enabled;
    const previous = status;
    if (afterBackup) backupAction = null;
    status = nextStatus;
    if (modelChanged && deepVisible()) webSourceMode();
    setText("connection", status.status==="ready"?"준비됨 · v"+status.version:({preparing:"보관함 준비 중",starting:"시작 중",stopping:"보관함 저장·종료 중",archive_error:"준비 확인 필요",archive_pending:"저장·반납 확인 필요",stopped:"종료됨"}[status.status]||status.status));
    const sync=status.archive_sync;
    const bannerKey = JSON.stringify(sync ? [status.status, status.banners || [], status.archive_error || null, sync.message || null, sync.unpublished_original_count || 0, sync.done || 0, sync.total || 0, Boolean(sync.conflict)] : [status.status, status.banners || []]);
    if (bannerKey !== lastBannerKey) {
      lastBannerKey = bannerKey;
      const bannerNodes = [];
      for(const b of status.banners||[])bannerNodes.push(node("p",b,"notice"));
      if(sync){
        const hidePreparing = status.status === "archive_error" && Boolean(status.archive_error);
        if(!hidePreparing){
          bannerNodes.push(node("p",sync.message||"보관함 상태를 확인하고 있습니다.","notice"));
          if(Number.isInteger(sync.unpublished_original_count)&&sync.unpublished_original_count>0)bannerNodes.push(node("p",`수집 중 남은 미게시 임시 파일 ${sync.unpublished_original_count}개는 이 PC에 보존했어요. 보관함의 정상 원본과 구분하며 자동 삭제하거나 전송하지 않습니다.`,"notice"));
          if(Number.isFinite(sync.total)&&sync.total>0){const progress=node("progress");progress.max=sync.total;progress.value=sync.done||0;progress.setAttribute("aria-label","보관함 준비·저장 진행률");bannerNodes.push(progress,node("span",`${sync.done||0} / ${sync.total}`,"small"));}
        }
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
        readerMode();
        if (disabled && activePane === "login") leaveLogin(false);
        if (!disabled && activePane === "login") refreshProfiles();
        if (!disabled && activePane === "monitors") refreshMonitors();
      }
      $("shutdown").textContent=["archive_pending","archive_error"].includes(status.status)?"화면 닫고 복구 기록 보존":"앱 종료";
      if(status.status==="stopped"){showShutdown();return;}
    }
    if (activePane === "monitors" && (!status.solo || !previous?.solo)) monitorControls();
    renderStatusOptions(previous);
    const validDeviceLabel = status.shared_execution && /^크롤러 PC-[0-9a-f]{4}$/.test(status.device_label || "") ? status.device_label : null;
    const statusCardKey = JSON.stringify([status.status, status.version, status.backend_connected, status.backend_mode, status.ui_port, status.backend_port, status.browser_rendering, status.openai_decisions, status.openai_decisions_mode, status.openai_web_search, status.openai_web_search_mode, status.ddgs_search, status.web_search_policy, status.tunnel_checked, status.tunnel_ready, status.shared_execution, status.solo, validDeviceLabel, status.keys_configured, status.keyed_search_providers]);
    const ready = status.status === "ready" && Array.isArray(status.keyed_search_providers) &&
      status.keyed_search_providers.every(name => keyedProviders.includes(name));
    if (statusCardKey !== lastStatusCardKey || ready !== webSearchReady) {
      webSearchReady = ready;
      webSourceMode();
    }
    if (statusCardKey !== lastStatusCardKey) {
      lastStatusCardKey = statusCardKey;
      const c=$("status-card");clear(c);const cardParts=[];const cardSink={append(...items){cardParts.push(...items);}};const d=node("dl");const dlParts=[];const rows=[["앱 상태",({ready:"준비됨",preparing:"보관함 준비 중",starting:"시작 중",stopping:"종료 중",archive_error:"준비 확인 필요",archive_pending:"저장·반납 확인 필요",stopped:"종료됨"}[status.status]||status.status)],["앱 버전",status.version],["백엔드 연결",(status.backend_connected===false?"연결 재확인 필요":({owned_ephemeral:"앱 전용 서버",owned_8765:"앱이 시작한 원격 연결 서버",reused:"신원을 확인한 기존 서버"}[status.backend_mode]||status.backend_mode))],["UI 주소","127.0.0.1:"+status.ui_port],["백엔드 포트",status.backend_port],["원문 자바스크립트 렌더링",status.browser_rendering?"사용":"꺼짐"],["의미 재순위 (Decisions API)",status.openai_decisions?(status.openai_decisions_mode==="on"?"사용":"사용 (자동)"):(status.openai_decisions_mode==="off"?"꺼짐 (비활성 설정)":"꺼짐 (OpenAI 키 미설정)")],["OpenAI 웹 검색",status.openai_web_search?"사용 (API 과금 가능)":(status.openai_web_search_mode==="on"?"꺼짐 (OpenAI 키 미설정)":"꺼짐")],["DDGS 웹 검색",status.ddgs_search?"사용":"꺼짐"],["웹 검색 정책",({fallback:"필요 시 다음 공급자",parallel:"병렬"}[status.web_search_policy]||status.web_search_policy)],...connectionRows()];if(validDeviceLabel)rows.push(["이 PC 표시",validDeviceLabel]);for(const [label,value] of rows)dlParts.push(node("dt",label),node("dd",value));d.append(...dlParts);cardParts.push(d);details(cardSink,"자료원 키 설정 여부",status.keys_configured);c.append(...cardParts);
    }
  } catch(e) {
    if (!appStopped) {
      if (webSearchReady || !status?.solo) {
        webSearchReady = false;
        webSourceMode();
      }
      setText("connection", shutdownRequested ? "종료 결과 미확인" : "연결 확인 필요");
      if (status?.solo) {
        // A failed background poll must not move focus away from the current task.
        if (lastBannerKey !== null) $("banners").append(node("p", e.message, "warning"));
        lastBannerKey = null;
        return;
      }
      error(shutdownRequested ? "앱 연결이 닫혔습니다. 보관함 저장·권한 반납의 완료는 확인하지 못했습니다. 다음 실행에서 복구 상태를 확인하세요." : e.message);
    }
  }
  finally {
    statusInFlight = false;
    if (!appStopped) {
      if (statusTimer !== null) clearTimeout(statusTimer);
      const delay = statusDelay();
      if (backupAction?.complete && !afterBackup) await refreshStatus();
      else statusTimer = delay ? setTimeout(refreshStatus, delay) : null;
    }
  }
}
for(const [id,label] of sources){const l=node("label"),i=node("input");i.type="checkbox";i.value=id;l.append(i,document.createTextNode(label));$("source-options").append(l);}
document.querySelectorAll("nav button").forEach(b => {
  if (b.dataset.pane === activePane) b.setAttribute("aria-current","page");
  b.addEventListener("click",() => switchPane(b.dataset.pane));
});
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
function archiveLocked() {
  return appStopped || Boolean(status?.archive_sync && status.status !== "ready");
}
function webLocked() {
  return archiveLocked() || ($("web-kind").value === "deep_research" && deepBusy);
}
function webMode() {
  attemptRange();
  const kind = $("web-kind").value;
  const research = kind === "research_web", deep = kind === "deep_research";
  const ordinary = research || kind === "search_web";
  const locked = webLocked();
  document.querySelectorAll("#results .deep-read:not([aria-busy=true])").forEach(e => { e.disabled = archiveLocked(); });
  $("web-query").maxLength = research || deep ? 2000 : kind === "search_filings" ? 200 : kind === "search_news" ? 300 : 500;
  $("web-query").disabled = locked;
  $("web-form").setAttribute("aria-busy", String(deep && deepBusy));
  $("web-submit").textContent = deep ? (deepBusy ? "조사 중…" : "심층 조사 시작") : "자료 찾기";
  $("web-submit").setAttribute("aria-describedby", deep ? "web-cost deep-help deep-scope" : "web-cost");
  for (const [id,enabled] of [["web-research-options",research],["deep-options",deep]]) {
    $(id).hidden = !enabled;
    $(id).querySelectorAll("input,textarea,select").forEach(e => { e.disabled = !enabled || locked; });
  }
  $("deep-options").disabled = !deep || locked;
  $("deep-progress").hidden = !deep || !deepBusy;
  for (const [id,enabled] of [["category",ordinary],["domains",ordinary || deep],
                              ["language",ordinary || deep],["limit",!research && !deep]]) {
    $("web-" + id + "-control").hidden = !enabled;
    $("web-" + id).disabled = !enabled || locked;
  }
  webSourceMode();
}
function webSourceMode(){
  const scoped=["web-urls","web-root","web-site"].some(id=>$(id).value.trim());
  const source=$("web-sources");
  source.disabled = $("web-kind").value !== "research_web" || scoped || archiveLocked();
  source.title=scoped?"주소나 사이트 범위를 입력하면 그 범위에서 읽어요. 자료 경로는 검색할 때만 선택합니다.":"검색할 자료 경로를 선택하세요.";
  source.setAttribute("aria-description",source.title);
  const kind = $("web-kind").value;
  const deep = kind === "deep_research";
  const direct = deep && $("deep-only").checked;
  const search = kind === "search_web" || (kind === "research_web" && !scoped && source.value === "web");
  const discover = search || (deep && !direct);
  if (deep) {
    $("deep-urls").setAttribute("aria-required",String(direct));
    $("deep-scope").textContent = direct ? "입력한 공개 주소만 읽고 검색과 링크 탐색은 하지 않아요." :
      "주소가 있으면 그 주소부터 읽어요. 주소가 없거나 AI 모델을 쓰면 웹에서도 찾고, 검색어와 도메인이 외부로 전송될 수 있어요.";
    const enabled = status?.llm_enabled === true;
    $("deep-model-control").hidden = !enabled;
    $("deep-no-model").hidden = enabled;
    if (!enabled) $("deep-model").checked = false;
    $("deep-price").textContent = "$" + deepPrices[$("deep-effort").value];
  }
  const messages = [];
  const names = keyedProviders.filter(name =>
    Array.isArray(status?.keyed_search_providers) && status.keyed_search_providers.includes(name));
  if (discover && !webSearchReady) messages.push("검색 서비스 설정을 확인한 뒤 검색할 수 있어요.");
  if (discover && names.length) {
    messages.push("검색어와 도메인 필터가 API 키를 설정한 검색 서비스(" + names.join(", ") +
      ")에 전송돼요. 그 서비스의 한도와 요금이 적용돼요.");
  }
  const services = [];
  if (status?.openai_web_search && search) services.push("웹 검색");
  if (status?.openai_decisions && kind === "research_web") services.push("의미 재순위");
  if (services.length) messages.push("현재 설정에서는 OpenAI " + services.join("·") +
    " API 사용료가 발생할 수 있어요. 공개 주소만 읽으려면 ‘주소로 읽기’를 선택하세요.");
  const notice = $("web-cost");
  notice.hidden = !messages.length;
  const text = messages.join(" ");
  if (notice.textContent !== text) notice.textContent = text;
  $("web-submit").disabled = webLocked() || (discover && !webSearchReady);
}
function deepDomain(value) {
  if (/[/:?#]/.test(value)) return null;
  const href = publicDocumentUrl("https://" + value);
  if (!href) return null;
  const host = new URL(href).hostname.replace(/\.$/, "");
  const labels = host.split(".");
  if (host.length > 253 || labels.length < 2 || labels.every(s => /^\d+$/.test(s))) return null;
  return labels.every(s => /^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$/.test(s)) ? host : null;
}
function webDomains() {
  const raw = $("web-domains").value.trim();
  return raw ? raw.split(",").map(s => s.trim()) : [];
}
function deepArgs() {
  const invalid = (id, message) => { error(message); $(id).focus(); return null; };
  const query = $("web-query").value.trim();
  if (!query || [...query].length > 2000)
    return invalid("web-query","심층 조사 질문을 1~2000자로 입력해 주세요.");
  const args = {query,only_urls:$("deep-only").checked,effort:$("deep-effort").value,
    use_model:status?.llm_enabled === true && $("deep-model").checked};
  const language = $("web-language").value.trim();
  if (language && !/^[a-z]{2,3}(?:-[A-Za-z]{2})?$/.test(language))
    return invalid("web-language","언어 힌트는 ko, en, ko-KR 같은 형식으로 입력해 주세요.");
  optional(args,"language",language);
  const domains = webDomains();
  if (domains.length) {
    args.domains = [...new Set(domains.slice(0,10).map(deepDomain))];
    if (domains.length > 10 || args.domains.includes(null))
      return invalid("web-domains","IP 주소와 URL을 제외하고 공개 도메인 이름만 쉼표로 구분해 최대 10곳까지 입력해 주세요.");
  }
  const urls = lines("deep-urls");
  if (urls.length) {
    if (urls.length > 20 || urls.some(url => !inDeepScope(url,args)))
      return invalid("deep-urls","지정한 범위에 맞는 공개 HTTP 또는 HTTPS 주소만 최대 20개까지 입력해 주세요.");
    args.urls = urls;
  }
  if (!args.urls && args.only_urls) return invalid("deep-urls","읽을 공개 주소를 한 개 이상 입력해 주세요.");
  return args;
}
function deepVisible() {
  return activePane === "web" && $("web-kind").value === "deep_research" && !appStopped;
}
function resumeDeep() {
  clearTimeout(deepTimer);
  if (!deepVisible()) return;
  webMode();
  if (deepId) pollDeep();
}
async function pollDeep(cancel=false) {
  clearTimeout(deepTimer);
  if (!deepId || !deepVisible()) return;
  if (archiveLocked()) {
    deepTimer = setTimeout(pollDeep,2000);
    return;
  }
  const seq = ++deepSeq;
  $("deep-stop").disabled = cancel || archiveLocked();
  try {
    const reply = await api("deep_research",{run_id:deepId,cancel},true);
    if (seq === deepSeq && !appStopped) showDeep(reply);
  } catch (e) {
    if (seq !== deepSeq || appStopped) return;
    if (e.status >= 400 && e.status < 500) return endDeep(e.message);
    $("deep-step").textContent = "진행 상황을 잠시 뒤 다시 확인할게요. " + e.message;
    $("deep-stop").disabled = archiveLocked();
    deepTimer = setTimeout(pollDeep,5000);
  }
}
function endDeep(message) {
  deepBusy = false;
  deepId = null;
  sessionStorage.removeItem(deepKey);
  webMode();
  if (message && deepVisible()) error(message);
}
function showDeep(reply) {
  if (reply.status === "running") {
    deepId = reply.run_id;
    sessionStorage.setItem(deepKey,deepId);
    const p = reply.progress;
    const steps = {plan:"질문을 나눠요",search:"자료를 찾아요",read:"원문을 읽어요",check:"근거를 대조해요",
      write:"답변을 작성해요",done:"정리하고 있어요"};
    $("deep-step").textContent = (steps[p.step] || "차례를 기다려요") + " · " + (p.pages || 0) +
      "쪽 읽음 · 주장 " + (p.claims || 0) + "개 · " + (p.seconds || 0) + "초";
    $("deep-stop").disabled = archiveLocked();
    if (deepVisible()) deepTimer = setTimeout(pollDeep,1500);
    return;
  }
  if (!deepVisible()) {
    deepId = reply.run_id;
    return;
  }
  endDeep();
  if (reply.status === "cancelled") results.append(node("p","조사를 중단했어요."));
  else render(reply,"deep_research",deepScope);
}
async function submitDeep() {
  const args = deepArgs();
  if (!args || (!args.only_urls && !webSearchReady)) return;
  deepBusy = true;
  deepScope = args;
  renderSeq++;
  readingList = null;
  clear(results);
  $("deep-step").textContent = "조사를 시작해요.";
  $("deep-stop").disabled = true;
  webMode();
  try {
    const reply = await api("deep_research",args);
    if (!appStopped) showDeep(reply);
  } catch (e) { endDeep(e.message); }
}
$("deep-stop").addEventListener("click",() => pollDeep(true));
$("web-sources").addEventListener("change",webSourceMode);
for (const id of ["web-urls","web-root","web-site","deep-urls","deep-only","deep-effort"])
  $(id).addEventListener("input",webSourceMode);
$("web-kind").addEventListener("change", () => {
  if (activePane === "web") {
    renderSeq++;
    readingList = null;
    clear(results);
    $("error").hidden = true;
  }
  webMode();
  resumeDeep();
});
webMode();
$("web-form").addEventListener("submit",e=>{
  e.preventDefault();
  if (webLocked() || e.submitter?.disabled) return;
  // Restored form values may change the route without an input event.
  const notice = $("web-cost"), previous = notice.textContent;
  webSourceMode();
  if (!notice.hidden && previous !== notice.textContent) {
    error("검색 서비스와 비용 안내가 바뀌었어요. 확인한 뒤 다시 제출해 주세요.");
    return;
  }
  const op = $("web-kind").value;
  if (op === "deep_research") return submitDeep();
  const a = {};
  a[op === "search_filings" ? "company" : "query"] = $("web-query").value;
  if (op === "research_web") {
    Object.assign(a,intentArgs("web"));
    a.max_pages = number("web-max-pages");
    const raw = $("web-max-read-attempts").value.trim();
    const range = attemptRange();
    if (!range || (raw && (!/^\d+$/.test(raw) || Number(raw) < a.max_pages || Number(raw) > 2 * a.max_pages))) {
      $("web-research-options").open = true;
      error(range ? "최대 읽기 시도 횟수를 비워 두거나 " + range + " 사이의 정수로 입력해 주세요." : $("web-attempt-range").textContent);
      return;
    }
    if (raw) a.max_read_attempts = Number(raw);
    a.max_sections = number("web-max-sections");
    a.max_chars_per_section = number("web-section-chars");
    a.ttl_hours = number("web-ttl");
    a.save_to_archive = $("web-archive").checked;
    a.include_candidates = $("web-candidates").checked;
    const urls = lines("web-urls");
    if (urls.length) a.urls = urls;
    optional(a,"root_url",$("web-root").value.trim());
    optional(a,"site",$("web-site").value.trim());
    if (!a.urls && !a.root_url && !a.site) a.sources = [$("web-sources").value];
  } else a.limit = number("web-limit");
  if (op === "research_web" || op === "search_web") {
    optional(a,"language",$("web-language").value.trim());
    a.category = $("web-category").value;
    const domains = webDomains().filter(Boolean);
    if (domains.length) a.domains = domains;
  }
  if (op === "search_news") a.fetch_body = false;
  run(op,a);
});
$("list-sources").addEventListener("click",()=>run("list_sources",{}));$("list-news").addEventListener("click",()=>run("list_news_outlets",{}));
const readerModes = {batch_scrape:"reader-batch", scrape_url:"reader-fields", crawl_docs:"reader-crawl"};
const fieldLabels = {metadata:"기본 정보", links:"본문 링크", tables:"표", markdown:"본문 Markdown"};
function lines(id) { return $(id).value.split(/\r?\n/).map(s => s.trim()).filter(Boolean); }
function readerMode() {
  const mode = $("reader-mode").value;
  const locked = readerBusy || Boolean(status?.archive_sync && status.status !== "ready");
  $("reader-mode").disabled = locked;
  for (const [key,id] of Object.entries(readerModes)) {
    $(id).hidden = mode !== key;
    $(id).disabled = locked || mode !== key;
  }
  const submit = $("reader-submit");
  submit.disabled = locked;
  let summary;
  if (mode === "batch_scrape") {
    const save = $("batch-save").checked;
    summary = "입력 " + lines("batch-urls").length + "/5개 · 전체 처리 기준 60초, HTTP 요청 24회, 응답 본문 24 MiB";
    submit.textContent = save ? "읽고 보관" : "저장 없이 읽기";
  } else if (mode === "scrape_url") {
    summary = "웹페이지 1곳 · 선택 결과 최대 48 KiB · 추출문 보관";
    submit.textContent = "선택 항목 읽고 보관";
  } else {
    const pages = number("crawl-pages"), depth = number("crawl-depth");
    summary = Number.isInteger(pages) && pages >= 1 && pages <= 50 ?
      "최대 " + (depth === 0 ? 1 : pages) + "개 문서 · 추출문 보관 · 24시간 이내 보관본 재사용 가능" :
      "문서 수를 1~50 사이로 정해 주세요.";
    submit.textContent = "경로 수집하고 보관";
  }
  if ($("reader-cost").textContent !== summary) $("reader-cost").textContent = summary;
}
function validPath(value, filter = false) {
  try {
    const path = decodeURIComponent(value);
    return [...value].length <= (filter ? 512 : 4096) && path.startsWith("/") &&
      !path.includes("//") && !/[\\%?#;\p{C}\u2028\u2029]/u.test(path) &&
      (!filter || !/[*[\]{}|^$()]/.test(path)) &&
      path.split("/").length === value.split("/").length &&
      path.normalize("NFKC") === path.normalize("NFC") &&
      path.split("/").every(segment => segment !== "." && segment !== ".." && segment.trim() === segment);
  } catch (_) { return false; }
}
function readerProblem(id, message) {
  const note = $("reader-error");
  note.textContent = message;
  note.hidden = false;
  invalidReaderControl = $(id);
  invalidReaderControl.setAttribute("aria-invalid","true");
  invalidReaderControl.setAttribute("aria-errormessage","reader-error");
  invalidReaderControl.focus();
}
function readerArgs(mode) {
  const urlHelp = "로그인 정보나 키가 없는 공개 http 또는 https 주소를 입력해 주세요. 주소당 최대 4,096자예요.";
  if (mode === "batch_scrape") {
    const urls = lines("batch-urls"), count = number("batch-chars");
    if (!urls.length || urls.length > 5) return readerProblem("batch-urls", "주소를 한 줄에 하나씩 1~5개 입력해 주세요.");
    const bad = urls.findIndex(raw => !publicDocumentUrl(raw));
    if (bad !== -1) return readerProblem("batch-urls", (bad+1) + "번째 주소를 확인하세요. " + urlHelp);
    if (!Number.isInteger(count) || count < 100 || count > 12000)
      return readerProblem("batch-chars", "주소당 글자 수는 100~12,000 사이의 정수로 입력해 주세요.");
    return {urls, max_chars_per_page:count, save_to_archive:$("batch-save").checked};
  }
  if (mode === "scrape_url") {
    const url = $("fields-url").value.trim();
    if (!publicDocumentUrl(url)) return readerProblem("fields-url", urlHelp);
    const fields = Object.keys(fieldLabels).filter(key => $("fields-" + key).checked);
    if (!fields.length) return readerProblem("fields-metadata", "읽을 항목을 하나 이상 선택해 주세요.");
    return {url, fields};
  }
  if (mode !== "crawl_docs") return readerProblem("reader-mode", "읽기 방법을 선택해 주세요.");
  const start_url = $("crawl-start").value.trim(), prefix = $("crawl-prefix").value.trim();
  const max_pages = number("crawl-pages"), max_depth = number("crawl-depth");
  const args = {start_url, max_pages, max_depth};
  optional(args, "url_prefix", prefix);
  for (const [id, url] of [["crawl-start",start_url],["crawl-prefix",prefix || start_url]]) {
    if (!publicDocumentUrl(url)) return readerProblem(id,urlHelp);
    // Inspect the literal spelling before URL() can resolve dot segments.
    const path = url.split(/[?#]/)[0].replace(/^https?:\/\/[^/]+/i, "");
    if (!validPath(path || "/")) return readerProblem(id, "경로에 .. 또는 중복된 / 등이 있는지 확인해 주세요.");
  }
  if (prefix && !underPrefix(start_url,prefix))
    return readerProblem("crawl-prefix", "시작 URL을 포함하는 같은 사이트의 상위 주소를 입력해 주세요. 프로토콜과 포트도 같아야 해요.");
  for (const name of ["include","exclude"]) {
    const id = "crawl-" + name, values = lines(id);
    if (values.length > 16 || values.some(path => !validPath(path, true)))
      return readerProblem(id, "/로 시작하는 실제 경로를 최대 16개 적어 주세요. 경로마다 512자 이내로, *, ?, .. 없이 입력하세요.");
    if (values.length) args[name + "_paths"] = values;
  }
  if (!Number.isInteger(max_pages) || max_pages < 1 || max_pages > 50)
    return readerProblem("crawl-pages", "문서 수를 1~50 사이의 정수로 입력해 주세요.");
  if (!Number.isInteger(max_depth) || max_depth < 0 || max_depth > 5)
    return readerProblem("crawl-depth", "깊이를 0~5 사이의 정수로 입력해 주세요.");
  return args;
}
function updateReader() {
  $("reader-error").hidden = true;
  if (invalidReaderControl) {
    invalidReaderControl.removeAttribute?.("aria-invalid");
    invalidReaderControl.removeAttribute?.("aria-errormessage");
    invalidReaderControl = null;
  }
  readerMode();
}
$("reader-mode").addEventListener("change", () => {
  if (activePane === "reader") {
    renderSeq++;
    readingList = null;
    clear(results);
    $("error").hidden = true;
  }
  updateReader();
});
$("reader-form").addEventListener("input", updateReader);
$("reader-form").addEventListener("submit", async event => {
  event.preventDefault();
  if (readerBusy || appStopped || (status?.archive_sync && status.status !== "ready")) return;
  updateReader();
  const mode = $("reader-mode").value, args = readerArgs(mode);
  if (!args) return;
  readerBusy = true;
  readerMode();
  try { await run(mode,args); }
  finally { readerBusy = false; if (!appStopped) readerMode(); }
});
readerMode();
function docScope(){const a={};if($("docs-root").value)a.root_url=$("docs-root").value;else if($("docs-site").value)a.site=$("docs-site").value;return a;}
$("docs-form").addEventListener("submit",e=>{e.preventDefault();const a={...docScope(),...intentArgs("docs"),query:$("docs-query").value};const urls=$("docs-urls").value.split(/\r?\n/).map(s=>s.trim()).filter(Boolean);if(urls.length)a.urls=urls;run("query_docs",a);});
$("docs-map").addEventListener("click",()=>run("map_docs",{...docScope(),filter:$("docs-query").value,limit:100}));$("docs-registry").addEventListener("click",()=>run("map_docs",{}));
function rangeArgs(){const a={};optional(a,"pages",$("document-pages").value);optional(a,"chapters",$("document-chapters").value);const mode=$("document-pdf-mode").value;optional(a,"pdf_mode",mode==="auto"?"":mode);return a;}
$("document-form").addEventListener("submit",e=>{e.preventDefault();if(!$("document-url").value){error("문서 URL을 입력하세요.");return;}run("parse_document",{url_or_path:$("document-url").value,...rangeArgs()});});
$("inbox-list").addEventListener("click",async()=>{try{const d=await api("inbox_list");clear($("inbox-files"));const opts=[];for(const name of d.files||[]){const o=node("option",name);o.value=name;opts.push(o);}if(!opts.length)opts.push(node("option","선택할 문서가 없습니다."));$("inbox-files").append(...opts);$("inbox-note").textContent=d.note||"";}catch(e){error(e.message);}});
$("inbox-parse").addEventListener("click",()=>run("inbox_parse",{name:$("inbox-files").value,...rangeArgs()}));$("inbox-open").addEventListener("click",()=>run("open_inbox",{}));
async function ocrAction(op){try{const d=await api(op);$("ocr-message").textContent=d.message;$("ocr-install").hidden=!d.can_install;}catch(e){error(e.message);}}
$("ocr-status").addEventListener("click",()=>ocrAction("ocr_status"));$("ocr-install").addEventListener("click",()=>{$("ocr-install").hidden=true;$("ocr-message").textContent="글자 인식 모델을 내려받고 있습니다. 몇 분 걸릴 수 있습니다…";ocrAction("ocr_install").finally(()=>ocrAction("ocr_status"));});
$("archive-form").addEventListener("submit",e=>{e.preventDefault();run("search_archive",{query:$("archive-query").value,limit:20});});
$("refresh-status").addEventListener("click",refreshStatus);$("open-logs").addEventListener("click",()=>run("open_logs",{}));
$("connection-export-form").addEventListener("submit",async e=>{e.preventDefault();const password=$("connection-password").value;$("connection-password").value="";try{const data=await api("connection_export",{password});const url=URL.createObjectURL(new Blob([data.activation],{type:"application/octet-stream"}));const a=document.createElement("a");a.href=url;a.download=data.filename;document.body.append(a);a.click();a.remove();setTimeout(()=>URL.revokeObjectURL(url),1000);}catch(err){error(err.message);}});
function showShutdown(){appStopped=true;if(status?.solo)clearLocalCopy();if(statusTimer!==null)clearTimeout(statusTimer);leaveLogin(false);readingList=null;$("connection").textContent="종료 요청됨";document.querySelectorAll(".pane").forEach(e=>{e.hidden=true;});document.querySelectorAll("button,input,select,textarea").forEach(e=>{e.disabled=true;});clear($("banners"));$("error").hidden=true;$("activity").hidden=true;clear(results);results.append(node("h1",status?.archive_error?"복구 기록을 보존하고 종료했어요":status?.archive_sync?"보관함 저장과 앱 종료를 마쳤어요":"앱 종료를 요청했어요"),node("p",status?.archive_error||"서버가 종료됩니다. 다시 사용하려면 바탕화면·시작 메뉴의 앱 아이콘으로 열어 주세요.","intro"));document.querySelector("main footer").textContent="이 탭은 닫아도 괜찮아요.";results.tabIndex=-1;results.focus({preventScroll:true});results.scrollIntoView({block:"start"});sessionStorage.removeItem(sessionKey);token=null;}
$("shutdown").addEventListener("click",async()=>{if(!confirm(shutdownMessage()))return;if(activePane==="login")leaveLogin();try{await api("shutdown",{confirm_remote_disconnect:status?.remote_connections_stop_with_app===true});if(status?.archive_sync){shutdownRequested=true;$("connection").textContent="보관함 저장·종료 중";await refreshStatus();}else showShutdown();}catch(e){error(e.message);}});
// A private result lives only in its own pane. It never goes through run(), render() or readingList.
let loginProfiles = [], loginAvailable = false, loginBusy = false;
let loginAttempt = null, loginTimer = null, loginEpoch = 0, privateRead = 0;
function clearPrivate() {
  privateRead++;
  $("login-private").hidden = true;
  $("login-title").textContent = $("login-text").textContent = "";
}
function stopLoginPolling() {
  if (loginTimer !== null) clearTimeout(loginTimer);
  loginTimer = null;
}
function leaveLogin(cancel = true) {
  loginEpoch++;
  stopLoginPolling();
  clearPrivate();
  const attempt = loginAttempt;
  loginAttempt = null;
  loginProfiles = [];
  loginAvailable = loginBusy = false;
  $("login-name").value = $("login-url").value = $("login-read-url").value = "";
  $("login-info").textContent = $("login-note").textContent = "";
  clear($("login-profile"));
  clear($("login-problems"));
  loginControls();
  if (cancel && attempt) api("login_cancel", {attempt_id:attempt}, true, true).catch(()=>{});
}
globalThis.addEventListener?.("pagehide", () => { if (activePane === "login") leaveLogin(); if (status?.solo) clearLocalCopy(); });
globalThis.addEventListener?.("pageshow", event => {
  if (event.persisted && activePane === "login" && !appStopped) refreshProfiles();
});
function loginControls() {
  const busy = loginBusy || appStopped || (status?.archive_sync && status.status !== "ready");
  const waiting = Boolean(loginAttempt);
  $("login-form").hidden = waiting;
  $("login-window").hidden = !waiting;
  $("login-read-form").hidden = waiting || !loginAvailable || !loginProfiles.length;
  for (const id of ["login-create","login-name","login-url","login-profile","login-read-url","login-read","login-delete"])
    $(id).disabled = Boolean(busy || waiting || !loginAvailable);
  $("login-finish").disabled = $("login-cancel").disabled = Boolean(busy || !waiting);
  $("login-refresh").disabled = Boolean(busy || waiting);
}
function profileInfo() {
  const selected = loginProfiles.find(p=>p.id === $("login-profile").value);
  const when = t => t ? new Date(t*1000).toLocaleString("ko-KR") : "정보 없음";
  $("login-info").textContent = selected ? [
    selected.site, "만든 날 " + when(selected.created_at), "최근 사용 " + when(selected.used_at),
    "만료 " + when(selected.expires_at),
  ].join(" · ") : "";
  return selected;
}
function loginCurrent(epoch) { return loginEpoch === epoch && !appStopped && activePane === "login"; }
async function loginWork(work) {
  if (loginBusy || activePane !== "login" || appStopped || (status?.archive_sync && status.status !== "ready")) return;
  const epoch = loginEpoch;
  loginBusy = true;
  loginControls();
  try { await work(epoch); }
  catch (e) {
    if (loginCurrent(epoch)) {
      $("login-note").textContent = "로그인 작업을 마치지 못했어요.";
      error(e.message);
    }
  } finally {
    if (loginCurrent(epoch)) { loginBusy = false; loginControls(); }
  }
}
async function loadProfiles(epoch, select, message) {
  const data = await api("login_list");
  if (!loginCurrent(epoch)) return;
  loginAvailable = data.available === true;
  loginProfiles = loginAvailable ? data.profiles : [];
  const list = $("login-profile");
  clear(list);
  for (const p of loginProfiles) {
    const option = node("option", p.name + " · " + p.site);
    option.value = p.id;
    list.append(option);
  }
  list.value = loginProfiles.find(p=>p.id === select)?.id || loginProfiles[0]?.id || "";
  profileInfo();
  clear($("login-problems"));
  warning($("login-problems"), data.problems);
  $("login-note").textContent = !loginAvailable ?
    "Windows 계정의 보호 기능(DPAPI)을 사용할 수 없어 프로필을 만들거나 읽을 수 없습니다." :
    message || (loginProfiles.length ? "저장된 프로필 " + loginProfiles.length + "개" : "저장된 프로필이 없습니다.");
}
function refreshProfiles() {
  clearPrivate();
  return loginWork(epoch=>loadProfiles(epoch, $("login-profile").value));
}
function pollLogin(epoch, id) {
  stopLoginPolling();
  loginTimer = setTimeout(async () => {
    loginTimer = null;
    if (!loginCurrent(epoch) || id !== loginAttempt || loginBusy) return;
    try {
      const result = await api("login_status", {attempt_id:id}, true);
      if (!loginCurrent(epoch) || id !== loginAttempt || loginBusy) return;
      if (result.state === "open") {
        $("login-note").textContent = "로그인 창이 열려 있습니다. 완료 후 직접 저장하세요.";
        pollLogin(epoch, id);
        return;
      }
      loginAttempt = null;
      const label = {timed_out:"로그인 시간이 지나 창을 닫았습니다. 다시 시작해 주세요.",
        saved:"프로필을 저장했습니다.", cancelled:"저장하지 않고 취소했습니다.",failed:"로그인 창을 열거나 저장하지 못했습니다."};
      $("login-note").textContent = label[result.state] || label.failed;
      if (result.detail) $("login-note").textContent += " " + result.detail;
      loginControls();
      if (result.state === "saved") await loginWork(e=>loadProfiles(e, result.profile_id, label.saved));
      else $("login-create").focus();
    } catch (e) {
      if (loginCurrent(epoch) && id === loginAttempt && !loginBusy) {
        $("login-note").textContent = "로그인 창 상태를 확인하지 못했습니다. " + e.message;
        if (token) pollLogin(epoch, id);
      }
    }
  }, 2000);
}
$("login-refresh").addEventListener("click", refreshProfiles);
$("login-profile").addEventListener("change", () => {
  clearPrivate(); $("login-read-url").value = ""; profileInfo();
});
$("login-clear").addEventListener("click", () => {
  clearPrivate(); $("login-read-url").value = ""; $("login-read-url").focus();
});
$("login-form").addEventListener("submit", event => {
  event.preventDefault();
  if (!loginAvailable || loginAttempt) return;
  const name = $("login-name").value.trim(), url = publicDocumentUrl($("login-url").value.trim(), true);
  if (!name || !url) { error("프로필 이름과 로그인할 사이트 주소를 입력하세요."); return; }
  clearPrivate();
  return loginWork(async epoch => {
    $("login-note").textContent = "로그인 전용 창을 여는 중입니다.";
    const {attempt_id} = await api("login_open", {url,name});
    if (!loginCurrent(epoch)) {
      if (!appStopped) await api("login_cancel", {attempt_id}, true, true);
      return;
    }
    loginAttempt = attempt_id;
    $("login-name").value = $("login-url").value = "";
    $("login-note").textContent = "별도 창에서 로그인한 뒤 완료를 눌러 주세요.";
    loginControls();
    $("login-step").focus();
    pollLogin(epoch, attempt_id);
  });
});
async function endLogin(save) {
  if (!loginAttempt || loginBusy) return;
  const current = loginEpoch;
  await loginWork(async epoch => {
    stopLoginPolling();
    try {
      const answer = await api(save ? "login_finish" : "login_cancel", {attempt_id:loginAttempt});
      if (!loginCurrent(epoch)) return;
      loginAttempt = null;
      if (save) await loadProfiles(epoch, answer.profile.id, "프로필을 저장했습니다.");
      else $("login-note").textContent = "로그인 창을 닫았습니다. 저장하지 않았습니다.";
    } finally {
      if (loginCurrent(epoch) && loginAttempt) pollLogin(epoch, loginAttempt);
    }
  });
  if (loginCurrent(current) && !loginAttempt) $(save ? "login-profile" : "login-create").focus();
}
$("login-finish").addEventListener("click", () => endLogin(true));
$("login-cancel").addEventListener("click", () => endLogin(false));
$("login-delete").addEventListener("click", () => {
  const profile = profileInfo();
  if (!profile || !confirm(profile.name+" · "+profile.site+" 프로필을 이 PC에서 삭제할까요?")) return;
  clearPrivate();
  return loginWork(async epoch => {
    const result = await api("login_delete", {profile_id:profile.id});
    if (loginCurrent(epoch)) {
      $("login-read-url").value = "";
      await loadProfiles(epoch, null, result.deleted ? "프로필을 삭제했습니다." : "이미 사라진 프로필입니다.");
    }
  });
});
$("login-read-form").addEventListener("submit", event => {
  event.preventDefault();
  if (loginBusy || loginAttempt || !loginAvailable) return;
  clearPrivate();
  const profile = profileInfo(), url = publicDocumentUrl($("login-read-url").value.trim(), true);
  const host = url && new URL(url).hostname.replace(/\.$/,"");
  if (!profile || !url || (host !== profile.site && !host.endsWith("." + profile.site))) {
    error("선택한 프로필과 같은 사이트의 주소를 입력하세요.");
    return;
  }
  const serial = privateRead;
  return loginWork(async epoch => {
    const data = await api("login_read", {profile_id:profile.id, url});
    if (!loginCurrent(epoch) || serial !== privateRead || $("login-profile").value !== profile.id) return;
    if (data.private !== true || typeof data.markdown !== "string") throw new Error("비공개 결과를 확인할 수 없습니다.");
    $("login-title").textContent = data.title || "비공개 본문";
    $("login-text").textContent = [data.warning, data.markdown].filter(Boolean).join("\n\n");
    $("login-private").hidden = false;
    $("login-title").focus();
  });
});

// Public monitors always use the ordinary authenticated backend proxy.
let monitorEdit = null, monitorEpoch = 0, monitorBusy = false, monitorOffset = 0;
const monitorState = {active:"예약됨",paused:"일시정지",running:"확인 중",completed:"완료",partial:"일부 실패",
  failed:"실패",skipped_overlap:"이미 확인 중이어서 건너뜀",same:"같음",changed:"변경",new:"처음 발견",
  removed:"삭제",error:"확인 실패"};
const monitorCall = (operation, params) => api("manage_monitors", {operation,params});
function monitorCurrent(epoch) { return monitorEpoch === epoch && !appStopped && activePane === "monitors"; }
function monitorControls() {
  const disabled = Boolean(monitorBusy || appStopped || (status?.archive_sync && status.status !== "ready"));
  document.querySelectorAll("#pane-monitors button, #monitor-form input, #monitor-form select, #monitor-form textarea")
    .forEach(e => { e.disabled = disabled; });
  $("monitor-managed").hidden = !status?.shared_execution;
  const crawl = $("monitor-type").value === "crawl";
  $("monitor-crawl").disabled = $("monitor-crawl").hidden = !crawl;
}
async function monitorWork(work) {
  if (monitorBusy || appStopped || activePane !== "monitors" || (status?.archive_sync && status.status !== "ready")) return;
  const epoch = monitorEpoch;
  monitorBusy = true;
  monitorControls();
  $("monitor-note").textContent = "";
  try { await work(epoch); }
  catch (e) { if (monitorCurrent(epoch)) { $("monitor-note").textContent = ""; error(e.message); } }
  finally { if (monitorCurrent(epoch)) { monitorBusy = false; monitorControls(); } }
}
function monitorEditor(m = null) {
  monitorEdit = m;
  const target = m?.targets[0], options = target?.crawlOptions || {};
  const advanced = Boolean(m && (m.targets.length !== 1 || target.urls || target.scrapeOptions || options.regexOnFullURL));
  $("monitor-heading").textContent = m ? "모니터 수정" : "새 모니터";
  $("monitor-save").textContent = m ? "변경 사항 저장" : "모니터 만들기";
  $("monitor-reset").hidden = !m;
  $("monitor-name").value = m?.name || "";
  $("monitor-target").disabled = $("monitor-target").hidden = advanced;
  $("monitor-advanced").hidden = !advanced;
  $("monitor-url").value = target?.url || "";
  $("monitor-type").value = target?.type || "scrape";
  $("monitor-limit").value = options.limit ?? (m ? 200 : 10);
  $("monitor-depth").value = options.maxDiscoveryDepth ?? options.maxDepth ?? (m ? 5 : 1);
  $("monitor-include").value = (options.includePaths || []).join("\n");
  $("monitor-exclude").value = (options.excludePaths || []).join("\n");
  $("monitor-schedule").value = m?.schedule.cron || "매일 9시";
  $("monitor-timezone").value = m?.schedule.timezone || "";
  $("monitor-notice").checked = Boolean(m?.notice);
  monitorControls();
  if (m) $("monitor-name").focus();
}
function monitorConfig() {
  const name = $("monitor-name").value.trim(), value = $("monitor-schedule").value.trim();
  const timezone = $("monitor-timezone").value.trim();
  if (!name || !value) throw new Error("이름과 확인 일정을 입력하세요.");
  const kind = /^[\d*][\d*/,-]*(?:\s+[\w*/,-]+){4}$/.test(value) ? "cron" : "text";
  const config = {name, schedule:{[kind]:value}, notice:$("monitor-notice").checked};
  if (timezone) config.schedule.timezone = timezone;
  if ($("monitor-target").hidden) return config;
  const url = publicDocumentUrl($("monitor-url").value.trim(), true);
  if (!url) throw new Error("공개 웹 주소를 입력하세요.");
  const target = {type:$("monitor-type").value,url}, previous = monitorEdit?.targets[0];
  if (previous?.type === target.type && previous.url === url) target.id = previous.id;
  if (target.type === "crawl") {
    const opts = {limit:number("monitor-limit"),maxDiscoveryDepth:number("monitor-depth")};
    for (const [key,id] of [["includePaths","monitor-include"],["excludePaths","monitor-exclude"]]) {
      const patterns = lines(id);
      if (patterns.length) opts[key] = patterns;
    }
    target.crawlOptions = opts;
  }
  config.targets = [target];
  return config;
}
function monitorWhen(when, timezone) {
  if (!when) return "없음";
  try { return new Date(when).toLocaleString("ko-KR", {timeZone:timezone}); }
  catch (_) { return when; }
}
function monitorSummary(s) {
  return [s.totalPages+"쪽", "새 페이지 "+(s.new||0), "변경 "+(s.changed||0), "삭제 "+(s.removed||0),
    "같음 "+(s.same||0), "실패 "+(s.error||0)].join(" · ");
}
function monitorButton(m, label, action) {
  const control = button(label, action);
  control.setAttribute("aria-label",label+" · "+m.name);
  return control;
}
function monitorCard(m) {
  const card = node("article",undefined,"subcard"), paused = m.status === "paused";
  const zone = m.schedule.timezone, first = m.targets[0];
  const urls = m.targets.flatMap(t=>t.urls || [t.url]);
  const scope = (first.type === "crawl" ? "경로 " : "페이지 ") + urls[0] + (urls.length>1 ? " 외 "+(urls.length-1)+"개" : "");
  card.append(node("h3",m.name), node("p",scope,"reader-address"),
    node("p",(m.currentCheckId?"확인 중":monitorState[m.status])+" · "+m.schedule.cron+" · "+zone+
      (m.notice?" · Windows 알림":"")),
    node("p","최근 "+monitorWhen(m.lastRunAt,zone)+" · 다음 "+monitorWhen(m.nextRunAt,zone)));
  if (m.lastCheckSummary) card.append(node("p",monitorSummary(m.lastCheckSummary)));
  const actions = node("div",undefined,"actions");
  const control = (label, action) => monitorButton(m,label,action);
  actions.append(control("지금 확인",()=>monitorWork(epoch=>monitorChecks(epoch,m,true))),
    control("최근 확인",()=>monitorWork(epoch=>monitorChecks(epoch,m))),
    control("수정",()=>monitorEditor(m)),
    control(paused?"다시 시작":"일시정지",()=>monitorWork(async epoch=>{
      await monitorCall("update",{monitor_id:m.id,config:{status:paused?"active":"paused"}});
      if (monitorCurrent(epoch)) await monitorList(epoch,monitorOffset);
    })),
    control("삭제",()=> {
      if (!confirm(m.name+" 모니터와 확인 기록을 삭제할까요?")) return;
      return monitorWork(async epoch=>{
        await monitorCall("delete",{monitor_id:m.id});
        if (!monitorCurrent(epoch)) return;
        if (monitorEdit?.id === m.id) monitorEditor();
        await monitorList(epoch,0,"모니터와 확인 기록을 삭제했습니다.");
      });
    }));
  card.append(actions);
  return card;
}
async function monitorList(epoch, offset=0, message="") {
  const {monitors} = await monitorCall("list",{offset,limit:11});
  if (!monitorCurrent(epoch)) return;
  monitorOffset = offset;
  const list = $("monitor-list");
  clear(list); clear($("monitor-history")); clear($("monitor-diff"));
  $("monitor-note").textContent = message;
  if (!monitors.length) list.append(node("p","표시할 모니터가 없습니다.","empty"));
  for (const m of monitors.slice(0,10)) list.append(monitorCard(m));
  const page = next => monitorWork(e=>monitorList(e,next));
  if (offset) list.append(button("이전 모니터",()=>page(offset-10)));
  if (monitors.length>10) list.append(button("다음 모니터",()=>page(offset+10)));
}
function monitorFocus(box) {
  box.focus({preventScroll:true});
  box.scrollIntoView({block:"start"});
}
async function monitorChecks(epoch,m,runNow=false,offset=0) {
  const history = $("monitor-history");
  clear(history); clear($("monitor-diff"));
  if (runNow) {
    $("monitor-note").textContent = m.name+" 페이지를 확인 중입니다.";
    const {check} = await monitorCall("run",{monitor_id:m.id});
    if (!monitorCurrent(epoch)) return;
    $("monitor-note").textContent = m.name+" · "+(monitorState[check.status] || "확인 기록을 살펴보세요.");
  }
  const {checks} = await monitorCall("checks",{monitor_id:m.id,offset,limit:11});
  if (!monitorCurrent(epoch)) return;
  history.append(node("h2",m.name+" · 최근 확인"),node("p","표시 시간대 "+m.schedule.timezone,"small"));
  if (!checks.length) history.append(node("p","아직 확인한 기록이 없습니다.","empty"));
  for (const check of checks.slice(0,10)) {
    const box = node("article",undefined,"subcard");
    const when = monitorWhen(check.startedAt || check.createdAt,m.schedule.timezone);
    const state = monitorState[check.status] || "확인 중";
    box.append(node("h3",when+" · "+(check.trigger==="manual"?"직접 확인":"예약 확인")+" · "+state),
      node("p",monitorSummary(check.summary)));
    if (check.error) box.append(node("p",check.error,"warning"));
    if (check.notificationStatus === "failed") box.append(node("p","알림 전송에 실패했습니다. Windows 알림과 웹훅 설정을 확인하세요.","warning"));
    const diff = button("페이지별 차이",()=>monitorWork(e=>monitorDiff(e,m,check.id)));
    diff.setAttribute("aria-label",when+" 페이지별 차이");
    box.append(diff);
    history.append(box);
  }
  const page = next => monitorWork(e=>monitorChecks(e,m,false,next));
  if (offset) history.append(button("이전 기록",()=>page(offset-10)));
  if (checks.length>10) history.append(button("다음 기록",()=>page(offset+10)));
  monitorFocus(history);
}
async function monitorDiff(epoch,m,id,offset=0,back=[]) {
  const {check,next} = await monitorCall("check",{monitor_id:m.id,check_id:id,offset,limit:10});
  if (!monitorCurrent(epoch)) return;
  const target = $("monitor-diff");
  clear(target);
  target.append(node("h2","페이지별 차이"),node("p",m.name+" · "+monitorWhen(check.startedAt || check.createdAt,m.schedule.timezone)));
  if (!check.pages.length) target.append(node("p",check.error || "표시할 페이지가 없습니다.","empty"));
  for (const page of check.pages) {
    const box = node("article",undefined,"subcard");
    box.append(node("h3",(monitorState[page.status] || "확인 중")+(page.statusCode?" · HTTP "+page.statusCode:"")),
      node("p",page.url,"reader-address"));
    if (page.error) box.append(node("p",page.error,"warning"));
    if (page.judgment) box.append(node("p","목표 판정 · "+page.judgment.reason));
    if (page.diff?.text) {
      const diff = node("pre",page.diff.text);
      diff.tabIndex = 0;
      box.append(node("p","− 이전 내용 · + 새 내용"),diff);
    }
    if (page.diff?.json && !Array.isArray(page.diff.json) && Object.keys(page.diff.json).length)
      details(box,"필드별 차이",page.diff.json);
    if (page.metadata?.ignored?.length) details(box,"변경에서 제외한 차이",page.metadata.ignored);
    target.append(box);
  }
  if (back.length) target.append(button("이전 페이지",()=>monitorWork(e=>monitorDiff(e,m,id,back.at(-1),back.slice(0,-1)))));
  if (Number.isInteger(next) && next>offset)
    target.append(button("다음 페이지",()=>monitorWork(e=>monitorDiff(e,m,id,next,[...back,offset]))));
  monitorFocus(target);
}
function refreshMonitors() { return monitorWork(e=>monitorList(e,monitorOffset)); }
$("monitor-type").addEventListener("change",monitorControls);
$("monitor-reset").addEventListener("click",()=>monitorEditor());
$("monitor-refresh").addEventListener("click",refreshMonitors);
$("monitor-form").addEventListener("submit",event=>{
  event.preventDefault();
  return monitorWork(async epoch=>{
    const config = monitorConfig();
    if (monitorEdit) await monitorCall("update",{monitor_id:monitorEdit.id,config});
    else await monitorCall("create",{config});
    if (!monitorCurrent(epoch)) return;
    const start = monitorEdit ? monitorOffset : 0;
    monitorEditor();
    await monitorList(epoch,start,"모니터를 저장했습니다.");
  });
});

// Site crawl jobs. Every title, address and message below is untrusted text and only reaches textContent.
const jobsKey = "lrc-crawl-job";
const activeJob = new Set(["scraping","paused"]);
let jobId = sessionStorage.getItem(jobsKey);
let jobAfter = 0;
let jobHistory = [];
let jobNext = null;
let jobTimer = null;
let jobSeq = 0;
let jobBusy = false;
const jobShown = {};
function jobsChanged(key, value) {
  // Rebuild a region only when it differs, so polling does not steal keyboard focus.
  const text = JSON.stringify(value ?? null);
  if (jobShown[key] === text) return false;
  jobShown[key] = text;
  return true;
}
function jobsReplace(id, items) {
  const target = $(id);
  const focused = document.activeElement?.dataset?.key;
  clear(target);
  if (items.length) target.append(...items);
  if (focused) [...target.querySelectorAll("button")].find(b => b.dataset.key === focused)?.focus({preventScroll:true});
}
function crawlJobsStop() { clearTimeout(jobTimer); jobTimer = null; jobSeq++; }
async function crawlJobsOpen() {
  crawlJobsStop();
  await refreshJobs(false);
  if (jobId) await pollJob();
}
async function refreshJobs(quiet=true) {
  try {
    const data = await api("list_crawl_jobs",{limit:30},quiet);
    if (appStopped || !jobsChanged("list",[data.jobs,jobId])) return;
    const items = (data.jobs || []).map(job => {
      const li = node("li");
      const open = button(job.status_label + " · " + job.counts.completed + "건 · " + job.start_url +
        (job.url_count > 1 ? " 외 " + (job.url_count - 1) + "개" : ""), () => selectJob(job.job_id, true));
      open.dataset.key = job.job_id;
      open.setAttribute("aria-current", job.job_id === jobId ? "true" : "false");
      li.append(open);
      return li;
    });
    if (!items.length) items.push(node("li","표시할 작업이 없어요.","small"));
    jobsReplace("jobs-list", items);
  } catch (e) { if (!appStopped && activePane === "crawl") error(e.message); }
}
async function selectJob(id, focus) {
  jobId = id;
  sessionStorage.setItem(jobsKey, id);
  jobAfter = 0; jobHistory = []; jobNext = null;
  for (const key of Object.keys(jobShown)) if (key !== "list") delete jobShown[key];
  for (const part of ["job-notes","job-failures","job-rows"]) clear($(part));
  $("job-export-note").textContent = "";
  clear(results);
  crawlJobsStop();
  await refreshJobs();
  await pollJob();
  if (focus && !$("job-detail").hidden) $("job-title").focus();
}
async function pollJob() {
  clearTimeout(jobTimer);
  if (!jobId || activePane !== "crawl" || appStopped) return;
  const seq = ++jobSeq, asked = jobId;
  let delay = 2000, data;
  try {
    data = await api("crawl_status",{job_id:asked,after:jobAfter,limit:20},true);
  } catch (e) {
    if (seq !== jobSeq || appStopped) return;
    if (e.message.startsWith("작업을 찾을 수 없습니다")) {
      jobId = null; sessionStorage.removeItem(jobsKey); $("job-detail").hidden = true;
      await refreshJobs();
      return;
    }
    $("job-message").textContent = "진행 상황을 확인하지 못했어요. 잠시 뒤 다시 확인합니다. " + e.message;
    jobTimer = setTimeout(pollJob, 5000);
    return;
  }
  if (seq !== jobSeq || asked !== jobId || appStopped) return;
  showJob(data);
  if (jobsChanged("status",[data.status,data.counts.completed])) await refreshJobs();
  if (seq === jobSeq && activeJob.has(data.status)) jobTimer = setTimeout(pollJob, delay);
}
function showJob(data) {
  const c = data.counts, done = c.completed + c.failed + c.skipped;
  $("job-detail").hidden = false;
  $("job-title").textContent = (data.start_url || "작업") + (data.url_count > 1 ? " 외 " + (data.url_count - 1) + "개" : "");
  const message = data.status_label + " · 읽음 " + c.completed + "건 · 실패 " + c.failed + "건 · 건너뜀 " + c.skipped +
    "건 · 발견 " + c.total + "건" + (data.job_error ? " · " + data.job_error : "");
  if ($("job-message").textContent !== message) $("job-message").textContent = message;
  $("job-progress").max = Math.max(1, c.total);
  $("job-progress").value = activeJob.has(data.status) ? Math.min(done, c.total) : done;
  $("job-cancel").hidden = !activeJob.has(data.status);
  if (jobsChanged("notes",data.notes)) jobsReplace("job-notes", (data.notes || []).map(n => node("p", n.label + " · " + n.count + "건", "small")));
  if (jobsChanged("failures",data.failures)) {
    const items = [];
    if (data.failures?.length) items.push(node("h3","읽지 못한 이유"));
    for (const group of data.failures || []) {
      const box = node("details");
      box.append(node("summary", group.label + " · " + group.count + "건"));
      for (const example of group.examples) box.append(node("p", example.url + (example.status_code ? " · HTTP " + example.status_code : "") + " · " + example.message, "small"));
      items.push(box);
    }
    jobsReplace("job-failures", items);
  }
  jobNext = data.next_after ?? null;
  $("job-next").hidden = jobNext === null;
  $("job-prev").hidden = !jobHistory.length;
  if (jobsChanged("rows",[data.after,data.results])) {
    const after = data.after, id = data.job_id;
    const items = (data.results || []).map((row,index) => {
      const item = node("article",undefined,"reader-item");
      item.append(node("h4",row.title || row.url || "제목 없음"), node("p",row.url,"reader-address"),
        node("p",row.chars + "자","small"));
      if (row.excerpt) item.append(node("p",row.excerpt,"small"));
      const open = button("저장된 본문 열기", () => openJobPage({job_id:id,after,index,url:row.url,offset:0}));
      open.dataset.key = after + ":" + index;
      open.setAttribute("aria-label","저장된 본문 열기 · " + (row.title || row.url));
      item.append(open);
      external(item,row.url,"원문 사이트");
      return item;
    });
    if (!items.length) items.push(node("p", activeJob.has(data.status) ? "아직 읽은 페이지가 없어요." : "표시할 페이지가 없어요.", "empty"));
    jobsReplace("job-rows", items);
  }
}
async function openJobPage(request) {
  const seq = ++renderSeq;
  try {
    const data = await api("crawl_page", request);
    if (appStopped || seq !== renderSeq) return;
    clear(results);
    readingList = null;
    documentView(results, {title:data.title || "저장된 페이지", url:data.url, markdown:data.markdown}, null, "crawl_page", {}, undefined);
    const actions = node("div",undefined,"actions");
    actions.append(node("span","문자 " + data.offset + "–" + (data.offset + [...data.markdown].length) + " / " + data.total_chars,"small"));
    if (data.offset > 0) actions.append(button("앞 구간", () => openJobPage({...request,offset:Math.max(0,data.offset - 40000)})));
    if (data.next !== null) actions.append(button("다음 구간", () => openJobPage({...request,offset:data.next})));
    results.append(actions);
    results.tabIndex = -1;
    results.focus?.({preventScroll:true});
    results.scrollIntoView?.({block:"start"});
  } catch (e) { if (!appStopped && seq === renderSeq) error(e.message); }
}
// The browser holds the whole download, so it is capped; the CLI streams larger jobs to disk.
const exportPageCap = 2000, exportCharCap = 40000000;
async function exportJob(format) {
  if (!jobId || jobBusy) return;
  jobBusy = true;
  const id = jobId, note = $("job-export-note");
  $("job-export-md").disabled = $("job-export-jsonl").disabled = true;
  try {
    const parts = [];
    let after = 0, pages = 0, chars = 0, capped = false, state = "";
    for (;;) {
      const data = await api("crawl_documents",{job_id:id,after,limit:50},true);
      if (appStopped || id !== jobId) return;
      state = data.status;
      for (const doc of data.documents) {
        if (pages >= exportPageCap || chars >= exportCharCap) { capped = true; break; }
        const text = format === "jsonl" ? JSON.stringify(doc) + "\n" :
          "# " + (doc.title || doc.url).replace(/\s+/g," ") + "\n\n출처: " + doc.url + "\n\n" + doc.markdown + "\n\n---\n\n";
        parts.push(text); pages++; chars += text.length;
      }
      note.textContent = "내보낼 페이지를 모으는 중 · " + pages + "건";
      if (capped || data.next_after === null || data.next_after <= after) break;
      after = data.next_after;
    }
    if (!pages) { note.textContent = "내보낼 페이지가 없어요."; return; }
    const url = URL.createObjectURL(new Blob(parts,{type:format === "jsonl" ? "application/x-ndjson" : "text/markdown"}));
    const a = node("a"); a.href = url; a.download = "crawl-" + id.slice(0,8) + (format === "jsonl" ? ".jsonl" : ".md");
    document.body.append(a); a.click(); a.remove(); setTimeout(() => URL.revokeObjectURL(url), 1000);
    note.textContent = pages + "건을 내보냈어요." + (capped ? " 화면에서 내보낼 수 있는 한도에 닿아 일부만 담았어요. 전체는 crawl export 명령을 사용하세요." : "") +
      (state === "completed" ? "" : " 작업이 완료 상태가 아니어서 지금까지의 결과만 담겨 있어요.");
  } catch (e) { if (!appStopped) { note.textContent = "내보내지 못했어요."; error(e.message); } }
  finally { jobBusy = false; $("job-export-md").disabled = $("job-export-jsonl").disabled = false; }
}
function jobArgs() {
  const lines = id => $(id).value.split(/\r?\n/).map(v => v.trim()).filter(Boolean);
  const urls = lines("jobs-urls"), args = {limit:number("jobs-limit"), mode:$("jobs-mode").value};
  if (urls.length === 1) args.url = urls[0]; else args.urls = urls;
  for (const [key,id] of [["include_paths","jobs-include"],["exclude_paths","jobs-exclude"]]) if (lines(id).length) args[key] = lines(id);
  optional(args,"max_discovery_depth",number("jobs-depth"));
  optional(args,"delay_seconds",number("jobs-delay"));
  optional(args,"max_concurrency",number("jobs-concurrency"));
  if ($("jobs-sitemap").value !== "include") args.sitemap = $("jobs-sitemap").value;
  for (const [key,id] of [["crawl_entire_domain","jobs-domain"],["allow_subdomains","jobs-subdomains"],["allow_external_links","jobs-external"],["ignore_query_parameters","jobs-query"],["incremental","jobs-incremental"],["regex_on_full_url","jobs-regex-url"]]) if ($(id).checked) args[key] = true;
  return args;
}
$("jobs-form").addEventListener("submit", async event => {
  event.preventDefault();
  if (appStopped || $("jobs-submit").disabled) return;
  const args = jobArgs();
  if (!args.url && !args.urls?.length) { error("시작 주소를 입력하세요."); return; }
  $("jobs-submit").disabled = true;
  try {
    const job = await api("start_crawl", args);
    if (!appStopped) await selectJob(job.job_id, activePane === "crawl");
  } catch (e) { if (!appStopped) error(e.message); }
  finally { $("jobs-submit").disabled = false; }
});
$("jobs-refresh").addEventListener("click", () => { delete jobShown.list; refreshJobs(false); pollJob(); });
$("job-cancel").addEventListener("click", async () => {
  if (!jobId || !confirm("이 수집을 취소할까요? 지금까지 읽은 페이지는 남아요.")) return;
  try { await api("cancel_crawl",{job_id:jobId}); await pollJob(); $("job-title").focus(); }
  catch (e) { error(e.message); }
});
$("job-next").addEventListener("click", () => { if (jobNext === null) return; jobHistory.push(jobAfter); jobAfter = jobNext; pollJob(); });
$("job-prev").addEventListener("click", () => { if (!jobHistory.length) return; jobAfter = jobHistory.pop(); pollJob(); });
$("job-export-md").addEventListener("click", () => exportJob("markdown"));
$("job-export-jsonl").addEventListener("click", () => exportJob("jsonl"));
(async()=>{try{const url=new URL(location.href);const code=url.searchParams.get("b");if(code){url.searchParams.delete("b");history.replaceState(null,"",url.pathname+url.search);const r=await fetch("/ui/api/session",{method:"POST",headers:{"Content-Type":"application/json"},credentials:"omit",body:JSON.stringify({code})});const d=await r.json();if(!r.ok)throw new Error(d.error||"앱 시작 코드를 확인하세요.");token=d.session;sessionStorage.setItem(sessionKey,token);}await refreshStatus();}catch(e){$("connection").textContent="앱 아이콘으로 열기";error(e.message);}})();
