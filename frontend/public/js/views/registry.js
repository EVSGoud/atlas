// The registry: every tool as stored, filterable, with the full entry for the one you open.
import { $, api, button, esc, toast, when } from "../core.js";
import { appName, appTile, RISK, riskPill, toolLabel } from "../ui.js";

const PAGE = 100;
const SOURCES = { native: "Built in", contract: "Added here", mcp: "MCP server", openapi: "OpenAPI spec", catalog: "Catalog" };
let tools = null, shown = PAGE, openId = null;

$("reg-source").innerHTML = `<option value="">Any source</option>` +
  Object.entries(SOURCES).map(([k, label]) => `<option value="${k}">${label}</option>`).join("");
$("reg-risk").innerHTML = `<option value="">Any risk</option>` +
  Object.entries(RISK).map(([k, [label]]) => `<option value="${k}">${label}</option>`).join("");

export async function loadRegistry(fresh = false) {
  if (tools && !fresh) return;
  try { tools = await api("/v1/tools?everything=true"); } catch (e) { toast(e.message); return; }
  tools.sort((a, b) => (a.owner !== "you") - (b.owner !== "you") || a.name.localeCompare(b.name));
  const ask = tools.filter((t) => ["send", "destructive"].includes(t.risk)).length;
  const stat = (n, label) => `<div class="stat"><b>${n.toLocaleString()}</b><span>${label}</span></div>`;
  $("reg-stats").innerHTML = stat(tools.length, "tools") + stat(new Set(tools.map((t) => t.app)).size, "apps") +
    stat(tools.filter((t) => t.owner === "you").length, "added by you") + stat(ask, "ask before running");
  paint();
}

function matches() {
  const q = $("reg-q").value.trim().toLowerCase(), source = $("reg-source").value, risk = $("reg-risk").value;
  return tools.filter((t) => (!q || t.name.includes(q) || appName(t.app).toLowerCase().includes(q) || t.description.toLowerCase().includes(q))
    && (!source || t.source === source) && (!risk || t.risk === risk) && (!$("reg-mine").checked || t.owner === "you"));
}

function paint() {
  const hits = matches();
  $("reg-rows").innerHTML = hits.slice(0, shown).map((t) => {
    const checks = [t.checked && "Output", t.undoable && "Undo"].filter(Boolean).join(", ") || "None";
    return `<tr data-id="${esc(t.id)}" class="${t.id === openId ? "active" : ""}">
      <td><div class="reg-tool">${appTile(t.app, "md")}<div class="meta"><button type="button" class="link">${esc(toolLabel(t.name))}</button>
        <span class="mono">${esc(t.name)}</span></div></div></td>
      <td>${esc(SOURCES[t.source] || t.source)}</td>
      <td>${t.offered ? riskPill(t.risk) : `<span class="pill bad">Turned off</span>`}</td>
      <td>${t.owner === "you" ? "You" : "Everyone"}</td>
      <td class="muted">${esc(checks)}</td>
      <td class="muted">v${esc(t.version)}</td></tr>`;
  }).join("") || `<tr><td colspan="6" class="empty">Nothing matches that.</td></tr>`;
  $("reg-shown").textContent = `Showing ${Math.min(shown, hits.length).toLocaleString()} of ${hits.length.toLocaleString()}`;
  $("reg-more").hidden = hits.length <= shown;
}

const fact = (label, value) => value === null || value === undefined || value === "" ? "" : `<div><dt>${esc(label)}</dt><dd>${value}</dd></div>`;
const schema = (title, s) => s && Object.keys(s.properties || {}).length ? `<details class="disclosure"><summary>${title}</summary>
  <pre class="mono">${esc(JSON.stringify(s, null, 2))}</pre></details>` : "";

export async function openTool(ref) {
  const hit = tools && tools.find((t) => t.id === ref || t.name === ref);
  if (!hit) return;
  const box = $("reg-detail");
  if (openId === hit.id && !box.hidden && ref === hit.id) { closeTool(); return; }
  let t;
  try { t = await api(`/v1/tools/${encodeURIComponent(hit.id)}`); } catch (e) { toast(e.message); return; }
  openId = t.id;
  const how = t.kind === "mcp" ? "MCP server" : t.kind === "native" ? "Runs inside Atlas" : `<span class="mono">${esc(t.method)} ${esc(t.endpoint)}</span>`;
  box.innerHTML = `<div class="view-head"><div class="lead">${appTile(t.app, "lg")}<div class="meta"><h3>${esc(toolLabel(t.name))}</h3>
      <span class="muted small mono">${esc(t.name)}</span></div></div>${riskPill(t.risk)}</div>
    <p class="muted">${esc(t.description)}</p>
    <dl class="facts">
      ${fact("From", esc(SOURCES[t.source] || t.source))}
      ${fact("Who has it", t.owner === "you" ? "Only you" : "Everyone")}
      ${fact("How it's called", how)}
      ${fact("Connection", t.auth_ref ? esc(t.auth_ref) : "None needed")}
      ${fact("Timeout", `${esc(t.timeout_s)} seconds`)}
      ${fact("If it times out", t.risk === "read" || t.idempotent ? `Retries up to ${esc(t.retries)} times` : "Asks you, since it may have happened")}
      ${fact("Undo", t.undo_tool ? esc(toolLabel(t.undo_tool)) : t.risk === "read" ? "Nothing to undo" : "Can't be undone")}
      ${fact("Version", `${esc(t.version)}, changed ${esc(when(t.updated_at))}`)}
      ${fact("The planner sees it as", esc((t.capabilities || []).join(", ")))}
    </dl>
    ${schema("Arguments", t.input_schema)}${schema("What it returns", t.output_schema)}
    <div class="row actions"></div>`;
  const actions = box.querySelector(".actions");
  if (t.contract) {
    actions.append(button("Edit", "ghost small", async () => {
      document.dispatchEvent(new CustomEvent("tools:edit", { detail: { ...t.contract, shared: t.shared } }));
    }));
  }
  if (t.can_remove) {
    actions.append(button("Remove", "danger small", async () => {
      if (!confirm(`Remove ${t.name} from the registry? Runs can't use it after this.`)) return;
      await api(`/v1/tools/${encodeURIComponent(t.id)}`, { method: "DELETE" });
      closeTool();
      document.dispatchEvent(new CustomEvent("tools:changed"));
      toast("Removed.");
    }));
  }
  actions.append(button("Close", "ghost small", async () => closeTool()));
  box.hidden = false;
  paint();
  box.scrollIntoView({ block: "nearest", behavior: "smooth" });
}

function closeTool() { openId = null; $("reg-detail").hidden = true; paint(); }

$("reg-rows").addEventListener("click", (e) => { const tr = e.target.closest("tr[data-id]"); if (tr) openTool(tr.dataset.id); });
for (const id of ["reg-q", "reg-source", "reg-risk", "reg-mine"]) {
  $(id).addEventListener("input", () => { shown = PAGE; paint(); });
}
$("reg-more").addEventListener("click", () => { shown += PAGE; paint(); });
