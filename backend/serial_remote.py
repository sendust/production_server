"""Serial-port remote control (RS-232 / RS-422 buttons, GPI boxes).

Everything is defined in sendust_player.json (settings page):

  serial.ports      [{name, device, baud, bytesize, parity, stopbits, timeout_ms, protocol, enabled}]
  serial.protocols  [{name, length, order, commands: [{code, action, delay_ms, anchor, packet}]}]
                    the same code on several rows = salvo: all its actions, in table order, at once
  serial.udp_packets [{name, host, port, format, data}]   (backend/udp_out.py), action "udp" + packet

Salvo timing: each row starts delay_ms (default 0) after its anchor, without waiting for the rows
before it:
  anchor "cmd"   the moment the serial command was received
  anchor "play"  the moment the playback channel is seen actually playing after the command (OSC):
                 a newly loaded clip running from its IN, or a paused clip resumed. Nothing within
                 PLAY_WAIT_SEC = the row is skipped (logged). A UDP row is sent once per command, on
                 the first assigned channel that starts (and with anchor "cmd" even with no channel).
  channels[n].serial  = a port name, "" = this playback channel takes no serial control

A protocol is a fixed-length frame of `length` bytes with no start / end byte or checksum. The bytes are
collected until `length` have arrived; when the next byte comes more than timeout_ms after the first one
of an unfinished frame, the partial frame is thrown away (resync after noise or a lost byte).
`order` rearranges the received bytes before matching ("2 1" = second byte first, 1-based; empty =
as received). The result, as lowercase hex ("33bb"), is looked up in `commands`; the action runs on
every playback channel that has this port assigned.

The port is opened with termios directly (no pyserial), raw 8N1-style, non-blocking, and read from the
asyncio loop (add_reader), so it costs nothing while idle. USB adapters (/dev/ttyUSB*, /dev/ttyACM*,
/dev/serial/by-id/*) and PCI / on-board UARTs (/dev/ttyS*) are the same to this code. A port that
fails to open or is unplugged is retried every RETRY_SEC."""
import asyncio
import glob
import logging
import os
import pwd
import termios
import time
from collections import deque

from . import udp_out

log = logging.getLogger("serial")

RETRY_SEC = 3.0
PLAY_WAIT_SEC = 10.0   # anchor "play": give up when the channel has not started by then
POLL_SEC = 0.002
MAX_DELAY_MS = 600_000
ANCHORS = {"cmd": "명령 수신", "play": "PLAY 시작"}
ACTIONS = {   # action -> description (settings page)
    "play": "재생", "pause": "일시정지", "toggle": "재생/일시정지 전환", "load": "LOAD (= CUE, 선택/현재 클립 로드)",
    "prev": "PREV (이전 클립 로드, 일시정지 대기)", "next": "NEXT (다음 클립 로드, 일시정지 대기)",
    "top": "IN 으로", "eject": "EJECT", "playlist": "Playlist play 체크 토글", "altcm": "대체광고 (아직 구현 안 됨)",
    **{f"clip{n}": f"playlist {n}번 클립 재생" for n in range(1, 5)},
    "udp": "UDP 패킷 전송",   # + "packet": a serial.udp_packets name
}
BAUDS = (1200, 2400, 4800, 9600, 19200, 38400, 57600, 115200, 230400)
_BAUD = {b: getattr(termios, f"B{b}") for b in BAUDS if hasattr(termios, f"B{b}")}
_CSIZE = {5: termios.CS5, 6: termios.CS6, 7: termios.CS7, 8: termios.CS8}

def list_devices() -> list[dict]:
    """Serial devices present: USB adapters (stable /dev/serial/by-id names first) and UARTs that exist."""
    out, seen = [], set()
    for p in sorted(glob.glob("/dev/serial/by-id/*")):
        real = os.path.realpath(p)
        out.append({"device": p, "label": f"USB · {os.path.basename(p)} ({os.path.basename(real)})"})
        seen.add(real)
    for p in sorted(glob.glob("/dev/ttyUSB*") + glob.glob("/dev/ttyACM*"), key=_natural):
        if p not in seen:
            out.append({"device": p, "label": f"USB · {os.path.basename(p)}"})
    for p in sorted(glob.glob("/dev/ttyS*"), key=_natural):
        try:   # ttyS0..31 always exist; type 0 = no UART behind it
            if open(f"/sys/class/tty/{os.path.basename(p)}/type").read().strip() == "0":
                continue
        except OSError:
            continue
        out.append({"device": p, "label": f"UART (PCI / on-board) · {os.path.basename(p)}"})
    return out


