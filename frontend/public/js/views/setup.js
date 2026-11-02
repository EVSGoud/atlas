// First-run setup: 1. a model (one already on this computer, or an API key)  2. folders for the library
// 3. done. Each step can be skipped; the wizard stays reachable at #setup.
import { $, api, button, esc, toast } from "../core.js";
import { LARGE, browse, checkedKinds, describeEstimate, kindBoxes } from "../folders.js";

const STARTER = "qwen2.5:7b";                 // a capable open model that fits 8 GB of GPU memory
let status = null, chosen = new Map();         // path -> estimate

export async function load() {
  status = await api("/v1/setup");
  chosen = new Map();
  step(1);
  paintModel();
}

function step(n) {
  for (const i of [1, 2, 3]) $(`wiz-${i}`).hidden = i !== n;
  document.querySelectorAll(".wiz-steps li").forEach((li, i) => li.classList.toggle("active", i + 1 === n));
  if (n === 2) paintLibrary();
  if (n === 3) paintDone();
}

// ---------------------------------------------------------------- 1. a model
function paintModel() {
  const box = $("wiz-model");
  if (status.model.ready) {
    box.innerHTML = `<p class="note">${status.model.own ? "You have a model set up." : "This server provides a default model."} You can add more on the Models screen.</p>`;
    return;
  }
  box.innerHTML = `<p>Atlas needs a language model to plan. One running on this computer keeps everything private and costs nothing.</p>
    <div class="row" id="wiz-model-actions"></div><div id="wiz-found" class="list"></div>`;
  $("wiz-model-actions").append(button("Look for a model on this computer", "", discover),
    button("Use an API key instead", "ghost", async () => { location.hash = "models"; }));
}

async function discover() {
  const out = $("wiz-found");
  out.innerHTML = `<p class="muted small">Looking for Ollama, LM Studio, llama.cpp, vLLM and Jan…</p>`;
  const found = await api("/v1/models/discover", { method: "POST" });
  if (!found.length) {
    out.innerHTML = `<p class="small">No model server is running. Install <a href="https://ollama.com/download" target="_blank" rel="noopener">Ollama</a>
      (free), start it, and look again. Or use a hosted model with an API key.</p>`;
    return;
  }
  out.innerHTML = "";
  for (const f of found) {
    const item = document.createElement("div");
    item.className = "item";
    if (f.models.length) {
      item.innerHTML = `<div class="meta"><b>${esc(f.name)}</b><label>Model<select>${f.models.map((m) => `<option>${esc(m)}</option>`).join("")}</select></label></div>`;
      item.append(button(`Use ${f.name}`, "", async () => useLocal(f, item.querySelector("select").value)));
    } else {
      item.innerHTML = `<div class="meta"><b>${esc(f.name)}</b><span class="muted small">Running, but no models downloaded yet.</span></div>`;
      if (f.preset === "ollama") {
        item.append(button(`Download ${STARTER} (4.7 GB)`, "", async () => {
          toast(`Downloading ${STARTER}. This takes a while; keep this page open.`);
          await api("/v1/models/ollama/pull", { method: "POST", body: { model: STARTER, base_url: f.base_url } });
          await useLocal(f, STARTER);
        }));
      }
    }
    out.append(item);
  }
}

async function useLocal(f, model) {
  const r = await api("/v1/models/quick", { method: "POST", body: { preset: f.preset, api_key: "", params: {}, main_model: model } });
  status.model = { ready: true, own: true, platform_default: false };
  toast(r.test.ok ? `${model} works (${r.test.structured_mode} mode)` : `Added ${model}, but its test failed: ${r.test.error}`);
  paintModel();
}

