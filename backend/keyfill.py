"""Key / Fill split (media browser "Key/Fill 분리하기").

A video or an image sequence with an alpha channel -> two MPEG-2 files in a CasparCG media folder:
  <name>.mpg    fill: the picture (straight, alpha dropped), first audio stream as stereo MP2
  <name>_a.mpg  key:  the alpha channel as luma (alpha 0..255 -> Y 16..235), no audio
(CasparCG plays <name> with <name>_A as its alpha automatically.)

Both: 1920x1080 59.94i TFF, 4:2:0, MPEG-2 MP@HL 30 Mbps CBR, MPEG-PS (.mpg). One ffmpeg decodes the source
once: fps=59.94p (frames duplicated / dropped as needed), scaled to fit 1920x1080 (transparent pad),
tinterlace=4 (interleave_top: two progressive frames -> one interlaced frame, top field first), then
4:2:0 with interlaced chroma subsampling.

Image sequence = numbered image files (name_0001.png ...): pick one file of it or the folder that holds it;
its frame rate is chosen in the dialog. The source pixel format is checked first: no alpha = refused.
Runs as a file-browser job (progress, cancel) at nice 19 / idle I/O with a few threads, since the
playout runs on the same machine. Written to hidden .part files, renamed when both are complete."""
import json
import logging
import os
import re
import shutil
import subprocess
import threading
import time
from fractions import Fraction
from pathlib import Path

from .fsops import Conflict, FsError, Job

log = logging.getLogger("keyfill")

SEQ_FPS = {"23.976": "24000/1001", "24": "24", "25": "25", "29.97": "30000/1001", "30": "30",
           "50": "50", "59.94": "60000/1001", "60": "60"}
SEQ_EXT = {".png", ".tga", ".tif", ".tiff", ".exr", ".dpx", ".webp", ".bmp"}
VIDEO_BITRATE = "30M"
THREADS = "6"            # per encoder / decoder; the playout server shares these cores
_NUM = re.compile(r"^(.*?)(\d+)(\.[^.]+)$")


# ---------------------------------------------------------------- pixel formats
_comps: dict[str, int] | None = None


def _pix_components() -> dict[str, int]:
    """pix_fmt -> number of components (`ffmpeg -pix_fmts`): 2 (ya8) / 4 (rgba, yuva...) carry alpha."""
    global _comps
    if _comps is None:
        _comps = {}
        r = subprocess.run(["ffmpeg", "-hide_banner", "-pix_fmts"], capture_output=True, text=True, timeout=10)
        for line in r.stdout.splitlines():
            m = re.match(r"^[IOHPB.]{5}\s+(\S+)\s+(\d+)\s+\d+", line)
            if m:
                _comps[m.group(1)] = int(m.group(2))
    return _comps


def alpha_of(pix_fmt: str | None) -> bool | None:
    """True = has alpha, False = none, None = cannot tell (pal8: the palette may hold transparency)."""
    if not pix_fmt:
        return False
    if pix_fmt == "pal8":
        return None
    return _pix_components().get(pix_fmt, 0) in (2, 4)


# ---------------------------------------------------------------- source
def find_sequence(p: Path) -> dict | None:
    """Numbered images: p = one of them, or a folder holding them (the largest numbered group)."""
    if p.is_dir():
        groups: dict[tuple, list] = {}
        for e in os.scandir(p):
            m = _NUM.match(e.name)
            if m and e.is_file() and m.group(3).lower() in SEQ_EXT and not e.name.startswith("."):
                groups.setdefault((m.group(1), len(m.group(2)), m.group(3)), []).append(int(m.group(2)))
        if not groups:
            return None
        key = max(groups, key=lambda k: len(groups[k]))
        folder = p
    else:
        m = _NUM.match(p.name)
        if not m or m.group(3).lower() not in SEQ_EXT:
            return None
        key = (m.group(1), len(m.group(2)), m.group(3))
        folder = p.parent
        nums = []
        for e in os.scandir(folder):
            n = _NUM.match(e.name)
            if n and (n.group(1), len(n.group(2)), n.group(3)) == key:
                nums.append(int(n.group(2)))
        groups = {key: nums}
    nums = sorted(groups[key])
    if len(nums) < 2:
        return None
    prefix, width, ext = key
    # image2 reads from start_number until the first missing number
    count = 1
    while count < len(nums) and nums[count] == nums[0] + count:
        count += 1
    name = prefix.rstrip("_.- ") or folder.name
    esc = lambda x: str(x).replace("%", "%%")   # image2 pattern: a literal % is %%
    return {"pattern": f"{esc(folder)}/{esc(prefix)}%0{width}d{esc(ext)}", "start": nums[0], "count": count,
            "files": len(nums), "first": folder / f"{prefix}{nums[0]:0{width}d}{ext}", "name": name,
            "label": f"{prefix}{'#' * width}{ext}  ({nums[0]}~{nums[0] + count - 1})"}


