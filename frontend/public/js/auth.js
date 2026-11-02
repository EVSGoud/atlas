// Getting in. Two kinds of server:
// - single-user (the desktop app): no accounts. The app opens this page with a one-time #launch token;
//   with an app lock set, the passphrase unlocks it instead. An idle tab locks itself.
// - accounts (cloud, or local with ATLAS_SINGLE_USER=false): sign in, sign up, confirm email, reset.
import { $, API, api, refresh, session, started } from "./core.js";

let authMode = "signin", linkToken = "", onIn = () => {};
const AUTH = {
  signin: { title: "Sign in to your assistant.", submit: "Sign in", password: true, email: true },
  signup: { title: "Create your account.", submit: "Create account", password: true, email: true },
  forgot: { title: "We'll email you a link to choose a new password.", submit: "Send reset link", password: false, email: true },
  reset: { title: "Choose a new password.", submit: "Set password", password: true, email: false },
  resend: { title: "We'll send a fresh confirmation link.", submit: "Send link", password: false, email: true },
  unlock: { title: "Atlas is locked. Enter your passphrase.", submit: "Unlock", password: true, email: false },
  launch: { title: "Open Atlas from the app, or run `atlas open` in a terminal.", submit: "", password: false, email: false },
  offline: { title: "Can't reach the Atlas server. Start it with `atlas serve --open`; this page connects as soon as it's up.",
             submit: "Try again", password: false, email: false },
};

export function showAuth(mode, message = "") {
  if (session.info.single_user && !["unlock", "launch", "offline"].includes(mode)) mode = session.info.app_lock ? "unlock" : "launch";
  authMode = mode;
  const m = AUTH[mode], desk = session.info.single_user;
  $("shell").hidden = true; $("auth").hidden = false;
  $("auth-title").textContent = m.title;
  $("auth-login").textContent = m.submit;
  $("auth-login").hidden = !m.submit;
  $("auth-email-wrap").hidden = !m.email; $("auth-email").required = m.email;
  $("auth-password-wrap").hidden = !m.password; $("auth-password").required = m.password;
  $("auth-password").autocomplete = mode === "signin" || mode === "unlock" ? "current-password" : "new-password";
  $("auth-password-label").textContent = mode === "reset" ? "New password" : mode === "unlock" ? "Passphrase" : "Password";
  $("auth-links").hidden = desk || mode === "reset" || mode === "offline";
  $("auth-to-signup").hidden = mode === "signup"; $("auth-to-signin").hidden = mode === "signin";
  $("auth-to-forgot").hidden = mode !== "signin";
  $("auth-admin-note").hidden = desk || mode === "offline" || session.info.mode !== "local";
  $("auth-error").hidden = true;
  $("auth-note").textContent = message;
  $("auth-note").hidden = !message;
  if (m.email) $("auth-email").focus(); else if (m.password) $("auth-password").focus();
}

async function submitAuth() {
  const email = $("auth-email").value.trim(), password = $("auth-password").value;
  const say = (text) => showAuth("signin", text);
  const signIn = async () => started(await api("/v1/auth/login", { method: "POST", body: { email, password }, auth: false }));
  $("auth-error").hidden = true;
  $("auth-login").disabled = true;
  try {
    if (authMode === "offline") {
      await bootAuth(onIn);
    } else if (authMode === "unlock") {
      started(await api("/v1/auth/desktop/open", { method: "POST", body: { passphrase: password }, auth: false }));
      $("auth-password").value = "";
      onIn();
    } else if (authMode === "signin") {
      await signIn();
      $("auth-password").value = "";
      onIn();
    } else if (authMode === "signup") {
      const r = await api("/v1/auth/register", { method: "POST", body: { email, password }, auth: false });
      if (r.status === "verification_sent") {
        $("auth-password").value = "";
        say(`Check ${email} for a link to confirm your account, then sign in.`);
      } else { await signIn(); $("auth-password").value = ""; onIn(); }
    } else if (authMode === "forgot") {
      await api("/v1/auth/password/forgot", { method: "POST", body: { email }, auth: false });
      say(`If ${email} has an account, a reset link is on its way.`);
    } else if (authMode === "resend") {
      await api("/v1/auth/verify-email/resend", { method: "POST", body: { email }, auth: false });
      say(`If ${email} still needs confirming, a new link is on its way.`);
    } else if (authMode === "reset") {
      await api("/v1/auth/password/reset", { method: "POST", body: { token: linkToken, password }, auth: false });
      $("auth-password").value = "";
      say("Password changed, and every device was signed out. Sign in with your new password.");
    }
  } catch (e) {
    if (e.code === "email_not_verified") { showAuth("resend", "Confirm your email first. Didn't get the link? Send another."); return; }
    $("auth-error").textContent = e.message;
    $("auth-error").hidden = false;
  } finally { $("auth-login").disabled = false; }
}