def _natural(p: str):
    head = p.rstrip("0123456789")
    return head, int(p[len(head):] or 0)


def parse_order(order: str, length: int) -> list[int] | None:
    """"2 1" -> [1, 0]; empty -> None (as received). Raises ValueError when not a permutation of 1..length."""
    s = (order or "").replace(",", " ").split()
    if not s:
        return None
    idx = [int(x) - 1 for x in s]
    if sorted(idx) != list(range(length)):
        raise ValueError(f"바이트 순서 '{order}' 는 1~{length} 를 한 번씩 써야 합니다")
    return idx


def validate(cfg: dict) -> list[str]:
    errs = []
    s = cfg.get("serial") or {}
    protos = {}
    for i, p in enumerate(s.get("protocols") or []):
        n = p.get("name") or f"#{i + 1}"
        if n in protos:
            errs.append(f"프로토콜 이름 '{n}' 이 두 번 있습니다")
        L = p.get("length")
        if not isinstance(L, int) or not 1 <= L <= 64:
            errs.append(f"프로토콜 {n}: 길이는 1~64 바이트")
            continue
        try:
            parse_order(p.get("order", ""), L)
        except ValueError as e:
            errs.append(f"프로토콜 {n}: {e}")
        codes = set()
        pk_names = {x.get("name") for x in s.get("udp_packets") or []}
        for c in p.get("commands") or []:
            code = (c.get("code") or "").lower().replace(" ", "")
            try:
                if len(bytes.fromhex(code)) != L:
                    raise ValueError
            except ValueError:
                errs.append(f"프로토콜 {n}: 코드 '{c.get('code')}' 는 {L} 바이트 16진수여야 합니다")
                continue
            # one code may carry several actions (salvo, run in table order); the same row twice is a mistake
            key = (code, c.get("action"), c.get("packet") if c.get("action") == "udp" else None,
                   c.get("delay_ms") or 0, c.get("anchor") or "cmd")
            if key in codes:
                errs.append(f"프로토콜 {n}: 코드 {code} 에 같은 기능 '{row_label(c)}' 가 두 번 있습니다")
            codes.add(key)
            d = c.get("delay_ms", 0)
            if isinstance(d, bool) or not isinstance(d, (int, float)) or not 0 <= d <= MAX_DELAY_MS:
                errs.append(f"프로토콜 {n}: 코드 {code} 의 지연 {d} 는 0~{MAX_DELAY_MS} ms")
            if (c.get("anchor") or "cmd") not in ANCHORS:
                errs.append(f"프로토콜 {n}: 코드 {code} 의 기준 '{c.get('anchor')}' 는 cmd 또는 play")
            if c.get("action") == "udp" and c.get("packet") not in pk_names:
                errs.append(f"프로토콜 {n}: 코드 {code} 의 UDP 패킷 '{c.get('packet')}' 이 없습니다")
            if c.get("action") not in ACTIONS:
                errs.append(f"프로토콜 {n}: 코드 {code} 의 기능 '{c.get('action')}' 를 알 수 없습니다")
        protos[n] = p
    pk_seen = set()
    for i, pk in enumerate(s.get("udp_packets") or []):
        n = pk.get("name") or ""
        if not n:
            errs.append(f"UDP 패킷 #{i + 1}: 이름이 없습니다")
        elif n in pk_seen:
            errs.append(f"UDP 패킷 이름 '{n}' 이 두 번 있습니다")
        pk_seen.add(n)
        try:
            udp_out.check(pk)
        except ValueError as e:
            errs.append(f"UDP 패킷 {n}: {e}")
    ports = set()
    for i, p in enumerate(s.get("ports") or []):
        n = p.get("name") or ""
        if not n:
            errs.append(f"시리얼 포트 #{i + 1}: 이름이 없습니다")
        if n in ports:
            errs.append(f"시리얼 포트 이름 '{n}' 이 두 번 있습니다")
        ports.add(n)
        if not p.get("device"):
            errs.append(f"시리얼 포트 {n}: 장치를 고르세요")
        if p.get("baud") not in _BAUD:
            errs.append(f"시리얼 포트 {n}: 속도 {p.get('baud')} 는 지원하지 않습니다")
        if p.get("bytesize", 8) not in _CSIZE or p.get("parity", "N") not in ("N", "E", "O") or p.get("stopbits", 1) not in (1, 2):
            errs.append(f"시리얼 포트 {n}: 데이터 비트 / 패리티 / 정지 비트가 올바르지 않습니다")
        t = p.get("timeout_ms", 50)
        if isinstance(t, bool) or not isinstance(t, (int, float)) or not 1 <= t <= 5000:
            errs.append(f"시리얼 포트 {n}: 수신 timeout 은 1~5000 ms")
        if p.get("protocol") not in protos:
            errs.append(f"시리얼 포트 {n}: 프로토콜 '{p.get('protocol')}' 이 없습니다")
    for c in cfg.get("channels") or []:
        if c.get("serial") and c["serial"] not in ports:
            errs.append(f"{c.get('name')}: 시리얼 포트 '{c['serial']}' 가 없습니다")
    return errs


