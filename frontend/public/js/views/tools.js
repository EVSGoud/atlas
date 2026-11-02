// Tools: what Atlas can use, and a search by what you want to do.
import { $, api, esc, toast } from "../core.js";

let allTools = null;

function cards(tools) {
  return tools.map((t) => `<div class="card"><div class="row"><b>${esc(t.name)}</b>
    <span class="pill ${t.risk === "read" ? "good" : t.risk === "write" ? "info" : "warn"}">${esc(t.risk)}</span></div>
    <span class="small">${esc(t.description)}</span>
    <span class="muted small">${esc(t.source)} · ${esc((t.capabilities || []).join(", "))}</span></div>`).join("");
}

export async function load() {
  if (!allTools) {
    try { allTools = await api("/v1/tools"); } catch (e) { $("tools-list").innerHTML = `<p class="error">${esc(e.message)}</p>`; return; }
  }
  const apps = new Set(allTools.map((t) => t.app));
  $("tools-count").textContent = `${allTools.length} tools across ${apps.size} apps`;
  if (!$("tools-q").value) $("tools-list").innerHTML = cards(allTools.slice(0, 60));
}

$("tools-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const q = $("tools-q").value.trim();
  if (!q) { load(); return; }
  try { $("tools-list").innerHTML = cards(await api(`/v1/tools/search?q=${encodeURIComponent(q)}&k=20`)); }
  catch (err) { toast(err.message); }
});
