// Models: your model profiles, adding one from a preset, and the Ollama models on this computer.
import { $, api, button, esc, store, toast } from "../core.js";
import { load as loadChat } from "./chat.js";

let presets = [];

// ---------------------------------------------------------------- speed and cost
let prefs = null;

function showPrefs(p) {
  prefs = p;
  const r = $("prefs-tools");
  [r.min, r.max] = p.limits.tool_budget;
  r.value = p.tool_budget;
  $("prefs-tools-out").textContent = `${p.tool_budget}${p.tool_budget === p.defaults.tool_budget ? " (default)" : ""}`;
  $("prefs-enrich").value = p.enrich;
  const sel = $("prefs-tokens");
  if (![...sel.options].some((o) => Number(o.value) === p.max_tokens)) {   // a value set elsewhere: still shown
    sel.insertAdjacentHTML("beforeend", `<option value="${p.max_tokens}">${p.max_tokens.toLocaleString()} tokens</option>`);
  }
  sel.value = String(p.max_tokens);
}

async function loadPrefs() {
  try { showPrefs(await api("/v1/preferences")); } catch (e) { $("prefs-msg").textContent = e.message; }
}

async function savePrefs(body, said) {
  try {
    showPrefs(await api("/v1/preferences", { method: "PUT", body }));
    $("prefs-msg").textContent = said;
  } catch (e) { $("prefs-msg").textContent = e.message; }
}

$("prefs-tools").addEventListener("input", (e) => { $("prefs-tools-out").textContent = e.target.value; });
$("prefs-form").addEventListener("submit", (e) => {
  e.preventDefault();
  savePrefs({ tool_budget: Number($("prefs-tools").value), enrich: $("prefs-enrich").value,
              max_tokens: Number($("prefs-tokens").value) }, "Saved. New requests use these.");
});
$("prefs-reset").addEventListener("click", () => {
  if (prefs) savePrefs({ ...prefs.defaults }, "Back to the defaults.");
});

// ---------------------------------------------------------------- storage
let storage = null;
const STORAGE_FIELDS = { "storage-limit": "limit_mb", "storage-details": "details_days", "storage-chats": "chats_days",
                         "storage-audit": "audit_days" };

function size(bytes) {
  const mb = bytes / 1048576;
  return mb >= 1024 ? `${(mb / 1024).toFixed(1)} GB` : `${mb < 10 ? mb.toFixed(1) : Math.round(mb)} MB`;
}

function choose(id, value, label) {          // a value set elsewhere still shows
  const sel = $(id);
  if (![...sel.options].some((o) => Number(o.value) === value)) {
    sel.insertAdjacentHTML("beforeend", `<option value="${value}">${esc(label(value))}</option>`);
  }
  sel.value = String(value);
}

function showStorage(v) {
  storage = v;
  const u = v.usage, cfg = v.settings;
  $("storage-folder").textContent = u.folder;
  const bar = $("storage-bar");
  bar.className = `bar ${u.state === "ok" ? "" : u.state}`;
  bar.firstElementChild.style.width = `${Math.min(100, Math.round(u.share * 100))}%`;
  const says = { ok: "", warn: " · getting close to the limit",
                 full: " · full: new requests and file indexing are paused" }[u.state];
  $("storage-used").textContent = `${size(u.used)} of ${size(u.limit)} used (${Math.round(u.share * 100)}%)${says}` +
    ` · ${size(u.disk_free)} free on the disk`;
  const f = u.files, inside = u.inside_database;
  $("storage-parts").textContent = `Database ${size(f.database)} (stored tool results ${size(inside.results)}, ` +
    `requests ${size(inside.runs)}, audit log ${size(inside.audit)}) · file library ${size(f.library)} · ` +
    `logs ${size(f.logs)} · other files ${size(f.other)}`;
  choose("storage-limit", cfg.limit_mb, (x) => size(x * 1048576));
  choose("storage-details", cfg.details_days, (x) => `${x} days`);
  choose("storage-chats", cfg.chats_days, (x) => (x ? `${x} days` : "Never (keep them)"));
  choose("storage-audit", cfg.audit_days, (x) => (x ? `${x} days` : "Forever"));
}

async function loadStorage() {
  try { showStorage(await api("/v1/storage")); } catch (e) { $("storage-msg").textContent = e.message; }
}

async function saveStorage(body, said) {
  try {
    showStorage(await api("/v1/storage", { method: "PUT", body }));
    $("storage-msg").textContent = said;
  } catch (e) { $("storage-msg").textContent = e.message; }
}

