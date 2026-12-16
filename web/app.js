"use strict";
/* 입력 화면: /api/form 의 '사용자' 칸으로 양식을 자동 생성한다(양식이 바뀌어도 이 파일은 그대로).
   키 값은 다루지 않는다. 서버는 127.0.0.1 에서만 동작한다. */
const LS = "lawcheck.card.v1", LSSTEP = "lawcheck.step.v1";
const AREA_NAME = {"기본": "기본 정보", "행위": "하려는 행위", "규모": "규모", "입지": "입지 관련", "이력": "이력·기타"};
const AREA_ORDER = ["기본", "행위", "규모", "입지", "이력"];
const $ = (id) => document.getElementById(id);
let items = [], areas = [], step = 0, answers = {}, lastResult = null;

function el(tag, attrs, ...kids) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (k === "class") e.className = v; else if (k === "text") e.textContent = v; else e.setAttribute(k, v);
  }
  for (const c of kids) if (c != null) e.append(c.nodeType ? c : document.createTextNode(c));
  return e;
}
function unitOf(key) {
  if (key.endsWith("_m2")) return "㎡"; if (key.endsWith("_억원")) return "억원";
  if (key.endsWith("_m")) return "m"; if (key.endsWith("층수")) return "층"; return "";
}
function load() { try { answers = JSON.parse(localStorage.getItem(LS)) || {}; } catch (e) { answers = {}; }
  step = parseInt(localStorage.getItem(LSSTEP) || "0", 10) || 0; }
function save() { try { localStorage.setItem(LS, JSON.stringify(answers)); localStorage.setItem(LSSTEP, String(step)); } catch (e) { /* 저장소 사용 불가: 무시 */ } }
const arr = (v) => Array.isArray(v) ? v : (v === undefined || v === null || v === "" ? [] : [v]);

function showNotice(node, html, isErr) { node.hidden = false; node.className = "notice" + (isErr ? " err" : ""); node.replaceChildren(...html); }

/* ───── 양식 생성 ───── */
function build() {
  areas = AREA_ORDER.filter(a => items.some(i => i["영역"] === a));
  for (const a of new Set(items.map(i => i["영역"]))) if (!areas.includes(a)) areas.push(a);
  const form = $("form"); form.replaceChildren();
  items.forEach((it) => form.append(field(it)));
  const steps = $("steps"); steps.replaceChildren();
  areas.concat(["확인"]).forEach((a, i) => {
    const li = el("li", {text: `${i + 1}. ${AREA_NAME[a] || a}`}); li.onclick = () => go(i); steps.append(li);
  });
  step = Math.min(step, areas.length);
  refresh();
}
function field(it) {
  const k = it["키"], t = it["유형"];
  const box = el("div", {class: "field", "data-key": k, "data-area": it["영역"]});
  const q = el("label", {class: "q"}, it["질문"] || k);
  q.append(it["필수"] ? el("span", {class: "req", text: "*", title: "필수 (모르면 '모름')"}) : el("span", {class: "opt", text: "선택"}));
  box.append(q);
  const h = [];
  if (it["도움말"]) h.push(it["도움말"]);
  const hp = el("p", {class: "help"}, h.join(" "));
  if (it["확인처"]) { hp.append(hp.textContent ? " " : ""); hp.append(el("b", {text: `어디서 확인: ${it["확인처"]}`})); }
  if (hp.textContent) box.append(hp);
  const opts = it["선택지"] || [];
  const cur = answers[k];
  if (t === "텍스트") {
    const i = el("input", {type: "text", maxlength: "300", placeholder: k === "기본.사업지주소" ? "예: 서울특별시 중구 세종대로 110 (지번 또는 도로명)" : ""});
    i.value = cur || ""; i.oninput = () => set(k, i.value); box.append(i);
  } else if (t === "숫자") {
    const i = el("input", {type: "number", min: "0", step: "any", placeholder: "모르면 비워 두세요"});
    if (cur !== undefined && cur !== null && cur !== "") i.value = cur;
    i.oninput = () => set(k, i.value === "" ? null : Number(i.value));
    const u = unitOf(k); box.append(el("div", {class: "num"}, i, u ? el("span", {text: u}) : null));
  } else if (t === "복수") {
    const w = el("div", {class: "opts"}), sel = arr(cur);
    opts.forEach((o) => {
      const c = el("input", {type: "checkbox", value: o}); c.checked = sel.includes(o);
      c.onchange = () => {
        let s = arr(answers[k]).filter(x => x !== o);
        if (c.checked) { if (o === "모름") s = ["모름"]; else s = s.filter(x => x !== "모름").concat(o); }
        set(k, s); w.querySelectorAll("input").forEach(x => x.checked = s.includes(x.value));
      };
      w.append(el("label", {}, c, el("span", {text: o})));
    }); box.append(w);
  } else { // 선택1, 예아니오 등
    const w = el("div", {class: "radios"}), name = "r_" + k;
    const list = opts.length ? opts : ["예", "아니오", "모름"];
    const val = cur === undefined || cur === "" ? (list.includes("모름") ? "모름" : "") : cur;
    list.forEach((o) => {
      const r = el("input", {type: "radio", name, value: o}); r.checked = val === o;
      r.onchange = () => set(k, o); w.append(el("label", {}, r, el("span", {text: o})));
    }); box.append(w);
    if (!(k in answers) && val) answers[k] = val;
  }
  return box;
}
function set(k, v) { answers[k] = v; save(); refresh(false); }

