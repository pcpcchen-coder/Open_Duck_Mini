// 拆腿版的「家」分頁：改鴨子的家（充電座）的位置與朝向（2026-12-20）。
// 使用者在 C 線提出（C 線轉述，原話）：「你讓我可以變更鴨子的家位置，一樣放到控制台網頁中」。
// 規則只有一份，在 duck_nav（C 線）：貼齊牆面、推出起點與客廳目的地、禁區邊界、規劃通不通、寫入與回讀。
// 這個頁面不重寫規則，只做：畫地圖、讓使用者點／拖曳放充電座並選朝向、把 duck_nav 回的結果照實顯示。
// - 地圖只在打開這個分頁時向控制台要（POST api/homebase {op:"show"}），不進建置出來的 HTML。
// - 每次放好位置或改朝向就送 check；最新一次 check 通過、而且導航沒在開車，才能按「儲存」。
// - 儲存（set）後顯示 duck_nav 回讀到的位置，再重新讀一次地圖；失敗照實寫。
// - 導航任務在開車時伺服器也會擋（問 duckd），頁面先把按鈕關掉並說明。
import type { ConsoleState, HomeCheck, HomeReply, HomeRoute, HomeShow, Pose, Rect } from "./types";

export type HomeCall = <T>(body: Record<string, unknown>) => Promise<HomeReply<T>>;

const CHECK_DELAY_MS = 350;
const NUDGE_M = 0.05;
const YAWS: { deg: number; zh: string }[] = [
  { deg: 0, zh: "→ 朝右" },
  { deg: 90, zh: "↑ 朝上" },
  { deg: 180, zh: "← 朝左" },
  { deg: -90, zh: "↓ 朝下" },
];
const ZONE_ZH: Record<string, string> = { stairs: "樓梯", no_go: "禁區" };

function el<K extends keyof HTMLElementTagNameMap>(tag: K, cls?: string, text?: string): HTMLElementTagNameMap[K] {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text !== undefined) e.textContent = text;
  return e;
}

const deg = (rad: number) => (rad * 180) / Math.PI;
const rad = (d: number) => (d * Math.PI) / 180;
function wrap180(d: number): number {
  const w = ((((d + 180) % 360) + 360) % 360) - 180;
  return w === -180 ? 180 : Object.is(w, -0) ? 0 : w; // (-180, 180]
}
export function poseText(p: number[] | null | undefined): string {
  if (!p || p.length < 2) return "—";
  const xy = `(${p[0].toFixed(2)}, ${p[1].toFixed(2)}) m`;
  return p.length >= 3 && Number.isFinite(p[2]) ? `${xy} · 朝向 ${wrap180(deg(p[2])).toFixed(0)}°` : xy;
}
const samePose = (a: number[] | null | undefined, b: number[] | null | undefined) =>
  !!a && !!b && a.length >= 3 && b.length >= 3 && a.slice(0, 3).every((v, i) => Math.abs(v - b[i]) < 1e-6);

export class HomePanel {
  private visible = false;
  private enabled = false;
  private known = false;
  private fixture = false;
  private offReason = "";
  private mission = false;
  private noToken = false;
  private loaded: HomeShow | null = null;
  private loading = false;
  private loadError: string | null = null;
  private cand: Pose | null = null;
  private seq = 0;
  private check: { seq: number; r: HomeCheck } | null = null;
  private checkError: { seq: number; text: string } | null = null;
  private checking = false;
  private checkTimer = 0;
  private saving = false;
  private saved: { ok: boolean; text: string } | null = null;
  private dragging = false;
  private gridImage: { src: HomeShow; canvas: HTMLCanvasElement } | null = null;
  // 元素
  private readonly gate = el("div");
  private readonly body = el("div", "home-body");
  private readonly notes = el("div");
  private readonly canvas = el("canvas", "home-map");
  private readonly legend = el("p", "small muted home-legend");
  private readonly yawButtons: HTMLButtonElement[] = [];
  private readonly yawInput = el("input");
  private readonly fromCurrent = el("button", "btn", "從目前的位置開始");
  private readonly reload = el("button", "btn", "重新讀取");
  private readonly result = el("div", "home-result");
  private readonly save = el("button", "btn primary", "儲存");
  private readonly saveWhy = el("p", "small muted");
  private readonly savedNote = el("p", "note");

