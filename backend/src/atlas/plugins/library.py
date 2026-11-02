"""Library search as an Atlas tool, so plans can find files by what's in them.

Local mode only; enable with ATLAS_PLUGINS=["atlas.plugins.library"] (on by default in single-user mode).
Folders are chosen in the app (Library screen) or seeded from ATLAS_LIBRARY_ROOTS; indexing runs in the
background (atlas.library.manager). Results carry absolute paths, which chain into the laptop tools.
"""
from __future__ import annotations

import asyncio
from typing import Any

from atlas.infra.adapters.native import NativeRegistry, ToolError
from atlas.library.manager import LibraryManager, LibraryUnavailable


class _Tools:
    """What the tools need: the shared Library, with a clear error when there is none yet."""

    def __init__(self, manager: LibraryManager) -> None:
        self.manager = manager

    def get(self) -> Any:
        if not self.manager.store.folders:
            raise ToolError("no library folders yet: add some on the Library screen", 501)
        try:
            return self.manager.get()
        except LibraryUnavailable as e:
            raise ToolError(str(e), 501) from e


def register(container) -> LibraryManager:  # type: ignore[no-untyped-def]
    st = container.settings
    if st.mode != "local":
        raise RuntimeError("atlas.plugins.library indexes this machine's files; it only loads in local mode")
    manager = LibraryManager(st)
    container.library = manager
    container.on_startup(manager.start)
    container.on_shutdown(manager.stop)
    register_tools(container.natives, _Tools(manager))
    return manager


def register_tools(reg: NativeRegistry, lazy: Any) -> None:
    @reg.tool("library", "search", "Find files on this laptop by what is in them: photos by what they show, "
              "documents and scans by their text, screenshots and receipts by the text in the image.",
              capabilities=["search my files by content"], idempotent=True, postconditions=["nonempty:results"],
              example_queries=["find the photo of my dog on the beach", "where is my lease agreement",
                               "the screenshot with the wifi password", "receipt from the cafe"])
    async def search(query: str, limit: int = 5):
        lib = await asyncio.to_thread(lazy.get)
        out = await asyncio.to_thread(lib.search, query, max(1, min(int(limit), 20)))
        return {"results": [{
            "path": r["path"], "type": r["route"].get("class", r["kind"]), "page": r["best"].get("page"),
            "match": r["best"]["text"].split(" › ", 1)[-1][:400], "matched_via": sorted(r["via"]),
            "score": r["score"]} for r in out["results"]]}

    @reg.tool("library", "status", "How many files the local library has indexed, and what failed.",
              capabilities=["library status"], idempotent=True)
    async def status():
        lib = await asyncio.to_thread(lazy.get)
        st = await asyncio.to_thread(lib.stats)
        failed = [{"path": f.path, "error": f.error} for f in lib.store.files() if f.status == "failed"]
        return {**{k: st[k] for k in ("files", "atoms", "text_vectors", "image_vectors", "roots")}, "failed": failed}
