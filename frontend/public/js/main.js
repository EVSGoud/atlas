// Atlas web UI: plain JavaScript modules over the /v1 API (no build step). Deployed on its own (frontend/),
// or served by `atlas serve` at /app in local mode. config.js sets the API address ("" = same origin).
import { $, session, signOut } from "./core.js";
import { bootAuth, showAuth, watchIdle } from "./auth.js";
import { icon } from "./icons.js";
import * as account from "./views/account.js";
import * as chat from "./views/chat.js";
import * as library from "./views/library.js";
import * as models from "./views/models.js";
import * as runs from "./views/runs.js";
import * as setup from "./views/setup.js";
import * as tools from "./views/tools.js";
import * as vault from "./views/vault.js";

const VIEWS = { chat, runs, tools, library, vault, models, account, setup };
document.querySelectorAll(".nav a[data-icon]").forEach((a) => a.insertAdjacentHTML("afterbegin", icon(a.dataset.icon)));
let current = null;

function route() {
  let view = location.hash.slice(1);
  if (!VIEWS[view] || (view === "library" && $("nav-library").hidden)) view = "chat";
  if (current && current !== view && VIEWS[current].leave) VIEWS[current].leave();
  current = view;
  for (const v of Object.keys(VIEWS)) $(`view-${v}`).hidden = v !== view;
  document.querySelectorAll(".nav a").forEach((a) => a.classList.toggle("active", a.dataset.view === view));
  VIEWS[view].load();
}
window.addEventListener("hashchange", () => { if (!$("shell").hidden) route(); });

async function showShell() {
  const desk = session.info.single_user;
  $("auth").hidden = true; $("shell").hidden = false;
  $("signout").innerHTML = desk ? `${icon("lock")} Lock` : "Sign out";
  $("signout").hidden = desk && !session.info.app_lock;          // nothing to lock without a passphrase
  if (desk && session.info.app_lock) watchIdle(() => signOut("Locked after a while unused."));
  const status = await setup.fetchStatus();
  $("nav-library").hidden = !(status && status.library.enabled);  // only where the library plugin runs
  if (!location.hash && status && !status.completed) history.replaceState(null, "", "#setup");   // route() below
  route();
}

session.onEnded = (message) => showAuth("signin", message);
$("signout").addEventListener("click", () => signOut(session.info.single_user ? "" : "You're signed out."));
bootAuth(showShell);
