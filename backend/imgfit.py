"""Still images for playout, fitted to the channel frame.

CasparCG's image producer stretches a picture over the whole frame (SCALE_MODE FIT exists in 2.5 but
scales from the top-left corner, so the picture is not centred). Instead every image is rendered once
by ffmpeg into a frame-sized PNG with a transparent surround and CasparCG plays that file:

  larger than the frame (either side)  -> scaled down, aspect ratio kept, whole picture visible, centred
  frame size or smaller                -> original pixel size, centred

The PNGs live in <media-path>/.sendust_img/ (hidden from the media browser), named by a hash of
path + mtime + size + frame size, so an edited image or another channel format gets a new file.
Files not used for CACHE_DAYS are removed at start-up."""
import asyncio
import hashlib
import json
import logging
import os
import re
import subprocess
import time
from pathlib import Path

log = logging.getLogger("imgfit")

CACHE_DIR = ".sendust_img"
CACHE_DAYS = 30
SIZES = {2160: 3840, 1080: 1920, 720: 1280}


def frame_size(fmt: str) -> tuple[int, int]:
    """CasparCG video-mode / OSC format ("1080i5994", "720p5000", "PAL", ...) -> (width, height)."""
    f = (fmt or "").lower()
    if f.startswith("pal") or f.startswith("576"):
        return 720, 576
    if f.startswith("ntsc") or f.startswith("486"):
        return 720, 486
    m = re.match(r"(\d{3,4})[ip]", f)
    if m and int(m.group(1)) in SIZES:
        h = int(m.group(1))
        return SIZES[h], h
    return 1920, 1080


def _dims(src: Path) -> tuple[int, int]:
    r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height",
                        "-of", "json", str(src)], capture_output=True, text=True, timeout=30)
    s = json.loads(r.stdout or "{}").get("streams") or [{}]
    w, h = int(s[0].get("width") or 0), int(s[0].get("height") or 0)
    if not w or not h:
        raise RuntimeError(f"no picture size: {r.stderr.strip()[:200]}")
    return w, h


def _render(src: Path, out: Path, fw: int, fh: int) -> str:
    w, h = _dims(src)
    pad = f"pad={fw}:{fh}:(ow-iw)/2:(oh-ih)/2:color=black@0"
    if w > fw or h > fh:
        vf = f"format=rgba,scale={fw}:{fh}:force_original_aspect_ratio=decrease:flags=lanczos,{pad}"
        how = "fit"
    else:
        vf = f"format=rgba,{pad}"
        how = "original"
    tmp = out.with_name(out.stem + ".tmp.png")
    r = subprocess.run(["ffmpeg", "-hide_banner", "-nostdin", "-v", "error", "-y", "-i", str(src), "-vf", vf,
                        "-frames:v", "1", "-update", "1", str(tmp)], capture_output=True, text=True, timeout=60)
    if r.returncode or not tmp.exists():
        tmp.unlink(missing_ok=True)
        raise RuntimeError(f"ffmpeg: {r.stderr.strip()[:200]}")
    tmp.replace(out)
    log.info("image %s %dx%d -> %s %dx%d (%s)", src.name, w, h, out.name, fw, fh, how)
    return how


class ImgFit:
    def __init__(self, media_root: Path):
        self.root = Path(media_root)
        self.dir = self.root / CACHE_DIR
        self._locks: dict[str, asyncio.Lock] = {}

    def cleanup(self):
        try:
            cut = time.time() - CACHE_DAYS * 86400
            for f in self.dir.glob("*.png"):
                if f.stat().st_atime < cut and f.stat().st_mtime < cut:
                    f.unlink(missing_ok=True)
        except OSError:
            pass

    async def fitted(self, rel: str, fmt: str) -> str:
        """Media-relative path of the frame-sized PNG for image `rel` on a channel of format `fmt`."""
        src = self.root / rel
        st = src.stat()
        fw, fh = frame_size(fmt)
        key = hashlib.sha1(f"{rel}|{st.st_mtime_ns}|{st.st_size}|{fw}x{fh}".encode()).hexdigest()[:20]
        out = self.dir / f"{key}.png"
        lock = self._locks.setdefault(key, asyncio.Lock())
        async with lock:
            if not out.exists():
                self.dir.mkdir(exist_ok=True)
                await asyncio.to_thread(_render, src, out, fw, fh)
            else:
                try:
                    os.utime(out)   # keep it from the cleanup
                except OSError:
                    pass
        self._locks.pop(key, None)
        return f"{CACHE_DIR}/{key}.png"