  constructor(
    private readonly root: HTMLElement,
    private readonly call: HomeCall,
  ) {
    const intro = el("p", "small muted");
    intro.textContent =
      "在地圖上點一下或拖曳放充電座，再選朝向（充電座正面朝哪裡）。貼齊牆面、推出起點與客廳目的地、每個目的地通不通，都由鴨子上的導航程式（duck_nav）判斷，這裡照它回的結果顯示。檢查通過才能儲存。";
    const yawRow = el("div", "row-actions home-yaw");
    yawRow.append(el("span", "small", "朝向"));
    for (const y of YAWS) {
      const b = el("button", "btn mini", y.zh);
      b.type = "button";
      b.title = `地圖上 ${y.deg}°（0° 朝右、90° 朝上）`;
      b.addEventListener("click", () => this.setYaw(y.deg));
      this.yawButtons.push(b);
      yawRow.append(b);
    }
    this.yawInput.type = "number";
    this.yawInput.step = "5";
    this.yawInput.min = "-180";
    this.yawInput.max = "180";
    this.yawInput.className = "home-yaw-input";
    this.yawInput.setAttribute("aria-label", "朝向（度，0° 朝右、90° 朝上）");
    this.yawInput.addEventListener("change", () => {
      const v = Number(this.yawInput.value);
      if (Number.isFinite(v)) this.setYaw(v);
    });
    yawRow.append(this.yawInput, el("span", "small muted", "°"));
    const actions = el("div", "row-actions");
    for (const b of [this.fromCurrent, this.reload, this.save]) b.type = "button";
    this.fromCurrent.title = "把候選位置設成目前存著的充電座位置，再從那裡改";
    this.fromCurrent.addEventListener("click", () => {
      if (!this.loaded) return;
      this.setCand([...this.loaded.dock.pose] as Pose);
    });
    this.reload.addEventListener("click", () => void this.load());
    this.save.addEventListener("click", () => void this.doSave());
    actions.append(this.fromCurrent, this.reload);
    const saveRow = el("div", "row-actions");
    saveRow.append(this.save);
    this.canvas.tabIndex = 0;
    this.canvas.setAttribute("role", "img");
    this.canvas.setAttribute("aria-label", "地圖：點一下放充電座，方向鍵微調位置");
    this.bindCanvas();
    this.savedNote.hidden = true;
    this.body.append(this.notes, intro, this.canvas, this.legend, yawRow, actions, this.result, saveRow, this.saveWhy, this.savedNote);
    this.body.hidden = true;
    this.root.append(this.gate, this.body);
    window.addEventListener("resize", () => this.draw());
  }

  /** 每次輪詢：只更新開關、導航有沒有在開車；不會向伺服器要地圖。 */
  render(s: ConsoleState): void {
    const hb = s.homebase;
    this.known = !!hb;
    this.enabled = !!hb?.enabled;
    this.fixture = !!hb?.fixture;
    this.offReason = hb?.reason ?? "";
    this.mission = s.tracks?.owner?.source === "mission";
    this.noToken = !s.auth;
    if (this.visible && this.enabled && !this.loaded && !this.loading && !this.loadError) void this.load();
    this.renderAll();
  }

  /** 分頁切換（main.ts 呼叫）：打開時才讀地圖，每次打開都重新讀。 */
  setVisible(on: boolean): void {
    const was = this.visible;
    this.visible = on;
    if (on && !was && this.enabled) void this.load();
    if (on) requestAnimationFrame(() => this.draw());
  }

  // ------------------------------------------------------------ 伺服器
  private async load(): Promise<void> {
    if (this.loading) return;
    this.loading = true;
    this.loadError = null;
    this.renderAll();
    try {
      const r = await this.call<HomeShow>({ op: "show" });
      this.loaded = r.result;
      this.fixture = this.fixture || r.fixture;
      this.cand = null;
      this.check = null;
      this.checkError = null;
      this.seq++;
    } catch (err) {
      this.loadError = err instanceof Error ? err.message : String(err);
    } finally {
      this.loading = false;
      this.renderAll();
      this.draw();
    }
  }

