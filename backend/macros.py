"""Macros: one external trigger runs several actions, each at its own time.

Triggers (all run the same saved definition):
  serial    a protocol command with action "macro" + "macro": <name>   (backend/serial_remote.py)
  HTTP      GET|POST /ext/v1/macro/<name>[?key=]                        (backend/main.py, ext auth)
  OSC       /sendust/macro/<name> on ext_control.osc_port               (backend/ext.py)
  settings  [테스트] (POST /api/v1/macro/test)

sendust_player.json:
  macros       [{name, channel, rows: [{action, delay_ms, anchor, clip | packet | file + volume}]}]
               channel = playback channel number (1-based) the player / audio rows act on,
               null = none (only UDP rows with anchor "cmd" then)
  udp_packets  [{name, host, port, format, data}]   (backend/udp_out.py)
  casparcg.audio_layer   CasparCG layer of the "audio" rows, on the channel's clean output

Row actions: the player actions (play, pause, ... = the same as the serial remote / ext control),
  "clip"  + clip: n     play the n-th clip of the playlist (PAUSE rows are not counted)
  "udp"   + packet      send a udp_packets entry
  "audio" + file        PLAY <clean>-<audio_layer> "<file>" (a sound file of the media folder,
                        at most AUDIO_MAX_SEC; MIXER VOLUME <volume> first). Not preloaded and never
                        stopped: it plays to its end, the next audio row replaces it.
Timing: every row starts delay_ms after its anchor, without waiting for the rows before it (rows are
started in table order):
  anchor "cmd"   the moment the trigger was received
  anchor "play"  the moment the macro's channel is seen actually playing after the trigger (OSC):
                 a newly loaded clip running from its IN, or a paused clip resumed. Nothing within
                 PLAY_WAIT_SEC = the row is skipped (logged)."""
import asyncio
import logging
import os
import re
import time
from collections import deque
from pathlib import Path

from . import udp_out
from .amcp import quote

log = logging.getLogger("macro")

PLAY_WAIT_SEC = 10.0   # anchor "play": give up when the channel has not started by then
POLL_SEC = 0.002
MAX_DELAY_MS = 600_000
AUDIO_MAX_SEC = 10.0
VOLUME_MAX = 2.0
NAME_RE = re.compile(r"^[A-Za-z0-9_.\-]{1,40}$")   # used in URLs and OSC addresses
ANCHORS = {"cmd": "명령 수신", "play": "PLAY 시작"}
PLAYER_ACTIONS = {   # action -> description (settings page); run on a playback channel
    "play": "재생", "pause": "일시정지", "toggle": "재생/일시정지 전환", "load": "LOAD (= CUE, 선택/현재 클립 로드)",
    "prev": "PREV (이전 클립 로드, 일시정지 대기)", "next": "NEXT (다음 클립 로드, 일시정지 대기)",
    "top": "IN 으로", "eject": "EJECT", "playlist": "Playlist play 체크 토글", "altcm": "대체광고 (아직 구현 안 됨)",
    "clip": "playlist n번 클립 재생",   # + "clip": n
}
MACRO_ACTIONS = {**PLAYER_ACTIONS, "udp": "UDP 패킷 전송", "audio": "오디오 파일 재생 (별도 레이어)"}
AUDIO_EXT = {".wav", ".mp3", ".mp2", ".m2a", ".aac", ".m4a", ".flac", ".ogg", ".opus", ".aif", ".aiff", ".ac3"}


# ---------------------------------------------------------------- config migration / validation
def migrate(cfg: dict) -> None:
    """Old layouts -> current, in place (config.load, so the settings page and a save see the new one):
    serial.udp_packets -> udp_packets; serial salvos (several rows of one code, or a row with a delay /
    anchor "play") -> a macro SALVO_<code> + one row {action: "macro"}; clip1..clip4 -> clip + n."""
    s = cfg.get("serial") or {}
    pks = cfg.setdefault("udp_packets", [])
    for pk in s.pop("udp_packets", None) or []:
        if not any(x.get("name") == pk.get("name") for x in pks):
            pks.append(pk)
    macros = cfg.setdefault("macros", [])
    names = {m.get("name") for m in macros}

    def clip_n(r: dict) -> dict:
        a = r.get("action") or ""
        if re.fullmatch(r"clip\d+", a):
            r["action"], r["clip"] = "clip", int(a[4:])
        return r

    for m in macros:
        for r in m.get("rows") or []:
            clip_n(r)
    for pr in s.get("protocols") or []:
        groups: dict[str, list] = {}
        for c in pr.get("commands") or []:
            groups.setdefault((c.get("code") or "").lower().replace(" ", ""), []).append(clip_n(c))
        if all(len(g) == 1 and not g[0].get("delay_ms") and g[0].get("anchor") in (None, "cmd") for g in groups.values()):
            for g in groups.values():
                g[0].pop("delay_ms", None)
                g[0].pop("anchor", None)
            continue
        ports = {p.get("name") for p in s.get("ports") or [] if p.get("protocol") == pr.get("name")}
        ch = next((i + 1 for i, c in enumerate(cfg.get("channels") or []) if c.get("serial") in ports), None)
        out = []
        for code, g in groups.items():
            if len(g) == 1 and not g[0].get("delay_ms") and g[0].get("anchor") in (None, "cmd"):
                g[0].pop("delay_ms", None)
                g[0].pop("anchor", None)
                out.append(g[0])
                continue
            name, k = f"SALVO_{code}" if code else "SALVO", 2
            while name in names:
                name, k = f"SALVO_{code}_{k}", k + 1
            names.add(name)
            rows = []
            for r in g:
                r = {k2: v for k2, v in r.items() if k2 != "code"}
                r.setdefault("delay_ms", 0)
                r.setdefault("anchor", "cmd")
                rows.append(r)
            macros.append({"name": name, "channel": ch, "rows": rows})
            out.append({"code": code, "action": "macro", "macro": name})
            log.info("config: serial salvo %s %s -> macro %s (channel %s)", pr.get("name"), code, name, ch)
        pr["commands"] = out


