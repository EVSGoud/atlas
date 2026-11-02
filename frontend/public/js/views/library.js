// Library: the folders Atlas indexes on this computer, the background indexing job, and its preferences.
import { $, api, button, esc, stream, toast, when } from "../core.js";
import { icon } from "../icons.js";
import { LARGE, browse, checkedKinds, describeEstimate, kindBoxes } from "../folders.js";

const ACTIVE = new Set(["loading", "planning", "indexing", "waiting_for_power"]);
const STATE = { idle: ["Up to date", "good"], loading: ["Loading models…", "info"], planning: ["Looking for changes…", "info"],
                indexing: ["Indexing", "info"], paused: ["Paused", "warn"], waiting_for_power: ["Waiting for power", "warn"],
                error: ["Problem", "bad"] };
let watching = null, last = null;

export async function load() {
  $("lib-kinds").innerHTML = kindBoxes("lib-kind");
  await refresh();
  watch();
}

export function leave() { if (watching) watching.abort(); watching = null; }

// Live: the server sends the overview whenever the job moves; reconnect when a stream ends.
async function watch() {
  leave();
  const ctl = watching = new AbortController();
  while (!ctl.signal.aborted) {
    try {
      await stream("/v1/library/events", paint, { signal: ctl.signal });
    } catch (e) { if (e.status === 401) return; }
    await new Promise((r) => setTimeout(r, 1000));
  }
}

async function refresh() {
  try {
    paint(await api("/v1/library"));
  } catch (e) { $("lib-job").innerHTML = `<p class="error">${esc(e.message)}</p>`; }
}

function paint(overview) {
  last = overview;
  $("lib-unavailable").hidden = last.available;
  $("lib-unavailable").textContent = last.reason;
  paintJob(last);
  paintFolders(last);
  paintPrefs(last.preferences);
}

function paintJob(o) {
  const j = o.job, [label, tone] = STATE[j.state] || [j.state, "muted"];
  const pct = j.total ? Math.round((j.done / j.total) * 100) : (j.state === "idle" ? 100 : 0);
  const eta = j.eta_s ? (j.eta_s < 90 ? `${Math.round(j.eta_s)} s left` : `~${Math.round(j.eta_s / 60)} min left`) : "";
  const failed = j.failed ? ` · ${j.failed} couldn't be read` : "";
  const counts = ACTIVE.has(j.state) || j.state === "paused"
    ? `${j.done.toLocaleString()} of ${j.total.toLocaleString()} files indexed · ${j.unchanged.toLocaleString()} already up to date`
      + failed + (j.batches ? ` · batch ${j.batch} of ${j.batches}` : "")
    : j.finished_at ? `Last scan: ${(j.added + j.updated).toLocaleString()} indexed, ${j.unchanged.toLocaleString()} unchanged`
      + (j.removed ? `, ${j.removed} removed` : "") + failed
    : o.folders.length ? "Waiting for the first scan." : "Add a folder below to start.";
  const busy = ACTIVE.has(j.state) || j.state === "paused";
  const indexed = o.folders.reduce((n, f) => n + (f.indexed || 0), 0);
  $("lib-job").innerHTML = `<div class="view-head"><h3>Status</h3><span class="pill ${tone}">${esc(label)}</span></div>
    ${busy ? `<div class="bar" role="progressbar" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${pct}"><span></span></div>` : ""}
    ${o.folders.length ? `<div class="stats"><div class="stat"><b>${o.folders.length}</b><span>folder${o.folders.length === 1 ? "" : "s"}</span></div>
      <div class="stat"><b>${indexed.toLocaleString()}</b><span>files searchable</span></div>
      <div class="stat"><b>${j.failed || 0}</b><span>couldn't be read</span></div>
      <div class="stat"><b>${o.device ? esc(o.device.toUpperCase()) : "—"}</b><span>runs on</span></div></div>` : ""}
    <p class="small">${esc(counts)}${eta ? ` · ${esc(eta)}` : ""}</p>
    ${j.current ? `<p class="muted small mono ellipsis">Now: ${esc(j.current)}</p>` : ""}
    ${j.error ? `<p class="error small">${esc(j.error)}</p>` : ""}
    <p class="muted small">Last full scan: ${esc(when(o.last_scan_at))}</p>
    <div class="row" id="lib-controls"></div>`;
  const fill = $("lib-job").querySelector(".bar span");
  if (fill) fill.style.width = `${pct}%`;                  // CSSOM, not a style attribute: the CSP allows it
  const c = $("lib-controls");
  if (!o.available) return;
  const act = (a, msg) => button(msg, a === "cancel" ? "danger small" : a === "scan" ? "small" : "ghost small", async () => {
    await api(`/v1/library/${a}`, { method: "POST" }); refresh();
  });
  if (j.state === "paused") c.append(act("resume", "Resume"), act("cancel", "Stop this scan"));
  else if (ACTIVE.has(j.state)) c.append(act("pause", "Pause"), act("cancel", "Stop this scan"));
  else if (o.folders.length) c.append(act("scan", "Scan for changes now"));
}

function paintFolders(o) {
  const list = $("lib-folders");
  list.innerHTML = o.folders.length ? "" : `<p class="muted small">No folders yet. Add one below.</p>`;
  if (!o.folders.length) $("lib-add-wrap").open = true;
  for (const f of o.folders) {
    const item = document.createElement("div");
    item.className = "item folder";
    const rules = [f.kinds.length === 4 ? "all kinds" : f.kinds.join(", "), f.exclude.length ? `skips ${f.exclude.join(", ")}` : "",
                   f.max_files ? `newest ${f.max_files.toLocaleString()} files` : "", f.max_file_mb ? `files up to ${f.max_file_mb} MB` : ""].filter(Boolean);
    item.innerHTML = `<div class="lead"><span class="tile md builtin">${icon("folder")}</span><div class="meta"><b>${esc(f.path)}</b>
      <span class="muted small">${esc(rules.join(" · "))}${f.indexed != null ? ` · ${f.indexed.toLocaleString()} indexed` : ""}</span></div></div>`;
    const actions = document.createElement("div");
    actions.className = "row";
    actions.append(button("Edit", "ghost small", async () => editFolder(item, f)),
      button("Remove", "danger small", async () => {
        if (!confirm(`Stop indexing ${f.path}? Its files are removed from search (the files themselves aren't touched).`)) return;
        await api(`/v1/library/folders/${f.id}`, { method: "DELETE" }); refresh();
      }));
    item.append(actions);
    list.append(item);
  }
}