// ---------------------------------------------------------------- 2. library folders
async function paintLibrary() {
  const box = $("wiz-library");
  if (!status.library.enabled || !status.library.available) {
    box.innerHTML = `<p class="note">${esc(status.library.reason || "The file library isn't enabled on this server.")}</p>`;
    $("wiz-lib-actions").hidden = true;
    return;
  }
  $("wiz-lib-actions").hidden = false;
  const suggestions = await api("/v1/library/suggestions");
  box.innerHTML = `<p>Atlas can find files by what's in them: “the receipt from the cafe”, “my lease”. Pick folders to index.
      Indexing runs in the background on this computer; nothing is uploaded.</p>
    <div id="wiz-suggest" class="list">${suggestions.map((s) => `<label class="item check-item"><span><input type="checkbox" value="${esc(s.path)}" ${s.added ? "checked disabled" : ""}>
      <b>${esc(s.name)}</b> <span class="mono small muted">${esc(s.path)}</span></span><span class="small muted" data-est="${esc(s.path)}">${s.added ? "already added" : ""}</span></label>`).join("")}</div>
    <div class="row"><input id="wiz-path" placeholder="Another folder"><button type="button" class="ghost" id="wiz-browse">Browse…</button><button type="button" class="ghost" id="wiz-add-path">Add</button></div>
    <div id="wiz-picker" class="picker" hidden></div>
    <fieldset class="kinds"><legend class="small muted">Kinds of file</legend>${kindBoxes("wiz-kind")}</fieldset>
    <div class="row small"><label class="check"><input type="radio" name="wiz-speed" value="gentle" checked> Gentle: keeps the computer responsive</label>
      <label class="check"><input type="radio" name="wiz-speed" value="fast"> Fast: uses the GPU fully</label>
      <label class="check"><input type="checkbox" id="wiz-power"> Only while plugged in</label></div>
    <p id="wiz-total" class="small"></p>`;
  $("wiz-suggest").addEventListener("change", (e) => { if (e.target.type === "checkbox") toggle(e.target.value, e.target.checked); });
  $("wiz-browse").addEventListener("click", () => browse($("wiz-picker"), $("wiz-path").value.trim(), (p) => { $("wiz-path").value = p; }));
  $("wiz-add-path").addEventListener("click", () => { const p = $("wiz-path").value.trim(); if (p) { toggle(p, true); $("wiz-path").value = ""; } });
}

async function toggle(path, on) {
  if (!on) { chosen.delete(path); total(); return; }
  const cell = document.querySelector(`[data-est="${CSS.escape(path)}"]`);
  if (cell) cell.textContent = "counting…";
  try {
    const e = await api("/v1/library/estimate", { method: "POST", body: { path, kinds: checkedKinds($("wiz-library"), "wiz-kind") } });
    chosen.set(path, e);
    if (cell) cell.textContent = `${e.complete ? "" : "≥ "}${e.files.toLocaleString()} files`;
    else $("wiz-suggest").insertAdjacentHTML("beforeend", `<div class="item"><span class="mono small">${esc(e.path)}</span><span class="small muted">${e.files.toLocaleString()} files</span></div>`);
  } catch (err) { toast(err.message); if (cell) cell.textContent = ""; }
  total();
}

function total() {
  const all = [...chosen.values()];
  if (!all.length) { $("wiz-total").textContent = ""; return; }
  const sum = { files: 0, mb: 0, minutes: 0, complete: true, by_kind: {}, download_mb: 0 };
  for (const e of all) {
    sum.files += e.files; sum.mb += e.mb; sum.minutes += e.minutes; sum.complete &&= e.complete;
    sum.download_mb = Math.max(sum.download_mb, e.download_mb || 0);       // the same models serve every folder
    for (const [k, v] of Object.entries(e.by_kind)) { sum.by_kind[k] ??= { files: 0 }; sum.by_kind[k].files += v.files; }
  }
  $("wiz-total").textContent = describeEstimate(sum);
}

async function addFolders(scanNow) {
  const kinds = checkedKinds($("wiz-library"), "wiz-kind");
  const files = [...chosen.values()].reduce((n, e) => n + e.files, 0);
  if (scanNow && files > LARGE && !confirm(`${$("wiz-total").textContent}\n\nStart now? You can pause it on the Library screen.`)) return;
  await api("/v1/library/preferences", { method: "PUT", body: {
    mode: document.querySelector('input[name="wiz-speed"]:checked').value, only_on_power: $("wiz-power").checked } });
  for (const path of chosen.keys()) await api("/v1/library/folders", { method: "POST", body: { path, kinds, scan: scanNow } });
  status.library.folders += chosen.size;
  step(3);
}

// ---------------------------------------------------------------- 3. done
function paintDone() {
  $("wiz-summary").innerHTML = `<li>${status.model.ready ? "✓ A model is ready." : "No model yet: add one on the Models screen before chatting."}</li>
    <li>${status.library.folders ? `✓ ${status.library.folders} folder(s) in the library. Indexing runs in the background; follow it on the Library screen.` : "No library folders. You can add them any time on the Library screen."}</li>`;
}

$("wiz-next-1").addEventListener("click", () => step(2));
$("wiz-start").addEventListener("click", async () => { try { await addFolders(true); } catch (e) { toast(e.message); } });
$("wiz-later").addEventListener("click", async () => { try { await addFolders(false); } catch (e) { toast(e.message); } });
$("wiz-skip-2").addEventListener("click", () => step(3));
$("wiz-finish").addEventListener("click", async () => {
  await api("/v1/setup/complete", { method: "POST" });
  location.hash = "chat";
});

export async function fetchStatus() {
  try { return await api("/v1/setup"); } catch (e) { return null; }
}
