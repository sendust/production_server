"""sendust playlist backend.  Run: ./run.sh  (or .venv/bin/python -m backend.main)"""
import asyncio
import xml.etree.ElementTree as ET
import json
import logging
import time
from contextlib import asynccontextmanager
from pathlib import Path

import os
import shutil

import psutil
import socket
from urllib.parse import quote as urlquote

import uvicorn
from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, RedirectResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import config as config_mod
from . import osc
from .amcp import Amcp, AmcpError
from .auth import COOKIE, MAX_AGE, Auth
from .ext import ExtControl, ExtError
from .config import ROOT
from .common_tc import frames_to_tc, tc_to_frames
from .engine import Engine
from .fsops import Conflict, FsError, Jobs, Roots
from .growing import Growing
from .serial_remote import SerialRemote
from .macros import Macros
from .keyfill import KeyFill
from .media import Media
from .osd import Osd
from . import scenes as scenes_mod
from . import settings as settings_mod
from .player import Player
from .sdi_preview import SdiPreview
from .caspar_mem import CasparMem
from .sysinfo import SysInfo
from .loghub import LogHub
from .version import commit_hash, commit_stamp

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)-7s %(name)s: %(message)s")
log = logging.getLogger("main")

TICK_HZ = 20
DATA = ROOT / "data"


class Hub:
    """WebSocket fan-out. Every client gets a full 'hello' then 'tick' / event messages."""

    def __init__(self):
        self.clients: set[WebSocket] = set()
        self.meta: dict[WebSocket, dict] = {}   # ws -> {ip, page, ch, since} (log viewer client list)

    def add(self, ws: WebSocket, ip: str, page: str, ch: str | None):
        self.clients.add(ws)
        self.meta[ws] = {"ip": ip, "page": page, "ch": ch, "since": time.time()}
        self._clients_changed()

    def drop(self, ws: WebSocket):
        self.clients.discard(ws)
        if self.meta.pop(ws, None) is not None:
            self._clients_changed()

    def client_list(self) -> list[dict]:
        return sorted(self.meta.values(), key=lambda m: (m["ip"], m["since"]))

    def _clients_changed(self):
        try:
            asyncio.get_running_loop().create_task(self.broadcast({"type": "clients", "clients": self.client_list()}))
        except RuntimeError:
            pass

    async def send(self, ws: WebSocket, msg: dict):
        try:
            await ws.send_text(json.dumps(msg, separators=(",", ":")))
        except Exception:
            self.drop(ws)

    async def broadcast(self, msg: dict):
        if self.clients:
            text = json.dumps(msg, separators=(",", ":"))
            for ws in list(self.clients):
                try:
                    await ws.send_text(text)
                except Exception:
                    self.drop(ws)


class JsonStore:
    """Small JSON file (favorites, per-client-IP sessions)."""

    def __init__(self, path: Path, default):
        self.path = path
        try:
            self.data = json.loads(path.read_text())
        except (OSError, ValueError):
            self.data = default

    def save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(f".{self.path.name}.tmp")
        tmp.write_text(json.dumps(self.data, ensure_ascii=False, indent=1))
        tmp.replace(self.path)