function editFolder(item, f) {
  if (item.querySelector("form")) return;
  const form = document.createElement("form");
  form.className = "form-grid edit";
  form.innerHTML = `<fieldset class="kinds"><legend class="small muted">Kinds of file</legend>${kindBoxes(`edit-${f.id}`, f.kinds)}</fieldset>
    <label>Skip (comma-separated patterns)<input name="exclude" value="${esc(f.exclude.join(", "))}"></label>
    <label>At most this many files<input name="max" type="number" min="1" value="${f.max_files ?? ""}"></label>
    <div class="row"><button type="submit" class="small">Save and rescan</button><button type="button" class="ghost small" data-cancel>Cancel</button></div>`;
  form.querySelector("[data-cancel]").addEventListener("click", () => form.remove());
  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      await api(`/v1/library/folders/${f.id}`, { method: "PATCH", body: { kinds: checkedKinds(form, `edit-${f.id}`),
        exclude: splitList(form.exclude.value), max_files: form.max.value ? Number(form.max.value) : null } });
      toast("Saved; rescanning that folder"); refresh();
    } catch (err) { toast(err.message); }
  });
  item.append(form);
}

function paintPrefs(p) {
  const form = $("lib-prefs");
  if (form.dataset.dirty) return;                      // don't overwrite what the person is editing
  form.mode.value = p.mode; form.only_on_power.checked = p.only_on_power; form.watch.checked = p.watch;
  form.captions.checked = p.captions; form.batch_size.value = p.batch_size; form.rescan_hours.value = p.rescan_hours;
}

const splitList = (s) => s.split(",").map((x) => x.trim()).filter(Boolean);

function addBody() {
  return { path: $("lib-path").value.trim(), kinds: checkedKinds($("lib-add"), "lib-kind"),
           exclude: splitList($("lib-exclude").value), max_files: $("lib-max").value ? Number($("lib-max").value) : null };
}

$("lib-browse").addEventListener("click", () => browse($("lib-picker"), $("lib-path").value.trim(), (p) => { $("lib-path").value = p; estimateNow(); }));

async function estimateNow() {
  const b = addBody();
  if (!b.path) return null;
  $("lib-estimate").textContent = "Counting files…";
  try {
    const e = await api("/v1/library/estimate", { method: "POST", body: b });
    $("lib-estimate").textContent = describeEstimate(e);
    return e;
  } catch (err) { $("lib-estimate").textContent = err.message; return null; }
}
$("lib-estimate-btn").addEventListener("click", estimateNow);

$("lib-add").addEventListener("submit", async (e) => {
  e.preventDefault();
  const est = await estimateNow();
  if (!est) return;
  if (est.files > LARGE && !confirm(`${describeEstimate(est)}\n\nStart indexing it now? You can pause any time.`)) return;
  try {
    await api("/v1/library/folders", { method: "POST", body: addBody() });
    $("lib-path").value = ""; $("lib-exclude").value = ""; $("lib-max").value = ""; $("lib-estimate").textContent = "";
    toast("Folder added; indexing in the background");
    refresh();
  } catch (err) { toast(err.message); }
});

$("lib-prefs").addEventListener("input", () => { $("lib-prefs").dataset.dirty = "1"; });
$("lib-prefs").addEventListener("submit", async (e) => {
  e.preventDefault();
  const f = e.target;
  try {
    await api("/v1/library/preferences", { method: "PUT", body: { mode: f.mode.value, only_on_power: f.only_on_power.checked,
      watch: f.watch.checked, captions: f.captions.checked, batch_size: Number(f.batch_size.value), rescan_hours: Number(f.rescan_hours.value) } });
    delete f.dataset.dirty;
    toast("Saved");
    refresh();
  } catch (err) { toast(err.message); }
});

$("lib-failures-wrap").addEventListener("toggle", async (e) => {
  if (!e.target.open) return;
  try {
    const rows = await api("/v1/library/failures");
    $("lib-failures").innerHTML = rows.length ? `<ul class="small">${rows.map((r) => `<li><span class="mono">${esc(r.path)}</span>: ${esc(r.error)}</li>`).join("")}</ul>`
      : `<p class="muted small">None.</p>`;
  } catch (err) { $("lib-failures").textContent = err.message; }
});

