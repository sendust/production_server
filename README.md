# sendust playlist

한국어 | [English](README.en.md)

CasparCG 2.5 로 MXF(XDCAM HD422 50 Mb/s 위주)·이미지·오디오 클립을 재생하는 웹 플레이아웃.
headless Ubuntu 서버에서 백엔드(FastAPI)와 CasparCG 가 돌고, 운용은 웹 브라우저에서 한다.
재생 채널 하나당 재생 제어창 하나, 미디어 브라우저 창은 공유.

```
브라우저: 미디어 브라우저 · PLAY 1 · PLAY 2 · VGA 프리뷰 · SDI 프리뷰
   │ REST /api/v1 + WebSocket /ws
백엔드 (backend/, :8300) ── AMCP :5250 ──▶ CasparCG ──▶ DeckLink SDI
   │  ◀── OSC udp/6250 (CasparCG 가 AMCP 클라이언트에게 자동 전송)
   ├─ 외부 제어: HTTP /ext/v1 + OSC udp/9250
   └─ SDI 프리뷰: CasparCG ffmpeg consumer → mediamtx (RTSP :8554 → WebRTC :8889)
```

## 실행

```bash
./run.sh start | stop | restart | log         # 백엔드 (logs/backend.log)
~/casparcgserver/run_caspar.sh                 # CasparCG (NVIDIA EGL) — 서비스 없이 직접 띄울 때
```

CasparCG 를 systemd 서비스로 쓰려면 한 번 `sudo ./deploy/install_casparcg_service.sh` (sudo 비밀번호 필요).
백엔드도 부팅 때 자동으로 띄우려면 한 번 `sudo ./deploy/install_backend_service.sh` (`sendust-player.service`, dialout 그룹 포함). 그 뒤로 `./run.sh start|stop|restart` 와 환경설정의 [백엔드 재시작] 은 서비스를 통해 동작합니다. 되돌리기: `sudo ./deploy/install_backend_service.sh --uninstall`.
`/etc/systemd/system/casparcg.service` (run_caspar.sh 를 이 사용자로 실행, 정지 후 8초 대기)와,
백엔드가 `systemctl start|stop|restart|enable|disable casparcg.service` 만 비밀번호 없이 실행하도록 하는
`/etc/sudoers.d/sendust-casparcg` 를 설치하고, casparcg.config 를 그 사용자 소유로 바꾼다(환경설정에서 출력 채널 편집). 이후 시작/정지/자동 시작은 환경설정 페이지에서 한다.

처음 설치: `python3 -m venv .venv && .venv/bin/pip install fastapi 'uvicorn[standard]' python-multipart`.
필요: ffmpeg/ffprobe, CasparCG 2.5, mediamtx(SDI 프리뷰), `libnvidia-gl-580`(CasparCG GPU 합성).

UI 는 부조정실 HD 모니터(1920×1080)에 맞춘 큰 버튼/글자 배치(uMP 스타일)다.
재생 창과 미디어 브라우저는 오른쪽 위 버튼으로 테마(dark / white / gray / pink / brown)를 바꾼다. 재생 채널마다, 미디어 브라우저 따로 기억한다.

주소창 없이 쓰기: 런처를 **앱 창**으로 띄운다. 런처가 여는 창(재생, 미디어 브라우저, 프리뷰)은 모두 팝업이라
런처가 앱 창이면 함께 주소창 없이 열린다. (웹 페이지 스스로는 주소창을 숨길 수 없다.)

```
chrome.exe --app=http://<서버>:8300/launcher.html          # Windows 바로가기 "대상" (Edge: msedge.exe)
```
또는 Chrome 에서 런처를 열고 메뉴 → 전송, 저장, 공유 → 바로가기 만들기 → "창으로 열기" 체크.

