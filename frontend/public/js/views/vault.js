// Connections (the vault): your app sign-ins and API keys, stored encrypted; plus the OAuth apps an admin set up.
import { $, API, api, button, esc, toast } from "../core.js";
import { ago, appName, appTile } from "../ui.js";

const VSTATUS = { active: "good", expiring: "warn", expired: "bad", invalid: "bad" };

export async function load() {
  const list = $("vault-list");
  try {
    const items = await api("/v1/vault");
    list.innerHTML = items.length ? "" : `<div class="panel empty">No apps connected yet.</div>`;
    for (const v of items) {
      const item = document.createElement("div");
      item.className = "item";
      const exp = v.expires_at ? ` · expires ${new Date(v.expires_at * 1000).toLocaleDateString()}` : "";
      const used = v.last_used_at ? ` · used ${ago(v.last_used_at)}` : "";
      const app = v.auth_ref;
      item.innerHTML = `<div class="lead">${appTile(app)}<div class="meta"><b>${esc(appName(app))}</b>
        <span class="muted small">${esc(v.kind.replace("oauth2", "signed in"))}${v.label ? ` · ${esc(v.label)}` : ""} · ${esc(v.hint)}${exp}${used}${v.renews_automatically ? " · renews itself" : ""}</span>
        ${v.last_error ? `<span class="error small">${esc(v.last_error)}</span>` : ""}</div></div>
        <span class="pill ${VSTATUS[v.status] || "muted"}">${esc(v.status.charAt(0).toUpperCase() + v.status.slice(1))}</span>`;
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
    if (!ps.length) { box.innerHTML = `<p class="muted small">None yet. Importing a catalog (atlas catalog import-aci) adds them.</p>`; return; }
    const ready = ps.filter((p) => p.sign_in_ready).length;
    $("providers-wrap").querySelector("summary").textContent = `Set up “Sign in with…” for apps (${ready} of ${ps.length} ready)`;
    box.innerHTML = `<p class="muted small">For apps that sign in with OAuth, register an OAuth app with the service once, with this redirect URL:
      <span class="mono">${esc(API || location.origin)}/v1/oauth/callback</span>. Then paste its client id and secret here.</p><div class="list"></div>`;
    const list = box.querySelector(".list");
    for (const p of ps) {
      const item = document.createElement("div");
      item.className = "item";
      item.innerHTML = `<div class="lead">${appTile(p.app)}<div class="meta"><b>${esc(p.name)}</b></div></div>
        <span class="pill ${p.sign_in_ready ? "good" : "muted"}">${p.sign_in_ready ? "Ready" : "Not set up"}</span>`;
      item.append(button(p.sign_in_ready ? "Change" : "Set up", "ghost small", async () => {
        if (item.querySelector("form")) return;
        const form = document.createElement("form");
        form.className = "row";
        form.style.flexBasis = "100%";
        form.innerHTML = `<input name="client_id" placeholder="client id" required><input name="secret" type="password" placeholder="client secret" required>
          <button type="submit" class="small">Save</button>`;
        form.addEventListener("submit", async (e) => {
          e.preventDefault();
          try {
            await api(`/v1/vault/providers/${encodeURIComponent(p.app)}`, { method: "PUT",
              body: { client_id: form.client_id.value.trim(), client_secret: form.secret.value } });
            toast(`Sign-in for ${p.name} is set up`); loadProviders();
          } catch (err) { toast(err.message); }
        });
        item.append(form);
        form.client_id.focus();
      }));
      list.append(item);
    }
  } catch (e) { box.innerHTML = `<p class="error">${esc(e.message)}</p>`; }
}
