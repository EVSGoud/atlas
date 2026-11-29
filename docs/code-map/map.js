// The code map: draws what data.js holds (window.ATLAS_MAP, written by build.py from the code and guide.json).
// Four views: the layers and an import check, a folder tree with each file's classes and methods, journeys through
// the code, and the rules it keeps. Nothing here describes Atlas itself: that's all in guide.json and the code.
"use strict";
const MAP = window.ATLAS_MAP;
const $ = (s, el = document) => el.querySelector(s);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

let G, MODS = new Map(), TREE = null;
const state = { sel: "folder:atlas", priv: false, open: new Set(["atlas", "atlas/services", "atlas/api"]), journey: "chat" };
try { const saved = JSON.parse(localStorage.getItem("atlas-map") || "{}"); state.sel = saved.sel || state.sel; state.priv = !!saved.priv; } catch (e) { /* no storage */ }
const remember = () => { try { localStorage.setItem("atlas-map", JSON.stringify({ sel: state.sel, priv: state.priv })); } catch (e) { /* fine */ } };

const topPkg = (id) => (id.startsWith("frontend/") ? "frontend" : id.split(".")[1] || "atlas");
const layerOf = (id) => G.layer_of[topPkg(id)] || "core";
const lcVar = (key) => (G.layers.find((l) => l.key === key) || {}).color || "--l-wire";
const lc = (id) => `var(${lcVar(layerOf(id))})`;
const source = (path, line) => `${G.repo}/blob/${G.branch}/${path}${line ? `#L${line}` : ""}`;

function folderOf(m) {
  const parts = m.path.replace("backend/src/", "").split("/");
  parts.pop();
  return parts.join("/");
}
const fileName = (m) => m.path.split("/").pop();
const short = (text) => (text || "").split(/(?<=\.)\s/)[0];

function buildTree() {
  const root = { path: "", name: "", kids: new Map(), files: [] };
  const node = (path) => {
    let n = root;
    for (const seg of path.split("/").filter(Boolean)) {
      const p = n.path ? `${n.path}/${seg}` : seg;
      if (!n.kids.has(seg)) n.kids.set(seg, { path: p, name: seg, kids: new Map(), files: [] });
      n = n.kids.get(seg);
    }
    return n;
  };
  for (const m of [...MAP.modules, ...MAP.frontend]) node(folderOf(m)).files.push(m);
  for (const [kind, list] of Object.entries(MAP.tests)) {
    const k = node(`tests/${kind}`);
    for (const f of list) k.files.push({ id: `tests/${kind}/${f.file}`, path: `backend/tests/${kind}/${f.file}`, lines: 0, doc: f.doc, tests: f.tests, kind: "test" });
  }
  return root;
}
function findFolder(path) {
  let n = TREE;
  for (const seg of path.split("/").filter(Boolean)) { n = n.kids.get(seg); if (!n) return null; }
  return n;
}
const countLines = (n) => n.files.reduce((a, f) => a + (f.lines || 0), 0) + [...n.kids.values()].reduce((a, k) => a + countLines(k), 0);
const folderLayer = (path) => (path.startsWith("frontend") ? "front" : path.startsWith("tests") ? "core" : G.layer_of[path.split("/")[1]] || "wire");

// ---------------------------------------------------------------- navigation
function route() {
  const v = (location.hash || "#layers").slice(1);
  const view = ["layers", "explore", "journeys", "rules"].includes(v) ? v : "layers";
  document.querySelectorAll("section.view").forEach((s) => { s.hidden = s.id !== `v-${view}`; });
  document.querySelectorAll("nav.tabs a").forEach((a) => a.setAttribute("aria-current", a.dataset.view === view ? "page" : "false"));
}
function go(sel) {
  state.sel = sel; remember();
  const m = sel.startsWith("mod:") ? MODS.get(sel.slice(4)) : null;
  let acc = "";
  for (const seg of (m ? folderOf(m) : sel.slice(7)).split("/").filter(Boolean)) { acc = acc ? `${acc}/${seg}` : seg; state.open.add(acc); }
  if (location.hash !== "#explore") location.hash = "explore";
  $("#q").value = ""; $("#results").hidden = true; $("#tree").hidden = false;
  drawTree(); drawDetail();
  window.scrollTo({ top: 0 });
  const btn = document.querySelector(`#tree [data-sel="${CSS.escape(sel)}"]`);
  if (btn) btn.scrollIntoView({ block: "nearest" });
}