**팝업 허용:** 브라우저는 클릭 한 번에 팝업 창 하나만 열어 준다. "일괄 실행"으로 재생 창을 한 번에 모두 열려면
`chrome://settings/content/popups` → "팝업 전송 및 리디렉션 사용이 허용됨" 에 `http://<서버>:8300` 을 추가한다.
허용하지 않으면 버튼이 "다음 창 2/3 ▸" 로 바뀌어 누를 때마다 다음 창을 연다.

| 창 | 주소 |
|---|---|
| 런처 | `http://<서버>:8300/` (`launcher.html`) — 왼쪽 180px. sysinfo(CPU·NIC 60초 그래프는 백엔드가 기록해 둔 값으로 바로 그림, CasparCG Age 24시간 넘으면 재시작 권고, Caspar RAM = CasparCG 프로세스 메모리 추이(1분 간격, 프로세스 수명 동안 최대 48시간, `data/caspar_mem.json`)와 최근 6시간 기울기로 계산한 시간당 증가량), 미디어 브라우저 열기, 환경설정 열기(미디어 브라우저와 같은 크기·위치의 창), 사용자 버튼(`user_button`: 이름과 주소를 설정, 기본 "sVCR2" → `http://{hostname}:8300`, 주소가 비면 숨김), LAYOUT(AUTO = 재생 채널 수만큼 / 1~6 = 런처 오른쪽 화면을 그 칸 수로 나눔, 창 테두리 포함해 맞춤, 런처와 창 사이·창과 창 사이 5px 간격), 일괄 실행(남은 화면 폭을 나눠 오른쪽에 한 줄로), 모두 종료, 채널 버튼(상태 표시) |
| 재생 창 | `/player.html?ch=<channel_index>` — 클립 정보(큰 글자) 또는 Preview 체크 시 송출 채널 WebRTC 영상, 8ch 레벨미터(4×2 고정, 클립에 없는 채널은 회색), TC(클릭: MXF TC ↔ 경과)/DUR/REM(+ Playlist play 시 n/N 과 리스트 전체 남은 시간), IN/OUT, 트랜스포트, 접이식 확대 타임라인, 리스트(In·Out·Duration 은 IN/OUT 을 바꾸지 않은 줄은 테마 글자색, 바꾼 줄은 세 칸 모두 강조색 — 어두운 테마 노랑, 흰·분홍 테마 파랑. 리스트 열기/저장 옆 "MXF Preview" = VGA 프리뷰. Columns ▾ 로 Name·Kind·In·Out·Duration·On-air·File size 표시 선택, 열 머리를 끌어 순서 변경, 오른쪽 끝을 끌어 폭 조절 — 채널별로 기억. 재생 중인 줄의 Duration 칸은 진행 막대. Rename = 선택한 줄의 표시 이름 변경, 파일은 그대로, 저장한 리스트에도 남음. 아래 PREV / NEXT = 리스트의 이전 / 다음 클립을 로드하고 일시정지 대기, 재생 중이면 확인 후) |
| 미디어 브라우저 | `/browser.html` (제목 "Media browser (playlist)") — 위: CasparCG media, 아래: 즐겨찾기 경로(트리+목록), 아래 판넬 머리의 "▲ 전송하기"로 media 현재 폴더에 복사, 전송현황. 그 옆 "Key/Fill 분리하기" = 알파 채널이 있는 영상 / 이미지 시퀀스(번호 붙은 이미지 한 장 또는 그 폴더, 프레임레이트는 대화상자에서 선택)를 media 현재 폴더의 `이름.mpg`(Fill, 오디오 첫 트랙 스테레오 MP2) + `이름_a.mpg`(Key, 알파 0~255 → Y 16~235)로 변환: 59.94p 로 맞춘 뒤 tinterlace=4 → 1080 59.94i TFF, 4:2:0, MPEG-2 30 Mbps. 원본 pix_fmt 에 알파가 없으면 경고하고 변환하지 않음. nice 19 / idle I/O 로 한 번에 하나, 진행·취소는 전송현황 (backend/keyfill.py). 두 판넬 하단 버튼은 같은 순서·기능(업로드 · + 폴더 · 이름변경 · 삭제 · URL, 쓰기 권한이 없는 폴더에서는 꺼짐). 쓰는 중인 파일은 깜빡이는 "● REC" 로 표시(inotify: 쓰기용으로 열려 기록되는 동안, 닫히면 해제 / 네트워크 공유처럼 inotify 로 볼 수 없는 곳은 최근 10초 안 수정), 표시되는 동안 3초마다 크기 갱신, 그 파일을 전송·삭제·이름변경·플레이리스트 추가할 때 확인을 받는다. ⇪ 업로드 버튼 또는 PC 파일 끌어 놓기로 열린 폴더에 HTTP 업로드(두 판넬 모두), 폴더 경로 옆에 백엔드의 쓰기 권한 표시(✎ 쓰기 가능 / 🔒 읽기 전용). 판넬 높이·열 너비 조절. 제목줄 "+ PLAY n" = 선택한 media 클립을 그 채널 리스트에 추가, "↗" = 재생 창 열기. 파일 행을 mpv/VLC 로 끌어 놓거나 "URL" 로 주소를 복사하면 HTTP Range 로 스트리밍(탐색 가능) |
| 환경설정 | `/settings.html` (런처의 "환경설정", 미디어 브라우저 크기의 창) — CasparCG 서비스(시작/정지/재시작/자동 시작 켜기·끄기, 프로세스 실행 시간, 프로세스 메모리 = RSS · 전체 RAM 대비 % · CEF 하위 프로세스 포함 합계), 채널 구성(casparcg.config 의 채널·DeckLink 감지, 플랜: 클린만 / 클린+OSD 쌍 / 직접 지정), CasparCG 출력 채널 편집(casparcg.config 의 채널 수·비디오 모드·DeckLink 번호, CasparCG 재시작 후 적용, 이전 파일은 `data/casparcg_config_backups/`), casparcg.config 직접 편집(접이식 텍스트 편집기, 저장 전 XML 검사·오류 위치로 이동, 편집 중 파일이 바뀌면 저장 거부, 백업 동일), 제목줄 "로그 뷰어" 버튼(백엔드 로그 창), CasparCG 로그 보기(접이식, 파일 선택·줄 수·수준 필터·AMCP 메시지 숨기기·자동 갱신·복사), 시리얼 리모트(포트·프로토콜·수신 모니터·명령별 [테스트]), 매크로(동작 목록·UDP 패킷·[테스트]), sendust_player.json 전체 항목. 저장하면 이전 파일은 `sendust_player.json.bak`, "저장 + 백엔드 재시작"으로 바로 적용 (재생은 계속) |
| 로그 뷰어 | `/log.html` (환경설정 제목줄의 "로그 뷰어") — 백엔드 전체 로그 (소스/레벨/문구 필터), 상단에 접속 클라이언트(IP 와 열린 창) |
| VGA 프리뷰 | 리스트에서 MXF 항목 선택 → Preview (V). SCENE 띠의 playhead 는 흰 막대(컷 위에 서면 노란색 + "▶ 컷 n"), 입력 칸·선택 상자를 쓴 뒤 다른 곳을 클릭하면 포커스가 풀려 1-9 · Ctrl+←/→ 단축키가 바로 동작 |
| SDI 프리뷰 (단독) | `/sdi.html?ch=<idx>` |

