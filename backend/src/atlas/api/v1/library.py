"""The local file library: folders, indexing preferences and the background job (local mode, owner only)."""
import asyncio
import time
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from atlas.api.deps import container, scoped
from atlas.api.streams import event_stream
from atlas.container import Container
from atlas.core.errors import BadRequest, NotFound
from atlas.domain.models import Principal
from atlas.library.manager import LibraryManager, LibraryUnavailable

router = APIRouter(prefix="/library", tags=["library"])
owner = scoped("admin")              # the library indexes this computer's files: the owner's call


def manager(c: Container = Depends(container), _: Principal = Depends(owner)) -> LibraryManager:
    """The file library, for its owner in local mode only."""
    if c.library is None:
        raise NotFound("the file library runs in local mode with atlas.plugins.library", code="library_off")
    return c.library  # type: ignore[no-any-return]


class FolderIn(BaseModel):
    path: str = Field(min_length=1, max_length=1000)
    kinds: list[str] | None = None                       # documents, photos, audio, video (default: all)
    exclude: list[str] = Field(default_factory=list, max_length=50)
    max_files: int | None = Field(default=None, ge=1)
    max_file_mb: int | None = Field(default=None, ge=1)
    scan: bool = True


class FolderPatch(BaseModel):
    kinds: list[str] | None = None
    exclude: list[str] | None = Field(default=None, max_length=50)
    max_files: int | None = Field(default=None, ge=1)
    max_file_mb: int | None = Field(default=None, ge=1)
    scan: bool = True                                    # rescan to apply the new rules


class Estimate(BaseModel):
    path: str = Field(min_length=1, max_length=1000)
    kinds: list[str] | None = None
    exclude: list[str] = Field(default_factory=list)
    max_files: int | None = Field(default=None, ge=1)


class PrefsIn(BaseModel):
    mode: str | None = Field(default=None, pattern="^(gentle|fast)$")
    only_on_power: bool | None = None
    batch_size: int | None = Field(default=None, ge=1, le=1000)
    watch: bool | None = None
    captions: bool | None = None
    rescan_hours: float | None = Field(default=None, ge=0, le=24 * 30)


def _checked(fn: Any, *args: Any, **kw: Any) -> Any:
    try:
        return fn(*args, **kw)
    except (ValueError, LibraryUnavailable) as e:
        raise BadRequest(str(e)) from e
    except KeyError as e:
        raise NotFound("no such folder") from e


@router.get("")
async def overview(lib: LibraryManager = Depends(manager)) -> dict[str, Any]:
    """GET /v1/library: the folders, the indexing job and the preferences."""
    return lib.overview()


@router.get("/events")
async def events(request: Request, lib: LibraryManager = Depends(manager)) -> StreamingResponse:
    """The overview now and whenever the job moves (checked every second; the per-folder counts, which
    query the index, at most every 10 s while nothing changes)."""
    seen: dict[str, Any] = {"job": None, "at": 0.0, "overview": None}

    async def read() -> dict[str, Any]:
        job = lib.runner.snapshot()
        if job != seen["job"] or time.monotonic() - seen["at"] > 10:
            seen.update(job=job, at=time.monotonic(), overview=await asyncio.to_thread(lib.overview))
        return seen["overview"]  # type: ignore[no-any-return]

    return event_stream(request, read, lambda: asyncio.sleep(1.0), lambda _: False)


@router.get("/suggestions")
async def suggestions(lib: LibraryManager = Depends(manager)) -> list[dict[str, Any]]:
    """GET /v1/library/suggestions: folders worth indexing on this computer (Documents, Pictures…)."""
    return lib.suggestions()


@router.get("/browse")
async def browse(path: str | None = None, lib: LibraryManager = Depends(manager)) -> dict[str, Any]:
    """GET /v1/library/browse: the sub-folders of a folder, for the folder picker."""
    return _checked(lib.browse, path)  # type: ignore[no-any-return]


@router.post("/estimate")
async def estimate(body: Estimate, lib: LibraryManager = Depends(manager)) -> dict[str, Any]:
    """POST /v1/library/estimate: how many files a folder has and how long indexing it would take."""
    return _checked(lib.estimate, body.path, body.kinds, body.exclude, body.max_files)  # type: ignore[no-any-return]


@router.post("/folders", status_code=201)
async def add_folder(body: FolderIn, lib: LibraryManager = Depends(manager)) -> dict[str, Any]:
    """POST /v1/library/folders: add a folder to index, with its file kinds and limits."""
    f = _checked(lib.add_folder, body.path, kinds=body.kinds, exclude=body.exclude, max_files=body.max_files,
                 max_file_mb=body.max_file_mb, scan=body.scan)
    return {"id": f.id, "path": f.path, "kinds": f.kinds}


@router.patch("/folders/{folder_id}")
async def update_folder(folder_id: str, body: FolderPatch, lib: LibraryManager = Depends(manager)) -> dict[str, Any]:
    """PATCH /v1/library/folders/{id}: change a folder's file kinds, exclusions or limits."""
    f = _checked(lib.update_folder, folder_id, body.model_dump(exclude_unset=True, exclude={"scan"}), scan=body.scan)
    return {"id": f.id, "path": f.path, "kinds": f.kinds, "exclude": f.exclude, "max_files": f.max_files}


@router.delete("/folders/{folder_id}", status_code=204)
async def remove_folder(folder_id: str, forget: bool = True, lib: LibraryManager = Depends(manager)) -> None:
    """DELETE /v1/library/folders/{id}: stop indexing a folder, and by default forget what was indexed from it."""
    _checked(lib.remove_folder, folder_id, forget=forget)


@router.put("/preferences")
async def preferences(body: PrefsIn, lib: LibraryManager = Depends(manager)) -> dict[str, Any]:
    """PUT /v1/library/preferences: how indexing runs (gentle or fast, only on power, watching for changes)."""
    from dataclasses import asdict
    return asdict(lib.set_preferences(body.model_dump(exclude_none=True)))


@router.post("/{action}", status_code=202)
async def control(action: str, lib: LibraryManager = Depends(manager)) -> dict[str, Any]:
    """scan | pause | resume | cancel"""
    if action not in ("scan", "pause", "resume", "cancel"):
        raise NotFound("unknown action")
    if lib.unavailable:
        raise BadRequest(lib.unavailable)
    getattr(lib.runner, action)()
    return lib.runner.snapshot()


@router.get("/failures")
async def failures(lib: LibraryManager = Depends(manager)) -> list[dict[str, Any]]:
    """GET /v1/library/failures: files that couldn't be indexed, and why."""
    return lib.failures()
