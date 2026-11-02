// Pieces shared by the Library screen and first-run setup: a folder browser (the browser can't hand a web page
// real paths, so the server lists sub-folders), the file-kind checkboxes, and readable estimates.
import { api, esc } from "./core.js";

export const KINDS = { documents: "Documents (PDF, Word, text)", photos: "Photos and screenshots", audio: "Audio", video: "Video" };

export function kindBoxes(name, selected = Object.keys(KINDS)) {
  return Object.entries(KINDS).map(([k, label]) =>
    `<label class="check"><input type="checkbox" name="${esc(name)}" value="${k}" ${selected.includes(k) ? "checked" : ""}> ${esc(label)}</label>`).join("");
}

export function checkedKinds(root, name) {
  return [...root.querySelectorAll(`input[name="${name}"]:checked`)].map((i) => i.value);
}

export function describeEstimate(e) {
  const parts = Object.entries(e.by_kind).filter(([, v]) => v.files).map(([k, v]) => `${v.files.toLocaleString()} ${k}`);
  const size = e.mb >= 1000 ? `${(e.mb / 1000).toFixed(1)} GB` : `${Math.round(e.mb)} MB`;
  const time = e.minutes < 1 ? "under a minute" : e.minutes < 90 ? `about ${Math.round(e.minutes)} min` : `about ${(e.minutes / 60).toFixed(1)} h`;
  return `${e.complete ? "" : "At least "}${e.files.toLocaleString()} files (${parts.join(", ") || "nothing it can read"}), ${size}. `
    + `First indexing: ${time} on a GPU, several times longer on CPU. Later scans only look at changes.`
    + (e.download_mb ? ` The first scan also downloads the models it needs, about ${(e.download_mb / 1000).toFixed(1)} GB, once.` : "");
}

export const LARGE = 5000;            // ask before a first scan this big

// A small folder browser rendered into `box`; calls onPick(path) when the person chooses a folder.
export async function browse(box, start, onPick) {
  box.hidden = false;
  box.innerHTML = `<p class="muted small">Loading…</p>`;
  try {
    const r = await api(`/v1/library/browse${start ? `?path=${encodeURIComponent(start)}` : ""}`);
    box.innerHTML = `<div class="row picker-head"><span class="mono small">${esc(r.path)}</span>
        <button type="button" class="small" data-pick="${esc(r.path)}">Use this folder</button>
        <button type="button" class="ghost small" data-close>Close</button></div>
      <ul class="picker-list">${r.parent ? `<li><button type="button" class="link" data-go="${esc(r.parent)}">⬑ up</button></li>` : ""}
      ${r.dirs.map((d) => `<li><button type="button" class="link" data-go="${esc(joinPath(r.path, d))}">${esc(d)}</button></li>`).join("")}</ul>`;
    box.onclick = (e) => {
      const t = e.target.closest("button");
      if (!t) return;
      if (t.dataset.go) browse(box, t.dataset.go, onPick);
      else if (t.dataset.pick) { box.hidden = true; onPick(t.dataset.pick); }
      else if ("close" in t.dataset) box.hidden = true;
    };
  } catch (e) { box.innerHTML = `<p class="error small">${esc(e.message)}</p>`; }
}

function joinPath(dir, name) {
  const sep = dir.includes("\\") ? "\\" : "/";
  return dir.endsWith(sep) ? dir + name : dir + sep + name;
}
