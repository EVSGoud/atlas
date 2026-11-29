"""Build Atlas's code docs from the code itself:

    docs/code-map/data.js     what the code map page (index.html) shows: every module, class and method
    docs/reference/*.md       the same as Markdown pages, readable on GitHub

Run it after changing the code:  python docs/code-map/build.py
It reads the source (it doesn't import or run Atlas) and checks that every file and function named in guide.json still
exists, so the hand-written parts can't quietly go stale. `--check` only checks, and fails if the output is out of date.
"""
from __future__ import annotations

import ast
import json
import re
import sys
from collections import defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
SRC = REPO / "backend" / "src"
REF = REPO / "docs" / "reference"


# ---------------------------------------------------------------- reading the code
def first_para(doc: str | None, limit: int = 900) -> str:
    if not doc:
        return ""
    para = re.sub(r"\s*\n\s*", " ", doc.strip().split("\n\n")[0]).strip()
    return para if len(para) <= limit else para[:limit].rsplit(" ", 1)[0] + " …"


def full_doc(doc: str | None, limit: int = 2400) -> str:
    d = (doc or "").strip()
    return d if len(d) <= limit else d[:limit].rsplit(" ", 1)[0] + " …"


def signature(f: ast.FunctionDef | ast.AsyncFunctionDef) -> str:
    a = f.args
    args = [x.arg for x in a.posonlyargs + a.args if x.arg not in ("self", "cls")]
    if a.vararg:
        args.append("*" + a.vararg.arg)
    if a.kwonlyargs:
        args += ([] if a.vararg else ["*"]) + [x.arg for x in a.kwonlyargs]
    if a.kwarg:
        args.append("**" + a.kwarg.arg)
    ret = ast.unparse(f.returns) if f.returns else ""
    return f"({', '.join(args)})" + (f" → {ret}" if ret else "")


def function(f: ast.FunctionDef | ast.AsyncFunctionDef) -> dict:
    route = next((d for d in map(ast.unparse, f.decorator_list) if d.startswith("router.")), "")
    return {"name": f.name, "sig": signature(f), "async": isinstance(f, ast.AsyncFunctionDef),
            "doc": first_para(ast.get_docstring(f), 500), "line": f.lineno, "lines": f.end_lineno - f.lineno + 1,
            "private": f.name.startswith("_") and not f.name.startswith("__"), "route": route}


def read_backend() -> list[dict]:
    mods = []
    for p in sorted(SRC.rglob("*.py")):
        rel = p.relative_to(SRC).as_posix()
        if "/migrations/versions/" in rel:
            continue
        text = p.read_text(encoding="utf-8")
        tree = ast.parse(text)
        imports = set()
        for n in ast.walk(tree):
            if isinstance(n, ast.ImportFrom) and n.module and n.module.startswith("atlas"):
                imports.add(n.module)
            elif isinstance(n, ast.Import):
                imports |= {x.name for x in n.names if x.name.startswith("atlas")}
        classes, funcs, consts = [], [], []
        for n in tree.body:
            if isinstance(n, ast.ClassDef):
                classes.append({"name": n.name, "bases": [ast.unparse(b) for b in n.bases], "line": n.lineno,
                                "doc": first_para(ast.get_docstring(n), 700), "lines": n.end_lineno - n.lineno + 1,
                                "methods": [function(f) for f in n.body
                                            if isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef))]})
            elif isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
                funcs.append(function(n))
            elif isinstance(n, ast.Assign) and len(n.targets) == 1 and isinstance(n.targets[0], ast.Name) \
                    and n.targets[0].id.isupper():
                consts.append(n.targets[0].id)
        mods.append({"id": rel[:-3].replace("/", ".").removesuffix(".__init__"), "path": "backend/src/" + rel,
                     "lines": text.count("\n") + 1, "doc": full_doc(ast.get_docstring(tree)),
                     "summary": first_para(ast.get_docstring(tree), 400), "imports": sorted(imports),
                     "classes": classes, "functions": funcs, "constants": consts})
    ids = {m["id"] for m in mods}

    def resolve(name: str) -> str | None:
        while name and name not in ids:
            name = name.rpartition(".")[0]
        return name or None
    used_by: dict[str, set] = defaultdict(set)
    for m in mods:
        m["uses"] = sorted({r for r in map(resolve, m.pop("imports")) if r and r != m["id"]})
        for u in m["uses"]:
            used_by[u].add(m["id"])
    for m in mods:
        m["used_by"] = sorted(used_by[m["id"]])
    return mods


