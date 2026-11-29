// Servers: the MCP servers you've added (status, sign-in, refresh, remove), finding one in the official MCP Registry,
// and adding one by hand. A program on this computer is always shown as its exact command, and runs only after a yes.
import { $, api, esc, toast } from "../core.js";
import { icon } from "../icons.js";
import { appTile } from "../ui.js";

const STATUS = {
  pending: ["Waiting", "muted"], indexing: ["Reading its tools", "info"], ready: ["Ready", "good"],
  needs_sign_in: ["Needs sign-in", "warn"], error: ["Not working", "bad"],
};
const BUSY = new Set(["pending", "indexing"]);
let servers = [], hits = [], poll = null, watchUntil = 0, changed = false;

$("srv-search-icon").innerHTML = icon("search");

const pill = (status) => { const [label, tone] = STATUS[status] || [status, "muted"]; return `<span class="pill ${tone}">${esc(label)}</span>`; };
const toolCount = (s) => ((s.report && s.report.added) || []).length;

function row(s) {
  const n = toolCount(s);
  const where = s.kind === "local"
    ? `<span class="mono small where">${esc((s.command || []).join(" "))}</span>${s.env && s.env.length ? `<span class="muted small">Gets ${s.env.map(esc).join(", ")}</span>` : ""}`
    : `<span class="mono small where">${esc(s.url)}</span>`;
  const said = s.status === "error" || s.status === "needs_sign_in" ? `<span class="small ${s.status === "error" ? "error" : "muted"}">${esc(s.error)}</span>` : "";
  const log = s.kind === "local" && s.status === "error" && s.log ? `<span class="muted small">Its log: <span class="mono">${esc(s.log)}</span></span>` : "";
  return `<div class="tool-row srv-row" data-id="${esc(s.id)}">${appTile(s.app, "md")}
    <div class="meta"><b>${esc(s.app)}</b>
      <span class="muted small">${s.kind === "local" ? "A program on this computer" : "A server on the internet"}${s.status === "ready" ? ` · ${n} tool${n === 1 ? "" : "s"}` : ""}${s.running ? " · running" : ""}</span>
      ${where}${said}${log}</div>
    <div class="actions">${pill(s.status)}
      ${s.status === "needs_sign_in" ? `<button type="button" class="small" data-act="sign-in">Sign in</button>` : ""}
      <button type="button" class="ghost small" data-act="refresh" title="Read its tools again">${icon("refresh")}</button>
      <button type="button" class="ghost small" data-act="remove" title="Remove">${icon("trash")}</button></div></div>`;
}

function paint() {
  $("srv-list").innerHTML = servers.length ? servers.map(row).join("")
    : `<p class="muted small">None yet. Find one below, or add one by hand.</p>`;
}

async function refreshList() {
  try { servers = await api("/v1/tools/servers"); } catch (e) { $("srv-list").innerHTML = `<p class="error">${esc(e.message)}</p>`; return; }
  paint();
  const busy = servers.some((s) => BUSY.has(s.status)) || Date.now() < watchUntil;
  clearTimeout(poll);
  if (busy && !$("tools-pane-servers").hidden) poll = setTimeout(refreshList, 2000);
  if (!busy && changed) { changed = false; document.dispatchEvent(new CustomEvent("tools:changed")); }   // new tools
}

// keep looking for a while: a sign-in in another tab, or a first start that downloads the program
function watch(seconds) { watchUntil = Date.now() + seconds * 1000; changed = true; refreshList(); }

export const loadServers = refreshList;

$("srv-reload").addEventListener("click", refreshList);
$("srv-list").addEventListener("click", async (e) => {
  const b = e.target.closest("button[data-act]");
  if (!b) return;
  const s = servers.find((x) => x.id === b.closest("[data-id]").dataset.id);
  b.disabled = true;
  try {
    if (b.dataset.act === "sign-in") {
      await signIn(s, b.closest("[data-id]"));
    } else if (b.dataset.act === "refresh") {
      await api(`/v1/tools/servers/${s.id}/refresh`, { method: "POST" });
      watch(5);
    } else if (b.dataset.act === "remove") {
      if (!confirm(`Remove ${s.app}? Its tools leave the registry${s.kind === "local" ? " and the program stops" : ""}.`)) return;
      await api(`/v1/tools/servers/${s.id}`, { method: "DELETE" });
      toast(`${s.app} removed.`);
      watch(1);
    }
  } catch (err) { toast(err.message); } finally { b.disabled = false; }
});