def _ffprobe(p: Path) -> dict:
    r = subprocess.run(["ffprobe", "-v", "error", "-show_format", "-show_streams", "-of", "json", str(p)],
                       capture_output=True, text=True, timeout=30)
    if r.returncode != 0:
        raise FsError(f"ffprobe: {r.stderr.strip()[:200] or 'failed'}")
    return json.loads(r.stdout)


def probe(src: Path) -> dict:
    seq = find_sequence(src)
    if src.is_dir() and not seq:
        raise FsError(f"{src.name}: 번호가 붙은 이미지 파일(이미지 시퀀스)이 없습니다")
    d = _ffprobe(seq["first"] if seq else src)
    v = next((s for s in d.get("streams", []) if s.get("codec_type") == "video"
              and not s.get("disposition", {}).get("attached_pic")), None)
    if not v:
        raise FsError(f"{src.name}: 영상 스트림이 없습니다")
    if not seq and (src.suffix.lower() in SEQ_EXT or v.get("codec_name") in ("png", "mjpeg", "tiff", "targa", "bmp", "webp")) \
            and int(v.get("nb_frames") or 1) <= 1 and float(d.get("format", {}).get("duration") or 0) <= 0.1:
        raise FsError(f"{src.name}: 이미지 한 장입니다 — 번호가 붙은 이미지 시퀀스나 영상을 고르세요")
    pix = v.get("pix_fmt")
    info = {
        "kind": "sequence" if seq else "video",
        "source": seq["label"] if seq else src.name,
        "name": seq["name"] if seq else src.stem,
        "codec": v.get("codec_name"), "pix_fmt": pix, "alpha": alpha_of(pix),
        "width": v.get("width"), "height": v.get("height"),
        "color_space": v.get("color_space"),
        "audio": any(s.get("codec_type") == "audio" for s in d.get("streams", [])) and not seq,
    }
    if seq:
        info.update(frames=seq["count"], files=seq["files"], start=seq["start"], pattern=seq["pattern"])
    else:
        info["fps"] = v.get("r_frame_rate")
        info["duration"] = float(d.get("format", {}).get("duration") or v.get("duration") or 0)
    return info


# ---------------------------------------------------------------- ffmpeg command
def _work_format(pix: str | None) -> str:
    """One format with alpha for scale / pad / alphaextract: YUVA stays YUV (no matrix change)."""
    return "yuva444p" if pix and pix.startswith("yuva") else "gbrap"


def build_args(info: dict, src: Path, seq_fps: str, fill: Path, key: Path) -> list[str]:
    inp = (["-framerate", SEQ_FPS[seq_fps], "-start_number", str(info["start"]), "-f", "image2", "-i", info["pattern"]]
           if info["kind"] == "sequence" else ["-i", str(src)])
    work = _work_format(info["pix_fmt"])
    if work == "gbrap":
        to_yuv = "scale=out_color_matrix=bt709:out_range=tv"
    else:   # YUVA source: untagged HD material is BT.709
        cm = "" if info.get("color_space") not in (None, "unknown") else ":in_color_matrix=bt709:out_color_matrix=bt709"
        to_yuv = f"scale=out_range=tv{cm}"
    inter = "format=yuv422p,tinterlace=mode=interleave_top,setfield=tff,scale=interl=1,format=yuv420p"
    graph = (f"[0:v]fps=60000/1001,scale=w=1920:h=1080:force_original_aspect_ratio=decrease:flags=lanczos,"
             f"format={work},pad=1920:1080:-1:-1:color=0x00000000,split[f][k];"
             f"[f]{to_yuv},{inter}[fo];"
             f"[k]alphaextract,scale=in_range=pc:out_range=tv,{inter}[ko]")
    enc = ["-c:v", "mpeg2video", "-threads", THREADS, "-b:v", VIDEO_BITRATE, "-minrate", VIDEO_BITRATE,
           "-maxrate", VIDEO_BITRATE, "-bufsize", "9781248", "-g", "15", "-bf", "2", "-flags", "+ilme+ildct",
           "-alternate_scan", "1", "-field_order", "tt", "-profile:v", "4", "-level:v", "4",
           "-intra_dc_precision", "2", "-intra_vlc", "1",
           "-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709"]
    audio = (["-map", "0:a:0", "-c:a", "mp2", "-b:a", "384k", "-ar", "48000", "-ac", "2"] if info["audio"] else [])
    args = ["ffmpeg", "-hide_banner", "-nostdin", "-v", "error", "-y", "-threads", THREADS, *inp,
            "-filter_threads", "4", "-filter_complex", graph,
            "-map", "[fo]", *enc, *audio, "-f", "mpeg", str(fill),
            "-map", "[ko]", *enc, "-an", "-f", "mpeg", str(key),
            "-progress", "pipe:1", "-nostats"]
    nice = ["nice", "-n", "19"] + (["ionice", "-c3"] if shutil.which("ionice") else [])
    return nice + args