  private setCand(p: Pose, now = true): void {
    this.cand = [p[0], p[1], rad(wrap180(deg(p[2])))];
    this.seq++;
    this.saved = null;
    window.clearTimeout(this.checkTimer);
    if (now) this.checkTimer = window.setTimeout(() => void this.doCheck(this.seq), CHECK_DELAY_MS);
    this.renderAll();
    this.draw();
  }

  private setYaw(d: number): void {
    if (!this.loaded) return;
    const base = this.cand ?? this.loaded.dock.pose;
    this.setCand([base[0], base[1], rad(d)]);
  }

  private async doCheck(seq: number): Promise<void> {
    if (!this.cand || seq !== this.seq) return;
    this.checking = true;
    this.renderAll();
    try {
      const r = await this.call<HomeCheck>({ op: "check", pose: this.cand });
      if (seq === this.seq) {
        this.check = { seq, r: r.result };
        this.checkError = null;
      }
    } catch (err) {
      if (seq === this.seq) this.checkError = { seq, text: err instanceof Error ? err.message : String(err) };
    } finally {
      this.checking = false;
      this.renderAll();
      this.draw();
    }
  }

  private saveBlock(): string | null {
    if (!this.enabled) return "功能關著";
    if (!this.loaded) return "地圖還沒讀到";
    if (this.saving) return "儲存中…";
    if (!this.cand) return "先在地圖上放一個新的位置";
    if (this.mission) return "導航任務正在開車：先在「操控」按「停止導航」，或等任務結束";
    if (this.checking || !this.check || this.check.seq !== this.seq) return "檢查中…";
    if (!this.check.r.pass) return "檢查沒通過（原因見上面）";
    return null;
  }

  private async doSave(): Promise<void> {
    if (this.saveBlock() || !this.cand) return;
    this.saving = true;
    this.saved = null;
    this.renderAll();
    const pose = this.cand;
    try {
      const r = (await this.call<HomeCheck>({ op: "set", pose })).result;
      if (r.pass === false) {
        this.saved = { ok: false, text: `沒有存：${(r.reasons ?? []).join("；") || "duck_nav 檢查沒通過"}` };
      } else if (r.written) {
        const same = samePose(r.written, r.snapped?.pose ?? pose);
        this.saved = {
          ok: true,
          text: `已存。duck_nav 回讀到的充電座：${poseText(r.written)}` + (same ? "" : "（和檢查時的位置不一樣，請看地圖確認）"),
        };
      } else {
        this.saved = { ok: false, text: "duck_nav 回了成功，但沒有回讀到的位置：有沒有寫入不知道，請按「重新讀取」確認" };
      }
    } catch (err) {
      this.saved = { ok: false, text: `儲存失敗：${err instanceof Error ? err.message : String(err)}` };
    } finally {
      this.saving = false;
    }
    if (this.saved?.ok) {
      const note = this.saved;
      await this.load();
      this.saved = note;
    }
    this.renderAll();
  }

