// Playlist panel of the playback window.
import { $, $$, api, esc, ask, toast, durTc, framesToTc, tcToFrames, DND_MEDIA, openWin, rawUrl, setDragUrls, copyText, fmtBytes } from "./common.js";

const DND_PL = "application/x-sendust-plitem";
const DND_COL = "application/x-sendust-plcol";

// playlist columns after "#": shown / hidden (Columns select), order (drag a header), width (drag its
// right edge) -- per channel in localStorage
const COLS = {
  name: { label: "Name", cls: "name" },
  kind: { label: "Kind", cls: "kind dim" },
  in: { label: "In", cls: "r tc in" },
  out: { label: "Out", cls: "r tc out" },
  dur: { label: "Duration", cls: "r tc dur" },
  onair: { label: "On-air", cls: "r tc dim onair", title: "예상 송출 시각" },
  size: { label: "File size", cls: "r size dim" },
};
const COL_DEFAULT = { order: ["name", "kind", "in", "out", "dur", "onair", "size"], hidden: ["size"], widths: {} };
const SLOTS = ["1", "2", "3", "4", "5", "6", "7", "8", "9", "A", "B", "C", "D"];

const itemFrames = it => it.type === "clip" ? Math.max(0, it.out - it.in) : 0;
const itemSec = it => it.type === "clip" && it.fps ? itemFrames(it) * it.fps[1] / it.fps[0] : 0;

export function secTc(sec) {
  // duration display for mixed-rate totals: 29.97 DF
  return durTc(Math.round(sec * 30000 / 1001), { fps: [30000, 1001], drop: true });
}

export class PlaylistUI {
  constructor(ch, { getPlayer, onCue, onSet }) {
    this.ch = ch;
    this.onSet = onSet;
    this.getPlayer = getPlayer;
    this.onCue = onCue;
    this.pl = null;
    this.sel = new Set();
    this.anchor = null;
    this.list = $("#pl");
    this.tbody = $("#pl tbody");
    this._colKey = `sp.plCols2.ch${this.ch}`;
    this.cols = this._loadCols();
    this._bind();
    this._bindCols();
    this.renderHead();
  }

  // ---- columns ------------------------------------------------------------------
  _loadCols() {
    let c = null;
    try { c = JSON.parse(localStorage.getItem(this._colKey)); } catch { /* none */ }
    const order = (c?.order || []).filter(k => COLS[k]);
    for (const k of COL_DEFAULT.order) if (!order.includes(k)) order.push(k);   // columns added later
    return { order, hidden: (c?.hidden ?? COL_DEFAULT.hidden).filter(k => COLS[k]), widths: c?.widths || {} };
  }
  _saveCols() { try { localStorage.setItem(this._colKey, JSON.stringify(this.cols)); } catch { /* private mode */ } }
  visCols() { return this.cols.order.filter(k => !this.cols.hidden.includes(k)); }

  renderHead() {
    const vis = this.visCols(), last = vis[vis.length - 1], w = this.cols.widths;
    const fixed = vis.some(k => k !== last && w[k]);
    const table = $("table", this.list);
    table.classList.add("rzt");
    table.classList.toggle("fixed", fixed);
    $("thead", this.list).innerHTML = `<tr><th class="c-n">#</th>${vis.map(k => {
      const c = COLS[k], r = c.cls.includes("r ") || c.cls === "r" ? "r" : "";
      const st = fixed && k !== last && w[k] ? ` style="width:${w[k]}px"` : "";
      return `<th class="${r}" data-col="${k}" draggable="true"${st} title="${esc(c.title || "")}${c.title ? "\n" : ""}끌어서 순서 바꾸기 · 오른쪽 끝을 끌어서 폭 조절 (더블클릭: 자동)">${c.label}${k !== last ? '<span class="rz"></span>' : ""}</th>`;
    }).join("")}</tr>`;
    $$("#pl-colmenu input").forEach(i => { i.checked = vis.includes(i.value); });
    this.render();
  }

