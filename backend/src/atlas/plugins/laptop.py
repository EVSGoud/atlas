"""Laptop control: files, apps, clipboard and system status on the machine Atlas runs on.

Local mode only; enable with ATLAS_PLUGINS=["atlas.plugins.laptop"]. File tools stay inside
ATLAS_LAPTOP_ROOT (default: your home folder) and never touch hidden folders, AppData or
Atlas's own data folder (the keys live there). "Delete" moves to Atlas's trash so it can be
undone; deleting and closing apps are destructive, so every plan has to ask you first.
"""
from __future__ import annotations

import asyncio
import csv
import fnmatch
import io
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Any

from atlas.domain.models import Risk, SagaSpec, SagaType
from atlas.infra.adapters.native import NativeRegistry, ToolError
from atlas.infra.system import battery

WIN, MAC = sys.platform == "win32", sys.platform == "darwin"
BLOCKED_DIRS = {"appdata", "node_modules", "$recycle.bin"}     # plus every hidden (dot) folder
PROTECTED_APPS = {"explorer", "csrss", "winlogon", "wininit", "lsass", "services", "svchost", "smss",
                  "dwm", "system", "python", "pythonw", "atlas", "code", "finder", "loginwindow", "systemd"}
# files the OS would run or a browser would execute: Atlas never opens or writes these (a planted instruction
# could otherwise chain write_file and open into running code). Anything else opens in its usual app.
RUNNABLE = {".exe", ".com", ".bat", ".cmd", ".scr", ".pif", ".cpl", ".msi", ".msp", ".msc", ".dll", ".ps1", ".psm1",
            ".vbs", ".vbe", ".js", ".jse", ".mjs", ".wsf", ".wsh", ".hta", ".lnk", ".url", ".scf", ".inf", ".reg",
            ".application", ".appref-ms", ".settingcontent-ms", ".jar", ".py", ".pyw", ".sh", ".bash", ".command",
            ".app", ".desktop", ".appimage", ".deb", ".rpm", ".pkg", ".dmg", ".html", ".htm", ".xhtml", ".mht",
            ".mhtml", ".svg", ".xml", ".xsl", ".webloc"}
APP_NAME = re.compile(r"^[A-Za-z0-9][\w +-]{0,63}(\.exe)?$", re.I)
MAX_READ, MAX_LIST, MAX_FOUND, MAX_DIRS_WALKED = 20_000, 200, 50, 20_000


def _runnable(p: Path) -> bool:
    """Windows ignores trailing dots and spaces, and a colon starts an alternate stream: `a.bat.` and `a.bat:x` run too."""
    name = p.name.split(":")[0].rstrip(" .").lower()
    if Path(name).suffix in RUNNABLE:
        return True
    return not WIN and p.is_file() and os.access(p, os.X_OK)


class Sandbox:
    """Resolves user/model-supplied paths and refuses anything outside the allowed area."""

    def __init__(self, root: Path, data_dir: Path) -> None:
        self.root, self.data_dir = root.expanduser().resolve(), data_dir.expanduser().resolve()
        self.trash = self.data_dir / "trash"

    def path(self, raw: str, *, must_exist: bool = True) -> Path:
        p = Path(os.path.expandvars(raw.strip())).expanduser()
        p = (p if p.is_absolute() else self.root / p).resolve()
        if p.is_relative_to(self.data_dir):
            raise ToolError("Atlas's own data folder is off limits", 403)
        if not p.is_relative_to(self.root):
            raise ToolError(f"{raw} is outside the folder Atlas may use ({self.root})", 403)
        if any(self.blocked(part) for part in p.relative_to(self.root).parts):
            raise ToolError("hidden and system folders are off limits", 403)
        if must_exist and not p.exists():
            raise ToolError(f"{raw} does not exist", 404)
        return p

    def movable(self, raw: str) -> Path:
        p = self.path(raw)
        if p == self.root:
            raise ToolError("cannot move or delete the root folder", 403)
        return p

    @staticmethod
    def blocked(name: str) -> bool:
        return name.startswith(".") or name.lower() in BLOCKED_DIRS


