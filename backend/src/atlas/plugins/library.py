"""Library search as an Atlas tool, so plans can find files by what's in them.

Local mode only; enable with ATLAS_PLUGINS=["atlas.plugins.library"] (on by default in single-user mode).
Folders are chosen in the app (Library screen) or seeded from ATLAS_LIBRARY_ROOTS; indexing runs in the
background (atlas.library.manager). Results carry absolute paths, which chain into the laptop tools.
"""
from __future__ import annotations

import asyncio
from typing import Annotated, Any

from atlas.infra.adapters.native import NativeRegistry, ToolError, arg, items, returns
from atlas.library.manager import LibraryManager, LibraryUnavailable


class _Tools:
    """What the tools need: the shared Library, with a clear error when there is none yet."""

    def __init__(self, manager: LibraryManager) -> None:
        self.manager = manager

    def get(self) -> Any:
        """The library, once it has folders and its models can load. ToolError otherwise, saying what to do."""
        if not self.manager.store.folders:
            raise ToolError("no library folders yet: add some on the Library screen", 501)
        try:
            return self.manager.get()
        except LibraryUnavailable as e:
            raise ToolError(str(e), 501) from e


def register(container) -> LibraryManager:  # type: ignore[no-untyped-def]
    """The plugin's entry point: the file library and its tools, in local mode only."""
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
    """Register the library's tools: search files by content, and the indexing status."""
    @reg.tool(
        "library", "search",
        "Finds files by what is INSIDE them, in the folders the user added to the library: documents, PDFs and "
        "scans by their text, photos by what they show, screenshots and receipts by the text in the image, audio "
        "and video by what is said. Use it whenever the user describes a file's contents or asks a question a "
        "document answers (a lease deposit, a receipt total); each result quotes the passage that matched. "
        "Only the library's folders are searched (see 'library indexing status'). For a file whose NAME you "
        "know, use 'find files by name'.",
        capabilities=["search my files by content", "find a document about something", "answer from my documents"],
        idempotent=True, postconditions=["nonempty:results"], ranked=True,
        example_queries=["find the photo of my dog on the beach", "where is my lease agreement",
                         "what's the security deposit in my lease", "the screenshot with the wifi password",
                         "receipt from the cafe"],
        input_examples=[{"query": "security deposit lease"}, {"query": "dog on the beach", "limit": 3}],
        expected_output=returns(results=("array", "best matches first", items(
            path="string", type="string", page="integer", match="string", matched_via="array", score="number"))))
    async def search(query: Annotated[str, arg("What the file is about or contains, in plain words",
                                              examples=["security deposit lease"])],
                     limit: Annotated[int, arg("How many results to return", minimum=1, maximum=20)] = 5):
        lib = await asyncio.to_thread(lazy.get)
        out = await asyncio.to_thread(lib.search, query, max(1, min(int(limit), 20)))
        return {"results": [{
            "path": r["path"], "type": r["route"].get("class", r["kind"]), "page": r["best"].get("page"),
            "match": r["best"]["text"].split(" › ", 1)[-1][:400], "matched_via": sorted(r["via"]),
            "score": r["score"]} for r in out["results"]]}

    @reg.tool(
        "library", "status",
        "Reports on the file library: how many files are indexed and searchable, which folders it covers, and "
        "which files failed to index and why. Use it when the user asks whether their files are indexed or why "
        "a search can't find something. It doesn't search; use 'search my files by content' for that.",
        capabilities=["library indexing status", "library status"], idempotent=True,
        example_queries=["are my files indexed yet", "why can't you find my file", "which folders are in the library"],
        input_examples=[{}],
        expected_output=returns(
            files=("integer", "files indexed"), atoms=("integer", "searchable pieces (pages, frames, sections)"),
            text_vectors=("integer", "text embeddings"), image_vectors=("integer", "image embeddings"),
            roots=("array", "library folders"), failed=("array", "files that failed", items(path="string", error="string"))))
    async def status():
        lib = await asyncio.to_thread(lazy.get)
        st = await asyncio.to_thread(lib.stats)
        failed = [{"path": f.path, "error": f.error} for f in lib.store.files() if f.status == "failed"]
        return {**{k: st[k] for k in ("files", "atoms", "text_vectors", "image_vectors", "roots")}, "failed": failed}