def row_label(r: dict) -> str:
    """'clip1', 'udp:GPI_ON +500ms', 'play PLAY+40ms' (receive monitor, logs)."""
    a = r.get("action") or "?"
    if a == "udp":
        a = f"udp:{r.get('packet')}"
    d, play = r.get("delay_ms") or 0, r.get("anchor") == "play"
    if play:
        a += f" PLAY+{d:g}ms"
    elif d:
        a += f" +{d:g}ms"
    return a


async def sleep_until(t: float):
    while (left := t - time.monotonic()) > 0:
        await asyncio.sleep(left)


def play_snap(p) -> dict:
    fg = p.fg()
    return {"loaded": p.loaded, "playing": p.status() == "playing", "path": fg.get("path"), "pos": p.position()}


def _started(p, snap: dict, t0: float) -> float | None:
    """When p is seen playing because of the command (see wait_play), else None."""
    if p.status() != "playing":
        return None
    now = time.monotonic()
    age = p.engine.key_age(p.clean, p.layer, "time")
    t_osc = now - age if age is not None else now   # when CasparCG reported that frame
    ld = p.loaded
    if ld is not snap["loaded"]:   # a new LOAD / PLAY: CasparCG must report the new producer
        if p.fg().get("path") != snap["path"]:
            return max(t_osc, t0)
        # same file again: CasparCG keeps the path, so the restart shows as the position jumping back
        # to the new IN (not merely being near it -- the old clip may itself be near its start)
        pos, old = p.position(), snap["pos"]
        near = lambda x: x is not None and ld["in"] <= x <= ld["in"] + p._src_fps() * 0.5
        if not p._is_image() and near(pos) and (not near(old) or pos < old) \
                and t_osc >= getattr(p, "_changed_at", 0):
            return max(t_osc, t0)
        return None
    if not snap["playing"]:        # resumed
        return max(t_osc, t0)
    return None                    # was playing the same thing: wait for a load


async def wait_play(snaps: list, t0: float) -> float | None:
    """Monotonic time the first of the channels started playing after the command, or None."""
    while snaps and time.monotonic() - t0 < PLAY_WAIT_SEC:
        for p, snap in snaps:
            t = _started(p, snap, t0)
            if t is not None:
                return t
        await asyncio.sleep(POLL_SEC)
    return None


