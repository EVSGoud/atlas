"""Audio and video through ffmpeg (must be on PATH): probe, decode speech audio, cut keyframes.

Keyframes: one at the start, one at every shot change (ffmpeg's scene score), and at least one
every `max_gap_s` inside long shots, capped at `max_frames`.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

import numpy as np


def _tool(name: str) -> str:
    exe = shutil.which(name)
    if not exe:
        raise RuntimeError(f"{name} is not on PATH; install ffmpeg to index audio and video")
    return exe


def probe(path: Path) -> dict[str, Any]:
    """An audio or video file's length, tags, and whether it has sound and pictures (ffprobe)."""
    out = subprocess.run([_tool("ffprobe"), "-v", "error", "-print_format", "json", "-show_format", "-show_streams",  # noqa: S603
                          str(path)], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
    if out.returncode != 0:
        raise RuntimeError(f"ffprobe failed: {out.stderr.strip()[:200]}")
    info = json.loads(out.stdout or "{}")
    fmt = info.get("format", {})
    streams = info.get("streams", [])
    tags = {k.lower(): v for k, v in (fmt.get("tags") or {}).items()}
    return {"duration": float(fmt.get("duration") or 0.0), "tags": tags,
            "has_audio": any(s.get("codec_type") == "audio" for s in streams),
            "has_video": any(s.get("codec_type") == "video" and s.get("disposition", {}).get("attached_pic") != 1
                             for s in streams)}


def load_audio(path: Path, sr: int = 16000) -> np.ndarray:
    """Mono float32 PCM at `sr` Hz."""
    out = subprocess.run([_tool("ffmpeg"), "-nostdin", "-v", "error", "-i", str(path), "-vn", "-ac", "1", "-ar", str(sr),  # noqa: S603
                          "-f", "f32le", "-"], capture_output=True, timeout=3600)
    if out.returncode != 0:
        raise RuntimeError(f"ffmpeg could not decode audio: {out.stderr.decode(errors='replace')[:200]}")
    return np.frombuffer(out.stdout, dtype=np.float32).copy()


def keyframes(path: Path, *, threshold: float, max_gap_s: float, max_frames: int) -> list[tuple[float, Any]]:
    """[(seconds, PIL image)] for the start, each shot change, and long shots every max_gap_s."""
    from PIL import Image
    select = f"eq(n\\,0)+gt(scene\\,{threshold})+gte(t-prev_selected_t\\,{max_gap_s})"
    with tempfile.TemporaryDirectory() as tmp:
        out = subprocess.run([_tool("ffmpeg"), "-nostdin", "-v", "info", "-i", str(path),  # noqa: S603
                              "-vf", f"select='{select}',scale='min(960,iw)':-2,showinfo", "-vsync", "vfr",
                              "-frames:v", str(max_frames), "-q:v", "3", str(Path(tmp) / "f%04d.jpg")],
                             capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=3600)
        if out.returncode != 0:
            raise RuntimeError(f"ffmpeg could not read video frames: {out.stderr.strip()[-200:]}")
        times = [float(t) for t in re.findall(r"pts_time:([0-9.]+)", out.stderr)]
        files = sorted(Path(tmp).glob("f*.jpg"))
        frames = []
        for t, f in zip(times, files):
            with Image.open(f) as im:
                frames.append((t, im.convert("RGB")))
        return frames


def clock(seconds: float) -> str:
    """Seconds as a clock time: m:ss, or h:mm:ss."""
    s = int(seconds)
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}" if s >= 3600 else f"{s // 60}:{s % 60:02d}"


def windows(segments: list[dict[str, Any]], window_s: float) -> list[dict[str, Any]]:
    """Merge Whisper segments into ~window_s windows that keep their start and end times."""
    out: list[dict[str, Any]] = []
    for s in segments:
        if out and s["end"] - out[-1]["start"] <= window_s:
            out[-1]["end"] = s["end"]
            out[-1]["text"] += " " + s["text"]
        else:
            out.append(dict(s))
    return out
