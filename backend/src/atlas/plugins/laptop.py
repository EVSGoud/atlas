"""Laptop control: files, apps, clipboard and system status on the machine Atlas runs on.

Local mode only; enable with ATLAS_PLUGINS=["atlas.plugins.laptop"]. File tools stay inside
ATLAS_LAPTOP_ROOT (default: your home folder) and never touch hidden folders, AppData or
Atlas's own data folder (the keys live there). "Delete" moves to Atlas's trash so it can be
undone; deleting and closing apps are destructive, so every plan has to ask you first.

Each tool is described the way the planner model sees it (services/menu.py): what it does,
when to use it and when another tool fits better, every argument, and every field it returns.
Annotations are evaluated when each tool is defined (no `from __future__ import annotations`), so
argument descriptions can name the configured Atlas folder.
"""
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
from typing import Annotated, Any

from atlas.domain.models import Risk, SagaSpec, SagaType
from atlas.infra.adapters.native import NativeRegistry, ToolError, arg, items, returns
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
# the folders Windows lets a person move (OneDrive moves Desktop and Documents): name -> its entry in the registry
MOVABLE = {"desktop": "Desktop", "documents": "Personal", "downloads": "{374DE290-123F-4565-9164-39C4925E467B}",
           "pictures": "My Pictures", "music": "My Music", "videos": "My Video"}
APP_NAME = re.compile(r"^[A-Za-z0-9][\w +-]{0,63}(\.exe)?$", re.I)
MAX_READ, MAX_LIST, MAX_FOUND, MAX_DIRS_WALKED = 20_000, 200, 50, 20_000
MAX_CANDIDATES = 5_000         # matches gathered before ranking; a one-letter query can match everything
ENTRY = items(name="string", path="string", type="string", size_kb="number", modified="string")


def _words(text: str) -> str:
    """Spaces, underscores, dashes and dots all read as a gap between words: "patent_application-draft" and
    "patent application draft" are the same words."""
    return " ".join(re.split(r"[\W_]+", text.lower())).strip()


def _has_word(name: str, word: str) -> bool:
    """A word of the query is in the name, or its singular is ("drafts" finds "draft")."""
    return word in name or (len(word) > 3 and word.endswith("s") and word[:-1] in name)


def _name_matches(name: str, query: str) -> bool:
    """Part of the name as typed, or every word of the query somewhere in the name, in any order. A query with an
    extension ("109.pdf") is a file name: only that, as typed."""
    if query in name.lower():
        return True
    words, n = _words(query).split(), _words(name)
    if len(words) < 2 or re.search(r"\.[a-z0-9]{1,5}$", query):
        return False
    return all(_has_word(n, w) for w in words)


def _closeness(name: str, query: str) -> int:
    """0 for the exact name, 1 for the name without its extension, 2 when it starts with the query, 3 when it has the
    query's words in order, 4 when it has them in some other order."""
    n, q = name.lower(), query
    if n == q:
        return 0
    stem = n.rsplit(".", 1)[0]
    if stem == q or _words(stem) == _words(q):
        return 1
    if n.startswith(q) or _words(n).startswith(_words(q)):
        return 2
    return 3 if q in n or _words(q) in _words(n) else 4


def _runnable(p: Path) -> bool:
    """Windows ignores trailing dots and spaces, and a colon starts an alternate stream: `a.bat.` and `a.bat:x` run too."""
    name = p.name.split(":")[0].rstrip(" .").lower()
    if Path(name).suffix in RUNNABLE:
        return True
    return not WIN and p.is_file() and os.access(p, os.X_OK)


XDG = {"desktop": "XDG_DESKTOP_DIR", "documents": "XDG_DOCUMENTS_DIR", "downloads": "XDG_DOWNLOAD_DIR",
       "pictures": "XDG_PICTURES_DIR", "music": "XDG_MUSIC_DIR", "videos": "XDG_VIDEOS_DIR"}


