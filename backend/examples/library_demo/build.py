"""Index the demo folder into its own library database (incremental; --rebuild starts over).

    python examples/library_demo/build.py [--rebuild] [--no-captions]
"""
import pathlib
import sys
import time

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "src")]

from atlas.library import Library, LibraryConfig  # noqa: E402

DEMO = pathlib.Path.home() / "atlas-library-demo"
CONFIG = dict(db_path=DEMO / "library.db", roots=[DEMO / "files"])


def main() -> None:
    t0 = time.time()
    lib = Library(LibraryConfig(**CONFIG, captions="--no-captions" not in sys.argv), rebuild="--rebuild" in sys.argv)
    print(f"device: {lib.hub.device} · db: {lib.cfg.db_path}")
    report = lib.index(progress=print)
    print(report.summary())
    st = lib.stats()
    print(f"{st['files']} files · {st['atoms']} atoms · {st['text_vectors']} text vectors · "
          f"{st['image_vectors']} image vectors · {st['fts_rows']} keyword rows · {st['db_mb']} MB · {time.time() - t0:.0f}s total")
    lib.close()


if __name__ == "__main__":
    main()
