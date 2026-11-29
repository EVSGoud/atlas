// Chat: your chats, sending a request, then following its run (plan, steps, approvals, questions, app sign-ins, undo).
import { $, api, button, esc, store, stream, toast } from "../core.js";
import { icon } from "../icons.js";
import { ago, appName, appTile, toolLabel } from "../ui.js";
import { showFlow } from "./flow.js";

const FINAL = new Set(["done", "partial", "failed", "cancelled", "out_of_scope", "refused", "waiting", "expired"]);
export const STATUS = { done: "good", partial: "warn", waiting: "warn", failed: "bad", cancelled: "muted", out_of_scope: "info", refused: "bad", expired: "muted" };
export const LABEL = { done: "Done", partial: "Partly done", waiting: "Needs you", failed: "Failed", cancelled: "Cancelled", out_of_scope: "Can't do that", expired: "Expired",
                       refused: "Refused", running: "Running", planning: "Planning", queued: "Queued" };
const newId = () => `web-${Math.random().toString(36).slice(2, 10)}`;
let conversation = store.get("atlas.session") || newId();
let onScreen = null;                               // the chat whose messages are in the thread
store.set("atlas.session", conversation);
const runCards = new Map();
const SUGGESTIONS = ["Find my lease and tell me the deposit", "Find the photo from the beach",
                     "Make a folder called Receipts in Documents", "How much space is left on this computer?"];

$("chat-send").innerHTML = icon("send");
for (const text of SUGGESTIONS) {
  $("chat-suggestions").append(button(text, "chip", async () => { $("chat-input").value = text; $("chat-form").requestSubmit(); }));
}
const grow = () => { const t = $("chat-input"); t.style.height = "auto"; t.style.height = `${Math.min(t.scrollHeight, 200)}px`; };
$("chat-input").addEventListener("input", grow);
const started = () => { $("chat-empty").hidden = $("thread").children.length > 0; };

// One request at a time per chat: while this chat's request is working or waiting on you, the box is off (the
// server refuses a second one too). Other chats stay free.
const SETTLED = new Set(["done", "partial", "failed", "cancelled", "out_of_scope", "refused", "expired"]);
let locked = false;
function lock(sending = false) {
  const busy = [...runCards.values()].find((c) => c.status && !SETTLED.has(c.status));
  const was = locked;
  locked = sending || Boolean(busy);
  const input = $("chat-input");
  input.disabled = $("chat-send").disabled = locked;
  for (const chip of $("chat-suggestions").querySelectorAll("button")) chip.disabled = locked;
  input.placeholder = !locked ? "Ask Atlas to do something…"
    : busy && busy.status === "waiting" ? "Answer or approve above to carry on, or stop it. A new chat is free."
    : "Atlas is working on this… A new chat is free.";
  if (was && !locked) input.focus();
}

function useChat(id) {
  conversation = id;
  onScreen = id;
  store.set("atlas.session", id);
  runCards.clear();
  $("thread").innerHTML = "";
  started();
  lock();
}

function bubble(text) {
  const b = document.createElement("div");
  b.className = "msg-user";
  b.textContent = text;
  $("thread").append(b);
}

// Show a saved chat as it was; anything still working carries on updating.
export async function openChat(id, runId) {
  useChat(id);
  let chat;
  try { chat = await api(`/v1/conversations/${encodeURIComponent(id)}`); }
  catch (e) {
    if (e.status === 404) { if (conversation === id) useChat(newId()); } else toast(e.message);
    return paintChats();
  }
  if (conversation !== id) return;                 // another chat was opened meanwhile
  for (const run of chat.runs) {
    bubble(run.request);
    const card = cardFor(run.run_id);
    paintRun(card, run, []);
    if (!FINAL.has(run.status)) poll(run.run_id, card);
  }
  started();
  paintChats();
  const wanted = runCards.get(runId) || $("thread").lastElementChild;
  if (wanted) wanted.scrollIntoView({ block: "end" });
}

