"""External control for buttons, MCUs and show controllers.

Two transports, same command set (channel n = PLAY n, 1-based):

  HTTP   GET|POST /ext/v1/<n>/<command>[?key=<key>]      -> 200 "OK"      | 4xx "ERR <reason>"
         GET      /ext/v1/<n>/status[?key=<key>]         -> key=value lines (text/plain)
  OSC    UDP <osc_port>, address /sendust/<n>/<command>  (no reply; an int/float argument 0 = button
         release and is ignored, so momentary buttons that send 1 then 0 fire once)
  macros HTTP GET|POST /ext/v1/macro/<name>[?key=]  ·  OSC /sendust/macro/<name>   (backend/macros.py)
  status OSC /sendust/subscribe [i port] -> state pushed to the sender   (backend/osc_feedback.py)

Commands: play pause toggle top next prev aux1 aux2 (+ stop = pause, eject, cue = load the current item)
  playlist            playlist play (auto next) on <-> off;  playlist_on / playlist_off set it
  clip <k>            play the k-th clip of the list now (# column, PAUSE rows not counted):
                      OSC /sendust/<n>/clip i <k>  or  /sendust/<n>/clip/<k>  ·  HTTP /ext/v1/<n>/clip/<k>
aux1/aux2 are mapped in sendust_player.json (ext_control.aux1 / aux2) to one of the other commands (not clip).
Auth: HTTP needs ext_control.key (if set) as ?key= or header X-Api-Key. OSC has no key field, so it is
limited by ext_control.allow_ips only (which, if set, also limits HTTP).
"""
import asyncio
import logging

from . import osc
from .common_tc import frames_to_tc
from .osc_feedback import Feedback

log = logging.getLogger("ext")

COMMANDS = ("play", "pause", "stop", "toggle", "top", "next", "prev", "eject", "cue", "aux1", "aux2",
            "playlist", "playlist_on", "playlist_off", "clip")
FEEDBACK = ("subscribe", "unsubscribe", "status")   # /sendust/<cmd> (backend/osc_feedback.py)


class ExtError(Exception):
    def __init__(self, status: int, msg: str):
        super().__init__(msg)
        self.status = status