$("storage-form").addEventListener("submit", (e) => {
  e.preventDefault();
  const body = {};
  for (const [id, key] of Object.entries(STORAGE_FIELDS)) body[key] = Number($(id).value);
  saveStorage(body, "Saved. The next clean-up uses these.");
});
$("storage-reset").addEventListener("click", () => {
  if (storage) saveStorage({ ...storage.defaults }, "Back to the defaults.");
});
$("storage-clean").addEventListener("click", async () => {
  $("storage-msg").textContent = "Cleaning up…";
  try {
    const v = await api("/v1/storage/clean", { method: "POST" });
    showStorage(v);
    const c = v.cleaned;
    const parts = [c.runs_slimmed && `details of ${c.runs_slimmed} finished requests`,
                   c.chats_removed && `${c.chats_removed} old chats`, c.audit_removed && `${c.audit_removed} audit entries`,
                   c.log_bytes_cut && `${size(c.log_bytes_cut)} of logs`].filter(Boolean);
    $("storage-msg").textContent = parts.length ? `Removed ${parts.join(", ")}.` : "Nothing was due to be removed.";
  } catch (e) { $("storage-msg").textContent = e.message; }
});

export async function load() {
  loadProfiles();
  loadPrefs();
  loadStorage();
  if (!presets.length) {
    try { presets = await api("/v1/models/presets"); } catch (e) { toast(e.message); return; }
    const groups = { hosted: "Hosted APIs", cloud: "Enterprise clouds", gateway: "Gateways", local: "On this computer" };
    $("setup-preset").innerHTML = Object.entries(groups).map(([k, label]) =>
      `<optgroup label="${label}">${presets.filter((p) => p.kind === k).map((p) => `<option value="${esc(p.id)}">${esc(p.name)}</option>`).join("")}</optgroup>`).join("");
    presetChanged();
  }
  loadOllama();
}

function currentPreset() { return presets.find((p) => p.id === $("setup-preset").value) || presets[0]; }

function presetChanged() {
  const p = currentPreset();
  const params = [...(p.params || []), ...(p.kind === "local" ? ["base_url"] : [])];
  $("setup-params").innerHTML = params.map((k) =>
    `<label>${esc(k.replace("_", " "))}<input id="param-${esc(k)}" placeholder="${k === "base_url" ? esc(p.base_url) : ""}" ${k !== "base_url" ? "required" : ""}></label>`).join("");
  $("setup-key-wrap").hidden = !p.needs_key;
  $("setup-key-wrap").firstChild.textContent = p.key_is ? `${p.key_is} ` : "API key ";
  $("setup-openrouter").hidden = !p.sign_in;
  $("setup-main").value = p.main || "";
  $("setup-small").value = p.small || "";
  $("setup-notes").innerHTML = [p.notes, p.signup ? `Get a key: <a href="${esc(p.signup)}" target="_blank" rel="noopener">${esc(p.signup)}</a>` : ""].filter(Boolean).join(" ");
}
$("setup-preset").addEventListener("change", presetChanged);

function presetBody() {
  const p = currentPreset(), params = {};
  document.querySelectorAll("#setup-params input").forEach((i) => { if (i.value.trim()) params[i.id.replace("param-", "")] = i.value.trim(); });
  return { preset: p.id, api_key: $("setup-key").value, params };
}

$("setup-list").addEventListener("click", async () => {
  $("setup-msg").textContent = "Asking the provider for its models…";
  try {
    const r = await api("/v1/models/available", { method: "POST", body: presetBody() });
    $("setup-models").innerHTML = r.models.map((m) => `<option value="${esc(m)}"></option>`).join("");
    $("setup-msg").textContent = r.models.length ? `${r.models.length} models available. Pick one in the boxes below.` : "This provider doesn't list models; type the model name.";
  } catch (e) { $("setup-msg").textContent = e.message; }
});

$("setup-discover").addEventListener("click", async () => {
  $("setup-msg").textContent = "Looking for model servers on this computer…";
  try {
    const found = await api("/v1/models/discover", { method: "POST" });
    if (!found.length) { $("setup-msg").textContent = "No local model servers are running (Ollama, LM Studio, llama.cpp, vLLM, Jan)."; return; }
    const f = found[0];
    $("setup-preset").value = f.preset;
    presetChanged();
    $("setup-models").innerHTML = f.models.map((m) => `<option value="${esc(m)}"></option>`).join("");
    $("setup-msg").textContent = `Found ${found.map((x) => `${x.name} (${x.models.length} models)`).join(", ")}.`;
  } catch (e) { $("setup-msg").textContent = e.message; }
});