def read_frontend() -> list[dict]:
    out = []
    pub = REPO / "frontend" / "public"
    for p in sorted(pub.rglob("*")):
        if p.suffix not in (".js", ".html", ".css") or "fonts" in p.parts:
            continue
        text = p.read_text(encoding="utf-8")
        lead = re.match(r"\s*(/\*\*?([\s\S]*?)\*/|((?://[^\n]*\n)+)|<!--([\s\S]*?)-->)", text)
        doc = ""
        if lead:
            doc = re.sub(r"^\s*(//|\*)\s?", "", lead.group(2) or lead.group(3) or lead.group(4) or "", flags=re.M)
            doc = re.sub(r"\s+", " ", doc).strip()[:600]
        rel = "frontend/" + p.relative_to(REPO / "frontend").as_posix()
        out.append({"id": rel, "path": rel, "lines": text.count("\n") + 1, "doc": doc,
                    "exports": re.findall(r"export\s+(?:async\s+)?(?:function|const|let|class)\s+(\w+)", text)})
    return out


def read_tests() -> dict[str, list[dict]]:
    tests: dict[str, list[dict]] = {}
    for p in sorted((REPO / "backend" / "tests").rglob("test_*.py")):
        text = p.read_text(encoding="utf-8")
        tests.setdefault(p.parent.name, []).append({
            "file": p.name, "doc": first_para(ast.get_docstring(ast.parse(text)), 300),
            "tests": len(re.findall(r"^(?:async )?def test_", text, re.M))})
    return tests


# ---------------------------------------------------------------- checking the guide against the code
def check_guide(guide: dict, mods: list[dict], front: list[dict]) -> list[str]:
    by_id = {m["id"]: m for m in mods} | {f["id"]: f for f in front}
    names = {i: {f["name"] for f in m.get("functions", [])} | {c["name"] for c in m.get("classes", [])}
             | {x["name"] for c in m.get("classes", []) for x in c["methods"]} for i, m in by_id.items()}
    folders = {str(Path(m["path"].removeprefix("backend/src/")).parent.as_posix()) for m in mods + front}
    folders |= {f.rsplit("/", i)[0] for f in list(folders) for i in range(1, f.count("/") + 1)}
    problems = []
    for j in guide["journeys"]:
        for mid, fn, _ in j["steps"]:
            if mid not in by_id:
                problems.append(f"journey '{j['id']}': no module {mid}")
            elif fn and fn not in names[mid]:
                problems.append(f"journey '{j['id']}': {mid} has no {fn}")
    for layer in guide["layers"]:
        for pkg in layer["pkgs"]:
            if pkg.endswith(".py"):
                if not (SRC / pkg).exists():
                    problems.append(f"layer '{layer['name']}': no file {pkg}")
            elif pkg not in folders:
                problems.append(f"layer '{layer['name']}': no folder {pkg}")
    return problems


# ---------------------------------------------------------------- Markdown reference
PAGES = [  # (file, title, folder prefixes it covers, what it's for)
    ("entry-points.md", "Entry points: API, command line, worker",
     ["atlas/api", "atlas/cli.py", "atlas/workers"], "Where requests come in."),
    ("services.md", "Use cases: services", ["atlas/services/search", "atlas/services/"],
     "What Atlas does. The executor has its own page."),
    ("executor.md", "The executor: services/run", ["atlas/services/run"], "Running a plan, one file per part."),
    ("domain.md", "Rules: domain", ["atlas/domain"], "Pure logic with no I/O."),
    ("infra.md", "Outside world: infra", ["atlas/infra"], "Database, models, embeddings, queue and tool adapters."),
    ("library.md", "The file library", ["atlas/library"], "Indexing and searching your files by what's in them."),
    ("integrations-and-plugins.md", "Integrations and plugins", ["atlas/integrations", "atlas/plugins"],
     "Outside catalogs and built-in tools."),
    ("core.md", "Foundation and wiring: core, container", ["atlas/core", "atlas/container.py", "atlas/__init__.py"],
     "Settings, errors, logging, security, and how it's all wired."),
]


def page_of(path: str) -> str:
    rel = path.removeprefix("backend/src/")
    best = ("", "")
    for file, _, prefixes, _ in PAGES:
        for pre in prefixes:
            if (rel == pre or rel.startswith(pre.rstrip("/") + "/") or (pre.endswith("/") and rel.startswith(pre))) \
                    and len(pre) > len(best[1]):
                best = (file, pre)
    if rel.startswith("atlas/services/") and "/" not in rel.removeprefix("atlas/services/") and best[0] == "":
        return "services.md"
    return best[0] or "core.md"


def cell(text: str) -> str:
    return re.sub(r"\s+", " ", str(text or "")).replace("|", "\\|").strip() or "–"


def anchor(mod_id: str) -> str:
    return re.sub(r"[^a-z0-9-]", "", mod_id.replace(".", "-").lower())


