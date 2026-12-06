"""sendust_player.json loader. Missing keys fall back to DEFAULTS (deep merge)."""
import copy
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = ROOT / "sendust_player.json"

DEFAULTS = {
    "title": "sendust playlist",
    "http": {"host": "0.0.0.0", "port": 8300},
    "auth": False,
    "password": "",
    # external control (backend/ext.py); key also grants /api/v1 access (gang control server)
    "ext_control": {"enabled": True, "key": "", "osc_port": 9250, "allow_ips": [], "aux1": "", "aux2": ""},
    # gang control: browser origins (e.g. "http://gang-server:8300") allowed to call /api/v1 (CORS)
    "gang": {"allow_origins": []},
    "casparcg": {
        "host": "127.0.0.1",
        "amcp_port": 5250,
        "osc_port": 6250,
        "media_path": "/mnt/raid0",
        "template_path": "/mnt/raid0/template",
        "video_layer": 10,
        "osd_route_layer": 10,
        "osd_overlay_layer": 20,
        "audio_layer": 30,   # macro "audio" rows play here, on the playback channel's clean output
        "config_path": "/usr/share/casparcg-server-2.5/casparcg.config",   # read by the settings page (channel detection)
        "service": "casparcg.service",                                      # systemd system unit (settings page control)
        "log_dir": "",   # CasparCG log folder for the settings page; "" = <log-path> of casparcg.config
    },
    "browser": {"lower_root": "/mnt", "favorites": []},
    "shared_playlist_path": "/mnt/storage1",
    # launcher user button: opens url in a new tab; url null / "" = no button.
    # {hostname}, {host}, {port}, {protocol}, {origin} ... = window.location of the launcher page
    "user_button": {"label": "sVCR2", "url": "http://{hostname}:8300"},
    "osd": {
        "enabled": True,
        "update_frames": 4,   # overlay redraw / feed interval in source frames
        "offset_frames": 1,   # added to the displayed TC while playing; 1 measured on nagoya1 (overlay is 1 frame late)
        "box": True,          # semi-transparent background behind texts
        "timecode": {"enabled": True, "mode": "elapsed", "label": True, "x": 0.05, "y": 0.86, "size": 0.05},
        "filename": {"enabled": True, "x": 0.05, "y": 0.06, "size": 0.03},
    },
    "zoom_timeline": {"seconds": 5},
    "playlist": {"image_sec": 10, "preload_sec": 5},   # preload_sec: LOADBG ... AUTO of the next item this long before the end
    # args "" = sdi_preview.DEFAULT_ARGS (CasparCG ffmpeg consumer option syntax)
    "sdi_preview": {"rtsp_base": "rtsp://127.0.0.1:8554", "path_prefix": "sendust_ch", "webrtc_port": 8889, "args": ""},
    "total_sdi_consumer": 0,
    # serial remote (backend/serial_remote.py): ports, fixed-length protocols, channels[n].serial = port name
    "serial": {"ports": [], "protocols": [
        {"name": "sendust 2byte", "length": 2, "order": "", "commands": [
            {"code": "33bb", "action": "prev"}, {"code": "11ee", "action": "next"}, {"code": "22dd", "action": "pause"},
            {"code": "24db", "action": "load"}, {"code": "21de", "action": "play"}, {"code": "21ef", "action": "playlist"},
            {"code": "12aa", "action": "altcm"}]}]},
    # macros (backend/macros.py): one trigger (serial / HTTP / OSC) -> several timed actions
    "macros": [],
    "udp_packets": [],   # [{name, host, port, format: hex|ascii, data}] (backend/udp_out.py)
    "channels": [],
}

OSD_TC_MODES = ("elapsed", "remaining", "source")


def _merge(base: dict, over: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in over.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


def load(path: Path = CONFIG_PATH) -> dict:
    with open(path, encoding="utf-8") as f:
        cfg = _merge(DEFAULTS, json.load(f))
    from .macros import migrate   # old serial salvos / serial.udp_packets -> macros / udp_packets
    migrate(cfg)
    for i, ch in enumerate(cfg["channels"]):
        ch.setdefault("channel_index", i)
        ch.setdefault("name", f"PLAY {i + 1}")
        ch.setdefault("osd_out", None)
        ch.setdefault("serial", "")   # serial remote port name, "" = none
        if ch.get("tc_mode") not in ("source", "elapsed"):
            ch["tc_mode"] = "source"
        if not isinstance(ch.get("clean_out"), int):
            raise ValueError(f"channels[{i}].clean_out must be a CasparCG channel number")
    if cfg["osd"]["timecode"]["mode"] not in OSD_TC_MODES:
        raise ValueError(f"osd.timecode.mode must be one of {OSD_TC_MODES}")
    return cfg


PLAYER_TC_MODES = ("source", "elapsed")   # playback window big TC: MXF timecode / mark-in = 0


def _object_spans(text: str, start: int) -> list[tuple[int, int]]:
    """Spans of the top-level {...} objects of the JSON array that opens at text[start] == '['."""
    spans, depth, in_str, esc, obj0 = [], 0, False, False, None
    for k in range(start + 1, len(text)):
        c = text[k]
        if in_str:
            esc = (c == "\\") and not esc
            if c == '"' and not esc:
                in_str = False
            continue
        if c == '"':
            in_str, esc = True, False
        elif c in "{[":
            if depth == 0 and c == "{":
                obj0 = k
            depth += 1
        elif c in "}]":
            if depth == 0:
                return spans          # end of the array
            depth -= 1
            if depth == 0 and c == "}":
                spans.append((obj0, k + 1))
    return spans


def save_channel_value(channel_index: int, key: str, value, path: Path = CONFIG_PATH):
    """Set channels[n].<key> in sendust_player.json, keeping the hand-written layout when possible
    (only that channel's object is touched); falls back to a plain re-dump if the edit can't be done."""
    import re
    text = path.read_text(encoding="utf-8")
    data = json.loads(text)
    chans = data.get("channels", [])
    i = next((k for k, c in enumerate(chans) if c.get("channel_index", k) == channel_index), None)
    if i is None:
        raise ValueError(f"no channel {channel_index}")
    chans[i][key] = value
    new = None
    m = re.search(r'"channels"\s*:\s*\[', text)
    spans = _object_spans(text, m.end() - 1) if m else []
    if i < len(spans):
        a, b = spans[i]
        obj, val = text[a:b], json.dumps(value, ensure_ascii=False)
        pat = re.compile(r'("%s"\s*:\s*)("(?:[^"\\]|\\.)*"|[^,}\s]+)' % re.escape(key))
        if pat.search(obj):
            obj = pat.sub(lambda mm: mm.group(1) + val, obj, count=1)
        else:
            body = obj[:-1].rstrip()
            tail = obj[len(body):-1]
            obj = f'{body}, "{key}": {val}{tail}}}'
        new = text[:a] + obj + text[b:]
        try:
            if json.loads(new) != data:
                new = None
        except ValueError:
            new = None
    if new is None:
        new = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_text(new, encoding="utf-8")
    tmp.replace(path)