// ---------------------------------------------------------------- signing in to a server
// The server chooses where its sign-in page is, so the person sees that site before going there.
async function signIn(s, rowEl) {
  let r;
  try {
    r = await api(`/v1/tools/servers/${s.id}/sign-in`, { method: "POST" });
  } catch (err) {
    if (/register themselves/.test(err.message)) { askForApp(s, rowEl, err.message); return; }
    throw err;
  }
  const other = r.same_site ? "" : `\n\nThis is a different site from the server (${r.server_at}). Only continue if you expected that.`;
  const here = r.finish_here ? "\n\nFinish signing in in this browser, on this computer." : "";
  if (!confirm(`You'll sign in to ${s.app} at ${r.signs_in_at}.${other}${here}\n\nCheck the address bar there before you type a password.`)) return;
  window.open(r.sign_in_url, "_blank", "noopener");
  toast(`Sign in to ${s.app} in the new tab; Atlas reads its tools when you're back.`);
  watch(180);
}

// A sign-in service that doesn't let apps register themselves (GitHub's): the person registers Atlas there.
function askForApp(s, rowEl, why) {
  rowEl.nextElementSibling?.classList.contains("srv-setup") && rowEl.nextElementSibling.remove();
  const form = document.createElement("form");
  form.className = "srv-setup form-grid";
  form.innerHTML = `<p class="small wide">${esc(why)}.</p>
    <label>Client id<input id="srv-app-id-${esc(s.id)}" required autocomplete="off"></label>
    <label>Client secret (if it gave one)<input id="srv-app-secret-${esc(s.id)}" type="password" autocomplete="off"></label>
    <div class="row"><button type="submit">Save and sign in</button><button type="button" class="ghost" data-cancel>Cancel</button></div>`;
  form.querySelector("[data-cancel]").addEventListener("click", () => form.remove());
  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      await api(`/v1/tools/servers/${s.id}/sign-in-app`, { method: "PUT", body: {
        client_id: form.querySelector(`#srv-app-id-${CSS.escape(s.id)}`).value.trim(),
        client_secret: form.querySelector(`#srv-app-secret-${CSS.escape(s.id)}`).value.trim() } });
      form.remove();
      await signIn(s, rowEl);
    } catch (err) { toast(err.message); }
  });
  rowEl.after(form);
  form.querySelector("input").focus();
}

// ---------------------------------------------------------------- running a program: always the person's yes first
function approve(app, command, env) {
  return confirm(`Atlas will run this program on your computer, with your access to it:\n\n${command.join(" ")}\n\n`
    + (env.length ? `It gets these settings: ${env.join(", ")}\n\n` : "")
    + `Its tools join "${app}". Only continue if you trust where it comes from.`);
}

async function added(s) {
  if (s.status === "needs_sign_in") {          // like other MCP apps: ask straight away, still showing the site first
    await refreshList();
    const rowEl = document.querySelector(`#srv-list [data-id="${CSS.escape(s.id)}"]`);
    try { await signIn(s, rowEl); } catch (err) { toast(err.message); }
    return;
  }
  toast(s.status === "error" ? `${s.app}: ${s.error}` : `${s.app} added; reading its tools.`);
  watch(s.kind === "local" ? 150 : 20);
}

// ---------------------------------------------------------------- the registry
function way(o, i) {
  const what = o.kind === "remote" ? `<span class="mono small">${esc(o.url)}</span>`
    : `<span class="mono small">${esc((o.command || [o.package]).join(" "))}</span>`;
  const label = o.kind === "remote" ? "Connect" : "Run here";
  const usable = !o.why_not;
  return `<div class="srv-way"><span class="pill ${o.kind === "remote" ? "info" : "muted"}">${o.kind === "remote" ? "On the internet" : `Runs with ${esc(o.runs_with || o.registry)}`}</span>
    ${what}${usable ? `<button type="button" class="small" data-use="${i}">${label}</button>` : `<span class="muted small">${esc(o.why_not)}</span>`}</div>`;
}

