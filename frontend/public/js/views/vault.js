// Vault: your API keys and app sign-ins, stored encrypted; plus the OAuth apps an admin set up.
import { $, API, api, button, esc, toast } from "../core.js";

const VSTATUS = { active: "good", expiring: "warn", expired: "bad", invalid: "bad" };

export async function load() {
  const list = $("vault-list");
  try {
    const items = await api("/v1/vault");
    list.innerHTML = items.length ? "" : `<p class="muted">Nothing saved yet. Runs ask when they need an app, or add a key below.</p>`;
    for (const v of items) {
      const item = document.createElement("div");
      item.className = "item";
      const exp = v.expires_at ? ` · expires ${new Date(v.expires_at * 1000).toLocaleDateString()}` : "";
      const used = v.last_used_at ? ` · used ${new Date(v.last_used_at * 1000).toLocaleString()}` : "";
      item.innerHTML = `<div class="meta"><b>${esc(v.auth_ref)}</b>
        <span class="muted small">${esc(v.kind.replace("oauth2", "signed in"))}${v.label ? ` · ${esc(v.label)}` : ""} · ${esc(v.hint)}${exp}${used}${v.renews_automatically ? " · renews itself" : ""}</span>
        ${v.last_error ? `<span class="error small">${esc(v.last_error)}</span>` : ""}</div>
        <span class="pill ${VSTATUS[v.status] || "muted"}">${esc(v.status)}</span>`;
      item.append(button("Remove", "danger small", async () => { await api(`/v1/vault/${encodeURIComponent(v.auth_ref)}`, { method: "DELETE" }); load(); }));
      list.append(item);
    }
  } catch (e) { list.innerHTML = `<p class="error">${esc(e.message)}</p>`; }
  loadProviders();
}

$("vault-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const app = $("vault-app").value.trim(), date = $("vault-expires").value;
  try {
    const r = await api(`/v1/vault/${encodeURIComponent(app)}`, { method: "PUT", body: {
      secret: $("vault-secret").value, label: $("vault-label").value,
      expires_at: date ? new Date(`${date}T23:59:59`).getTime() / 1000 : null } });
    $("vault-secret").value = "";
    $("vault-msg").textContent = r.resumed_runs.length ? `Saved. ${r.resumed_runs.length} waiting request(s) continued.` : "Saved.";
    load();
  } catch (err) { $("vault-msg").textContent = err.message; }
});

$("vault-signin").addEventListener("click", async () => {
  const app = $("vault-app").value.trim();
  if (!app) { $("vault-msg").textContent = "Type the app name first."; return; }
  try {
    const r = await api(`/v1/vault/${encodeURIComponent(app)}/link`, { method: "POST" });
    $("vault-msg").innerHTML = `<a href="${esc(r.connect_url)}" target="_blank" rel="noopener">${r.how === "oauth" ? `Sign in to ${esc(app)}` : `Open the key form for ${esc(app)}`}</a> (link works for 30 minutes)`;
  } catch (err) { $("vault-msg").textContent = err.message; }
});

async function loadProviders() {
  const box = $("providers");
  try {
    const ps = await api("/v1/vault/providers");
    if (!ps.length) { box.innerHTML = `<h3>Sign-in apps</h3><p class="muted small">None yet. Importing a catalog (atlas catalog import-aci) adds them.</p>`; return; }
    box.innerHTML = `<h3>Sign-in apps</h3><p class="muted small">Apps that use “Sign in with…”. An admin adds each app's OAuth client once; the redirect URL to register is <span class="mono">${esc(API || location.origin)}/v1/oauth/callback</span>.</p>
      <div class="scroll"><table><thead><tr><th>App</th><th>Sign-in</th><th>Set up (admin)</th></tr></thead><tbody></tbody></table></div>`;
    const body = box.querySelector("tbody");
    ps.forEach((p, i) => {
      const tr = document.createElement("tr");
      tr.innerHTML = `<td>${esc(p.name)}</td><td><span class="pill ${p.sign_in_ready ? "good" : "muted"}">${p.sign_in_ready ? "ready" : "not set up"}</span></td>
        <td><div class="row"><input id="pc-id-${i}" placeholder="client id"><input id="pc-sec-${i}" type="password" placeholder="client secret"></div></td>`;
      tr.lastElementChild.firstElementChild.append(button("Save", "ghost small", async () => {
        await api(`/v1/vault/providers/${encodeURIComponent(p.app)}`, { method: "PUT",
          body: { client_id: $(`pc-id-${i}`).value.trim(), client_secret: $(`pc-sec-${i}`).value } });
        toast(`Sign-in for ${p.name} is set up`); loadProviders();
      }));
      body.append(tr);
    });
  } catch (e) { box.innerHTML = `<p class="error">${esc(e.message)}</p>`; }
}