def method_table(fs: list[dict], src: str) -> list[str]:
    rows = ["| Name | Arguments | What it does |", "|---|---|---|"]
    for f in fs:
        route = f" · `{cell(f['route'].removeprefix('router.'))}`" if f["route"] else ""
        rows.append(f"| [`{f['name']}`]({src}#L{f['line']}){' (async)' if f['async'] else ''}{route} "
                    f"| `{cell(f['sig'])}` | {cell(f['doc'])} |")
    return rows


def module_md(m: dict, folders: dict[str, str]) -> list[str]:
    src = "../../" + m["path"]
    out = [f"### {m['id'].removeprefix('atlas.') or 'atlas'}", "",
           f"[`{m['path']}`]({src}) · {m['lines']} lines", ""]
    if m["doc"]:
        out += ["> " + line if line.strip() else ">" for line in m["doc"].splitlines()] + [""]
    for c in m["classes"]:
        bases = f"({', '.join(c['bases'])})" if c["bases"] else ""
        out += [f"#### class `{c['name']}{bases}`", ""]
        if c["doc"]:
            out += [c["doc"], ""]
        public = [f for f in c["methods"] if not f["private"]]
        private = [f for f in c["methods"] if f["private"]]
        if public:
            out += method_table(public, src) + [""]
        if private:
            out += [f"<details><summary>{len(private)} internal method{'s' if len(private) != 1 else ''}</summary>", ""]
            out += method_table(private, src) + ["", "</details>", ""]
    if m["functions"]:
        public = [f for f in m["functions"] if not f["private"]]
        private = [f for f in m["functions"] if f["private"]]
        out += ["#### Functions", ""]
        if public:
            out += method_table(public, src) + [""]
        if private:
            out += [f"<details><summary>{len(private)} internal function{'s' if len(private) != 1 else ''}</summary>",
                    ""] + method_table(private, src) + ["", "</details>", ""]
    if m["constants"]:
        out += ["Constants: " + ", ".join(f"`{c}`" for c in m["constants"]), ""]
    if m["uses"]:
        out += ["Uses: " + ", ".join(f"[{u.removeprefix('atlas.')}]({page_of(by_path[u])}#{anchor(u)})"
                                     for u in m["uses"] if u in by_path), ""]
    if m["used_by"]:
        out += ["Used by: " + ", ".join(f"[{u.removeprefix('atlas.')}]({page_of(by_path[u])}#{anchor(u)})"
                                        for u in m["used_by"] if u in by_path), ""]
    return out


by_path: dict[str, str] = {}