/* 공사 구분에 따라 건축/토목 전용 칸 보이기 */
function visible(it) {
  const g = arr(answers["공사.구분"])[0];
  const cat = it["공사구분"] || [];
  if (!cat.length || cat.length > 1 || !g || g === "둘 다" || g === "모름") return true;
  return cat.includes(g);
}
function refresh(full = true) {
  const area = areas[step];
  document.querySelectorAll("#form .field").forEach((f) => {
    const it = items.find(i => i["키"] === f.dataset.key);
    f.classList.toggle("hide", !(area === f.dataset.area && visible(it)));
  });
  $("form").classList.toggle("final", area === undefined);
  document.querySelectorAll("#steps li").forEach((li, i) => { li.className = i === step ? "on" : i < step ? "done" : ""; });
  const last = step >= areas.length;
  $("prev").disabled = step === 0; $("next").hidden = last; $("run").hidden = !last;
  $("stepInfo").textContent = `${Math.min(step + 1, areas.length + 1)} / ${areas.length + 1}`;
  const sb = $("sumbox"); if (sb) sb.hidden = !last;
  if (last) summary();
}
function go(i) { step = Math.max(0, Math.min(areas.length, i)); save(); refresh(); window.scrollTo(0, 0); }

/* 확인 단계: 입력 요약 + 빠진 필수 칸 */
function summary() {
  const form = $("form"); let box = $("sumbox");
  if (!box) { box = el("div", {id: "sumbox"}); form.append(box); }
  const rows = [], miss = [];
  items.filter(visible).forEach((it) => {
    const v = answers[it["키"]], has = arr(v).length > 0 && !(arr(v).length === 1 && arr(v)[0] === "모름");
    if (!has && it["필수"]) miss.push(it["질문"]);
    const txt = Array.isArray(v) ? v.join(", ") : (v === null || v === undefined || v === "" ? "(비움 = 모름)" : String(v) + unitOf(it["키"]));
    rows.push(el("tr", {}, el("td", {text: it["질문"]}), el("td", {text: txt})));
  });
  box.replaceChildren(el("h3", {text: "입력 내용 확인"}),
    miss.length ? el("div", {class: "notice"}, "아직 '모름'/빈칸인 필수 칸: " + miss.join(" · ") + " — 그대로 실행해도 되지만 관련 법이 '검토 필요'로 늘어납니다.") : el("p", {class: "hint", text: "필수 칸이 모두 채워졌습니다."}),
    el("table", {class: "sum"}, ...rows));
  box.hidden = false;
}

/* ───── 카드 JSON ───── */
function toCard() {
  const card = {"사업명": "", "기본.사업지주소": String(answers["기본.사업지주소"] || "").trim(), "답": {}};
  items.forEach((it) => {
    const k = it["키"]; if (k === "기본.사업지주소") return; const v = answers[k];
    if (it["유형"] === "복수") card["답"][k] = arr(v);
    else if (it["유형"] === "숫자") card["답"][k] = (v === undefined || v === "" ? null : v);
    else card["답"][k] = v === undefined ? "" : v;
  });
  return card;
}
function fromCard(c) {
  const a = {}; const src = (c && typeof c["답"] === "object" && c["답"]) ? c["답"] : (c || {});
  if (c && c["기본.사업지주소"]) a["기본.사업지주소"] = String(c["기본.사업지주소"]);
  items.forEach((it) => { const k = it["키"]; if (k in src) a[k] = src[k]; });
  answers = a; save(); build();
}
function download(name, text, type) {
  const u = URL.createObjectURL(new Blob([text], {type})), a = el("a", {href: u, download: name});
  document.body.append(a); a.click(); a.remove(); setTimeout(() => URL.revokeObjectURL(u), 1000);
}