  // ------------------------------------------------------------ 畫面
  private renderAll(): void {
    this.gate.replaceChildren();
    if (!this.known) {
      this.gate.append(el("p", "note", "這個控制台伺服器是舊版，沒有「鴨子的家」。"));
      this.body.hidden = true;
      return;
    }
    if (!this.enabled) {
      this.gate.append(el("p", "note", this.offReason || "沒有設定地圖"));
      this.gate.append(el("p", "small muted", "要打開：控制台啟動時同時給 --nav-map（地圖檔）與 --nav-python（nav-venv 的 python），見控制台 README。"));
      this.body.hidden = true;
      return;
    }
    this.body.hidden = false;
    this.notes.replaceChildren();
    const L = this.loaded;
    if (this.fixture || L?.synthetic) this.notes.append(el("p", "note note-warn", "合成地圖（fixture）：不是任何真實住家的格局，只給預覽與測試用。"));
    if (L?.mock) this.notes.append(el("p", "note note-warn", "假的 duck_nav（mock）：沒有真的規則（不貼牆、不查禁區、不規劃），結果不代表鴨子會怎麼判斷。"));
    if (this.mission) this.notes.append(el("p", "note note-warn", "導航任務正在開車：可以看、可以檢查，不能儲存。先在「操控」按「停止導航」，或等任務結束。"));
    if (this.noToken) this.notes.append(el("p", "small muted", "這個控制台沒有 token：同一個網路裡的人也看得到、改得到這張地圖。"));
    if (this.loading) this.notes.append(el("p", "small", "讀取地圖中…"));
    if (this.loadError) this.notes.append(el("p", "note note-warn", `讀不到地圖：${this.loadError}`));
    const ready = !!L && !this.saving;
    for (const b of this.yawButtons) b.disabled = !ready;
    this.yawInput.disabled = !ready;
    this.fromCurrent.disabled = !ready;
    this.reload.disabled = this.loading || this.saving;
    const yawSrc = this.cand ?? L?.dock.pose;
    if (yawSrc && document.activeElement !== this.yawInput) this.yawInput.value = wrap180(deg(yawSrc[2])).toFixed(0);
    this.renderResult();
    const why = this.saveBlock();
    this.save.disabled = !!why;
    this.save.textContent = this.saving ? "儲存中…" : "儲存";
    this.saveWhy.textContent = why && this.cand ? `還不能存：${why}` : "";
    this.savedNote.hidden = !this.saved;
    if (this.saved) {
      this.savedNote.className = this.saved.ok ? "note" : "note note-warn";
      this.savedNote.textContent = this.saved.text;
    }
    this.legend.textContent =
      "灰點虛線＝目前存著的充電座 · 藍＝新的充電座（貼齊牆面後）· 方塊＝起點 · 菱形＝客廳目的地 · 紅＝禁區／樓梯 · 綠線＝門 · 紅字地點＝到不了";
  }

  private renderResult(): void {
    const L = this.loaded;
    this.result.replaceChildren();
    if (!L) return;
    const dl = el("dl", "kv");
    const row = (k: string, v: string) => dl.append(el("dt", undefined, k), el("dd", undefined, v));
    let routes: HomeRoute[] | undefined;
    if (!this.cand) {
      this.result.append(el("h3", undefined, "目前存著的"));
      row("充電座", poseText(L.dock.pose) + (L.dock.tag_id !== undefined ? ` · 標籤 ${L.dock.tag_id}` : ""));
      row("起點", poseText(L.staging));
      row("客廳目的地", poseText(L.living_goal));
      if (L.map_version) row("地圖版本", L.map_version);
      this.result.append(dl);
      routes = L.routes;
    } else {
      this.result.append(el("h3", undefined, "新的位置"));
      const c = this.check && this.check.seq === this.seq ? this.check.r : null;
      row("你放的", poseText(this.cand));
      row("貼齊牆面後", c?.snapped ? poseText(c.snapped.pose) + (c.snapped.wall ? ` · 貼 ${c.snapped.wall}` : "") : "—");
      row("起點", poseText(c?.staging));
      row("客廳目的地", poseText(c?.living_goal));
      this.result.append(dl);
      const status = el("p", "note");
      const err = this.checkError && this.checkError.seq === this.seq ? this.checkError.text : null;
      if (this.checking || (!c && !err)) status.textContent = "檢查中…";
      else if (err) {
        status.className = "note note-warn";
        status.textContent = `檢查失敗：${err}`;
      } else if (c?.pass) status.textContent = "檢查通過，可以儲存。";
      else {
        status.className = "note note-warn";
        status.textContent = `檢查沒通過：${(c?.reasons ?? []).join("；") || "duck_nav 沒有寫原因"}`;
      }
      this.result.append(status);
      routes = c?.routes;
    }
    if (routes?.length) {
      const table = el("table", "ptable");
      const head = el("tr");
      head.append(el("th", undefined, "目的地"), el("th", undefined, "通不通"), el("th", undefined, "原因"));
      table.appendChild(el("thead")).appendChild(head);
      const tb = el("tbody");
      for (const r of routes) {
        const tr = el("tr");
        const ok = el("td", r.ok ? undefined : "flag", r.ok ? "通" : "不通");
        tr.append(el("td", undefined, r.place), ok, el("td", "home-reason", r.reason ?? ""));
        tb.append(tr);
      }
      table.append(tb);
      const wrap = el("div", "table-wrap");
      wrap.append(table);
      this.result.append(wrap);
    }
  }