let chats = [];
function paintChats() {
  $("chat-chats").innerHTML = chats.map((c) => `<div class="chat-row${c.id === conversation ? " active" : ""}" data-id="${esc(c.id)}">
    <button type="button" class="open"><span>${esc(c.title)}</span><span class="muted small">${esc(ago(c.updated_at))}</span></button>
    <button type="button" class="remove" aria-label="Delete this chat">${icon("trash")}</button></div>`).join("");
}
async function listChats() {
  try { chats = await api("/v1/conversations"); paintChats(); } catch (e) { toast(e.message); }
}
$("chat-chats").addEventListener("click", async (e) => {
  const row = e.target.closest(".chat-row");
  if (!row) return;
  if (!e.target.closest(".remove")) { if (row.dataset.id !== conversation) openChat(row.dataset.id); return; }
  if (!confirm("Delete this chat? Its record in the audit log stays.")) return;
  try {
    await api(`/v1/conversations/${encodeURIComponent(row.dataset.id)}`, { method: "DELETE" });
    if (row.dataset.id === conversation) useChat(newId());
    await listChats();
  } catch (err) { toast(err.message); }
});
$("chat-new").addEventListener("click", () => { useChat(newId()); paintChats(); $("chat-input").focus(); });

export async function load() {
  if (onScreen !== conversation) await openChat(conversation);
  listChats();
  try {
    const profiles = await api("/v1/models");
    const main = profiles.find((p) => p.role === "main" && p.is_default) || profiles.find((p) => p.role === "main");
    $("model-note").innerHTML = main ? `Planning with <b>${esc(main.model)}</b>` :
      `No model yet. <a href="#models">Add one</a> to start.`;
  } catch (e) { $("model-note").textContent = ""; }
}

$("chat-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const text = $("chat-input").value.trim();
  if (!text || locked) return;
  lock(true);                                      // no second send while this one is on its way
  try {
    const run = await api("/v1/chat", { method: "POST", body: { session_id: conversation, message: text } });
    $("chat-input").value = "";
    grow();
    bubble(text);
    started();
    showRun(run.run_id, run);
    listChats();
  } catch (err) { toast(err.message); lock(); }    // refused: the text stays in the box
});
$("chat-input").addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); $("chat-form").requestSubmit(); }
});

function cardFor(runId) {
  let card = runCards.get(runId);
  if (!card) {
    card = document.createElement("article");
    card.className = "run";
    runCards.set(runId, card);
    $("thread").append(card);
    started();
  }
  return card;
}

function showRun(runId, initial) {
  const card = cardFor(runId);
  if (initial) paintRun(card, initial, []);
  poll(runId, card);
  card.scrollIntoView({ block: "end", behavior: "smooth" });
}

async function poll(runId, card) {
  if (card.polling) return;
  card.polling = true;
  try {
    let run = null;
    for (let i = 0; i < 200; i++) {          // the server sends each change and ends a stream every few minutes
      await stream(`/v1/runs/${runId}/events`, (d) => { run = d.run; paintRun(card, d.run, d.trace); });
      const waitingForConnect = run && run.status === "waiting" && run.pending && ["connect", "sign_in"].includes(run.pending.kind);
      if (run && FINAL.has(run.status) && !waitingForConnect) break;     // a sign-in resumes on its own: keep watching
      await new Promise((r) => setTimeout(r, 500));
    }
  } catch (e) { toast(e.message); } finally { card.polling = false; }
}

