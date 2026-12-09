// Settings page: CasparCG service control, channel plan (from casparcg.config), every key of
// sendust_player.json. Saving writes the file; a backend restart applies it.
import { $, $$, api, esc, toast, ask, copyText, fmtBytes } from "./common.js";

let base = null;      // config as loaded (for "dirty")
let cfg = null;       // working copy
let detect = null;
let passwordSet = false;

// ---- field descriptions: [dotted key, label, type, extra] ----------------------------------
const TC = [["source", "파일 TC (빨간 TC)"], ["elapsed", "경과 (흰 TC, IN = 0)"]];
const EXT_CMDS = ["", "play", "pause", "stop", "toggle", "top", "next", "prev", "eject", "cue", "playlist", "playlist_on", "playlist_off"];
const GROUPS = {
  "g-general": [["title", "프로그램 제목", "text"], ["http.host", "HTTP 주소 (bind)", "text"], ["http.port", "HTTP 포트", "int"],
    ["user_button.label", "런처 사용자 버튼 이름", "text"],
    ["user_button.url", "런처 사용자 버튼 주소 (빈 값 = 버튼 숨김 · {hostname} {host} {port} {protocol} {origin} = 런처 페이지 주소)", "text"]],
  "g-auth": [["auth", "웹 UI 로그인 사용", "bool"], ["__password", "새 비밀번호", "password"]],
  "g-caspar": [["casparcg.host", "CasparCG 주소", "text"], ["casparcg.amcp_port", "AMCP 포트", "int"],
    ["casparcg.osc_port", "OSC 수신 포트", "int"], ["casparcg.media_path", "media 경로", "text"],
    ["casparcg.template_path", "template 경로", "text"], ["casparcg.video_layer", "재생 레이어", "int"],
    ["casparcg.osd_route_layer", "OSD route 레이어", "int"], ["casparcg.osd_overlay_layer", "OSD 오버레이 레이어", "int"],
    ["casparcg.audio_layer", "매크로 오디오 레이어 (재생 채널 clean 출력 · 저장 즉시 적용)", "int"],
    ["casparcg.config_path", "casparcg.config 경로", "text"], ["casparcg.service", "서비스 이름 (systemd)", "text"],
    ["casparcg.log_dir", "로그 폴더 (빈 값 = casparcg.config)", "text"]],
  "g-media": [["browser.lower_root", "브라우저 아래 판넬 시작 경로", "text"], ["shared_playlist_path", "공유 리스트 A~D 폴더", "text"],
    ["playlist.image_sec", "이미지 기본 길이 (초)", "num"],
    ["playlist.preload_sec", "다음 클립 LOADBG 시점 (끝나기 n초 전, 1~60 · 저장 즉시 적용)", "num"], ["zoom_timeline.seconds", "확대 타임라인 ± 초", "num"]],
  "g-osd": [["osd.update_frames", "갱신 주기 (프레임)", "int"], ["osd.offset_frames", "TC 지연 보정 (프레임)", "int"],
    ["osd.box", "반투명 배경", "bool"],
    ["osd.timecode.enabled", "TC 표시", "bool"], ["osd.timecode.label", "TC 라벨", "bool"],
    ["osd.timecode.x", "TC x (0~1)", "num"], ["osd.timecode.y", "TC y (0~1)", "num"], ["osd.timecode.size", "TC 크기 (화면 높이 비율)", "num"],
    ["osd.filename.enabled", "파일명 표시", "bool"], ["osd.filename.x", "파일명 x", "num"], ["osd.filename.y", "파일명 y", "num"],
    ["osd.filename.size", "파일명 크기", "num"]],
  "g-sdi": [["sdi_preview.rtsp_base", "RTSP 주소 (mediamtx)", "text"], ["sdi_preview.path_prefix", "스트림 이름 접두어", "text"],
    ["sdi_preview.webrtc_port", "WebRTC 포트", "int"], ["sdi_preview.args", "인코딩 옵션 (빈 값 = 기본)", "text"]],
  "g-ext": [["ext_control.enabled", "외부 제어 사용", "bool"], ["ext_control.key", "API 키", "text"],
    ["ext_control.osc_port", "OSC 제어 포트", "int"], ["ext_control.allow_ips", "OSC 허용 IP (쉼표)", "list"],
    ["ext_control.aux1", "aux1 = ", "select", EXT_CMDS], ["ext_control.aux2", "aux2 = ", "select", EXT_CMDS],
    ["gang.allow_origins", "gang UI origin (쉼표)", "list"]],
};

const getK = (o, k) => k.split(".").reduce((a, p) => (a == null ? undefined : a[p]), o);
function setK(o, k, v) {
  const ps = k.split("."), last = ps.pop();
  let a = o;
  for (const p of ps) a = a[p] ??= {};
  a[last] = v;
}

function fieldHtml([k, label, type, extra]) {
  let inp;
  if (type === "bool") inp = `<label class="uchk"><input type="checkbox" data-k="${k}"></label>`;
  else if (type === "select") inp = `<select data-k="${k}">${extra.map(v => `<option value="${v}">${v || "(없음)"}</option>`).join("")}</select>`;
  else if (type === "password") inp = `<input type="password" data-k="${k}" autocomplete="new-password" placeholder="(변경 안 함)">`;
  else inp = `<input type="${type === "text" || type === "list" ? "text" : "number"}" ${type === "num" ? 'step="any"' : ""} data-k="${k}" data-t="${type}">`;
  return `<label class="fld"><span>${esc(label)}</span>${inp}</label>`;
}

function readInput(el) {
  const t = el.dataset.t;
  if (el.type === "checkbox") return el.checked;
  if (t === "int") return el.value === "" ? null : Math.round(Number(el.value));
  if (t === "num") return el.value === "" ? null : Number(el.value);
  if (t === "list") return el.value.split(",").map(s => s.trim()).filter(Boolean);
  return el.value;
}
function writeInput(el, v) {
  if (el.type === "checkbox") el.checked = !!v;
  else if (el.dataset.t === "list") el.value = (v || []).join(", ");
  else el.value = v ?? "";
}

// ---- render --------------------------------------------------------------------------------
function renderForm() {
  for (const [id, fields] of Object.entries(GROUPS)) $("#" + id).innerHTML = fields.map(fieldHtml).join("");
  for (const el of $$("[data-k]")) {
    if (el.dataset.k === "__password") continue;
    writeInput(el, getK(cfg, el.dataset.k));
    el.oninput = el.onchange = () => { setK(cfg, el.dataset.k, readInput(el)); markDirty(); };
  }
  const pw = $('[data-k="__password"]');
  pw.placeholder = passwordSet ? "(설정됨 — 바꿀 때만 입력)" : "(없음)";
  pw.oninput = markDirty;
}

function chOptions(sel, withNone) {
  const chs = detect?.channels ?? [];
  const nums = new Set(chs.map(c => c.n));
  if (sel != null) nums.add(sel);   // keep a configured channel even if casparcg.config has fewer
  return (withNone ? `<option value="">없음</option>` : "") + [...nums].sort((a, b) => a - b).map(n => {
    const c = chs.find(x => x.n === n);
    return `<option value="${n}" ${n === sel ? "selected" : ""}>ch${n}${c ? ` · ${esc(c.label)}` : " (casparcg.config 에 없음)"}</option>`;
  }).join("");
}

function renderChannels() {
  $("#ch-table tbody").innerHTML = cfg.channels.map((c, i) => `<tr data-i="${i}">
    <td class="mono">${i + 1}</td>
    <td><input type="text" data-f="name" value="${esc(c.name)}"></td>
    <td><select data-f="clean_out">${chOptions(c.clean_out, false)}</select></td>
    <td><select data-f="osd_out">${chOptions(c.osd_out ?? null, true)}</select></td>
    <td><select data-f="tc_mode">${TC.map(([v, l]) => `<option value="${v}" ${c.tc_mode === v ? "selected" : ""}>${l}</option>`).join("")}</select></td>
    <td><select data-f="serial">${serialOptions(c.serial)}</select></td>
    <td><button class="ibtn" data-del="${i}" title="이 재생 채널 삭제">✕</button></td></tr>`).join("");
  for (const el of $$("#ch-table [data-f]")) el.onchange = el.oninput = () => {
    const c = cfg.channels[Number(el.closest("tr").dataset.i)], f = el.dataset.f;
    c[f] = f === "name" || f === "tc_mode" || f === "serial" ? el.value : (el.value === "" ? null : Number(el.value));
    markDirty();
  };
  for (const b of $$("#ch-table [data-del]")) b.onclick = () => { cfg.channels.splice(Number(b.dataset.del), 1); renderChannels(); markDirty(); };
}