class App:
    def __init__(self):
        self.cfg = config_mod.load()
        self.stamp = commit_stamp()
        self.commit = commit_hash()   # version of the code this backend process runs
        self.engine = Engine()
        self.hub = Hub()
        self.loghub = LogHub(self.hub.broadcast)
        logging.getLogger().addHandler(self.loghub)
        self.sysinfo = SysInfo(hist_file=DATA / "sys_history.json")
        self.cmem = CasparMem(DATA / "caspar_mem.json")
        c = self.cfg["casparcg"]
        self.amcp = Amcp(c["host"], c["amcp_port"], on_state=self._amcp_state)
        self.media = Media(c["media_path"])
        self.roots = Roots(c["media_path"], self.cfg["browser"]["lower_root"])
        self.jobs = Jobs(self.roots, self.hub.broadcast)
        self.keyfill = KeyFill(self.roots, self.jobs)
        self.growing = Growing(self._growing_changed)
        self.roots.growing = self.growing
        self.players = [Player(ch, c["video_layer"], self.amcp, self.engine, self.media, self.hub.broadcast,
                               self.cfg["shared_playlist_path"], self.cfg["playlist"]["image_sec"],
                               self.cfg["playlist"]["preload_sec"])
                        for ch in self.cfg["channels"]]
        self.osd = Osd(self.cfg, self.amcp, self.engine, self.players, self.cfg["http"]["port"])
        self.sdi = SdiPreview(self.cfg, self.amcp, self.engine, self.players)
        self.sdi.log_lines = lambda: settings_mod.read_caspar_log(
            self.cfg, self.caspar_pid(), None, 80, True, "error")["lines"]
        self.service = settings_mod.CasparService(self.cfg["casparcg"]["service"], lambda: self.caspar_pid())
        self.auth = Auth(self.cfg)
        self.ext = ExtControl(self)
        self.macros = Macros(self)
        self.serial = SerialRemote(self)
        self.favorites = JsonStore(DATA / "favorites.json", list(self.cfg["browser"].get("favorites", [])))
        self.sessions = JsonStore(DATA / "sessions.json", {})
        self.osc_transport = None

    def player(self, idx: int) -> Player:
        for p in self.players:
            if p.idx == idx:
                return p
        raise HTTPException(404, f"no channel {idx}")

    def _amcp_state(self, connected: bool):
        asyncio.get_event_loop().create_task(self.hub.broadcast({"type": "amcp", "connected": connected}))

    def info(self) -> dict:
        return {
            "api_version": 1, "host": socket.gethostname(), "auth": self.auth.enabled,
            "title": self.cfg["title"], "stamp": self.stamp, "commit": self.commit,
            "channels": self.cfg["channels"], "osd": self.cfg["osd"],
            "zoom_timeline": self.cfg["zoom_timeline"],
            "media_path": str(self.roots.base("media")), "host_root": str(self.roots.base("host")),
            "video_layer": self.cfg["casparcg"]["video_layer"],
            "image_sec": self.cfg["playlist"]["image_sec"],
            "user_button": self.cfg["user_button"],
        }

    def _growing_changed(self, d):
        """A file in folder d started / stopped being written: browsers showing d re-list it."""
        for root, base in self.roots.roots.items():
            if d == base or base in d.parents:
                rel = "" if d == base else self.roots.rel(root, d)
                asyncio.ensure_future(self.hub.broadcast({"type": "fs", "root": root, "dir": rel, "grow": True}))

    async def start(self):
        self.loghub.loop = asyncio.get_running_loop()
        self.growing.start()
        self.sysinfo.start()
        self.osc_transport = await osc.listen(self.cfg["casparcg"]["osc_port"], self.engine.on_osc)
        self.amcp.start()
        await self.ext.start_osc()
        self.serial.start()
        self._ticker = asyncio.create_task(self._tick())
        self._osd_task = asyncio.create_task(self._osd_loop())

    def caspar_age(self) -> float | None:
        """Seconds since the CasparCG server process started (None when not running). The pid is
        cached; /proc is rescanned at most every 5 s while it is missing. CEF helper processes share
        the name, so the main one is the one without --type= on its command line."""
        return time.time() - self._caspar_started if getattr(self, "_caspar_pid", None) else None

    def caspar_pid(self) -> int | None:
        self._caspar_refresh()
        return getattr(self, "_caspar_pid", None)

    def _caspar_refresh(self):
        pid = getattr(self, "_caspar_pid", None)
        if pid and os.path.exists(f"/proc/{pid}"):
            return
        if pid:   # the CasparCG process we knew is gone (crash, stop, restart)
            self._caspar_gone(pid)
        self._caspar_pid = None
        now = time.monotonic()
        if now - getattr(self, "_caspar_scan", 0) < 5:
            return
        self._caspar_scan = now
        for d in os.listdir("/proc"):
            if not d.isdigit():
                continue
            try:
                with open(f"/proc/{d}/comm") as f:   # package: casparcg-server-2.5, own build: casparcg
                    comm = f.read().strip()
                    if not comm.startswith("casparcg") or "scanner" in comm:
                        continue
                with open(f"/proc/{d}/cmdline", "rb") as f:
                    if b"--type=" in f.read():
                        continue
                self._caspar_started = psutil.Process(int(d)).create_time()
                self._caspar_pid = int(d)
                return
            except (OSError, psutil.Error):
                continue

    def _caspar_gone(self, pid: int):
        """Bring backend + UI in line with a CasparCG that went away: every channel is empty now,
        OSC state of the old process is dropped, OSD layers / SDI preview are re-added as soon as
        a new CasparCG answers (osd.ensure / sdi.ensure)."""
        log.warning("CasparCG process %d is gone: clearing channel state", pid)
        self.engine.reset()
        for p in self.players:
            p.caspar_reset("CasparCG stopped")
            p.pl_changed()
        self.osd._last_try.clear()
        self.sdi.reset_after_restart()

    def sys_msg(self) -> dict:
        snap = self.engine.snapshot()
        self._caspar_refresh()
        try:
            du = shutil.disk_usage(self.roots.base("media"))
            disk = {"total": du.total, "free": du.free}
        except OSError:
            disk = None
        last = self.sysinfo.hist[-1] if self.sysinfo.hist else None
        pid = getattr(self, "_caspar_pid", None)
        self.cmem.tick(pid, getattr(self, "_caspar_started", None) if pid else None)
        return {"type": "sys", "sys": self.sysinfo.snapshot, "amcp": self.amcp.responsive, "media_disk": disk,
                "hist_last": last,   # newest graph sample; the launcher appends it once (by its t)
                "caspar_age": self.caspar_age(),
                "caspar_mem": self.cmem.msg(),   # RSS now + growth per hour (launcher)
                "players": [{"idx": p.idx, "name": p.name, "status": p.status(),
                             "clip": p.loaded["name"] if p.loaded else None} for p in self.players],
                "osc": snap["osc_alive"], "caspar_channels": {n: {"format": c["format"], "alive": c["alive"]}
                                                              for n, c in snap["channels"].items()}}

    async def _osd_loop(self):
        while True:
            await asyncio.sleep(1)
            await self.hub.broadcast(self.sys_msg())
            for name, fn in (("osd", self.osd.ensure), ("sdi", self.sdi.ensure)):
                try:
                    await fn()
                except Exception as e:  # keep the loop alive whatever happens
                    log.warning("%s ensure: %s", name, e)

    async def stop(self):
        self._ticker.cancel()
        self._osd_task.cancel()
        await self.amcp.stop()
        self.ext.stop()
        self.serial.stop()
        self.sysinfo.stop()
        self.growing.stop()
        self.cmem.save()
        if self.osc_transport:
            self.osc_transport.close()

    async def _tick(self):
        last, last_t = -1, 0.0
        while True:
            await asyncio.sleep(1 / TICK_HZ)
            now = time.monotonic()
            # on every OSC change, and at least every 0.5 s so a silent CasparCG shows up as offline
            if self.engine.version != last or not self.engine.osc_last or now - last_t >= 0.5:
                last, last_t = self.engine.version, now
                for p in self.players:
                    asyncio.create_task(p.on_tick())
                await self.hub.broadcast(self.tick_msg())

    def full_snapshot(self, p: Player) -> dict:
        s = p.snapshot()
        s["osd_state"] = self.osd.state(p)
        s["sdi_preview"] = self.sdi.state(p)
        return s

    def tick_msg(self) -> dict:
        peaks = self.engine.take_peaks()
        players = []
        for p in self.players:
            s = p.snapshot()
            s["volume"] = peaks.get(p.clean, [])
            s["osd_state"] = self.osd.state(p)
            s["sdi_preview"] = self.sdi.state(p)
            players.append(s)
        return {"type": "tick", "engine": self.engine.snapshot(), "amcp": self.amcp.responsive, "players": players}