창 제목: `sendust playlist [채널명] {마지막 커밋 시각}`.

## 설정 `sendust_player.json`

없는 키는 `backend/config.py` 의 기본값을 쓴다.
샘플: `config_samples/` (재생 1채널 + OSD, 재생 3채널 OSD 없음).

| 키 | 의미 |
|---|---|
| `http.port` | 백엔드 포트 (기본 8300) |
| `auth`, `password` | `true` 면 웹 UI 에 비밀번호 로그인 (localhost 는 예외: CasparCG OSD 페이지) |
| `casparcg.media_path` | CasparCG media-path 와 같게 (미디어 브라우저 위 판넬, 클립 경로 기준) |
| `casparcg.video_layer` / `osd_route_layer` / `osd_overlay_layer` | 10 / 10 / 20 |
| `casparcg.audio_layer` | 매크로 AUDIO 동작이 재생 채널 clean 출력에서 쓰는 레이어 (기본 30, 저장 즉시 적용) |
| `channels[]` | `channel_index`, `name`, `clean_out`(CasparCG 채널 번호), `osd_out`(CasparCG 채널 번호 또는 null), `tc_mode`(`source` = MXF TC / `elapsed` = IN 을 0 으로, 재생 창에서 TC 클릭으로 바뀌고 여기 저장됨) |
| `browser.lower_root` | 미디어 브라우저 아래 판넬 시작 경로 (기본 `/mnt`) |
| `shared_playlist_path` | 공유 플레이리스트 A~D 저장 폴더 (호스트·채널 간 공유). LIST 1~9 는 채널마다 따로 `data/playlists/ch<idx>/slot_N.json`, 저장할 때마다 이전 파일을 `slot_N.prev.json` 으로 남긴다 |
| `playlist.image_sec` | 이미지 항목 기본 길이(초) |
| `playlist.preload_sec` | 플레이리스트 재생 시 현재 클립이 끝나기 몇 초 전에 다음 클립을 `LOADBG … AUTO` 할지 (1~60, 기본 5, 저장 즉시 적용) |
| `osd.enabled`, `osd.update_frames`, `osd.offset_frames`, `osd.box` | OSD 사용, 갱신 주기(프레임, 기본 4), TC 지연 보정(프레임), 반투명 배경 |
| `osd.timecode` | `enabled`, `label`, `x`, `y`, `size` (화면 비율). TC 종류는 재생 창을 따른다(`channels[].tc_mode`: 빨간 TC = 파일에 기록된 TC, 흰 TC = 경과) |
| `osd.filename` | `enabled`, `x`, `y`, `size` |
| `zoom_timeline.seconds` | 확대 타임라인 기본 ±초 |
| `sdi_preview` | `rtsp_base`, `path_prefix`, `webrtc_port`, `args`(빈 값 = 기본 인코딩 옵션) |
| `ext_control` | `enabled`, `key`, `osc_port`, `allow_ips`, `aux1`, `aux2` (아래) |
| `gang.allow_origins` | gang 제어 UI 의 origin (CORS) |
| `user_button` | 런처 사용자 버튼 `label`, `url` (`{hostname}` `{host}` `{port}` `{protocol}` `{origin}` … = 런처 페이지의 window.location, null / 빈 값 = 버튼 없음) |
| `serial` | `ports[]`, `protocols[]` (코드 → 기능 하나), 채널은 `channels[].serial` (아래 시리얼 리모트) |
| `macros[]`, `udp_packets[]` | 매크로와 UDP 패킷 (아래 매크로). 예전 `serial.udp_packets` 와 시리얼 SALVO 는 읽을 때 자동 변환 |