async def _run(cmd: list[str], stdin: str | None = None) -> str:
    def go() -> subprocess.CompletedProcess[str]:
        return subprocess.run(cmd, input=stdin, capture_output=True, text=True, encoding="utf-8",  # noqa: S603  fixed argv, no shell; tools validate inputs
                              errors="replace", timeout=15)
    try:
        r = await asyncio.to_thread(go)
    except FileNotFoundError as e:
        raise ToolError(f"{cmd[0]} is not available on this system", 501) from e
    except subprocess.TimeoutExpired as e:
        raise ToolError(f"{cmd[0]} timed out", 504) from e
    if r.returncode != 0:
        raise ToolError((r.stderr or r.stdout).strip()[:300] or f"{cmd[0]} failed", 500)
    return r.stdout


def _ps(script: str) -> list[str]:
    utf8 = "[Console]::InputEncoding=[Console]::OutputEncoding=[Text.Encoding]::UTF8;"
    return ["powershell", "-NoProfile", "-NonInteractive", "-Command", utf8 + script]


def _entry(p: Path) -> dict[str, Any]:
    st = p.stat()
    return {"name": p.name, "path": str(p), "type": "folder" if p.is_dir() else "file",
            "size_kb": round(st.st_size / 1024, 1), "modified": time.strftime("%Y-%m-%d %H:%M",
                                                                             time.localtime(st.st_mtime))}


def register(container) -> Sandbox:  # type: ignore[no-untyped-def]
    st = container.settings
    if st.mode != "local":
        raise RuntimeError("atlas.plugins.laptop controls the machine Atlas runs on; it only loads in local mode")
    box = Sandbox(st.laptop_root or Path.home(), st.data_dir)
    register_tools(container.natives, box)
    return box


