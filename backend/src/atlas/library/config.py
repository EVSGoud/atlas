"""Library settings. The text and image model ids are recorded in the database; opening it with
different ones is refused (vectors from different models can't be compared), so change them with
a rebuild. The other models only affect new extractions and can change freely."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from atlas.library.folders import Folder

PDF_EXT = {".pdf"}
IMAGE_EXT = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff"}
TEXT_EXT = {".txt", ".md", ".markdown", ".rst", ".log", ".csv"}
OFFICE_EXT = {".docx", ".pptx", ".xlsx"}
AUDIO_EXT = {".mp3", ".wav", ".m4a", ".flac", ".ogg", ".opus", ".aac", ".wma"}
VIDEO_EXT = {".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v"}
SUPPORTED_EXT = PDF_EXT | IMAGE_EXT | TEXT_EXT | OFFICE_EXT | AUDIO_EXT | VIDEO_EXT


@dataclass
class LibraryConfig:
    db_path: Path
    roots: list[Path] = field(default_factory=list)
    folders: list[Folder] = field(default_factory=list)   # per-folder rules; when empty, each root takes the defaults
    text_model: str = "BAAI/bge-small-en-v1.5"
    image_model: str = "google/siglip2-base-patch16-224"
    caption_model: str = "florence-community/Florence-2-base"
    rerank_model: str = "cross-encoder/ms-marco-MiniLM-L-6-v2"
    asr_model: str = "openai/whisper-large-v3-turbo"
    device: str = "auto"                  # auto | cpu | cuda
    captions: bool = True                 # Florence-2 captions for photos, charts, video frames, figures
    caption_detail: str = "auto"          # auto (more detailed on GPU) | detailed | more_detailed
    chunk_chars: int = 900
    scan_dpi: int = 220                   # render scanned PDF pages for OCR at this resolution
    max_pdf_figures: int = 25
    max_sheet_rows: int = 5000
    sheet_rows_per_atom: int = 25
    video_scene_threshold: float = 0.3    # ffmpeg scene score that starts a new shot
    video_max_gap_s: float = 10.0         # at least one keyframe this often, even in a long shot
    video_max_frames: int = 60
    transcript_window_s: float = 45.0
    max_file_mb: int = 4000
    debounce_s: float = 2.0               # watcher: wait for a file to stop changing

    def __post_init__(self) -> None:
        """Expand the paths, and take the roots from the folders when there are folders."""
        self.db_path = Path(self.db_path).expanduser()
        self.roots = [f.root for f in self.folders] if self.folders else [Path(r).expanduser().resolve() for r in self.roots]

    @property
    def model_ids(self) -> dict[str, str]:
        """The model behind each job (text, image, caption, rerank, speech), as recorded in the database."""
        return {"text": self.text_model, "image": self.image_model,
                "caption": self.caption_model if self.captions else "", "rerank": self.rerank_model,
                "asr": self.asr_model}
