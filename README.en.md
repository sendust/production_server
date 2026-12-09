# sendust playlist

[한국어](README.md) | English

A web-based playout for CasparCG 2.5 that plays MXF clips (mainly XDCAM HD422 50 Mb/s), images and audio.
The backend (FastAPI) and CasparCG run on a headless Ubuntu server; operators work in a web browser.
There is one playback window per playback channel; the media browser window is shared.

```
Browser: media browser · PLAY 1 · PLAY 2 · VGA preview · SDI preview
   │ REST /api/v1 + WebSocket /ws
Backend (backend/, :8300) ── AMCP :5250 ──▶ CasparCG ──▶ DeckLink SDI
   │  ◀── OSC udp/6250 (CasparCG sends it to every AMCP client automatically)
   ├─ External control: HTTP /ext/v1 + OSC udp/9250
   └─ SDI preview: CasparCG ffmpeg consumer → mediamtx (RTSP :8554 → WebRTC :8889)
```

## Running

```bash
./run.sh start | stop | restart | log         # backend (logs/backend.log)
~/casparcgserver/run_caspar.sh                 # CasparCG (NVIDIA EGL) — when started by hand, without the service
```

To run CasparCG as a systemd service, run `sudo ./deploy/install_casparcg_service.sh` once (needs the sudo password).
To start the backend at boot, run `sudo ./deploy/install_backend_service.sh` once (`sendust-player.service`, with the dialout group). After that `./run.sh start|stop|restart` and the settings page [백엔드 재시작] go through the service. Undo: `sudo ./deploy/install_backend_service.sh --uninstall`.
It installs `/etc/systemd/system/casparcg.service` (runs run_caspar.sh as this user, waits 8 s after a stop) and
`/etc/sudoers.d/sendust-casparcg`, which lets the backend run only `systemctl start|stop|restart|enable|disable
casparcg.service` without a password, and gives casparcg.config to this user (so the settings page can edit
the output channels). Start / stop / autostart are then done from the settings page.

First install: `python3 -m venv .venv && .venv/bin/pip install fastapi 'uvicorn[standard]' python-multipart`.
Requirements: ffmpeg/ffprobe, CasparCG 2.5, mediamtx (SDI preview), `libnvidia-gl-580` (CasparCG GPU mixing).

The UI is laid out for control-room HD monitors (1920×1080) with big buttons and text (uMP style).
The playback windows and the media browser have a theme button at the top right
(dark / white / gray / pink / brown); each playback channel and the media browser keep their own theme.

Without an address bar: start the launcher as an **app window**. Every window the launcher opens (playback,
media browser, log, preview) is a popup, so they open without an address bar too.
(A web page cannot hide the address bar by itself.)

```
chrome.exe --app=http://<server>:8300/launcher.html        # Windows shortcut "Target" (Edge: msedge.exe)
```
Or open the launcher in Chrome → menu → Cast, save, and share → Create shortcut → tick "Open as window".

**Allow popups:** a browser opens one popup per click. For "open all" to open every playback window at once,
add `http://<server>:8300` under `chrome://settings/content/popups` → "Allowed to send pop-ups and use redirects".
Otherwise the button turns into "다음 창 2/3 ▸" (next window) and each click opens the next one.