  _bindCols() {
    // Columns select: a check list of the columns
    const btn = $("#pl-cols"), menu = $("#pl-colmenu");
    menu.innerHTML = COL_DEFAULT.order.map(k => `<label><input type="checkbox" value="${k}"> ${COLS[k].label}</label>`).join("") +
      '<button class="ibtn" data-reset>기본값</button>';
    btn.onclick = e => { e.stopPropagation(); menu.classList.toggle("hidden"); };
    document.addEventListener("pointerdown", e => { if (!menu.contains(e.target) && e.target !== btn) menu.classList.add("hidden"); });
    menu.addEventListener("change", e => {
      const k = e.target.value, h = new Set(this.cols.hidden);
      if (e.target.checked) h.delete(k); else h.add(k);
      if (h.size >= this.cols.order.length) { e.target.checked = true; return toast("열을 하나 이상 표시해야 합니다"); }
      this.cols.hidden = [...h];
      this._saveCols(); this.renderHead();
    });
    $("[data-reset]", menu).onclick = () => {
      this.cols = structuredClone(COL_DEFAULT);
      this._saveCols(); this.renderHead();
    };
    const head = $("thead", this.list);
    // width: drag the right edge of a header (never the last column, it takes the rest)
    head.addEventListener("pointerdown", e => {
      const h = e.target.closest(".rz"); if (!h) return;
      e.preventDefault(); e.stopPropagation();
      const th = h.closest("th"), k = th.dataset.col, vis = this.visCols();
      th.draggable = false;
      const w = this.cols.widths;
      // first resize: freeze every column at its current width, so nothing jumps
      $$("th[data-col]", head).forEach(t => { if (!w[t.dataset.col]) w[t.dataset.col] = Math.ceil(t.getBoundingClientRect().width); });
      delete w[vis[vis.length - 1]];
      const x0 = e.clientX, w0 = w[k];
      h.setPointerCapture(e.pointerId);
      h.classList.add("drag");
      const move = ev => { w[k] = Math.max(36, Math.round(w0 + ev.clientX - x0)); th.style.width = `${w[k]}px`; $("table", this.list).classList.add("fixed"); };
      const up = () => {
        h.removeEventListener("pointermove", move); h.removeEventListener("pointerup", up);
        this._saveCols(); this.renderHead();
      };
      h.addEventListener("pointermove", move);
      h.addEventListener("pointerup", up);
    });
    head.addEventListener("dblclick", e => {
      if (!e.target.closest(".rz")) return;
      this.cols.widths = {}; this._saveCols(); this.renderHead();
    });
    // order: drag a header onto another one
    const mark = (th, after) => {
      $$("th.coldrop-l, th.coldrop-r", head).forEach(t => t.classList.remove("coldrop-l", "coldrop-r"));
      if (th) th.classList.add(after ? "coldrop-r" : "coldrop-l");
    };
    const side = (e, th) => { const r = th.getBoundingClientRect(); return e.clientX > r.left + r.width / 2; };
    head.addEventListener("dragstart", e => {
      const th = e.target.closest("th[data-col]"); if (!th) return;
      e.dataTransfer.setData(DND_COL, th.dataset.col);
      e.dataTransfer.effectAllowed = "move";
      e.stopPropagation();
    });
    head.addEventListener("dragover", e => {
      const th = e.target.closest("th[data-col]");
      if (!th || !e.dataTransfer.types.includes(DND_COL)) return;
      e.preventDefault(); e.stopPropagation();
      mark(th, side(e, th));
    });
    head.addEventListener("dragleave", e => { if (!head.contains(e.relatedTarget)) mark(null); });
    head.addEventListener("dragend", () => mark(null));
    head.addEventListener("drop", e => {
      const th = e.target.closest("th[data-col]"), k = e.dataTransfer.getData(DND_COL);
      mark(null);
      if (!th || !k) return;
      e.preventDefault(); e.stopPropagation();
      const o = this.cols.order.filter(x => x !== k);
      let at = o.indexOf(th.dataset.col);
      if (at < 0) return;
      if (side(e, th)) at++;
      o.splice(at, 0, k);
      this.cols.order = o;
      this._saveCols(); this.renderHead();
    });
  }