function renderDetect() {
  const d = detect;
  $("#cc-path").textContent = d.path || "";
  $("#cc-table tbody").innerHTML = d.channels.map(c => `<tr>
    <td class="mono">ch${c.n}</td><td class="mono">${esc(c.video_mode)}</td><td>${esc(c.label)}</td>
    <td>${c.live ? `<span class="live-on">● 동작 중</span> ${esc(c.live_format || "")}` : `<span class="live-off">● 응답 없음</span>`}</td>
    <td>${esc((d.used[c.n] || []).join(", ")) || '<span class="dim">-</span>'}</td></tr>`).join("") ||
    `<tr><td colspan="5" class="dim">casparcg.config 에서 채널을 찾지 못했습니다</td></tr>`;
  $("#cc-err").innerHTML = d.error ? `<div class="bad-box">casparcg.config 읽기 실패: ${esc(d.error)}</div>` : "";
  const n = d.channels.length;
  $("#plan-desc").textContent = n ? `감지된 CasparCG 채널 ${n}개 → 클린만: 재생 ${n}채널 / 클린+OSD: 재생 ${Math.ceil(n / 2)}채널` : "";
}

function applyPlan(withOsd) {
  const chs = (detect?.channels ?? []).map(c => c.n);
  if (!chs.length) return toast("casparcg.config 에서 감지된 채널이 없습니다");
  const old = cfg.channels;
  const out = [];
  for (let i = 0; i < chs.length; i += withOsd ? 2 : 1) {
    const k = out.length, prev = old[k] || {};
    out.push({ channel_index: k, name: prev.name || `PLAY ${k + 1}`, clean_out: chs[i],
               osd_out: withOsd ? (chs[i + 1] ?? null) : null, tc_mode: prev.tc_mode || "source" });
  }
  cfg.channels = out;
  setK(cfg, "osd.enabled", withOsd);
  writeInput($('[data-k="osd.enabled"]'), withOsd);
  renderChannels(); markDirty();
}

// ---- serial remote --------------------------------------------------------------------------
let serStat = { ports: [], recent: [], devices: [], actions: {}, bauds: [9600] };
const ser = () => (cfg.serial ??= { ports: [], protocols: [] });
function serialOptions(sel) {
  const names = (cfg.serial?.ports ?? []).map(p => p.name);
  if (sel && !names.includes(sel)) names.push(sel);
  return `<option value="">없음 (시리얼 제어 안 받음)</option>` +
    names.map(n => `<option value="${esc(n)}" ${n === sel ? "selected" : ""}>${esc(n)}</option>`).join("");
}
const opt = (v, cur, label = v) => `<option value="${esc(String(v))}" ${String(v) === String(cur) ? "selected" : ""}>${esc(String(label))}</option>`;
function renderSerial() {
  const s = ser(), st = serStat;
  // ports
  $("#ser-ports tbody").innerHTML = s.ports.map((p, i) => {
    const live = st.ports.find(x => x.name === p.name);
    const state = !p.enabled && p.enabled !== undefined ? '<span class="dim">꺼짐</span>'
      : !live ? '<span class="dim">저장하면 적용</span>'
      : live.open ? `<span class="ok">● 열림</span> <span class="dim">${live.frames}프레임${live.dropped ? ` · 버림 ${live.dropped}` : ""}</span>`
      : `<span class="bad" title="${esc(live.error)}">● ${esc(live.error)}</span>`;
    return `<tr data-i="${i}">
      <td><input type="checkbox" data-p="enabled" ${p.enabled !== false ? "checked" : ""}></td>
      <td><input type="text" data-p="name" value="${esc(p.name)}"></td>
      <td><input type="text" data-p="device" list="ser-devs" value="${esc(p.device || "")}" placeholder="/dev/ttyUSB0"></td>
      <td><select data-p="baud">${st.bauds.map(b => opt(b, p.baud)).join("")}</select></td>
      <td><select data-p="bytesize">${[8, 7, 6, 5].map(b => opt(b, p.bytesize ?? 8)).join("")}</select></td>
      <td><select data-p="parity">${[["N", "없음"], ["E", "짝수"], ["O", "홀수"]].map(([v, l]) => opt(v, p.parity ?? "N", l)).join("")}</select></td>
      <td><select data-p="stopbits">${[1, 2].map(b => opt(b, p.stopbits ?? 1)).join("")}</select></td>
      <td><input type="number" data-p="timeout_ms" min="1" max="5000" value="${p.timeout_ms ?? 50}"></td>
      <td><select data-p="protocol">${s.protocols.map(x => opt(x.name, p.protocol)).join("")}</select></td>
      <td>${state}</td>
      <td><button class="ibtn" data-pdel="${i}" title="이 포트 삭제">✕</button></td></tr>`;
  }).join("") || '<tr><td colspan="11" class="dim">시리얼 포트가 없습니다</td></tr>';
  let dl = $("#ser-devs");
  if (!dl) { dl = document.createElement("datalist"); dl.id = "ser-devs"; document.body.append(dl); }
  dl.innerHTML = st.devices.map(d => `<option value="${esc(d.device)}">${esc(d.label)}</option>`).join("");
  for (const el of $$("#ser-ports [data-p]")) el.onchange = () => {
    const p = s.ports[Number(el.closest("tr").dataset.i)], k = el.dataset.p;
    let v = el.type === "checkbox" ? el.checked : ["baud", "bytesize", "stopbits", "timeout_ms"].includes(k) ? Number(el.value) : el.value.trim();
    if (k === "name") {   // keep channel assignments pointing at the renamed port
      if (!v || s.ports.some(x => x !== p && x.name === v)) { toast("포트 이름이 비었거나 이미 있습니다"); return renderSerial(); }
      for (const c of cfg.channels) if (c.serial === p.name) c.serial = v;
    }
    p[k] = v;
    renderSerial(); renderChannels(); markDirty();
  };
  for (const b of $$("#ser-ports [data-pdel]")) b.onclick = () => {
    const p = s.ports.splice(Number(b.dataset.pdel), 1)[0];
    for (const c of cfg.channels) if (c.serial === p.name) c.serial = "";
    renderSerial(); renderChannels(); markDirty();
  };
  // protocols: one action per code (several actions, delays, audio = a macro)
  const acts = Object.entries(st.actions).filter(([a]) => a !== "udp" && a !== "macro");
  $("#ser-protos").innerHTML = s.protocols.map((pr, i) => `<div class="proto" data-i="${i}">
    <div class="ph">
      <label>이름 <input type="text" data-r="name" value="${esc(pr.name)}" style="width:180px"></label>
      <label title="한 명령의 바이트 수">길이 <input type="number" data-r="length" min="1" max="64" value="${pr.length}" style="width:70px"> byte</label>
      <label title="받은 바이트를 이 순서로 다시 놓은 뒤 코드와 비교 (1부터). 예: 2 1 = 순서 뒤집기. 비우면 받은 순서">바이트 순서
        <input type="text" data-r="order" value="${esc(pr.order || "")}" placeholder="받은 순서" style="width:110px"></label>
      <span class="sp" style="flex:1"></span>
      <span class="dim">사용 포트: ${esc(s.ports.filter(p => p.protocol === pr.name).map(p => p.name).join(", ") || "-")}</span>
      <button class="ibtn" data-rdel="${i}" title="이 프로토콜 삭제" ${s.ports.some(p => p.protocol === pr.name) ? "disabled" : ""}>✕</button>
    </div>
    <table class="tb"><thead><tr><th style="width:150px">코드 (16진수)</th><th>기능</th><th style="width:110px">값</th><th style="width:110px"></th></tr></thead><tbody>
    ${(pr.commands || []).map((c, k) => {
      const twice = c.code && pr.commands.filter(x => x.code === c.code).length > 1;
      const miss = missingRef(c);
      return `<tr data-k="${k}">
      <td><input type="text" class="code ${codeOk(c.code, pr.length) && !twice ? "" : "bad"}" data-c="code" value="${esc(c.code)}" placeholder="${"00".repeat(pr.length)}" title="${twice ? "같은 코드가 두 번 있습니다 — 여러 기능은 매크로로 묶으세요" : ""}"></td>
      <td><select data-c="action" class="${miss ? "bad" : ""}" title="${esc(miss)}">${actionOptions(c, acts, true)}</select></td>
      <td>${c.action === "clip" ? `<input type="number" data-c="clip" min="1" step="1" value="${c.clip ?? 1}" style="width:70px" title="playlist 몇 번째 클립 (PAUSE 줄은 세지 않음)"> 번` : ""}</td>
      <td style="white-space:nowrap"><button class="ubtn sm" data-ctest="${k}" title="이 코드를 받은 것처럼 실행 (저장된 설정 기준, 실제로 동작)" ${codeOk(c.code, pr.length) ? "" : "disabled"}>테스트</button>
        <button class="ibtn" data-cdel="${k}" title="이 명령 삭제">✕</button></td></tr>`;
    }).join("")}
    </tbody></table>
    <div class="row-btns"><button class="ubtn sm" data-cadd="${i}">+ 명령 추가</button></div></div>`).join("") ||
    '<div class="dim">프로토콜이 없습니다</div>';
  for (const el of $$("#ser-protos [data-r]")) el.onchange = () => {
    const pr = s.protocols[Number(el.closest(".proto").dataset.i)], k = el.dataset.r;
    const v = k === "length" ? Math.round(Number(el.value)) : el.value.trim();
    if (k === "name") {
      if (!v || s.protocols.some(x => x !== pr && x.name === v)) { toast("프로토콜 이름이 비었거나 이미 있습니다"); return renderSerial(); }
      for (const p of s.ports) if (p.protocol === pr.name) p.protocol = v;
    }
    pr[k] = v;
    renderSerial(); markDirty();
  };
  for (const el of $$("#ser-protos [data-c]")) el.onchange = () => {
    const pr = s.protocols[Number(el.closest(".proto").dataset.i)], c = pr.commands[Number(el.closest("tr").dataset.k)];
    const f = el.dataset.c;
    if (f === "code") c.code = el.value.replace(/\s+/g, "").toLowerCase();
    else if (f === "clip") c.clip = Math.max(1, Math.round(Number(el.value) || 1));
    else if (f === "action") setAction(c, el.value);
    renderSerial(); markDirty();
  };
  for (const b of $$("#ser-protos [data-cdel]")) b.onclick = () => {
    s.protocols[Number(b.closest(".proto").dataset.i)].commands.splice(Number(b.dataset.cdel), 1); renderSerial(); markDirty();
  };
  for (const b of $$("#ser-protos [data-ctest]")) b.onclick = () => testCode(s.protocols[Number(b.closest(".proto").dataset.i)], Number(b.dataset.ctest));
  for (const b of $$("#ser-protos [data-cadd]")) b.onclick = () => {
    const pr = s.protocols[Number(b.dataset.cadd)];
    (pr.commands ??= []).push({ code: "", action: "play" }); renderSerial(); markDirty();
  };
  for (const b of $$("#ser-protos [data-rdel]")) b.onclick = () => { s.protocols.splice(Number(b.dataset.rdel), 1); renderSerial(); markDirty(); };
  renderMacros();
  renderUdp();
  renderSerialMonitor();
  const perm = st.ports.find(p => /Permission denied/.test(p.error));
  $("#ser-hint").innerHTML = perm ? `<div class="warn-box">백엔드가 시리얼 장치를 열 권한이 없습니다. 서버에서 한 번 실행한 뒤 다시 로그인해 백엔드를 재시작하세요:
    <code class="cmd">sudo usermod -aG dialout ${esc(st.user || "$USER")}</code></div>` : "";
}
// [테스트]: run one code as if the ports using this protocol had received it -- on air, so ask first.
// The backend runs the SAVED settings; unsaved edits of the serial section are pointed out.
async function testCode(pr, k) {
  const code = pr.commands[k].code;
  const savedPr = base.serial?.protocols?.find(x => x.name === pr.name);
  const row = (savedPr?.commands || []).find(c => c.code === code);
  const ports = serStat.ports.filter(p => p.protocol === pr.name);
  const chans = cfg.channels.filter(c => ports.some(p => p.name === c.serial)).map(c => c.name);
  const unsaved = JSON.stringify(cfg.serial) !== JSON.stringify(base.serial);
  if (!row) return toast(`코드 ${code} 는 아직 저장되지 않았습니다 — 저장한 뒤 테스트하세요`, 3000);
  if (!ports.length) return toast(`프로토콜 ${pr.name} 을 쓰는 (열린) 포트가 없습니다`, 3000);
  const mac = row.action === "macro" ? base.macros?.find(m => m.name === row.macro) : null;
  const where = mac ? (mac.channel ? ` 매크로 채널 ${cfg.channels[mac.channel - 1]?.name ?? mac.channel} 에서 실제로 동작합니다 (송출 중이면 화면에 나갑니다).` : " 매크로에 재생 채널이 없습니다.")
    : row.action === "udp" ? " UDP 패킷이 실제로 나갑니다."
    : chans.length ? ` 재생 채널 ${chans.join(", ")} 에서 실제로 동작합니다 (송출 중이면 화면에 나갑니다).` : " 이 포트를 쓰는 재생 채널이 없어 동작하지 않습니다.";
  const ok = await ask({
    title: `코드 ${code} 테스트`, ok: "실행", danger: true,
    message: `${ports.map(p => p.name).join(", ")} 에서 이 코드를 받은 것처럼 실행합니다.${where}` +
      (unsaved ? " 시리얼 설정에 저장하지 않은 변경이 있습니다: 저장된 설정으로 실행합니다." : ""),
    list: mac ? macroLines(mac) : [actLabel(row)],
  });
  if (!ok) return;
  try {
    const r = await api("serial/test", { protocol: pr.name, code });
    toast(`테스트 실행: ${r.ports.map(p => `${p.port} → ${p.channels.join(", ") || "채널 없음"}`).join(" / ")}`, 2500);
    setTimeout(pollSerial, 300);
  } catch (e) { toast(`테스트 실패: ${e.message}`, 4000); }
}