def xdg_folders(text: str, home: Path) -> dict[str, Path]:
    """Linux: the lines of ~/.config/user-dirs.dirs (`XDG_DESKTOP_DIR="$HOME/Escritorio"`): a desktop can be renamed."""
    values: dict[str, str] = {}
    for line in text.splitlines():
        m = re.match(r'\s*(XDG_[A-Z]+_DIR)\s*=\s*"?([^"]*)"?\s*$', line)
        if m:
            values[m.group(1)] = m.group(2).replace("$HOME", str(home))
    return {name: Path(values[key]) for name, key in XDG.items() if values.get(key, "").startswith(("/", str(home)))}


def known_folders() -> dict[str, Path]:
    """Where this person's Desktop, Documents, ... really are, on whatever computer this is. Windows lets them be
    moved, and OneDrive does it by default: "Desktop" is then not a folder of the home folder at all. Linux can rename
    them. macOS keeps them in the home folder (iCloud makes them links there), so there's nothing to look up."""
    if sys.platform.startswith("linux"):
        config = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
        try:
            return xdg_folders((config / "user-dirs.dirs").read_text(encoding="utf-8"), Path.home())
        except OSError:
            return {}
    if sys.platform != "win32":
        return {}
    import winreg
    found: dict[str, Path] = {}
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders") as key:
            for name, entry in MOVABLE.items():
                try:
                    found[name] = Path(os.path.expandvars(str(winreg.QueryValueEx(key, entry)[0])))
                except OSError:
                    continue
    except OSError:
        return {}
    return found


class Sandbox:
    """Resolves user/model-supplied paths and refuses anything outside the allowed area."""

    def __init__(self, root: Path, data_dir: Path, known: dict[str, Path] | None = None) -> None:
        self.root, self.data_dir = root.expanduser().resolve(), data_dir.expanduser().resolve()
        self.trash = self.data_dir / "trash"
        self.layout = self._layout(known_folders() if known is None else known)

    def _layout(self, known: dict[str, Path]) -> dict[str, str]:
        """Standard folders that live somewhere other than `<root>/<Name>` on this computer (OneDrive moves Desktop and
        Documents), as a path relative to the root. Told to the model, never applied behind its back: a path is
        used exactly as written, so what the model believes and what happens are the same thing."""
        out: dict[str, str] = {}
        for name, real in known.items():
            try:
                real = real.resolve()
                rel = real.relative_to(self.root)
            except (OSError, ValueError):
                continue                              # not inside the allowed folder: not reachable anyway
            if real.is_dir() and rel.parts and rel.as_posix().lower() != name:
                out[name.capitalize()] = rel.as_posix()
        return out

    def hint(self, p: Path) -> str:
        """For a path that wasn't found: where this computer keeps the standard folder it starts with, if elsewhere."""
        try:
            first = p.relative_to(self.root).parts[0]
        except (ValueError, IndexError):
            return ""
        real = self.layout.get(first.capitalize())
        return f". On this computer {first.capitalize()} is at {real}" if real and not (self.root / first).exists() else ""

    def path(self, raw: str, *, must_exist: bool = True) -> Path:
        """A path the laptop tools may use: inside the root folder, never Atlas's data folder, hidden folders or
        AppData. ToolError otherwise."""
        p = Path(os.path.expandvars(raw.strip())).expanduser()
        p = (p if p.is_absolute() else self.root / p).resolve()
        if p.is_relative_to(self.data_dir):
            raise ToolError("Atlas's own data folder is off limits", 403)
        if not p.is_relative_to(self.root):
            raise ToolError(f"{raw} is outside the folder Atlas may use ({self.root})", 403)
        if any(self.blocked(part) for part in p.relative_to(self.root).parts):
            raise ToolError("hidden and system folders are off limits", 403)
        if must_exist and not p.exists():
            raise ToolError(f"{raw} does not exist{self.hint(p)}", 404)
        return p

    def movable(self, raw: str) -> Path:
        """A path that may be moved or deleted: allowed, and not the root folder itself."""
        p = self.path(raw)
        if p == self.root:
            raise ToolError("cannot move or delete the root folder", 403)
        return p

    @staticmethod
    def blocked(name: str) -> bool:
        """Whether a folder name is off limits (hidden, or a system folder like AppData)."""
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
    """The plugin's entry point: the laptop tools, in local mode only, kept inside the root folder."""
    st = container.settings
    if st.mode != "local":
        raise RuntimeError("atlas.plugins.laptop controls the machine Atlas runs on; it only loads in local mode")
    box = Sandbox(st.laptop_root or Path.home(), st.data_dir)
    register_tools(container.natives, box)
    return box