// ---------------------------------------------------------------- layers
function drawStats() {
  const mods = MAP.modules;
  const methods = mods.reduce((a, m) => a + m.classes.reduce((b, c) => b + c.methods.length, 0), 0);
  const fns = mods.reduce((a, m) => a + m.functions.length, 0), lines = mods.reduce((a, m) => a + m.lines, 0);
  const tests = Object.values(MAP.tests).flat().reduce((a, t) => a + t.tests, 0);
  $("#stats").innerHTML = [[mods.length, "Python modules"], [lines.toLocaleString(), "lines of backend code"], [methods, "methods"],
    [fns, "functions"], [MAP.frontend.length, "web app files"], [tests, "test functions"]].map(([n, l]) => `<span><b>${n}</b>${l}</span>`).join("");
}
function pkgChip(path) {
  const isFile = path.endsWith(".py");
  const m = isFile ? MAP.modules.find((x) => x.path === `backend/src/${path}`) : null;
  const f = isFile ? null : findFolder(path);
  const label = path.replace(/^atlas\//, "").replace(/^frontend\/public\//, "") + (isFile ? "" : "/");
  const desc = short(isFile ? m && m.summary : G.folders[path]);
  return `<button class="pkg" data-go="${esc(isFile ? (m ? `mod:${m.id}` : "") : `folder:${path}`)}"><span class="n">${esc(label)}</span><span class="d">${esc(desc)}${f ? ` · ${f.files.length} files` : ""}</span></button>`;
}
function drawLayers() {
  $("#bands").innerHTML = G.layers.map((l, i) => `${i ? `<div class="arrow">uses ↓</div>` : ""}
    <div class="band" style="--lc: var(${l.color})"><div><h3>${esc(l.name)}</h3><div class="what">${esc(l.what)}</div></div>
      <div class="pkgs">${l.pkgs.map(pkgChip).join("")}</div></div>`).join("");
  $("#wire-chips").innerHTML = pkgChip("atlas/container.py");
  const pk = (id) => id.split(".")[1] || "atlas";
  const up = [], counts = {};
  for (const m of MAP.modules) for (const u of m.uses) {
    const a = pk(m.id), b = pk(u);
    (counts[a] = counts[a] || {})[b] = (counts[a][b] || 0) + 1;
    if (a !== b && (G.rank[b] ?? 0) > (G.rank[a] ?? 0)) up.push(`${m.id} → ${u}`);
  }
  const total = MAP.modules.reduce((a, m) => a + m.uses.length, 0);
  const order = Object.keys(G.rank).sort((a, b) => G.rank[b] - G.rank[a]).filter((k) => counts[k] || Object.values(counts).some((c) => c[k]));
  $("#layer-check").innerHTML = up.length
    ? `<div class="check bad"><div><b>${up.length} imports go up a layer.</b><br>${up.map(esc).join("<br>")}</div></div>`
    : `<div class="check"><div><b>No import goes up a layer.</b> Checked ${total} imports between ${MAP.modules.length} modules, in this order: ${[...order].reverse().join(" → ")}.</div></div>`;
  $("#matrix").innerHTML = `<tr><th>imports ↓ from →</th>${order.map((c) => `<th>${c}</th>`).join("")}</tr>` + order.map((r) => `<tr><th>${r}</th>${order.map((c) => {
    const n = (counts[r] || {})[c] || 0;
    return `<td class="${r === c ? "self" : !n ? "z" : G.rank[c] > G.rank[r] ? "up" : "ok"}">${n || "·"}</td>`;
  }).join("")}</tr>`).join("");
}

// ---------------------------------------------------------------- files and methods
function drawTree() {
  const row = (n) => {
    const parts = [];
    for (const k of [...n.kids.values()].sort((a, b) => a.name.localeCompare(b.name))) {
      const open = state.open.has(k.path), sel = `folder:${k.path}`;
      parts.push(`<div class="fold" role="treeitem" aria-expanded="${open}"><button data-sel="${esc(sel)}" data-fold="${esc(k.path)}" aria-selected="${state.sel === sel}" style="--lc: var(${lcVar(folderLayer(k.path))})"><span class="car">${open ? "▾" : "▸"}</span><span class="sw"></span><span>${esc(k.name)}/</span><span class="ln">${k.files.length + k.kids.size}</span></button>${open ? `<div class="kids" role="group">${row(k)}</div>` : ""}</div>`);
    }
    for (const f of [...n.files].sort((a, b) => fileName(a).localeCompare(fileName(b)))) {
      if (f.kind === "test") continue;
      const sel = `mod:${f.id}`;
      parts.push(`<div role="treeitem"><button data-sel="${esc(sel)}" aria-selected="${state.sel === sel}" style="--lc: ${lc(f.id)}" title="${esc(f.summary || f.doc || "")}"><span class="car"></span><span class="fn">${esc(fileName(f))}</span><span class="ln">${f.lines || ""}</span></button></div>`);
    }
    return parts.join("");
  };
  $("#tree").innerHTML = row(TREE);
}
const chipFor = (id) => `<button class="chip" data-go="mod:${esc(id)}" style="--lc: ${lc(id)}" title="${esc((MODS.get(id) || {}).summary)}"><span class="sw"></span>${esc(id.replace(/^atlas\./, ""))}</button>`;
function methodRow(f, path) {
  const routeText = f.route ? f.route.replace(/^router\./, "").replace("(", " ").replace(/\)$/, "") : "";
  return `<div class="meth${f.private ? " priv" : ""}">
    <div class="mn">${f.async ? `<span class="as">async</span>` : ""}${esc(f.name)}<span class="sg">${esc(f.sig)}</span></div>
    <a class="src" href="${esc(source(path, f.line))}" target="_blank" rel="noopener">line ${f.line} · ${f.lines} lines</a>
    ${routeText ? `<div class="mr">${esc(routeText)}</div>` : ""}
    ${f.doc ? `<div class="md">${esc(f.doc)}</div>` : ""}
  </div>`;
}
function crumbs(path, last) {
  return path.split("/").map((seg, i, a) => `<button data-go="folder:${esc(a.slice(0, i + 1).join("/"))}">${esc(seg)}</button>`).join("<span>/</span>") + (last ? `<span>/</span><span>${esc(last)}</span>` : "");
}
function drawFolder(el, path) {
  const n = findFolder(path);
  if (!n) { el.innerHTML = `<p class="empty">That folder isn't in the map.</p>`; return; }
  const L = G.layers.find((l) => l.key === folderLayer(path));
  const kids = [...n.kids.values()].sort((a, b) => a.name.localeCompare(b.name));
  const files = [...n.files].sort((a, b) => fileName(a).localeCompare(fileName(b)));
  el.innerHTML = `<div class="crumbs">${crumbs(path)}</div>
    <div class="dhead"><h2>${esc(path)}/</h2><span class="pill" style="--lc: var(${lcVar(folderLayer(path))})">${esc(L ? L.name : "Wiring")}</span><span class="meta">${files.length} files · ${kids.length} folders${countLines(n) ? ` · ${countLines(n).toLocaleString()} lines` : ""}</span></div>
    <p class="role">${esc(G.folders[path] || "")}</p>
    ${kids.length ? `<h3 class="subhead">Folders</h3><div class="files">${kids.map((k) => `<button class="frow" data-go="folder:${esc(k.path)}"><span class="fn">${esc(k.name)}/</span><span class="fs">${esc(short(G.folders[k.path]))}</span><span class="ln">${k.files.length} files</span></button>`).join("")}</div>` : ""}
    ${files.length ? `<h3 class="subhead">Files</h3><div class="files">${files.map((f) => (f.kind === "test"
      ? `<a class="frow" href="${esc(source(f.path))}" target="_blank" rel="noopener"><span class="fn">${esc(fileName(f))}</span><span class="fs">${esc(f.doc)}</span><span class="ln">${f.tests} tests</span></a>`
      : `<button class="frow" data-go="mod:${esc(f.id)}"><span class="fn">${esc(fileName(f))}</span><span class="fs">${esc(f.summary || f.doc)}</span><span class="ln">${f.lines} lines</span></button>`)).join("")}</div>` : ""}`;
}
function drawDetail() {
  const el = $("#detail");
  if (state.sel.startsWith("folder:")) { drawFolder(el, state.sel.slice(7)); return; }
  const m = MODS.get(state.sel.slice(4));
  if (!m) { el.innerHTML = `<p class="empty">That file isn't in the map.</p>`; return; }
  const L = G.layers.find((l) => l.key === layerOf(m.id));
  const head = `<div class="crumbs">${crumbs(folderOf(m), fileName(m))}</div>
    <div class="dhead"><h2>${esc(fileName(m))}</h2><span class="pill" style="--lc: ${lc(m.id)}">${esc(L ? L.name : "Wiring")}</span>
      <span class="meta">${m.lines} lines</span><a class="src" href="${esc(source(m.path))}" target="_blank" rel="noopener">open in the code</a></div>
    <p class="doc">${esc(m.doc || "No description at the top of this file.")}</p>`;
  if (m.id.startsWith("frontend/")) {
    el.innerHTML = head + (m.exports.length ? `<h3 class="subhead">What it exports</h3><div class="chips">${m.exports.map((x) => `<span class="chip" style="cursor:default">${esc(x)}</span>`).join("")}</div>` : "");
    return;
  }
  const show = (f) => state.priv || !f.private || f.name === "__init__";
  const hidden = m.classes.reduce((a, c) => a + c.methods.filter((f) => !show(f)).length, 0) + m.functions.filter((f) => !show(f)).length;
  el.innerHTML = head + `
    ${m.classes.length ? `<h3 class="subhead">Classes</h3>${m.classes.map((c) => `<div class="cls">
        <div class="ch"><span class="cn">${esc(c.name)}</span>${c.bases.length ? ` <span class="cb">(${esc(c.bases.join(", "))})</span>` : ""} <span class="meta">· ${c.methods.length} methods · ${c.lines} lines</span>${c.doc ? `<div class="cd">${esc(c.doc)}</div>` : ""}</div>
        ${c.methods.filter(show).map((f) => methodRow(f, m.path)).join("") || `<div class="meth"><div class="md">No ${state.priv ? "" : "public "}methods.</div></div>`}
      </div>`).join("")}` : ""}
    ${m.functions.filter(show).length ? `<h3 class="subhead">Functions</h3><div class="cls">${m.functions.filter(show).map((f) => methodRow(f, m.path)).join("")}</div>` : ""}
    ${hidden ? `<p class="meta" style="margin-top:10px">${hidden} internal ${hidden === 1 ? "method" : "methods"} hidden. Tick “Show internal methods” to see them.</p>` : ""}
    ${m.constants.length ? `<h3 class="subhead">Constants</h3><div class="chips">${m.constants.map((x) => `<span class="chip" style="cursor:default">${esc(x)}</span>`).join("")}</div>` : ""}
    <h3 class="subhead">Uses</h3>${m.uses.length ? `<div class="chips">${m.uses.map(chipFor).join("")}</div>` : `<p class="empty">Nothing else in Atlas.</p>`}
    <h3 class="subhead">Used by</h3>${m.used_by.length ? `<div class="chips">${m.used_by.map(chipFor).join("")}</div>` : `<p class="empty">Nothing imports it directly (an entry point, or loaded by name).</p>`}`;
}