// ---- actions shared by serial commands and macro rows -----------------------------------------
const actVal = r => r.action === "udp" ? `udp:${r.packet ?? ""}` : r.action === "macro" ? `macro:${r.macro ?? ""}` : r.action;
function actionOptions(r, acts, withMacros) {
  const pks = cfg.udp_packets ?? [], macs = cfg.macros ?? [], v = actVal(r);
  let h = acts.map(([a, l]) => opt(a, v, `${a.toUpperCase()} — ${l}`)).join("");
  if (withMacros && (macs.length || r.action === "macro"))
    h += `<optgroup label="매크로 실행">${macs.map(m => opt(`macro:${m.name}`, v, `MACRO — ${m.name}  (${m.rows?.length ?? 0}개 동작)`)).join("")}
      ${r.action === "macro" && !macs.some(m => m.name === r.macro) ? opt(v, v, `MACRO — ${r.macro} (없는 매크로)`) : ""}</optgroup>`;
  if (pks.length || r.action === "udp")
    h += `<optgroup label="UDP 패킷 전송">${pks.map(x => opt(`udp:${x.name}`, v, `UDP — ${x.name}  (${x.host}:${x.port})`)).join("")}
      ${r.action === "udp" && !pks.some(x => x.name === r.packet) ? opt(v, v, `UDP — ${r.packet} (없는 패킷)`) : ""}</optgroup>`;
  return h;
}
function setAction(r, val) {
  for (const k of ["packet", "macro", "clip", "file", "volume"]) delete r[k];
  if (val.startsWith("udp:")) { r.action = "udp"; r.packet = val.slice(4); }
  else if (val.startsWith("macro:")) { r.action = "macro"; r.macro = val.slice(6); }
  else {
    r.action = val;
    if (val === "clip") r.clip = 1;
    if (val === "audio") { r.file = ""; r.volume = 1; }
  }
}
function missingRef(r) {
  if (r.action === "udp" && !(cfg.udp_packets ?? []).some(x => x.name === r.packet)) return "없는 UDP 패킷입니다";
  if (r.action === "macro" && !(cfg.macros ?? []).some(m => m.name === r.macro)) return "없는 매크로입니다";
  return "";
}
function actLabel(r) {
  const a = r.action === "udp" ? `UDP ${r.packet}` : r.action === "macro" ? `MACRO ${r.macro}` : r.action === "clip" ? `${r.clip}번 클립 재생`
    : r.action === "audio" ? `AUDIO ${r.file} (볼륨 ${r.volume ?? 1})` : r.action.toUpperCase();
  return a + (r.delay_ms ? ` · +${r.delay_ms} ms` : "") + (r.anchor === "play" ? " (PLAY 시작 기준)" : "");
}
const macroLines = m => (m.rows || []).map((r, i) => `${i + 1}. ${actLabel(r)}`);

// ---- macros --------------------------------------------------------------------------------
const audioInfo = {};   // file -> {ok, duration, error} | "pending"
function audioState(f) {
  if (!f) return '<span class="bad">파일을 정하세요</span>';
  const x = audioInfo[f];
  if (x === undefined) {
    audioInfo[f] = "pending";
    api(`macro/audio_info?path=${encodeURIComponent(f)}`).then(r => { audioInfo[f] = r; renderMacros(); })
      .catch(e => { audioInfo[f] = { ok: false, error: e.message }; renderMacros(); });
  }
  if (!x || x === "pending") return '<span class="dim">확인 중…</span>';
  return x.ok ? `<span class="ok">${x.duration.toFixed(2)}초</span>` : `<span class="bad">${esc(x.error)}</span>`;
}
const serialRefs = (key, name) => (cfg.serial?.protocols ?? []).flatMap(pr => (pr.commands || [])
  .filter(c => c.action === key && c[key === "udp" ? "packet" : "macro"] === name).map(c => `시리얼 ${pr.name} ${c.code}`));