| Window | Address |
|---|---|
| Launcher | `http://<server>:8300/` (`launcher.html`) — 180 px on the left. System info (CPU per core + 60 s history and NIC graphs, kept by the backend so a newly opened launcher shows them at once; GPU, disk; CasparCG process age, with a restart suggestion after 24 h; Caspar RAM = memory of the CasparCG process sampled every minute for its lifetime, up to 48 h, in `data/caspar_mem.json`, with the growth per hour from the slope of the last 6 h), open media browser, open settings (a window of the media browser's size and place), user button (`user_button`: label and address in the config, default "sVCR2" → `http://{hostname}:8300`, hidden when the address is empty), LAYOUT (AUTO = one column per playback channel / 1 … 6 = split the screen right of the launcher into that many columns, frame included, 5 px gap after the launcher and between windows), "open all" (playback windows in one row on the right), close all, channel buttons (with state) |
| Playback | `/player.html?ch=<channel_index>` — clip info (large) or, with Preview ticked, a WebRTC view of the output channel; 8-channel level meter (4×2, fixed; channels the clip does not have are greyed out); TC (click: file TC ↔ elapsed) / DUR / REM (+ n/N and remaining time of the whole list when Playlist play is on); IN/OUT; transport; collapsible zoom timeline; playlist (In / Out / Duration in the theme text colour while IN/OUT are untouched, all three in the accent colour once trimmed — yellow on dark themes, blue on the white and pink themes; "MXF Preview" next to list open/save = VGA preview; Columns ▾ picks Name / Kind / In / Out / Duration / On-air / File size, drag a header to reorder, drag its right edge to resize — remembered per channel; the on-air line's Duration cell is a progress bar and the line is scrolled into view when it changes; Rename changes the display name of the selected line only, the file stays, saved lists keep it; PREV / NEXT at the bottom load the previous / next clip of the list and wait paused, asking first while a clip is playing). With more than two channels the controls are shown at 80 % |
| Media browser | `/browser.html` (titled "Media browser (playlist)") — top: CasparCG media, bottom: a favourite path (tree + list), "▲ Transfer" in the lower panel header copies into the current media folder, transfer status. "Key/Fill 분리하기" next to it turns a video or image sequence with alpha (one numbered image or its folder; frame rate chosen in the dialog) into `name.mpg` (fill, first audio stream as stereo MP2) + `name_a.mpg` (key, alpha 0..255 → Y 16..235) in the current media folder: 59.94p, then tinterlace=4 → 1080 59.94i TFF, 4:2:0, MPEG-2 30 Mbps. A source pix_fmt without alpha is refused with a warning. Runs one at a time at nice 19 / idle I/O, progress and cancel in the transfer list (backend/keyfill.py). Both panels have the same tool buttons in the same order (upload · + folder · rename · delete · URL; disabled where the backend cannot write). Files being written blink "● REC" (inotify: while open for writing, cleared on close; on network shares that inotify cannot see, modified in the last 10 s); the size refreshes every 3 s while shown, and transferring, deleting, renaming or adding such a file to a playlist asks first. ⇪ Upload button or dropping PC files uploads over HTTP into the open folder (both panels); a badge next to the path shows whether the backend can write there. Panel heights and column widths are adjustable. "+ PLAY n" in the title bar adds the selected media clips to that channel's playlist, "↗" opens its window. Drag file rows onto mpv / VLC, or copy their address with "URL", to stream them over HTTP Range (seekable) |
| Settings | `/settings.html` ("환경설정" in the launcher, a window of the media browser's size) — CasparCG service (start / stop / restart / autostart on·off, process age, process memory = RSS, % of RAM and the total including CEF helper processes), channel plan (channels and DeckLink outputs detected from casparcg.config; plans: clean only / clean + OSD pairs / custom), CasparCG output channel editor (channel count, video mode and DeckLink device in casparcg.config; applies after a CasparCG restart; previous file kept in `data/casparcg_config_backups/`), casparcg.config text editor (collapsible; XML checked before saving and the cursor sent to the error, refused when the file changed while editing, same backups), "로그 뷰어" button in the title bar (backend log window), CasparCG log viewer (collapsible; file, line count and level filters, hide AMCP messages, auto refresh, copy), serial remote (ports, protocols, receive monitor, [테스트] per command), macros (action list, UDP packets, [테스트]), every key of sendust_player.json. Saving keeps the previous file as `sendust_player.json.bak`; "save + restart backend" applies it at once (playout continues) |
| Log viewer | `/log.html` ("로그 뷰어" in the settings title bar) — all backend logs (source / level / text filters); connected clients (IP and open pages) at the top |
| VGA preview | select an MXF item in the list → Preview (V). On the SCENE strip the playhead is a white bar (yellow plus "▶ 컷 n" when it sits on a cut); clicking outside a form field gives the 1-9 / Ctrl+←/→ shortcuts back |
| SDI preview (stand-alone) | `/sdi.html?ch=<idx>` |

Window title: `sendust playlist [channel name] {last commit time}`.

## Configuration `sendust_player.json`

Missing keys take the defaults in `backend/config.py`.
Samples: `config_samples/` (1 playback channel + OSD, 3 playback channels without OSD).

| Key | Meaning |
|---|---|
| `http.port` | backend port (default 8300) |
| `auth`, `password` | `true` = password login for the web UI (localhost is exempt: CasparCG's OSD page) |
| `casparcg.media_path` | same as CasparCG's media-path (top panel of the media browser, base of clip paths) |
| `casparcg.video_layer` / `osd_route_layer` / `osd_overlay_layer` | 10 / 10 / 20 |
| `casparcg.audio_layer` | layer of the macro AUDIO action on the playback channel's clean output (default 30, applies on save) |
| `channels[]` | `channel_index`, `name`, `clean_out` (CasparCG channel number), `osd_out` (CasparCG channel number or null), `tc_mode` (`source` = TC recorded in the file / `elapsed` = IN is 0; changed by clicking the TC in the playback window and saved here) |
| `browser.lower_root` | start path of the media browser's bottom panel (default `/mnt`) |
| `shared_playlist_path` | folder of the shared playlists A–D (shared between hosts and channels). LIST 1–9 are per channel in `data/playlists/ch<idx>/slot_N.json`; every save keeps the previous file as `slot_N.prev.json` |
| `playlist.image_sec` | default duration of image items (seconds) |
| `playlist.preload_sec` | playlist play: the next item is `LOADBG … AUTO`ed this many seconds before the current one ends (1–60, default 5; applied on save without a restart) |
| `osd.enabled`, `osd.update_frames`, `osd.offset_frames`, `osd.box` | OSD on/off, refresh interval (frames, default 4), TC delay compensation (frames), translucent box |
| `osd.timecode` | `enabled`, `label`, `x`, `y`, `size` (fractions of the frame). The TC kind follows the playback window (`channels[].tc_mode`: red TC = file TC, white TC = elapsed) |
| `osd.filename` | `enabled`, `x`, `y`, `size` |
| `zoom_timeline.seconds` | default ± seconds of the zoom timeline |
| `sdi_preview` | `rtsp_base`, `path_prefix`, `webrtc_port`, `args` (empty = default encoder options) |
| `ext_control` | `enabled`, `key`, `osc_port`, `allow_ips`, `aux1`, `aux2` (see below) |
| `gang.allow_origins` | origins of a gang-control UI (CORS) |
| `user_button` | launcher user button `label`, `url` (`{hostname}` `{host}` `{port}` `{protocol}` `{origin}` … = window.location of the launcher page; null / empty = no button) |
| `serial` | `ports[]`, `protocols[]` (code → one action); per channel `channels[].serial` (see Serial remote) |
| `macros[]`, `udp_packets[]` | macros and UDP packets (see Macros). An old `serial.udp_packets` and serial salvos are converted when read |

After changing only the OSD settings, no restart is needed: `curl -X POST http://<server>:8300/api/v1/osd/reload`
(the new layout reaches the overlay over SSE at once).

## External control (button boxes, MCUs, Bitfocus Companion, Stream Deck …)

Channel number `n` = PLAY n (from 1). Commands: `play pause stop toggle top next prev eject cue playlist playlist_on playlist_off clip aux1 aux2`
(`next`/`prev` = LOAD the next/previous clip of the playlist without playing it; `playlist` = toggle "Playlist play" (auto next clip),
`playlist_on`/`playlist_off` = set it; `clip` = play the k-th clip of the list now (# column, PAUSE rows not counted) —
HTTP `/ext/v1/<n>/clip/<k>`, OSC `/sendust/<n>/clip i <k>` or `/sendust/<n>/clip/<k>`; `aux1`/`aux2` = mapped to another command in the config, not clip).

### HTTP (REST, GET or POST)

```
GET http://<server>:8300/ext/v1/<n>/<command>?key=<key>      → 200 "OK\n"   |  4xx "ERR <reason>\n"
GET http://<server>:8300/ext/v1/<n>/status?key=<key>         → text/plain, one key=value per line
```

```
ch=1
name=PLAY 1
status=playing            # empty | loading | playing | paused | ended | offline (CasparCG not responding)
loop=none
playlist_play=1
clip=A001.mxf
frame=1234
in_frame=0
out_frame=2442
elapsed=00:00:41;04
remaining=00:00:39;10
item=2/5
```

The key goes in `?key=` or the `X-Api-Key` header. ESP32 / Arduino example:

```cpp
HTTPClient http;
http.begin("http://<server>:8300/ext/v1/1/play?key=SECRET");
int code = http.GET();          // 200 = success
```

### OSC 1.0 (UDP, default 9250)

```
/sendust/<n>/<command>          e.g. /sendust/1/play
```
Arguments are optional. A numeric argument of 0 (button release) is ignored, so a button that sends 1 on press
and 0 on release triggers only once. OSC has no key, so `ext_control.allow_ips` limits which IPs may send.

#### OSC status feedback

```
/sendust/subscribe   [i port]   → push state to <sender ip>:<port> (no argument = the sender's source port) for 600 s
/sendust/unsubscribe [i port]   → stop
/sendust/status      [i port]   → send the full state once (no subscription needed)
```
Send subscribe again within 600 s to keep it (e.g. every 60 s); a backend restart drops all subscriptions, so renew periodically.
Sent from the OSC control port (9250) every 0.1 s, **changed values only**, plus a full send right after subscribing and every 5 s
(UDP loss). allow_ips applies.

| Address (`/sendust/<n>/…`) | Type | Content |
|---|---|---|
| `state` | s | `PLAY` · `STOP` (paused, at the end, loading) · `UNLOAD` (nothing loaded) · `OFFLINE` (CasparCG not responding) |
| `status` | s | detail `playing paused ended loading empty offline` |
| `playing` | i | 1 while playing, else 0 (tally) |
| `clip` | s | file name of the loaded clip ("" = none) |
| `timecode` | s | timecode of the current frame (file start TC + position), `;` = drop frame |
| `elapsed` / `remaining` / `duration` | s | from IN / to OUT / OUT − IN |
| `remaining_sec` | f | seconds left (0.1 s steps) |
| `playlist` | i | Playlist play 1 = on, 0 = off |
| `item` / `items` | i | n-th clip of the list (0 = not from the list) / clips in the list |
| `next` | s | next clip name |
| `loop` / `name` | s | loop mode `none single playlist` / channel name |

A full send also carries `/sendust/channels i <channel count>`.

### Serial remote (RS-232 / RS-422, USB and PCI / on-board ports)

Settings → "시리얼 리모트": ports (device, baud, data / parity / stop bits, receive timeout) and protocols (length, byte order,
code → action); each playback channel picks a port in the channel table ("없음" = no serial control). Applies on "저장" (no backend restart).

- A frame is a fixed number of bytes (no start / end byte, no checksum). Bytes that do not complete a frame within the timeout from its first byte are dropped (resync).
- Byte order: `2 1` = second received byte first (empty = as received); the resulting hex (`33bb`) selects the action.
- Actions (one per code): play, pause, toggle, load (= CUE), prev, next (load and wait paused), top, eject, playlist (toggle "Playlist play"), clip (play clip n), altcm (alternative commercial — placeholder, not implemented yet), a UDP packet, a macro.
- Default protocol "sendust 2byte": `33bb` PREV · `11ee` NEXT · `22dd` PAUSE · `24db` LOAD · `21de` PLAY · `21ef` PLAYLIST · `12aa` ALTCM.
- Receive monitor: received bytes, code and action live; an unknown code is added to the protocol with "+ 명령".
- Devices: `/dev/serial/by-id/*` (USB, stable across replugging), `/dev/ttyUSB*`, `/dev/ttyACM*`, `/dev/ttyS*` with a real UART. An unplugged
  port is reopened every 3 s. Opened with termios directly (no pyserial).
- Permission: the backend user must be in `dialout` — `sudo usermod -aG dialout <user>`, log in again, restart the backend.

### Macros (one external command → several actions)

Settings → "매크로": name, playback channel, list of actions. Applies on "저장".

```
GET|POST http://<server>:8300/ext/v1/macro/<name>?key=<key>   → 200 "OK\n" | 404 "ERR no macro <name>"
OSC      /sendust/macro/<name>                                (ext control OSC port, argument 0 = ignored)
serial   protocol action "MACRO — <name>"
```

- Actions: player actions (play, pause, …, clip n), UDP packet (`udp_packets`), AUDIO.
- All actions start at once in table order (none waits for the previous one); each has a delay (ms) and an anchor:
  command received, or PLAY start = the macro's channel actually starts playing (seen via OSC; skipped after 10 s).
- AUDIO: a sound file of the media folder (≤ 10 s, checked with ffprobe on save): `MIXER <clean>-<audio_layer> VOLUME v`, then
  `PLAY <clean>-<audio_layer> "<file>"`. `casparcg.audio_layer` defaults to 30. Not preloaded, never stopped (plays to its end; the next AUDIO replaces it).
- Old serial salvos (several rows of one code, rows with a delay / anchor) become macros `SALVO_<code>` when the config is read; `serial.udp_packets` → `udp_packets`.

## API (for gang control)

Every UI function goes through `/api/v1` REST + the `/ws` WebSocket, so a gang-control UI on another server can use
the same calls. On a server with authentication, send `X-Api-Key: <ext_control.key>`. To call it directly from a
browser, add the gang UI's origin to `gang.allow_origins`.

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
| GET, HEAD | `/media/<path>`, `/raw/<media|host>/<path>` | original files (HTTP Range 206, inline, 403 outside the root) — the "URL" buttons |
| GET / POST | `/api/v1/caspar/channels` | read / write the output channels of casparcg.config `{channels: [{video_mode, device}]}` (only `<channels>` is changed) |
| GET / POST | `/api/v1/caspar/config` | whole casparcg.config as text `{path, text, mtime, writable}` / save `{text, mtime}` (XML checked, 409 when mtime differs) |
| GET | `/api/v1/caspar/log?file=&lines=500&level=trace&hide_amcp=true` | tail of a CasparCG log file (folder: `casparcg.log_dir`, empty = log-path of casparcg.config) |
| GET / POST | `/api/v1/settings` | read settings (no password, CasparCG detection, service state) / save `{config, password}` (password null = keep) |
| POST | `/api/v1/backend/restart` | restart the backend (run.sh restart) |
| GET / POST | `/api/v1/caspar/service`, `/caspar/service/{start|stop|restart|enable|disable}` | CasparCG service state / control |
| WS | `/ws?page=<page>&ch=<idx>` | `hello` (full state), then `tick` (20 Hz), `playlist`, `log`, `job`, `fs`, `sys`, `clients`, `tc_mode` events |

Frame units: the API uses source frame numbers. `out` is, as in an EDL, the first frame that is not played (length = out − in).

## Behaviour when CasparCG stops or restarts

- No OSC from CasparCG for 2 s: the channel state becomes `offline` (blinking OFFLINE in the UI); the loaded clip is kept.
- The CasparCG process disappears: every channel is cleared (EJECT) and the log says `CasparCG stopped: channel cleared`.
- A new CasparCG answers: OSD layers and SDI preview consumers that were on are added again automatically.
- The launcher shows CasparCG as ON only while it answers AMCP (NO RESP = process present but not answering, OFF = no process).

## Layout

| Path | Content |
|---|---|
| `backend/amcp.py`, `osc.py`, `engine.py` | CasparCG connection, OSC state |
| `backend/player.py`, `playlist.py` | channel control, playlist engine (LOADBG AUTO preloading, pause lines, loop) |
| `backend/osd.py`, `www/osd.html` | OSD channel (route + HTML overlay). The backend computes the TC / filename strings and sends them over SSE `/sse/osd?ch=<idx>`; the page only displays them |
| `backend/scenes.py`, `www/js/scenes.js` | zoom timeline (scene changes + audio peaks) |
| `backend/fsops.py`, `backend/growing.py`, `www/browser.html` | media browser, files-being-written detection (inotify) |
| `wasm/mxfdec.c`, `www/vgap/` | libavcodec wasm decoder and MXF player for the VGA preview |
| `backend/sdi_preview.py`, `www/sdi.html` | SDI preview (WebRTC) |
| `backend/ext.py`, `backend/auth.py` | external control, authentication |
| `backend/sysinfo.py`, `backend/loghub.py` | system info (same as mediarouter), log buffer for the log viewer |
| `www/launcher.html`, `www/log.html`, `www/css/ump.css`, `www/css/theme.css` | launcher, log viewer, control-room style, colour themes |
| `config_samples/` | sample configurations |
| `backend/settings.py`, `www/settings.html`, `deploy/install_casparcg_service.sh` | settings page, channel detection, CasparCG service |

## CasparCG 2.5 behaviour worth knowing (measured)

- AMCP `SEEK`/`LENGTH`/`IN`/`OUT` count channel frames (1080i5994 → 59.94/s). The backend converts from source frames.
- `CALL SEEK` ignores IN/OUT, and resuming outside OUT plays past OUT → the backend limits the range.
- The image producer reports no play position → the backend times image playback itself.
- The image producer stretches a picture over the whole frame (`SCALE_MODE FIT` scales from the top-left, so it is not centred) → the backend renders each image once into a channel-sized PNG (`<media>/.sendust_img/`, transparent surround) and plays that: larger than the frame = scaled down keeping the aspect ratio, whole picture visible; frame size or smaller = original size, centred.
- OSC `mixer/audio/volume` = int32 peak per audio channel, dBFS = 20·log10(v/2³¹).
- ffmpeg consumer: options are written `-format`, `-codec:v`, `-filter:v`. `-an` is not supported (it eats the next
  token as its value) → audio is reduced to mono Opus. With the preview on, CasparCG uses about 3–4 more CPU cores.
- With the NVIDIA GL library installed, `LIBGL_ALWAYS_SOFTWARE=1` alone does not give software GL (libglvnd still picks
  NVIDIA); `__EGL_VENDOR_LIBRARY_FILENAMES=/usr/share/glvnd/egl_vendor.d/50_mesa.json` forces Mesa.
- Restarting CasparCG within a few seconds of stopping it can fail to open the DeckLink outputs
  ("Could not enable primary video output"); wait about 8 s.
