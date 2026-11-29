// A run as a graph: its steps left to right in the order they can run (steps in one column run together), arrows
// labelled with what passes along them, and, for the step you pick, exactly what it was given, what it gave back and
// what was decided about it. Drawn as SVG by hand: no library, no inline styles (the page's CSP forbids them).
import { api, esc } from "../core.js";
import { appName, toolLabel } from "../ui.js";

const W = 178, H = 62, GAP_X = 62, GAP_Y = 24, PAD = 14;
const STATE = { done: "Done", skipped: "Skipped", failed: "Failed", pending: "Not run yet", removed: "Replaced" };
const EVENT = {
  repair_decision: (e) => `Checkpoint decided: ${e.action}${e.reason ? ` — ${e.reason}` : ""}`,
  picked: (e) => `Picked candidate ${Number(e.index) + 1}`,
  replanned: (e) => `Plan ${e.how === "edits" ? "edited" : "changed"}: ${e.reason || ""}`, replan_rejected: (e) => `Couldn't change the plan: ${e.reason || ""}`,
  patched: () => "Added steps for this item", contingency: (e) => `Tried the fallback: ${e.note || e.on}`,
  retry: (e) => `Retried (attempt ${e.attempt})`, paused: (e) => e.kind === "approval" ? "Asked you to approve" : `Paused: ${e.kind}`,
  approval_decision: (e) => (e.cancel ? "You cancelled" : (e.reject || []).length ? "You declined some" : "You allowed it"),
  user_answer: (e) => `You answered: ${e.text}`, node_skipped: (e) => `Skipped${e.by ? ` by ${e.by}` : ""}`,
  unexpected: (e) => `Unexpected result: ${e.problem || e.outcome}`, call_failed: (e) => `Call failed: ${e.error || e.outcome}`,
  quarantined: () => "Result looked like instructions: set aside", recovered: () => "Picked up after a restart",
  judgment: () => "Reasoned over its inputs",
  looked_up: (e) => `Looked something up with ${e.tool}${e.ok ? "" : " (it didn't work)"}`,
  repair_unworkable: (e) => `That couldn't be done: ${e.why}`, stopped: () => "You stopped it",
  node_edited: (e) => `Rewritten while running${e.note ? `: ${e.note}` : ""}`,
  node_removed: () => "Taken out of the plan before it ran",
};

function title(n) {
  if (n.type === "judgment") return "Think it through";
  if (n.type === "approval") return "Ask you first";
  return toolLabel(n.tool || n.label);
}

function cut(text, max) { return text.length > max ? `${text.slice(0, max - 1)}…` : text; }

function badges(n) {
  const out = [];
  if (n.foreach) out.push(`×${n.items.length || "?"}`);
  if (n.events.some((e) => e.event === "paused" && e.kind === "approval")) out.push("asked");
  if (n.events.some((e) => e.event === "repair_decision")) out.push("fixed up");
  if (n.origin !== "plan") out.push(n.origin === "replan" ? "new plan" : "repair");
  return out.join(" · ");
}

export function drawGraph(data, selected) {
  const cols = Math.max(0, ...data.nodes.map((n) => n.column)) + 1;
  const rows = Math.max(0, ...data.nodes.map((n) => n.row)) + 1;
  const width = PAD * 2 + cols * W + (cols - 1) * GAP_X, height = PAD * 2 + rows * H + (rows - 1) * GAP_Y;
  const at = Object.fromEntries(data.nodes.map((n) => [n.id, { x: PAD + n.column * (W + GAP_X), y: PAD + n.row * (H + GAP_Y) }]));
  const edges = data.edges.filter((e) => at[e.from] && at[e.to]).map((e) => {
    const a = at[e.from], b = at[e.to];
    const x1 = a.x + W, y1 = a.y + H / 2, x2 = b.x, y2 = b.y + H / 2, mx = (x1 + x2) / 2;
    const label = e.label ? cut(e.label, 22) : "";
    const lw = label.length * 6.4 + 10;
    return `<path class="flow-edge" d="M${x1},${y1} C${mx},${y1} ${mx},${y2} ${x2 - 4},${y2}" marker-end="url(#flow-arrow)"></path>`
      + (label ? `<rect class="flow-label-bg" x="${mx - lw / 2}" y="${(y1 + y2) / 2 - 9}" width="${lw}" height="18" rx="4"></rect>
        <text class="flow-label" x="${mx}" y="${(y1 + y2) / 2 + 4}" text-anchor="middle">${esc(label)}</text>` : "");
  }).join("");
  const nodes = data.nodes.map((n) => {
    const p = at[n.id];
    const sub = [n.type === "tool" ? appName(n.app) : "", STATE[n.state] || n.state, n.seconds >= 0.1 ? `${n.seconds}s` : ""]
      .filter(Boolean).join(" · ");
    const marks = badges(n);
    return `<g class="flow-node state-${esc(n.state)}${n.id === selected ? " selected" : ""}" data-node="${esc(n.id)}" tabindex="0" role="button"
        aria-label="${esc(title(n))}: ${esc(STATE[n.state] || n.state)}">
      <rect class="flow-card" x="${p.x}" y="${p.y}" width="${W}" height="${H}" rx="9"></rect>
      <rect class="flow-bar" x="${p.x}" y="${p.y}" width="5" height="${H}" rx="2"></rect>
      <text class="flow-title" x="${p.x + 14}" y="${p.y + 21}">${esc(cut(title(n), 22))}</text>
      <text class="flow-sub" x="${p.x + 14}" y="${p.y + 38}">${esc(cut(sub, 27))}</text>
      ${marks ? `<text class="flow-badge" x="${p.x + 14}" y="${p.y + 53}">${esc(cut(marks, 29))}</text>` : ""}
    </g>`;
  }).join("");
  return `<svg class="flow-svg" viewBox="0 0 ${width} ${height}" width="${width}" height="${height}" role="img"
      aria-label="How this request ran, step by step">
    <defs><marker id="flow-arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">
      <path class="flow-arrowhead" d="M0,0 L10,5 L0,10 z"></path></marker></defs>${edges}${nodes}</svg>`;
}

