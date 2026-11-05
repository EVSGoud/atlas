// Chat: your chats, sending a request, then following its run (plan, steps, approvals, questions, app sign-ins, undo).
import { $, api, button, esc, store, stream, toast } from "../core.js";
import { icon } from "../icons.js";
import { ago, appName, appTile, toolLabel } from "../ui.js";

const FINAL = new Set(["done", "failed", "cancelled", "out_of_scope", "refused", "waiting", "expired"]);
export const STATUS = { done: "good", waiting: "warn", failed: "bad", cancelled: "muted", out_of_scope: "info", refused: "bad", expired: "muted" };
export const LABEL = { done: "Done", waiting: "Needs you", failed: "Failed", cancelled: "Cancelled", out_of_scope: "Can't do that", expired: "Expired",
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

function useChat(id) {
  conversation = id;
  onScreen = id;
  store.set("atlas.session", id);
  runCards.clear();
  $("thread").innerHTML = "";
  started();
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
  if (!text) return;
  $("chat-input").value = "";
  grow();
  bubble(text);
  started();
  try {
    const run = await api("/v1/chat", { method: "POST", body: { session_id: conversation, message: text } });
    showRun(run.run_id, run);
    listChats();
  } catch (err) { toast(err.message); }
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
      const waitingForConnect = run && run.status === "waiting" && run.pending && run.pending.kind === "connect";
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
  card.innerHTML = `
    <div class="run-head"><b>${esc(run.goal || run.request || "")}</b>
      <span class="pill ${STATUS[run.status] || "info"}">${esc(LABEL[run.status] || run.status.replaceAll("_", " "))}</span></div>
    ${steps ? `<ul class="steps">${steps}</ul>` : ""}
    ${discovery}
    <div class="pending-slot"></div>
    ${run.reply ? `<p class="reply">${esc(run.reply)}</p>` : ""}
    ${missing ? `<ul class="small">${missing}</ul>` : ""}
    ${run.undo_report ? `<p class="muted small">Undo: ${esc(run.undo_report.join("; "))}</p>` : ""}
    <div class="row actions"></div>
    ${events ? `<details class="trace"><summary>What happened (${trace.length} events)</summary><ol>${events}</ol></details>` : ""}`;
  const slot = card.querySelector(".pending-slot"), actions = card.querySelector(".actions");
  if (run.status === "waiting" && run.pending) slot.append(pendingBox(run));
  if (["done", "failed", "expired"].includes(run.status) && run.can_undo && !run.undo_report) {
    actions.append(button("Undo what it changed", "ghost small", async () => {
      await api(`/v1/runs/${run.run_id}/undo?wait=true`, { method: "POST" }); poll(run.run_id, card);
    }));
  }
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
  if (p.kind === "approval" && p.step) {          // one call that would send data off this computer
    box.innerHTML = `<b>${esc(p.message)}</b><span class="muted small">Check where it goes and what it sends. Text in files, emails and web pages can carry instructions you didn't write.</span>
      <pre class="mono">${esc(JSON.stringify(p.args, null, 1).slice(0, 2000))}</pre>`;
    row.append(button("Allow once", "", resume("approve", {})),
      button("Allow for this chat", "ghost", resume("approve", { grant: "session" })),
      button("Skip this", "ghost", resume("approve", { reject_branches: [p.branch || "step"] })),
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
  } else if (p.kind === "question") {
    box.innerHTML = `<b>${esc(p.question || "Atlas has a question")}</b>`;
    const input = document.createElement("input");
    input.placeholder = "Your answer";
    row.append(input, button("Answer", "", async () => { if (input.value.trim()) await resume("answer", { text: input.value.trim() })(); }));
  } else if (p.kind === "connect") {
    box.innerHTML = `<b>${esc(p.message || "Connect an app to continue")}</b><span class="muted small">Opens in a new tab. When you finish, this request continues by itself.</span>`;
    for (const app of p.apps || [p.app]) {
      const how = (p.how || {})[app] || "token";
      const a = document.createElement("a");
      a.href = (p.connect_urls || {})[app] || p.connect_url;
      a.target = "_blank";
      a.rel = "noopener";
      a.textContent = how === "oauth" ? `Sign in to ${app}` : how === "api_key" ? `Add your ${app} key` : `Connect ${app}`;
      a.className = "button-link";
      row.append(a);
    }
    row.append(button("I've connected it", "ghost small", resume("answer", { text: "connected" })));
  }
  box.append(row);
  if (p.expires_at) {
    const left = p.expires_at - Date.now() / 1000;
    box.insertAdjacentHTML("beforeend", `<span class="muted small">Stops waiting in ${left > 86400 ? `${Math.round(left / 86400)} days` : `${Math.max(1, Math.round(left / 3600))} hours`}.</span>`);
  }
  return box;
}
