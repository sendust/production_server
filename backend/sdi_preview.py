"""SDI preview: a CasparCG ffmpeg (STREAM) consumer per playback channel -> RTSP into mediamtx ->
WebRTC (WHEP) in the browser (www/sdi.html).

CasparCG 2.5 ffmpeg consumer facts (verified on nagoya1):
- options are CasparCG style: -format rtsp, -codec:v, -filter:v, -preset:v ... (-f / -vf are not understood)
- '-an' is not supported, and its argument parser takes the NEXT token as the value of any option,
  so an audio stream is always created; the default (16 ch AAC) fails to open. Audio is therefore reduced
  to mono Opus 32k (negligible), and the viewer only receives the video track.

Failure handling: CasparCG answers ADD OK even when the encoder cannot open (no NVENC device, driver /
library mismatch after an update ...); the consumer just never shows up in OSC. So after an ADD the
consumer gets VERIFY_SEC to appear. If it does not, the preview goes into an error state with the reason
from the CasparCG log and is NOT retried (it used to be re-added every 5 s forever); switching the
preview off and on again clears it. A consumer that was running and disappears later (CasparCG restart)
is re-added once.
"""
import asyncio
import logging
import re
import time
from datetime import datetime

from .amcp import Amcp, AmcpError
from .engine import Engine

log = logging.getLogger("sdi")

# The consumer gets 59.94 progressive frames (one per field) from the 1080i5994 channel: keeping every
# other one gives 29.97p without combing and without a deinterlacer. Measured CasparCG CPU while ON:
#   fps only, 1920x1080 (NVENC converts BGRA on the GPU)  +330 %   <- default
#   fps + scale 960x540 fast_bilinear                      +420 %
#   yadif + fps + scale 960x540                            +950 %
DEFAULT_ARGS = ("-format rtsp -rtsp_transport tcp -filter:v fps=30000/1001 "
                "-codec:v h264_nvenc -preset:v p1 -tune:v ull -bf:v 0 -g:v 30 -b:v 3M "
                "-filter:a pan=mono|c0=c0 -codec:a libopus -b:a 32k")
VERIFY_SEC = 6.0    # an added consumer must be reported by OSC within this time
LOG_LINE = re.compile(r"^\[(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d(?:\.\d+)?)\] \[(\w+)\]\s*(.*)$")