function search(q) {
  q = q.trim().toLowerCase();
  const res = $("#results"), tree = $("#tree");
  if (!q) { res.hidden = true; tree.hidden = false; return; }
  const hits = [];
  const score = (name, text) => { name = name.toLowerCase(); return name === q ? 3 : name.includes(q) ? 2 : (text || "").toLowerCase().includes(q) ? 1 : 0; };
  const where = (m) => m.id.replace(/^atlas\./, "");
  for (const m of MAP.modules) {
    const s = score(`${fileName(m)} ${m.id}`, m.summary);
    if (s) hits.push({ s: s + 0.5, k: "file", t: where(m), d: m.summary, sel: `mod:${m.id}` });
    const fns = [...m.classes.flatMap((c) => c.methods.map((f) => [`${c.name}.${f.name}`, f])), ...m.functions.map((f) => [f.name, f])];
    for (const c of m.classes) { const cs = score(c.name, c.doc); if (cs) hits.push({ s: cs + 0.3, k: "class", t: c.name, d: `${where(m)} · ${c.doc}`, sel: `mod:${m.id}` }); }
    for (const [label, f] of fns) {
      const fs = score(f.name, f.doc);
      if (fs && (state.priv || !f.private || fs > 1)) hits.push({ s: fs, k: m.classes.length && label.includes(".") ? "method" : "function", t: label, d: where(m) + (f.doc ? ` · ${f.doc}` : ""), sel: `mod:${m.id}` });
    }
  }
  for (const m of MAP.frontend) { const s = score(fileName(m), m.doc); if (s) hits.push({ s: s + 0.5, k: "web app", t: m.path.replace("frontend/public/", ""), d: m.doc, sel: `mod:${m.id}` }); }
  for (const [p, d] of Object.entries(G.folders)) { const s = score(p, d); if (s) hits.push({ s: s + 0.6, k: "folder", t: `${p}/`, d, sel: `folder:${p}` }); }
  hits.sort((a, b) => b.s - a.s);
  tree.hidden = true; res.hidden = false;
  res.innerHTML = hits.length ? hits.slice(0, 80).map((h) => `<button data-go="${esc(h.sel)}"><span class="k">${esc(h.k)}</span> <span class="t">${esc(h.t)}</span><span class="s">${esc(h.d)}</span></button>`).join("")
    + (hits.length > 80 ? `<p class="meta" style="padding:6px 8px">${hits.length - 80} more: try a longer search.</p>` : "")
    : `<p class="empty" style="padding:8px">Nothing matches “${esc(q)}”.</p>`;
}