function hit(h, i) {
  const repo = h.repository ? `<a href="${esc(h.repository)}" target="_blank" rel="noopener">code ${icon("external")}</a>` : `<span class="muted small">no code link</span>`;
  return `<div class="srv-hit" data-hit="${i}"><div class="head"><b>${esc(h.title)}</b><span class="muted small">by ${esc(h.publisher || "unknown")} · v${esc(h.version || "?")}</span>${repo}</div>
    <span class="small">${esc(h.description)}</span>
    <div class="srv-ways">${h.options.length ? h.options.map(way).join("") : `<span class="muted small">The entry doesn't say how to run or reach it.</span>`}</div>
    <div class="srv-setup-slot"></div></div>`;
}

function setupForm(h, o) {
  const inputs = (o.inputs || []).map((x) => `<label>${esc(x.label)}${x.hint ? ` <span class="muted small">(${esc(x.hint)})</span>` : ""}
      <input data-input="${esc(x.key)}" required placeholder="${esc(x.format === "filepath" ? "C:/Users/you/Documents" : x.hint)}"></label>`).join("");
  const env = (o.env || []).map((x) => `<label>${esc(x.name)}${x.required ? "" : " (optional)"}${x.description ? ` <span class="muted small">${esc(x.description)}</span>` : ""}
      <input data-env="${esc(x.name)}" ${x.required ? "required" : ""} ${x.secret ? 'type="password" autocomplete="off"' : ""} value="${esc(x.default)}"></label>`).join("");
  return `<form class="srv-setup form-grid" data-option="${esc(o.id)}">
    <label>Name in Atlas<input data-app required pattern="[a-z][a-z0-9_]{1,31}" value="${esc(h.suggested_app)}"></label>
    ${inputs}${env}
    <div class="row"><button type="submit">${o.kind === "remote" ? "Add" : "Review and add"}</button><button type="button" class="ghost" data-cancel>Cancel</button></div></form>`;
}

async function search() {
  const q = $("srv-q").value.trim(), out = $("srv-results");
  if (!q) { out.innerHTML = ""; return; }
  out.innerHTML = `<p class="muted small">Looking in the MCP Registry…</p>`;
  try { hits = await api(`/v1/tools/registry?q=${encodeURIComponent(q)}`); } catch (e) { out.innerHTML = `<p class="error">${esc(e.message)}</p>`; return; }
  out.innerHTML = hits.length ? hits.map(hit).join("") : `<p class="muted small">Nothing in the registry matches that.</p>`;
}

let timer = null;
$("srv-search").addEventListener("submit", (e) => { e.preventDefault(); clearTimeout(timer); search(); });
$("srv-q").addEventListener("input", () => { clearTimeout(timer); timer = setTimeout(search, 450); });

$("srv-results").addEventListener("click", (e) => {
  const card = e.target.closest("[data-hit]");
  if (!card) return;
  const slot = card.querySelector(".srv-setup-slot");
  if (e.target.closest("[data-cancel]")) { slot.innerHTML = ""; return; }
  const use = e.target.closest("[data-use]");
  if (!use) return;
  const h = hits[Number(card.dataset.hit)], o = h.options[Number(use.dataset.use)];
  slot.innerHTML = setupForm(h, o);
  slot.querySelector("input").focus();
});

$("srv-results").addEventListener("submit", async (e) => {
  e.preventDefault();
  const form = e.target, h = hits[Number(form.closest("[data-hit]").dataset.hit)], button = form.querySelector("[type=submit]");
  const body = { name: h.name, option: form.dataset.option, app: form.querySelector("[data-app]").value.trim(), inputs: {}, env: {} };
  for (const i of form.querySelectorAll("[data-input]")) body.inputs[i.dataset.input] = i.value.trim();
  for (const i of form.querySelectorAll("[data-env]")) if (i.value.trim()) body.env[i.dataset.env] = i.value.trim();
  button.disabled = true;
  try {
    let r = await api("/v1/tools/registry/add", { method: "POST", body });
    if (r.needs_approval) {
      if (!approve(r.app, r.command, r.env)) return;
      r = await api("/v1/tools/registry/add", { method: "POST", body: { ...body, approved: true } });
    }
    form.parentElement.innerHTML = "";
    await added(r);
  } catch (err) { toast(err.message); } finally { button.disabled = false; }
});

// ---------------------------------------------------------------- by hand
const words = (line) => [...line.matchAll(/"([^"]*)"|(\S+)/g)].map((m) => m[1] ?? m[2]);

$("srv-add-remote").addEventListener("submit", async (e) => {
  e.preventDefault();
  try {
    const r = await api("/v1/tools/servers", { method: "POST", body: { app: $("srv-r-app").value.trim(), url: $("srv-r-url").value.trim() } });
    e.target.reset();
    await added(r);
  } catch (err) { toast(err.message); }
});

$("srv-add-local").addEventListener("submit", async (e) => {
  e.preventDefault();
  const app = $("srv-l-app").value.trim(), command = words($("srv-l-cmd").value.trim()), env = {};
  for (const line of $("srv-l-env").value.split("\n").map((l) => l.trim()).filter(Boolean)) {
    const at = line.indexOf("=");
    if (at < 1) { toast(`"${line}" isn't NAME=value`); return; }
    env[line.slice(0, at).trim()] = line.slice(at + 1).trim();
  }
  if (!approve(app, command, Object.keys(env))) return;
  try {
    const r = await api("/v1/tools/servers", { method: "POST", body: { app, command, env, approved: true } });
    e.target.reset();
    await added(r);
  } catch (err) { toast(err.message); }
});