function renderMacros() {
  const macs = (cfg.macros ??= []), mv = serStat.macros || {};
  const acts = Object.entries(mv.actions || {}).filter(([a]) => a !== "udp");
  const anchors = Object.entries(mv.anchors || { cmd: "명령 수신", play: "PLAY 시작" });
  const nameOk = n => /^[A-Za-z0-9_.\-]{1,40}$/.test(n || "");
  $("#mac-list").innerHTML = macs.map((m, i) => {
    const refs = serialRefs("macro", m.name), dup = macs.filter(x => x.name === m.name).length > 1;
    const chName = m.channel ? cfg.channels[m.channel - 1]?.name : null;
    return `<div class="proto mac" data-i="${i}">
    <div class="ph">
      <label>이름 <input type="text" data-mh="name" value="${esc(m.name)}" class="mono ${nameOk(m.name) && !dup ? "" : "bad"}" style="width:170px" title="영문, 숫자, _ . - (HTTP / OSC 주소에 쓰입니다)"></label>
      <label title="재생 · 클립 · 오디오 동작과 PLAY 시작 기준이 이 채널에서 동작합니다">채널 <select data-mh="channel">
        <option value="">없음 (UDP 만)</option>${cfg.channels.map((c, k) => opt(k + 1, m.channel ?? "", c.name || `PLAY ${k + 1}`)).join("")}</select></label>
      <span class="sp" style="flex:1"></span>
      <span class="dim mono trig" title="외부에서 실행하는 주소 (외부 제어 · gang 의 API 키 / 허용 IP 적용)">HTTP /ext/v1/macro/${esc(m.name)} · OSC /sendust/macro/${esc(m.name)}</span>
      <span class="dim" title="${esc(refs.join("\n"))}">${refs.length ? `시리얼 ${refs.length}곳` : ""}</span>
      <button class="ubtn sm" data-mtest="${i}" title="저장된 이 매크로를 지금 실행 (실제로 동작)">테스트</button>
      <button class="ibtn" data-mdel="${i}" title="${refs.length ? "시리얼 명령에서 쓰는 중이라 지울 수 없습니다" : "이 매크로 삭제"}" ${refs.length ? "disabled" : ""}>✕</button>
    </div>
    <table class="tb"><thead><tr><th style="width:36px">#</th><th style="width:300px">동작</th><th>값</th>
      <th style="width:100px" title="기준 시각부터 이만큼 뒤에 실행 (ms, 0 = 바로)">지연 ms</th>
      <th style="width:140px" title="명령 수신: 트리거를 받은 순간부터&#10;PLAY 시작: 매크로 채널이 실제로 재생을 시작한 순간부터 (CasparCG OSC 로 확인, 10초 안에 시작하지 않으면 실행 안 함)">기준</th>
      <th style="width:110px"></th></tr></thead><tbody>
    ${(m.rows || []).map((r, k) => {
      const miss = missingRef(r), needCh = !m.channel && (r.action !== "udp" || r.anchor === "play");
      let val = "";
      if (r.action === "clip") val = `<input type="number" data-m="clip" min="1" step="1" value="${r.clip ?? 1}" style="width:70px"> 번 클립`;
      else if (r.action === "audio") val = `<input type="text" data-m="file" value="${esc(r.file || "")}" class="mono ${audioInfo[r.file]?.ok === false || !r.file ? "bad" : ""}" placeholder="폴더/파일.wav (media 폴더 기준)" style="width:260px">
        <label class="dim" title="0~${mv.volume_max ?? 2} (1 = 원래 크기)">볼륨 <input type="number" data-m="volume" min="0" max="${mv.volume_max ?? 2}" step="0.05" value="${r.volume ?? 1}" style="width:70px"></label>
        <div class="udp-prev">${audioState(r.file)}</div>`;
      return `<tr data-k="${k}">
      <td class="salvo-n">${k + 1}</td>
      <td><select data-m="action" class="${miss || needCh ? "bad" : ""}" title="${esc(miss || (needCh ? "채널이 필요합니다" : ""))}">${actionOptions(r, acts, false)}</select></td>
      <td>${val}</td>
      <td><input type="number" data-m="delay_ms" min="0" max="600000" step="1" value="${r.delay_ms || 0}" style="width:90px"></td>
      <td><select data-m="anchor">${anchors.map(([a, l]) => opt(a, r.anchor || "cmd", l)).join("")}</select></td>
      <td style="white-space:nowrap"><button class="ibtn" data-mup="${k}" title="위로" ${k ? "" : "disabled"}>↑</button>
        <button class="ibtn" data-mdown="${k}" title="아래로" ${k < m.rows.length - 1 ? "" : "disabled"}>↓</button>
        <button class="ibtn" data-mrdel="${k}" title="이 동작 삭제">✕</button></td></tr>`;
    }).join("")}
    </tbody></table>
    <div class="row-btns"><button class="ubtn sm" data-madd="${i}">+ 동작 추가</button></div></div>`;
  }).join("") || '<div class="dim">매크로가 없습니다</div>';
  const macOf = el => macs[Number(el.closest(".mac").dataset.i)];
  for (const el of $$("#mac-list [data-mh]")) el.onchange = () => {
    const m = macOf(el);
    if (el.dataset.mh === "name") {
      const v = el.value.trim();
      if (!v || macs.some(x => x !== m && x.name === v)) { toast("매크로 이름이 비었거나 이미 있습니다"); return renderSerial(); }
      for (const pr of cfg.serial?.protocols ?? []) for (const c of pr.commands || []) if (c.action === "macro" && c.macro === m.name) c.macro = v;
      m.name = v;
    } else m.channel = el.value ? Number(el.value) : null;
    renderSerial(); markDirty();
  };
  for (const el of $$("#mac-list [data-m]")) el.onchange = () => {
    const r = macOf(el).rows[Number(el.closest("tr").dataset.k)], f = el.dataset.m;
    if (f === "action") setAction(r, el.value);
    else if (f === "clip") r.clip = Math.max(1, Math.round(Number(el.value) || 1));
    else if (f === "delay_ms") r.delay_ms = Math.max(0, Math.round(Number(el.value) || 0));
    else if (f === "volume") r.volume = Math.max(0, Number(el.value) || 0);
    else if (f === "file") r.file = el.value.trim().replace(/^\/+/, "");
    else r[f] = el.value;
    renderSerial(); markDirty();
  };
  const move = (el, d) => { const rows = macOf(el).rows, k = Number(el.closest("tr").dataset.k); [rows[k], rows[k + d]] = [rows[k + d], rows[k]]; renderSerial(); markDirty(); };
  for (const b of $$("#mac-list [data-mup]")) b.onclick = () => move(b, -1);
  for (const b of $$("#mac-list [data-mdown]")) b.onclick = () => move(b, 1);
  for (const b of $$("#mac-list [data-mrdel]")) b.onclick = () => { macOf(b).rows.splice(Number(b.dataset.mrdel), 1); renderSerial(); markDirty(); };
  for (const b of $$("#mac-list [data-madd]")) b.onclick = () => {
    (macOf(b).rows ??= []).push({ action: "udp", packet: cfg.udp_packets?.[0]?.name ?? "", delay_ms: 0, anchor: "play" });
    if (!cfg.udp_packets?.length) setAction(macOf(b).rows.at(-1), "audio");
    renderSerial(); markDirty();
  };
  for (const b of $$("#mac-list [data-mdel]")) b.onclick = () => { macs.splice(Number(b.dataset.mdel), 1); renderSerial(); markDirty(); };
  for (const b of $$("#mac-list [data-mtest]")) b.onclick = () => testMacro(macs[Number(b.dataset.mtest)].name);
}
async function testMacro(name) {
  const m = base.macros?.find(x => x.name === name);
  if (!m) return toast(`매크로 ${name} 는 아직 저장되지 않았습니다 — 저장한 뒤 테스트하세요`, 3000);
  const unsaved = JSON.stringify([cfg.macros, cfg.udp_packets]) !== JSON.stringify([base.macros, base.udp_packets]);
  const ch = m.channel ? (cfg.channels[m.channel - 1]?.name ?? `채널 ${m.channel}`) : null;
  const ok = await ask({
    title: `매크로 ${name} 테스트`, ok: "실행", danger: true,
    message: (ch ? `${ch} 에서 실제로 동작합니다 (송출 중이면 화면과 소리가 나갑니다).` : "재생 채널이 없는 매크로입니다 (UDP 만 나갑니다).") +
      (unsaved ? " 매크로에 저장하지 않은 변경이 있습니다: 저장된 설정으로 실행합니다." : ""),
    list: macroLines(m),
  });
  if (!ok) return;
  try { const r = await api("macro/test", { name }); toast(`매크로 ${name} 실행 → ${r.channel || "채널 없음"}`, 2500); }
  catch (e) { toast(`테스트 실패: ${e.message}`, 4000); }
}
$("#mac-add").onclick = () => {
  const macs = (cfg.macros ??= []);
  let n = 1; while (macs.some(m => m.name === `MACRO${n}`)) n++;
  macs.push({ name: `MACRO${n}`, channel: cfg.channels.length ? 1 : null, rows: [{ action: "clip", clip: 1, delay_ms: 0, anchor: "cmd" }] });
  renderSerial(); markDirty();
};