class Port:
    def __init__(self, mgr: "SerialRemote", pc: dict, proto: dict):
        self.mgr, self.pc, self.proto = mgr, pc, proto
        self.name = pc["name"]
        self.length = int(proto["length"])
        self.order = parse_order(proto.get("order", ""), self.length)
        # code -> [row, ...]: several rows with the same code = a salvo, fired in table order
        self.cmds: dict[str, list[dict]] = {}
        for c in proto.get("commands") or []:
            self.cmds.setdefault((c["code"] or "").lower().replace(" ", ""), []).append(c)
        self.timeout = float(pc.get("timeout_ms", 50)) / 1000
        self.fd = -1
        self.buf = bytearray()
        self.t_first = 0.0
        self.error = ""
        self.opened_at = None
        self.frames = 0
        self.dropped = 0
        self._retry = None

    # ---- open / close ------------------------------------------------------------
    def open(self):
        self._retry = None
        dev = self.pc["device"]
        try:
            fd = os.open(dev, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
        except OSError as e:
            hint = " — 백엔드 사용자를 dialout 그룹에 넣어야 합니다" if e.errno == 13 else ""
            return self._fail(f"{dev}: {e.strerror}{hint}")
        try:
            a = termios.tcgetattr(fd)
            a[0] = termios.IGNBRK | (termios.INPCK if self.pc.get("parity", "N") != "N" else 0)   # iflag: raw
            a[1] = 0                                                                             # oflag
            cflag = termios.CREAD | termios.CLOCAL | _CSIZE[int(self.pc.get("bytesize", 8))]
            if self.pc.get("parity", "N") != "N":
                cflag |= termios.PARENB | (termios.PARODD if self.pc["parity"] == "O" else 0)
            if int(self.pc.get("stopbits", 1)) == 2:
                cflag |= termios.CSTOPB
            a[2] = cflag
            a[3] = 0                                                                             # lflag: no echo / canon / signals
            a[4] = a[5] = _BAUD[int(self.pc["baud"])]
            a[6][termios.VMIN], a[6][termios.VTIME] = 0, 0
            termios.tcsetattr(fd, termios.TCSANOW, a)
            termios.tcflush(fd, termios.TCIFLUSH)
            asyncio.get_running_loop().add_reader(fd, self._read)
        except (OSError, termios.error, KeyError) as e:
            os.close(fd)
            return self._fail(f"{dev}: 설정 실패 {e}")
        self.fd, self.error, self.opened_at = fd, "", time.time()
        self.buf.clear()
        log.info("serial %s open: %s %s %d%s%d, protocol %s (%d bytes)", self.name, dev, self.pc["baud"],
                 self.pc.get("bytesize", 8), self.pc.get("parity", "N"), self.pc.get("stopbits", 1),
                 self.proto["name"], self.length)

    def _fail(self, msg: str):
        if msg != self.error:
            log.warning("serial %s: %s (retry every %.0f s)", self.name, msg, RETRY_SEC)
        self.error = msg
        self.opened_at = None
        self._retry = asyncio.get_running_loop().call_later(RETRY_SEC, self.open)

    def close(self):
        if self._retry:
            self._retry.cancel()
            self._retry = None
        if self.fd >= 0:
            try:
                asyncio.get_running_loop().remove_reader(self.fd)
            except (RuntimeError, ValueError):
                pass
            os.close(self.fd)
            self.fd = -1

    # ---- receive -----------------------------------------------------------------
    def _read(self):
        try:
            data = os.read(self.fd, 4096)
        except BlockingIOError:
            return
        except OSError as e:
            data, err = b"", e.strerror
        else:
            err = "장치가 닫혔습니다 (USB 분리?)" if not data else ""
        if not data:
            self.close()
            return self._fail(f"{self.pc['device']}: {err}")
        now = time.monotonic()
        if self.buf and now - self.t_first > self.timeout:
            self.dropped += 1
            self.mgr.monitor(self, bytes(self.buf), None, "timeout — 버림")
            self.buf.clear()
        for b in data:
            if not self.buf:
                self.t_first = now
            self.buf.append(b)
            if len(self.buf) == self.length:
                self._frame(bytes(self.buf))
                self.buf.clear()

    def _frame(self, raw: bytes):
        self.frames += 1
        fr = bytes(raw[i] for i in self.order) if self.order else raw
        code = fr.hex()
        t0 = time.monotonic()
        rows = self.cmds.get(code) or []
        self.mgr.monitor(self, raw, code, " + ".join(row_label(r) for r in rows) or None)
        if rows:
            self.mgr.dispatch(self, code, rows, t0)

    def view(self) -> dict:
        return {"name": self.name, "device": self.pc["device"], "open": self.fd >= 0, "error": self.error,
                "since": self.opened_at, "frames": self.frames, "dropped": self.dropped,
                "protocol": self.proto["name"],
                "channels": [p.name for p in self.mgr.players_of(self.name)]}


class SerialRemote:
    def __init__(self, app):
        self.app = app
        self.ports: list[Port] = []
        self.recent: deque = deque(maxlen=40)   # receive monitor for the settings page

    def start(self):
        s = self.app.cfg.get("serial") or {}
        protos = {p["name"]: p for p in s.get("protocols") or []}
        for pc in s.get("ports") or []:
            if not pc.get("enabled", True):
                continue
            proto = protos.get(pc.get("protocol"))
            if not proto:
                log.warning("serial %s: protocol %r not defined", pc.get("name"), pc.get("protocol"))
                continue
            try:
                port = Port(self, pc, proto)
            except (ValueError, KeyError, TypeError) as e:
                log.warning("serial %s: bad settings: %s", pc.get("name"), e)
                continue
            if not self.players_of(port.name):
                log.info("serial %s: no playback channel assigned (frames are still shown in the monitor)", port.name)
            self.ports.append(port)
            port.open()

    def stop(self):
        for p in self.ports:
            p.close()
        self.ports = []

    def apply(self, serial: dict, channels: list[dict]):
        """Settings saved: take the new ports / protocols and the channels' port choice at once
        (no backend restart). Channels are matched by position; a changed channel count still needs a restart."""
        self.stop()
        self.app.cfg["serial"] = serial
        for c, n in zip(self.app.cfg["channels"], channels):
            c["serial"] = n.get("serial") or ""
        self.start()
        log.info("serial remote settings applied: %d port(s)", len(self.ports))

    def players_of(self, port_name: str):
        return [p for p, c in zip(self.app.players, self.app.cfg["channels"]) if c.get("serial") == port_name]

    def monitor(self, port: Port, raw: bytes, code: str | None, action: str | None):
        self.recent.append({"t": time.time(), "port": port.name, "raw": raw.hex(" "), "code": code, "action": action})

    def dispatch(self, port: Port, code: str, rows: list[dict], t0: float):
        """Salvo: every row of the code is started right away, in table order, without waiting for
        the previous one to finish (each starts as soon as the one before it first yields -- its AMCP
        command is queued in order on the same connection). Rows with a delay / anchor "play" wait
        on their own."""
        loop = asyncio.get_running_loop()
        players = self.players_of(port.name)
        if len(rows) > 1:
            log.info("serial %s %s: salvo %s", port.name, code, " + ".join(row_label(r) for r in rows))
        snaps = [(p, play_snap(p)) for p in players]   # before any row runs: "play" waits for a change from here
        for i, row in enumerate(rows):
            tag = f"{code} {i + 1}/{len(rows)}" if len(rows) > 1 else code
            if row.get("action") == "udp":   # once per command, not per channel
                loop.create_task(self._udp(port.name, tag, row, snaps, t0))
                continue
            for p, snap in snaps:
                if (row.get("delay_ms") or 0) or row.get("anchor") == "play":
                    loop.create_task(self._later(p, snap, port.name, tag, row, t0))
                else:
                    loop.create_task(self._run(p, port.name, tag, row["action"]))

    async def _anchor(self, row: dict, snaps: list, t0: float, what: str, port: str, tag: str):
        """Monotonic time the row's delay counts from, or None (anchor "play" and nothing started)."""
        if row.get("anchor") != "play":
            return t0
        got = await wait_play(snaps, t0)
        if got is None:
            msg = (f"SERIAL {what} ({port} {tag}): {PLAY_WAIT_SEC:g}초 안에 PLAY 시작이 확인되지 않아 실행하지 않았습니다"
                   if snaps else f"SERIAL {what} ({port} {tag}): 기준이 PLAY 시작인데 이 포트를 쓰는 재생 채널이 없습니다")
            for p, _ in snaps:
                p.logmsg(msg, "warning")
            log.warning(msg)
        return got

    async def _later(self, p, snap, port: str, tag: str, row: dict, t0: float):
        a = await self._anchor(row, [(p, snap)], t0, row_label(row), port, tag)
        if a is None:
            return
        await sleep_until(a + (row.get("delay_ms") or 0) / 1000)
        await self._run(p, port, tag, row["action"])

    async def _udp(self, port: str, tag: str, row: dict, snaps: list, t0: float):
        name = row.get("packet")
        pk = next((x for x in self.app.cfg.get("serial", {}).get("udp_packets") or [] if x.get("name") == name), None)
        players = [p for p, _ in snaps]
        try:
            if pk is None:
                raise ValueError(f"UDP 패킷 '{name}' 이 없습니다")
            data = udp_out.check(pk)
            a = await self._anchor(row, snaps, t0, f"UDP {name}", port, tag)
            if a is None:
                return
            d = (row.get("delay_ms") or 0) / 1000
            await sleep_until(a + d)
            n = udp_out.send(pk, data)
            late = (time.monotonic() - a) * 1000
            ref = "PLAY" if row.get("anchor") == "play" else "명령"
            msg = (f"SERIAL UDP {name} → {pk['host']}:{pk['port']} {n} bytes "
                   f"({ref} +{d * 1000:.0f} ms, 실제 +{late:.0f} ms) ({port} {tag})")
            for p in players:
                p.logmsg(msg)
            log.info(msg)
        except (OSError, ValueError) as e:
            msg = f"SERIAL UDP {name} ({port} {tag}): 전송 실패: {e}"
            for p in players:
                p.logmsg(msg, "warning")
            log.warning(msg)

    async def _run(self, p, port: str, code: str, action: str):
        try:
            if action == "playlist":
                p.pl.enabled = not p.pl.enabled
                p.pl.changed()
                p.pl_changed()
                p.logmsg(f"SERIAL playlist play {'ON' if p.pl.enabled else 'OFF'} ({port} {code})")
            elif action.startswith("clip"):   # n-th clip of the list (the "#" column: PAUSE rows are not counted)
                n = int(action[4:])
                clips = [it for it in p.pl.items if it.get("type") == "clip"]
                if n > len(clips):
                    p.logmsg(f"SERIAL {n}번 클립 재생 ({port} {code}): 리스트에 클립이 {len(clips)}개뿐입니다", "warning")
                    return
                p.logmsg(f"SERIAL {n}번 클립 재생: {clips[n - 1]['name']} ({port} {code})")
                await p.cue(clips[n - 1]["id"], play=True)
            elif action == "altcm":
                p.logmsg(f"SERIAL ALTCM ({port} {code}): 대체광고는 아직 구현되지 않았습니다", "warning")
            else:   # same path as HTTP / OSC external control ("load" = cue)
                await self.app.ext.run(p.idx + 1, "cue" if action == "load" else action, f"serial {port} {code}")
        except Exception as e:  # one bad command must not stop the port
            log.warning("serial %s %s on %s: %s", port, action, p.name, e)

    def test(self, protocol: str, code: str) -> list[dict]:
        """Settings page [테스트]: run `code` as if every open port using `protocol` had received it
        (saved settings, the same salvo / delay / anchor handling). Returns [{port, channels, actions}]."""
        code = (code or "").lower().replace(" ", "")
        out = []
        for port in self.ports:
            if port.proto.get("name") != protocol:
                continue
            rows = port.cmds.get(code) or []
            self.monitor(port, b"", code, ("TEST " + " + ".join(row_label(r) for r in rows)) if rows else None)
            if rows:
                for p in self.players_of(port.name):
                    p.logmsg(f"SERIAL TEST {port.name} {code}: {' + '.join(row_label(r) for r in rows)}")
                self.dispatch(port, code, rows, time.monotonic())
            out.append({"port": port.name, "channels": [p.name for p in self.players_of(port.name)],
                        "actions": [row_label(r) for r in rows]})
        return out

    def view(self) -> dict:
        return {"ports": [p.view() for p in self.ports], "recent": list(self.recent), "devices": list_devices(),
                "actions": ACTIONS, "anchors": ANCHORS, "bauds": list(_BAUD), "user": pwd.getpwuid(os.getuid()).pw_name}
