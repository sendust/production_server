"""Settings page backend: CasparCG channel detection, config editing, CasparCG service control.

- detect(): CasparCG channels and their consumers from casparcg.config (works while CasparCG is
  down), plus what OSC reports live (format, consumers actually running).
- save_config(): validates with config.load() on a temp file before replacing sendust_player.json;
  the previous file is kept as sendust_player.json.bak. The backend reads the config at start, so
  a restart applies it (restart_backend()).
- CasparService: systemd *system* unit (deploy/install_casparcg_service.sh installs it with a
  sudoers rule that allows exactly `systemctl start|stop|restart|enable|disable <unit>`).
"""
import asyncio
import copy
import json
import logging
import os
import pwd
import re
import signal
import subprocess
import time
import xml.etree.ElementTree as ET
from pathlib import Path

import psutil

from . import config as config_mod
from . import macros as macros_mod
from . import serial_remote
from .config import CONFIG_PATH, ROOT

log = logging.getLogger("settings")
SYSTEMCTL = "/usr/bin/systemctl"
SERVICE_ACTIONS = ("start", "stop", "restart", "enable", "disable")


# ------------------------------------------------------------------ CasparCG channel detection
def read_caspar_config(path: str) -> dict:
    """Channels of casparcg.config: [{n, video_mode, consumers: [{type, device, ...}]}]."""
    out = {"path": path, "channels": [], "media_path": None, "error": None}
    try:
        root = ET.parse(path).getroot()   # comments (the documentation block) are skipped by the parser
    except (OSError, ET.ParseError) as e:
        out["error"] = str(e)
        return out
    mp = root.find("./paths/media-path")
    out["media_path"] = mp.text.strip() if mp is not None and mp.text else None
    for i, ch in enumerate(root.findall("./channels/channel"), start=1):
        mode = (ch.findtext("video-mode") or "").strip()
        cons = []
        for c in list(ch.find("consumers") if ch.find("consumers") is not None else []):
            d = {"type": c.tag}
            for k in ("device", "key-device", "keyer", "embedded-audio", "channel-layout", "path", "args"):
                v = c.findtext(k)
                if v is not None:
                    d[k] = v.strip()
            cons.append(d)
        out["channels"].append({"n": i, "video_mode": mode, "consumers": cons})
    return out


# ------------------------------------------------------------------ DeckLink device names
_DL_LINE = re.compile(r"^\s*(\S+) \[(.+)\]")
_dl_cache: tuple[float, list[dict]] = (0.0, [])
DL_CACHE_SEC = 300


def decklink_devices() -> list[dict]:
    """DeckLink devices in DeckLink API order = CasparCG's <device> numbering (1-based):
    [{n, name ("DeckLink Duo (1)"), id, input, output}]. From `ffmpeg -sources/-sinks decklink`
    (the DeckLink API iterator), cached for DL_CACHE_SEC; [] when ffmpeg has no DeckLink support."""
    global _dl_cache
    if time.monotonic() - _dl_cache[0] < DL_CACHE_SEC:
        return _dl_cache[1]
    found: dict[str, dict] = {}
    for kind, flag in (("input", "-sources"), ("output", "-sinks")):
        try:
            out = subprocess.run(["ffmpeg", "-hide_banner", flag, "decklink"], capture_output=True, text=True, timeout=10).stdout
        except (OSError, subprocess.SubprocessError):
            continue
        for line in out.splitlines():
            m = _DL_LINE.match(line)
            if m:
                d = found.setdefault(m.group(1), {"id": m.group(1), "name": m.group(2), "input": False, "output": False})
                d[kind] = True
    # sources and sinks are both in iterator order; an output-only device is appended after the inputs
    devs = [dict(d, n=i) for i, d in enumerate(found.values(), start=1)]
    _dl_cache = (time.monotonic(), devs)
    return devs


def decklink_name(n) -> str | None:
    try:
        return next((d["name"] for d in decklink_devices() if d["n"] == int(n)), None)
    except (TypeError, ValueError):
        return None


def consumer_label(c: dict) -> str:
    if c.get("type") == "decklink":
        name = decklink_name(c.get("device"))
        return f"DeckLink {c.get('device', '?')}" + (f" · {name}" if name else "")
    return c.get("type", "?")


