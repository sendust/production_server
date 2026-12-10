# sendust playlist 제어 API

[English](CONTROL_API.en.md) · [README](../README.md)

버튼 박스, MCU(ESP32 등), Bitfocus Companion, Stream Deck, 쇼 컨트롤러, 다른 서버에서 sendust playlist 를 제어하고
상태를 받는 방법을 정리한다.

| 방식 | 주소 | 용도 |
|---|---|---|
| HTTP 간단 제어 | `http://<서버>:8300/ext/v1/…` | 한 줄 GET 으로 명령·상태 (MCU, Stream Deck) |
| OSC 제어 | UDP `<서버>:9250` `/sendust/…` | 명령 (Companion, TouchOSC, 쇼 컨트롤러) |
| OSC 상태 송신 | `/sendust/subscribe` → 구독한 곳으로 UDP | tally, TC·남은 시간 표시 |
| 매크로 | HTTP · OSC · 시리얼 | 명령 하나로 여러 동작 (재생 + UDP + 오디오, 지연) |
| 시리얼 리모트 | RS-232 / RS-422 | 고정 길이 코드 → 기능 (README 참고) |
| 전체 REST / WebSocket | `http://<서버>:8300/api/v1/…`, `/ws` | UI 가 쓰는 API 전부 (gang 제어) |

채널 번호 `n` = PLAY n (1부터). HTTP 포트는 `http.port`(기본 8300), OSC 포트는 `ext_control.osc_port`(기본 9250).

---

## 1. 명령