// ---------------------------------------------------------------- journeys and rules
function drawJourneys() {
  $("#jpick").innerHTML = G.journeys.map((j) => `<button data-j="${j.id}" aria-pressed="${state.journey === j.id}">${esc(j.name)}</button>`).join("");
  const j = G.journeys.find((x) => x.id === state.journey) || G.journeys[0];
  $("#journey").innerHTML = `<h3 style="font-size:18px;font-weight:700">${esc(j.name)}</h3><p>${esc(j.intro)}</p>
    <ol class="steps">${j.steps.map(([id, fn, text]) => {
      const label = id.replace(/^atlas\./, "").replace("frontend/public/", "");
      const chip = MODS.has(id) ? `<button class="chip" data-go="mod:${esc(id)}" style="--lc: ${lc(id)}"><span class="sw"></span>${esc(label)}</button>` : `<span class="chip">${esc(label)}</span>`;
      return `<li style="--lc: ${lc(id)}"><div></div><div><div class="who">${chip}${fn ? `<code class="meta">${esc(fn)}</code>` : ""}</div><div class="txt">${esc(text)}</div></div></li>`;
    }).join("")}</ol>`;
}
function drawRules() {
  $("#rules").innerHTML = G.rules.map((r) => `<div class="rule"><h3>${esc(r.h)}</h3>${r.p ? `<p>${esc(r.p)}</p>` : ""}${r.pre ? `<pre>${esc(r.pre)}</pre>` : ""}${r.list ? `<ul>${r.list.map((x) => `<li>${esc(x)}</li>`).join("")}</ul>` : ""}</div>`).join("");
}

