// Runs: everything you've asked, newest first; open one to follow it in Chat.
import { $, api, button, esc } from "../core.js";
import { STATUS, showRun } from "./chat.js";

export async function load() {
  const list = $("runs-list");
  list.innerHTML = `<p class="muted">Loading…</p>`;
  try {
    const runs = await api("/v1/runs");
    list.innerHTML = runs.length ? "" : `<p class="muted">No runs yet. Ask something in <a href="#chat">Chat</a>.</p>`;
    for (const r of runs) {
      const item = document.createElement("div");
      item.className = "item";
      item.innerHTML = `<div class="meta"><b>${esc(r.request)}</b><span class="muted small">${new Date(r.created_at * 1000).toLocaleString()}</span></div>
        <span class="pill ${STATUS[r.status] || "info"}">${esc(r.status.replaceAll("_", " "))}</span>`;
      item.append(button("Open", "ghost small", async () => { location.hash = "chat"; showRun(r.run_id); }));
      list.append(item);
    }
  } catch (e) { list.innerHTML = `<p class="error">${esc(e.message)}</p>`; }
}
$("runs-refresh").addEventListener("click", load);