/* ───── 실행 ───── */
let lastPayload = null;
async function run(payload) {
  const card = payload || toCard(); lastPayload = card;
  $("simpleArea").hidden = true; $("modes").hidden = true; $("formArea").hidden = true; $("result").hidden = true; $("busy").hidden = false;
  const t0 = Date.now(), tm = setInterval(() => { $("elapsed").textContent = Math.round((Date.now() - t0) / 1000); }, 500);
  try {
    const r = await fetch("/api/check", {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(card)});
    let d = null; try { d = await r.json(); } catch (e) { /* 아래에서 처리 */ }
    if (!r.ok || !d) throw new Error((d && (d.error || d.message)) || `서버 응답 오류(HTTP ${r.status})`);
    lastResult = d; showResult(d);
  } catch (e) {
    setMode(mode); if (mode === "detail") go(areas.length);
    showNotice($("notice"), [el("b", {text: "실행하지 못했습니다. "}), String(e.message || e), " — 서버(scripts/serve.py)가 켜져 있는지 확인하세요. 입력 내용은 그대로 남아 있습니다."], true);
    window.scrollTo(0, 0);
  } finally { clearInterval(tm); $("busy").hidden = true; }
}
const SUMMARY_LABEL = {"법령수": "전체 법령", "첫화면_법령": "첫 화면 법령", "해당_법령": "해당", "꼭확인_법령": "꼭 확인", "입력확인_법령": "입력 확인", "공통_법령": "공사 중 공통"};
function showResult(d) {
  const s = d.summary || {}, cards = $("cards"); cards.replaceChildren();
  Object.keys(SUMMARY_LABEL).forEach((k) => { if (s[k] !== undefined && typeof s[k] !== "object") cards.append(el("div", {class: "sc"}, el("b", {text: String(s[k])}), el("span", {text: SUMMARY_LABEL[k]}))); });
  const notes = arr(d.notes || d.안내);
  if (notes.length) showNotice($("rnotes"), notes.map(n => el("div", {text: String(n)}))); else $("rnotes").hidden = true;
  const f = $("frame"); f.srcdoc = d.html || "<p>표시할 결과 HTML이 없습니다. md 저장으로 받아 보세요.</p>";
  f.onload = () => { try { f.style.height = (f.contentDocument.documentElement.scrollHeight + 20) + "px"; } catch (e) {} };
  const quick = lastPayload && lastPayload["간단"] && lastPayload["_옵션"] && lastPayload["_옵션"]["행위제한"] === false;
  $("detailRun").hidden = !quick;
  $("result").hidden = false; window.scrollTo(0, 0);
}