def register_tools(reg: NativeRegistry, box: Sandbox) -> None:
    """Register the laptop tools: files and folders, apps, the clipboard and system status."""
    app = "laptop"
    # described by name, never by its full path: that path holds the person's user name, and goes to the model
    root = "your home folder" if box.root == Path.home().resolve() else f"the folder named {box.root.name}"
    # short on purpose: the planner's menu cuts an argument's description at 160 characters (services/menu.py)
    where = "; ".join(f"{n}={r}" for n, r in box.layout.items())        # e.g. "Desktop=OneDrive/Desktop"
    rel = "A path in the Atlas folder, relative or absolute" + (f". Here {where}" if where else "")
    Rel = Annotated[str, arg(rel)]

    # ------------------------------------------------------------------ status
    @reg.tool(
        app, "system_info",
        "Reports facts about this laptop right now: free and total disk space in GB (for the drive the Atlas "
        "folder is on), battery level and whether it's plugged in, the operating system, the number of CPUs and "
        "the local date and time. Use it for any question about storage, free space, battery or the time. It "
        "doesn't list files or measure folder sizes; use 'list files in a folder' to see what's in a folder.",
        capabilities=["check free disk space", "check battery", "current date and time", "laptop status"],
        idempotent=True,
        example_queries=["how much space is left on this computer", "how much battery do I have",
                         "is my laptop charging", "is my disk full", "what time is it"],
        input_examples=[{}],
        expected_output=returns(
            disk_free_gb=("number", "free space on the drive, in GB"),
            disk_total_gb=("number", "size of the drive, in GB"),
            battery=(["object", "null"], "percent, plugged_in, minutes_left; null on a computer without a battery"),
            os=("string", "operating system and version"), computer=("string", "this computer's name"),
            cpus=("integer", "number of CPU cores"), local_time=("string", "YYYY-MM-DD HH:MM")))
    async def system_info():
        disk = shutil.disk_usage(box.root)
        return {"os": platform.platform(), "computer": platform.node(), "cpus": os.cpu_count(),
                "disk_free_gb": round(disk.free / 1e9, 1), "disk_total_gb": round(disk.total / 1e9, 1),
                "battery": battery(), "local_time": time.strftime("%Y-%m-%d %H:%M")}

    # ------------------------------------------------------------------ files (read)
    @reg.tool(
        app, "list_files",
        f"Lists the files and folders directly inside one folder (not its subfolders), folders first, with size "
        f"and last-modified time. Paths are relative to the Atlas folder, {root}; '.' is that folder itself. "
        f"Use it to see what a folder holds. To search everywhere by name use 'find files by name'; to search by "
        f"what's inside files use 'search my files by content'.",
        capabilities=["list files in a folder", "show folder contents"], idempotent=True,
        example_queries=["what's in my Downloads folder", "show my desktop files", "list the files here"],
        input_examples=[{"path": "."}, {"path": "Downloads", "pattern": "*.pdf"}],
        expected_output=returns(path=("string", "the folder listed"),
                                entries=("array", f"up to {MAX_LIST} entries", ENTRY),
                                truncated=("boolean", f"true when the folder has more than {MAX_LIST} entries")))
    async def list_files(path: Rel = ".",
                         pattern: Annotated[str, arg("Only names matching this glob, e.g. *.pdf")] = "*"):
        d = box.path(path)
        if not d.is_dir():
            raise ToolError(f"{path} is not a folder", 400)
        kids = sorted((k for k in d.iterdir() if not box.blocked(k.name) and fnmatch.fnmatch(k.name.lower(),
                                                                                             pattern.lower())),
                      key=lambda k: (not k.is_dir(), k.name.lower()))
        return {"path": str(d), "entries": [_entry(k) for k in kids[:MAX_LIST]], "truncated": len(kids) > MAX_LIST}

    @reg.tool(
        app, "read_file",
        f"Reads a plain-text file (txt, md, csv, json, code…) and returns its text, up to the first "
        f"{MAX_READ:,} characters. Use it after finding a file to answer a question about what it says. It "
        f"can't read binary files such as PDFs, Word documents or images; 'search my files by content' finds "
        f"and quotes those.",
        capabilities=["read a text file", "read file"], idempotent=True,
        example_queries=["read my notes.txt", "what does the todo file say", "show me the contents of report.md"],
        input_examples=[{"path": "todo.md"}],
        expected_output=returns(path=("string", "the file read"), text=("string", "its text"),
                                truncated=("boolean", f"true when the file is longer than {MAX_READ:,} characters")))
    async def read_file(path: Rel):
        p = box.path(path)
        if not p.is_file():
            raise ToolError(f"{path} is not a file", 400)
        raw = p.read_bytes()[: MAX_READ * 4]
        if b"\0" in raw[:4096]:
            raise ToolError(f"{path} is not a text file", 415)
        text = raw.decode("utf-8", errors="replace")
        return {"path": str(p), "text": text[:MAX_READ], "truncated": len(text) > MAX_READ}

    @reg.tool(
        app, "find_files",
        f"Finds files by their NAME anywhere under a folder (subfolders included), matching part of the name "
        f"(case-insensitive), the name's words in any order (spaces, underscores and dashes count alike), or a "
        f"glob like *.pdf; returns up to {MAX_FOUND}, best match first: the exact name, then the name without its "
        f"extension, then names starting with it. Use it when the user names the "
        f"file or its type. When they describe what the file is ABOUT or contains (a lease, a receipt, a photo "
        f"of a dog), use 'search my files by content' instead.",
        capabilities=["find files by name", "find files"], idempotent=True, postconditions=["nonempty:matches"],
        ranked=True,
        example_queries=["where is my resume", "find the pdf invoices", "locate budget.xlsx"],
        input_examples=[{"query": "resume"}, {"query": "*.pdf", "under": "Downloads"}],
        expected_output=returns(matches=("array", f"up to {MAX_FOUND} files", ENTRY)))
    async def find_files(query: Annotated[str, arg("Part of the file name, or a glob like *.pdf",
                                                   examples=["invoice", "*.xlsx"])],
                         under: Annotated[str, arg(f"Folder to search, {rel[0].lower() + rel[1:]}")] = "."):
        start, q = box.path(under), query.lower().strip()
        if not q:
            raise ToolError("query is empty", 400)
        wild = any(ch in q for ch in "*?[")

        def walk() -> list[dict[str, Any]]:
            # "109" should find 109.pdf before 109-agreement.pdf: a plan takes the first match
            found: list[tuple[int, int, Path]] = []
            for walked, (dirpath, dirs, files) in enumerate(os.walk(start)):
                dirs[:] = [d for d in dirs if not box.blocked(d)]
                for f in files:
                    if fnmatch.fnmatch(f.lower(), q) if wild else _name_matches(f, q):
                        found.append((_closeness(f, q), len(found), Path(dirpath) / f))
                if walked >= MAX_DIRS_WALKED or len(found) >= MAX_CANDIDATES:
                    break
            return [{**_entry(p), "score": 4 - c} for c, _, p in sorted(found)[:MAX_FOUND]]
        return {"matches": await asyncio.to_thread(walk)}

    # ------------------------------------------------------------------ files (change, all undoable)
    @reg.tool(
        app, "create_folder",
        "Creates one new folder (its parent folder must already exist). If the folder is already there it's "
        "left as it is. Undo removes it again, but only if Atlas created it and it's still empty.",
        capabilities=["create a folder", "make a new folder"], risk=Risk.WRITE,
        example_queries=["make a folder called Receipts", "create an archive folder"],
        input_examples=[{"path": "archive"}, {"path": "Documents/Receipts"}],
        expected_output=returns(path=("string", "the folder's full path"),
                                created=("boolean", "false when it already existed"),
                                note=("string", "in words: made, or already there and left as it is")),
        saga=SagaSpec(type=SagaType.COMPENSATABLE, compensate_tool="laptop__remove_empty_folder",
                      compensate_args={"path": "${output.path}", "_created": "${output.created}"}))
    async def create_folder(path: Rel):
        p = box.path(path, must_exist=False)
        existed = p.exists()
        if existed and not p.is_dir():
            raise ToolError(f"{path} exists and is a file", 409)
        if not p.parent.is_dir():
            raise ToolError(f"{p.parent.name or p.parent} doesn't exist, so {p.name} can't be made in it: use a folder "
                            f"that exists (list the folders to see them), or make that one first{box.hint(p)}", 404)
        p.mkdir(parents=False, exist_ok=True)
        return {"path": str(p), "created": not existed,
                "note": (f"The folder '{p.name}' already existed, so it was left as it is: nothing more to do."
                         if existed else f"The folder '{p.name}' was created.")}

    @reg.tool(
        app, "remove_empty_folder",
        "Removes a folder, only if it is empty (it refuses otherwise). Use it to tidy up an empty folder. To "
        "delete a folder that has files in it, use 'delete a file or folder', which can be undone.",
        capabilities=["remove an empty folder"], risk=Risk.WRITE,
        example_queries=["remove the empty Temp folder"],
        input_examples=[{"path": "archive"}],
        expected_output=returns(removed=(["string", "null"], "the folder removed")))
    async def remove_empty_folder(path: Rel, _created: bool = True, **legacy: Any):
        created = bool(legacy.get("created", _created))    # undo entries saved before the rename pass `created`
        p = box.movable(path)
        if created:                                        # undoing create_folder of a folder that already existed
            try:
                p.rmdir()
            except OSError as e:
                raise ToolError(f"{path} is not empty", 409) from e
        return {"removed": str(p) if created else None}

    @reg.tool(
        app, "write_file",
        "Creates a NEW text file with the given text. It never overwrites: if the file exists it fails, so pick "
        "a new name. The folder must already exist ('create a folder' first if needed). It won't create files "
        "that can run code (.exe, .bat, .ps1, .py, .html…). Undo moves the file to Atlas's trash.",
        capabilities=["write a new text file", "save text to a file"], risk=Risk.WRITE,
        example_queries=["save these notes to a file", "write a todo list to todo.txt"],
        input_examples=[{"path": "notes/meeting.md", "text": "# Meeting\n- agenda"}],
        expected_output=returns(path=("string", "the new file's full path"), chars=("integer", "characters written")),
        saga=SagaSpec(type=SagaType.COMPENSATABLE, compensate_tool="laptop__move_to_trash",
                      compensate_args={"path": "${output.path}"}))
    async def write_file(path: Annotated[str, arg(f"The new file. {rel}", examples=["notes/todo.txt"])],
                         text: Annotated[str, arg("The full text to write")]):
        p = box.path(path, must_exist=False)
        if _runnable(p):
            raise ToolError(f"Atlas doesn't create {p.suffix} files: they can run code", 403)
        if p.exists():
            raise ToolError(f"{path} already exists", 409)
        if not p.parent.is_dir():
            raise ToolError(f"folder {p.parent} does not exist", 404)
        p.write_text(text, encoding="utf-8")
        return {"path": str(p), "chars": len(text)}

    @reg.tool(
        app, "move",
        "Moves or renames a file or folder. If dst is an existing folder, the item goes inside it with its name "
        "unchanged; otherwise dst is the new path and name. Never overwrites: it fails if the target exists. "
        "Undo moves it back.",
        capabilities=["move or rename a file", "move a file into a folder", "rename a file"], risk=Risk.WRITE,
        example_queries=["move the invoice to my Documents", "rename report.docx to report-final.docx"],
        input_examples=[{"src": "todo.md", "dst": "archive"}, {"src": "report.docx", "dst": "report-final.docx"}],
        expected_output=returns(src=("string", "where it was"), dst=("string", "where it is now")),
        saga=SagaSpec(type=SagaType.COMPENSATABLE, compensate_tool="laptop__move",
                      compensate_args={"src": "${output.dst}", "dst": "${output.src}"}))
    async def move(src: Annotated[str, arg(f"What to move. {rel}")],
                   dst: Annotated[str, arg("An existing folder to move it into, or the new path and name")]):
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

    @reg.tool(
        app, "copy",
        "Copies a file or a whole folder. If dst is an existing folder, the copy goes inside it with the same "
        "name; otherwise dst is the new path and name. Never overwrites. Undo moves the copy to Atlas's trash.",
        capabilities=["copy a file or folder", "make a backup copy"], risk=Risk.WRITE,
        example_queries=["make a backup copy of thesis.docx", "copy the photos folder to Desktop"],
        input_examples=[{"src": "thesis.docx", "dst": "thesis-backup.docx"}],
        expected_output=returns(src=("string", "the original"), dst=("string", "the copy")),
        saga=SagaSpec(type=SagaType.COMPENSATABLE, compensate_tool="laptop__move_to_trash",
                      compensate_args={"path": "${output.dst}"}))
    async def copy(src: Annotated[str, arg(f"What to copy. {rel}")],
                   dst: Annotated[str, arg("An existing folder to copy it into, or the new path and name")]):
        s = box.path(src)
        d = box.path(dst, must_exist=False)
        if d.is_dir():
            d = d / s.name
        if d.exists():
            raise ToolError(f"{d} already exists", 409)
        await asyncio.to_thread(shutil.copytree if s.is_dir() else shutil.copy2, str(s), str(d))
        return {"src": str(s), "dst": str(d)}

    @reg.tool(
        app, "move_to_trash",
        "Deletes a file or folder by moving it to Atlas's own trash, so it can be restored ('restore a deleted "
        "file' with the trash_id this returns, or by undoing the run). Destructive: the user is asked before "
        "it runs.",
        capabilities=["delete a file or folder", "delete file"], risk=Risk.DESTRUCTIVE,
        example_queries=["delete the old screenshots", "remove draft.txt"],
        input_examples=[{"path": "draft.txt"}],
        expected_output=returns(trash_id=("string", "pass to 'restore a deleted file' to bring it back"),
                                original=("string", "where it was")),
        saga=SagaSpec(type=SagaType.COMPENSATABLE, compensate_tool="laptop__restore_from_trash",
                      compensate_args={"trash_id": "${output.trash_id}"}))
    async def move_to_trash(path: Rel):
        p = box.movable(path)
        tid = time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:8]
        slot = box.trash / tid
        slot.mkdir(parents=True)
        (slot / "meta.json").write_text(json.dumps({"original": str(p), "name": p.name}))
        shutil.move(str(p), str(slot / p.name))
        return {"trash_id": tid, "original": str(p)}

    @reg.tool(
        app, "restore_from_trash",
        "Puts back a file or folder that Atlas deleted, at its original place, using the trash_id that "
        "'delete a file or folder' returned. Fails if something new now sits at that place.",
        capabilities=["restore a deleted file"], risk=Risk.WRITE,
        example_queries=["bring back the file you deleted", "restore draft.txt"],
        input_examples=[{"trash_id": "20261109-101500-1a2b3c4d"}],
        expected_output=returns(restored=("string", "where it is again")))
    async def restore_from_trash(trash_id: Annotated[str, arg("The trash_id from 'delete a file or folder'")]):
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
    @reg.tool(
        app, "open",
        "Opens a file or folder in its usual app, or starts an app by its name (e.g. notepad, spotify), for the "
        "user to look at or use. It won't open files that can run code. Use it only when the user asks to open, "
        "show or launch something; to read a file's text yourself use 'read a text file'. For web pages and "
        "links use 'open a web page'. It needs the file's path: when only part of the name is known (\"file 109\", "
        "\"my patent draft\"), find the file by name first and open the path it gives back. The user always sees "
        "what will open and approves it first.",
        capabilities=["open a file or folder", "launch an app", "open file or app"], risk=Risk.WRITE, egress=True,
        confirm="it opens this on your computer",
        example_queries=["open my resume", "launch notepad", "open the Downloads folder"],
        input_examples=[{"target": "Documents/resume.pdf"}, {"target": "notepad"}],
        expected_output=returns(opened=("string", "what was opened"),
                                kind=("string", "file or app", {"enum": ["file", "app"]})))
    async def open_(target: Annotated[str, arg("An app name, or a file or folder path" + (f". Here {where}" if where else ""),
                                               examples=["notes/todo.md", "notepad"])]):
        t = target.strip()
        if re.match(r"^[a-z][\w+.-]*:", t, re.I) and not re.match(r"^[a-z]:[\\/]", t, re.I):
            raise ToolError("that's a link, not a file or app: web pages open with 'open a web page', and other "
                            "kinds of link (mailto:, tel:…) aren't opened", 400)
        if "/" in t or "\\" in t or (box.root / t).exists():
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
            hint = "" if kind == "file" else (" If it's a file, find it by name first and open the path that gives "
                                              "back.")
            raise ToolError(f"could not open {target}: {e.strerror or e}.{hint}", 404) from e
        return {"opened": what, "kind": kind}

    @reg.tool(
        app, "open_link",
        "Opens a web page (an http or https address) in the user's browser. Use it only when the user asks to "
        "open or visit a site or link. The user always sees the exact address and approves it first, because "
        "opening a link sends a request to that site. Other kinds of link (mailto:, tel:, file:…) can't be opened.",
        capabilities=["open a web page", "open a link", "visit a website"], risk=Risk.WRITE, egress=True,
        confirm="it opens this address in your browser",
        example_queries=["open youtube.com", "go to the bank's website", "open this link"],
        input_examples=[{"url": "https://www.youtube.com"}],
        expected_output=returns(opened=("string", "the address opened")))
    async def open_link(url: Annotated[str, arg("The full web address, starting with https:// (or http://)",
                                                pattern=r"^https?://", examples=["https://www.youtube.com"])]):
        u = url.strip()
        if not re.match(r"^https?://[^\s]+$", u, re.I):
            raise ToolError("only http and https addresses can be opened", 400)
        try:
            if WIN:
                await asyncio.to_thread(os.startfile, u)                 # type: ignore[attr-defined]
            elif MAC:
                await _run(["open", u])
            else:
                await asyncio.to_thread(subprocess.Popen, ["xdg-open", u],  # noqa: S603  validated http(s) address
                                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError as e:
            raise ToolError(f"could not open {u}: {e.strerror or e}", 404) from e
        return {"opened": u}

    @reg.tool(
        app, "running_apps",
        "Lists the programs running right now, biggest memory users first (top 40), with how many processes "
        "each has and their memory in MB. Use it to see what's open or what's slowing the laptop down, or to get "
        "an app's exact name before closing it.",
        capabilities=["list running apps", "check memory usage"], idempotent=True,
        example_queries=["what's using my memory", "is spotify running", "which apps are open"],
        input_examples=[{}],
        expected_output=returns(apps=("array", "biggest memory users first",
                                      items(name="string", processes="integer", memory_mb="integer"))))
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

    @reg.tool(
        app, "close_app",
        "Asks a running app to close, like clicking its X (the app may prompt to save unsaved work). Use the "
        "app's name as 'list running apps' shows it. It refuses system programs and Atlas itself. Destructive "
        "and can't be undone: the user is asked before it runs.",
        capabilities=["close an app", "quit an app"], risk=Risk.DESTRUCTIVE, saga=SagaSpec(type=SagaType.PIVOT),
        example_queries=["close chrome", "quit spotify"],
        input_examples=[{"name": "chrome"}],
        expected_output=returns(closed=("string", "the app closed")))
    async def close_app(name: Annotated[str, arg("The app's name, e.g. chrome or spotify (.exe optional)")]):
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

    @reg.tool(
        app, "lock_screen",
        "Locks the screen right away; the user signs in again to continue. Nothing is closed or lost.",
        capabilities=["lock the screen"], risk=Risk.WRITE,
        example_queries=["lock my laptop", "lock the screen"], input_examples=[{}],
        expected_output=returns(locked=("boolean", "true once locked")))
    async def lock_screen():
        if WIN:
            await _run(["rundll32.exe", "user32.dll,LockWorkStation"])
        elif MAC:
            await _run(["pmset", "displaysleepnow"])
        else:
            await _run(["loginctl", "lock-session"])
        return {"locked": True}

    # ------------------------------------------------------------------ clipboard
    @reg.tool(
        app, "get_clipboard",
        f"Reads the text the user last copied (the clipboard), up to {MAX_READ:,} characters. Use it when they "
        f"refer to something they just copied. Images on the clipboard aren't read.",
        capabilities=["read the clipboard", "read clipboard"], idempotent=True,
        example_queries=["what did I just copy", "summarise what's on my clipboard"], input_examples=[{}],
        expected_output=returns(text=("string", "the clipboard's text"),
                                truncated=("boolean", f"true when longer than {MAX_READ:,} characters")))
    async def get_clipboard():
        if WIN:
            text = await _run(_ps("Get-Clipboard -Raw"))
        elif MAC:
            text = await _run(["pbpaste"])
        else:
            text = await _run(["xclip", "-selection", "clipboard", "-o"])
        text = text.removesuffix("\n") if WIN else text            # PowerShell ends its output with a newline
        return {"text": text[:MAX_READ], "truncated": len(text) > MAX_READ}

    @reg.tool(
        app, "set_clipboard",
        "Puts text on the clipboard so the user can paste it anywhere, replacing what was there. Undo puts the "
        "previous text back.",
        capabilities=["copy text to the clipboard", "copy to clipboard"], risk=Risk.WRITE,
        example_queries=["copy this to my clipboard", "put the address on my clipboard"],
        input_examples=[{"text": "12 Oak Street"}],
        expected_output=returns(chars=("integer", "characters copied")),
        saga=SagaSpec(type=SagaType.COMPENSATABLE, backup_tool="laptop__get_clipboard",
                      compensate_tool="laptop__set_clipboard", compensate_args={"text": "${backup.text}"}))
    async def set_clipboard(text: Annotated[str, arg("The text to put on the clipboard")]):
        if WIN and not text:                                       # Set-Clipboard rejects empty text
            await _run(_ps("Add-Type -AssemblyName System.Windows.Forms; [Windows.Forms.Clipboard]::Clear()"))
        elif WIN:
            await _run(_ps("Set-Clipboard -Value ([Console]::In.ReadToEnd())"), stdin=text)
        elif MAC:
            await _run(["pbcopy"], stdin=text)
        else:
            await _run(["xclip", "-selection", "clipboard"], stdin=text)
        return {"chars": len(text)}