// ---- UDP packets (udp_packets): mirrors backend/udp_out.py payload() for the preview ----
function udpBytes(fmt, data) {
  data = data || "";
  if (fmt === "hex") {
    const h = data.replace(/[\s,:\-]+/g, "");
    if (!h || h.length % 2 || !/^[0-9a-f]+$/i.test(h)) throw new Error("HEX 는 16진수 두 자리씩 (예: 01 02 FF)");
    return h.match(/../g).map(x => parseInt(x, 16));
  }
  if (!data) throw new Error("데이터가 비었습니다");
  const out = [], enc = new TextEncoder();
  const map = { r: 13, n: 10, t: 9, "0": 0, "\\": 92 };
  for (let i = 0; i < data.length; i++) {
    const ch = data[i];
    if (ch !== "\\") { out.push(...enc.encode(ch)); continue; }
    const e = data[i + 1];
    if (e === "x" && /^[0-9a-f]{2}$/i.test(data.slice(i + 2, i + 4))) { out.push(parseInt(data.slice(i + 2, i + 4), 16)); i += 3; }
    else if (e in map) { out.push(map[e]); i += 1; }
    else throw new Error(`알 수 없는 이스케이프 \\${e ?? ""} (\\r \\n \\t \\0 \\\\ \\xNN)`);
  }
  if (out.length > 1400) throw new Error(`${out.length} 바이트: 최대 1400`);
  return out;
}
const ipOk = h => /^(25[0-5]|2[0-4]\d|1?\d?\d)(\.(25[0-5]|2[0-4]\d|1?\d?\d)){3}$/.test(h || "") || (/:/.test(h || "") && /^[0-9a-f:.]+$/i.test(h));
function renderUdp() {
  const pks = (cfg.udp_packets ??= []);
  const refs = name => serialRefs("udp", name).concat((cfg.macros ?? []).flatMap(m => (m.rows || []).some(r => r.action === "udp" && r.packet === name) ? [`매크로 ${m.name}`] : []));
  $("#ser-udp tbody").innerHTML = pks.map((x, i) => {
    let prev, bad = "";
    try { const b = udpBytes(x.format || "hex", x.data); prev = `${b.length} B · ${b.slice(0, 24).map(v => v.toString(16).padStart(2, "0")).join(" ")}${b.length > 24 ? " …" : ""}`; }
    catch (e) { prev = e.message; bad = "bad"; }
    const used = refs(x.name), dupName = pks.filter(y => y.name === x.name).length > 1;
    return `<tr data-i="${i}">
      <td><input type="text" data-u="name" value="${esc(x.name)}" class="${!x.name || dupName ? "bad" : ""}"></td>
      <td><input type="text" data-u="host" value="${esc(x.host || "")}" placeholder="192.168.0.10" class="mono ${ipOk(x.host) ? "" : "bad"}"></td>
      <td><input type="number" data-u="port" min="1" max="65535" value="${x.port ?? ""}" class="${x.port >= 1 && x.port <= 65535 ? "" : "bad"}" style="width:80px"></td>
      <td><select data-u="format">${[["hex", "HEX"], ["ascii", "ASCII"]].map(([v, l]) => opt(v, x.format || "hex", l)).join("")}</select></td>
      <td><input type="text" data-u="data" value="${esc(x.data || "")}" class="mono ${bad}" placeholder="${x.format === "ascii" ? "PGM1 ON\\r\\n" : "01 02 FF"}">
        <div class="udp-prev ${bad}">${esc(prev)}</div></td>
      <td class="dim" title="${esc(used.join("\n"))}">${used.length ? `${used.length}곳` : "-"}</td>
      <td style="white-space:nowrap"><button class="ubtn sm" data-utest="${i}" ${bad || !ipOk(x.host) ? "disabled" : ""}>테스트 전송</button>
        <button class="ibtn" data-udel="${i}" title="${used.length ? "시리얼 명령 / 매크로에서 쓰는 중이라 지울 수 없습니다" : "이 패킷 삭제"}" ${used.length ? "disabled" : ""}>✕</button></td></tr>`;
  }).join("") || '<tr><td colspan="7" class="dim">UDP 패킷이 없습니다</td></tr>';
  for (const el of $$("#ser-udp [data-u]")) el.onchange = () => {
    const x = pks[Number(el.closest("tr").dataset.i)], k = el.dataset.u;
    const v = k === "port" ? Math.round(Number(el.value)) : k === "data" ? el.value : el.value.trim();
    if (k === "name") {   // keep protocol rows pointing at the renamed packet
      if (!v || pks.some(y => y !== x && y.name === v)) { toast("패킷 이름이 비었거나 이미 있습니다"); return renderSerial(); }
      for (const pr of cfg.serial?.protocols ?? []) for (const c of pr.commands || []) if (c.action === "udp" && c.packet === x.name) c.packet = v;
      for (const m of cfg.macros ?? []) for (const r of m.rows || []) if (r.action === "udp" && r.packet === x.name) r.packet = v;
    }
    x[k] = v;
    renderSerial(); markDirty();
  };
  for (const b of $$("#ser-udp [data-udel]")) b.onclick = () => { pks.splice(Number(b.dataset.udel), 1); renderSerial(); markDirty(); };
  for (const b of $$("#ser-udp [data-utest]")) b.onclick = async () => {
    const x = pks[Number(b.dataset.utest)];
    b.disabled = true;
    try { const r = await api("udp/test", x); toast(`UDP ${x.name} → ${x.host}:${x.port} ${r.bytes} bytes 보냄`, 2000); }
    catch (e) { toast(`전송 실패: ${e.message}`, 4000); }
    finally { b.disabled = false; }
  };
}
$("#ser-udp-add").onclick = () => {
  const pks = (cfg.udp_packets ??= []);
  let n = 1; while (pks.some(x => x.name === `UDP${n}`)) n++;
  pks.push({ name: `UDP${n}`, host: "", port: 5000, format: "hex", data: "" });
  renderSerial(); markDirty();
};
const codeOk = (code, len) => /^([0-9a-f]{2})+$/i.test(code || "") && code.length === len * 2;
function renderSerialMonitor() {
  const s = ser();
  $("#ser-mon tbody").innerHTML = [...serStat.recent].reverse().map((r, i) => {
    const port = s.ports.find(p => p.name === r.port), pr = s.protocols.find(x => x.name === port?.protocol);
    const known = pr?.commands?.some(c => c.code === r.code);
    return `<tr><td>${new Date(r.t * 1000).toLocaleTimeString("ko-KR", { hour12: false })}</td><td>${esc(r.port)}</td><td>${esc(r.raw)}</td>
      <td>${esc(r.code || "-")}</td><td>${r.action ? esc(r.action) : '<span class="dim">(없음)</span>'}</td>
      <td>${r.code && pr && !known ? `<button class="ibtn" data-learn="${esc(r.code)}" data-proto="${esc(pr.name)}" title="이 코드를 ${esc(pr.name)} 에 추가">+ 명령</button>` : ""}</td></tr>`;
  }).join("") || '<tr><td colspan="6" class="dim">받은 데이터 없음</td></tr>';
  for (const b of $$("#ser-mon [data-learn]")) b.onclick = () => {
    const pr = s.protocols.find(x => x.name === b.dataset.proto);
    (pr.commands ??= []).push({ code: b.dataset.learn, action: "play" });
    renderSerial(); markDirty(); toast(`${b.dataset.learn} 를 ${pr.name} 에 추가했습니다 — 기능을 고르고 저장하세요`, 2500);
  };
}
$("#ser-port-add").onclick = () => {
  const s = ser();
  let n = 1; while (s.ports.some(p => p.name === `REMOTE${n}`)) n++;
  const used = new Set(s.ports.map(p => p.device));
  const dev = serStat.devices.find(d => !used.has(d.device))?.device || "";
  s.ports.push({ name: `REMOTE${n}`, device: dev, baud: 9600, bytesize: 8, parity: "N", stopbits: 1, timeout_ms: 50,
                 protocol: s.protocols[0]?.name || "", enabled: true });
  renderSerial(); renderChannels(); markDirty();
};
$("#ser-proto-add").onclick = () => {
  const s = ser();
  let n = 1; while (s.protocols.some(p => p.name === `protocol ${n}`)) n++;
  s.protocols.push({ name: `protocol ${n}`, length: 2, order: "", commands: [] });
  renderSerial(); markDirty();
};
async function pollSerial() {
  try {
    const r = await api("serial");
    const changed = JSON.stringify([r.ports, r.devices]) !== JSON.stringify([serStat.ports, serStat.devices]);
    const mon = JSON.stringify(r.recent) !== JSON.stringify(serStat.recent);
    serStat = r;
    const typing = document.activeElement?.closest?.("#ser-card, #mac-card");
    if (cfg && changed && !typing) renderSerial(); else if (cfg && mon) renderSerialMonitor();
  } catch { /* backend restarting */ }
}
setInterval(() => { if (!document.hidden) pollSerial(); }, 1000);
pollSerial();