$("auth-form").addEventListener("submit", (e) => { e.preventDefault(); submitAuth(); });
$("auth-to-signup").addEventListener("click", () => showAuth("signup"));
$("auth-to-signin").addEventListener("click", () => showAuth("signin"));
$("auth-to-forgot").addEventListener("click", () => showAuth("forgot"));

// Tokens arrive in the #fragment (email links, the desktop launch), which never reaches a server log.
async function handleLink() {
  const m = location.hash.match(/^#(verify|reset|launch)=([\w-]+)$/);
  const forgot = location.hash === "#forgot";
  if (!m && !forgot) return false;
  history.replaceState(null, "", location.pathname);
  if (forgot) { showAuth("forgot"); return true; }
  if (m[1] === "launch") {
    try { started(await api("/v1/auth/desktop/open", { method: "POST", body: { launch_token: m[2] }, auth: false })); onIn(); }
    catch (e) {
      if (await tryRefresh()) return true;           // an old link, but this browser is still signed in
      showAuth(e.code === "app_locked" ? "unlock" : "launch", e.code === "app_locked" ? "" : "That link was already used.");
    }
    return true;
  }
  if (m[1] === "reset") { linkToken = m[2]; showAuth("reset"); return true; }
  try {
    const r = await api("/v1/auth/verify-email", { method: "POST", body: { token: m[2] }, auth: false });
    showAuth("signin", `${r.email} is confirmed. Sign in to start.`);
    $("auth-email").value = r.email;
    $("auth-password").focus();
  } catch (e) { showAuth("resend", e.message); }
  return true;
}

// A link pasted into a tab that's already open only changes the #fragment: no reload, so handle it here too.
window.addEventListener("hashchange", () => { if (/^#(verify|reset|launch)=|^#forgot$/.test(location.hash)) handleLink(); });

async function tryRefresh() {
  if (await refresh()) { onIn(); return true; }
  return false;
}

// With an app lock, an idle tab signs itself out (the server also ends sessions left unused).
let idleTimer = null;
export function watchIdle(lock) {
  const reset = () => { clearTimeout(idleTimer); idleTimer = setTimeout(lock, session.info.lock_idle_minutes * 60_000); };
  for (const ev of ["pointerdown", "keydown", "wheel", "touchstart"]) window.addEventListener(ev, reset, { passive: true });
  reset();
}

let retrying = null;

export async function bootAuth(whenIn) {
  onIn = whenIn;
  clearTimeout(retrying);
  try {
    const health = await (await fetch(API + "/healthz", { cache: "no-store" })).json();
    session.info.mode = health.mode;
    session.info.single_user = !!health.single_user;
    if (session.info.single_user) Object.assign(session.info, await (await fetch(API + "/v1/auth/desktop", { cache: "no-store" })).json());
  } catch (e) {
    // no Atlas server answering (not started yet, restarting, or this page was opened as a file or from
    // another web server): say so, never guess at a sign-in screen, and keep trying
    showAuth("offline");
    retrying = setTimeout(() => bootAuth(whenIn), 3000);
    return;
  }
  if (await handleLink()) return;
  if (!(await tryRefresh())) showAuth(session.info.single_user ? (session.info.app_lock ? "unlock" : "launch") : "signin");
}