app_state = App()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    await app_state.start()
    yield
    await app_state.stop()


api = FastAPI(title="sendust playlist", lifespan=lifespan)

if app_state.cfg["gang"].get("allow_origins"):
    # gang control UI served from another host calls this API from the browser (X-Api-Key)
    api.add_middleware(CORSMiddleware, allow_origins=app_state.cfg["gang"]["allow_origins"],
                       allow_methods=["*"], allow_headers=["*"])


@api.middleware("http")
async def auth_guard(request: Request, call_next):
    a = app_state.auth
    if a.enabled and request.method != "OPTIONS":
        path = request.url.path
        if not a.allowed(path, client_ip(request), request.cookies.get(COOKIE), request.headers.get("x-api-key")):
            if path.startswith(("/api/", "/media/", "/raw/", "/ws")):
                return JSONResponse({"detail": "login required"}, status_code=401)
            nxt = path + (f"?{request.url.query}" if request.url.query else "")
            return RedirectResponse(f"/login.html?next={urlquote(nxt)}")
    return await call_next(request)


def ws_allowed(ws: WebSocket) -> bool:
    return app_state.auth.allowed(ws.url.path, client_ip(ws), ws.cookies.get(COOKIE), ws.headers.get("x-api-key"))


class Login(BaseModel):
    password: str


@api.post("/api/v1/login")
async def login(b: Login, request: Request):
    if not app_state.auth.enabled:
        return {"ok": True, "auth": False}
    if not app_state.auth.check_password(b.password):
        log.warning("login failed from %s", client_ip(request))
        await asyncio.sleep(1)   # slow down guessing
        raise HTTPException(401, "wrong password")
    r = JSONResponse({"ok": True})
    r.set_cookie(COOKIE, app_state.auth.make_token(), max_age=MAX_AGE, httponly=True, samesite="lax")
    log.info("login from %s", client_ip(request))
    return r


@api.post("/api/v1/logout")
async def logout():
    r = JSONResponse({"ok": True})
    r.delete_cookie(COOKIE)
    return r


# ---------------------------------------------------------------- external control (MCU / show controller)
@api.api_route("/ext/v1/macro/{name}", methods=["GET", "POST"], response_class=PlainTextResponse)
async def ext_macro(name: str, request: Request, key: str | None = None):
    """Run a macro (backend/macros.py) -- registered before /ext/v1/{n}/{cmd}."""
    ext = app_state.ext
    try:
        ext.check(client_ip(request), key or request.headers.get("x-api-key"))
        ext.run_macro(name, f"http {client_ip(request)}")
        return PlainTextResponse("OK\n")
    except ExtError as e:
        return PlainTextResponse(f"ERR {e}\n", status_code=e.status)


@api.api_route("/ext/v1/{n}/clip/{k}", methods=["GET", "POST"], response_class=PlainTextResponse)
async def ext_clip(n: int, k: int, request: Request, key: str | None = None):
    """Play the k-th clip of channel n's list now."""
    return await ext_cmd(n, "clip", request, key, k)


@api.api_route("/ext/v1/{n}/{cmd}", methods=["GET", "POST"], response_class=PlainTextResponse)
async def ext_cmd(n: int, cmd: str, request: Request, key: str | None = None, arg: int | None = None):
    ext = app_state.ext
    try:
        ext.check(client_ip(request), key or request.headers.get("x-api-key"))
        if cmd == "status":
            return PlainTextResponse(ext.status(n))
        return PlainTextResponse(await ext.run(n, cmd, f"http {client_ip(request)}", arg) + "\n")
    except ExtError as e:
        return PlainTextResponse(f"ERR {e}\n", status_code=e.status)
    except AmcpError as e:
        return PlainTextResponse(f"ERR casparcg {e.text or e}\n", status_code=502)
    except (ValueError, OSError, RuntimeError) as e:
        return PlainTextResponse(f"ERR {e}\n", status_code=400)


@api.get("/api/v1/logs")
async def logs(limit: int = 500):
    return {"logs": app_state.loghub.recent(max(1, min(2000, limit)))}


@api.get("/api/v1/sys")
async def sys_info():
    return app_state.sys_msg()


@api.get("/api/v1/status")
async def status_all():
    """Compact state of every channel (gang control polls this)."""
    out = []
    for p in app_state.players:
        s = p.snapshot()
        ld = p.loaded
        out.append({
            "idx": p.idx, "n": p.idx + 1, "name": p.name, "status": s["status"], "pos": s["pos"],
            "clip": ld["file"] if ld else None, "in": ld["in"] if ld else None, "out": ld["out"] if ld else None,
            "fps": ld["info"]["fps"] if ld else None, "loop_mode": p.loop_mode, "playlist_play": p.pl.enabled,
            "current_id": p.pl.current_id, "items": sum(1 for i in p.pl.items if i["type"] == "clip"),
        })
    return {"host": socket.gethostname(), "amcp": app_state.amcp.responsive,
            "osc": app_state.engine.snapshot()["osc_alive"], "channels": out}