def detect(cfg: dict, engine) -> dict:
    """What CasparCG has, for the channel-plan editor."""
    cc = read_caspar_config(cfg["casparcg"].get("config_path", ""))
    live = engine.snapshot()["channels"]
    for ch in cc["channels"]:
        lv = live.get(ch["n"])
        ch["label"] = ", ".join(consumer_label(c) for c in ch["consumers"]) or "consumer 없음"
        ch["live"] = bool(lv and lv["alive"])
        ch["live_format"] = lv["format"] if lv else None
        ch["live_outputs"] = sorted({str(o.get("consumer")) for o in (lv or {}).get("outputs", {}).values()})
    used = {}
    for c in cfg["channels"]:
        used.setdefault(c["clean_out"], []).append(f'{c["name"]} 클린')
        if c.get("osd_out"):
            used.setdefault(c["osd_out"], []).append(f'{c["name"]} OSD')
    cc["used"] = {str(k): v for k, v in used.items()}
    return cc


# ------------------------------------------------------------------ casparcg.config: output channels
VIDEO_MODES = ["PAL", "NTSC", "576p2500", "720p2398", "720p2400", "720p2500", "720p5000", "720p2997", "720p5994",
               "720p3000", "720p6000", "1080p2398", "1080p2400", "1080i5000", "1080i5994", "1080i6000", "1080p2500",
               "1080p2997", "1080p3000", "1080p5000", "1080p5994", "1080p6000", "2160p2398", "2160p2400", "2160p2500",
               "2160p2997", "2160p3000", "2160p5000", "2160p5994", "2160p6000"]
CC_BACKUPS = ROOT / "data" / "casparcg_config_backups"
_COMMENT = re.compile(r"<!--.*?-->", re.S)


def decklink_count() -> int | None:
    """DeckLink devices the driver exposes (/dev/blackmagic/io0..), None when unknown."""
    try:
        return len([n for n in os.listdir("/dev/blackmagic") if n.startswith("io")]) or None
    except OSError:
        return None


def running_config(pid: int | None) -> str | None:
    """The casparcg.config the running server was started with (its last *.config argument)."""
    if not pid:
        return None
    try:
        args = Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")
        cwd = os.readlink(f"/proc/{pid}/cwd")
    except OSError:
        return None
    cfgs = [a.decode(errors="replace") for a in args if a.endswith(b".config")]
    return os.path.normpath(os.path.join(cwd, cfgs[-1])) if cfgs else None


def _channels_span(text: str) -> tuple[int, int]:
    """Start / end offsets of the real <channels>...</channels> (not the one in the documentation comment)."""
    comments = [m.span() for m in _COMMENT.finditer(text)]
    inside = lambda i: any(a <= i < b for a, b in comments)
    start = next((m.start() for m in re.finditer(r"<channels>", text) if not inside(m.start())), None)
    if start is None:
        raise ValueError("casparcg.config 에 <channels> 가 없습니다")
    end = next((m.end() for m in re.finditer(r"</channels>", text) if m.start() > start and not inside(m.start())), None)
    if end is None:
        raise ValueError("casparcg.config 의 </channels> 를 찾을 수 없습니다")
    return start, end


def caspar_channels_model(path: str, pid: int | None) -> dict:
    """Output channels for the editor: [{video_mode, device (first DeckLink or None), other: [consumer labels]}]."""
    cc = read_caspar_config(path)
    rows = []
    for ch in cc["channels"]:
        decks = [c for c in ch["consumers"] if c["type"] == "decklink"]
        rows.append({"video_mode": ch["video_mode"],
                     "device": int(decks[0]["device"]) if decks and str(decks[0].get("device", "")).isdigit() else None,
                     "other": [consumer_label(c) for c in ch["consumers"] if c is not (decks[0] if decks else None)]})
    run = running_config(pid)
    return {"path": path, "error": cc["error"], "channels": rows, "writable": os.access(path, os.W_OK),
            "video_modes": VIDEO_MODES, "decklinks": len(decklink_devices()) or decklink_count(),
            "decklink_devices": decklink_devices(),
            "running_config": run, "running_other": bool(run and os.path.realpath(run) != os.path.realpath(path)),
            "chown_cmd": f"sudo chown {pwd.getpwuid(os.getuid()).pw_name} {path}"}


