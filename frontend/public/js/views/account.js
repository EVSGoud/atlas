// Account: where you're signed in, connected devices, and your password (accounts) or app lock (desktop).
import { $, api, ended, esc, session, toast, when } from "../core.js";

function browserName(ua) {
  if (!ua) return "Unknown app";
  const b = /Edg\//.test(ua) ? "Edge" : /Firefox\//.test(ua) ? "Firefox" : /Chrome\//.test(ua) ? "Chrome"
    : /Safari\//.test(ua) ? "Safari" : ua.split(" ")[0];
  const os = /Windows/.test(ua) ? "Windows" : /Mac OS X/.test(ua) ? "macOS" : /Android/.test(ua) ? "Android"
    : /iPhone|iPad/.test(ua) ? "iOS" : /Linux/.test(ua) ? "Linux" : "";
  return os ? `${b} on ${os}` : b;
}

export async function load() {
  const desk = session.info.single_user;
  $("acct-password-form").hidden = desk;
  $("acct-lock").hidden = !desk;
  $("acct-sessions-title").textContent = desk ? "Open windows" : "Where you're signed in";
  try {
    const [me, sessions, devices] = await Promise.all([api("/v1/auth/me"), api("/v1/auth/sessions"), api("/v1/auth/devices")]);
    $("acct-me").innerHTML = desk
      ? `<div class="meta"><b>This computer</b><span class="muted small">Single-user app: your data stays in Atlas's folder on this computer.</span></div>`
      : `<div class="meta"><b>${esc(me.email)}</b><span class="muted small">${esc(me.role)} · ${me.email_verified ? "email confirmed" : "email not confirmed"} · member since ${esc(new Date(me.created_at * 1000).toLocaleDateString())}</span></div>`;
    $("acct-sessions").innerHTML = sessions.map((s) => `<div class="item"><div class="meta"><b>${esc(browserName(s.user_agent))}${s.current ? " · this window" : ""}</b>
      <span class="muted small">${s.client === "web" ? "browser" : "app"} · ${esc(s.ip || "unknown address")} · opened ${esc(when(s.created_at))} · last active ${esc(when(s.last_used_at))}</span></div>
      ${s.current ? "" : `<button class="danger small" type="button" data-end="${esc(s.id)}">Close</button>`}</div>`).join("");
    $("acct-devices").innerHTML = devices.length ? devices.map((d) => `<div class="item"><div class="meta"><b>${esc(d.name)}</b>
      <span class="muted small">${esc(d.scopes.join(", "))} · added ${esc(when(d.created_at))} · last used ${esc(when(d.last_used_at))}</span></div>
      <button class="danger small" type="button" data-revoke="${esc(d.id)}">Revoke</button></div>`).join("")
      : '<p class="muted small">No devices connected.</p>';
    if (desk) paintLock();
  } catch (e) { toast(e.message); }
}

function paintLock() {
  const on = session.info.app_lock;
  $("acct-lock-state").textContent = on
    ? `On: Atlas asks for your passphrase when opened, and locks after ${session.info.lock_idle_minutes} minutes unused.`
    : "Off: anyone using this computer's account can open Atlas. Set a passphrase to lock it.";
  $("acct-lock-current-wrap").hidden = !on;
  $("acct-lock-submit").textContent = on ? "Change passphrase" : "Turn on app lock";
  $("acct-lock-remove").hidden = !on;
}

async function setLock(passphrase) {
  const r = await api("/v1/auth/desktop/lock", { method: "PUT",
    body: { passphrase, current_passphrase: $("acct-lock-current").value } });
  session.info.app_lock = r.app_lock;
  $("signout").hidden = !r.app_lock;                    // "Lock" only means something with a passphrase
  $("acct-lock-current").value = ""; $("acct-lock-new").value = "";
  toast(r.app_lock ? "App lock is on" : "App lock is off");
  load();
}

$("acct-lock").addEventListener("submit", async (e) => {
  e.preventDefault();
  try { await setLock($("acct-lock-new").value); } catch (err) { toast(err.message); }
});
$("acct-lock-remove").addEventListener("click", async () => {
  if (!confirm("Turn off the app lock? Atlas will open without a passphrase.")) return;
  try { await setLock(null); } catch (err) { toast(err.message); }
});

$("acct-sessions").addEventListener("click", async (e) => {
  const id = e.target.dataset.end;
  if (!id) return;
  try { await api(`/v1/auth/sessions/${id}`, { method: "DELETE" }); toast("Closed that session"); load(); }
  catch (err) { toast(err.message); }
});
$("acct-devices").addEventListener("click", async (e) => {
  const id = e.target.dataset.revoke;
  if (!id || !confirm("Revoke this device? It stops working right away.")) return;
  try { await api(`/v1/auth/devices/${id}`, { method: "DELETE" }); toast("Device revoked"); load(); }
  catch (err) { toast(err.message); }
});
$("acct-others").addEventListener("click", async () => {
  try {
    const r = await api("/v1/auth/logout-all", { method: "POST", body: { keep_current: true } });
    toast(`Closed ${r.sessions_ended} other session(s)`);
    load();
  } catch (err) { toast(err.message); }
});
$("acct-everywhere").addEventListener("click", async () => {
  if (!confirm("Close every session, including this one?")) return;
  try { await api("/v1/auth/logout-all", { method: "POST", retry: false }); } catch (err) { /* this session just ended */ }
  ended("Every session was closed.");
});
$("acct-device-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  try {
    const r = await api("/v1/auth/devices", { method: "POST",
      body: { name: $("acct-device-name").value.trim(), scopes: ["device:files", "chat", "runs"] } });
    $("acct-device-token").innerHTML = `Copy this token into the app now; it isn't shown again.<br><span class="mono">${esc(r.device_token)}</span>`;
    $("acct-device-name").value = "";
    load();
  } catch (err) { toast(err.message); }
});
$("acct-password-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  try {
    const r = await api("/v1/auth/password", { method: "POST",
      body: { current_password: $("acct-current").value, new_password: $("acct-new").value } });
    $("acct-current").value = ""; $("acct-new").value = "";
    toast(`Password changed; ${r.other_sessions_ended} other session(s) signed out`);
    load();
  } catch (err) { toast(err.message); }
});