// ---- dirty / save --------------------------------------------------------------------------
function isDirty() { return JSON.stringify(cfg) !== JSON.stringify(base) || !!$('[data-k="__password"]')?.value; }
function markDirty() {
  renderMediaPathWarn();
  const d = isDirty();
  $("#save-msg").textContent = d ? "저장하지 않은 변경이 있습니다" : "변경 없음";
  $("#save-msg").classList.toggle("dirty", d);
}

async function save(restart) {
  const pw = $('[data-k="__password"]').value;
  try {
    await api("settings", { config: cfg, password: pw ? pw : null });
  } catch (e) {
    return void $("#save-msg").replaceChildren(Object.assign(document.createElement("span"), { className: "bad", textContent: e.message }));
  }
  toast("저장했습니다", 1500);
  if (!restart) {
    $("#save-msg").textContent = "저장됨 — 백엔드를 재시작하면 적용됩니다";
    return load();
  }
  return restartBackend(getK(cfg, "http.port"));
}

// The backend restarts itself with what sendust_player.json holds; CasparCG keeps playing.
// It may come back on another port (http.port), so wait for it there and reload this page from it.
let leaving = false;   // restarting: reload without the "unsaved changes" prompt
async function restartBackend(port) {
  leaving = true;
  await api("backend/restart", {}).catch(() => {});
  $("#save-msg").textContent = "백엔드 재시작 중…";
  const url = `${location.protocol}//${location.hostname}:${port}`;
  const t0 = Date.now();
  await new Promise(r => setTimeout(r, 2500));
  while (Date.now() - t0 < 30000) {
    try {
      const r = await fetch(`${url}/api/v1/info`, { cache: "no-store" });
      if (r.ok) { location.href = `${url}/settings.html`; return; }
    } catch { /* still down */ }
    await new Promise(r => setTimeout(r, 1000));
  }
  $("#save-msg").textContent = `백엔드가 ${url} 에서 응답하지 않습니다 (logs/backend.log 확인)`;
}

// ---- media path: sendust_player.json vs casparcg.config vs the running backend -------------
let runningMedia = "";
const normPath = p => (p || "").trim().replace(/\/+$/, "");
function renderMediaPathWarn() {
  const box = $("#mp-warn");
  if (!box || !cfg) return;
  const set = normPath(cfg.casparcg?.media_path), cc = normPath(detect?.media_path), run = normPath(runningMedia);
  if (cc && cc.startsWith("/") && cc !== set) {
    box.innerHTML = `<div class="warn-box">casparcg.config 의 media-path 는 <code>${esc(cc)}</code>, 여기 media 경로는
      <code>${esc(set)}</code> 입니다. 둘이 같아야 CasparCG 가 클립을 찾습니다.
      <button class="ubtn" id="mp-sync">casparcg.config 값으로 맞추기</button></div>`;
    $("#mp-sync").onclick = () => {
      setK(cfg, "casparcg.media_path", cc);
      writeInput($('[data-k="casparcg.media_path"]'), cc);
      markDirty();
      toast("media 경로를 바꿨습니다 — 저장 + 백엔드 재시작으로 적용", 3000);
    };
  } else if (run && set && run !== set && normPath(base?.casparcg?.media_path) === set) {
    box.innerHTML = `<div class="warn-box">저장된 media 경로는 <code>${esc(set)}</code> 인데, 실행 중인 백엔드는 아직
      <code>${esc(run)}</code> 을 씁니다 — <b>백엔드 재시작</b>으로 적용하세요.</div>`;
  } else box.innerHTML = "";
}

// ---- CasparCG service ------------------------------------------------------------------------
let svcInstallCmd = "";
// 3d 04:12:09 / 04:12:09
function fmtAge(sec) {
  sec = Math.floor(sec);
  const d = Math.floor(sec / 86400), h = Math.floor(sec % 86400 / 3600), m = Math.floor(sec % 3600 / 60), x = sec % 60;
  const hms = [h, m, x].map(v => String(v).padStart(2, "0")).join(":");
  return d ? `${d}일 ${hms}` : hms;
}
// RSS of casparcg itself, and with its CEF helper processes (= launcher "Caspar RAM"), % of system RAM
function memInfo(s) {
  const pct = v => s.mem_total ? ` (${(v / s.mem_total * 100).toFixed(1)}%)` : "";
  return `<b>${fmtBytes(s.proc_rss)}</b>${pct(s.proc_rss)}` +
    (s.proc_children ? ` <span class="dim">· 하위 프로세스 ${s.proc_children}개 포함 ${fmtBytes(s.proc_tree_rss)}${pct(s.proc_tree_rss)}</span>` : "");
}
function renderService(s) {
  $("#svc-unit").textContent = s.unit;
  const act = s.active === "active", ext = s.external;
  const state = !s.installed ? `<span class="warn">설치되지 않음</span>`
    : `<span class="${act ? "ok" : "bad"}">● ${esc(s.active)}</span> (${esc(s.sub || "")})`;
  $("#svc").innerHTML = `
    <span class="k">서비스 상태</span><span>${state}</span>
    <span class="k">자동 시작 (enable)</span><span>${s.installed ? (s.enabled === "enabled" ? '<span class="ok">켜짐</span>' : `<span class="dim">${esc(s.enabled || "-")}</span>`) : "-"}</span>
    <span class="k">CasparCG 프로세스</span><span>${s.caspar_pid ? `pid ${s.caspar_pid}${ext ? ' <span class="warn">(서비스 밖에서 실행 중)</span>' : ""}` : '<span class="dim">없음</span>'}</span>
    <span class="k">프로세스 실행 시간</span><span class="mono">${s.proc_age_s != null ? fmtAge(s.proc_age_s) : "-"}</span>
    <span class="k">프로세스 메모리</span><span>${s.proc_rss != null ? memInfo(s) : "-"}</span>
    <span class="k">시작 시각</span><span class="mono">${esc(s.since || "-")}</span>
    <span class="k">유닛 파일</span><span class="mono">${esc(s.path || "-")}</span>`;
  let hint = "";
  if (!s.installed || !s.sudo_ok) {
    hint = `<div class="warn-box">${s.installed ? "백엔드가 서비스를 제어할 sudo 규칙이 없습니다." : "CasparCG 서비스가 아직 등록되지 않았습니다."}
      서버에서 한 번 실행하세요 (sudo 비밀번호 필요):<code class="cmd">${esc(svcInstallCmd)}</code></div>`;
  }
  if (ext) hint += `<div class="warn-box">CasparCG 가 서비스가 아닌 방법(run_caspar.sh 등)으로 실행 중입니다. 서비스로 바꾸려면 [정지] 후 [시작] 하세요.</div>`;
  $("#svc-hint").innerHTML = hint;
  const can = s.installed && s.sudo_ok;
  for (const b of $$("[data-svc]")) {
    const a = b.dataset.svc;
    b.disabled = a === "stop" ? !(act || ext) || (!can && !ext)
      : a === "start" ? !can || act || ext
      : a === "restart" ? !can || ext
      : a === "enable" ? !can || s.enabled === "enabled"
      : !can || s.enabled !== "enabled";
  }
}
async function pollService() {
  try { renderService(await api("caspar/service")); } catch { /* backend restarting */ }
}
for (const b of $$("[data-svc]")) b.onclick = async () => {
  const a = b.dataset.svc;
  if (["stop", "restart"].includes(a) && !await ask({ title: `CasparCG ${a === "stop" ? "정지" : "재시작"}`,
      message: "모든 채널의 송출이 멈춥니다. 계속할까요?", ok: a === "stop" ? "정지" : "재시작", danger: true })) return;
  $$("[data-svc]").forEach(x => { x.disabled = true; });
  $("#svc-busy").textContent = `${a} 실행 중…`;
  try { renderService(await api(`caspar/service/${a}`, {}, { timeout: 90000 })); toast(`CasparCG ${a} 완료`, 1500); }
  catch (e) { toast(e.message, 6000); pollService(); }
  finally { $("#svc-busy").textContent = ""; }
};