def write_caspar_channels(path: str, chans: list[dict]) -> dict:
    """Rewrite only the <channels> block of casparcg.config: channel count, video-mode and DeckLink device of
    each channel. Everything else in a channel (other consumers, DeckLink options) is kept from the channel at
    the same position; a new channel copies the last one. The previous file goes to data/casparcg_config_backups."""
    if not chans:
        raise ValueError("출력 채널이 하나도 없습니다")
    devs = [c.get("device") for c in chans if c.get("device") is not None]
    if len(devs) != len(set(devs)):
        raise ValueError("같은 DeckLink 번호를 두 채널에서 쓸 수 없습니다")
    for i, c in enumerate(chans, 1):
        if c.get("video_mode") not in VIDEO_MODES:
            raise ValueError(f"채널 {i}: video-mode '{c.get('video_mode')}' 를 알 수 없습니다")
        d = c.get("device")
        if d is not None and (not isinstance(d, int) or d < 1):
            raise ValueError(f"채널 {i}: DeckLink 번호는 1 이상")
    if not os.access(path, os.W_OK):
        raise PermissionError(path)
    text = Path(path).read_text(encoding="utf-8")
    a, b = _channels_span(text)
    old = ET.fromstring(_COMMENT.sub("", text[a:b])).findall("channel")
    deck_tpl = next((copy.deepcopy(d) for ch in old for d in ch.iter("decklink")), None)
    if deck_tpl is None:
        deck_tpl = ET.fromstring("<decklink><device>1</device><embedded-audio>true</embedded-audio>"
                                 "<latency>normal</latency><keyer>external</keyer><key-only>false</key-only>"
                                 "<buffer-depth>3</buffer-depth></decklink>")
    parts = ["<channels>"]
    for i, c in enumerate(chans):
        el = copy.deepcopy(old[i] if i < len(old) else old[-1]) if old else ET.Element("channel")
        vm = el.find("video-mode")
        if vm is None:
            vm = ET.Element("video-mode")
            el.insert(0, vm)
        vm.text = c["video_mode"]
        cons = el.find("consumers")
        if cons is None:
            cons = ET.SubElement(el, "consumers")
        decks = cons.findall("decklink")
        if c.get("device") is None:
            for d in decks:
                cons.remove(d)
            if not len(cons):
                cons.text = None
        else:
            if not decks:
                decks = [copy.deepcopy(deck_tpl)]
                cons.insert(0, decks[0])
            for d in decks[1:]:   # one DeckLink per channel in this editor
                cons.remove(d)
            dv = decks[0].find("device")
            if dv is None:
                dv = ET.SubElement(decks[0], "device")
            dv.text = str(c["device"])
        el.tail = None
        ET.indent(el, space="    ", level=2)
        label = f"DeckLink Device {c['device']}" if c.get("device") is not None else "no DeckLink"
        parts.append(("\n" if i else "") + f"\n        <!-- Channel {i + 1}: {label} -->\n        " + ET.tostring(el, encoding="unicode").rstrip())
    parts.append("\n    </channels>")
    new = text[:a] + "".join(parts) + text[b:]
    ET.fromstring(new.encode("utf-8"))   # still well-formed XML (raises ParseError otherwise)
    CC_BACKUPS.mkdir(parents=True, exist_ok=True)
    bak = CC_BACKUPS / f"casparcg.config.{time.strftime('%Y%m%d_%H%M%S')}"
    bak.write_text(text, encoding="utf-8")
    with open(path, "w", encoding="utf-8") as f:   # in place: the folder (/usr/share/...) is root's
        f.write(new)
    log.info("casparcg.config: %d output channels written (backup %s)", len(chans), bak.name)
    return {"backup": str(bak)}


# ------------------------------------------------------------------ casparcg.config: whole file (text editor)
CC_RAW_MAX = 2 << 20


