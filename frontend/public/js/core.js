// Shared plumbing: DOM helpers, the API client and the in-memory session.
// The access token lives only in memory. The refresh token is an httpOnly cookie this script can't read;
// the server sets it because every request says `X-Atlas-Client: web`.
export const API = ((window.ATLAS_CONFIG && window.ATLAS_CONFIG.apiBase) || "").replace(/\/+$/, "");

export const $ = (id) => document.getElementById(id);
export const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
export const when = (ts) => ts ? new Date(ts * 1000).toLocaleString() : "never";
export const store = {
  get(k) { try { return localStorage.getItem(k); } catch (e) { return null; } },
  set(k, v) { try { v == null ? localStorage.removeItem(k) : localStorage.setItem(k, v); } catch (e) { /* private mode */ } },
};

export function toast(text) {
  const t = $("toast");
  t.textContent = text;
  t.hidden = false;
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => { t.hidden = true; }, 3500);
}

export function button(text, cls, onClick) {
  const b = document.createElement("button");
  b.type = "button";
  b.className = cls || "";
  b.textContent = text;
  b.addEventListener("click", async () => { b.disabled = true; try { await onClick(); } catch (e) { toast(e.message); } finally { b.disabled = false; } });
  return b;
}

export class ApiError extends Error {
  constructor(message, status, code) { super(message); this.status = status; this.code = code; }
}

function errorText(body, status) {
  if (body && body.error) return body.error.message || body.error.code;
  if (body && Array.isArray(body.detail)) return body.detail.map((d) => `${(d.loc || []).slice(-1)[0]}: ${d.msg}`).join("; ");
  if (body && body.detail) return String(body.detail);
  return `request failed (${status})`;
}

// ---------------------------------------------------------------- session
export const session = {
  access: null,
  info: { mode: "local", single_user: false, app_lock: false, lock_idle_minutes: 15 },   // from /healthz + /auth/desktop
  onEnded: () => {},                                     // set by main.js: show the sign-in or unlock screen
};
let refreshTimer = null, refreshing = null;
store.set("atlas.access", null); store.set("atlas.refresh", null);      // tokens older versions kept here

export function started(t) {
  session.access = t.access_token;
  clearTimeout(refreshTimer);                       // renew a minute before the access token runs out
  refreshTimer = setTimeout(refresh, Math.max(30, (t.expires_in || 900) - 60) * 1000);
}

export function ended(message) {
  session.access = null;
  clearTimeout(refreshTimer);
  session.onEnded(message);
}

export async function api(path, { method = "GET", body, auth = true, retry = true } = {}) {
  const headers = { "content-type": "application/json", "x-atlas-client": "web" };
  if (auth && session.access) headers.authorization = `Bearer ${session.access}`;
  const r = await fetch(API + path, { method, headers, credentials: API ? "include" : "same-origin",
                                      body: body === undefined ? undefined : JSON.stringify(body) });
  if (r.status === 401 && auth && retry) {
    if (await refresh()) return api(path, { method, body, auth, retry: false });
    ended("Your session ended.");
    throw new ApiError("Your session ended.", 401, "session_ended");
  }
  const text = await r.text();
  const data = text ? (() => { try { return JSON.parse(text); } catch (e) { return text; } })() : null;
  if (!r.ok) throw new ApiError(errorText(data, r.status), r.status, data && data.error && data.error.code);
  return data;
}

// Server-sent events over fetch (EventSource can't send the Authorization header): calls onData with each
// event's JSON and resolves when the server ends the stream (it does every few minutes) or `signal` aborts.
export async function stream(path, onData, { signal, retry = true } = {}) {
  const headers = { accept: "text/event-stream", "x-atlas-client": "web" };
  if (session.access) headers.authorization = `Bearer ${session.access}`;
  let r;
  try {
    r = await fetch(API + path, { headers, signal, credentials: API ? "include" : "same-origin" });
  } catch (e) { if (signal && signal.aborted) return; throw e; }
  if (r.status === 401 && retry) {
    if (await refresh()) return stream(path, onData, { signal, retry: false });
    ended("Your session ended.");
    throw new ApiError("Your session ended.", 401, "session_ended");
  }
  if (!r.ok || !r.body) throw new ApiError(`request failed (${r.status})`, r.status);
  const reader = r.body.pipeThrough(new TextDecoderStream()).getReader();
  let buf = "";
  try {
    for (;;) {
      const { value, done } = await reader.read();
      if (done) return;
      buf += value;
      for (let i; (i = buf.indexOf("\n\n")) >= 0; buf = buf.slice(i + 2)) {
        const data = buf.slice(0, i).split("\n").filter((l) => l.startsWith("data:")).map((l) => l.slice(5).trim()).join("\n");
        if (data) onData(JSON.parse(data));
      }
    }
  } catch (e) { if (!(signal && signal.aborted)) throw e; }
}

// One refresh at a time per tab; if another tab used the cookie a moment ago, wait and retry once.
export function refresh() {
  if (!refreshing) {
    refreshing = (async () => {
      for (let attempt = 0; attempt < 2; attempt++) {
        try {
          started(await api("/v1/auth/refresh", { method: "POST", auth: false }));
          return true;
        } catch (e) {
          if (e.code !== "refresh_race") return false;
          await new Promise((res) => setTimeout(res, 400));
        }
      }
      return false;
    })().finally(() => { refreshing = null; });
  }
  return refreshing;
}

export async function signOut(message) {
  try { await api("/v1/auth/logout", { method: "POST", retry: false }); } catch (e) { /* already ended */ }
  ended(message);
}