def client_ip(req: Request | WebSocket) -> str:
    return req.client.host if req.client else "unknown"


@api.get("/api/v1/info")
async def get_info():
    return app_state.info()


@api.get("/api/v1/engine")
async def get_engine():
    return {"engine": app_state.engine.snapshot(), "amcp": app_state.amcp.responsive}


class RawCmd(BaseModel):
    cmd: str


@api.post("/api/v1/amcp")
async def raw_amcp(body: RawCmd):
    try:
        return {"ok": True, "data": await app_state.amcp.send(body.cmd)}
    except AmcpError as e:
        raise HTTPException(502, str(e))


# ---------------------------------------------------------------- media
@api.get("/api/v1/media/list")
async def media_list(dir: str = ""):
    try:
        return {"dir": dir, "root": str(app_state.media.root), "items": app_state.media.list_dir(dir)}
    except (ValueError, OSError) as e:
        raise HTTPException(400, str(e))


@api.get("/api/v1/media/probe")
async def media_probe(file: str):
    try:
        return await app_state.media.probe(file)
    except (ValueError, OSError, RuntimeError) as e:
        raise HTTPException(400, str(e))


class ScenesReq(BaseModel):
    file: str
    frame: int
    before: float = 5
    after: float = 5


@api.post("/api/v1/media/scenes")
async def media_scenes(b: ScenesReq):
    """Scene score + audio peak per source frame around `frame` (see scenes.py)."""
    try:
        info = await app_state.media.probe(b.file)
        t0 = time.monotonic()
        r = await scenes_mod.analyse(app_state.media.abs(b.file), info, b.frame, b.before, b.after)
        r["file"] = b.file
        r["elapsed"] = round(time.monotonic() - t0, 2)
        log.info("scenes %s frame %d -> %d frames, %d cuts>=0.3 in %.2fs", b.file, b.frame, len(r["frames"]),
                 sum(1 for _, s in r["frames"] if s >= 0.3), r["elapsed"])
        return r
    except (ValueError, OSError, RuntimeError, scenes_mod.SceneError) as e:
        log.warning("scenes %s frame %d failed: %s", b.file, b.frame, e)
        raise HTTPException(400, str(e))


# ---------------------------------------------------------------- channels
@api.get("/api/v1/ch/{idx}")
async def ch_state(idx: int):
    p = app_state.player(idx)
    snap = p.snapshot()
    snap["osd_state"] = app_state.osd.state(p)
    snap["sdi_preview"] = app_state.sdi.state(p)
    return {"player": snap, "playlist": p.pl.view(), "logs": list(p.logs)}


class ChCmd(BaseModel):
    file: str | None = None
    files: list[str] | None = None
    frame: int | None = None
    delta: int | None = None
    fin: int | None = None
    fout: int | None = None
    on: bool | None = None
    mode: str | None = None
    id: str | None = None
    ids: list[str] | None = None
    at: int | None = None
    slot: str | None = None
    name: str | None = None


CH_ACTIONS = {
    "load": lambda p, b: p.load(b.file, b.fin, b.fout),
    "cue": lambda p, b: p.cue(b.id, play=bool(b.on)),
    "play": lambda p, b: p.play(),
    "pause": lambda p, b: p.pause(),
    "toggle": lambda p, b: p.toggle(),
    "seek": lambda p, b: p.seek(b.frame or 0),
    "step": lambda p, b: p.step(b.delta or 0),
    "top": lambda p, b: p.top(),
    "next": lambda p, b: p.load_next(1),
    "prev": lambda p, b: p.load_next(-1),
    "mark_in": lambda p, b: p.mark_in(b.frame),
    "mark_out": lambda p, b: p.mark_out(b.frame),
    "marks": lambda p, b: p.set_marks(b.fin, b.fout),
    "clear_marks": lambda p, b: p.clear_marks(),
    "loop": lambda p, b: p.set_loop_mode(b.mode or "none"),
    "eject": lambda p, b: p.eject(),
}


class SdiCmd(BaseModel):
    on: bool
    source: str | None = None   # clean | osd (default: osd when the channel has one)


@api.post("/api/v1/ch/{idx}/sdi_preview")
async def ch_sdi_preview(idx: int, b: SdiCmd):
    p = app_state.player(idx)
    try:
        await app_state.sdi.set(p, b.on, b.source)
    except AmcpError as e:
        raise HTTPException(502, str(e))
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"ok": True, "sdi_preview": app_state.sdi.state(p)}


class TcModeCmd(BaseModel):
    mode: str   # source | elapsed


@api.post("/api/v1/ch/{idx}/tc_mode")
async def ch_tc_mode(idx: int, b: TcModeCmd):
    """Big TC of the playback window: MXF timecode or elapsed from mark-in. Saved in
    sendust_player.json (channels[].tc_mode) and pushed to every window of the channel."""
    p = app_state.player(idx)
    if b.mode not in config_mod.PLAYER_TC_MODES:
        raise HTTPException(400, f"mode must be one of {config_mod.PLAYER_TC_MODES}")
    try:
        config_mod.save_channel_value(p.idx, "tc_mode", b.mode)
    except (OSError, ValueError) as e:
        raise HTTPException(500, f"config save: {e}")
    for ch in app_state.cfg["channels"]:
        if ch["channel_index"] == p.idx:
            ch["tc_mode"] = b.mode
    await app_state.hub.broadcast({"type": "tc_mode", "ch": p.idx, "mode": b.mode})
    return {"ok": True, "mode": b.mode}