  op(op, body = {}) {
    return api(`ch/${this.ch}/playlist/${op}`, body).then(r => { if (r.playlist) this.set(r.playlist); return r; })
      .catch(e => { toast(`playlist ${op}: ${e.message}`); throw e; });
  }

  set(pl) {
    this.pl = pl;
    const ids = new Set(pl.items.map(i => i.id));
    for (const id of [...this.sel]) if (!ids.has(id)) this.sel.delete(id);
    $("#pl-enable").checked = pl.enabled;
    this.onSet?.(pl);
    const slotSel = $("#pl-slot");
    slotSel.innerHTML = SLOTS.map(s => `<option value="${s}">LIST ${s}</option>`).join("");
    slotSel.value = pl.slot;
    const nameEl = $("#pl-name");
    if (nameEl) nameEl.textContent = pl.name || "";
    this.render();
  }

  // id of the item that plays after the current one (for the NEXT marker)
  render() {
    const pl = this.pl;
    if (!pl) return;
    const p = this.getPlayer();
    const cur = pl.current_id;
    const pre = p?.preloaded;
    const vis = this.visCols();
    let n = 0;
    const rows = pl.items.map((it, i) => {
      const cls = [it.type === "pause" ? "pause" : "", it.id === cur ? "cur" : "", it.id === pre ? "next" : "",
        this.sel.has(it.id) ? "sel" : "", it.missing ? "missing" : ""].join(" ");
      if (it.type === "pause") {
        return `<tr class="${cls}" data-id="${it.id}" data-i="${i}" draggable="true"><td colspan="${vis.length + 1}">PAUSE</td></tr>`;
      }
      n++;
      const img = it.kind === "image";   // IN / OUT: clip start = 00:00:00:00, not the MXF timecode
      const base = it.file.split("/").pop();
      const trim = !img && (it.in > 0 || (it.frames && it.out < it.frames));
      const cell = {
        name: () => `<td class="name" title="${esc(it.file)}${it.name !== base ? `\n(이름 변경됨: ${esc(base)})` : ""}">${esc(it.name)}${it.name !== base ? ' <i class="renamed">✎</i>' : ""}</td>`,
        kind: () => `<td class="kind dim">${esc(it.kind)}${it.audio_ch ? ` · ${it.audio_ch}ch` : ""}</td>`,
        // TC text: plain (--fg) while the clip plays whole, --trim (yellow on dark themes) on IN, OUT and
        // DURATION once the operator moved IN after the clip's first frame or OUT before its end
        in: () => `<td class="r tc in${trim ? " trim" : ""}">${img ? "" : framesToTc(it.in, it.fps, it.drop)}</td>`,
        out: () => `<td class="r tc out${trim ? " trim" : ""}">${img ? "" : framesToTc(it.out, it.fps, it.drop)}</td>`,
        dur: () => `<td class="r tc dur${trim ? " trim" : ""}" data-dur="${it.id}">${durTc(itemFrames(it), it)}</td>`,
        onair: () => `<td class="r tc dim onair" data-eta="${it.id}"></td>`,
        size: () => `<td class="r size dim">${it.size != null ? fmtBytes(it.size) : ""}</td>`,
      };
      return `<tr class="${cls}" data-id="${it.id}" data-i="${i}" draggable="true">
        <td class="c-n">${n}</td>${vis.map(k => cell[k]()).join("")}</tr>`;
    });
    this.tbody.innerHTML = rows.join("");
    $(".pl-empty", this.list).classList.toggle("hidden", pl.items.length > 0);
    // the on-air line changed (AUTO next, CUE, load): bring it into view if it is scrolled away.
    // Only on a change, so the operator can still scroll the list freely in between.
    if (cur && cur !== this._shownCur) this._revealCur();
    this._shownCur = cur;
    const clips = pl.items.filter(i => i.type === "clip");
    const total = clips.reduce((a, it) => a + itemSec(it), 0);
    $("#pl-total").textContent = `${clips.length} clips · ${secTc(total)}`;
    const one = this.previewItem();
    const pb = $("#pl-preview");
    pb.disabled = !one;
    pb.title = one ? `VGA 프리뷰: ${one.name}` : "VGA 프리뷰: MXF 클립 하나를 선택하세요";
    this.renderLive();
  }