// ---------------------------------------------------------------- events
document.addEventListener("click", (e) => {
  const g = e.target.closest("[data-go]");
  if (g && g.dataset.go) { e.preventDefault(); go(g.dataset.go); return; }
  const t = e.target.closest("#tree button[data-sel]");
  if (t) {
    const fold = t.dataset.fold;
    if (fold) { if (state.sel === t.dataset.sel && state.open.has(fold)) state.open.delete(fold); else state.open.add(fold); }
    state.sel = t.dataset.sel; remember(); drawTree(); drawDetail();
    return;
  }
  const j = e.target.closest("[data-j]");
  if (j) { state.journey = j.dataset.j; drawJourneys(); }
});
window.addEventListener("hashchange", route);

(function boot() {
  if (!MAP) { $("#loading").textContent = "data.js didn't load. It sits next to this page; run python docs/code-map/build.py to make it."; return; }
  G = MAP.guide;
  for (const m of [...MAP.modules, ...MAP.frontend]) MODS.set(m.id, m);
  TREE = buildTree();
  if (!(state.sel.startsWith("folder:") ? findFolder(state.sel.slice(7)) : MODS.has(state.sel.slice(4)))) state.sel = "folder:atlas";
  $("#priv").checked = state.priv;
  $("#priv").addEventListener("change", (e) => { state.priv = e.target.checked; remember(); drawDetail(); search($("#q").value); });
  $("#q").addEventListener("input", (e) => search(e.target.value));
  $("#loading").hidden = true;
  drawStats(); drawLayers(); drawTree(); drawDetail(); drawJourneys(); drawRules();
  route();
}());
