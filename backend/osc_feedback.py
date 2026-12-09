"""OSC status feedback: push the playback state to subscribed OSC clients (Companion, TouchOSC,
show controllers, tally boxes).

Subscribe (on ext_control.osc_port, same allow_ips rule as the commands):
  /sendust/subscribe [i port]     state goes to <sender ip>:<port> (no argument = the sender's source
                                  port) for SUB_TTL s; send it again to keep it (e.g. every 60 s)
  /sendust/unsubscribe [i port]   stop now
  /sendust/status [i port]        send everything once now (subscribed or not)

Sent from the OSC control port, every TICK s, only values that changed since the last send to that
client; everything again on subscribe / status and every FULL_EVERY s (UDP may drop a packet).

Per channel n (PLAY n, 1-based), prefix /sendust/<n>/:
  state s        PLAY | STOP | UNLOAD | OFFLINE     (STOP = paused, at the end, or loading)
  status ss      <playing | paused | ended | loading | empty | offline> <channel name>
  playing i      1 while playing, else 0            (one-number tally)
  clip s         file name of the loaded clip ("" = nothing loaded)
  timecode s     timecode of the current frame (file start TC + position) HH:MM:SS:FF (";" = drop)
  elapsed s      from the clip's IN point          remaining s   to the OUT point (last frame = 0)
  duration s     OUT - IN                          remaining_sec f   seconds left (0.1 s steps)
  playlist i     playlist play (auto next) 1 = on, 0 = off
  item i         n-th clip of the list (# column, PAUSE rows not counted), 0 = not from the list
  items i        clips in the list                 next s   the clip after the current one ("" = none)
  loop s         none | single | playlist          name s   channel name
Global: /sendust/channels i <count> (on a full send only).
"""
import asyncio
import logging
import time

from . import osc
from .common_tc import frames_to_tc, tc_to_frames

log = logging.getLogger("ext")

SUB_TTL = 600        # s a subscription lives without renewal
MAX_SUBS = 32
TICK = 0.1           # s between sends (timecode at 10 Hz)
FULL_EVERY = 5.0     # s between full re-sends per client

STATE = {"playing": "PLAY", "paused": "STOP", "ended": "STOP", "loading": "STOP",
         "empty": "UNLOAD", "offline": "OFFLINE"}


def channel_state(p) -> dict:
    """address suffix -> args tuple for one player."""
    st = p.status()
    ld = p.loaded
    clips = [it for it in p.pl.items if it.get("type") == "clip"]
    cur = p.pl.current_id
    item = next((k + 1 for k, it in enumerate(clips) if it["id"] == cur), 0)
    nxt = p.pl.next_clip(cur, wrap=p.loop_mode == "playlist") if cur and p.pl.index(cur) >= 0 else None
    d = {"state": STATE.get(st, st.upper()), "status": st, "playing": int(st == "playing"),
         "playlist": int(bool(p.pl.enabled)), "item": item, "items": len(clips),
         "next": nxt["name"] if nxt else "", "loop": p.loop_mode, "name": p.name}
    if ld:
        i = ld["info"]
        fps, drop = i["fps"], i["drop"]
        pos = p.position()
        pos = ld["in"] if pos is None else pos
        left = max(0, ld["out"] - pos - 1)
        d.update(clip=ld["name"],
                 timecode=frames_to_tc(tc_to_frames(i.get("tc_start"), fps) + pos, fps, drop),
                 elapsed=frames_to_tc(max(0, pos - ld["in"]), fps, drop),
                 remaining=frames_to_tc(left, fps, drop),
                 duration=frames_to_tc(max(0, ld["out"] - ld["in"]), fps, drop),
                 remaining_sec=round(left * fps[1] / fps[0], 1))
    else:
        d.update(clip="", timecode="", elapsed="", remaining="", duration="", remaining_sec=0.0)
    out = {k: (v,) for k, v in d.items()}
    out["status"] = (st, p.name)
    return out


class Feedback:
    def __init__(self, app):
        self.app = app
        self.subs: dict[tuple, dict] = {}   # (ip, port) -> {"exp", "last": {addr: args}, "full_t"}
        self.task: asyncio.Task | None = None

    def start(self):
        if not self.task:
            self.task = asyncio.get_running_loop().create_task(self._loop())

    def stop(self):
        if self.task:
            self.task.cancel()
            self.task = None

    @staticmethod
    def _target(ip: str, src, args) -> tuple | None:
        port = args[0] if args and isinstance(args[0], (int, float)) and not isinstance(args[0], bool) else None
        port = int(port) if port else (src[1] if src else 0)
        return (ip, port) if 0 < port < 65536 else None

    def on_osc(self, cmd: str, ip: str, src, args) -> None:
        """/sendust/subscribe | unsubscribe | status (already allowed by ExtControl.check)."""
        t = self._target(ip, src, args)
        if not t:
            log.warning("OSC %s from %s: bad port %r", cmd, ip, args)
            return
        if cmd == "unsubscribe":
            if self.subs.pop(t, None):
                log.info("OSC feedback: %s:%s unsubscribed", *t)
            return
        if cmd == "status":
            self._send(t, self._state(), {}, full=True)
            if t in self.subs:
                self.subs[t]["full_t"] = time.monotonic()
            return
        now = time.monotonic()
        if t not in self.subs:
            if len(self.subs) >= MAX_SUBS:
                log.warning("OSC feedback: %s:%s refused, %d subscribers already", *t, MAX_SUBS)
                return
            self.subs[t] = {"last": {}, "full_t": 0.0}
            log.info("OSC feedback: %s:%s subscribed (%d s, renew to keep)", *t, SUB_TTL)
        self.subs[t]["exp"] = now + SUB_TTL
        self.subs[t]["full_t"] = 0.0   # full send on the next tick

    def _state(self) -> dict:
        out = {"/sendust/channels": (len(self.app.players),)}
        for p in self.app.players:
            try:
                for k, v in channel_state(p).items():
                    out[f"/sendust/{p.idx + 1}/{k}"] = v
            except Exception as e:  # a half-loaded player must not stop the feedback
                log.debug("OSC feedback %s: %s", p.name, e)
        return out

    def _send(self, t: tuple, state: dict, last: dict, full: bool) -> None:
        tr = self.app.ext.transport
        if not tr:
            return
        for addr, args in state.items():
            if full or (addr != "/sendust/channels" and last.get(addr) != args):
                try:
                    tr.sendto(osc.encode(addr, args), t)
                except OSError as e:
                    log.debug("OSC feedback to %s:%s: %s", *t, e)
                    return
                last[addr] = args

    async def _loop(self):
        while True:
            await asyncio.sleep(TICK)
            if not self.subs:
                continue
            now = time.monotonic()
            for t in [t for t, s in self.subs.items() if s["exp"] < now]:
                del self.subs[t]
                log.info("OSC feedback: %s:%s expired (no renewal in %d s)", *t, SUB_TTL)
            state = self._state()
            for t, s in self.subs.items():
                full = now - s["full_t"] >= FULL_EVERY
                if full:
                    s["full_t"] = now
                self._send(t, state, s["last"], full)

    def view(self) -> list:
        now = time.monotonic()
        return [{"ip": t[0], "port": t[1], "expires_in": round(s["exp"] - now)} for t, s in self.subs.items()]
