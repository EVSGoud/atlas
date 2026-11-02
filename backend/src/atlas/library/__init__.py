"""Local multimodal library: index folders of documents, images and notes into one SQLite
database (FTS5 keywords + sqlite-vec text and image spaces) and search them by meaning.

    from atlas.library import Library, LibraryConfig
    lib = Library(LibraryConfig(db_path=..., roots=[...]))
    lib.index()                      # incremental: new, changed, renamed and deleted files
    lib.search("security deposit")   # hybrid retrieval, rank fusion, cross-encoder rerank
    lib.watch()                      # keep the index current while files change

Needs the `library` extra: pip install -e ".[library]"
"""
from atlas.library.config import LibraryConfig
from atlas.library.service import Library

__all__ = ["Library", "LibraryConfig"]
