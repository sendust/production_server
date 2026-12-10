# sendust playlist control API

[한국어](CONTROL_API.md) · [README](../README.en.md)

How to control sendust playlist and receive its state from button boxes, MCUs (ESP32 …), Bitfocus Companion,
Stream Deck, show controllers and other servers.

| Interface | Address | Use |
|---|---|---|
| HTTP simple control | `http://<server>:8300/ext/v1/…` | one-line GET commands and status (MCU, Stream Deck) |
| OSC control | UDP `<server>:9250` `/sendust/…` | commands (Companion, TouchOSC, show controllers) |
| OSC status feedback | `/sendust/subscribe` → UDP to the subscriber | tally, timecode / remaining time display |
| Macros | HTTP · OSC · serial | one command → several timed actions (play + UDP + audio) |
| Serial remote | RS-232 / RS-422 | fixed-length codes → actions (see README) |
| Full REST / WebSocket | `http://<server>:8300/api/v1/…`, `/ws` | everything the UI uses (gang control) |

Channel number `n` = PLAY n (from 1). HTTP port `http.port` (default 8300), OSC port `ext_control.osc_port` (default 9250).

---

## 1. Commands

| Command | Action |
|---|---|
| `play` | play |
| `pause`, `stop` | pause (same thing) |
| `toggle` | play ↔ pause |
| `top` | back to the clip's IN point |
| `next` / `prev` | LOAD the next / previous clip of the playlist (does not play) |
| `cue` | LOAD the current item again (first clip when none) |
| `eject` | unload the clip |
| `playlist` | toggle Playlist play (auto-play the next clip at the end) |
| `playlist_on` / `playlist_off` | Playlist play on / off |
| `clip <k>` | play the k-th clip of the list now (# column; PAUSE rows are not counted) |
| `aux1` / `aux2` | the command mapped in `ext_control.aux1` / `aux2` (not clip) |

Unknown channels, commands and clip numbers are not executed (HTTP answers 4xx, OSC logs a warning on the server).
Executed commands appear in the channel log, e.g. `EXT PLAY (osc 10.0.0.5)`.

## 2. Authentication and access

| Setting | Meaning |
|---|---|
| `ext_control.enabled` | false = HTTP simple control, OSC and macro triggers are refused (the OSC port is not opened) |
| `ext_control.key` | HTTP API key, as `?key=` or header `X-Api-Key`. Empty = no key |
| `ext_control.allow_ips` | allowed client IPs (HTTP and OSC). Empty = everyone. 127.0.0.1 is always allowed |

OSC has no field for a key, so it is limited **by allow_ips only**. Do not expose the OSC port outside the LAN.
Port, key and IP changes apply after a backend restart (settings "저장 + 백엔드 재시작").

---

## 3. HTTP simple control

```
GET|POST /ext/v1/<n>/<command>[?key=<key>]   → 200 "OK\n"  |  4xx "ERR <reason>\n"
GET|POST /ext/v1/<n>/clip/<k>[?key=<key>]    → play the k-th clip
GET      /ext/v1/<n>/status[?key=<key>]      → text/plain, one key=value per line
GET|POST /ext/v1/macro/<name>[?key=<key>]    → run a macro
```

| Code | Meaning |
|---|---|
| 200 | done |
| 400 | bad argument (clip without a number …) |
| 401 | wrong key |
| 403 | external control disabled / IP not allowed |
| 404 | unknown channel, command or macro |
| 409 | not possible now (empty list, no such clip number, aux not assigned) |
| 502 | CasparCG refused the command |

status reply:

```
ch=1
name=PLAY 1
status=playing            # empty | loading | playing | paused | ended | offline (CasparCG not responding)
loop=none                 # none | single | playlist
playlist_play=1
clip=A001.mxf
frame=1234                # source frame number
in_frame=0
out_frame=2442            # first frame not played (EDL style)
elapsed=00:00:41;04
remaining=00:00:39;10
item=2/5                  # n-th clip of the list / clips in the list
```

Examples:

```sh
curl "http://nagoya1:8300/ext/v1/1/play?key=SECRET"
curl "http://nagoya1:8300/ext/v1/2/clip/3?key=SECRET"
curl -H "X-Api-Key: SECRET" http://nagoya1:8300/ext/v1/1/status
```

```cpp
// ESP32 / Arduino
HTTPClient http;
http.begin("http://<server>:8300/ext/v1/1/play?key=SECRET");
int code = http.GET();          // 200 = success
```

---

## 4. OSC control (UDP 9250)

OSC 1.0 messages and bundles are accepted. There is no reply (state comes through the subscription in section 5).

```
/sendust/<n>/<command>           e.g. /sendust/1/play
/sendust/ch/<n>/<command>        same (alternative form)
/sendust/<n>/clip  ,i <k>        play the k-th clip
/sendust/<n>/clip/<k>            same (for devices that cannot add arguments)
/sendust/macro/<name>            run a macro
```

- Arguments are optional. **A first argument of numeric 0 is a button release and is ignored**, so a button that sends
  1 on press and 0 on release fires once.
- Other argument values are not used (except the clip number). `playlist ,i 1` is still a toggle — use `playlist_on` to force on.
- Argument types i f h d s T F N b are read. Bundle timetags are ignored; messages run when received.

```sh
oscsend nagoya1 9250 /sendust/2/play
oscsend nagoya1 9250 /sendust/1/clip i 3
oscsend nagoya1 9250 /sendust/1/playlist_off
oscsend nagoya1 9250 /sendust/macro/OPENING
```

---

## 5. OSC status feedback

```
/sendust/subscribe   [,i port]   start sending state → <sender ip>:<port>
/sendust/unsubscribe [,i port]   stop
/sendust/status      [,i port]   send the full state once (no subscription needed)
```

- Without a port, state goes to the source port the message came from.
- A subscription lasts **600 s**. Send subscribe again to keep it (e.g. every 60 s). A backend restart drops all
  subscriptions, so renewing periodically is the safe way.
- **Changed values only, every 0.1 s**, plus a **full send** right after subscribing and **every 5 s** (UDP may drop packets).
- Each receiver gets its own socket (any source port). A receiver that is switched off or unplugged (no ARP answer) only
  loses its own packets; other receivers are not affected. The server logs `send buffer full, dropping` once when that starts.
- allow_ips applies to subscribing as well. Up to 32 receivers. Subscribe / unsubscribe / expiry are logged on the server.

Per channel `/sendust/<n>/…`:

| Address | Args | Content |
|---|---|---|
| `state` | s | `PLAY` · `STOP` (paused, at the end, loading) · `UNLOAD` (nothing loaded) · `OFFLINE` (CasparCG not responding) |
| `status` | s s | detail `playing` `paused` `ended` `loading` `empty` `offline`, channel name |
| `playing` | i | 1 while playing, else 0 (tally) |
| `name` | s | channel name (`channels[].name`) |
| `clip` | s | file name of the loaded clip ("" = none) |
| `timecode` | s | timecode of the current frame = file start TC + position (`;` = drop frame) |
| `elapsed` | s | time from the IN point |
| `remaining` | s | time to the OUT point (last frame = 00:00:00:00) |
| `duration` | s | OUT − IN |
| `remaining_sec` | f | seconds left (0.1 s steps) |
| `playlist` | i | Playlist play 1 = on, 0 = off |
| `item` | i | n-th clip of the list (# column; 0 = not from the list) |
| `items` | i | clips in the list |
| `next` | s | name of the next clip ("" = none) |
| `loop` | s | loop mode `none` `single` `playlist` |

A full send also carries `/sendust/channels ,i <channel count>`. With nothing loaded the TC / time values are "" and 0.0.

Receiving in Python:

```python
import socket, struct
s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.bind(("", 12345))
def pad(b): return b + b"\0" * (4 - len(b) % 4)
s.sendto(pad(b"/sendust/subscribe") + pad(b",i") + struct.pack(">i", 12345), ("nagoya1", 9250))
while True:
    print(s.recv(1500))        # /sendust/1/timecode ,s 09:35:42;00 ...
```

### Bitfocus Companion example

1. Generic OSC connection: target `<server>`, port 9250, **listen (feedback) port 12345**.
2. Trigger "on startup + every 60 s": send OSC `/sendust/subscribe` with int argument 12345.
3. Button: press sends `/sendust/1/toggle`; feedback `/sendust/1/state` == `PLAY` → red.
   Use `/sendust/1/remaining` as the button text to show the time left.

---

## 6. Macros

One command runs several actions with delays. Macros are defined in settings "매크로" (see README).

```
HTTP    GET|POST /ext/v1/macro/<name>[?key=]   → 200 "OK" | 404 "ERR no macro <name>"
OSC     /sendust/macro/<name>                  (argument 0 = ignored)
Serial  protocol action "MACRO — <name>"
```

Actions: player commands (section 1, including clip n), UDP packets, AUDIO (a short sound file on `casparcg.audio_layer`).
Each delay counts from "command received" or "PLAY start" (when the channel actually starts playing; skipped if it does not start within 10 s).

---

## 7. Full REST / WebSocket API (gang control)

Every UI function goes through `/api/v1` REST and the `/ws` WebSocket, so a gang-control UI on another server can use
the same calls. On a server with login enabled, send `X-Api-Key: <ext_control.key>`. To call it directly from a browser,
add the gang UI's origin to `gang.allow_origins`. Here `{idx}` counts from 0 (PLAY 1 = 0).

| Method | Path | Content |
|---|---|---|
| GET | `/api/v1/info` | host, api_version, channel layout, part of the config |
| GET | `/api/v1/status` | summary of every channel (state, clip, position, in/out, playlist) |
| GET | `/api/v1/ch/{idx}` | channel details + playlist + recent log |
| POST | `/api/v1/ch/{idx}/{action}` | `load{file,fin,fout}` `cue{id,on}` `play` `pause` `toggle` `seek{frame}` `step{delta}` `top` `next` `prev` `mark_in` `mark_out` `marks{fin,fout}` `clear_marks` `loop{mode}` `eject` |
| POST | `/api/v1/ch/{idx}/tc_mode` | `{mode: source|elapsed}` (saved in the config) |
| POST | `/api/v1/ch/{idx}/playlist/{op}` | `add{files,at}` `pause{at}` `move{ids,at}` `delete{ids}` `clear` `enable{on}` `marks{id,fin,fout}` `slot{slot}` `save{slot}` `load{slot}` `cue{id,on}` |
| POST | `/api/v1/ch/{idx}/sdi_preview` | `{on, source: clean|osd}` |
| GET | `/api/v1/media/list`, `/media/probe`, POST `/media/scenes` | media list, ffprobe info, scene changes / audio peaks |
| GET | `/api/v1/fs/list` · POST `fs/mkdir|rename|copy|move|delete` · PUT `fs/upload` | file browser |
| POST | `/api/v1/keyfill/probe`, `/keyfill/start` | Key/Fill split check / start |
| GET, HEAD | `/media/<path>`, `/raw/<media|host>/<path>` | original files (HTTP Range 206, inline, 403 outside the root) |
| GET / POST | `/api/v1/caspar/channels` | read / write the output channels of casparcg.config `{channels: [{video_mode, device}]}` |
| GET / POST | `/api/v1/caspar/config` | whole casparcg.config as text `{path, text, mtime, writable}` / save `{text, mtime}` (XML checked, 409 when mtime differs) |
| GET | `/api/v1/caspar/log?file=&lines=500&level=trace&hide_amcp=true` | tail of a CasparCG log file |
| GET / POST | `/api/v1/caspar/service`, `/caspar/service/{start|stop|restart|enable|disable}` | CasparCG service state / control |
| GET / POST | `/api/v1/settings` | read settings / save `{config, password}` (password null = keep) |
| POST | `/api/v1/backend/restart` | restart the backend |
| POST | `/api/v1/macro/test`, `/api/v1/udp/test` | test-run a macro / UDP packet |
| WS | `/ws?page=<page>&ch=<idx>` | `hello` (full state), then `tick` (20 Hz), `playlist`, `log`, `job`, `fs`, `sys`, `clients`, `tc_mode` events |

Frame units: the API uses source frame numbers. `out` is, as in an EDL, the first frame not played (length = out − in).

---

## 8. Where it is implemented

| File | Content |
|---|---|
| `backend/ext.py` | command execution, HTTP simple status, OSC receive · address parsing · allow_ips |
| `backend/osc_feedback.py` | subscriptions, status sending |
| `backend/osc.py` | OSC 1.0 parser / encoder (no dependency) |
| `backend/macros.py` | macro execution |
| `backend/main.py` | HTTP routes (`/ext/v1/…`, `/api/v1/…`, `/ws`) |