// ---- CasparCG log ----------------------------------------------------------------------------
const lstore = {
  get(k, d) { try { return localStorage.getItem(k) ?? d; } catch { return d; } },
  set(k, v) { try { localStorage.setItem(k, v); } catch { /* private mode */ } },
};
let logText = "", logBusy = false;
const logCard = $("#log-card");
for (const [id, key] of [["#log-lines", "sp.logLines"], ["#log-level", "sp.logLevel"]]) {
  $(id).value = lstore.get(key, $(id).value);
  $(id).onchange = () => { lstore.set(key, $(id).value); loadLog(true); };
}
$("#log-hide").checked = lstore.get("sp.logHide", "1") === "1";
$("#log-hide").onchange = () => { lstore.set("sp.logHide", $("#log-hide").checked ? "1" : "0"); loadLog(true); };
$("#log-follow").checked = lstore.get("sp.logFollow", "0") === "1";
$("#log-follow").onchange = () => { lstore.set("sp.logFollow", $("#log-follow").checked ? "1" : "0"); if ($("#log-follow").checked) loadLog(true); };
$("#log-file").onchange = () => loadLog(true);
$("#log-refresh").onclick = () => loadLog(true);
$("#log-copy").onclick = async () => {
  if (!logText) return toast("복사할 로그가 없습니다");
  toast(await copyText(logText) ? `로그 ${logText.split("\n").length}줄 복사됨` : "복사 실패 (브라우저가 클립보드를 막음)", 1500);
};
logCard.open = lstore.get("sp.logOpen", "0") === "1";
logCard.ontoggle = () => { lstore.set("sp.logOpen", logCard.open ? "1" : "0"); if (logCard.open) loadLog(true); };

const lvClass = l => /\] \[(error|fatal)\]/.test(l) ? "e" : /\] \[warning\]/.test(l) ? "w" : /\] \[(debug|trace)\]/.test(l) ? "d" : "";
async function loadLog(toBottom) {
  if (!logCard.open || logBusy) return;
  logBusy = true;
  const view = $("#log-view");
  const atBottom = view.scrollTop + view.clientHeight >= view.scrollHeight - 30;
  try {
    const q = new URLSearchParams({ lines: $("#log-lines").value, level: $("#log-level").value, hide_amcp: $("#log-hide").checked });
    if ($("#log-file").value) q.set("file", $("#log-file").value);
    const r = await api(`caspar/log?${q}`);
    $("#log-path").textContent = r.dir;
    const sel = $("#log-file"), names = r.files.map(f => f.name).join("|");
    if (sel.dataset.names !== names) {   // keep the choice while the list is the same
      sel.dataset.names = names;
      sel.innerHTML = r.files.map(f => `<option value="${esc(f.name)}">${esc(f.name)} (${fmtBytes(f.size)})</option>`).join("");
    }
    if (r.file) sel.value = r.file;
    if (r.error) { $("#log-info").textContent = `읽을 수 없음: ${r.error}`; view.textContent = ""; logText = ""; return; }
    const when = r.mtime ? new Date(r.mtime * 1000).toLocaleString("ko-KR", { hour12: false }) : "-";
    $("#log-info").textContent = r.file ? `${r.file} · ${fmtBytes(r.size)} · 마지막 기록 ${when} · ${r.lines.length}줄${r.more ? " (앞부분 생략)" : ""}` : "로그 파일 없음";
    const text = r.lines.join("\n");
    if (text !== logText) {
      logText = text;
      view.innerHTML = r.lines.map(l => { const c = lvClass(l); return c ? `<span class="${c}">${esc(l)}</span>` : esc(l); }).join("\n");
    }
    if (toBottom || atBottom) view.scrollTop = view.scrollHeight;   // follow the end unless scrolled up
  } catch (e) {
    $("#log-info").textContent = `로그 읽기 실패: ${e.message}`;
  } finally { logBusy = false; }
}
setInterval(() => { if ($("#log-follow").checked) loadLog(false); }, 2000);
if (logCard.open) loadLog(true);

// ---- casparcg.config output channels ----------------------------------------------------------
let cco = null, ccoBase = null, ccoModel = null;
const ccoDirty = () => JSON.stringify(cco) !== JSON.stringify(ccoBase);
// "DeckLink 2 · DeckLink Duo (2)": CasparCG device number + the DeckLink API display name
function dlLabel(d) {
  const dev = (ccoModel?.decklink_devices || []).find(x => x.n === d);
  return `DeckLink ${d}${dev ? ` · ${dev.name}${dev.output ? "" : " (출력 없음)"}` : ""}`;
}
function ccoRender() {
  const m = ccoModel;
  $("#cco-path").textContent = `${m.path}${m.decklinks ? ` · DeckLink 장치 ${m.decklinks}개 감지` : ""}`;
  let hint = "";
  if (m.error) hint += `<div class="bad-box">casparcg.config 읽기 실패: ${esc(m.error)}</div>`;
  if (!m.writable) hint += `<div class="warn-box">백엔드가 이 파일을 고칠 권한이 없습니다 (root 소유). 서버에서 한 번 실행하세요:
    <code class="cmd">${esc(m.chown_cmd)}</code>또는 CasparCG 서비스 설치 스크립트를 다시 실행하면 함께 처리됩니다.</div>`;
  if (m.running_other) hint += `<div class="warn-box">실행 중인 CasparCG 는 다른 설정 파일을 쓰고 있습니다: <code>${esc(m.running_config)}</code>
    — 여기서 고친 내용은 그 CasparCG 에 적용되지 않습니다 (설정의 casparcg.config 경로 확인).</div>`;
  $("#cco-hint").innerHTML = hint;
  const nDev = Math.max(m.decklinks || 8, ...cco.map(c => c.device || 0));
  const used = cco.map(c => c.device);
  $("#cco-table tbody").innerHTML = cco.map((c, i) => `<tr data-i="${i}">
    <td class="mono">ch${i + 1}</td>
    <td><select data-f="video_mode">${(m.video_modes.includes(c.video_mode) ? m.video_modes : [c.video_mode, ...m.video_modes])
      .map(v => `<option ${v === c.video_mode ? "selected" : ""}>${esc(v)}</option>`).join("")}</select></td>
    <td><select data-f="device"><option value="">없음</option>${Array.from({ length: nDev }, (_, k) => k + 1).map(d =>
      `<option value="${d}" ${d === c.device ? "selected" : ""}>${esc(dlLabel(d))}${d !== c.device && used.includes(d) ? " (다른 채널에서 사용)" : ""}</option>`).join("")}</select></td>
    <td class="dim">${esc((c.other || []).join(", ")) || "-"}</td>
    <td><button class="ibtn" data-del="${i}" title="이 출력 채널 삭제" ${cco.length < 2 ? "disabled" : ""}>✕</button></td></tr>`).join("");
  for (const el of $$("#cco-table [data-f]")) el.onchange = () => {
    const c = cco[Number(el.closest("tr").dataset.i)];
    c[el.dataset.f] = el.dataset.f === "device" ? (el.value === "" ? null : Number(el.value)) : el.value;
    ccoRender();
  };
  for (const b of $$("#cco-table [data-del]")) b.onclick = () => { cco.splice(Number(b.dataset.del), 1); ccoRender(); };
  const dup = used.filter((d, i) => d != null && used.indexOf(d) !== i);
  const d = ccoDirty();
  $("#cco-msg").innerHTML = dup.length ? `<span class="bad">DeckLink ${dup[0]} 를 두 채널에서 씁니다</span>`
    : d ? `<span class="warn">저장하지 않은 변경 (출력 채널 ${ccoBase.length} → ${cco.length})</span>` : "";
  $("#cco-save").disabled = $("#cco-save-restart").disabled = !d || !!dup.length || !m.writable;
}
async function ccoLoad() {
  ccoModel = await api("caspar/channels");
  cco = ccoModel.channels.map(c => ({ ...c }));
  ccoBase = structuredClone(cco);
  ccoRender();
}
$("#cco-add").onclick = () => {
  const last = cco[cco.length - 1] || { video_mode: "1080i5994", device: null, other: [] };
  const used = new Set(cco.map(c => c.device));
  const free = Array.from({ length: ccoModel.decklinks || 8 }, (_, k) => k + 1).find(d => !used.has(d)) ?? null;
  cco.push({ video_mode: last.video_mode, device: free, other: last.other || [] });
  ccoRender();
};
$("#cco-reload").onclick = () => ccoLoad();
async function ccoSave(restart) {
  if (restart && !await ask({ title: "casparcg.config 저장 + CasparCG 재시작", message: "모든 채널의 송출이 멈췄다가 새 구성으로 다시 시작합니다. 계속할까요?",
      ok: "저장 + 재시작", danger: true })) return;
  try {
    const r = await api("caspar/channels", { channels: cco.map(({ video_mode, device }) => ({ video_mode, device })) });
    toast(`casparcg.config 저장 (이전 파일: ${r.backup.split("/").pop()})`, 3000);
    ccoModel = r; cco = r.channels.map(c => ({ ...c })); ccoBase = structuredClone(cco); ccoRender();
    const s = await api("settings");   // channel plan below: new detection, the edited playback channels stay
    detect = s.detect; renderDetect(); renderChannels();
  } catch (e) { return toast(`저장 실패: ${e.message}`, 6000); }
  if (!restart) return void ($("#cco-msg").innerHTML = `<span class="warn">저장됨 — CasparCG 재시작 후 적용</span>`);
  $("#cco-msg").textContent = "CasparCG 재시작 중…";
  try { renderService(await api("caspar/service/restart", {}, { timeout: 90000 })); $("#cco-msg").innerHTML = `<span class="ok">재시작 완료</span>`; }
  catch (e) { $("#cco-msg").innerHTML = `<span class="bad">재시작 실패: ${esc(e.message)}</span>`; pollService(); }
}
$("#cco-save").onclick = () => ccoSave(false);
$("#cco-save-restart").onclick = () => ccoSave(true);
ccoLoad().catch(e => toast(`casparcg.config 읽기 실패: ${e.message}`, 6000));
addEventListener("beforeunload", e => { if (!leaving && cco && ccoDirty()) e.preventDefault(); });