@api.post("/api/v1/ch/{idx}/{action}")
async def ch_action(idx: int, action: str, body: ChCmd | None = None):
    p = app_state.player(idx)
    fn = CH_ACTIONS.get(action)
    if fn is None:
        raise HTTPException(404, f"unknown action {action}")
    body = body or ChCmd()
    if action == "load" and not body.file:
        raise HTTPException(400, "file required")
    try:
        await fn(p, body)
    except AmcpError as e:
        raise HTTPException(502, str(e))
    except (ValueError, OSError, RuntimeError) as e:
        p.logmsg(f"{action} failed: {e}", "error")
        raise HTTPException(400, str(e))
    return {"ok": True, "player": app_state.full_snapshot(p)}


@api.post("/api/v1/ch/{idx}/playlist/{op}")
async def ch_playlist(idx: int, op: str, body: ChCmd | None = None):
    p = app_state.player(idx)
    try:
        return await p.pl_cmd(op, body or ChCmd())
    except AmcpError as e:
        raise HTTPException(502, str(e))
    except (ValueError, OSError, RuntimeError, KeyError) as e:
        p.logmsg(f"playlist {op} failed: {e}", "error")
        raise HTTPException(400, str(e))


# ---------------------------------------------------------------- file browser
def _fs_guard(fn):
    try:
        return fn()
    except Conflict as e:
        raise HTTPException(409, {"message": str(e), "conflicts": e.names})
    except (FsError, ValueError) as e:
        raise HTTPException(400, str(e))
    except OSError as e:
        raise HTTPException(400, f"{e.strerror or e}: {e.filename or ''}")


@api.get("/api/v1/fs/list")
async def fs_list(root: str, dir: str = ""):
    items = await asyncio.to_thread(_fs_guard, lambda: app_state.roots.list(root, dir))
    writable = _fs_guard(lambda: os.access(app_state.roots.abs(root, dir), os.W_OK | os.X_OK))
    return {"root": root, "dir": dir, "base": str(app_state.roots.base(root)), "items": items, "writable": writable}


class FsCmd(BaseModel):
    root: str
    dir: str = ""
    name: str | None = None
    path: str | None = None
    paths: list[str] = []
    dst_root: str | None = None
    dst_dir: str = ""
    overwrite: bool = False


async def _fs_changed(root: str, dir: str):
    await app_state.hub.broadcast({"type": "fs", "root": root, "dir": dir})


@api.post("/api/v1/fs/mkdir")
async def fs_mkdir(b: FsCmd):
    r = _fs_guard(lambda: app_state.roots.mkdir(b.root, b.dir, b.name or ""))
    await _fs_changed(b.root, b.dir)
    return {"ok": True, "path": r}


@api.post("/api/v1/fs/rename")
async def fs_rename(b: FsCmd):
    r = _fs_guard(lambda: app_state.roots.rename(b.root, b.path or "", b.name or ""))
    await _fs_changed(b.root, b.dir)
    return {"ok": True, "path": r}


@api.post("/api/v1/fs/copy")
async def fs_copy(b: FsCmd):
    return _fs_guard(lambda: app_state.jobs.transfer(False, b.root, b.paths, b.dst_root or b.root, b.dst_dir, b.overwrite))


@api.post("/api/v1/fs/move")
async def fs_move(b: FsCmd):
    return _fs_guard(lambda: app_state.jobs.transfer(True, b.root, b.paths, b.dst_root or b.root, b.dst_dir, b.overwrite))


@api.post("/api/v1/fs/delete")
async def fs_delete(b: FsCmd):
    return _fs_guard(lambda: app_state.jobs.delete(b.root, b.paths))


@api.get("/api/v1/fs/jobs")
async def fs_jobs():
    return {"jobs": app_state.jobs.list()}


@api.post("/api/v1/fs/jobs/{jid}/cancel")
async def fs_job_cancel(jid: int):
    app_state.jobs.cancel(jid)
    return {"ok": True}


@api.put("/api/v1/fs/upload")
async def fs_upload(request: Request, root: str, dir: str = "", name: str = "", overwrite: bool = False):
    """Raw-body streaming upload (client: XHR PUT with the File as body)."""
    def target():
        from .fsops import _check_name
        _check_name(name)
        d = app_state.roots.abs(root, dir)
        if not d.is_dir():
            raise FsError("destination is not a directory")
        t = d / name
        if t.exists() and not overwrite:
            raise Conflict([name])
        return t
    t = _fs_guard(target)
    tmp = t.with_name(f".{t.name}.upload")
    size = 0
    try:
        with open(tmp, "wb") as f:
            async for chunk in request.stream():
                await asyncio.to_thread(f.write, chunk)
                size += len(chunk)
        tmp.replace(t)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    log.info("upload %s (%d bytes) from %s", t, size, client_ip(request))
    await _fs_changed(root, dir)
    return {"ok": True, "size": size}


class KeyFillCmd(BaseModel):
    root: str
    path: str
    dst_dir: str = ""
    fps: str = "29.97"
    overwrite: bool = False


@api.post("/api/v1/keyfill/probe")
async def keyfill_probe(b: KeyFillCmd):
    """Media browser "Key/Fill 분리하기": source check (alpha, sequence) and output names."""
    return await asyncio.to_thread(_fs_guard, lambda: app_state.keyfill.probe(b.root, b.path, b.dst_dir))