class ExtControl:
    def __init__(self, app):
        self.app = app
        self.transport = None
        self.feedback = Feedback(app)

    @property
    def cfg(self) -> dict:
        return self.app.cfg["ext_control"]

    def check(self, ip: str, key: str | None):
        if not self.cfg.get("enabled", True):
            raise ExtError(403, "external control disabled")
        allow = self.cfg.get("allow_ips") or []
        if allow and ip not in allow and ip not in ("127.0.0.1", "::1"):
            raise ExtError(403, f"ip {ip} not allowed")
        want = self.cfg.get("key") or ""
        if want and key != want:
            raise ExtError(401, "bad key")

    def player(self, n: int):
        for p in self.app.players:
            if p.idx == n - 1:
                return p
        raise ExtError(404, f"no channel {n}")

    async def run(self, n: int, cmd: str, src: str, arg=None) -> str:
        """arg = clip number for "clip"."""
        cmd = cmd.lower()
        if cmd not in COMMANDS:
            raise ExtError(404, f"unknown command {cmd}")
        p = self.player(n)
        if cmd in ("aux1", "aux2"):
            mapped = (self.cfg.get(cmd) or "").lower()
            if not mapped:
                raise ExtError(409, f"{cmd} not assigned")
            if mapped not in COMMANDS or mapped.startswith("aux") or mapped == "clip":
                raise ExtError(500, f"{cmd} mapped to invalid command {mapped}")
            cmd = mapped
        if cmd == "clip":
            return await self._clip(p, arg, src)
        p.logmsg(f"EXT {cmd.upper()} ({src})")
        if cmd.startswith("playlist"):
            on = {"playlist_on": True, "playlist_off": False}.get(cmd, not p.pl.enabled)
            if bool(p.pl.enabled) != on:
                p.pl.enabled = on
                p.pl.changed()
                p.pl_changed()
            p.logmsg(f"playlist play {'ON' if on else 'OFF'} ({src})")
        elif cmd == "play":
            await p.play()
        elif cmd in ("pause", "stop"):
            await p.pause()
        elif cmd == "toggle":
            await p.toggle()
        elif cmd == "top":
            await p.top()
        elif cmd == "next":
            await p.load_next(1)
        elif cmd == "prev":
            await p.load_next(-1)
        elif cmd == "eject":
            await p.eject()
        elif cmd == "cue":
            cur = p.pl.get(p.pl.current_id) or p.pl.next_clip(None, wrap=False, skip_pause=True)
            if not cur:
                raise ExtError(409, "playlist empty")
            await p.cue(cur["id"])
        return "OK"

    async def _clip(self, p, arg, src: str) -> str:
        try:
            k = int(arg)
        except (TypeError, ValueError):
            raise ExtError(400, "clip needs a number (1 = first clip)")
        clips = [it for it in p.pl.items if it.get("type") == "clip"]
        if not 1 <= k <= len(clips):
            p.logmsg(f"{k}번 클립 재생 ({src}): 리스트에 클립이 {len(clips)}개뿐입니다", "warning")
            raise ExtError(409, f"no clip {k} (list has {len(clips)})")
        p.logmsg(f"{k}번 클립 재생: {clips[k - 1]['name']} ({src})")
        await p.cue(clips[k - 1]["id"], play=True)
        return "OK"

    def run_macro(self, name: str, src: str) -> dict:
        if not self.cfg.get("enabled", True):
            raise ExtError(403, "external control disabled")
        try:
            return self.app.macros.run(name, src)
        except KeyError:
            raise ExtError(404, f"no macro {name}")

    def status(self, n: int) -> str:
        p = self.player(n)
        s = p.snapshot()
        ld = p.loaded
        lines = {"ch": n, "name": p.name, "status": s["status"], "loop": p.loop_mode,
                 "playlist_play": int(p.pl.enabled)}
        if ld:
            i = ld["info"]
            pos = s["pos"] if s["pos"] is not None else ld["in"]
            lines.update(clip=ld["name"], frame=pos, in_frame=ld["in"], out_frame=ld["out"],
                         elapsed=frames_to_tc(max(0, pos - ld["in"]), i["fps"], i["drop"]),
                         remaining=frames_to_tc(max(0, ld["out"] - pos - 1), i["fps"], i["drop"]))
        clips = [it for it in p.pl.items if it["type"] == "clip"]
        cur = next((k for k, it in enumerate(clips) if it["id"] == p.pl.current_id), None)
        lines["item"] = f"{cur + 1 if cur is not None else 0}/{len(clips)}"
        return "".join(f"{k}={v}\n" for k, v in lines.items())

    # ---- OSC -----------------------------------------------------------------
    async def start_osc(self):
        port = self.cfg.get("osc_port")
        if not port or not self.cfg.get("enabled", True):
            return
        self.transport = await osc.listen(int(port), self._on_osc)
        self.feedback.start()
        log.info("OSC control on udp/%s  (/sendust/<n>/<command>, /sendust/subscribe for status)", port)

    def _on_osc(self, addr: str, args: list, src=None):
        parts = [x for x in addr.split("/") if x]
        if not parts or parts[0] != "sendust":
            return
        ip = src[0] if src else "?"
        if len(parts) == 2 and parts[1] in FEEDBACK:
            try:
                self.check(ip, self.cfg.get("key") or None)
            except ExtError as e:
                log.warning("OSC %s from %s refused: %s", parts[1], ip, e)
                return
            self.feedback.on_osc(parts[1], ip, src, args)
            return
        if len(parts) >= 4 and parts[1] == "ch":     # also accept /sendust/ch/<n>/<command>[/<k>]
            parts = [parts[0]] + parts[2:]
        clip = None
        if len(parts) == 4 and parts[2] == "clip" and parts[3].isdigit():   # /sendust/<n>/clip/<k>
            clip, parts = int(parts[3]), parts[:3]
        if len(parts) != 3 or not (parts[1].isdigit() or parts[1] == "macro"):
            return
        num = args[0] if args and isinstance(args[0], (int, float)) and not isinstance(args[0], bool) else None
        if num == 0:
            return   # button release
        if parts[2] == "clip" and clip is None:
            clip = num   # /sendust/<n>/clip i <k>
        try:
            # OSC carries no key: it is limited by allow_ips only (keep the port inside the LAN)
            self.check(ip, self.cfg.get("key") or None)
        except ExtError as e:
            log.warning("OSC from %s refused: %s", ip, e)
            return
        if parts[1] == "macro":
            try:
                self.run_macro(parts[2], f"osc {ip}")
            except ExtError as e:
                log.warning("OSC macro %s from %s: %s", parts[2], ip, e)
            return
        asyncio.get_running_loop().create_task(self._osc_run(int(parts[1]), parts[2], ip, clip))

    async def _osc_run(self, n: int, cmd: str, ip: str, arg=None):
        try:
            await self.run(n, cmd, f"osc {ip}", arg)
        except Exception as e:  # report, never crash the UDP handler
            log.warning("OSC %s/%s from %s: %s", n, cmd, ip, e)

    def stop(self):
        self.feedback.stop()
        if self.transport:
            self.transport.close()