// ---- casparcg.config as text ----------------------------------------------------------------
{
  const card = $("#ccx-card"), ta = $("#ccx-text"), key = card.dataset.store;
  let model = null, loaded = false;
  const dirty = () => !!model && ta.value !== model.text;
  const msg = (h) => { $("#ccx-msg").innerHTML = h; };
  const mark = () => {
    const d = dirty();
    ta.classList.toggle("dirty", d);
    $("#ccx-save").disabled = $("#ccx-save-restart").disabled = !d || !model?.writable;
    if (d) msg(`<span class="warn">저장하지 않은 변경</span>`); else if ($("#ccx-msg").textContent === "저장하지 않은 변경") msg("");
  };
  const pos = () => {
    const before = ta.value.slice(0, ta.selectionStart).split("\n");
    $("#ccx-pos").textContent = `${before.length}행 ${before[before.length - 1].length + 1}열`;
  };
  async function load() {
    model = await api("caspar/config");
    ta.value = model.text; ta.readOnly = !model.writable; loaded = true;
    $("#ccx-path").textContent = `${model.path} · ${fmtBytes(model.size)}`;
    $("#ccx-hint").innerHTML = model.writable ? "" :
      `<div class="warn-box">백엔드가 이 파일에 쓸 권한이 없어 읽기 전용입니다. 서버에서 한 번 실행하세요:<code class="cmd">${esc(model.chown_cmd)}</code></div>`;
    msg(""); mark(); pos();
  }
  async function save(restart) {
    if (!dirty()) return;
    if (restart && !await ask({ title: "저장 + CasparCG 재시작", message: "casparcg.config 를 저장하고 CasparCG 를 재시작합니다. 모든 송출이 멈춥니다.", ok: "재시작", danger: true })) return;
    try {
      model = await api("caspar/config", { text: ta.value, mtime: model.mtime });
      ta.value = model.text;
      msg(model.backup ? `<span class="warn">저장됨 — CasparCG 재시작 후 적용</span>` : "변경 없음");
      const mp = new DOMParser().parseFromString(model.text, "application/xml").querySelector("configuration > paths > media-path");
      if (detect && mp) { detect.media_path = mp.textContent.trim(); renderMediaPathWarn(); }
      mark();
      ccoLoad().catch(() => {});   // the output-channel editor above shows the same file
    } catch (e) {
      const line = /(\d+)행 (\d+)열/.exec(e.message);
      if (line) {   // jump to the XML error
        const lines = ta.value.split("\n"), n = Number(line[1]) - 1;
        const at = lines.slice(0, n).reduce((a, l) => a + l.length + 1, 0) + Number(line[2]) - 1;
        ta.focus(); ta.setSelectionRange(at, at + 1); pos();
        ta.scrollTop = Math.max(0, n * (ta.scrollHeight / lines.length) - ta.clientHeight / 2);
      }
      return msg(`<span class="bad">저장 실패: ${esc(e.message)}</span>`);
    }
    if (!restart) return;
    msg("CasparCG 재시작 중…");
    try { renderService(await api("caspar/service/restart", {}, { timeout: 90000 })); msg(`<span class="ok">재시작 완료</span>`); }
    catch (e) { msg(`<span class="bad">재시작 실패: ${esc(e.message)}</span>`); pollService(); }
  }
  ta.addEventListener("input", mark);
  ta.addEventListener("keyup", pos); ta.addEventListener("click", pos);
  ta.addEventListener("keydown", e => {
    if (e.key === "Tab" && !e.ctrlKey && !e.altKey && !ta.readOnly) {
      e.preventDefault();
      document.execCommand("insertText", false, "    ");   // keeps the browser's undo history
    } else if (e.key === "s" && (e.ctrlKey || e.metaKey)) { e.preventDefault(); save(false); }
  });
  $("#ccx-reload").onclick = async () => {
    if (dirty() && !await ask({ title: "되돌리기", message: "저장하지 않은 변경을 버리고 파일을 다시 읽습니다.", ok: "되돌리기", danger: true })) return;
    load().catch(e => msg(`<span class="bad">${esc(e.message)}</span>`));
  };
  $("#ccx-save").onclick = () => save(false);
  $("#ccx-save-restart").onclick = () => save(true);
  const openNow = () => { if (card.open && !loaded) load().catch(e => msg(`<span class="bad">읽기 실패: ${esc(e.message)}</span>`)); };
  card.open = lstore.get(key, "0") === "1";
  card.ontoggle = () => { lstore.set(key, card.open ? "1" : "0"); openNow(); };
  openNow();
  addEventListener("beforeunload", e => { if (!leaving && dirty()) e.preventDefault(); });
}

// ---- backend log viewer window (moved here from the launcher) ------------------------------
$("#b-log").onclick = () => {
  const w = Math.min(1400, screen.availWidth), h = Math.round(screen.availHeight * 0.6);
  window.open("/log.html", "sendust_log", `popup,width=${w},height=${h},left=${(screen.availLeft ?? 0)},top=${(screen.availTop ?? 0) + screen.availHeight - h}`);
};

// ---- app-window guide ----------------------------------------------------------------------
{
  const card = $("#app-card"), key = card.dataset.store;
  const url = `${location.origin}/launcher.html`;
  card.querySelector("code.u").textContent = url;
  for (const c of card.querySelectorAll("code.o")) c.textContent = location.origin;
  const pol = vendor => `reg add "HKLM\\SOFTWARE\\Policies\\${vendor}\\OverrideSecurityRestrictionsOnInsecureOrigin" /v 1 /t REG_SZ /d "${location.origin}" /f`;
  $("#pol-chrome").textContent = pol("Google\\Chrome");
  $("#pol-edge").textContent = pol("Microsoft\\Edge");
  $("#app-cmd").textContent = `chrome.exe --app=${url}`;
  card.open = lstore.get(key, "0") === "1";
  card.ontoggle = () => lstore.set(key, card.open ? "1" : "0");
  for (const c of card.querySelectorAll("[data-copy]")) {
    c.title = "클릭하면 복사";
    c.onclick = async () => toast(await copyText(c.textContent) ? `복사됨: ${c.textContent}` : "복사 실패", 1500);
  }
}

// ---- load ---------------------------------------------------------------------------------
async function load() {
  const r = await api("settings");
  base = r.config; cfg = structuredClone(r.config); detect = r.detect; passwordSet = r.password_set;
  svcInstallCmd = r.install_cmd;
  document.title = `${r.info.title} [Settings] {${r.info.stamp}}`;
  $("#host").textContent = r.info.host;
  $("#ver").textContent = `backend ${r.info.stamp}${r.info.commit ? ` · ${r.info.commit}` : ""}`;
  runningMedia = r.info.media_path;
  renderForm(); renderDetect(); renderChannels(); renderSerial(); renderService(r.service); markDirty();
  if (!r.running) $("#save-msg").textContent = "파일의 채널 구성이 실행 중인 백엔드와 다릅니다 — 백엔드 재시작 필요";
}

$("#plan-clean").onclick = () => applyPlan(false);
$("#plan-osd").onclick = () => applyPlan(true);
$("#ch-add").onclick = () => {
  const used = new Set(cfg.channels.flatMap(c => [c.clean_out, c.osd_out]));
  const free = (detect?.channels ?? []).map(c => c.n).find(n => !used.has(n));
  cfg.channels.push({ channel_index: cfg.channels.length, name: `PLAY ${cfg.channels.length + 1}`, clean_out: free ?? 1, osd_out: null, tc_mode: "source" });
  renderChannels(); markDirty();
};
$("#b-save").onclick = () => save(false);
$("#b-save-restart").onclick = () => save(true);
$("#b-reload").onclick = () => load();
$("#b-restart").onclick = async () => {
  const d = isDirty();
  if (!await ask({ title: "백엔드 재시작", ok: "재시작", danger: d,
    message: (d ? "저장하지 않은 변경은 버려집니다. " : "") + "저장된 설정으로 백엔드를 다시 시작합니다. CasparCG 송출은 계속됩니다." })) return;
  $("#save-msg").textContent = "백엔드 재시작 중…";
  restartBackend(getK(base, "http.port"));
};
addEventListener("beforeunload", e => { if (!leaving && cfg && isDirty()) e.preventDefault(); });
load().catch(e => toast(`설정 읽기 실패: ${e.message}`, 8000));
setInterval(pollService, 3000);