@api.post("/api/v1/keyfill/start")
async def keyfill_start(b: KeyFillCmd, request: Request):
    log.info("key/fill %s:%s -> media:/%s by %s", b.root, b.path, b.dst_dir, client_ip(request))
    return _fs_guard(lambda: app_state.keyfill.start(b.root, b.path, b.dst_dir, b.fps, b.overwrite))


@api.get("/api/v1/fs/favorites")
async def fav_get():
    return {"favorites": app_state.favorites.data}


class Favorites(BaseModel):
    favorites: list[dict]


@api.post("/api/v1/fs/favorites")
async def fav_set(b: Favorites):
    app_state.favorites.data = b.favorites
    app_state.favorites.save()
    await app_state.hub.broadcast({"type": "favorites", "favorites": b.favorites})
    return {"ok": True}


# ---------------------------------------------------------------- per-client-IP session (UI prefs)
@api.get("/api/v1/session")
async def session_get(request: Request):
    return {"ip": client_ip(request), "session": app_state.sessions.data.get(client_ip(request), {})}


@api.post("/api/v1/session")
async def session_set(request: Request):
    body = await request.json()
    ip = client_ip(request)
    s = app_state.sessions.data.setdefault(ip, {})
    s.update(body if isinstance(body, dict) else {})
    s["seen"] = int(time.time())
    app_state.sessions.save()
    return {"ok": True}


# ---------------------------------------------------------------- OSD overlay
def osd_view(p: Player, cfg: dict) -> tuple[dict, tuple, int | None]:
    """Everything the OSD overlay shows, computed here; the page only puts the strings on screen.
    Returns (view, state, frame): state changes (load, pause, seek, marks) are pushed at once."""
    status = p.status()
    ld = p.loaded
    # TC kind follows the playback window (channels[].tc_mode): source = MXF TC, elapsed = IN is 0
    mode = next((c.get("tc_mode") for c in app_state.cfg["channels"] if c["channel_index"] == p.idx), None) or "source"
    if not ld:
        return {"st": status, "name": None, "tc": None, "mode": mode}, (status, None, mode), None
    i, tcc = ld["info"], cfg["timecode"]
    fps = i.get("fps") or [30000, 1001]
    name = ld["name"] if cfg["filename"].get("enabled", True) else None
    tc, pos = None, p.position()
    if tcc.get("enabled", True) and pos is not None and not (i["kind"] == "image" and mode == "source"):
        if status == "playing":   # OSC position is up to a frame old; offset_frames = output delay
            pos += p.pos_age() * fps[0] / fps[1] + cfg.get("offset_frames", 0)
            if p.loop_mode != "single":
                pos = min(pos, ld["out"] - 1)
        pos = int(pos)
        if mode == "source":
            n = tc_to_frames(i.get("tc_start"), fps) + pos
        else:
            n = max(0, pos - ld["in"])
        tc = frames_to_tc(n, fps, i.get("drop", False))
    state = (status, ld["file"], ld["in"], ld["out"], None if status == "playing" else pos, mode)
    return {"st": status, "name": name, "tc": tc, "mode": mode}, state, pos


def osd_layout(cfg: dict, name: str) -> dict:
    tcc = cfg["timecode"]
    return {"box": bool(cfg.get("box")), "name": name,
            "tc": {k: tcc[k] for k in ("x", "y", "size")},
            "label": "TC" if tcc.get("label") else "",   # red = file TC, white = elapsed (view.mode)
            "fname": {k: cfg["filename"][k] for k in ("x", "y", "size")}}


@api.get("/sse/osd")
async def sse_osd(request: Request, ch: int = 0):
    """Server-sent events for the CasparCG HTML overlay (osd.html):
    `layout` once (and after /osd/reload), then `view` {st, name, tc} whenever what is on screen
    changes -- at most every osd.update_frames source frames while playing, at once on a state change."""
    p = app_state.player(ch)

    def ev(kind: str, data: dict) -> str:
        return f"event: {kind}\ndata: {json.dumps(data, separators=(',', ':'), ensure_ascii=False)}\n\n"

    async def gen():
        yield "retry: 1000\n\n"
        cfg, last_view, last_state, last_pos, sent_at, chk = None, None, None, None, 0.0, 0.0
        while True:
            now = time.monotonic()
            if now - chk >= 1:
                chk = now
                if await request.is_disconnected():
                    return
            if app_state.cfg["osd"] is not cfg:   # first time or after /osd/reload
                cfg = app_state.cfg["osd"]
                last_view = None
                yield ev("layout", osd_layout(cfg, p.name))
            view, state, pos = osd_view(p, cfg)
            every = max(1, int(cfg.get("update_frames", 4)))
            # playing: every `every` source frames (counted, not timed, so the steps are even)
            if view != last_view and (state != last_state or pos is None or last_pos is None
                                      or abs(pos - last_pos) >= every):
                last_view, last_state, last_pos, sent_at = view, state, pos, now
                yield ev("view", view)
            elif now - sent_at >= 15:   # keep-alive so a dead connection is noticed
                sent_at = now
                yield ": ka\n\n"
            await asyncio.sleep(0.01)

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


# ---------------------------------------------------------------- settings page
@api.get("/api/v1/settings")
async def get_settings():
    """Config as it is in sendust_player.json (password not sent), CasparCG detection, service state."""
    try:
        cfg = settings_mod.current_file_config()
    except (OSError, ValueError) as e:
        raise HTTPException(500, f"sendust_player.json: {e}")
    pw = bool(cfg.pop("password", ""))
    return {"config": cfg, "password_set": pw, "running": app_state.cfg["channels"] == cfg["channels"],
            "detect": settings_mod.detect(cfg, app_state.engine), "service": await app_state.service.status(),
            "install_cmd": f"sudo {ROOT}/deploy/install_casparcg_service.sh", "info": app_state.info()}