def audio_check(media_root: str, rel: str) -> float:
    """Duration (s) of an audio row's file; raises ValueError with a Korean message."""
    from .media import _ffprobe   # late: media imports the image tools
    rel = (rel or "").strip().lstrip("/")
    if not rel:
        raise ValueError("오디오 파일을 정하세요")
    root = Path(media_root).resolve()
    p = (root / rel).resolve()
    if root not in p.parents:
        raise ValueError(f"'{rel}' 는 media 폴더({root}) 안의 파일이어야 합니다")
    if p.suffix.lower() not in AUDIO_EXT:
        raise ValueError(f"'{rel}': 오디오 파일({', '.join(sorted(AUDIO_EXT))})이 아닙니다")
    if not p.is_file():
        raise ValueError(f"'{rel}' 파일이 없습니다 (media 폴더 {root} 기준)")
    try:
        info = _ffprobe(p)
    except Exception as e:
        raise ValueError(f"'{rel}': 읽을 수 없습니다 ({e})")
    if info.get("kind") != "audio" or not info.get("audio", {}).get("streams"):
        raise ValueError(f"'{rel}': 오디오만 있는 파일이어야 합니다")
    d = float(info.get("duration") or 0)
    if d > AUDIO_MAX_SEC + 0.05:
        raise ValueError(f"'{rel}': 길이 {d:.2f}초 — 최대 {AUDIO_MAX_SEC:g}초")
    return d


def _num(v, lo, hi) -> bool:
    return not isinstance(v, bool) and isinstance(v, (int, float)) and lo <= v <= hi


def validate(cfg: dict) -> list[str]:
    errs = []
    pk_names = set()
    for i, pk in enumerate(cfg.get("udp_packets") or []):
        n = pk.get("name") or ""
        if not n:
            errs.append(f"UDP 패킷 #{i + 1}: 이름이 없습니다")
        elif n in pk_names:
            errs.append(f"UDP 패킷 이름 '{n}' 이 두 번 있습니다")
        pk_names.add(n)
        try:
            udp_out.check(pk)
        except ValueError as e:
            errs.append(f"UDP 패킷 {n}: {e}")
    cc = cfg.get("casparcg") or {}
    al = cc.get("audio_layer", 30)
    if isinstance(al, bool) or not isinstance(al, int) or not 1 <= al <= 9999:
        errs.append("casparcg.audio_layer 는 1~9999")
    elif al == cc.get("video_layer", 10):
        errs.append(f"오디오 레이어 {al} 가 재생 레이어와 같습니다")
    nch = len(cfg.get("channels") or [])
    names = set()
    probed: dict[str, str | None] = {}
    for i, m in enumerate(cfg.get("macros") or []):
        n = m.get("name") or ""
        tag = f"매크로 {n or f'#{i + 1}'}"
        if not NAME_RE.match(n):
            errs.append(f"{tag}: 이름은 영문, 숫자, _ . - 로 1~40자 (HTTP 주소와 OSC 주소에 쓰입니다)")
        elif n in names:
            errs.append(f"매크로 이름 '{n}' 이 두 번 있습니다")
        names.add(n)
        ch = m.get("channel")
        if ch is not None and not (isinstance(ch, int) and not isinstance(ch, bool) and 1 <= ch <= nch):
            errs.append(f"{tag}: 채널 {ch} 가 없습니다")
            ch = None
        rows = m.get("rows") or []
        if not rows:
            errs.append(f"{tag}: 동작이 없습니다")
        for k, r in enumerate(rows):
            a, rt = r.get("action"), f"{tag} {k + 1}번 동작"
            if a not in MACRO_ACTIONS:
                errs.append(f"{rt}: 기능 '{a}' 를 알 수 없습니다")
                continue
            if not _num(r.get("delay_ms", 0), 0, MAX_DELAY_MS):
                errs.append(f"{rt}: 지연 {r.get('delay_ms')} 는 0~{MAX_DELAY_MS} ms")
            anchor = r.get("anchor") or "cmd"
            if anchor not in ANCHORS:
                errs.append(f"{rt}: 기준 '{anchor}' 는 cmd 또는 play")
            if ch is None and (a != "udp" or anchor == "play"):
                errs.append(f"{rt}: {'PLAY 시작 기준' if a == 'udp' else row_label(r)} 은(는) 재생 채널이 필요합니다 — 채널을 고르세요")
            if a == "clip" and not (isinstance(r.get("clip"), int) and not isinstance(r.get("clip"), bool) and r["clip"] >= 1):
                errs.append(f"{rt}: 클립 번호는 1 이상")
            if a == "udp" and r.get("packet") not in pk_names:
                errs.append(f"{rt}: UDP 패킷 '{r.get('packet')}' 이 없습니다")
            if a == "audio":
                if not _num(r.get("volume", 1.0), 0, VOLUME_MAX):
                    errs.append(f"{rt}: 볼륨 {r.get('volume')} 는 0~{VOLUME_MAX:g}")
                f = r.get("file") or ""
                if f not in probed:
                    try:
                        audio_check(cc.get("media_path", "/"), f)
                        probed[f] = None
                    except ValueError as e:
                        probed[f] = str(e)
                if probed[f]:
                    errs.append(f"{rt}: {probed[f]}")
    return errs