function paintRun(card, run, trace) {
  const steps = (run.plan || []).map((n) => {
    const state = n.state || "pending";
    const app = (n.tool || "").split("__")[0];
    const what = n.type === "approval" ? "Ask you to approve" : n.type === "judgment" ? "Think it through"
      : `${esc(toolLabel(n.tool))}<span class="step-app">${esc(appName(app))}</span>`;
    const lead = n.type === "tool" ? appTile(app, "sm") : `<span class="tile sm builtin">${icon(n.type === "approval" ? "shield" : "spark")}</span>`;
    const mark = state === "done" ? icon("check") : state === "failed" || state === "skipped" ? icon("x") : "";
    return `<li class="${esc(state)}">${lead}<span>${n.type === "tool" ? what : esc(what)}</span><span class="state" title="${esc(state)}">${mark}</span></li>`;
  }).join("");
  const discovery = run.discovery && run.discovery.added && run.discovery.added.length
    ? `<p class="muted small">Looked beyond the usual tools and found: ${esc(run.discovery.added.join(", "))}</p>` : "";
  const missing = (run.missing || []).map((m) =>
    `<li>${esc(m.need)}${m.closest && m.closest.length ? ` · closest: ${esc(m.closest.join("; "))}` : ""}${m.blocked && m.blocked.length ? ` · turned off by your rules: ${esc(m.blocked.join(", "))}` : ""}</li>`).join("");
  const events = (trace || []).slice(-40).map((e) => `<li>${esc(e.event)} ${esc(e.tool || e.node || "")}</li>`).join("");
  const timing = timingLine(run.timings);
  card.innerHTML = `
    <div class="run-head"><b>${esc(run.goal || run.request || "")}</b>
      <span class="pill ${STATUS[run.status] || "info"}">${esc(run.status === "done" && (run.notes || []).some((n) => n.startsWith("Nothing found"))
        ? "Done: nothing found" : LABEL[run.status] || run.status.replaceAll("_", " "))}</span></div>
    ${steps ? `<ul class="steps">${steps}</ul>` : ""}
    ${discovery}
    <div class="pending-slot"></div>
    ${run.reply ? `<p class="reply">${esc(run.reply)}</p>` : ""}
    ${missing ? `<ul class="small">${missing}</ul>` : ""}
    ${run.undo_report ? `<p class="muted small">Undo: ${esc(run.undo_report.join("; "))}</p>` : ""}
    <div class="row actions"></div>
    ${(run.plan || []).length ? `<details class="flow-wrap"><summary>Flow</summary><div class="flow-box"></div></details>` : ""}
    ${events ? `<details class="trace"><summary>What happened (${trace.length} events)</summary><ol>${events}</ol></details>` : ""}
    ${timing}`;
  // the flow stays open across live updates (each repaints the card), and follows the run while it's open
  const flow = card.querySelector(".flow-wrap");
  if (flow) {
    card.flowState = card.flowState || {};
    flow.open = Boolean(card.flowState.open);
    flow.addEventListener("toggle", () => {
      card.flowState.open = flow.open;
      if (flow.open) showFlow(flow.querySelector(".flow-box"), run.run_id, card.flowState);
    });
    if (flow.open) showFlow(flow.querySelector(".flow-box"), run.run_id, card.flowState);
  }
  card.status = run.status;
  lock();
  const slot = card.querySelector(".pending-slot"), actions = card.querySelector(".actions");
  if (run.status === "waiting" && run.pending) slot.append(pendingBox(run));
  if (["done", "partial", "failed", "expired"].includes(run.status) && run.can_undo && !run.undo_report) {
    actions.append(button("Undo what it changed", "ghost small", async () => {
      await api(`/v1/runs/${run.run_id}/undo?wait=true`, { method: "POST" }); poll(run.run_id, card);
    }));
  }
}

// Where the time went: tool search, planning, each model call (tokens and speed when the model says) and tools.
function timingLine(t) {
  if (!t || t.planning_ms === undefined) return "";
  const s = (ms) => (ms >= 1000 ? `${(ms / 1000).toFixed(1)} s` : `${Math.round(ms)} ms`);
  const llm = t.llm || [], tools = t.tools || [];
  const modelMs = llm.reduce((a, c) => a + (c.ms || 0), 0), toolMs = tools.reduce((a, c) => a + (c.ms || 0), 0);
  const calls = llm.map((c) => {
    const speed = c.out && c.write_s ? ` · ${c.out} tokens at ${Math.round(c.out / c.write_s)}/s` : c.out ? ` · ${c.out} tokens out` : "";
    const load = c.load_s >= 0.5 ? ` · loading the model ${c.load_s.toFixed(1)} s` : "";
    return `<li>${esc(c.purpose)} (${esc(c.model || "")}): ${s(c.ms)}${speed}${load}</li>`;
  }).join("");
  const summary = `Found tools in ${s(t.search_ms || 0)} · planned in ${s(t.planning_ms)} · ` +
    `${llm.length} model call${llm.length === 1 ? "" : "s"} ${s(modelMs)}` + (tools.length ? ` · ${tools.length} tool call${tools.length === 1 ? "" : "s"} ${s(toolMs)}` : "");
  return `<details class="trace"><summary>${esc(summary)}</summary><ol>${calls}${tools.map((c) => `<li>${esc(c.tool)}: ${s(c.ms)}</li>`).join("")}</ol></details>`;
}

// The server chooses where its sign-in page is, so the person sees that site before going there (as in Servers).
async function signInToServer(s) {
  let r;
  try {
    r = await api(`/v1/tools/servers/${s.id}/sign-in`, { method: "POST" });
  } catch (err) {
    toast(/register themselves/.test(err.message) ? `${err.message}. Do that in Tools → Servers.` : err.message);
    return;
  }
  const other = r.same_site ? "" : `\n\nThis is a different site from the server (${r.server_at}). Only continue if you expected that.`;
  if (!confirm(`You'll sign in to ${s.app} at ${r.signs_in_at}.${other}\n\nCheck the address bar there before you type a password.`)) return;
  window.open(r.sign_in_url, "_blank", "noopener");
}

