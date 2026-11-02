// Presentation helpers shared by the views: app tiles (brand logo, a built-in icon, or a lettered tile),
// readable names for apps and tools, and short relative times.
import { APPS } from "./apps.js";
import { esc } from "./core.js";
import { icon } from "./icons.js";

// Catalog app ids, connection refs and provider names spell apps differently: google-mail, GOOGLE_CALENDAR, gcal.
const SAME = { google_mail: "gmail", googlemail: "gmail", google_calendar: "gcal" };
export const appKey = (app) => { const k = String(app || "").toLowerCase().replace(/[-\s]+/g, "_"); return SAME[k] || k; };

export function appName(app) {
  app = appKey(app);
  return (APPS[app] && APPS[app].name) || String(app || "").replace(/[_-]+/g, " ").replace(/\b\w/g, (c) => c.toUpperCase());
}

// The CSP forbids inline styles, so lettered tiles pick one of eight colour classes from the app id.
function hue(app) {
  let h = 0;
  for (const ch of String(app)) h = (h * 31 + ch.charCodeAt(0)) >>> 0;
  return h % 8;
}

export function appTile(app, size = "md") {
  app = appKey(app);
  const a = APPS[app] || {};
  if (a.logo) return `<img class="tile ${size}" src="icons/apps/${esc(app)}.svg" alt="" loading="lazy">`;
  if (a.ui) return `<span class="tile ${size} builtin" aria-hidden="true">${icon(a.ui)}</span>`;
  const letters = appName(app).split(/\s+/).map((w) => w[0]).join("").slice(0, 2).toUpperCase() || "?";
  return `<span class="tile ${size} letters c${hue(app)}" aria-hidden="true">${esc(letters)}</span>`;
}

// gmail__search_messages -> "Search messages"
export function toolLabel(name) {
  const action = String(name || "").split("__").slice(1).join(" ") || String(name || "");
  const words = action.replace(/[_-]+/g, " ").trim().toLowerCase();
  return words.charAt(0).toUpperCase() + words.slice(1);
}

export const RISK = {
  read: ["Reads", "good"], write: ["Changes", "info"], send: ["Sends", "warn"],
  destructive: ["Deletes", "bad"], financial: ["Payments", "bad"],
};

export function riskPill(risk) {
  const [label, tone] = RISK[risk] || [risk, "muted"];
  return `<span class="pill ${tone}">${esc(label)}</span>`;
}

export function ago(ts) {
  if (!ts) return "";
  const s = Math.max(0, Date.now() / 1000 - ts);
  if (s < 60) return "just now";
  if (s < 3600) return `${Math.floor(s / 60)} min ago`;
  if (s < 86400) return `${Math.floor(s / 3600)} h ago`;
  if (s < 7 * 86400) return `${Math.floor(s / 86400)} d ago`;
  return new Date(ts * 1000).toLocaleDateString();
}