  _revealCur() {
    const row = $("tr.cur", this.tbody);
    if (!row) return;
    const lr = this.list.getBoundingClientRect(), rr = row.getBoundingClientRect();
    const head = this.list.querySelector("thead")?.getBoundingClientRect().height ?? 0;   // sticky header covers the top
    if (rr.top < lr.top + head || rr.bottom > lr.bottom) {
      // centre it, so the next lines are visible too
      this.list.scrollTop += rr.top - lr.top - head - (this.list.clientHeight - head - rr.height) / 2;
    }
  }

  // On-air estimate (wall clock) for the current item and the ones chained after it, and
  // this.live = {nth, count, afterSec} for the playback window's playlist REM (null when
  // Playlist play is off or the loaded clip is not the playlist's current item). Called on every tick.
  renderLive() {
    const pl = this.pl, p = this.getPlayer();
    if (!pl) return;
    const clips = pl.items.filter(i => i.type === "clip");
    const curIdx = pl.items.findIndex(i => i.id === pl.current_id);
    $$("[data-eta]", this.tbody).forEach(td => td.textContent = "");
    this.live = null;
    const live = curIdx >= 0 && p?.loaded && p.loaded.item_id === pl.current_id;
    $$("td.prog", this.tbody).forEach(td => { if (!live || td.dataset.dur !== pl.current_id) td.classList.remove("prog"); });
    if (!live) return;
    const cur = pl.items[curIdx];
    const fps = cur.fps[0] / cur.fps[1];
    const pos = p.pos ?? cur.in;
    // playing line: the duration cell is a progress bar (played part filled, the rest empty)
    const durTd = $(`[data-dur="${cur.id}"]`, this.tbody);
    if (durTd) {
      const len = Math.max(1, cur.out - cur.in);
      const f = Math.max(0, Math.min(1, (pos - cur.in) / len));
      durTd.classList.add("prog");
      durTd.style.setProperty("--p", `${(f * 100).toFixed(2)}%`);
      durTd.title = `${(f * 100).toFixed(1)}% 재생 · 남은 ${durTc(Math.max(0, cur.out - pos), cur)}`;
    }
    let remain = Math.max(0, (cur.out - pos) / fps);
    let t = Date.now() + remain * 1000;
    const fmt = ms => new Date(ms).toLocaleTimeString("ko-KR", { hour12: false });
    const curTd = $(`[data-eta="${cur.id}"]`, this.tbody);
    if (curTd) curTd.textContent = p.status === "playing" ? `→ ${fmt(t)}` : "";
    if (pl.enabled && p.loop_mode !== "single") {
      const n = pl.items.length;
      for (let k = 1; k < n; k++) {
        let j = curIdx + k;
        if (j >= n) { if (p.loop_mode !== "playlist") break; j %= n; }
        const it = pl.items[j];
        if (it.type === "pause") break;
        if (it.missing) continue;
        const td = $(`[data-eta="${it.id}"]`, this.tbody);
        if (td && p.status === "playing") td.textContent = fmt(t);
        remain += itemSec(it);
        t += itemSec(it) * 1000;
      }
    }
    if (pl.enabled) {   // everything after the current clip to the end of the list (PAUSE lines skipped)
      const afterSec = pl.items.slice(curIdx + 1).filter(it => it.type === "clip" && !it.missing)
        .reduce((a, it) => a + itemSec(it), 0);
      this.live = { nth: clips.findIndex(i => i.id === cur.id) + 1, count: clips.length, afterSec };
    }
  }

