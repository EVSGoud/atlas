// Add a tool: a form (or a pasted contract) on the left, and on the right what Atlas would make of it, from the
// server's own rules. Nothing is saved until "Add to registry".
import { $, api, esc, toast } from "../core.js";
import { icon } from "../icons.js";
import { appName, appTile, riskPill } from "../ui.js";

const TYPES = ["string", "number", "integer", "boolean", "array", "object"];
const BY_DEFAULT = { allow: "Runs without asking, unless it carries data from another app", ask: "Asks you before it runs", deny: "Refused: Atlas won't run this" };
const WHERE = { path: "URL", query: "query string", body: "body" };
const value = (id) => $(id).value.trim();
const words = (id) => value(id).split(",").map((w) => w.trim()).filter(Boolean);
let timer = null, ready = null, asked = 0, checkedRole = false;

function fieldRow(list, { name = "", type = "string", required = true } = {}) {
  const row = document.createElement("div");
  row.className = "field-row";
  row.innerHTML = `<input aria-label="Name" placeholder="name" value="${esc(name)}">
    <select aria-label="Type">${TYPES.map((t) => `<option${t === type ? " selected" : ""}>${t}</option>`).join("")}</select>
    <label class="check"><input type="checkbox"${required ? " checked" : ""}> Required</label>
    <button type="button" class="ghost small" aria-label="Remove">${icon("x")}</button>`;
  row.querySelector("button").addEventListener("click", () => { row.remove(); changed(); });
  $(list).append(row);
  return row;
}

function schemaFrom(list, holes = []) {
  const properties = {}, required = [];
  for (const row of $(list).querySelectorAll(".field-row")) {
    const name = row.querySelector("input").value.trim();
    if (!name) continue;
    properties[name] = { type: row.querySelector("select").value };
    if (row.querySelector("[type=checkbox]").checked) required.push(name);
  }
  for (const hole of holes) {                     // whatever the URL needs is a required argument
    properties[hole] = properties[hole] || { type: "string" };
    if (!required.includes(hole)) required.push(hole);
  }
  return { type: "object", properties, required };
}

// null while the form can't describe a tool yet; throws if the pasted JSON or undo arguments aren't JSON
function contract() {
  if (value("add-json")) return JSON.parse(value("add-json"));
  if (!value("add-app") || !value("add-name") || value("add-description").length < 10 || !value("add-endpoint")) return null;
  const holes = [...value("add-endpoint").matchAll(/\{([^{}]*)\}/g)].map((m) => m[1]);
  const output = schemaFrom("add-outs");
  const body = { app: value("add-app"), name: value("add-name"), description: value("add-description"), method: $("add-method").value,
                 endpoint: value("add-endpoint"), input_schema: schemaFrom("add-args", holes), timeout_s: Number($("add-timeout").value) || 20,
                 idempotent: $("add-idempotent").checked, shared: $("add-shared").checked, capabilities: words("add-capabilities") };
  if (Object.keys(output.properties).length) body.output_schema = output;
  if ($("add-risk").value) body.risk = $("add-risk").value;
  if (value("add-auth")) body.auth_ref = value("add-auth");
  if (value("add-header")) body.auth_scheme = { type: "api_key", location: "header", name: value("add-header") };
  if (value("add-undo")) body.undo_tool = value("add-undo");
  if (value("add-undo-args")) body.undo_args = JSON.parse(value("add-undo-args"));
  return body;
}

const line = (tone, mark, html) => `<li><span class="${tone}">${icon(mark)}</span><span>${html}</span></li>`;

function paint(c, r) {
  const places = Object.entries(r.sections);
  const sent = places.length ? places.map(([k, where]) => `<b>${esc(k)}</b> in the ${WHERE[where]}`).join(", ") : "No arguments";
  $("add-preview").innerHTML = `
    <div class="preview-tool">${appTile(c.app, "md")}<div class="meta"><b>${esc(appName(c.app))}</b><span class="mono small">${esc(r.tool)}</span></div>${riskPill(r.risk)}</div>
    <pre class="mono">${esc(r.method)} ${esc(r.url)}</pre>
    <ul class="preview-list">
      ${line("good", "shield", esc(BY_DEFAULT[r.by_default] || r.by_default))}
      ${line("good", "send", sent)}
      ${line(r.retries ? "good" : "warn", "refresh", r.retries ? `Retries up to ${r.retries} times` : "Never retries a timeout: it comes back to you")}
      ${r.risk === "read" ? "" : line(r.undo ? "good" : "warn", "undo", r.undo ? `Can be undone with ${esc(r.undo)}` : "Can't be undone")}
      ${r.replaces ? line("warn", "alert", "This replaces a tool with the same name, and goes back through the rules") : ""}
      ${r.notes.map((n) => line("warn", "alert", esc(n))).join("")}
      ${r.problems.map((p) => line("bad", "x", esc(p))).join("")}
      ${r.ok ? line("good", "check", "Passes the tool contract") : ""}
    </ul>`;
}

function stopped(message) {
  ready = null;
  $("add-save").disabled = true;
  $("add-preview").innerHTML = `<p class="${message ? "error" : "muted"} small">${esc(message || "Fill in the app, name, description and URL to see how Atlas would treat this tool.")}</p>`;
}

async function check() {
  const mine = ++asked;
  let body;
  try { body = contract(); } catch (e) { stopped("That JSON doesn't parse yet."); return; }
  if (!body) { stopped(""); return; }
  try {
    const r = await api("/v1/tools/check", { method: "POST", body });
    if (mine !== asked) return;                   // something newer was typed
    paint(body, r);
    ready = r.ok ? body : null;
    $("add-save").disabled = !r.ok;
  } catch (e) { if (mine === asked) stopped(e.message); }
}

function changed() {
  ready = null;
  $("add-save").disabled = true;
  clearTimeout(timer);
  timer = setTimeout(check, 350);
}

function clear() {
  $("add-form").reset();
  $("add-args").innerHTML = $("add-outs").innerHTML = "";
  $("add-json-wrap").open = false;
  stopped("");
}

export async function loadAdd() {
  if (checkedRole) return;
  checkedRole = true;
  try { $("add-shared-wrap").hidden = !(await api("/v1/auth/me")).scopes.includes("admin"); } catch (e) { /* stays hidden */ }
}

// An existing tool opens as its contract: saving registers it again, through every rule.
export function editContract(c) {
  clear();
  const { shared, ...rest } = c;
  $("add-json").value = JSON.stringify({ ...rest, shared: Boolean(shared) }, null, 2);
  $("add-json-wrap").open = true;
  check();
}

$("add-form").addEventListener("input", changed);
$("add-form").addEventListener("submit", (e) => e.preventDefault());
$("add-arg").addEventListener("click", () => fieldRow("add-args").querySelector("input").focus());
$("add-out").addEventListener("click", () => fieldRow("add-outs").querySelector("input").focus());
$("add-clear").addEventListener("click", clear);
$("add-save").addEventListener("click", async () => {
  if (!ready) return;
  $("add-save").disabled = true;
  try {
    const r = await api("/v1/tools", { method: "POST", body: ready });
    clear();
    toast(`${r.tool} is in the registry.`);
    document.dispatchEvent(new CustomEvent("tools:changed", { detail: { tool: r.tool } }));
  } catch (e) { toast(e.message); check(); }
});