  // ------------------------------------------------------------ 地圖
  private view(): { s: number; ox: number; oy: number; b: Rect; w: number; h: number } | null {
    const L = this.loaded;
    if (!L) return null;
    const b = L.map.bounds;
    const w = this.canvas.clientWidth || 360;
    const bw = b[2] - b[0];
    const bh = b[3] - b[1];
    const pad = 10;
    const h = Math.min(Math.round((w - 2 * pad) * (bh / bw)) + 2 * pad, 560);
    const s = Math.min((w - 2 * pad) / bw, (h - 2 * pad) / bh);
    return { s, ox: (w - s * bw) / 2, oy: (h - s * bh) / 2, b, w, h };
  }

  private toPx(v: NonNullable<ReturnType<HomePanel["view"]>>, x: number, y: number): [number, number] {
    return [v.ox + (x - v.b[0]) * v.s, v.h - (v.oy + (y - v.b[1]) * v.s)];
  }

  private toMap(ev: PointerEvent): [number, number] | null {
    const v = this.view();
    if (!v) return null;
    const r = this.canvas.getBoundingClientRect();
    const px = ev.clientX - r.left;
    const py = ev.clientY - r.top;
    const x = (px - v.ox) / v.s + v.b[0];
    const y = (v.h - py - v.oy) / v.s + v.b[1];
    return [Math.min(Math.max(x, v.b[0]), v.b[2]), Math.min(Math.max(y, v.b[1]), v.b[3])];
  }