$("setup-openrouter").addEventListener("click", async () => {
  try { const r = await api("/v1/models/openrouter/connect"); window.open(r.url, "_blank", "noopener"); }
  catch (e) { toast(e.message); }
});

$("setup-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  $("setup-msg").textContent = "Adding and testing…";
  try {
    const r = await api("/v1/models/quick", { method: "POST", body: { ...presetBody(), main_model: $("setup-main").value.trim(),
      small_model: $("setup-small").value.trim() } });
    $("setup-msg").textContent = r.test.ok ? `Works (${r.test.latency_ms} ms, ${r.test.structured_mode} mode).` : `Added, but the test failed: ${r.test.error}`;
    $("setup-key").value = "";
    loadProfiles();
    loadChat();
  } catch (err) { $("setup-msg").textContent = err.message; }
});

async function loadProfiles() {
  const list = $("profiles");
  try {
    const ps = await api("/v1/models");
    list.innerHTML = ps.length ? "" : `<p class="muted">No models yet. Add one below. Atlas plans with your main model.</p>`;
    for (const p of ps) {
      const item = document.createElement("div");
      item.className = "item";
      item.innerHTML = `<div class="meta"><b>${esc(p.model)}</b><span class="muted small">${esc(p.role)} · ${esc(p.provider)} · ${esc(p.structured_mode)} mode${p.api_key ? ` · key ${esc(p.api_key)}` : ""}</span></div>
        <span class="pill ${p.is_default ? "good" : "muted"}">${p.is_default ? "default" : "backup"}</span>`;
      const actions = document.createElement("div");
      actions.className = "row";
      actions.append(button("Test", "ghost small", async () => {
        const t = await api(`/v1/models/${p.id}/test`, { method: "POST" });
        toast(t.ok ? `${p.model} works (${t.latency_ms ?? "?"} ms)` : `${p.model}: ${t.error}`);
      }), button("Remove", "danger small", async () => { await api(`/v1/models/${p.id}`, { method: "DELETE" }); loadProfiles(); }));
      item.append(actions);
      list.append(item);
    }
  } catch (e) { list.innerHTML = `<p class="error">${esc(e.message)}</p>`; }
}

async function loadOllama() {
  const box = $("ollama");
  const base = store.get("atlas.ollama") || "http://localhost:11434";
  box.innerHTML = `<h3>Ollama models</h3><div class="row"><input id="ol-base" value="${esc(base)}"><button id="ol-refresh" type="button" class="ghost small">Refresh</button></div><div id="ol-body" class="muted small">Checking…</div>`;
  $("ol-refresh").addEventListener("click", () => { store.set("atlas.ollama", $("ol-base").value.trim()); loadOllama(); });
  try {
    const r = await api(`/v1/models/ollama?base_url=${encodeURIComponent(base)}`);
    const rows = r.models.map((m, i) => `<tr><td class="mono">${esc(m.name)}</td><td>${m.size_gb} GB</td><td>${esc(m.parameters || "")} ${esc(m.quantization || "")}</td>
      <td>${m.loaded ? `<span class="pill good">loaded</span>` : ""}</td><td id="ol-act-${i}"></td></tr>`).join("");
    $("ol-body").innerHTML = `<div class="scroll"><table><thead><tr><th>Model</th><th>Size</th><th>Build</th><th></th><th></th></tr></thead><tbody>${rows}</tbody></table></div>
      <form id="ol-pull" class="row"><input id="ol-name" placeholder="model to download, e.g. llama3.1:8b" required><button type="submit">Download</button></form>`;
    r.models.forEach((m, i) => $(`ol-act-${i}`).append(button("Delete", "danger small", async () => {
      await api(`/v1/models/ollama/${encodeURIComponent(m.name)}?base_url=${encodeURIComponent(base)}`, { method: "DELETE" }); loadOllama();
    })));
    $("ol-pull").addEventListener("submit", async (e) => {
      e.preventDefault();
      const name = $("ol-name").value.trim();
      toast(`Downloading ${name}. Large models take a while…`);
      try { await api("/v1/models/ollama/pull", { method: "POST", body: { model: name, base_url: base } }); toast(`${name} is ready`); loadOllama(); }
      catch (err) { toast(err.message); }
    });
  } catch (e) {
    $("ol-body").innerHTML = `${esc(e.message)} Install it from <a href="https://ollama.com" target="_blank" rel="noopener">ollama.com</a> to run models on this computer.`;
  }
}