OSD 설정만 바꿨을 때는 재시작 없이 `curl -X POST http://<서버>:8300/api/v1/osd/reload` (새 배치가 SSE 로 바로 반영된다).

## 외부 제어 (버튼 박스, MCU, Bitfocus Companion, Stream Deck …)

채널 번호 `n` = PLAY n (1부터). 명령: `play pause stop toggle top next prev eject cue playlist playlist_on playlist_off clip aux1 aux2`
(`next`/`prev` = 플레이리스트의 다음/이전 클립을 LOAD, 재생은 하지 않음. `playlist` = "Playlist play"(자동 다음 클립) 켜기 ↔ 끄기,
`playlist_on`/`playlist_off` = 켜기/끄기. `clip` = 리스트의 k 번째 클립(# 열, PAUSE 줄은 세지 않음)을 바로 재생 —
HTTP `/ext/v1/<n>/clip/<k>`, OSC `/sendust/<n>/clip i <k>` 또는 `/sendust/<n>/clip/<k>`. `aux1`/`aux2` = 설정에서 다른 명령에 할당, clip 제외).

### HTTP (REST, GET 또는 POST)

```
GET http://<서버>:8300/ext/v1/<n>/<command>?key=<key>      → 200 "OK\n"   |  4xx "ERR <이유>\n"
GET http://<서버>:8300/ext/v1/<n>/status?key=<key>         → text/plain, key=value 한 줄씩
```

```
ch=1
name=PLAY 1
status=playing            # empty | loading | playing | paused | ended | offline (CasparCG 무응답)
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

키는 `?key=` 또는 `X-Api-Key` 헤더. ESP32/Arduino 예:

```cpp
HTTPClient http;
http.begin("http://<서버>:8300/ext/v1/1/play?key=SECRET");
int code = http.GET();          // 200 이면 성공
```

### OSC 1.0 (UDP, 기본 9250)

```
/sendust/<n>/<command>          예) /sendust/1/play
```
인자는 없어도 된다. 인자가 숫자 0 이면(버튼을 뗄 때) 무시하므로 누를 때 1, 뗄 때 0 을 보내는 버튼도 한 번만 동작한다.
OSC 에는 키가 없으므로 `ext_control.allow_ips` 로 보낼 수 있는 IP 를 제한한다.

#### OSC 상태 송신 (feedback)

```
/sendust/subscribe   [i port]   → 보낸 IP 의 port 로 상태 송신 시작 (인자 없으면 보낸 쪽 source port), 600초 유지
/sendust/unsubscribe [i port]   → 송신 중지
/sendust/status      [i port]   → 전체 상태 한 번 송신 (구독 없이도)
```
600초 안에 subscribe 를 다시 보내야 유지된다 (예: 60초마다). 백엔드를 재시작하면 구독이 없어지므로 주기적으로 보내는 것이 좋다.
OSC 제어 포트(9250)에서 0.1초마다 **바뀐 값만** 보내고, 구독 직후와 5초마다 전체를 다시 보낸다 (UDP 유실 대비). allow_ips 동일 적용.

| 주소 (`/sendust/<n>/…`) | 형식 | 내용 |
|---|---|---|
| `state` | s | `PLAY` · `STOP` (일시정지·끝·로딩 중) · `UNLOAD` (클립 없음) · `OFFLINE` (CasparCG 무응답) |
| `status` | s | 세부 상태 `playing paused ended loading empty offline` |
| `playing` | i | 재생 중 1, 아니면 0 (tally 용) |
| `clip` | s | 올라간 클립 파일 이름 (없으면 "") |
| `timecode` | s | 현재 프레임의 TC (파일 시작 TC + 위치), `;` = drop frame |
| `elapsed` / `remaining` / `duration` | s | IN 부터 경과 / OUT 까지 남은 시간 / OUT − IN |
| `remaining_sec` | f | 남은 초 (0.1초 단위) |
| `playlist` | i | Playlist play 1 = 켜짐, 0 = 꺼짐 |
| `item` / `items` | i | 리스트에서 몇 번째 클립인지 (0 = 리스트 밖) / 리스트의 클립 수 |
| `next` | s | 다음 클립 이름 |
| `loop` / `name` | s | 반복 모드 `none single playlist` / 채널 이름 |

전체 송신 때는 `/sendust/channels i <채널 수>` 도 보낸다.

### 시리얼 리모트 (RS-232 / RS-422, USB 와 PCI·on-board 시리얼)

환경설정 "시리얼 리모트" 에서 포트(장치, 속도, 데이터/패리티/정지 비트, 수신 timeout)와 프로토콜(길이, 바이트 순서, 코드 → 기능)을
정의하고, "채널 구성" 표에서 재생 채널마다 포트를 고른다 ("없음" = 시리얼 제어 안 받음). "저장" 하면 바로 적용 (백엔드 재시작 필요 없음).

- 프레임 = 정해진 길이의 바이트(시작/끝 바이트, CRC 없음). 첫 바이트부터 timeout 안에 길이만큼 오면 한 프레임, 넘으면 받던 바이트를 버리고 다시 맞춘다.
- 바이트 순서: `2 1` = 받은 두 번째 바이트를 앞으로 (비우면 받은 순서). 그 결과의 16진수(`33bb`)로 기능을 찾는다.
- 기능 (코드 하나에 하나): play, pause, toggle, load(= CUE), prev, next(로드 후 일시정지 대기), top, eject, playlist(Playlist play 체크 토글), clip(n번 클립 재생), altcm(대체광고 — 자리만, 아직 동작 안 함), UDP 패킷, 매크로.
- 기본 프로토콜 "sendust 2byte": `33bb` PREV · `11ee` NEXT · `22dd` PAUSE · `24db` LOAD · `21de` PLAY · `21ef` PLAYLIST · `12aa` ALTCM.
- 수신 모니터: 받은 바이트·코드·기능이 실시간으로 보이고, 모르는 코드는 "+ 명령" 으로 프로토콜에 바로 추가한다.
- 장치 목록: `/dev/serial/by-id/*` (USB, 꽂는 순서가 바뀌어도 같은 이름), `/dev/ttyUSB*`, `/dev/ttyACM*`, 실제 UART 가 있는 `/dev/ttyS*`.
  USB 를 뽑았다 꽂으면 3초마다 다시 연다. pyserial 없이 termios 로 직접 연다.
- 권한: 백엔드 사용자가 `dialout` 그룹이어야 한다 — `sudo usermod -aG dialout <사용자>` 후 다시 로그인해 백엔드 재시작.

### 매크로 (외부 명령 하나 → 여러 동작)

환경설정 "매크로" 에서 이름, 재생 채널, 동작 목록을 정한다. "저장" 하면 바로 적용.

```
GET|POST http://<서버>:8300/ext/v1/macro/<이름>?key=<key>    → 200 "OK\n" | 404 "ERR no macro <이름>"
OSC      /sendust/macro/<이름>                               (외부 제어 OSC 포트, 인자 0 = 무시)
시리얼   프로토콜 기능 "MACRO — <이름>"
```

- 동작: 재생 기능(play, pause, …, clip n), UDP 패킷 전송(`udp_packets`), AUDIO.
- 모든 동작을 표 순서대로 곧바로 시작한다 (앞 동작을 기다리지 않음). 동작마다 지연 ms 와 기준을 정한다:
  명령 수신 = 트리거를 받은 순간, PLAY 시작 = 매크로 채널이 실제로 재생을 시작한 순간 (OSC 로 확인, 10초 안에 시작하지 않으면 건너뜀).
- AUDIO: media 폴더의 오디오 파일(10초 이하, 저장할 때 ffprobe 로 검사)을 `MIXER <clean>-<audio_layer> VOLUME v` → `PLAY <clean>-<audio_layer> "<파일>"`.
  `casparcg.audio_layer` 기본 30. 미리 로드하지 않고, 정지하지 않는다 (끝까지 재생, 다음 AUDIO 가 바꿈).
- 예전 설정의 시리얼 SALVO(같은 코드 여러 줄, 지연/기준이 있는 줄)는 처음 읽을 때 매크로 `SALVO_<코드>` 로 바뀐다. `serial.udp_packets` → `udp_packets`.

## API (gang control 대비)

모든 UI 기능은 `/api/v1` REST + `/ws` WebSocket 으로 되어 있어, 다른 서버의 gang 제어 UI 가 그대로 쓸 수 있다.
인증이 켜진 서버는 `X-Api-Key: <ext_control.key>` 헤더로 접근한다. 브라우저에서 직접 부르려면 `gang.allow_origins` 에
gang UI 의 origin 을 넣는다.

| 메서드 | 경로 | 내용 |
|---|---|---|
| GET | `/api/v1/info` | host, api_version, 채널 구성, 설정 일부 |
| GET | `/api/v1/status` | 모든 채널 요약 (상태, 클립, 위치, in/out, 플레이리스트) |
| GET | `/api/v1/ch/{idx}` | 채널 상세 + 플레이리스트 + 최근 로그 |
| POST | `/api/v1/ch/{idx}/{action}` | `load{file,fin,fout}` `cue{id,on}` `play` `pause` `toggle` `seek{frame}` `step{delta}` `top` `next` `prev` `mark_in` `mark_out` `marks{fin,fout}` `clear_marks` `loop{mode}` `eject` |
| POST | `/api/v1/ch/{idx}/tc_mode` | `{mode: source|elapsed}` (설정 파일에 저장) |
| POST | `/api/v1/ch/{idx}/playlist/{op}` | `add{files,at}` `pause{at}` `move{ids,at}` `delete{ids}` `clear` `enable{on}` `marks{id,fin,fout}` `slot{slot}` `save{slot}` `load{slot}` `cue{id,on}` |
| POST | `/api/v1/ch/{idx}/sdi_preview` | `{on, source: clean|osd}` |
| GET | `/api/v1/media/list`, `/media/probe`, POST `/media/scenes` | 미디어 목록, ffprobe 정보, 장면 전환/오디오 peak |
| GET | `/api/v1/fs/list` · POST `fs/mkdir|rename|copy|move|delete` · PUT `fs/upload` | 파일 브라우저 |
| GET, HEAD | `/media/<path>`, `/raw/<media|host>/<path>` | 파일 원본 (HTTP Range 206, inline, 루트 밖 403) — 플레이리스트/브라우저의 "URL" |
| GET / POST | `/api/v1/caspar/channels` | casparcg.config 출력 채널 읽기 / 저장 `{channels: [{video_mode, device}]}` (`<channels>` 부분만 바꿈) |
| GET / POST | `/api/v1/caspar/config` | casparcg.config 전체 텍스트 읽기 `{path, text, mtime, writable}` / 저장 `{text, mtime}` (XML 검사, mtime 이 다르면 409) |
| GET | `/api/v1/caspar/log?file=&lines=500&level=trace&hide_amcp=true` | CasparCG 로그 파일 끝부분 (폴더: `casparcg.log_dir`, 빈 값이면 casparcg.config 의 log-path) |
| GET / POST | `/api/v1/settings` | 환경설정 읽기(비밀번호 제외, CasparCG 감지, 서비스 상태) / 저장 `{config, password}` (password null = 유지) |
| POST | `/api/v1/backend/restart` | 백엔드 재시작 (run.sh restart) |
| GET / POST | `/api/v1/caspar/service`, `/caspar/service/{start|stop|restart|enable|disable}` | CasparCG 서비스 상태 / 제어 |
| WS | `/ws?page=<page>&ch=<idx>` | `hello`(전체 상태) 후 `tick`(20 Hz), `playlist`, `log`, `job`, `fs`, `sys`, `clients`, `tc_mode` 이벤트 |

프레임 단위: API 는 원본(소스) 프레임 번호. `out` 은 EDL 처럼 재생되지 않는 첫 프레임(길이 = out − in).

## CasparCG 가 멈추거나 재시작될 때

- CasparCG 의 OSC 가 2초 동안 없으면 채널 상태는 `offline` (UI 에 OFFLINE 깜빡임). 올라가 있던 클립 정보는 유지.
- CasparCG 프로세스가 사라지면 모든 채널을 비운다(EJECT). 로그 `CasparCG stopped: channel cleared`.
- 새 CasparCG 가 응답하면 켜져 있던 OSD 레이어와 SDI 프리뷰 consumer 를 자동으로 다시 붙인다.
- 런처의 CasparCG 표시: ON = AMCP 응답, NO RESP = 프로세스는 있으나 무응답, OFF = 프로세스 없음.

## 구조

| 경로 | 내용 |
|---|---|
| `backend/amcp.py`, `osc.py`, `engine.py` | CasparCG 연결, OSC 상태 |
| `backend/player.py`, `playlist.py` | 채널 제어, 플레이리스트 엔진(LOADBG AUTO 미리 로드, pause 라인, loop) |
| `backend/osd.py`, `www/osd.html` | OSD 채널 (route + HTML 오버레이). TC·파일명 문자열은 백엔드가 계산해 SSE `/sse/osd?ch=<idx>` 로 보내고, 페이지는 표시만 한다 |
| `backend/scenes.py`, `www/js/scenes.js` | 확대 타임라인 (scene change + audio peak) |
| `backend/fsops.py`, `backend/growing.py`, `www/browser.html` | 미디어 브라우저, 쓰는 중인 파일 판정(inotify) |
| `wasm/mxfdec.c`, `www/vgap/` | VGA 프리뷰용 libavcodec wasm 디코더와 MXF 플레이어 |
| `backend/sdi_preview.py`, `www/sdi.html` | SDI 프리뷰 (WebRTC) |
| `backend/ext.py`, `backend/auth.py` | 외부 제어, 인증 |
| `backend/sysinfo.py`, `backend/loghub.py` | 시스템 정보(mediarouter 와 동일), 로그 뷰어용 로그 버퍼 |
| `www/launcher.html`, `www/log.html`, `www/css/ump.css`, `www/css/theme.css` | 런처, 로그 뷰어, 부조정실용 스타일, 색 테마 |
| `config_samples/` | 설정 샘플 |
| `backend/settings.py`, `www/settings.html`, `deploy/install_casparcg_service.sh` | 환경설정, 채널 감지, CasparCG 서비스 |

## 알아 둘 CasparCG 2.5 특성 (실측)

- AMCP `SEEK`/`LENGTH`/`IN`/`OUT` 은 채널 프레임 단위(1080i5994 → 59.94/s). 백엔드가 소스 프레임을 변환한다.
- `CALL SEEK` 는 IN/OUT 을 무시하고, OUT 밖에서 재개하면 OUT 을 지나 재생한다 → 백엔드가 범위를 제한.
- 이미지 producer 는 재생 위치를 보내지 않는다 → 백엔드가 이미지 재생 시간을 직접 잰다.
- 이미지 producer 는 그림을 화면 전체로 늘린다 (`SCALE_MODE FIT` 은 왼쪽 위 기준이라 가운데 정렬이 안 됨) → 백엔드가 이미지를 채널 크기 PNG 로 한 번 만들어(`<media>/.sendust_img/`, 투명 배경) 그것을 재생한다. 채널보다 크면 비율 유지하며 전체가 보이게 축소, 같거나 작으면 원래 크기로 가운데.
- OSC `mixer/audio/volume` = 채널별 int32 peak, dBFS = 20·log10(v/2³¹).
- ffmpeg consumer: 옵션은 `-format`, `-codec:v`, `-filter:v` 형식. `-an` 미지원(다음 토큰을 값으로 먹음) → 오디오는 mono Opus 로 최소화.
  프리뷰를 켜 두면 CasparCG CPU 가 약 3~4코어 늘어난다.
- NVIDIA GL 라이브러리가 설치돼 있으면 `LIBGL_ALWAYS_SOFTWARE=1` 만으로는 소프트웨어 GL 이 되지 않는다(libglvnd 가 NVIDIA 를 고름).
  `__EGL_VENDOR_LIBRARY_FILENAMES=/usr/share/glvnd/egl_vendor.d/50_mesa.json` 로 Mesa 를 지정한다.
- CasparCG 를 끈 직후 바로 다시 띄우면 DeckLink 출력을 열지 못할 수 있다("Could not enable primary video output"). 8초쯤 기다린다.