  private bindCanvas(): void {
    const c = this.canvas;
    const yaw = () => (this.cand ?? this.loaded?.dock.pose ?? [0, 0, 0])[2];
    c.addEventListener("pointerdown", (ev) => {
      if (!this.loaded || this.saving) return;
      const p = this.toMap(ev);
      if (!p) return;
      this.dragging = true;
      c.setPointerCapture(ev.pointerId);
      this.setCand([p[0], p[1], yaw()], false);
    });
    c.addEventListener("pointermove", (ev) => {
      if (!this.dragging) return;
      const p = this.toMap(ev);
      if (p) this.setCand([p[0], p[1], yaw()], false);
    });
    const end = () => {
      if (!this.dragging) return;
      this.dragging = false;
      if (this.cand) this.setCand(this.cand);
    };
    c.addEventListener("pointerup", end);
    c.addEventListener("pointercancel", end);
    c.addEventListener("keydown", (ev) => {
      if (!this.loaded || this.saving) return;
      const d: Record<string, [number, number]> = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, 1], ArrowDown: [0, -1] };
      const m = d[ev.key];
      if (!m) return;
      ev.preventDefault();
      const base = this.cand ?? this.loaded.dock.pose;
      this.setCand([base[0] + m[0] * NUDGE_M, base[1] + m[1] * NUDGE_M, base[2]]);
    });
  }

  private gridCanvas(L: HomeShow): HTMLCanvasElement | null {
    const g = L.map.grid;
    if (!g || g.encoding !== "rows-bottom-up" || g.rows.length !== g.height) return null;
    if (this.gridImage?.src === L) return this.gridImage.canvas;
    const off = document.createElement("canvas");
    off.width = g.width;
    off.height = g.height;
    const ctx = off.getContext("2d");
    if (!ctx) return null;
    const img = ctx.createImageData(g.width, g.height);
    const ink = this.color("--ink", "#1d2128");
    const [r, gg, b] = rgb(ink);
    for (let row = 0; row < g.height; row++) {
      const line = g.rows[row];
      const y = g.height - 1 - row; // rows-bottom-up：第 0 列在最下面
      for (let col = 0; col < g.width; col++) {
        const ch = line[col];
        if (ch === ".") continue;
        const i = (y * g.width + col) * 4;
        if (ch === "#") {
          img.data.set([r, gg, b, 190], i);
        } else {
          img.data.set([128, 128, 128, 80], i); // 其他字元（例如沒掃到）：灰
        }
      }
    }
    ctx.putImageData(img, 0, 0);
    this.gridImage = { src: L, canvas: off };
    return off;
  }

  private color(name: string, fallback: string): string {
    return getComputedStyle(this.root).getPropertyValue(name).trim() || fallback;
  }

  private draw(): void {
    const L = this.loaded;
    const v = this.view();
    const c = this.canvas;
    if (!L || !v || !this.visible) return;
    const dpr = window.devicePixelRatio || 1;
    c.style.height = `${v.h}px`;
    c.width = Math.round(v.w * dpr);
    c.height = Math.round(v.h * dpr);
    const ctx = c.getContext("2d");
    if (!ctx) return;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    const ink = this.color("--ink", "#1d2128");
    const muted = this.color("--muted", "#5c6370");
    const accent = this.color("--accent", "#1f6fb2");
    const okc = this.color("--ok", "#18a058");
    const danger = "#d33a3a";
    ctx.clearRect(0, 0, v.w, v.h);
    ctx.fillStyle = this.color("--soft", "#eef0f3");
    const [bx0, by0] = this.toPx(v, v.b[0], v.b[3]);
    ctx.fillRect(bx0, by0, (v.b[2] - v.b[0]) * v.s, (v.b[3] - v.b[1]) * v.s);
    const M = L.map;
    // 沒掃到的區域（矩形）
    for (const r of M.unknown ?? []) this.rect(ctx, v, r, "rgba(128,128,128,0.30)", null);
    // 柵格（牆、家具）
    const g = M.grid;
    const gc = this.gridCanvas(L);
    if (g && gc) {
      ctx.imageSmoothingEnabled = false;
      const [gx, gy] = this.toPx(v, g.origin[0], g.origin[1] + g.height * g.resolution_m);
      ctx.drawImage(gc, gx, gy, g.width * g.resolution_m * v.s, g.height * g.resolution_m * v.s);
    }
    // 房間
    ctx.font = "11px system-ui, sans-serif";
    for (const room of M.rooms) {
      this.rect(ctx, v, room.rect, null, muted, [3, 3]);
      const [tx, ty] = this.toPx(v, room.rect[0], room.rect[3]);
      ctx.fillStyle = muted;
      ctx.fillText(room.id, tx + 4, ty + 13);
    }
    // 禁區、樓梯
    for (const z of M.zones) {
      this.rect(ctx, v, z.rect, "rgba(211,58,58,0.22)", danger);
      const [tx, ty] = this.toPx(v, z.rect[0], z.rect[1]);
      ctx.fillStyle = danger;
      ctx.fillText(ZONE_ZH[z.kind] ?? z.kind, tx + 2, ty - 3);
    }
    // 門
    ctx.strokeStyle = okc;
    ctx.lineWidth = 4;
    for (const d of M.doors) {
      const h = d.width_m / 2;
      const [x0, y0] = d.axis === "x" ? [d.center[0] - h, d.center[1]] : [d.center[0], d.center[1] - h];
      const [x1, y1] = d.axis === "x" ? [d.center[0] + h, d.center[1]] : [d.center[0], d.center[1] + h];
      this.line(ctx, v, x0, y0, x1, y1);
    }
    // 地點（到不了的標紅）
    const c0 = this.cand && this.check?.seq === this.seq ? this.check.r : null;
    const routes = new Map((this.cand ? (c0?.routes ?? []) : (L.routes ?? [])).map((r) => [r.place, r]));
    for (const p of M.places) {
      if (p.id === "dock") continue;
      const [px, py] = this.toPx(v, p.pose[0], p.pose[1]);
      const bad = routes.get(p.id)?.ok === false;
      ctx.fillStyle = bad ? danger : ink;
      ctx.beginPath();
      ctx.arc(px, py, 3, 0, Math.PI * 2);
      ctx.fill();
      ctx.fillText(p.id, px + 5, py - 4);
    }
    // 目前的充電座（灰）與它的起點、客廳目的地（沒有候選時）
    this.dock(ctx, v, L.dock.pose, muted, true, "現在");
    if (!this.cand) {
      if (L.staging) this.marker(ctx, v, L.staging, muted, "square", "起點");
      if (L.living_goal) this.marker(ctx, v, L.living_goal, muted, "diamond", "客廳目的地");
      return;
    }
    // 候選：使用者放的（空心），貼齊牆面後（藍），起點、客廳目的地
    const snapped = c0?.snapped?.pose;
    this.dock(ctx, v, this.cand, accent, true, snapped ? "" : "新");
    if (snapped) {
      if (!samePose(snapped, this.cand)) {
        ctx.strokeStyle = accent;
        ctx.lineWidth = 1;
        ctx.setLineDash([4, 3]);
        this.line(ctx, v, this.cand[0], this.cand[1], snapped[0], snapped[1]);
        ctx.setLineDash([]);
      }
      this.dock(ctx, v, snapped, c0?.pass ? accent : danger, false, "新");
    }
    if (c0?.staging) this.marker(ctx, v, c0.staging, accent, "square", "起點");
    if (c0?.living_goal) this.marker(ctx, v, c0.living_goal, accent, "diamond", "客廳目的地");
  }

  private rect(ctx: CanvasRenderingContext2D, v: NonNullable<ReturnType<HomePanel["view"]>>, r: Rect, fill: string | null, stroke: string | null, dash: number[] = []): void {
    const [x, y] = this.toPx(v, r[0], r[3]);
    const w = (r[2] - r[0]) * v.s;
    const h = (r[3] - r[1]) * v.s;
    if (fill) {
      ctx.fillStyle = fill;
      ctx.fillRect(x, y, w, h);
    }
    if (stroke) {
      ctx.strokeStyle = stroke;
      ctx.lineWidth = 1;
      ctx.setLineDash(dash);
      ctx.strokeRect(x + 0.5, y + 0.5, w, h);
      ctx.setLineDash([]);
    }
  }

  private line(ctx: CanvasRenderingContext2D, v: NonNullable<ReturnType<HomePanel["view"]>>, x0: number, y0: number, x1: number, y1: number): void {
    const [a, b] = this.toPx(v, x0, y0);
    const [c, d] = this.toPx(v, x1, y1);
    ctx.beginPath();
    ctx.moveTo(a, b);
    ctx.lineTo(c, d);
    ctx.stroke();
  }

  /** 充電座：圓＋朝向箭頭。hollow＝空心虛線（目前的、或使用者放的還沒貼齊的） */
  private dock(ctx: CanvasRenderingContext2D, v: NonNullable<ReturnType<HomePanel["view"]>>, p: number[], color: string, hollow: boolean, label: string): void {
    const [x, y] = this.toPx(v, p[0], p[1]);
    const yaw = p[2] ?? 0;
    ctx.strokeStyle = color;
    ctx.fillStyle = color;
    ctx.lineWidth = 2;
    ctx.setLineDash(hollow ? [3, 2] : []);
    ctx.beginPath();
    ctx.arc(x, y, 7, 0, Math.PI * 2);
    if (hollow) ctx.stroke();
    else ctx.fill();
    ctx.setLineDash([]);
    const ex = x + Math.cos(yaw) * 20;
    const ey = y - Math.sin(yaw) * 20;
    ctx.beginPath();
    ctx.moveTo(x, y);
    ctx.lineTo(ex, ey);
    ctx.stroke();
    ctx.beginPath();
    ctx.moveTo(ex, ey);
    ctx.lineTo(ex - Math.cos(yaw - 0.5) * 7, ey + Math.sin(yaw - 0.5) * 7);
    ctx.lineTo(ex - Math.cos(yaw + 0.5) * 7, ey + Math.sin(yaw + 0.5) * 7);
    ctx.closePath();
    ctx.fill();
    if (label) ctx.fillText(label, x + 9, y + 15);
  }

  private marker(ctx: CanvasRenderingContext2D, v: NonNullable<ReturnType<HomePanel["view"]>>, p: number[], color: string, shape: "square" | "diamond", label: string): void {
    const [x, y] = this.toPx(v, p[0], p[1]);
    ctx.fillStyle = color;
    ctx.beginPath();
    if (shape === "square") ctx.rect(x - 4, y - 4, 8, 8);
    else {
      ctx.moveTo(x, y - 6);
      ctx.lineTo(x + 6, y);
      ctx.lineTo(x, y + 6);
      ctx.lineTo(x - 6, y);
      ctx.closePath();
    }
    ctx.fill();
    ctx.fillText(label, x + 8, y + 4);
  }
}

function rgb(css: string): [number, number, number] {
  const m = /^#([0-9a-f]{6})$/i.exec(css.trim());
  if (!m) return [40, 40, 40];
  const n = parseInt(m[1], 16);
  return [(n >> 16) & 255, (n >> 8) & 255, n & 255];
}