export function drawStep(n) {
  if (!n) return `<p class="muted small">Pick a step to see what it was given and what it gave back.</p>`;
  const calls = n.calls.map((c, i) => `<div class="flow-call">
      <div class="row spread"><b class="small">${n.calls.length > 1 ? `Call ${i + 1}` : "Call"}${c.branch ? ` · ${esc(c.branch)}` : ""}</b>
        <span class="pill ${c.ok ? "good" : "bad"}">${c.ok ? "OK" : `Failed${c.status ? ` (${esc(c.status)})` : ""}`}</span></div>
      <div class="flow-io"><div><span class="muted small">Given</span><pre class="mono">${esc(c.args)}</pre></div>
        <div><span class="muted small">Gave back</span><pre class="mono">${esc(c.result)}</pre></div></div></div>`).join("");
  const items = n.items.length ? `<div><span class="muted small">Items</span><ul class="flow-items">${n.items.map((it) =>
    `<li><span class="pill ${it.status === "ok" ? "good" : it.status === "pending" ? "muted" : "warn"}">${esc(it.status)}</span>
      <span class="mono small">${esc(it.branch)}</span>${it.note ? ` <span class="muted small">${esc(it.note)}</span>` : ""}</li>`).join("")}</ul></div>` : "";
  const events = n.events.filter((e) => e.event !== "judgment").map((e) =>
    `<li>${esc((EVENT[e.event] || ((x) => x.event))(e))}</li>`).join("");
  const output = n.output ? `<div><span class="muted small">Worked out</span><pre class="mono">${esc(n.output)}</pre></div>` : "";
  return `<div class="flow-step">
    <div class="row spread"><b>${esc(title(n))}</b><span class="muted small mono">${esc(n.id)}</span></div>
    ${n.intent ? `<p class="muted small">${esc(n.intent)}</p>` : ""}
    ${n.foreach ? `<p class="small">Repeats for each item of <span class="mono">${esc(n.foreach)}</span></p>` : ""}
    ${calls || (n.type === "tool" ? `<p class="muted small">Not called.</p>` : "")}${output}${items}
    ${events ? `<div><span class="muted small">What happened</span><ol class="flow-events">${events}</ol></div>` : ""}
  </div>`;
}

// Fill `box` with the graph and the details of the picked step; picking another step redraws only the details.
export async function showFlow(box, runId, state) {
  let data;
  try { data = await api(`/v1/runs/${encodeURIComponent(runId)}/flow`); }
  catch (e) { box.innerHTML = `<p class="error small">${esc(e.message)}</p>`; return; }
  if (!data.nodes.length) { box.innerHTML = `<p class="muted small">No plan yet.</p>`; return; }
  const byId = Object.fromEntries(data.nodes.map((n) => [n.id, n]));
  if (!state.selected || !byId[state.selected]) {
    state.selected = (data.nodes.find((n) => n.state === "failed" || n.events.some((e) => e.event === "repair_decision"))
      || data.nodes[data.nodes.length - 1]).id;
  }
  const paint = () => {
    box.innerHTML = `<div class="flow-scroll">${drawGraph(data, state.selected)}</div><div class="flow-detail">${drawStep(byId[state.selected])}</div>`;
  };
  paint();
  const pick = (e) => {
    const g = e.target.closest("[data-node]");
    if (!g || (e.type === "keydown" && e.key !== "Enter" && e.key !== " ")) return;
    e.preventDefault();
    state.selected = g.dataset.node;
    paint();
  };
  box.onclick = pick;
  box.onkeydown = pick;
}