def row_label(r: dict) -> str:
    """'clip 3', 'udp:GPI_ON +500ms', 'audio:ding.wav PLAY+40ms' (monitors, logs)."""
    a = r.get("action") or "?"
    if a == "udp":
        a = f"udp:{r.get('packet')}"
    elif a == "clip":
        a = f"clip {r.get('clip')}"
    elif a == "audio":
        a = f"audio:{os.path.basename(r.get('file') or '?')}"
    elif a == "macro":
        a = f"macro:{r.get('macro')}"
    d, play = r.get("delay_ms") or 0, r.get("anchor") == "play"
    if play:
        a += f" PLAY+{d:g}ms"
    elif d:
        a += f" +{d:g}ms"
    return a


# ---------------------------------------------------------------- timing helpers
async def sleep_until(t: float):
    while (left := t - time.monotonic()) > 0:
        await asyncio.sleep(left)


def play_snap(p) -> dict:
    fg = p.fg()
    return {"loaded": p.loaded, "playing": p.status() == "playing", "path": fg.get("path"), "pos": p.position()}


def _started(p, snap: dict, t0: float) -> float | None:
    """When p is seen playing because of the trigger (see wait_play), else None."""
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
    """Monotonic time the first of the channels started playing after the trigger, or None."""
    while snaps and time.monotonic() - t0 < PLAY_WAIT_SEC:
        for p, snap in snaps:
            t = _started(p, snap, t0)
            if t is not None:
                return t
        await asyncio.sleep(POLL_SEC)
    return None


# ---------------------------------------------------------------- actions
async def run_player_action(app, p, row: dict, src: str):
    """One player action on playback channel p (serial remote and macros). src = 'serial REMOTE1 22aa'."""
    action = row["action"]
    try:
        if action == "playlist":
            p.pl.enabled = not p.pl.enabled
            p.pl.changed()
            p.pl_changed()
            p.logmsg(f"playlist play {'ON' if p.pl.enabled else 'OFF'} ({src})")
        elif action == "clip":   # n-th clip of the list (the "#" column: PAUSE rows are not counted)
            n = int(row.get("clip") or 0)
            clips = [it for it in p.pl.items if it.get("type") == "clip"]
            if not 1 <= n <= len(clips):
                p.logmsg(f"{n}번 클립 재생 ({src}): 리스트에 클립이 {len(clips)}개뿐입니다", "warning")
                return
            p.logmsg(f"{n}번 클립 재생: {clips[n - 1]['name']} ({src})")
            await p.cue(clips[n - 1]["id"], play=True)
        elif action == "altcm":
            p.logmsg(f"ALTCM ({src}): 대체광고는 아직 구현되지 않았습니다", "warning")
        else:   # same path as HTTP / OSC external control ("load" = cue)
            await app.ext.run(p.idx + 1, "cue" if action == "load" else action, src)
    except Exception as e:  # one bad action must not stop the others
        log.warning("%s: %s on %s: %s", src, action, p.name, e)


