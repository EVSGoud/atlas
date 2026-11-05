// History: every request you've sent (a "run"), newest first and grouped by day; open one to see it in its chat.
// Beside it, the audit log.
import { $, api, esc, when } from "../core.js";
import { icon } from "../icons.js";
import { ago, toolLabel } from "../ui.js";
import { LABEL, openChat, STATUS } from "./chat.js";

let runs = [], audit = [], tab = "runs";

export async function load() {
  if (tab === "audit") return loadAudit();
  const list = $("runs-list");
  list.innerHTML = `<p class="muted">Loading…</p>`;
  try {
    runs = await api("/v1/runs");
    paint();
  } catch (e) { list.innerHTML = `<p class="error">${esc(e.message)}</p>`; }
}

function day(ts) {
  const d = new Date(ts * 1000), today = new Date();
  const diff = Math.floor((new Date(today.toDateString()) - new Date(d.toDateString())) / 86400000);
  return diff === 0 ? "Today" : diff === 1 ? "Yesterday" : diff < 7 ? "This week" : "Earlier";
}

function paint() {
  const list = $("runs-list"), q = $("runs-filter").value.trim().toLowerCase();
  const shown = runs.filter((r) => !q || r.request.toLowerCase().includes(q));
  list.innerHTML = "";
  if (!runs.length) {
    list.innerHTML = `<div class="empty">${icon("history")}<p>Nothing yet. What you ask in <a href="#chat">Chat</a> shows up here.</p></div>`;
    return;
  }
  if (!shown.length) { list.innerHTML = `<p class="muted">No runs match.</p>`; return; }
  let group = "";
  for (const r of shown) {
    const g = day(r.created_at);
    if (g !== group) { group = g; list.insertAdjacentHTML("beforeend", `<div class="group-label">${g}</div>`); }
    const item = document.createElement("button");
    item.type = "button";
    item.className = "item clickable";
    item.innerHTML = `<div class="meta"><b>${esc(r.request)}</b><span class="muted small">${esc(ago(r.created_at))}</span></div>
      <span class="pill ${STATUS[r.status] || "info"}">${esc(LABEL[r.status] || r.status.replaceAll("_", " "))}</span>
      <span class="muted">${icon("chevron")}</span>`;
    item.addEventListener("click", () => { location.hash = "chat"; openChat(r.session_id, r.run_id); });
    list.append(item);
  }
}

async function loadAudit() {
  try { audit = await api("/v1/audit?limit=500"); paintAudit(); }
  catch (e) { $("audit-rows").innerHTML = `<tr><td colspan="4" class="error">${esc(e.message)}</td></tr>`; }
}

function paintAudit() {
  const q = $("audit-filter").value.trim().toLowerCase();
  const shown = audit.filter((e) => !q || e.event.includes(q) || (e.tool || "").includes(q));
  $("audit-rows").innerHTML = shown.map((e) => {
    const detail = JSON.stringify(e.detail, null, 1);
    return `<tr><td class="muted small">${esc(when(e.at))}</td><td>${esc(e.event.replaceAll("_", " "))}</td>
      <td>${e.tool ? esc(toolLabel(e.tool)) : ""}</td>
      <td>${detail.length > 2 ? `<details class="trace"><summary>Show</summary><pre class="mono">${esc(detail)}</pre></details>` : ""}</td></tr>`;
  }).join("") || `<tr><td colspan="4" class="empty">Nothing here yet.</td></tr>`;
}

$("runs-tabs").addEventListener("click", (e) => {
  const b = e.target.closest("button");
  if (!b) return;
  tab = b.dataset.tab;
  for (const x of $("runs-tabs").querySelectorAll("button")) x.classList.toggle("active", x === b);
  $("runs-pane-runs").hidden = tab !== "runs";
  $("runs-pane-audit").hidden = tab !== "audit";
  load();
});
$("audit-filter").addEventListener("input", paintAudit);
$("runs-refresh").addEventListener("click", load);
$("runs-filter").addEventListener("input", paint);