  exportCsv() {
    const rows = [["#", "type", "file", "in_tc", "out_tc", "duration_tc", "in_frame", "out_frame"]];
    let n = 0;
    for (const it of this.pl.items) {
      if (it.type === "pause") { rows.push(["", "PAUSE", "", "", "", "", "", ""]); continue; }
      const ts = tcToFrames(it.tc_start || "00:00:00:00", it.fps) ?? 0;
      rows.push([++n, it.kind, it.file, framesToTc(ts + it.in, it.fps, it.drop), framesToTc(ts + it.out, it.fps, it.drop),
        durTc(itemFrames(it), it), it.in, it.out]);
    }
    const csv = "\ufeff" + rows.map(r => r.map(v => `"${String(v).replace(/"/g, '""')}"`).join(",")).join("\r\n");
    const a = document.createElement("a");
    a.href = URL.createObjectURL(new Blob([csv], { type: "text/csv" }));
    a.download = `${(this.pl.name || "playlist").replace(/[\\/:*?"<>|]/g, "_")}.csv`;
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 2000);
  }

  previewItem() {
    const ids = this.selectedIds();
    const it = ids.length === 1 ? this.pl.items.find(i => i.id === ids[0]) : null;
    return it && it.type === "clip" && !it.missing && /\.mxf$/i.test(it.file) ? it : null;
  }

  openPreview() {
    const it = this.previewItem();
    if (it) openWin(`/preview.html?ch=${this.ch}&id=${it.id}`, `sendust_preview_${this.ch}`, 1280, 900);
  }

  selectedIds() { return this.pl ? this.pl.items.filter(i => this.sel.has(i.id)).map(i => i.id) : []; }

  _click(id, e) {
    const items = this.pl.items;
    if (e.shiftKey && this.anchor) {
      const a = items.findIndex(i => i.id === this.anchor), b = items.findIndex(i => i.id === id);
      if (!e.ctrlKey) this.sel.clear();
      for (let k = Math.min(a, b); k <= Math.max(a, b); k++) this.sel.add(items[k].id);
    } else if (e.ctrlKey || e.metaKey) {
      this.sel.has(id) ? this.sel.delete(id) : this.sel.add(id);
      this.anchor = id;
    } else {
      this.sel = new Set([id]);
      this.anchor = id;
    }
    this.render();
  }

  // double click: CUE at once, except while the channel is playing (an accidental double click must not
  // replace the clip on air; use the CUE button then)
  dblCue(id) {
    if (this.getPlayer()?.status === "playing") return toast("재생 중에는 더블클릭 CUE 를 하지 않습니다 — CUE 버튼을 쓰세요", 2500);
    this.sel = new Set([id]);
    this.cueSelected(false);
  }

  async cueSelected(play = false) {
    const ids = this.selectedIds();
    const it = this.pl.items.find(i => i.id === ids[0]);
    if (!it || it.type !== "clip") return;
    try {
      await api(`ch/${this.ch}/cue`, { id: it.id, on: play });
      this.onCue?.();
    } catch (e) { toast(`cue: ${e.message}`); }
  }

  _moveSel(delta) {
    const ids = this.selectedIds();
    if (!ids.length) return;
    const items = this.pl.items;
    const idx = ids.map(id => items.findIndex(i => i.id === id));
    const to = delta < 0 ? Math.max(0, Math.min(...idx) - 1) : Math.min(items.length, Math.max(...idx) + 2);
    this.op("move", { ids, at: to });
  }

  _dropIndex(e) {
    const tr = e.target.closest("tbody tr");
    if (!tr) return this.pl.items.length;
    const r = tr.getBoundingClientRect();
    const i = Number(tr.dataset.i);
    return e.clientY > r.top + r.height / 2 ? i + 1 : i;
  }

  _markDrop(at) {
    $$("tr.dropbefore", this.tbody).forEach(t => t.classList.remove("dropbefore"));
    this.list.classList.toggle("dropend", at >= (this.pl?.items.length ?? 0) && at !== null);
    if (at !== null) this.tbody.querySelector(`tr[data-i="${at}"]`)?.classList.add("dropbefore");
  }

  _bind() {
    const tb = this.tbody, list = this.list;
    let last = { id: null, t: 0 };
    tb.addEventListener("click", e => {
      const tr = e.target.closest("tr"); if (!tr) return;
      const id = tr.dataset.id, now = performance.now();
      const dbl = !e.shiftKey && !e.ctrlKey && last.id === id && now - last.t < 450;
      last = dbl ? { id: null, t: 0 } : { id, t: now };
      this._click(id, e);
      list.focus();
      if (dbl) this.dblCue(id);
    });
    tb.addEventListener("dragstart", e => {
      const tr = e.target.closest("tr"); if (!tr) return;
      if (!this.sel.has(tr.dataset.id)) { this.sel = new Set([tr.dataset.id]); this.render(); }
      e.dataTransfer.setData(DND_PL, JSON.stringify({ ch: this.ch, ids: this.selectedIds() }));
      // dropped on mpv / VLC: stream the clips over HTTP Range
      setDragUrls(e.dataTransfer, this.selectedIds().map(id => this.pl.items.find(i => i.id === id))
        .filter(it => it?.type === "clip").map(it => rawUrl("media", it.file)));
      e.dataTransfer.effectAllowed = "copyMove";
    });
    list.addEventListener("dragover", e => {
      const t = e.dataTransfer.types;
      if (!t.includes(DND_PL) && !t.includes(DND_MEDIA)) return;
      e.preventDefault();
      e.dataTransfer.dropEffect = t.includes(DND_PL) ? "move" : "copy";
      list.classList.add("dragover");
      this._markDrop(this._dropIndex(e));
    });
    list.addEventListener("dragleave", e => { if (!list.contains(e.relatedTarget)) { list.classList.remove("dragover"); this._markDrop(null); } });
    list.addEventListener("drop", async e => {
      list.classList.remove("dragover");
      const at = this._dropIndex(e);
      this._markDrop(null);
      const pli = e.dataTransfer.getData(DND_PL), media = e.dataTransfer.getData(DND_MEDIA);
      e.preventDefault();
      if (pli) {
        const d = JSON.parse(pli);
        if (d.ch === this.ch) this.op("move", { ids: d.ids, at });
        return;
      }
      if (media) {
        const d = JSON.parse(media);
        if (d.root !== "media") return toast("HOST 판넬의 파일은 먼저 CasparCG MEDIA 로 복사하세요");
        const files = d.paths.filter(p => /\.[a-z0-9]+$/i.test(p));
        if (!files.length) return toast("폴더는 추가할 수 없습니다");
        const r = await this.op("add", { files, at }).catch(() => null);
        if (r) toast(`${files.length} clip(s) added`, 1500);
      }
    });
    list.addEventListener("keydown", e => {
      const items = this.pl?.items ?? [];
      const k = e.key;
      let h = true;
      const curI = items.findIndex(i => i.id === this.anchor);
      const go = d => {
        const i = Math.max(0, Math.min(items.length - 1, (curI < 0 ? -1 : curI) + d));
        if (!items[i]) return;
        this._click(items[i].id, { shiftKey: e.shiftKey, ctrlKey: false });
        if (!e.shiftKey) this.anchor = items[i].id;
        tb.querySelector(`tr[data-i="${i}"]`)?.scrollIntoView({ block: "nearest" });
      };
      if (k === "ArrowDown" && e.ctrlKey) this._moveSel(1);
      else if (k === "ArrowUp" && e.ctrlKey) this._moveSel(-1);
      else if (k === "ArrowDown") go(1);
      else if (k === "ArrowUp") go(-1);
      else if (k === "Enter") this.cueSelected(false);
      else if (k === "Delete") $("#pl-del").click();
      else if (k === "p" && !e.ctrlKey) $("#pl-pause").click();
      else if (k === "v" && !e.ctrlKey) this.openPreview();
      else if (k === "a" && e.ctrlKey) { this.sel = new Set(items.map(i => i.id)); this.render(); }
      else h = false;
      if (h) { e.preventDefault(); e.stopPropagation(); }
    });

    $("#pl-enable").onchange = e => this.op("enable", { on: e.target.checked });
    $("#pl-slot").onchange = e => this.op("slot", { slot: e.target.value });
    $("#pl-save").onclick = async () => {
      const s = this.pl.slot, shared = /[A-D]/.test(s);
      if (this.pl.slots?.[s] && !await ask({ title: `저장: ${shared ? "Shared" : "List"} ${s}`, message: "기존 내용을 덮어씁니다." + (shared ? " (다른 호스트와 공유되는 리스트)" : ""), ok: "저장" })) return;
      this.op("save", { slot: s }).then(() => toast(`saved to ${s}`, 1500)).catch(() => {});
    };
    $("#pl-load").onclick = async () => {
      const s = this.pl.slot;
      if (!this.pl.slots?.[s]) return toast(`slot ${s} is empty`);
      if (this.pl.items.length && !await ask({ title: `불러오기: ${s}`, message: "현재 플레이리스트를 교체합니다.", ok: "불러오기" })) return;
      const r = await this.op("load", { slot: s }).catch(() => null);
      if (r?.missing) toast(`${r.missing} clip(s) missing on this host`);
    };
    $("#pl-cue").onclick = () => this.cueSelected(false);
    $("#pl-preview").onclick = () => this.openPreview();
    $("#pl-up") && ($("#pl-up").onclick = () => this._moveSel(-1));
    $("#pl-down") && ($("#pl-down").onclick = () => this._moveSel(1));
    $("#pl-url") && ($("#pl-url").onclick = async () => {
      const urls = this.selectedIds().map(id => this.pl.items.find(i => i.id === id))
        .filter(it => it?.type === "clip").map(it => rawUrl("media", it.file));
      if (!urls.length) return toast("클립을 먼저 선택하세요");
      toast(await copyText(urls.join("\n")) ? `URL ${urls.length}개 복사됨` : urls.join("\n"), 2500);
    });
    // Rename: the NAME shown for the selected line (the file on disk is not renamed). Empty = file name.
    $("#pl-rename") && ($("#pl-rename").onclick = async () => {
      const ids = this.selectedIds();
      const it = ids.length === 1 ? this.pl.items.find(i => i.id === ids[0]) : null;
      if (!it || it.type !== "clip") return toast("이름을 바꿀 클립 한 줄을 선택하세요");
      const base = it.file.split("/").pop();
      const name = await ask({ title: "표시 이름 변경", message: `플레이리스트에 보이는 이름만 바뀝니다 (파일 ${base} 은 그대로) · 비워 두면 파일 이름으로 돌아갑니다.`,
        input: it.name, ok: "변경" });
      if (name === null || name === undefined || name === false) return;
      this.op("rename_item", { id: it.id, name: String(name) });
    });
    $("#pl-export") && ($("#pl-export").onclick = () => this.exportCsv());
    $("#pl-pause").onclick = () => {
      const ids = this.selectedIds();
      const at = ids.length ? this.pl.items.findIndex(i => i.id === ids[0]) : this.pl.items.length;
      this.op("pause", { at });
    };
    $("#pl-del").onclick = () => {
      const ids = this.selectedIds();
      if (!ids.length) return;
      if (ids.includes(this.pl.current_id) && this.getPlayer()?.status === "playing") return toast("재생 중인 항목은 삭제할 수 없습니다");
      this.op("delete", { ids });
    };
    $("#pl-clear").onclick = async () => {
      if (!this.pl.items.length) return;
      if (await ask({ title: "플레이리스트 전체 삭제", message: `${this.pl.items.length} 항목을 지웁니다 (저장된 슬롯은 그대로).`, ok: "전체 삭제", danger: true })) this.op("clear");
    };
  }
}
