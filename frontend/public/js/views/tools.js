// Tools: the apps Atlas can use (pick one to see its tools), a search by what you want to do, the registry, and
// adding a tool (the last two live in registry.js and addtool.js).
import { $, api, esc, toast } from "../core.js";
import { icon } from "../icons.js";
import { appName, appTile, riskPill, toolLabel } from "../ui.js";
import { editContract, loadAdd } from "./addtool.js";
import { loadRegistry, openTool } from "./registry.js";
import { loadServers } from "./servers.js";

let allTools = null, byApp = new Map(), openApp = null;

$("tools-search-icon").innerHTML = icon("search");

function row(t, withApp) {
  return `<div class="tool-row">${appTile(t.app, withApp ? "md" : "sm")}
    <div class="meta"><b>${esc(toolLabel(t.name))}</b>${withApp ? `<span class="muted small">${esc(appName(t.app))}</span>` : ""}
      <span class="small muted">${esc(t.description)}</span></div>${riskPill(t.risk)}</div>`;
}

function showTab(tab) {
  for (const b of $("tools-tabs").querySelectorAll("button")) b.classList.toggle("active", b.dataset.tab === tab);
  for (const name of ["apps", "servers", "registry", "add"]) $(`tools-pane-${name}`).hidden = name !== tab;
  if (tab === "servers") loadServers();
  if (tab === "registry") loadRegistry();
  if (tab === "add") loadAdd();
}
$("tools-tabs").addEventListener("click", (e) => { const b = e.target.closest("button"); if (b) showTab(b.dataset.tab); });

// the other panes tell this one when the registry changed, or that a tool should open for editing
document.addEventListener("tools:changed", async (e) => {
  allTools = null;
  await load();
  if (e.detail && e.detail.tool) { showTab("registry"); await loadRegistry(true); openTool(e.detail.tool); }
  else loadRegistry(true);
});
document.addEventListener("tools:edit", (e) => { showTab("add"); editContract(e.detail); });

export async function load() {
  if (!allTools) {
    try { allTools = await api("/v1/tools"); } catch (e) { $("tools-apps").innerHTML = `<p class="error">${esc(e.message)}</p>`; return; }
    byApp = new Map();
    for (const t of allTools) (byApp.get(t.app) || byApp.set(t.app, []).get(t.app)).push(t);
  }
  $("tools-count").textContent = `${allTools.length.toLocaleString()} tools across ${byApp.size} apps`;
  paintApps();
}

function paintApps() {
  // built-in apps first (they work without any sign-in), then the rest by name
  const apps = [...byApp.keys()].sort((a, b) => (byApp.get(b)[0].source === "native") - (byApp.get(a)[0].source === "native")
    || appName(a).localeCompare(appName(b)));
  $("tools-apps").innerHTML = apps.map((app) => {
    const n = byApp.get(app).length;
    return `<button type="button" class="app-card${app === openApp ? " active" : ""}" data-app="${esc(app)}">${appTile(app, "lg")}
      <span class="meta"><b>${esc(appName(app))}</b><span class="muted small">${n} tool${n === 1 ? "" : "s"}</span></span></button>`;
  }).join("");
}

function showApp(app) {
  const box = $("tools-app");
  if (openApp === app || !app) { openApp = null; box.hidden = true; paintApps(); return; }
  openApp = app;
  const tools = byApp.get(app);
  box.innerHTML = `<div class="view-head"><div class="lead">${appTile(app, "lg")}<div class="meta"><h3>${esc(appName(app))}</h3>
      <span class="muted small">${tools.length} tool${tools.length === 1 ? "" : "s"}${tools[0].source === "native" ? " · built in, works offline" : ""}</span></div></div>
      <button type="button" class="ghost small" data-close>Close</button></div>
    <div>${tools.map((t) => row(t, false)).join("")}</div>`;
  box.hidden = false;
  paintApps();
  // put the list right after the clicked app's row in the grid would reflow; show it above the grid instead
  $("tools-apps").before(box);
  box.scrollIntoView({ block: "nearest", behavior: "smooth" });
}

$("tools-apps").addEventListener("click", (e) => {
  const card = e.target.closest(".app-card");
  if (card) showApp(card.dataset.app);
});
$("tools-app").addEventListener("click", (e) => { if (e.target.closest("[data-close]")) showApp(null); });

let timer = null;
async function search() {
  const q = $("tools-q").value.trim(), out = $("tools-results");
  if (!q) { out.hidden = true; $("tools-apps").hidden = false; return; }
  try {
    const hits = await api(`/v1/tools/search?q=${encodeURIComponent(q)}&k=12`);
    out.innerHTML = hits.length ? `<div class="panel">${hits.map((t) => row(t, true)).join("")}</div>` : `<p class="muted">Nothing matches that.</p>`;
    out.hidden = false;
    $("tools-apps").hidden = true; $("tools-app").hidden = true; openApp = null;
  } catch (err) { toast(err.message); }
}
$("tools-form").addEventListener("submit", (e) => { e.preventDefault(); clearTimeout(timer); search(); });
$("tools-q").addEventListener("input", () => { clearTimeout(timer); timer = setTimeout(search, 300); });