def caspar_config_raw(path: str) -> dict:
    p = Path(path)
    st = p.stat()
    text = p.read_text(encoding="utf-8", errors="replace")
    return {"path": path, "text": text, "mtime": str(st.st_mtime_ns),   # string: 19 digits do not fit a JS number
            "size": st.st_size, "writable": os.access(path, os.W_OK),
            "chown_cmd": f"sudo chown {pwd.getpwuid(os.getuid()).pw_name} {path}"}


def write_caspar_config_raw(path: str, text: str, base_mtime: int | str | None) -> dict:
    """Replace casparcg.config with text after checking that it is well-formed XML with a <configuration>
    root and <channels>, and that nobody changed the file since the editor loaded it (base_mtime).
    The previous file goes to data/casparcg_config_backups; the file is written in place (root's folder)."""
    if len(text.encode("utf-8")) > CC_RAW_MAX:
        raise ValueError("파일이 너무 큽니다")
    try:
        root = ET.fromstring(text.encode("utf-8"))
    except ET.ParseError as e:
        line, col = e.position
        raise ValueError(f"XML 오류 {line}행 {col + 1}열: {e}") from None
    if root.tag != "configuration":
        raise ValueError(f"최상위 요소가 <configuration> 이 아닙니다 (<{root.tag}>)")
    if root.find("channels") is None or not root.findall("channels/channel"):
        raise ValueError("<channels> 안에 <channel> 이 하나도 없습니다")
    if not os.access(path, os.W_OK):
        raise PermissionError(path)
    p = Path(path)
    if base_mtime not in (None, "") and str(p.stat().st_mtime_ns) != str(base_mtime):
        raise FileExistsError("편집하는 동안 casparcg.config 가 바뀌었습니다 (다른 창 / 출력 채널 편집). 다시 읽은 뒤 고치세요")
    old = p.read_text(encoding="utf-8", errors="replace")
    if old == text:
        return {"backup": None, **caspar_config_raw(path)}
    CC_BACKUPS.mkdir(parents=True, exist_ok=True)
    bak = CC_BACKUPS / f"casparcg.config.{time.strftime('%Y%m%d_%H%M%S')}"
    bak.write_text(old, encoding="utf-8")
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    log.info("casparcg.config: whole file written from the text editor (backup %s)", bak.name)
    return {"backup": str(bak), **caspar_config_raw(path)}


# ------------------------------------------------------------------ CasparCG log files
LOG_MAX_LINES = 5000
LOG_SCAN_BYTES = 16 << 20   # read at most the last 16 MB of a file when filtering
AMCP_NOISE = ("Received message from", "Sent message to", "Client 127.0.0.1 disconnected",
              "Accepted connection from 127.0.0.1")
LEVELS = ["trace", "debug", "info", "warning", "error", "fatal"]
EMPTY_LINE = re.compile(r"\[[^\]]*\] \[\w+\]\s*")   # "[time] [warning]" with no text (ffmpeg's trailing newlines)


def caspar_log_dir(cfg: dict, caspar_pid: int | None) -> Path:
    """casparcg.log_dir, else <log-path> of casparcg.config. A relative log-path is relative to the
    CasparCG working directory: the running server's cwd, else ~/casparcgserver (run_caspar.sh)."""
    explicit = (cfg["casparcg"].get("log_dir") or "").strip()
    if explicit:
        return Path(explicit).expanduser()
    lp = "log/"
    try:
        el = ET.parse(cfg["casparcg"].get("config_path", "")).getroot().find("./log-path")
        if el is not None and el.text and el.text.strip():
            lp = el.text.strip()
    except (OSError, ET.ParseError):
        pass
    if os.path.isabs(lp):
        return Path(lp)
    base = None
    if caspar_pid:
        try:
            base = Path(os.readlink(f"/proc/{caspar_pid}/cwd"))
        except OSError:
            pass
    return (base or Path.home() / "casparcgserver") / lp