def register_tools(reg: NativeRegistry, box: Sandbox) -> None:
    app = "laptop"

    # ------------------------------------------------------------------ status
    @reg.tool(app, "system_info", "Battery, disk space, OS and the current time on this laptop.",
              capabilities=["laptop status"], idempotent=True,
              example_queries=["how much battery do I have", "how much disk space is left", "what time is it"])
    async def system_info():
        disk = shutil.disk_usage(box.root)
        return {"os": platform.platform(), "computer": platform.node(), "cpus": os.cpu_count(),
                "disk_free_gb": round(disk.free / 1e9, 1), "disk_total_gb": round(disk.total / 1e9, 1),
                "battery": battery(), "local_time": time.strftime("%Y-%m-%d %H:%M")}

    # ------------------------------------------------------------------ files (read)
    @reg.tool(app, "list_files", "List the files and folders in a folder (relative paths start at the home folder).",
              capabilities=["list files"], idempotent=True,
              example_queries=["what's in my Downloads folder", "show my desktop files"])
    async def list_files(path: str = ".", pattern: str = "*"):
        d = box.path(path)
        if not d.is_dir():
            raise ToolError(f"{path} is not a folder", 400)
        kids = sorted((k for k in d.iterdir() if not box.blocked(k.name) and fnmatch.fnmatch(k.name.lower(),
                                                                                             pattern.lower())),
                      key=lambda k: (not k.is_dir(), k.name.lower()))
        return {"path": str(d), "entries": [_entry(k) for k in kids[:MAX_LIST]], "truncated": len(kids) > MAX_LIST}

    @reg.tool(app, "read_file", "Read a text file (first 20,000 characters).",
              capabilities=["read file"], idempotent=True,
              example_queries=["read my notes.txt", "what does the todo file say"])
    async def read_file(path: str):
        p = box.path(path)
        if not p.is_file():
            raise ToolError(f"{path} is not a file", 400)
        raw = p.read_bytes()[: MAX_READ * 4]
        if b"\0" in raw[:4096]:
            raise ToolError(f"{path} is not a text file", 415)
        text = raw.decode("utf-8", errors="replace")
        return {"path": str(p), "text": text[:MAX_READ], "truncated": len(text) > MAX_READ}

    @reg.tool(app, "find_files", "Find files by name (part of the name, or a pattern like *.pdf).",
              capabilities=["find files"], idempotent=True, postconditions=["nonempty:matches"],
              example_queries=["where is my resume", "find the pdf invoices", "locate budget.xlsx"])
    async def find_files(query: str, under: str = "."):
        start, q = box.path(under), query.lower().strip()
        if not q:
            raise ToolError("query is empty", 400)
        wild = any(ch in q for ch in "*?[")

        def walk() -> list[dict[str, Any]]:
            found: list[dict[str, Any]] = []
            for walked, (dirpath, dirs, files) in enumerate(os.walk(start)):
                dirs[:] = [d for d in dirs if not box.blocked(d)]
                for f in files:
                    if fnmatch.fnmatch(f.lower(), q) if wild else q in f.lower():
                        found.append(_entry(Path(dirpath) / f))
                        if len(found) >= MAX_FOUND:
                            return found
                if walked >= MAX_DIRS_WALKED:
                    break
            return found
        return {"matches": await asyncio.to_thread(walk)}

    # ------------------------------------------------------------------ files (change, all undoable)
    @reg.tool(app, "create_folder", "Create a new folder.", capabilities=["create folder"], risk=Risk.WRITE,
              example_queries=["make a folder called Receipts"],
              saga=SagaSpec(type=SagaType.COMPENSATABLE, compensate_tool="laptop__remove_empty_folder",
                            compensate_args={"path": "${output.path}", "created": "${output.created}"}))
    async def create_folder(path: str):
        p = box.path(path, must_exist=False)
        existed = p.exists()
        if existed and not p.is_dir():
            raise ToolError(f"{path} exists and is a file", 409)
        p.mkdir(parents=False, exist_ok=True)
        return {"path": str(p), "created": not existed}

    @reg.tool(app, "remove_empty_folder", "Remove a folder, only if it is empty.",
              capabilities=["remove empty folder"], risk=Risk.WRITE)
    async def remove_empty_folder(path: str, created: bool = True):
        p = box.movable(path)
        if created:                                        # undoing create_folder of a folder that already existed
            try:
                p.rmdir()
            except OSError as e:
                raise ToolError(f"{path} is not empty", 409) from e
        return {"removed": str(p) if created else None}

    @reg.tool(app, "write_file", "Create a new text file (never overwrites an existing file).",
              capabilities=["write new file"], risk=Risk.WRITE,
              example_queries=["save these notes to a file", "write a todo list to todo.txt"],
              saga=SagaSpec(type=SagaType.COMPENSATABLE, compensate_tool="laptop__move_to_trash",
                            compensate_args={"path": "${output.path}"}))
    async def write_file(path: str, text: str):
        p = box.path(path, must_exist=False)
        if _runnable(p):
            raise ToolError(f"Atlas doesn't create {p.suffix} files: they can run code", 403)
        if p.exists():
            raise ToolError(f"{path} already exists", 409)
        if not p.parent.is_dir():
            raise ToolError(f"folder {p.parent} does not exist", 404)
        p.write_text(text, encoding="utf-8")
        return {"path": str(p), "chars": len(text)}

    @reg.tool(app, "move", "Move or rename a file or folder (never overwrites). dst may be an existing folder.",
              capabilities=["move or rename file"], risk=Risk.WRITE,
              example_queries=["move the invoice to my Documents", "rename report.docx to report-final.docx"],
              saga=SagaSpec(type=SagaType.COMPENSATABLE, compensate_tool="laptop__move",
                            compensate_args={"src": "${output.dst}", "dst": "${output.src}"}))
    async def move(src: str, dst: str):
        s = box.movable(src)
        d = box.path(dst, must_exist=False)
        if d.is_dir():
            d = d / s.name
        if d.exists():
            raise ToolError(f"{d} already exists", 409)
        if not d.parent.is_dir():
            raise ToolError(f"folder {d.parent} does not exist", 404)
        shutil.move(str(s), str(d))
        return {"src": str(s), "dst": str(d)}

    @reg.tool(app, "copy", "Copy a file or folder (never overwrites). dst may be an existing folder.",
              capabilities=["copy file"], risk=Risk.WRITE, example_queries=["make a backup copy of thesis.docx"],
              saga=SagaSpec(type=SagaType.COMPENSATABLE, compensate_tool="laptop__move_to_trash",
                            compensate_args={"path": "${output.dst}"}))
    async def copy(src: str, dst: str):
        s = box.path(src)
        d = box.path(dst, must_exist=False)
        if d.is_dir():
            d = d / s.name
        if d.exists():
            raise ToolError(f"{d} already exists", 409)
        await asyncio.to_thread(shutil.copytree if s.is_dir() else shutil.copy2, str(s), str(d))
        return {"src": str(s), "dst": str(d)}

    @reg.tool(app, "move_to_trash", "Delete a file or folder by moving it to Atlas's trash (can be restored).",
              capabilities=["delete file"], risk=Risk.DESTRUCTIVE,
              example_queries=["delete the old screenshots", "remove draft.txt"],
              saga=SagaSpec(type=SagaType.COMPENSATABLE, compensate_tool="laptop__restore_from_trash",
                            compensate_args={"trash_id": "${output.trash_id}"}))
    async def move_to_trash(path: str):
        p = box.movable(path)
        tid = time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:8]
        slot = box.trash / tid
        slot.mkdir(parents=True)
        (slot / "meta.json").write_text(json.dumps({"original": str(p), "name": p.name}))
        shutil.move(str(p), str(slot / p.name))
        return {"trash_id": tid, "original": str(p)}

    @reg.tool(app, "restore_from_trash", "Put a file deleted by Atlas back where it was.",
              capabilities=["restore deleted file"], risk=Risk.WRITE)
    async def restore_from_trash(trash_id: str):
        if not re.fullmatch(r"[\w-]{1,64}", trash_id) or not (box.trash / trash_id / "meta.json").is_file():
            raise ToolError(f"nothing in the trash with id {trash_id}", 404)
        slot = box.trash / trash_id
        meta = json.loads((slot / "meta.json").read_text())
        original = box.path(meta["original"], must_exist=False)
        if original.exists():
            raise ToolError(f"{original} exists again; not overwriting it", 409)
        shutil.move(str(slot / meta["name"]), str(original))
        shutil.rmtree(slot)
        return {"restored": str(original)}

    # ------------------------------------------------------------------ apps
    @reg.tool(app, "open", "Open a file or folder with its default app, a web page (http/https), or an app by name.",
              capabilities=["open file or app"], risk=Risk.WRITE, egress=True,
              example_queries=["open my resume", "open youtube.com", "launch notepad", "open the Downloads folder"])
    async def open_(target: str):
        t = target.strip()
        if re.match(r"^https?://", t, re.I):
            kind, what = "web page", t
        elif re.match(r"^[a-z][\w+.-]*:", t, re.I) and not re.match(r"^[a-z]:[\\/]", t, re.I):
            raise ToolError("only http and https links can be opened", 400)
        elif "/" in t or "\\" in t or (box.root / t).exists():
            kind, what = "file", str(box.path(t))
            if _runnable(Path(what)):
                raise ToolError(f"Atlas won't open {Path(what).name}: it could run code. Open it yourself if you trust it.", 403)
        elif APP_NAME.match(t):
            kind, what = "app", t
        else:
            raise ToolError(f"don't know how to open {target!r}", 400)
        try:
            if WIN:
                await asyncio.to_thread(os.startfile, what)              # type: ignore[attr-defined]
            elif MAC:
                await _run(["open", "-a", what] if kind == "app" else ["open", what])
            else:
                argv = [what] if kind == "app" else ["xdg-open", what]
                await asyncio.to_thread(subprocess.Popen, argv,  # noqa: S603  validated app name or sandboxed path
                                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError as e:
            raise ToolError(f"could not open {target}: {e.strerror or e}", 404) from e
        return {"opened": what, "kind": kind}

    @reg.tool(app, "running_apps", "List running programs, biggest memory users first.",
              capabilities=["list running apps"], idempotent=True,
              example_queries=["what's using my memory", "is spotify running", "which apps are open"])
    async def running_apps():
        usage: dict[str, dict[str, Any]] = {}
        if WIN:
            for row in csv.reader(io.StringIO(await _run(["tasklist", "/fo", "csv", "/nh"]))):
                if len(row) >= 5:
                    mb = int(re.sub(r"\D", "", row[4]) or 0) / 1024
                    u = usage.setdefault(row[0], {"name": row[0], "processes": 0, "memory_mb": 0.0})
                    u["processes"] += 1
                    u["memory_mb"] += mb
        else:
            for line in (await _run(["ps", "-axo", "rss=,comm="])).splitlines():
                rss, _, comm = line.strip().partition(" ")
                name = Path(comm.strip()).name
                u = usage.setdefault(name, {"name": name, "processes": 0, "memory_mb": 0.0})
                u["processes"] += 1
                u["memory_mb"] += int(rss or 0) / 1024
        top = sorted(usage.values(), key=lambda u: -u["memory_mb"])[:40]
        return {"apps": [{**u, "memory_mb": round(u["memory_mb"])} for u in top]}

    @reg.tool(app, "close_app", "Ask a running app to close (like clicking its X; unsaved work may prompt).",
              capabilities=["close app"], risk=Risk.DESTRUCTIVE, saga=SagaSpec(type=SagaType.PIVOT),
              example_queries=["close chrome", "quit spotify"])
    async def close_app(name: str):
        n = name.strip()
        if not APP_NAME.match(n):
            raise ToolError(f"{name!r} is not an app name", 400)
        base = n.lower().removesuffix(".exe")
        if base in PROTECTED_APPS:
            raise ToolError(f"{n} is part of the system or of Atlas; not closing it", 403)
        if WIN:
            try:
                await _run(["taskkill", "/im", base + ".exe"])
            except ToolError as e:
                raise ToolError(f"{n} is not running or would not close: {e}", 404) from e
        elif MAC:
            await _run(["osascript", "-e", f'quit app "{n}"'])
        else:
            await _run(["pkill", "-x", n])
        return {"closed": n}

    @reg.tool(app, "lock_screen", "Lock the screen.", capabilities=["lock screen"], risk=Risk.WRITE,
              example_queries=["lock my laptop"])
    async def lock_screen():
        if WIN:
            await _run(["rundll32.exe", "user32.dll,LockWorkStation"])
        elif MAC:
            await _run(["pmset", "displaysleepnow"])
        else:
            await _run(["loginctl", "lock-session"])
        return {"locked": True}

    # ------------------------------------------------------------------ clipboard
    @reg.tool(app, "get_clipboard", "Read the text currently on the clipboard.", capabilities=["read clipboard"],
              idempotent=True, example_queries=["what did I just copy", "summarise what's on my clipboard"])
    async def get_clipboard():
        if WIN:
            text = await _run(_ps("Get-Clipboard -Raw"))
        elif MAC:
            text = await _run(["pbpaste"])
        else:
            text = await _run(["xclip", "-selection", "clipboard", "-o"])
        text = text.removesuffix("\n") if WIN else text            # PowerShell ends its output with a newline
        return {"text": text[:MAX_READ], "truncated": len(text) > MAX_READ}

    @reg.tool(app, "set_clipboard", "Put text on the clipboard so the user can paste it.",
              capabilities=["copy to clipboard"], risk=Risk.WRITE,
              example_queries=["copy this to my clipboard"],
              saga=SagaSpec(type=SagaType.COMPENSATABLE, backup_tool="laptop__get_clipboard",
                            compensate_tool="laptop__set_clipboard", compensate_args={"text": "${backup.text}"}))
    async def set_clipboard(text: str):
        if WIN and not text:                                       # Set-Clipboard rejects empty text
            await _run(_ps("Add-Type -AssemblyName System.Windows.Forms; [Windows.Forms.Clipboard]::Clear()"))
        elif WIN:
            await _run(_ps("Set-Clipboard -Value ([Console]::In.ReadToEnd())"), stdin=text)
        elif MAC:
            await _run(["pbcopy"], stdin=text)
        else:
            await _run(["xclip", "-selection", "clipboard"], stdin=text)
        return {"chars": len(text)}