class SettingsSave(BaseModel):
    config: dict
    password: str | None = None   # None = keep the current password


@api.post("/api/v1/settings")
async def save_settings(b: SettingsSave, request: Request):
    try:
        saved = settings_mod.save_config(b.config, b.password)
    except ValueError as e:
        raise HTTPException(400, str(e))
    # preload time needs no restart: applies from the next preload on every channel
    pre = float((saved.get("playlist") or {}).get("preload_sec", app_state.cfg["playlist"]["preload_sec"]))
    if pre != app_state.cfg["playlist"]["preload_sec"]:
        app_state.cfg["playlist"]["preload_sec"] = pre
        for p in app_state.players:
            p.preload_sec = pre
        log.info("playlist preload time -> %.1f s (applied live)", pre)
    # macros, UDP packets and the audio layer apply at once (read from cfg on every run)
    app_state.cfg["macros"] = saved.get("macros") or []
    app_state.cfg["udp_packets"] = saved.get("udp_packets") or []
    app_state.cfg["casparcg"]["audio_layer"] = (saved.get("casparcg") or {}).get("audio_layer", 30)
    # serial remote: ports, protocols and channel assignment apply at once
    app_state.serial.apply(saved.get("serial") or {"ports": [], "protocols": []}, saved.get("channels") or [])
    log.info("settings saved (client %s); backend restart applies them", client_ip(request))
    return {"ok": True, "restart_required": True}


@api.post("/api/v1/backend/restart")
async def backend_restart(request: Request):
    log.warning("backend restart requested (client %s)", client_ip(request))
    settings_mod.restart_backend()
    return {"ok": True}


@api.get("/api/v1/caspar/service")
async def caspar_service():
    return await app_state.service.status()


@api.get("/api/v1/caspar/channels")
async def caspar_channels():
    """Output channels of casparcg.config (channel count, video-mode, DeckLink device) for the editor."""
    return settings_mod.caspar_channels_model(app_state.cfg["casparcg"]["config_path"], app_state.caspar_pid())


class CasparChannels(BaseModel):
    channels: list[dict]


@api.post("/api/v1/caspar/channels")
async def caspar_channels_save(b: CasparChannels, request: Request):
    path = app_state.cfg["casparcg"]["config_path"]
    try:
        r = settings_mod.write_caspar_channels(path, b.channels)
    except PermissionError:
        raise HTTPException(403, f"{path} 에 쓸 권한이 없습니다")
    except (ValueError, ET.ParseError) as e:
        raise HTTPException(400, str(e))
    log.warning("casparcg.config output channels changed by %s: %s (applies after a CasparCG restart)",
                client_ip(request), ", ".join(f"{c.get('video_mode')}/DL{c.get('device')}" for c in b.channels))
    return {**r, **settings_mod.caspar_channels_model(path, app_state.caspar_pid())}


@api.get("/api/v1/serial")
async def serial_status():
    """Serial remote: open state of each port, last received frames, devices present, actions."""
    return app_state.serial.view()


class UdpTest(BaseModel):
    name: str = ""
    host: str
    port: int
    format: str = "hex"
    data: str = ""


@api.post("/api/v1/udp/test")
async def udp_test(b: UdpTest, request: Request):
    """Settings page [테스트 전송]: send a UDP packet definition as it is on the page (unsaved too)."""
    from . import udp_out
    try:
        n = udp_out.send(b.model_dump())
    except (ValueError, OSError) as e:
        raise HTTPException(400, str(e))
    log.info("UDP test %s -> %s:%d %d bytes (client %s)", b.name, b.host, b.port, n, client_ip(request))
    return {"ok": True, "bytes": n}


class SerialTest(BaseModel):
    protocol: str
    code: str


@api.post("/api/v1/serial/test")
async def serial_test(b: SerialTest, request: Request):
    """Settings page [테스트]: run a protocol command as if received on the ports using that protocol."""
    r = app_state.serial.test(b.protocol, b.code)
    log.warning("serial TEST %s %s by %s -> %s", b.protocol, b.code, client_ip(request), r)
    return {"ok": True, "ports": r}


class MacroTest(BaseModel):
    name: str


@api.post("/api/v1/macro/test")
async def macro_test(b: MacroTest, request: Request):
    """Settings page [테스트]: run a saved macro now."""
    try:
        r = app_state.macros.run(b.name, f"TEST {client_ip(request)}")
    except KeyError:
        raise HTTPException(404, f"매크로 {b.name} 가 저장되어 있지 않습니다")
    log.warning("macro TEST %s by %s -> %s", b.name, client_ip(request), r)
    return {"ok": True, **r}


@api.get("/api/v1/macro/audio_info")
async def macro_audio_info(path: str):
    """Settings page: is `path` usable for an audio row (media folder, audio only, <= 10 s)?"""
    from . import macros as macros_mod
    try:
        d = await asyncio.to_thread(macros_mod.audio_check, app_state.cfg["casparcg"]["media_path"], path)
        return {"ok": True, "duration": d}
    except ValueError as e:
        return {"ok": False, "error": str(e)}


@api.get("/api/v1/caspar/config")
async def caspar_config_get():
    """Whole casparcg.config as text (settings page: direct editor)."""
    try:
        return settings_mod.caspar_config_raw(app_state.cfg["casparcg"]["config_path"])
    except OSError as e:
        raise HTTPException(404, f"{app_state.cfg['casparcg']['config_path']}: {e.strerror or e}")