def _tail(path: Path, keep, n: int) -> tuple[list[str], bool]:
    """Last n lines of path for which keep(line) is true, reading backwards in blocks.
    Returns (lines, more) where more = older matching lines exist (or the scan limit was hit)."""
    out, rest, read, cut = [], b"", 0, False
    with open(path, "rb") as f:
        f.seek(0, os.SEEK_END)
        pos = f.tell()
        while pos > 0 and len(out) < n and read < LOG_SCAN_BYTES:
            step = min(256 << 10, pos)
            pos -= step
            f.seek(pos)
            buf = f.read(step) + rest
            read += step
            parts = buf.split(b"\n")
            rest = parts.pop(0) if pos > 0 else b""   # first piece may be a partial line
            for raw in reversed(parts):
                line = raw.decode("utf-8", "replace").rstrip("\r")
                if line and keep(line):
                    out.append(line)
                    if len(out) >= n:
                        cut = True
                        break
        more = pos > 0 or cut
    out.reverse()
    return out, more


def read_caspar_log(cfg: dict, caspar_pid, name: str | None, lines: int, hide_amcp: bool, level: str) -> dict:
    d = caspar_log_dir(cfg, caspar_pid)
    try:
        files = sorted((p for p in d.iterdir() if p.is_file() and p.suffix == ".log"),
                       key=lambda p: p.stat().st_mtime, reverse=True)
    except OSError as e:
        return {"dir": str(d), "files": [], "file": None, "lines": [], "error": str(e)}
    listing = [{"name": p.name, "size": p.stat().st_size, "mtime": p.stat().st_mtime} for p in files]
    if name:
        pick = next((p for p in files if p.name == name), None)   # only names from the listing
        if pick is None:
            raise FileNotFoundError(name)
    else:   # newest CasparCG log (caspar_YYYY-MM-DD.log), else the newest .log
        pick = next((p for p in files if p.name.startswith("caspar")), files[0] if files else None)
    if pick is None:
        return {"dir": str(d), "files": listing, "file": None, "lines": []}
    min_lv = LEVELS.index(level) if level in LEVELS else 0

    def keep(line: str) -> bool:
        if EMPTY_LINE.fullmatch(line):
            return False
        if hide_amcp and any(k in line for k in AMCP_NOISE):
            return False
        if min_lv:
            i = line.find("] [")   # "[date time] [level]   text"
            lv = line[i + 3:line.find("]", i + 3)] if 0 < i < 40 else ""
            if lv in LEVELS and LEVELS.index(lv) < min_lv:
                return False
            if lv not in LEVELS:   # continuation lines (stack traces) only with "all"
                return False
        return True

    out, more = _tail(pick, keep, max(1, min(LOG_MAX_LINES, lines)))
    return {"dir": str(d), "files": listing, "file": pick.name, "size": pick.stat().st_size,
            "mtime": pick.stat().st_mtime, "lines": out, "more": more}


# ------------------------------------------------------------------ config file
def _fmt(v, ind: int = 0) -> str:
    """JSON like the hand-written file: small objects on one line, big ones expanded."""
    one = json.dumps(v, ensure_ascii=False, separators=(", ", ": "))
    if not isinstance(v, (dict, list)) or (ind > 0 and len(one) + 2 * ind <= 118):
        return "{ " + one[1:-1] + " }" if isinstance(v, dict) and v else one
    pad, inner = "  " * ind, "  " * (ind + 1)
    if isinstance(v, list):
        return "[\n" + ",\n".join(inner + _fmt(x, ind + 1) for x in v) + f"\n{pad}]"
    items = [f'{inner}{json.dumps(k, ensure_ascii=False)}: {_fmt(x, ind + 1)}' for k, x in v.items()]
    if ind == 0:   # top level: a blank line around multi-line sections, as in the hand-written file
        out = []
        for i, it in enumerate(items):
            if i and ("\n" in it or "\n" in items[i - 1]):
                out.append("")
            out.append(it)
        return "{\n" + ",\n".join(out).replace(",\n,\n", ",\n\n") + "\n}"
    return "{\n" + ",\n".join(items) + f"\n{pad}}}"


def current_file_config() -> dict:
    """sendust_player.json merged with the defaults (what the backend uses after a restart)."""
    return config_mod.load()


PRELOAD_MIN, PRELOAD_MAX = 1, 60   # playlist.preload_sec range (s)