# ---------------------------------------------------------------- job
class KeyFillJob(Job):
    def view(self) -> dict:
        return {**super().view(), "unit": "us"}   # total / done = source microseconds (not bytes)


class KeyFill:
    def __init__(self, roots, jobs):
        self.roots, self.jobs = roots, jobs
        self.running: KeyFillJob | None = None

    def _paths(self, root: str, path: str, dst_dir: str):
        src = self.roots.abs(root, path)
        if src == self.roots.base(root):
            raise FsError("최상위 폴더는 고를 수 없습니다")
        if not src.exists():
            raise FsError(f"{path} 가 없습니다")
        dst = self.roots.abs("media", dst_dir)
        if not dst.is_dir():
            raise FsError("CasparCG MEDIA 의 대상 폴더가 없습니다")
        return src, dst

    def probe(self, root: str, path: str, dst_dir: str) -> dict:
        src, dst = self._paths(root, path, dst_dir)
        info = probe(src)
        info["outputs"] = [f"{info['name']}.mpg", f"{info['name']}_a.mpg"]
        info["conflicts"] = [n for n in info["outputs"] if (dst / n).exists()]
        info["writable"] = os.access(dst, os.W_OK | os.X_OK)
        info["dst"] = str(dst)
        info["seq_fps"] = list(SEQ_FPS)
        info["busy"] = bool(self.running)
        return info

    def start(self, root: str, path: str, dst_dir: str, seq_fps: str, overwrite: bool) -> dict:
        if self.running:
            raise FsError("Key/Fill 변환이 이미 진행 중입니다 — 끝난 뒤 다시 하세요")
        src, dst = self._paths(root, path, dst_dir)
        info = probe(src)
        if info["alpha"] is False:
            raise FsError(f"{info['source']}: 픽셀 포맷 {info['pix_fmt']} 에는 알파 채널이 없습니다")
        if info["kind"] == "sequence" and seq_fps not in SEQ_FPS:
            raise FsError(f"이미지 시퀀스 프레임레이트 '{seq_fps}' 를 고르세요")
        if not os.access(dst, os.W_OK | os.X_OK):
            raise FsError(f"{dst} 에 쓸 권한이 없습니다")
        fill, key = dst / f"{info['name']}.mpg", dst / f"{info['name']}_a.mpg"
        conflicts = [p.name for p in (fill, key) if p.exists()]
        if conflicts and not overwrite:
            raise Conflict(conflicts)
        tmp_f, tmp_k = fill.with_name(f".{fill.name}.part"), key.with_name(f".{key.name}.part")
        args = build_args(info, src, seq_fps, tmp_f, tmp_k)
        total = (info["frames"] / Fraction(SEQ_FPS[seq_fps]) if info["kind"] == "sequence" else info["duration"]) or 0
        job = KeyFillJob("keyfill", f"Key/Fill {info['source']}", src=f"{src.parent.name}/{info['source']}" if info["kind"] == "sequence" else str(src),
                         dst=f"{dst}/{fill.name} + {key.name}")
        job.total = int(float(total) * 1e6)
        log.info("key/fill %s -> %s, %s (%s %s%s)", src, fill, key.name, info["codec"], info["pix_fmt"],
                 f", {info['frames']} frames at {seq_fps}" if info["kind"] == "sequence" else "")

        def run(job: KeyFillJob):
            self.running = job
            proc = None
            try:
                proc = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                        start_new_session=True)
                err: list[str] = []
                t = threading.Thread(target=lambda: err.extend(proc.stderr), daemon=True)
                t.start()
                last = 0.0
                for line in proc.stdout:
                    if job.cancel.is_set():
                        proc.kill()
                        break
                    if line.startswith("out_time_us="):
                        try:
                            job.done = min(job.total or 10**15, max(0, int(line.split("=", 1)[1])))
                        except ValueError:
                            continue
                        if time.monotonic() - last > 0.5:
                            last = time.monotonic()
                            self.jobs._push(job)
                rc = proc.wait()
                t.join(2)
                if job.cancel.is_set():
                    log.info("key/fill %s cancelled", src.name)
                    return
                if rc != 0:
                    raise FsError("ffmpeg: " + " ".join(x.strip() for x in err[-3:])[:300] or f"exit {rc}")
                tmp_f.replace(fill)
                tmp_k.replace(key)
                job.done = job.total
                log.info("key/fill done: %s, %s", fill, key.name)
            finally:
                if proc and proc.poll() is None:
                    proc.kill()
                tmp_f.unlink(missing_ok=True)
                tmp_k.unlink(missing_ok=True)
                self.running = None

        return self.jobs._start(job, run)