| 명령 | 동작 |
|---|---|
| `play` | 재생 |
| `pause`, `stop` | 일시정지 (둘이 같음) |
| `toggle` | 재생 ↔ 일시정지 |
| `top` | 클립 처음(IN)으로 |
| `next` / `prev` | 플레이리스트의 다음 / 이전 클립을 LOAD (재생하지 않음) |
| `cue` | 현재 항목을 다시 LOAD (없으면 첫 클립) |
| `eject` | 클립 내림 |
| `playlist` | Playlist play (끝나면 다음 클립 자동 재생) 켜기 ↔ 끄기 |
| `playlist_on` / `playlist_off` | Playlist play 켜기 / 끄기 |
| `clip <k>` | 리스트의 k 번째 클립을 바로 재생 (# 열 번호, PAUSE 줄은 세지 않음) |
| `aux1` / `aux2` | 환경설정 `ext_control.aux1` / `aux2` 에 지정한 명령 (clip 제외) |

없는 채널, 모르는 명령, 없는 클립 번호는 실행하지 않는다 (HTTP 는 4xx, OSC 는 서버 로그에 경고).
실행한 명령은 채널 로그에 `EXT PLAY (osc 10.0.0.5)` 처럼 남는다.

## 2. 인증과 접근 제한

| 설정 | 내용 |
|---|---|
| `ext_control.enabled` | false 면 HTTP 간단 제어 · OSC · 매크로 트리거 모두 거부 (OSC 포트도 열지 않음) |
| `ext_control.key` | HTTP 의 API 키. `?key=` 또는 `X-Api-Key` 헤더. 빈 값 = 키 없음 |
| `ext_control.allow_ips` | 허용 IP 목록 (HTTP · OSC 모두). 빈 값 = 모두 허용. 127.0.0.1 은 항상 허용 |

OSC 에는 키를 담을 자리가 없으므로 **allow_ips 로만** 제한된다. OSC 포트는 LAN 밖으로 열지 않는다.
포트·키·허용 IP 를 바꾸면 백엔드 재시작 후 적용 (환경설정 "저장 + 백엔드 재시작").

---

## 3. HTTP 간단 제어

```
GET|POST /ext/v1/<n>/<명령>[?key=<key>]      → 200 "OK\n"  |  4xx "ERR <이유>\n"
GET|POST /ext/v1/<n>/clip/<k>[?key=<key>]    → k 번째 클립 재생
GET      /ext/v1/<n>/status[?key=<key>]      → text/plain, key=value 한 줄씩
GET|POST /ext/v1/macro/<이름>[?key=<key>]    → 매크로 실행
```

| 코드 | 의미 |
|---|---|
| 200 | 실행함 |
| 400 | 잘못된 인자 (clip 번호 없음 등) |
| 401 | 키가 틀림 |
| 403 | 외부 제어 꺼짐 / 허용되지 않은 IP |
| 404 | 없는 채널 · 명령 · 매크로 |
| 409 | 지금 할 수 없음 (리스트가 비었음, 없는 클립 번호, aux 미지정) |
| 502 | CasparCG 가 명령을 거부함 |

status 응답:

```
ch=1
name=PLAY 1
status=playing            # empty | loading | playing | paused | ended | offline (CasparCG 무응답)
loop=none                 # none | single | playlist
playlist_play=1
clip=A001.mxf
frame=1234                # 원본 프레임 번호
in_frame=0
out_frame=2442            # 재생되지 않는 첫 프레임 (EDL 방식)
elapsed=00:00:41;04
remaining=00:00:39;10
item=2/5                  # 리스트의 몇 번째 클립 / 클립 수
```

예:

```sh
curl "http://nagoya1:8300/ext/v1/1/play?key=SECRET"
curl "http://nagoya1:8300/ext/v1/2/clip/3?key=SECRET"
curl -H "X-Api-Key: SECRET" http://nagoya1:8300/ext/v1/1/status
```

```cpp
// ESP32 / Arduino
HTTPClient http;
http.begin("http://<서버>:8300/ext/v1/1/play?key=SECRET");
int code = http.GET();          // 200 이면 성공
```

---

## 4. OSC 제어 (UDP 9250)

OSC 1.0 메시지와 bundle 을 받는다. 응답은 없다 (상태는 5장의 구독으로 받는다).

```
/sendust/<n>/<명령>              예) /sendust/1/play
/sendust/ch/<n>/<명령>           같은 뜻 (다른 표기)
/sendust/<n>/clip  ,i <k>        k 번째 클립 재생
/sendust/<n>/clip/<k>            같은 뜻 (인자를 못 붙이는 장비용)
/sendust/macro/<이름>            매크로 실행
```

- 인자는 없어도 된다. **첫 인자가 숫자 0 이면 버튼을 뗀 것으로 보고 무시**한다 — 누를 때 1, 뗄 때 0 을 보내는 버튼도 한 번만 동작.
- 그 외 인자 값은 쓰지 않는다 (`clip` 의 번호만 예외). `playlist ,i 1` 도 "켜기"가 아니라 토글이다 — 확실히 켜려면 `playlist_on`.
- 인자 형식 i f h d s T F N b 를 읽는다. bundle 의 시각(timetag)은 보지 않고 받는 즉시 실행한다.

```sh
oscsend nagoya1 9250 /sendust/2/play
oscsend nagoya1 9250 /sendust/1/clip i 3
oscsend nagoya1 9250 /sendust/1/playlist_off
oscsend nagoya1 9250 /sendust/macro/OPENING
```

---

## 5. OSC 상태 송신 (feedback)

```
/sendust/subscribe   [,i port]   상태 송신 시작 → <보낸 IP>:<port>
/sendust/unsubscribe [,i port]   송신 중지
/sendust/status      [,i port]   전체 상태를 한 번 보냄 (구독 없이도)
```

- port 를 빼면 메시지를 보낸 쪽의 출발(source) 포트로 보낸다.
- 구독은 **600초** 유지된다. 계속 받으려면 subscribe 를 다시 보낸다 (예: 60초마다). 백엔드가 재시작하면 구독이 모두 없어지므로
  주기적으로 보내는 것이 안전하다.
- **0.1초마다 바뀐 값만** 보내고, 구독 직후와 **5초마다 전체**를 다시 보낸다 (UDP 유실 대비).
- 받는 곳마다 별도 소켓에서 보낸다 (출발 포트는 임의). 꺼져 있거나 연결이 끊긴 받는 곳(ARP 응답 없음)은 그곳으로 가는 패킷만 버려지고,
  다른 받는 곳에는 영향이 없다. 버리기 시작하면 서버 로그에 `send buffer full, dropping` 이 한 번 남는다.
- allow_ips 가 구독에도 적용된다. 받는 곳은 최대 32곳. 구독·해제·만료는 서버 로그에 남는다.

채널마다 `/sendust/<n>/…`:

| 주소 | 인자 | 내용 |
|---|---|---|
| `state` | s | `PLAY` · `STOP` (일시정지·클립 끝·로딩 중) · `UNLOAD` (클립 없음) · `OFFLINE` (CasparCG 무응답) |
| `status` | s s | 세부 상태 `playing` `paused` `ended` `loading` `empty` `offline`, 채널 이름 |
| `playing` | i | 재생 중 1, 아니면 0 (tally) |
| `name` | s | 채널 이름 (`channels[].name`) |
| `clip` | s | 올라간 클립 파일 이름 (없으면 "") |
| `timecode` | s | 현재 프레임 TC = 파일 시작 TC + 위치 (`;` = drop frame) |
| `elapsed` | s | IN 부터 경과 |
| `remaining` | s | OUT 까지 남은 시간 (마지막 프레임 = 00:00:00:00) |
| `duration` | s | OUT − IN |
| `remaining_sec` | f | 남은 초 (0.1초 단위) |
| `playlist` | i | Playlist play 1 = 켜짐, 0 = 꺼짐 |
| `item` | i | 리스트에서 몇 번째 클립인지 (# 열, 0 = 리스트 밖) |
| `items` | i | 리스트의 클립 수 |
| `next` | s | 다음 클립 이름 (없으면 "") |
| `loop` | s | 반복 모드 `none` `single` `playlist` |

전체를 보낼 때는 `/sendust/channels ,i <채널 수>` 도 함께 보낸다. 클립이 없으면 TC·시간 값은 "" 와 0.0.

Python 으로 받기:

```python
import socket, struct
s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.bind(("", 12345))
def pad(b): return b + b"\0" * (4 - len(b) % 4)
s.sendto(pad(b"/sendust/subscribe") + pad(b",i") + struct.pack(">i", 12345), ("nagoya1", 9250))
while True:
    print(s.recv(1500))        # /sendust/1/timecode ,s 09:35:42;00 ...
```

### Bitfocus Companion 예

1. Generic OSC 연결: 대상 `<서버>`, 포트 9250, **수신(listen) 포트 12345**.
2. 트리거 "시작할 때 + 60초마다": OSC 보내기 `/sendust/subscribe` 인자 int 12345.
3. 버튼: 누르면 `/sendust/1/toggle`, 피드백 `/sendust/1/state` == `PLAY` 이면 빨강.
   변수 `/sendust/1/remaining` 을 버튼 글자로 쓰면 남은 시간이 보인다.

---

## 6. 매크로

명령 하나로 여러 동작을 시간차를 두고 실행한다. 정의는 환경설정 "매크로" (README 참고).

```
HTTP    GET|POST /ext/v1/macro/<이름>[?key=]   → 200 "OK" | 404 "ERR no macro <이름>"
OSC     /sendust/macro/<이름>                  (인자 0 = 무시)
시리얼  프로토콜 기능 "MACRO — <이름>"
```

동작: 재생 명령(1장, clip n 포함), UDP 패킷, AUDIO(짧은 오디오 파일을 `casparcg.audio_layer` 에 재생).
지연 기준은 "명령 수신" 또는 "PLAY 시작"(채널이 실제로 재생을 시작한 순간, 10초 안에 시작 안 하면 건너뜀).

---

## 7. 전체 REST / WebSocket API (gang 제어)

UI 의 모든 기능이 `/api/v1` REST 와 `/ws` WebSocket 으로 되어 있어 다른 서버의 gang 제어 UI 가 그대로 쓸 수 있다.
로그인이 켜진 서버는 `X-Api-Key: <ext_control.key>` 헤더로 접근한다. 브라우저에서 직접 부르려면 `gang.allow_origins` 에
gang UI 의 origin 을 넣는다. 여기서 `{idx}` 는 0 부터 (PLAY 1 = 0).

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
| POST | `/api/v1/keyfill/probe`, `/keyfill/start` | Key/Fill 분리 검사 / 시작 |
| GET, HEAD | `/media/<path>`, `/raw/<media|host>/<path>` | 파일 원본 (HTTP Range 206, inline, 루트 밖 403) |
| GET / POST | `/api/v1/caspar/channels` | casparcg.config 출력 채널 읽기 / 저장 `{channels: [{video_mode, device}]}` |
| GET / POST | `/api/v1/caspar/config` | casparcg.config 전체 텍스트 `{path, text, mtime, writable}` / 저장 `{text, mtime}` (XML 검사, mtime 이 다르면 409) |
| GET | `/api/v1/caspar/log?file=&lines=500&level=trace&hide_amcp=true` | CasparCG 로그 파일 끝부분 |
| GET / POST | `/api/v1/caspar/service`, `/caspar/service/{start|stop|restart|enable|disable}` | CasparCG 서비스 상태 / 제어 |
| GET / POST | `/api/v1/settings` | 환경설정 읽기 / 저장 `{config, password}` (password null = 유지) |
| POST | `/api/v1/backend/restart` | 백엔드 재시작 |
| POST | `/api/v1/macro/test`, `/api/v1/udp/test` | 매크로 / UDP 패킷 테스트 실행 |
| WS | `/ws?page=<page>&ch=<idx>` | `hello`(전체 상태) 후 `tick`(20 Hz), `playlist`, `log`, `job`, `fs`, `sys`, `clients`, `tc_mode` 이벤트 |

프레임 단위: API 는 원본(소스) 프레임 번호. `out` 은 EDL 처럼 재생되지 않는 첫 프레임 (길이 = out − in).

---

## 8. 구현 위치

| 파일 | 내용 |
|---|---|
| `backend/ext.py` | 명령 실행, HTTP 간단 제어 상태, OSC 수신 · 주소 해석 · allow_ips |
| `backend/osc_feedback.py` | 구독 관리, 상태 송신 |
| `backend/osc.py` | OSC 1.0 파서 / 인코더 (외부 라이브러리 없음) |
| `backend/macros.py` | 매크로 실행 |
| `backend/main.py` | HTTP 경로 (`/ext/v1/…`, `/api/v1/…`, `/ws`) |