def validate(cfg: dict) -> list[str]:
    errs = []
    chans = cfg.get("channels") or []
    if not chans:
        errs.append("재생 채널이 하나도 없습니다")
    seen = {}
    for i, c in enumerate(chans):
        name = c.get("name") or f"#{i + 1}"
        for k in ("clean_out", "osd_out"):
            v = c.get(k)
            if k == "osd_out" and v is None:
                continue
            if not isinstance(v, int) or v < 1:
                errs.append(f"{name}: {k} 는 CasparCG 채널 번호(1 이상)여야 합니다")
                continue
            if v in seen:
                errs.append(f"CasparCG 채널 {v} 를 {seen[v]} 와 {name} 가 함께 씁니다")
            seen[v] = name
        if c.get("tc_mode") not in config_mod.PLAYER_TC_MODES:
            errs.append(f"{name}: tc_mode 는 source / elapsed")
    pre = (cfg.get("playlist") or {}).get("preload_sec", 5)
    if isinstance(pre, bool) or not isinstance(pre, (int, float)) or not PRELOAD_MIN <= pre <= PRELOAD_MAX:
        errs.append(f"playlist.preload_sec 는 {PRELOAD_MIN}~{PRELOAD_MAX} 초")
    port = (cfg.get("http") or {}).get("port")
    if not isinstance(port, int) or not 1 <= port <= 65535:
        errs.append("http.port 가 올바르지 않습니다")
    if cfg.get("auth") and not cfg.get("password"):
        errs.append("인증을 켜려면 비밀번호가 필요합니다")
    errs += macros_mod.validate(cfg)
    errs += serial_remote.validate(cfg)
    return errs


def save_config(new: dict, password: str | None) -> dict:
    """Validate and write sendust_player.json. password: None = keep the current one."""
    cur = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    pw = cur.get("password", "") if password is None else password
    cfg = {}
    for k, v in copy.deepcopy(new).items():   # keep "password" right after "auth"
        if k == "password":
            continue
        cfg[k] = v
        if k == "auth":
            cfg["password"] = pw
    cfg.setdefault("password", pw)
    for i, c in enumerate(cfg.get("channels") or []):
        c["channel_index"] = i   # playback channels are numbered in list order
    errs = validate(cfg)
    if errs:
        raise ValueError("\n".join(errs))
    text = _fmt(cfg) + "\n"
    tmp = CONFIG_PATH.with_name(".sendust_player.json.check")
    tmp.write_text(text, encoding="utf-8")
    try:
        config_mod.load(tmp)   # the same checks the backend runs at start
    except (ValueError, KeyError, TypeError) as e:
        tmp.unlink(missing_ok=True)
        raise ValueError(f"설정 검사 실패: {e}")
    if CONFIG_PATH.exists():
        CONFIG_PATH.with_name("sendust_player.json.bak").write_text(CONFIG_PATH.read_text(encoding="utf-8"), encoding="utf-8")
    tmp.replace(CONFIG_PATH)
    return cfg


