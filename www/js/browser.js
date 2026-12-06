// Media browser (uBrowser-like): upper pane = CasparCG media path, lower pane = one favourite path,
// each with a folder tree and a file list; "전송하기" copies the lower selection into the upper folder.
import { $, $$, api, connectWs, durTc, fmtBytes, esc, ask, toast, DND_MEDIA, addLogout, openWin, resizableColumns, rawUrl, setDragUrls, copyText } from "./common.js";
import { initTheme } from "./theme.js";

const S = { info: null, favorites: [], jobs: new Map(), session: {}, active: null };
const probeCache = new Map();   // pkey(item) -> probe | "pending" | "error"
const pkey = it => `${it.path}|${it.mtime}|${it.size}`;   // a file that changes is probed again
const writingOf = list => list.filter(x => !x.dir && x.writing);
// confirm an operation on files that are still being written (recording / copy from elsewhere)
const okWriting = async (list, what) => {
  const w = writingOf(list);
  return !w.length || ask({ title: `쓰는 중인 파일 (${w.length})`, message: `아직 기록 중인 파일이 있습니다. 그래도 ${what}할까요?`,
    list: w.map(x => x.name), ok: what, danger: true });
};
let dragSource = null;

const extOf = n => { const i = n.lastIndexOf("."); return i > 0 ? n.slice(i + 1).toLowerCase() : ""; };
const fmtDate = t => new Date(t * 1000).toLocaleString("ko-KR", { hour12: false, year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit" });

let saveT;
function saveSession() {
  clearTimeout(saveT);
  saveT = setTimeout(() => {
    api("session", { browser2: { mediaDir: media.dir, favIdx: fav.favIdx, favDir: fav.dir,
      sort: Object.fromEntries(panes.map(p => [p.el.id, [p.sort, p.desc]])) } }).catch(() => {});
  }, 500);
}

// ================================================================ pane = tree + list
class Pane {
  constructor(el) {
    this.el = el;
    this.root = el.dataset.root;
    this.tree = $(".tree", el);
    this.list = $(".fl", el);
    this.tbody = $("tbody", el);
    this.top = "";              // tree root (rel to the root): "" for media, the favourite dir for the lower pane
    this.dir = "";
    this.items = []; this.view = [];
    this.sel = new Set(); this.cursor = 0; this.anchor = 0;
    this.sort = "name"; this.desc = false; this.filter = "";
    this.nodes = new Map();     // rel dir -> {open, kids: [rel] | null}
    this._bind();
    resizableColumns($("table", this.list), `sp.ubCols.${el.id}`);   // per panel
  }

  get base() { return this.root === "media" ? S.info?.media_path : S.info?.host_root; }
  absLabel(rel) { return `${this.base}${rel ? "/" + rel : ""}`; }

  _bind() {
    const el = this.el;
    el.addEventListener("mousedown", () => setActive(this));
    $$("[data-op]", el).forEach(b => { b.addEventListener("mousedown", e => e.preventDefault()); b.onclick = () => this.op(b.dataset.op); });
    $(".filter", el).oninput = e => { this.filter = e.target.value.toLowerCase(); this.render(); };
    $$("th[data-sort]", el).forEach(th => th.onclick = () => {
      const k = th.dataset.sort;
      if (this.sort === k) this.desc = !this.desc; else { this.sort = k; this.desc = false; }
      this.render(); saveSession();
    });
    // double click is detected here: the first click repaints the rows (new <tr> elements), and the
    // browser does not fire "dblclick" when the two clicks land on different elements
    this.tbody.addEventListener("click", e => {
      const tr = e.target.closest("tr"); if (!tr) return;
      const i = Number(tr.dataset.i), now = performance.now(), last = this._lastClick;
      this._lastClick = { i, t: now };
      if (last && last.i === i && now - last.t < 450 && !e.shiftKey && !e.ctrlKey && !e.metaKey) {
        this._lastClick = null;
        return this.activate(i);
      }
      this.clickRow(i, e);
    });
    this.list.addEventListener("keydown", e => this.key(e));
    this.tree.addEventListener("click", e => {
      const n = e.target.closest(".tnode"); if (!n) return;
      const rel = n.dataset.rel;
      if (e.target.closest(".tw")) this.toggle(rel); else this.open(rel);
    });
    this.tree.addEventListener("dblclick", e => { const n = e.target.closest(".tnode"); if (n) this.toggle(n.dataset.rel); });

    // drag rows out: to a playback window's playlist, or from the favourite pane up to the media pane
    this.tbody.addEventListener("dragstart", e => {
      const tr = e.target.closest("tr"); if (!tr) return;
      const it = this.view[Number(tr.dataset.i)];
      if (!this.sel.has(it.path)) { this.sel = new Set([it.path]); this.cursor = Number(tr.dataset.i); this.paint(); }
      const paths = this.selected().map(x => x.path);
      e.dataTransfer.setData(DND_MEDIA, JSON.stringify({ root: this.root, paths }));
      // dropped on mpv / VLC: stream the files over HTTP Range
      setDragUrls(e.dataTransfer, this.selected().filter(x => !x.dir).map(x => rawUrl(this.root, x.path)));
      e.dataTransfer.effectAllowed = "copyMove";
      dragSource = this;
    });
    this.tbody.addEventListener("dragend", () => { dragSource = null; });
    // PC files dropped on either pane are uploaded into its open folder
    const up = $(".upfile", el);
    up.onchange = () => { const f = [...up.files]; up.value = ""; if (f.length) upload(this, f); };
    el.addEventListener("dragover", e => {
      const t = e.dataTransfer.types;
      if (t.includes("Files")) { e.preventDefault(); el.classList.add("dragover"); }
      else if (this.root === "media" && t.includes(DND_MEDIA) && dragSource && dragSource !== this) { e.preventDefault(); el.classList.add("dragtarget"); }
    });
    el.addEventListener("dragleave", e => { if (!el.contains(e.relatedTarget)) el.classList.remove("dragover", "dragtarget"); });
    el.addEventListener("drop", e => {
      el.classList.remove("dragover", "dragtarget");
      if (e.dataTransfer.files.length) { e.preventDefault(); upload(this, [...e.dataTransfer.files]); return; }
      const raw = e.dataTransfer.getData(DND_MEDIA);
      if (this.root !== "media" || !raw || !dragSource || dragSource === this) return;
      e.preventDefault();
      const src = dragSource, paths = JSON.parse(raw).paths;
      okWriting(src.items.filter(x => paths.includes(x.path)), "전송").then(ok => ok && transfer(src, paths));
    });
  }

  // ---- tree ------------------------------------------------------------
  async kids(rel) {
    let n = this.nodes.get(rel);
    if (!n) this.nodes.set(rel, n = { open: false, kids: null });
    if (n.kids) return n.kids;
    try {
      const r = await api(`fs/list?root=${this.root}&dir=${encodeURIComponent(rel)}`);
      n.kids = r.items.filter(i => i.dir).map(i => i.path).sort((a, b) => a.localeCompare(b, "ko", { numeric: true }));
    } catch { n.kids = []; }
    return n.kids;
  }
  async toggle(rel) {
    const n = this.nodes.get(rel) || { open: false, kids: null };
    this.nodes.set(rel, n);
    n.open = !n.open;
    if (n.open) await this.kids(rel);
    this.renderTree();
  }
  async reveal(rel) {   // expand every ancestor of rel (below top)
    const parts = rel.slice(this.top ? this.top.length + 1 : 0).split("/").filter(Boolean);
    let cur = this.top;
    for (let i = 0; i <= parts.length; i++) {
      const n = this.nodes.get(cur) || { open: false, kids: null };
      this.nodes.set(cur, n);
      n.open = true;   // the opened folder unfolds too (one click shows its files and subfolders)
      await this.kids(cur);
      if (i < parts.length) cur = cur ? `${cur}/${parts[i]}` : parts[i];
    }
    this.renderTree();
  }
  renderTree() {
    const out = [];
    const walk = (rel, depth) => {
      const n = this.nodes.get(rel);
      const name = rel === this.top ? (this.root === "media" ? this.absLabel(this.top) : this.absLabel(this.top)) : rel.split("/").pop();
      const hasKids = !n || n.kids === null || n.kids.length > 0;
      out.push(`<div class="tnode ${rel === this.dir ? "cur" : ""}" data-rel="${esc(rel)}" style="padding-left:${6 + depth * 16}px">
        <span class="tw">${hasKids ? (n?.open ? "▾" : "▸") : ""}</span><span class="ic">▰</span><span>${esc(name)}</span></div>`);
      if (n?.open && n.kids) for (const k of n.kids) walk(k, depth + 1);
    };
    walk(this.top, 0);
    this.tree.innerHTML = out.join("");
    this.tree.querySelector(".tnode.cur")?.scrollIntoView({ block: "nearest" });
  }
  async setTop(top) {
    this.top = top;
    this.nodes.clear();
    await this.kids(top);
    this.nodes.get(top).open = true;
    await this.open(top);
  }

  // ---- list ------------------------------------------------------------
  async open(dir = this.dir, keepSel = false) {
    try {
      const r = await api(`fs/list?root=${this.root}&dir=${encodeURIComponent(dir)}`);
      const changed = dir !== this.dir;
      this.dir = dir;
      this.items = r.items;
      this.setWritable(r.writable);
      const n = this.nodes.get(dir);
      if (n) n.kids = r.items.filter(i => i.dir).map(i => i.path).sort((a, b) => a.localeCompare(b, "ko", { numeric: true }));
      if (!keepSel || changed) { this.sel.clear(); this.cursor = 0; this.anchor = 0; }
      if (changed) { this.filter = ""; $(".filter", this.el).value = ""; }
      await this.reveal(dir);
      this.render();
      saveSession();
    } catch (e) {
      toast(`${this.root}: ${e.message}`);
      if (dir !== this.top) this.open(this.top);
    }
  }
  setWritable(w) {
    this.writable = w;
    const wb = $(".wbadge", this.el);
    wb.textContent = w ? "✎ 쓰기 가능" : "🔒 읽기 전용";
    wb.className = `wbadge ${w ? "rw" : "ro"}`;
    for (const op of ["upload", "mkdir", "rename", "delete"]) $(`.pane-tools [data-op=${op}]`, this.el).disabled = !w;
  }
  // light re-list (no tree / session work): a file in this folder started or stopped being written,
  // and every 3 s while one is shown as being written (its size grows; the mark clears when it is done)
  async refresh() {
    clearTimeout(this.growT);
    try {
      const dir = this.dir, r = await api(`fs/list?root=${this.root}&dir=${encodeURIComponent(dir)}`);
      if (dir !== this.dir) return;
      this.items = r.items;
      this.setWritable(r.writable);
      this.render();
    } catch { /* folder gone: the next full open() reports it */ }
  }
  armGrow() {
    clearTimeout(this.growT);
    if (writingOf(this.items).length) this.growT = setTimeout(() => this.refresh(), 3000);
  }
  parent() { return this.dir === this.top ? this.top : this.dir.split("/").slice(0, -1).join("/"); }

  render() {
    const key = this.sort, dir = this.desc ? -1 : 1;
    const val = it => key === "dur" ? (probeCache.get(pkey(it))?.duration ?? -1) : key === "ext" ? extOf(it.name) : it[key];
    const v = this.items.filter(it => !this.filter || it.name.toLowerCase().includes(this.filter));
    v.sort((a, b) => (b.dir - a.dir) || (key === "name"
      ? a.name.localeCompare(b.name, "ko", { numeric: true }) * dir
      : ((val(a) > val(b)) - (val(a) < val(b))) * dir || a.name.localeCompare(b.name, "ko", { numeric: true })));
    if (this.dir !== this.top) v.unshift({ name: "..", dir: true, up: true, path: this.parent() });
    this.view = v;
    this.cursor = Math.min(Math.max(0, this.cursor), v.length - 1);
    $$("th[data-sort]", this.el).forEach(th => {
      th.classList.toggle("sorted", th.dataset.sort === this.sort);
      th.classList.toggle("desc", th.dataset.sort === this.sort && this.desc);
    });
    const rel = this.dir.slice(this.top.length).split("/").filter(Boolean);
    $(".crumbs", this.el).innerHTML = `<a data-d="${esc(this.top)}">${esc(this.absLabel(this.top))}</a>` +
      rel.map((p, i) => `/<a data-d="${esc([this.top, ...rel.slice(0, i + 1)].filter(Boolean).join("/"))}">${esc(p)}</a>`).join("");
    $$(".crumbs a", this.el).forEach(a => a.onclick = () => this.open(a.dataset.d));
    this.paint();
    if (this.root === "media") probeVisible(this);
    this.armGrow();
  }

  paint() {
    this.tbody.innerHTML = this.view.map((it, i) => {
      const cls = [it.dir ? "dir" : `k-${it.kind || ""}`, this.sel.has(it.path) && !it.up ? "sel" : "", i === this.cursor ? "cursor" : "",
        it.writing ? "writing" : ""].join(" ");
      const pr = probeCache.get(pkey(it));
      const dur = this.root !== "media" || it.dir || !it.kind || it.kind === "image" ? "" : it.writing ? "쓰는 중" :
        pr && typeof pr === "object" ? durTc(pr.frames, pr) : pr === "error" ? "?" : "…";
      const wt = it.writing === "open" ? "쓰는 중 — 파일이 쓰기용으로 열려 있고 기록되고 있습니다 (inotify)"
        : it.writing ? `쓰는 중일 수 있음 — 최근 ${10}초 안에 수정됨 (네트워크 공유 등 inotify 로 볼 수 없는 경우)` : "";
      return `<tr class="${cls}" data-i="${i}" draggable="${!it.up}">
        <td class="name" title="${esc(wt ? `${it.name}\n${wt}` : it.name)}">${it.dir ? "▰ " : ""}${it.writing ? '<span class="wmark">● REC</span> ' : ""}${esc(it.dir ? it.name : it.name.replace(/\.[^.]+$/, ""))}</td>
        <td class="ext">${it.dir ? "" : esc(extOf(it.name))}</td>
        <td class="r dur">${dur}</td>
        <td class="r num">${it.dir ? "" : fmtBytes(it.size)}</td>
        <td class="r num">${it.up ? "" : fmtDate(it.mtime)}</td></tr>`;
    }).join("");
    const nsel = this.sel.size, bytes = this.selected().reduce((a, x) => a + (x.size || 0), 0);
    $(".count", this.el).textContent = nsel ? `${nsel} 선택 · ${fmtBytes(bytes)}` : `${this.items.filter(x => !x.dir).length} files`;
    this.tbody.querySelector("tr.cursor")?.scrollIntoView({ block: "nearest" });
    renderSendTo();
  }

  selected() {
    const s = this.view.filter(it => !it.up && this.sel.has(it.path));
    if (s.length) return s;
    const c = this.view[this.cursor];
    return c && !c.up ? [c] : [];
  }

  clickRow(i, e) {
    const it = this.view[i]; if (!it) return;
    if (e.shiftKey) {
      if (!e.ctrlKey) this.sel.clear();
      for (let k = Math.min(this.anchor, i); k <= Math.max(this.anchor, i); k++) if (!this.view[k].up) this.sel.add(this.view[k].path);
    } else if (e.ctrlKey || e.metaKey) {
      if (!it.up) this.sel.has(it.path) ? this.sel.delete(it.path) : this.sel.add(it.path);
      this.anchor = i;
    } else { this.sel = new Set(it.up ? [] : [it.path]); this.anchor = i; }
    this.cursor = i;
    this.paint();
  }
  activate(i) { const it = this.view[i]; if (it?.dir) this.open(it.path); }

  key(e) {
    const n = this.view.length;
    const move = d => {
      const i = Math.max(0, Math.min(n - 1, this.cursor + d));
      if (e.shiftKey) {
        this.sel.clear();
        for (let k = Math.min(this.anchor, i); k <= Math.max(this.anchor, i); k++) if (!this.view[k].up) this.sel.add(this.view[k].path);
      } else { this.sel.clear(); this.anchor = i; const it = this.view[i]; if (it && !it.up) this.sel.add(it.path); }
      this.cursor = i; this.paint();
    };
    const k = e.key; let h = true;
    if (k === "ArrowDown") move(1);
    else if (k === "ArrowUp") move(-1);
    else if (k === "PageDown") move(15);
    else if (k === "PageUp") move(-15);
    else if (k === "Home") move(-n);
    else if (k === "End") move(n);
    else if (k === "Enter") this.activate(this.cursor);
    else if (k === "Backspace") { if (this.dir !== this.top) this.open(this.parent()); }
    else if (k === "Tab") setActive(this === media ? fav : media, true);
    else if (k === "a" && e.ctrlKey) { this.view.forEach(it => !it.up && this.sel.add(it.path)); this.paint(); }
    else if (k === "F2") this.op("rename");
    else if (k === "F5") this.op("transfer");
    else if (k === "F7") this.op("mkdir");
    else if (k === "Delete" || k === "F8") this.op("delete");
    else if (k === "F9") this.op("refresh");
    else h = false;
    if (h) e.preventDefault();
  }

  async op(op) {
    const sel = this.selected();
    try {
      if (op === "upload") { $(".upfile", this.el).click(); }
      else if (op === "refresh") { this.nodes.forEach(n => { n.kids = null; }); await this.open(this.dir, true); }
      else if (op === "transfer") { if (this !== media && sel.length && await okWriting(sel, "전송")) transfer(this, sel.map(x => x.path)); }
      else if (op === "keyfill") keyFill(this, sel);
      else if (op === "url") {
        const urls = sel.filter(x => !x.dir).map(x => rawUrl(this.root, x.path));
        if (!urls.length) toast("파일을 먼저 선택하세요");
        else toast(await copyText(urls.join("\n")) ? `URL ${urls.length}개 복사됨` : urls.join("\n"), 2500);
      }
      else if (op === "favadd") toggleFav(this.dir, true);
      else if (op === "favdel") removeFav();
      else if (this.writable === false && ["mkdir", "rename", "delete"].includes(op)) toast(`${this.absLabel(this.dir)} 에 쓸 권한이 없습니다 (읽기 전용)`);
      else if (op === "mkdir") {
        const name = await ask({ title: "새 폴더", message: this.absLabel(this.dir), input: "", ok: "만들기" });
        if (name) { await api("fs/mkdir", { root: this.root, dir: this.dir, name }); this.nodes.forEach(n => { n.kids = null; }); this.open(this.dir, true); }
      } else if (op === "rename") {
        if (sel.length !== 1) return toast("이름을 바꿀 항목 하나를 선택하세요");
        if (!await okWriting(sel, "이름 변경")) return;
        const name = await ask({ title: "이름 변경", message: sel[0].name, input: sel[0].name, ok: "변경" });
        if (name && name !== sel[0].name) { await api("fs/rename", { root: this.root, dir: this.dir, path: sel[0].path, name }); this.open(this.dir, true); }
      } else if (op === "delete") {
        if (!sel.length || !await okWriting(sel, "삭제")) return;
        const ok = await ask({ title: `삭제 (${sel.length})`, message: `${this.absLabel(this.dir)} 에서 영구 삭제합니다. 폴더는 내용까지 삭제됩니다.`,
          list: sel.map(x => x.name + (x.dir ? "/" : "")), ok: "삭제", danger: true });
        if (ok) await api("fs/delete", { root: this.root, paths: sel.map(x => x.path) });
      }
    } catch (e) { toast(`${op}: ${e.message}`); }
  }
}

const media = new Pane($("#pane-media"));
const fav = new Pane($("#pane-fav"));
fav.favIdx = 0;
const panes = [media, fav];
function setActive(p, focus = false) {
  S.active = p;
  panes.forEach(x => x.el.classList.toggle("active", x === p));
  if (focus) p.list.focus();
}
setActive(media);

// ================================================================ favourites (lower pane root)
function favList() {
  const host = S.favorites.filter(f => f.root === "host");
  return host.length ? host : [{ root: "host", dir: "", label: S.info?.host_root || "/mnt" }];
}
function renderFavSel() {
  const sel = $(".favsel", fav.el);
  const list = favList();
  sel.innerHTML = list.map((f, i) => `<option value="${i}">${esc(f.label || f.dir || "/")}</option>`).join("");
  sel.value = String(Math.min(fav.favIdx, list.length - 1));
}
$(".favsel", fav.el).onchange = e => { fav.favIdx = Number(e.target.value); fav.setTop(favList()[fav.favIdx].dir); saveSession(); };
async function toggleFav(dir) {
  if (S.favorites.some(f => f.root === "host" && f.dir === dir)) return toast("이미 즐겨찾기에 있습니다");
  const label = await ask({ title: "즐겨찾기 추가", message: fav.absLabel(dir), input: dir.split("/").pop() || "/", ok: "추가" });
  if (label === null) return;
  S.favorites.push({ root: "host", dir, label });
  await api("fs/favorites", { favorites: S.favorites });
  fav.favIdx = favList().findIndex(f => f.dir === dir);
}
async function removeFav() {
  const f = favList()[fav.favIdx];
  const i = S.favorites.indexOf(f);
  if (i < 0) return toast("기본 경로는 지울 수 없습니다");
  if (!await ask({ title: "즐겨찾기 삭제", message: f.label || f.dir, ok: "삭제", danger: true })) return;
  S.favorites.splice(i, 1);
  await api("fs/favorites", { favorites: S.favorites });
  fav.favIdx = 0;
  fav.setTop(favList()[0].dir);
}

// ================================================================ transfer (copy into the media pane folder)
async function transfer(src, paths) {
  const body = { root: src.root, paths, dst_root: "media", dst_dir: media.dir, overwrite: false };
  try {
    await api("fs/copy", body);
  } catch (e) {
    if (e.status === 409) {
      if (await ask({ title: "덮어쓰기?", message: `${media.absLabel(media.dir)} 에 같은 이름이 있습니다.`, list: e.detail.conflicts, ok: "덮어쓰기", danger: true }))
        await api("fs/copy", { ...body, overwrite: true }).catch(x => toast(x.message));
    } else toast(`전송: ${e.message}`);
  }
}

// ================================================================ Key/Fill split (backend/keyfill.py)
async function keyFill(src, sel) {
  if (sel.length !== 1) return toast("알파 채널이 있는 영상, 또는 이미지 시퀀스(번호 붙은 이미지 한 장이나 그 폴더) 하나를 선택하세요", 3500);
  if (!await okWriting(sel, "변환")) return;
  const body = { root: src.root, path: sel[0].path, dst_dir: media.dir };
  let info;
  try { info = await api("keyfill/probe", body); } catch (e) { return toast(`Key/Fill: ${e.message}`, 4000); }
  const seq = info.kind === "sequence";
  const noAlpha = info.alpha === false;
  const fmtFps = r => { const [n, d] = String(r || "0").split("/").map(Number); return d ? String(+(n / d).toFixed(3)) : String(n); };
  const fmtDur = s => `${Math.floor(s / 60)}:${(s % 60).toFixed(2).padStart(5, "0")}`;
  const rows = [
    ["원본", `${info.source}${seq ? ` · ${info.frames}장` + (info.files > info.frames ? ` (번호가 끊겨 ${info.files}장 중 앞 ${info.frames}장)` : "") : ""}`],
    ["형식", `${info.codec} · ${info.width}×${info.height}${seq ? "" : ` · ${fmtFps(info.fps)} fps · ${fmtDur(info.duration)}`} · pix_fmt <b>${esc(info.pix_fmt || "?")}</b>`],
    ["알파", info.alpha === true ? '<span class="ok">있음</span>' : info.alpha === null ? "알 수 없음 (팔레트 — 투명색이 있으면 Key 가 됩니다)" : '<span class="bad">없음</span>'],
    ["만들 파일", `${esc(info.dst)}/<br><b>${esc(info.outputs[0])}</b> (Fill${info.audio ? ", 오디오 첫 트랙 → 스테레오 MP2" : ""}) · <b>${esc(info.outputs[1])}</b> (Key)`],
    ["출력", "1920×1080 59.94i (TFF) · 4:2:0 · MPEG-2 30 Mbps · .mpg"],
  ];
  const d = document.createElement("dialog");
  d.className = "kfd";
  d.innerHTML = `<h3 style="margin:0 0 8px;font-size:15px">Key/Fill 분리하기</h3>
    ${noAlpha ? `<div class="warn">⚠ 이 원본에는 알파 채널이 없습니다 (pix_fmt ${esc(info.pix_fmt || "?")}). Key 를 만들 수 없어 변환하지 않습니다.</div>` : ""}
    <table>${rows.map(([k, v]) => `<tr><td>${k}</td><td>${k === "원본" ? esc(v) : v}</td></tr>`).join("")}
    ${seq ? `<tr><td>시퀀스 프레임레이트</td><td><select class="kf-fps">${info.seq_fps.map(f => `<option ${f === "29.97" ? "selected" : ""}>${f}</option>`).join("")}</select> fps</td></tr>` : ""}</table>
    ${info.conflicts.length ? `<div class="warn">이미 있는 파일을 덮어씁니다: ${esc(info.conflicts.join(", "))}</div>` : ""}
    ${!info.writable ? `<div class="warn">${esc(info.dst)} 에 쓸 권한이 없습니다</div>` : ""}
    ${info.busy ? `<div class="warn">다른 Key/Fill 변환이 진행 중입니다 — 끝난 뒤 다시 하세요</div>` : ""}
    <div class="note">내부적으로 59.94p 로 맞춘 뒤 tinterlace=4 로 인터레이스합니다. Fill 은 알파를 뺀 그림(straight), Key 는 알파를 휘도로 (0~255 → 16~235).
      송출 서버에서 낮은 우선순위로 변환합니다. 진행은 아래 전송현황에 보입니다.</div>
    <div class="row"><button class="ibtn" data-r="0">${noAlpha ? "닫기" : "Cancel"}</button>
      ${noAlpha ? "" : `<button class="ibtn ${info.conflicts.length ? "danger" : ""}" data-r="1" ${!info.writable || info.busy ? "disabled" : ""}>${info.conflicts.length ? "덮어쓰고 변환" : "변환 시작"}</button>`}</div>`;
  document.body.append(d);
  const go = await new Promise(resolve => {
    const done = v => { d.close(); d.remove(); resolve(v); };
    d.querySelector("[data-r='0']").onclick = () => done(null);
    const ok = d.querySelector("[data-r='1']");
    if (ok) ok.onclick = () => done({ fps: d.querySelector(".kf-fps")?.value || "29.97" });
    d.addEventListener("cancel", e => { e.preventDefault(); done(null); });
    d.showModal();
    (ok && !ok.disabled ? ok : d.querySelector("[data-r='0']")).focus();
  });
  if (!go) return;
  try { await api("keyfill/start", { ...body, fps: go.fps, overwrite: info.conflicts.length > 0 }); }
  catch (e) { toast(`Key/Fill: ${e.message}`, 4000); }
}

let upSeq = 0;
async function upload(pane, files) {
  if (pane.writable === false) return toast(`${pane.absLabel(pane.dir)} 에 쓸 권한이 없습니다 (읽기 전용)`);
  for (const f of files) {
    let overwrite = false;
    if (pane.items.some(it => it.name === f.name)) {
      if (!await ask({ title: "덮어쓰기?", message: `${f.name} 이(가) 이미 있습니다.`, ok: "덮어쓰기", danger: true })) continue;
      overwrite = true;
    }
    const id = `u${++upSeq}`;
    const job = { id, kind: "upload", src: `PC: ${f.name}`, dst: pane.absLabel(pane.dir), status: "running", total: f.size, done: 0, started: Date.now() / 1000 };
    S.jobs.set(id, job); renderJobs();
    await new Promise(resolve => {
      const x = new XMLHttpRequest();
      x.open("PUT", `/api/v1/fs/upload?root=${pane.root}&dir=${encodeURIComponent(pane.dir)}&name=${encodeURIComponent(f.name)}&overwrite=${overwrite}`);
      x.upload.onprogress = e => { job.done = e.loaded; renderJobs(); };
      x.onload = () => {
        job.status = x.status < 300 ? "done" : "error";
        if (x.status >= 300) { try { const d = JSON.parse(x.responseText).detail; job.error = d?.message || d; } catch { job.error = x.statusText; } }
        if (job.status === "done") job.done = f.size;
        renderJobs(); resolve();
      };
      x.onerror = () => { job.status = "error"; job.error = "network error"; renderJobs(); resolve(); };
      job.xhr = x;
      x.send(f);
    });
  }
}

const ST = { running: "전송중", done: "전송완료", error: "오류", cancelled: "취소" };
const ST_KF = { running: "변환중", done: "변환완료", error: "오류", cancelled: "취소" };
function renderJobs() {
  const list = [...S.jobs.values()].filter(j => j.kind !== "delete").sort((a, b) => (b.started || 0) - (a.started || 0));
  $("#xbody").innerHTML = list.map(j => {
    const pct = j.total ? Math.min(100, j.done / j.total * 100) : (j.status === "done" ? 100 : 0);
    const id = esc(String(j.id));
    return `<tr class="${j.status}" title="${esc(j.error || "")}">
      <td title="${esc(j.src || j.desc)}">${esc(j.src || j.desc)}</td>
      <td class="c arrow">${j.kind === "move" ? "⇒" : j.kind === "keyfill" ? "◐" : "➜"}</td>
      <td title="${esc(j.dst || "")}">${esc(j.dst || "")}</td>
      <td><div class="xbar"><span class="b"><i style="width:${pct}%"></i></span><span class="mono">${Math.round(pct)}%</span></div></td>
      <td class="r mono">${j.unit === "us" ? `${((j.total || 0) / 1e6).toFixed(1)} 초` : fmtBytes(j.total || 0)}</td>
      <td class="c st">${esc((j.kind === "keyfill" ? ST_KF : ST)[j.status] || j.status)}${j.error ? " ⚠" : ""}</td>
      <td>${j.status === "running" ? `<button class="ibtn" data-cancel="${id}">취소</button>` : ""}</td></tr>`;
  }).join("") || '<tr><td colspan="7" class="dim" style="text-align:center">전송 내역이 없습니다 · 아래 판넬에서 선택 후 "전송하기" (F5) 또는 위 판넬로 끌어다 놓기</td></tr>';
  $$("[data-cancel]").forEach(b => b.onclick = () => {
    const k = isNaN(b.dataset.cancel) ? b.dataset.cancel : Number(b.dataset.cancel);
    const j = S.jobs.get(k);
    if (j?.xhr) j.xhr.abort(); else api(`fs/jobs/${k}/cancel`, {});
  });
}
$("#x-clear").onclick = () => { for (const [k, j] of S.jobs) if (j.status !== "running") S.jobs.delete(k); renderJobs(); };

// ================================================================ duration probe (media pane)
const probeQ = []; let probing = 0;
function probeVisible(p) {
  for (const it of p.view) {
    if (it.dir || !it.kind || it.kind === "image" || it.writing || probeCache.has(pkey(it))) continue;
    probeCache.set(pkey(it), "pending"); probeQ.push([pkey(it), it.path]);
  }
  pump();
}
function pump() {
  while (probing < 2 && probeQ.length) {   // keep browser connections (6 per server, all windows) free
    const [k, path] = probeQ.shift(); probing++;
    api(`media/probe?file=${encodeURIComponent(path)}`).then(r => probeCache.set(k, r)).catch(() => probeCache.set(k, "error"))
      .finally(() => { probing--; clearTimeout(pump.t); pump.t = setTimeout(() => media.paint(), 150); pump(); });
  }
}

// ================================================================ playback windows
// Title bar: per channel "+ PLAY n" (add the files selected in the CasparCG MEDIA panel to the end of
// that channel's playlist) and "↗" (open its playback window). The same add buttons sit under the panel.
function renderPlayers() {
  $("#players").innerHTML = (S.info?.channels ?? []).map(c => `<span class="pgrp">
    <button class="ubtn sm cyan" data-add="${c.channel_index}" title="CasparCG MEDIA 에서 선택한 클립을 ${esc(c.name)} 플레이리스트 끝에 추가">+ ${esc(c.name)}</button>
    <button class="ubtn sm" data-open="${c.channel_index}" title="${esc(c.name)} 재생 창 열기">↗</button></span>`).join("");
  $$("[data-open]").forEach(b => b.onclick = () => openWin(`/player.html?ch=${b.dataset.open}`, `sendust_player_${b.dataset.open}`, 885, 1050));
  $$("#players [data-add]").forEach(b => b.onclick = () => addTo(Number(b.dataset.add)));
  renderSendTo();
}
const selectedClips = () => media.selected().filter(x => !x.dir && x.kind).map(x => x.path);
async function addTo(ch) {
  const fs = selectedClips(), name = S.info.channels.find(c => c.channel_index === ch)?.name ?? `CH ${ch}`;
  if (!fs.length) return toast("CasparCG MEDIA 판넬에서 클립을 먼저 선택하세요");
  if (!await okWriting(media.selected(), "추가")) return;
  try { await api(`ch/${ch}/playlist/add`, { files: fs }); toast(`${fs.length} clip(s) → ${name}`, 1500); }
  catch (e) { toast(e.message); }
}
function renderSendTo() {
  const box = $(".sendto", media.el);
  if (!S.info) return;
  const n = selectedClips().length;
  box.innerHTML = S.info.channels.map(c =>
    `<button class="ubtn sm cyan" data-ch="${c.channel_index}" ${n ? "" : "disabled"} title="선택한 파일을 ${esc(c.name)} 플레이리스트 끝에 추가">→ ${esc(c.name)}</button>`).join("");
  $$("[data-ch]", box).forEach(b => b.onclick = () => addTo(Number(b.dataset.ch)));
  $$("#players [data-add]").forEach(b => b.classList.toggle("dim", !n));
}

// ================================================================ WS
const dot = (id, on) => $(id).classList.toggle("on", !!on);
let started = false;
connectWs(async m => {
  if (m.type === "hello") {
    S.info = m.info;
    document.title = `${m.info.title} [Media browser (playlist)] {${m.info.stamp}}`;
    S.favorites = m.favorites || [];
    for (const j of m.jobs || []) S.jobs.set(j.id, j);
    renderJobs(); renderPlayers();
    addLogout(m.info, $(".ub-title"));
    if (!started) {
      started = true;
      try { S.session = (await api("session")).session?.browser2 || {}; } catch { S.session = {}; }
      for (const p of panes) { const s = S.session.sort?.[p.el.id]; if (s) [p.sort, p.desc] = [s[0], !!s[1]]; }
      fav.favIdx = Math.min(S.session.favIdx ?? 0, favList().length - 1);
      renderFavSel();
      await media.setTop("");
      if (S.session.mediaDir) await media.open(S.session.mediaDir);
      await fav.setTop(favList()[fav.favIdx].dir);
      if (S.session.favDir && S.session.favDir.startsWith(fav.top)) await fav.open(S.session.favDir);
    }
  }
  if (m.type === "hello" || m.type === "tick") dot("#d-amcp", m.amcp);
  if (m.type === "amcp") dot("#d-amcp", m.connected);
  if (m.type === "favorites") { S.favorites = m.favorites; renderFavSel(); }
  if (m.type === "job") {
    const prev = S.jobs.get(m.job.id);
    S.jobs.set(m.job.id, { ...prev, ...m.job }); renderJobs();
    if (m.refresh) panes.forEach(p => p.open(p.dir, true));
  }
  if (m.type === "fs") panes.forEach(p => { if (p.root === m.root && p.dir === m.dir) m.grow ? p.refresh() : p.open(p.dir, true); });
}, on => dot("#d-ws", on));


// ---------------------------------------------------------------- pane heights
// The three panels (CasparCG media / favourite / transfer status) are separated by two drag bars.
// Heights are kept as flex-grow weights (= px at the time of the drag), so the split stays
// proportional when the window is resized; remembered per browser, double-click = default.
{
  const panes = [$("#pane-media"), $("#pane-fav"), $(".xfers")];
  const MIN = 90, KEY = "sp.ubPanes";
  const apply = hs => panes.forEach((p, i) => { p.style.flex = hs ? `${hs[i]} 1 0` : ""; });
  try { const hs = JSON.parse(localStorage.getItem(KEY)); if (Array.isArray(hs) && hs.length === 3) apply(hs); } catch { /* none */ }
  for (const bar of $$(".ub > .vsplit")) {
    const k = Number(bar.dataset.split);   // between panes[k] and panes[k + 1]
    bar.addEventListener("pointerdown", e => {
      e.preventDefault();
      const hs = panes.map(p => p.getBoundingClientRect().height), y0 = e.clientY;
      const pair = hs[k] + hs[k + 1];
      bar.setPointerCapture(e.pointerId);
      bar.classList.add("drag");
      const move = ev => {
        const a = Math.max(MIN, Math.min(pair - MIN, hs[k] + ev.clientY - y0));
        const cur = [...hs]; cur[k] = a; cur[k + 1] = pair - a;
        apply(cur);
        bar._hs = cur;
      };
      const up = () => {
        bar.removeEventListener("pointermove", move); bar.removeEventListener("pointerup", up);
        bar.classList.remove("drag");
        if (bar._hs) try { localStorage.setItem(KEY, JSON.stringify(bar._hs.map(Math.round))); } catch { /* private mode */ }
      };
      bar.addEventListener("pointermove", move);
      bar.addEventListener("pointerup", up);
    });
    bar.addEventListener("dblclick", () => { apply(null); try { localStorage.removeItem(KEY); } catch { /* */ } });
  }
}

initTheme(document.getElementById("btn-theme"), "sp.theme.browser");