def build_reference(guide: dict, mods: list[dict], front: list[dict], tests: dict) -> dict[str, str]:
    by_path.update({m["id"]: m["path"] for m in mods})
    folders = guide["folders"]
    files: dict[str, str] = {}
    grouped: dict[str, list[dict]] = defaultdict(list)
    for m in mods:
        grouped[page_of(m["path"])].append(m)
    for file, title, _, about in PAGES:
        lines = [f"# {title}", "", f"{about} Generated from the code by `docs/code-map/build.py`: "
                 "edit the code's docstrings, or `docs/code-map/guide.json`, not this page.", "",
                 "[All reference pages](README.md) · [Code map](../code-map/index.html)", ""]
        by_folder: dict[str, list[dict]] = defaultdict(list)
        for m in grouped[file]:
            by_folder[str(Path(m["path"].removeprefix("backend/src/")).parent.as_posix())].append(m)
        for folder in sorted(by_folder):
            lines += [f"## {folder}/", ""]
            if folders.get(folder):
                lines += [folders[folder], ""]
            lines += ["| File | What it's for |", "|---|---|"]
            for m in by_folder[folder]:
                lines.append(f"| [{Path(m['path']).name}](#{anchor(m['id'])}) | {cell(m['summary'])} |")
            lines.append("")
            for m in by_folder[folder]:
                lines += [f'<a id="{anchor(m["id"])}"></a>', ""] + module_md(m, folders)
        files[file] = "\n".join(lines).rstrip() + "\n"

    fl = ["# The web app (frontend)", "", "Plain JavaScript modules over the /v1 API, no build step. Generated by "
          "`docs/code-map/build.py` from each file's opening comment.", "", "[All reference pages](README.md)", ""]
    for folder in sorted({str(Path(f["path"]).parent.as_posix()) for f in front}):
        fl += [f"## {folder}/", ""] + ([folders[folder], ""] if folders.get(folder) else [])
        fl += ["| File | What it's for | Exports |", "|---|---|---|"]
        for f in front:
            if str(Path(f["path"]).parent.as_posix()) == folder:
                fl.append(f"| [{Path(f['path']).name}](../../{f['path']}) | {cell(f['doc'])} | "
                          f"{cell(', '.join(f['exports']))} |")
        fl.append("")
    files["frontend.md"] = "\n".join(fl).rstrip() + "\n"

    tl = ["# Tests", "", "What each test file covers, from its opening docstring. Generated by "
          "`docs/code-map/build.py`.", "", "[All reference pages](README.md)", ""]
    for kind, items in tests.items():
        tl += [f"## tests/{kind}/ ({sum(t['tests'] for t in items)} tests)", ""]
        if folders.get(f"tests/{kind}"):
            tl += [folders[f"tests/{kind}"], ""]
        tl += ["| File | Tests | What it covers |", "|---|---|---|"]
        tl += [f"| [{t['file']}](../../backend/tests/{kind}/{t['file']}) | {t['tests']} | {cell(t['doc'])} |"
               for t in items]
        tl.append("")
    files["tests.md"] = "\n".join(tl).rstrip() + "\n"

    methods = sum(len(c["methods"]) for m in mods for c in m["classes"])
    idx = ["# Atlas code reference", "",
           f"Every file, class and method in Atlas, with what it's for: {len(mods)} Python modules, {methods} methods, "
           f"{sum(len(m['functions']) for m in mods)} functions, {len(front)} web app files. Generated from the code by "
           "[`docs/code-map/build.py`](../code-map/build.py), which also checks the hand-written parts against it.", "",
           "For a clickable version, with search, an import map and journeys through the code, open "
           "[the code map](../code-map/index.html): see [its README](../code-map/README.md) for how.", "",
           "## Layers", "", "Each layer may use the ones below it, never the ones above.", "",
           "| Layer | What it's for | Folders |", "|---|---|---|"]
    for layer in guide["layers"]:
        idx.append(f"| **{layer['name']}** | {cell(layer['what'])} | {', '.join(f'`{p}`' for p in layer['pkgs'])} |")
    idx += ["", "## Pages", ""]
    for file, title, _, about in PAGES:
        idx.append(f"- [{title}]({file}): {about}")
    idx += ["- [The web app](frontend.md): one file per screen.", "- [Tests](tests.md): what each test file covers.",
            "", "## Journeys through the code", ""]
    for j in guide["journeys"]:
        idx += [f"### {j['name']}", "", j["intro"], ""]
        for n, (mid, fn, text) in enumerate(j["steps"], 1):
            where = (f"[`{mid.removeprefix('atlas.')}`]({page_of(by_path[mid])}#{anchor(mid)})" if mid in by_path
                     else f"[`{mid.removeprefix('frontend/public/')}`](../../{mid})")
            idx.append(f"{n}. {where}{f' `{fn}`' if fn else ''}: {text}")
        idx.append("")
    idx += ["## Rules the code keeps", ""]
    for r in guide["rules"]:
        body = r.get("p", "") + ("".join(f"\n   - {x}" for x in r.get("list", [])))
        idx.append(f"- **{r['h']}.** {body}")
    files["README.md"] = "\n".join(idx).rstrip() + "\n"
    return files


# ---------------------------------------------------------------- main
def main() -> int:
    check_only = "--check" in sys.argv
    guide = json.loads((HERE / "guide.json").read_text(encoding="utf-8"))
    mods, front, tests = read_backend(), read_frontend(), read_tests()
    problems = check_guide(guide, mods, front)
    if problems:
        print("guide.json names things the code doesn't have:\n  " + "\n  ".join(problems))
        return 1
    data = {"modules": mods, "frontend": front, "tests": tests, "guide": guide}
    outputs = {HERE / "data.js": "// Generated by docs/code-map/build.py from the code and guide.json: don't edit by hand.\n"
               "window.ATLAS_MAP = " + json.dumps(data, ensure_ascii=False, separators=(",", ":")) + ";\n"}
    outputs |= {REF / name: text for name, text in build_reference(guide, mods, front, tests).items()}
    stale = [p for p, text in outputs.items() if not p.exists() or p.read_text(encoding="utf-8") != text]
    if check_only:
        if stale:
            print("out of date (run python docs/code-map/build.py): " + ", ".join(p.name for p in stale))
            return 1
        print("docs match the code")
        return 0
    REF.mkdir(parents=True, exist_ok=True)
    for p, text in outputs.items():
        p.write_text(text, encoding="utf-8", newline="\n")
    print(f"{len(mods)} modules, {sum(len(c['methods']) for m in mods for c in m['classes'])} methods; "
          f"wrote {HERE.relative_to(REPO) / 'data.js'} and {len(outputs) - 1} pages in {REF.relative_to(REPO)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