/* ───── 시작 ───── */
async function init() {
  load();
  $("prev").onclick = () => go(step - 1); $("next").onclick = () => go(step + 1); $("run").onclick = () => run();
  $("dl").onclick = () => download("사업카드.json", JSON.stringify(toCard(), null, 2), "application/json");
  $("ul").onchange = (e) => { const f = e.target.files[0]; if (!f) return; const r = new FileReader();
    r.onload = () => { try { fromCard(JSON.parse(r.result)); go(0); } catch (x) { alert("카드 JSON을 읽지 못했습니다: " + x.message); } }; r.readAsText(f); e.target.value = ""; };
  $("clear").onclick = () => { if (confirm("입력한 내용을 모두 지울까요?")) { answers = {}; step = 0; save(); build(); } };
  $("mdsave").onclick = () => lastResult && download("검토결과.md", lastResult.md || "", "text/markdown");
  $("print").onclick = () => window.print();
  $("back").onclick = () => { $("result").hidden = true; setMode(mode); };
  $("mSimple").onclick = () => setMode("simple"); $("mDetail").onclick = () => setMode("detail");
  $("sRun").onclick = () => run({"간단": simplePayload(), "_옵션": {"행위제한": false}});
  $("detailRun").onclick = () => lastPayload && run({...lastPayload, "_옵션": {"행위제한": true}});
  ["sAddr", "sBudget", "sArea", "sFloors", "sSite"].forEach(id => $(id).oninput = saveSimple);
  mode = localStorage.getItem(LSMODE) || "simple";
  let okSimple = false, okForm = false, err = "";
  try {
    const r = await fetch("/api/simple"); if (!r.ok) throw new Error("HTTP " + r.status);
    simpleOpts = await r.json(); buildSimple(); okSimple = true;
  } catch (e) { err = String(e.message || e); }
  try {
    const r = await fetch("/api/form"); if (!r.ok) throw new Error("HTTP " + r.status);
    const d = await r.json(); items = Array.isArray(d) ? d : (d["항목"] || d.items || []);
    if (!items.length) throw new Error("빈 양식"); okForm = true;
  } catch (e) { err = err || String(e.message || e); }
  if (!okSimple && !okForm) {
    showNotice($("notice"), [el("b", {text: "서버에 연결되지 않았습니다. "}), "이 화면은 파일로 직접 열면 동작하지 않습니다. 터미널에서 ", el("code", {text: "python -X utf8 scripts/serve.py"}), " 를 실행하면 브라우저가 자동으로 열립니다(주소 http://127.0.0.1:8765). 서버 없이 쓰려면 ", el("code", {text: "python -X utf8 scripts/check.py 카드.json"}), " 을 쓰세요. (", err, ")"], true);
    return;
  }
  if (okForm) build();
  if (!okSimple) { mode = "detail"; showNotice($("notice"), ["간단 입력 선택지(/api/simple)를 받지 못해 자세히 모드로 열었습니다. (", err, ")"], false); }
  if (!okForm) { mode = "simple"; $("mDetail").hidden = true; }
  $("modes").hidden = false; setMode(mode);
}

/* ───── 간단 모드: 어디에·무엇을·예산(+선택 3칸) ───── */
const LSSIMPLE = "lawcheck.simple.v1", LSMODE = "lawcheck.mode.v1";
let mode = "simple", simpleOpts = null, simple = {};
function loadSimple() { try { simple = JSON.parse(localStorage.getItem(LSSIMPLE)) || {}; } catch (e) { simple = {}; } }
function saveSimple() { simple = {주소: $("sAddr").value, 무엇: simple.무엇 || "", 예산_억원: $("sBudget").value, 연면적_m2: $("sArea").value, 층수: $("sFloors").value, 부지면적_m2: $("sSite").value};
  try { localStorage.setItem(LSSIMPLE, JSON.stringify(simple)); } catch (e) {} }
function simplePayload() {
  saveSimple(); const n = (v) => (v === "" || v === undefined ? null : Number(v)), o = {"주소": String(simple.주소 || "").trim(), "무엇": simple.무엇 || ""};
  [["예산_억원"], ["연면적_m2"], ["층수"], ["부지면적_m2"]].forEach(([k]) => { const v = n(simple[k]); if (v !== null && !isNaN(v)) o[k] = v; });
  return o;
}
function buildSimple() {
  loadSimple();
  $("sAddr").value = simple.주소 || ""; $("sBudget").value = simple.예산_억원 ?? ""; $("sArea").value = simple.연면적_m2 ?? ""; $("sFloors").value = simple.층수 ?? ""; $("sSite").value = simple.부지면적_m2 ?? "";
  const w = $("sWhat"); w.replaceChildren();
  (simpleOpts["무엇"] || []).forEach((o) => {
    const r = el("input", {type: "radio", name: "what", value: o.id}); r.checked = simple.무엇 === o.id;
    r.onchange = () => { simple.무엇 = o.id; saveSimple(); };
    w.append(el("label", {}, r, el("b", {text: o.라벨}), el("small", {text: o.설명 || ""})));
  });
  $("sBasis").textContent = simpleOpts["예산_해석"] ? "추정한 내용은 결과 맨 위에 '이렇게 추정했습니다'로 표시됩니다." : "";
}
function setMode(m) {
  mode = m; try { localStorage.setItem(LSMODE, m); } catch (e) {}
  $("simpleArea").hidden = m !== "simple"; $("formArea").hidden = m !== "detail";
  $("mSimple").className = "tab" + (m === "simple" ? " on" : ""); $("mDetail").className = "tab" + (m === "detail" ? " on" : "");
  $("modes").hidden = false; if (m === "detail" && items.length) refresh();
}
init();
