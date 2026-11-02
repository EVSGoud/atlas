// History: every request you've sent (a "run"), newest first and grouped by day; open one to follow it in Chat.
import { $, api, esc } from "../core.js";
import { icon } from "../icons.js";
import { ago } from "../ui.js";
import { LABEL, STATUS, showRun } from "./chat.js";

let runs = [];

export async function load() {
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
    item.addEventListener("click", () => { location.hash = "chat"; showRun(r.run_id); });
    list.append(item);
  }
}

$("runs-refresh").addEventListener("click", load);
$("runs-filter").addEventListener("input", paint);