class CasparConfigText(BaseModel):
    text: str
    mtime: str | int | None = None   # st_mtime_ns the editor loaded, as a string (too long for a JS number); None = overwrite


@api.post("/api/v1/caspar/config")
async def caspar_config_save(b: CasparConfigText, request: Request):
    path = app_state.cfg["casparcg"]["config_path"]
    try:
        r = settings_mod.write_caspar_config_raw(path, b.text, b.mtime)
    except PermissionError:
        raise HTTPException(403, f"{path} 에 쓸 권한이 없습니다")
    except FileExistsError as e:
        raise HTTPException(409, str(e))
    except ValueError as e:
        raise HTTPException(400, str(e))
    if r["backup"]:
        log.warning("casparcg.config edited as text by %s (applies after a CasparCG restart)", client_ip(request))
    return r


@api.get("/api/v1/caspar/log")
async def caspar_log(file: str | None = None, lines: int = 500, hide_amcp: bool = True, level: str = "trace"):
    """Tail of a CasparCG log file (settings page log viewer)."""
    try:
        return await asyncio.to_thread(settings_mod.read_caspar_log, app_state.cfg, app_state.caspar_pid(),
                                       file, lines, hide_amcp, level)
    except FileNotFoundError:
        raise HTTPException(404, "no such log file")


@api.post("/api/v1/caspar/service/{action}")
async def caspar_service_action(action: str, request: Request):
    try:
        return await app_state.service.action(action, client_ip(request))
    except settings_mod.ServiceError as e:
        raise HTTPException(e.status, str(e))


@api.post("/api/v1/osd/reload")
async def osd_reload():
    """Re-read the osd section of sendust_player.json; the overlay pages get the new layout over SSE."""
    try:
        app_state.cfg["osd"] = config_mod.load()["osd"]
    except (OSError, ValueError) as e:
        raise HTTPException(400, str(e))
    return {"ok": True, "osd": app_state.cfg["osd"]}


# ---------------------------------------------------------------- websocket
@api.websocket("/ws")
async def ws_endpoint(ws: WebSocket):
    if not ws_allowed(ws):
        await ws.close(code=4401)
        return
    await ws.accept()
    hub = app_state.hub
    hub.add(ws, client_ip(ws), ws.query_params.get("page", "?")[:20], ws.query_params.get("ch"))
    hello = app_state.tick_msg()
    hello.update(type="hello", info=app_state.info(),
                 logs={p.idx: list(p.logs)[-50:] for p in app_state.players},
                 playlists={p.idx: p.pl.view() for p in app_state.players},
                 jobs=app_state.jobs.list(), favorites=app_state.favorites.data,
                 sys=app_state.sys_msg(), syslog=app_state.loghub.recent(300), clients=hub.client_list())
    if ws.query_params.get("page") == "launcher":   # the graphs start with the last 60 s
        hello["sys_hist"] = app_state.sysinfo.history()
        hello["caspar_mem_hist"] = app_state.cmem.samples
    await hub.send(ws, hello)
    try:
        while True:
            await ws.receive_text()  # client->server traffic goes through REST; keep socket open
    except WebSocketDisconnect:
        pass
    finally:
        hub.drop(ws)


# Local media over HTTP Range (skill web-file-browser §3): GET + HEAD (mpv / VLC probe with HEAD),
# inline disposition, a real MIME type. Starlette's FileResponse answers "Range: bytes=a-b" with 206.
RAW_TYPES = {".mxf": "application/mxf", ".mov": "video/quicktime", ".mp4": "video/mp4", ".m4v": "video/mp4",
             ".ts": "video/mp2t", ".m2ts": "video/mp2t", ".mts": "video/mp2t", ".mkv": "video/x-matroska",
             ".mpg": "video/mpeg", ".mpeg": "video/mpeg", ".avi": "video/x-msvideo", ".webm": "video/webm",
             ".wav": "audio/wav", ".mp3": "audio/mpeg", ".mp2": "audio/mpeg", ".aac": "audio/aac", ".flac": "audio/flac",
             ".m4a": "audio/mp4", ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".tga": "image/x-tga",
             ".bmp": "image/bmp", ".gif": "image/gif", ".tif": "image/tiff", ".tiff": "image/tiff"}


def raw_response(p: Path) -> FileResponse:
    if not p.is_file():
        raise HTTPException(404, "not found")
    return FileResponse(p, media_type=RAW_TYPES.get(p.suffix.lower(), "application/octet-stream"),
                        content_disposition_type="inline", filename=p.name, headers={"Cache-Control": "no-cache"})


@api.api_route("/media/{path:path}", methods=["GET", "HEAD"])
async def media_file(path: str):
    """CasparCG media (VGA preview reads MXF GOPs with Range requests; external players stream + seek)."""
    try:
        p = app_state.media.abs(path)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return raw_response(p)


@api.api_route("/raw/{root}/{path:path}", methods=["GET", "HEAD"])
async def raw_file(root: str, path: str):
    """A file of either media-browser panel (root = media | host), confined to that root."""
    try:
        p = app_state.roots.abs(root, path)
    except FsError as e:
        raise HTTPException(403, str(e))
    return raw_response(p)


@api.get("/")
async def root():
    return RedirectResponse("/launcher.html")


api.mount("/", StaticFiles(directory=ROOT / "www", html=True), name="www")


def main():
    h = app_state.cfg["http"]
    uvicorn.run(api, host=h["host"], port=h["port"], log_level="warning", timeout_graceful_shutdown=2)


if __name__ == "__main__":
    main()