class Macros:
    def __init__(self, app):
        self.app = app
        self.recent: deque = deque(maxlen=30)   # runs, for the settings page

    def find(self, name: str) -> dict | None:
        return next((m for m in self.app.cfg.get("macros") or [] if m.get("name") == name), None)

    def player(self, m: dict):
        ch = m.get("channel")
        return next((p for p in self.app.players if ch is not None and p.idx == ch - 1), None)

    def run(self, name: str, src: str) -> dict:
        """Start macro `name` now. Raises KeyError when there is no such macro."""
        t0 = time.monotonic()
        m = self.find(name)
        if m is None:
            raise KeyError(name)
        p = self.player(m)
        rows = m.get("rows") or []
        snaps = [(p, play_snap(p))] if p else []   # before any row runs: "play" waits for a change from here
        labels = " + ".join(row_label(r) for r in rows)
        msg = f"MACRO {name} ← {src}: {labels}"
        if p:
            p.logmsg(msg)
        else:
            log.info(msg)
        self.recent.append({"t": time.time(), "macro": name, "src": src, "channel": p.name if p else None})
        loop = asyncio.get_running_loop()
        for i, row in enumerate(rows):
            tag = f"{name} {i + 1}/{len(rows)}"
            loop.create_task(self._row(row, p, snaps, t0, src, tag))
        return {"macro": name, "channel": p.name if p else None, "actions": [row_label(r) for r in rows]}

    def _log(self, p, msg: str, level: str = "info"):
        if p:
            p.logmsg(msg, level)
        else:
            getattr(log, level)(msg)

    async def _row(self, row: dict, p, snaps: list, t0: float, src: str, tag: str):
        a = row.get("action")
        d = (row.get("delay_ms") or 0) / 1000
        play = row.get("anchor") == "play"
        if play:
            anchor = await wait_play(snaps, t0)
            if anchor is None:
                why = f"{PLAY_WAIT_SEC:g}초 안에 PLAY 시작이 확인되지 않아" if snaps else "재생 채널이 없어"
                self._log(p, f"MACRO {tag} {row_label(row)}: {why} 실행하지 않았습니다", "warning")
                return
        else:
            anchor = t0
        if d:
            await sleep_until(anchor + d)
        ref = f"{'PLAY' if play else '명령'} +{d * 1000:.0f} ms"
        if a == "udp":
            await self._udp(row, p, anchor, ref, tag)
        elif a == "audio":
            await self._audio(row, p, anchor, ref, tag)
        elif p is None:
            self._log(None, f"MACRO {tag} {row_label(row)}: 재생 채널이 없습니다", "warning")
        else:
            await run_player_action(self.app, p, row, f"MACRO {tag} ← {src}")

    async def _udp(self, row: dict, p, anchor: float, ref: str, tag: str):
        name = row.get("packet")
        pk = next((x for x in self.app.cfg.get("udp_packets") or [] if x.get("name") == name), None)
        try:
            if pk is None:
                raise ValueError(f"UDP 패킷 '{name}' 이 없습니다")
            n = udp_out.send(pk)
            late = (time.monotonic() - anchor) * 1000
            self._log(p, f"MACRO {tag} UDP {name} → {pk['host']}:{pk['port']} {n} bytes ({ref}, 실제 +{late:.0f} ms)")
        except (OSError, ValueError) as e:
            self._log(p, f"MACRO {tag} UDP {name}: 전송 실패: {e}", "warning")

    async def _audio(self, row: dict, p, anchor: float, ref: str, tag: str):
        if p is None:
            return self._log(None, f"MACRO {tag} {row_label(row)}: 재생 채널이 없습니다", "warning")
        layer = int(self.app.cfg["casparcg"].get("audio_layer", 30))
        addr = f"{p.clean}-{layer}"
        name = self.app.media.caspar_name((row.get("file") or "").lstrip("/"))
        vol = float(row.get("volume", 1.0))
        try:
            await p.amcp.send(f"MIXER {addr} VOLUME {vol:g}")
            await p.amcp.send(f"PLAY {addr} {quote(name)}")
            late = (time.monotonic() - anchor) * 1000
            self._log(p, f"MACRO {tag} AUDIO {name} → {addr} vol {vol:g} ({ref}, 실제 +{late:.0f} ms)")
        except Exception as e:
            self._log(p, f"MACRO {tag} AUDIO {name} → {addr}: 실패: {getattr(e, 'text', None) or e}", "warning")

    def view(self) -> dict:
        return {"actions": MACRO_ACTIONS, "anchors": ANCHORS, "recent": list(self.recent),
                "audio_max_sec": AUDIO_MAX_SEC, "volume_max": VOLUME_MAX,
                "audio_layer": self.app.cfg["casparcg"].get("audio_layer", 30)}