def restart_backend():
    """./run.sh restart in its own session, so it outlives this process. Under the systemd service
    (Restart=always) the process just ends itself (SIGTERM = the normal clean shutdown) and systemd
    starts it again -- no sudo needed."""
    if os.environ.get("SENDUST_SYSTEMD"):
        asyncio.get_running_loop().call_later(0.5, os.kill, os.getpid(), signal.SIGTERM)
        return
    subprocess.Popen(["setsid", "--fork", str(ROOT / "run.sh"), "restart"], cwd=str(ROOT),
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


# ------------------------------------------------------------------ CasparCG service
class ServiceError(Exception):
    def __init__(self, msg: str, status: int = 400):
        super().__init__(msg)
        self.status = status


class CasparService:
    def __init__(self, unit: str, caspar_pid):
        self.unit = unit
        self.caspar_pid = caspar_pid   # callable: pid of the running CasparCG server or None

    async def _run(self, *args, timeout: float = 40) -> tuple[int, str]:
        p = await asyncio.create_subprocess_exec(*args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
        try:
            out, _ = await asyncio.wait_for(p.communicate(), timeout)
        except asyncio.TimeoutError:
            p.kill()
            return 124, "timeout"
        return p.returncode, out.decode(errors="replace").strip()

    async def status(self) -> dict:
        rc, out = await self._run(SYSTEMCTL, "show", self.unit, "--property=LoadState,ActiveState,SubState,"
                                  "UnitFileState,MainPID,ExecMainStartTimestamp,FragmentPath", timeout=5)
        st = dict(line.split("=", 1) for line in out.splitlines() if "=" in line)
        pid = self.caspar_pid()
        in_unit = False
        if pid:
            try:
                in_unit = self.unit in Path(f"/proc/{pid}/cgroup").read_text()
            except OSError:
                pass
        installed = st.get("LoadState") == "loaded"
        return {**self._proc_info(pid),
            "unit": self.unit, "installed": installed, "load": st.get("LoadState"),
            "active": st.get("ActiveState"), "sub": st.get("SubState"), "enabled": st.get("UnitFileState"),
            "main_pid": int(st.get("MainPID") or 0) or None, "since": st.get("ExecMainStartTimestamp") or None,
            "path": st.get("FragmentPath") or None,
            "caspar_pid": pid, "external": bool(pid and not in_unit),   # running, but not under the service
            "sudo_ok": await self._sudo_ok() if installed else False,
        }

    @staticmethod
    def _proc_info(pid: int | None) -> dict:
        """Age and memory of the CasparCG process: RSS of the server itself and of the whole tree
        (with the CEF helper processes), as the launcher's Caspar RAM graph counts it."""
        if not pid:
            return {}
        try:
            p = psutil.Process(pid)
            rss = p.memory_info().rss
            tree = rss
            for c in p.children(recursive=True):
                try:
                    tree += c.memory_info().rss
                except psutil.Error:
                    pass
            return {"proc_age_s": max(0, time.time() - p.create_time()), "proc_rss": rss, "proc_tree_rss": tree,
                    "proc_children": len(p.children(recursive=True)), "mem_total": psutil.virtual_memory().total}
        except psutil.Error:
            return {}

    async def _sudo_ok(self) -> bool:
        rc, _ = await self._run("sudo", "-n", "-l", SYSTEMCTL, "start", self.unit, timeout=5)
        return rc == 0

    async def action(self, act: str, ip: str) -> dict:
        if act not in SERVICE_ACTIONS:
            raise ServiceError(f"unknown action {act}")
        st = await self.status()
        log.info("CasparCG service %s requested (client %s)", act, ip)
        if act == "stop" and st["external"] and st["active"] != "active":
            return await self._stop_external(st["caspar_pid"])
        if act in ("start", "restart") and st["external"]:
            raise ServiceError(f"CasparCG 가 서비스 밖에서 실행 중입니다 (pid {st['caspar_pid']}). 먼저 [정지] 하세요", 409)
        if not st["installed"]:
            raise ServiceError(f"{self.unit} 가 설치되지 않았습니다 (deploy/install_casparcg_service.sh)", 503)
        rc, out = await self._run("sudo", "-n", SYSTEMCTL, act, self.unit)
        if rc != 0:
            if "password" in out.lower():
                raise ServiceError("sudo 권한이 없습니다: deploy/install_casparcg_service.sh 로 sudoers 규칙을 설치하세요", 503)
            raise ServiceError(f"systemctl {act} 실패: {out or rc}", 500)
        log.info("CasparCG service %s done", act)
        return await self.status()

    async def _stop_external(self, pid: int) -> dict:
        """CasparCG started by hand (run_caspar.sh / nohup): stop it so the service can take over."""
        log.info("stopping CasparCG pid %d (not under %s)", pid, self.unit)
        try:
            os.kill(pid, signal.SIGTERM)
        except ProcessLookupError:
            return await self.status()
        except PermissionError:
            raise ServiceError(f"pid {pid} 를 정지할 권한이 없습니다", 403)
        t0 = time.monotonic()
        while os.path.exists(f"/proc/{pid}") and time.monotonic() - t0 < 15:
            await asyncio.sleep(0.3)
        if os.path.exists(f"/proc/{pid}"):
            os.kill(pid, signal.SIGKILL)
        await asyncio.sleep(8)   # DeckLink outputs need a moment before another CasparCG can open them
        return await self.status()