function pendingBox(run) {
  const p = run.pending, box = document.createElement("div");
  box.className = `pending ${p.kind}`;
  const resume = (path, body) => async () => {
    await api(`/v1/runs/${run.run_id}/${path}`, { method: "POST", body });
    poll(run.run_id, runCards.get(run.run_id));
  };
  const row = document.createElement("div");
  row.className = "row";
  if (p.kind === "approval" && p.step) {          // calls about to run: each shown exactly, each its own yes or no
    const calls = p.calls && p.calls.length ? p.calls : [{ key: "step", tool: p.tool, args: p.args }];
    box.innerHTML = `<b>${esc(p.message)}</b><span class="muted small">Check where each goes and what it sends. Text in files, emails and web pages can carry instructions you didn't write.</span>`;
    const list = document.createElement("div");
    list.className = "checks";
    for (const c of calls) {
      const text = JSON.stringify(c.args, null, 1);
      list.insertAdjacentHTML("beforeend", `<label><input type="checkbox" checked data-key="${esc(c.key)}"${calls.length === 1 ? " hidden" : ""}>
        <span><b>${esc(toolLabel(c.tool))}</b> <span class="muted small">${esc(appName(c.tool.split("__")[0]))}${c.why ? ` · ${esc(c.why)}` : ""}</span></span></label>
        <pre class="mono">${esc(text.slice(0, 2000))}${text.length > 2000 ? "\n… (shortened)" : ""}</pre>`);
    }
    box.append(list);
    const unticked = () => [...list.querySelectorAll("input[data-key]")].filter((x) => !x.checked).map((x) => x.dataset.key);
    row.append(button(calls.length > 1 ? "Allow ticked" : "Allow once", "", async () => resume("approve", { reject_branches: unticked() })()),
      button("Allow for this chat", "ghost", async () => resume("approve", { reject_branches: unticked(), grant: "session" })()),
      button(calls.length > 1 ? "Skip all" : "Skip this", "ghost", resume("approve", { reject_branches: ["step"] })),
      button("Cancel and undo", "danger", resume("approve", { cancel: true })));
  } else if (p.kind === "approval") {
    box.innerHTML = `<b>${esc(p.message || "Approve the next steps?")}</b>`;
    const checks = document.createElement("div");
    checks.className = "checks";
    const branches = (p.items || []).filter((i) => i.branch);
    branches.forEach((item, idx) => {
      const what = item.ctx && item.ctx.root ? (item.ctx.root.title || item.ctx.root.name || item.branch) : item.branch;
      checks.insertAdjacentHTML("beforeend", `<label><input type="checkbox" id="ap-${run.run_id}-${idx}" checked data-branch="${esc(item.branch)}"> ${esc(what)}${item.note ? ` · ${esc(item.note)}` : ""}</label>`);
    });
    if (!branches.length && (p.items || []).length) checks.innerHTML = `<pre class="mono">${esc(JSON.stringify(p.items, null, 1).slice(0, 800))}</pre>`;
    box.append(checks);
    for (const c of p.calls || []) {               // the real calls this covers, not just what the plan chose to show
      const text = JSON.stringify(c.args, null, 1);
      box.insertAdjacentHTML("beforeend", `<div class="small"><b>${esc(toolLabel(c.tool))}</b> <span class="muted">${esc(appName(c.tool.split("__")[0]))}</span></div>
        <pre class="mono">${esc(text.slice(0, 2000))}${text.length > 2000 ? "\n… (shortened)" : ""}</pre>`);
    }
    row.append(button("Approve", "", async () => {
      const reject = [...checks.querySelectorAll("input[data-branch]")].filter((c) => !c.checked).map((c) => c.dataset.branch);
      await resume("approve", { reject_branches: reject })();
    }), button("Cancel and undo", "danger", resume("approve", { cancel: true })));
    if (branches.length) row.insertAdjacentHTML("afterbegin", `<span class="muted small">Untick anything you don't want.</span>`);
  } else if (p.kind === "question" && p.elicitation) {
    // a tool's own question: its words are the tool's, shown as such; the answer goes back to that tool only
    const q = p.elicitation;
    box.innerHTML = `<b>${esc(p.question)}</b><span class="muted small">This question comes from ${esc(q.server)}, not from Atlas. Never type a password here.</span>`;
    if (q.mode === "url") {
      const a = document.createElement("a");
      a.href = q.url; a.target = "_blank"; a.rel = "noopener noreferrer"; a.className = "button-link";
      a.textContent = `Open ${q.host}`;
      row.append(a, button("I've done it", "", resume("answer", { text: "done" })),
        button("No thanks", "ghost", resume("answer", { text: "no", decline: true })), button("Stop", "ghost", resume("stop", {})));
    } else {
      const form = document.createElement("div");
      form.className = "form-grid";
      (q.fields || []).forEach((f, i) => {
        const id = `el-${run.run_id}-${i}`;
        const label = `${esc(f.title)}${f.required ? "" : " (optional)"}${f.description ? ` <span class="muted small">${esc(f.description)}</span>` : ""}`;
        const control = f.options.length ? `<select id="${id}" data-field="${esc(f.name)}">${f.options.map((o) => `<option${o === f.default ? " selected" : ""}>${esc(o)}</option>`).join("")}</select>`
          : f.type === "boolean" ? `<select id="${id}" data-field="${esc(f.name)}"><option value="yes">Yes</option><option value="no">No</option></select>`
          : `<input id="${id}" data-field="${esc(f.name)}" ${f.type === "number" || f.type === "integer" ? 'inputmode="decimal"' : ""} value="${esc(f.default ?? "")}" autocomplete="off">`;
        form.insertAdjacentHTML("beforeend", `<label for="${id}">${label}${control}</label>`);
      });
      box.append(form);
      const fields = () => Object.fromEntries([...form.querySelectorAll("[data-field]")].filter((x) => x.value.trim()).map((x) => [x.dataset.field, x.value.trim()]));
      row.append(button("Send", "", async () => {
        const given = fields();
        await resume("answer", { text: Object.values(given).join(", ") || "answered", fields: given })();
      }), button("No thanks", "ghost", resume("answer", { text: "no", decline: true })), button("Stop", "ghost", resume("stop", {})));
    }
  } else if (p.kind === "question") {
    box.innerHTML = `<b>${esc(p.question || "Atlas has a question")}</b>`;
    for (const option of p.options || []) row.append(button(option, "ghost", resume("answer", { text: option })));
    const input = document.createElement("input");
    input.placeholder = (p.options || []).length ? "Or type an answer" : "Your answer";
    row.append(input, button("Answer", "", async () => { if (input.value.trim()) await resume("answer", { text: input.value.trim() })(); }),
      button("Stop", "ghost", resume("stop", {})));
  } else if (p.kind === "connect") {
    box.innerHTML = `<b>${esc(p.message || "Connect an app to continue")}</b><span class="muted small">Opens in a new tab. When you finish, this request continues by itself.</span>`;
    for (const app of p.apps || [p.app]) {
      const how = (p.how || {})[app] || "token";
      const a = document.createElement("a");
      a.href = (p.connect_urls || {})[app] || p.connect_url;
      a.target = "_blank";
      a.rel = "noopener";
      const name = (p.names || {})[app] || app;          // an MCP server's sign-in is named by its id; show its name
      a.textContent = how === "oauth" ? `Sign in to ${name}` : how === "api_key" ? `Add your ${name} key` : `Connect ${name}`;
      a.className = "button-link";
      row.append(a);
    }
    row.append(button("I've connected it", "ghost small", resume("answer", { text: "connected" })),
      button("Stop", "ghost small", resume("stop", {})));
  } else if (p.kind === "sign_in") {
    // an MCP server that shows nothing until you sign in (Notion's): sign in, and the request is planned then
    box.innerHTML = `<b>${esc(p.message)}</b><span class="muted small">Opens in a new tab. When you finish, Atlas reads its tools and carries on by itself.</span>`;
    const done = new Set(p.signed_in || []);
    for (const s of p.servers || []) {
      if (done.has(`mcp-${s.id}`)) row.insertAdjacentHTML("beforeend", `<span class="pill good">Signed in to ${esc(s.app)} ✓</span>`);
      else row.append(button(`Sign in to ${s.app}`, "", () => signInToServer(s)));
    }
    if ((p.servers || []).some((s) => !done.has(`mcp-${s.id}`))) row.append(button("I've signed in", "ghost small", resume("answer", { text: "signed in" })));
    row.append(button("Stop", "ghost small", resume("stop", {})));
  }
  box.append(row);
  if (p.expires_at) {
    const left = p.expires_at - Date.now() / 1000;
    box.insertAdjacentHTML("beforeend", `<span class="muted small">Stops waiting in ${left > 86400 ? `${Math.round(left / 86400)} days` : `${Math.max(1, Math.round(left / 3600))} hours`}.</span>`);
  }
  return box;
}