class SdiPreview:
    def __init__(self, cfg: dict, amcp: Amcp, engine: Engine, players: list):
        self.cfg = cfg["sdi_preview"]
        self.amcp, self.engine, self.players = amcp, engine, players
        self.want: dict[int, str | None] = {p.idx: None for p in players}   # idx -> 'clean'|'osd'|None
        self._last_try: dict[int, float] = {}
        self._added_wall: dict[int, float] = {}   # time.time() of the last ADD (to match log lines)
        self._ok: dict[int, bool] = {}           # consumer seen running after the last ADD
        self.error: dict[int, str | None] = {}   # idx -> reason; set = no more retries
        self.log_lines = None   # callable -> recent CasparCG log lines at level >= error (set by main)

    def path(self, idx: int) -> str:
        return f"{self.cfg.get('path_prefix', 'sendust_ch')}{idx}"

    def url(self, idx: int) -> str:
        return f"{self.cfg['rtsp_base'].rstrip('/')}/{self.path(idx)}"

    def _channel(self, p, source: str | None) -> int:
        return p.osd if source == "osd" and p.osd else p.clean

    def _ports(self, ch: int, url: str) -> list[str]:
        outs = self.engine.outputs(ch)
        return [port for port, o in outs.items() if o.get("consumer") == "ffmpeg" and o.get("file/path") == url]

    def state(self, p) -> dict:
        src = self.want.get(p.idx)
        url = self.url(p.idx)
        active_ch = next((c for c in {p.clean, p.osd} if c and self._ports(c, url)), None)
        return {"enabled": src is not None, "source": src, "active": active_ch is not None, "channel": active_ch,
                "path": self.path(p.idx), "webrtc_port": self.cfg.get("webrtc_port", 8889),
                "error": self.error.get(p.idx) if src is not None else None}

    async def set(self, p, on: bool, source: str | None = None):
        source = source or ("osd" if p.osd else "clean")
        if source not in ("clean", "osd"):
            raise ValueError("source must be clean or osd")
        if source == "osd" and not p.osd:
            raise ValueError("this channel has no OSD output")
        await self._remove_all(p)
        self.want[p.idx] = source if on else None
        self._last_try.pop(p.idx, None)
        self._ok.pop(p.idx, None)
        self.error.pop(p.idx, None)
        if on:
            await self._add(p)
        p.logmsg(f"SDI preview {'ON (' + source + ')' if on else 'OFF'}")

    async def _remove_all(self, p):
        url = self.url(p.idx)
        for ch in {p.clean, p.osd}:
            if not ch:
                continue
            for port in self._ports(ch, url):
                try:
                    await self.amcp.send(f"REMOVE {ch}-{port}")
                except AmcpError as e:
                    log.warning("remove %s-%s: %s", ch, port, e)

    async def _add(self, p):
        ch = self._channel(p, self.want[p.idx])
        args = self.cfg.get("args") or DEFAULT_ARGS
        self._last_try[p.idx] = time.monotonic()
        self._added_wall[p.idx] = time.time()
        await self.amcp.send(f"ADD {ch} STREAM {self.url(p.idx)} {args}")
        log.info("SDI preview ch%d -> %s", ch, self.url(p.idx))

    def reset_after_restart(self):
        """CasparCG process gone: wanted previews are added again to the new one (once each)."""
        self._last_try.clear()
        for idx, src in self.want.items():
            if src is not None and not self.error.get(idx):
                self._ok[idx] = True

    def _reason(self, idx: int) -> str:
        """ffmpeg's own words from the CasparCG log since the last ADD, e.g.
        'h264_nvenc: OpenEncodeSessionEx failed: unsupported device (2) / No capable devices found'."""
        try:
            lines = self.log_lines() if self.log_lines else []
        except Exception as e:  # log not readable: still report the failure
            log.debug("caspar log: %s", e)
            lines = []
        since = self._added_wall.get(idx, 0) - 1
        msgs = []
        for line in lines:
            m = LOG_LINE.match(line)
            if not m or "[ffmpeg]" not in m.group(3):
                continue
            try:
                t = datetime.strptime(m.group(1)[:19], "%Y-%m-%d %H:%M:%S").timestamp()
            except ValueError:
                continue
            if t < since:
                continue
            txt = re.sub(r"\[ffmpeg\]\s*", "", m.group(3))
            txt = re.sub(r"\[(\w+) @ 0x[0-9a-f]+\]\s*", r"\1: ", txt).strip()
            if txt and txt not in msgs:
                msgs.append(txt)
        return " / ".join(msgs[-3:]) or "CasparCG STREAM consumer did not start (see the CasparCG log)"

    async def ensure(self):
        """Watch wanted consumers: confirm a new one, report one that never starts (no retry), re-add once
        one that was running and disappeared (CasparCG restart)."""
        if not self.amcp.responsive:
            return
        now = time.monotonic()
        for p in self.players:
            src = self.want.get(p.idx)
            if src is None or self.error.get(p.idx):
                continue
            active = self.state(p)["active"]
            age = now - self._last_try.get(p.idx, 0)
            if active:
                if age >= VERIFY_SEC:
                    self._ok[p.idx] = True
                continue
            if age < VERIFY_SEC:
                continue   # just added: wait for OSC
            if self._ok.get(p.idx):   # was running: add once more
                self._ok[p.idx] = False
                try:
                    await self._add(p)
                except AmcpError as e:
                    log.warning("SDI preview re-add failed: %s", e)
                continue
            reason = await asyncio.to_thread(self._reason, p.idx)
            self.error[p.idx] = reason
            log.warning("SDI preview ch%d failed, not retrying: %s", p.idx + 1, reason)
            p.logmsg(f"SDI preview 실패: {reason}", "error")
