// 拆腿版的「家」分頁：改鴨子的家（充電座）的位置與朝向（2026-12-20）。
// 使用者在 C 線提出（C 線轉述，原話）：「你讓我可以變更鴨子的家位置，一樣放到控制台網頁中」。
// 規則只有一份，在 duck_nav（C 線，介面見共用筆記 C-homebase-interface-2026-12-20.md、ADR-0028 §2.7）：
// 貼齊牆面、推出起點與家附近的目的地（home_spot）、禁區、規劃通不通、寫入與讀回比對。
// 這個頁面不重寫規則，只做：畫地圖、讓使用者點／拖曳放充電座並選朝向、把 duck_nav 回的結果照實顯示。
// - 地圖只在打開這個分頁時向控制台要（POST api/homebase {op:"show"}），不進建置出來的 HTML。
// - 放好位置或改朝向就送 check（伺服器走常駐的 serve）；拖曳時最多每 0.3 s 送一筆、一次只有一筆在路上、只送最新的位置。
// - 最新一次 check 通過、而且導航沒在開車，才能按「儲存」（set）。duck_nav 寫完讀回比對一致才回 written；
//   頁面再重新讀一次地圖，確認讀到的鴨子的家和存的一樣。失敗照實寫。
// - 導航任務在開車時伺服器也會擋（控制台問 duckd，set 時 duck_nav 自己再問一次），頁面先把按鈕關掉並說明。
// 2026-12-20 起同一張地圖多一個模式「點地圖出發」（go_panel.ts，ADR-0030）：伺服器有打開才出現切換。
import { GoPanel, type GoCall } from "./go_panel";
import { MapLabels, PRIO } from "./map_labels";
import type { ConsoleState, HomeCheck, HomeMsg, HomeReply, HomeShow, Rect } from "./types";

export type HomeCall = <T>(body: Record<string, unknown>) => Promise<HomeReply<T>>;

/** 拖曳時兩筆 check 最少隔多久（C 線建議：最多每 0.3 s 一筆） */
const CHECK_GAP_MS = 300;
const NUDGE_M = 0.05;
const YAWS: { deg: number; zh: string }[] = [
  { deg: 0, zh: "→ 朝右" },
  { deg: 90, zh: "↑ 朝上" },
  { deg: 180, zh: "← 朝左" },
  { deg: -90, zh: "↓ 朝下" },
];
const DANGER = "#d33a3a";

function el<K extends keyof HTMLElementTagNameMap>(tag: K, cls?: string, text?: string): HTMLElementTagNameMap[K] {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text !== undefined) e.textContent = text;
  return e;
}

const deg = (rad: number) => (rad * 180) / Math.PI;
const rad = (d: number) => (d * Math.PI) / 180;
export function wrap180(d: number): number {
  const w = ((((d + 180) % 360) + 360) % 360) - 180;
  return w === -180 ? 180 : Object.is(w, -0) ? 0 : w; // (-180, 180]
}
export function poseText(p: number[] | null | undefined): string {
  if (!p || p.length < 2) return "—";
  const xy = `(${p[0].toFixed(2)}, ${p[1].toFixed(2)}) m`;
  return p.length >= 3 && Number.isFinite(p[2]) ? `${xy} · 面向 ${wrap180(deg(p[2])).toFixed(0)}°` : xy;
}
const samePose = (a: number[] | null | undefined, b: number[] | null | undefined) =>
  !!a && !!b && a.length >= 3 && b.length >= 3 && a.slice(0, 3).every((v, i) => Math.abs(v - b[i]) < 1e-3);

/** 使用者放的點；yaw null＝自動（duck_nav 背最近的牆） */
interface Cand {
  x: number;
  y: number;
  yaw: number | null;
}
type View = { s: number; ox: number; oy: number; b: Rect; w: number; h: number };

export class HomePanel {
  private visible = false;
  private enabled = false;
  private known = false;
  private fixture = false;
  private offReason = "";
  private mission = false;
  private noToken = false;
  private loaded: HomeShow | null = null;
  /** 目前存著的家再 check 一次的結果（每個地點到不到得了；show 不含） */
  private current: HomeCheck | null = null;
  private loading = false;
  private loadError: string | null = null;
  private cand: Cand | null = null;
  /** 朝向模式：null＝自動；數字＝度 */
  private yawMode: number | null = null;
  private seq = 0;
  private check: { seq: number; r: HomeCheck } | null = null;
  private checkError: { seq: number; text: string } | null = null;
  private checking = false;
  private lastSent = 0;
  private pumpTimer = 0;
  private saving = false;
  private saved: { ok: boolean; text: string } | null = null;
  private dragging = false;
  private gridImage: { src: HomeShow; canvas: HTMLCanvasElement } | null = null;
  /** 地圖上在做什麼：改鴨子的家，或點地圖出發 */
  private mode: "home" | "go" = "home";
  private goEnabled = false;
  private readonly go: GoPanel | null;
  private readonly homeOnly: HTMLElement[] = [];
  private readonly labels = new MapLabels();
  /** 放大地圖：整個分頁內容蓋在頁面上（頂列與緊急停止照樣看得到） */
  private expanded = false;
  private readonly expandBtn = el("button", "btn mini", "放大地圖");
  private readonly modeRow = el("div", "row-actions home-mode");
  private readonly modeHome = el("button", "btn mini", "改鴨子的家");
  private readonly modeGo = el("button", "btn mini", "點地圖出發");
  // 元素
  private readonly gate = el("div");
  private readonly body = el("div", "home-body");
  private readonly notes = el("div");
  private readonly canvas = el("canvas", "home-map");
  private readonly legend = el("p", "small muted home-legend");
  private readonly autoBtn = el("button", "btn mini", "自動（背對最近的牆）");
  private readonly yawButtons: HTMLButtonElement[] = [];
  private readonly yawInput = el("input");
  private readonly fromCurrent = el("button", "btn", "從目前的家開始");
  private readonly reload = el("button", "btn", "重新讀取");
  private readonly result = el("div", "home-result");
  private readonly save = el("button", "btn primary", "儲存");
  private readonly saveWhy = el("p", "small muted");
  private readonly savedNote = el("p", "note");

  constructor(
    private readonly root: HTMLElement,
    private readonly call: HomeCall,
    goCall?: GoCall,
  ) {
    this.go = goCall
      ? new GoPanel(goCall, { redraw: () => this.draw(), hasMap: () => !!this.loaded })
      : null;
    for (const b of [this.modeHome, this.modeGo]) b.type = "button";
    this.modeHome.addEventListener("click", () => this.setMode("home"));
    this.modeGo.addEventListener("click", () => this.setMode("go"));
    this.modeRow.append(el("span", "small", "地圖上要做的事："), this.modeHome, this.modeGo);
    this.expandBtn.type = "button";
    // Esc 在控制台只有「緊急停止」一個意思（main.ts），放大時也一樣；縮回只用這個按鈕（整合線 #292 審查）
    this.expandBtn.title = "地圖放大到整個畫面寬（頂列與緊急停止照樣看得到）；再按一次縮回";
    this.expandBtn.addEventListener("click", () => this.setExpanded(!this.expanded));
    const intro = el("p", "small muted");
    intro.textContent =
      "在地圖上靠牆的地方點一下或拖曳，放鴨子的家（充電座）。朝向是鴨子停好時面向的方向，預設自動背對最近的牆。貼齊牆面、推出起點與家附近的目的地、每個地點到不到得了，都由鴨子上的導航程式（duck_nav）判斷，這裡照它回的結果顯示。檢查通過才能儲存。";
    const yawRow = el("div", "row-actions home-yaw");
    yawRow.append(el("span", "small", "鴨子停好時面向"));
    this.autoBtn.type = "button";
    this.autoBtn.addEventListener("click", () => this.setYawMode(null));
    yawRow.append(this.autoBtn);
    for (const y of YAWS) {
      const b = el("button", "btn mini", y.zh);
      b.type = "button";
      b.title = `地圖上 ${y.deg}°（0° 朝右、90° 朝上）`;
      b.addEventListener("click", () => this.setYawMode(y.deg));
      this.yawButtons.push(b);
      yawRow.append(b);
    }
    this.yawInput.type = "number";
    this.yawInput.step = "5";
    this.yawInput.min = "-180";
    this.yawInput.max = "180";
    this.yawInput.className = "home-yaw-input";
    this.yawInput.setAttribute("aria-label", "鴨子停好時面向（度，0° 朝右、90° 朝上；空白＝自動）");
    this.yawInput.placeholder = "自動";
    this.yawInput.addEventListener("change", () => {
      const raw = this.yawInput.value.trim();
      const v = Number(raw);
      this.setYawMode(raw === "" ? null : Number.isFinite(v) ? v : this.yawMode);
    });
    yawRow.append(this.yawInput, el("span", "small muted", "°"));
    const actions = el("div", "row-actions");
    for (const b of [this.fromCurrent, this.reload, this.save]) b.type = "button";
    this.fromCurrent.title = "把候選位置設成目前存著的鴨子的家，再從那裡改";
    this.fromCurrent.addEventListener("click", () => {
      const h = this.loaded?.home;
      if (!h) return;
      this.yawMode = wrap180(deg(h.dock_wall[2]));
      this.setCand({ x: h.dock_wall[0], y: h.dock_wall[1], yaw: h.dock_wall[2] });
    });
    this.reload.addEventListener("click", () => void this.load());
    this.save.addEventListener("click", () => void this.doSave());
    actions.append(this.fromCurrent, this.reload);
    const saveRow = el("div", "row-actions");
    saveRow.append(this.save);
    this.canvas.tabIndex = 0;
    this.canvas.setAttribute("role", "img");
    this.canvas.setAttribute("aria-label", "地圖：點一下放鴨子的家，方向鍵微調位置");
    this.bindCanvas();
    this.savedNote.hidden = true;
    this.homeOnly.push(intro, yawRow, actions, this.result, saveRow, this.saveWhy, this.savedNote);
    if (this.go) document.body.append(this.go.runBox); // 停止列放在分頁外：任務進行中拆腿版每個分頁都看得到
    const mapBar = el("div", "row-actions home-mapbar");
    mapBar.append(this.expandBtn);
    this.body.append(this.modeRow, this.notes, intro, mapBar, this.canvas, this.legend, yawRow, actions, this.result, saveRow, this.saveWhy, this.savedNote);
    if (this.go) this.body.append(this.go.box);
    this.body.hidden = true;
    this.root.append(this.gate, this.body);
    window.addEventListener("resize", () => {
      if (this.expanded) this.placeExpanded();
      this.draw();
    });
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
    this.goEnabled = !!this.go && !!s.navgo?.enabled;
    if (!this.goEnabled && this.mode === "go") this.setMode("home");
    else if (s.navgo?.running && this.mode === "home") this.setMode("go"); // 任務在跑（例如重新整理頁面）：直接顯示任務與停止鈕
    this.go?.render(s);
    if (this.expanded) this.placeExpanded(); // 緊急停止橫幅出現或消失時跟著讓位
    if (this.visible && this.enabled && !this.loaded && !this.loading && !this.loadError) void this.load();
    this.renderAll();
  }

  /** 分頁切換（main.ts 呼叫）：打開時才讀地圖，每次打開都重新讀。 */
  setVisible(on: boolean): void {
    const was = this.visible;
    this.visible = on;
    this.go?.setActive(on && this.mode === "go");
    if (!on && this.expanded) this.setExpanded(false);
    if (on && !was && this.enabled) void this.load();
    if (on) requestAnimationFrame(() => this.draw());
  }

  /** 放大地圖：分頁內容改成蓋在頁面上、從頂列下面開始（緊急停止與頂列照樣看得到），畫布跟著變寬變高 */
  private setExpanded(on: boolean): void {
    this.expanded = on;
    this.body.classList.toggle("expanded", on);
    this.expandBtn.textContent = on ? "縮回地圖" : "放大地圖";
    this.expandBtn.setAttribute("aria-pressed", String(on));
    if (on) this.placeExpanded();
    else this.body.style.top = "";
    requestAnimationFrame(() => this.draw());
  }

  /** 放大時從頂列下面開始；緊急停止、警示橫幅（在頂列正下方）出現時也讓開，不蓋住「解除緊急停止」 */
  private placeExpanded(): void {
    let top = (document.querySelector(".console-top") as HTMLElement | null)?.getBoundingClientRect().bottom ?? 0;
    document.querySelectorAll<HTMLElement>(".estop-bar, .alarm-bar").forEach((e) => {
      if (e.hidden) return;
      const r = e.getBoundingClientRect();
      if (r.height > 0 && r.top <= top + 1) top = Math.max(top, r.bottom);
    });
    const px = `${Math.round(top)}px`;
    if (this.body.style.top !== px) this.body.style.top = px;
  }

  private setMode(m: "home" | "go"): void {
    if (m === "go" && !this.goEnabled) return;
    this.mode = m;
    this.go?.setActive(this.visible && m === "go");
    this.renderAll();
    this.draw();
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
      this.current = null;
      this.cand = null;
      this.check = null;
      this.checkError = null;
      this.seq++;
      // show 不含每個地點到不到得了：拿目前的家再 check 一次（C 線：結果會一樣）
      const h = r.result.home;
      if (h) {
        try {
          this.current = (await this.call<HomeCheck>({ op: "check", at: h.dock_wall })).result;
        } catch {
          this.current = null; // 只是少了「到不到得了」，地圖照畫
        }
      }
    } catch (err) {
      this.loadError = err instanceof Error ? err.message : String(err);
    } finally {
      this.loading = false;
      this.renderAll();
      this.draw();
    }
  }

  private setCand(c: Cand): void {
    this.cand = { x: c.x, y: c.y, yaw: c.yaw === null ? null : rad(wrap180(deg(c.yaw))) };
    this.seq++;
    this.saved = null;
    this.pump();
    this.renderAll();
    this.draw();
  }

  private setYawMode(d: number | null): void {
    this.yawMode = d === null ? null : wrap180(d);
    const h = this.loaded?.home?.dock_wall;
    const base = this.cand ?? (h ? { x: h[0], y: h[1] } : null);
    if (!base) {
      this.renderAll();
      return;
    }
    this.setCand({ x: base.x, y: base.y, yaw: this.yawMode === null ? null : rad(this.yawMode) });
  }

  /** 送 check：一次只有一筆在路上、兩筆至少隔 CHECK_GAP_MS、只送最新的位置。 */
  private pump(): void {
    window.clearTimeout(this.pumpTimer);
    if (!this.cand || this.checking || this.check?.seq === this.seq || this.checkError?.seq === this.seq) return;
    const wait = this.lastSent + CHECK_GAP_MS - performance.now();
    if (wait > 0) {
      this.pumpTimer = window.setTimeout(() => this.pump(), wait);
      return;
    }
    void this.doCheck(this.seq);
  }

  private async doCheck(seq: number): Promise<void> {
    const c = this.cand;
    if (!c) return;
    this.checking = true;
    this.lastSent = performance.now();
    this.renderAll();
    try {
      const r = await this.call<HomeCheck>({ op: "check", at: c.yaw === null ? [c.x, c.y] : [c.x, c.y, c.yaw] });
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
      this.pump(); // 等待中位置又變了：送最新的
    }
  }

  private latest(): HomeCheck | null {
    return this.cand && this.check?.seq === this.seq ? this.check.r : null;
  }

  private saveBlock(): string | null {
    if (!this.enabled) return "功能關著";
    if (!this.loaded) return "地圖還沒讀到";
    if (this.saving) return "儲存中…";
    if (!this.cand) return "先在地圖上放一個新的位置";
    if (this.mission) return "導航任務正在開車：先在「操控」按「停止導航」，或等任務結束";
    const r = this.latest();
    if (this.dragging || this.checking || !r) return "檢查中…";
    if (!r.ok) return "檢查沒通過（原因見上面）";
    return null;
  }

  private async doSave(): Promise<void> {
    const c = this.cand;
    if (this.saveBlock() || !c) return;
    this.saving = true;
    this.saved = null;
    this.renderAll();
    let wrote: HomeCheck | null = null;
    try {
      const r = (await this.call<HomeCheck>({ op: "set", at: c.yaw === null ? [c.x, c.y] : [c.x, c.y, c.yaw] })).result;
      if (r.written) {
        wrote = r;
        this.saved = {
          ok: true,
          text: `已存（duck_nav 寫完讀回比對一致）${r.changed === false ? "；位置和原本一樣" : ""}。鴨子的家：${poseText(r.dock_wall)}。`,
        };
      } else {
        const why = [...(r.errors ?? []), ...(r.warnings ?? [])].map((m) => m.message).join("；");
        this.saved = { ok: false, text: `沒有存：${why || "duck_nav 沒有寫入，也沒寫原因"}` };
      }
    } catch (err) {
      this.saved = { ok: false, text: `儲存失敗：${err instanceof Error ? err.message : String(err)}` };
    } finally {
      this.saving = false;
    }
    if (wrote) {
      const note = this.saved!;
      await this.load();
      const back = this.loaded?.home?.dock_wall;
      this.saved =
        back && samePose(back, wrote.dock_wall)
          ? { ok: true, text: `${note.text}重新讀取確認：一致。` }
          : {
              ok: false,
              text: `${note.text}但重新讀取時${this.loadError ? `讀不到地圖（${this.loadError}）` : `讀到的是 ${poseText(back)}`}，請再按「重新讀取」確認。`,
            };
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
    const go = this.mode === "go" && !!this.go;
    this.modeRow.hidden = !this.goEnabled;
    this.modeHome.setAttribute("aria-pressed", String(!go));
    this.modeGo.setAttribute("aria-pressed", String(go));
    this.modeHome.disabled = !!this.go?.running(); // 任務進行中留在出發模式，停止鈕才一直看得到
    for (const e of this.homeOnly) e.hidden = go;
    if (this.go) this.go.box.hidden = !go;
    this.canvas.setAttribute("aria-label", go ? "地圖：點一下選目的地，按住拖出到達後的方向，方向鍵微調" : "地圖：點一下放鴨子的家，方向鍵微調位置");
    this.notes.replaceChildren();
    const L = this.loaded;
    if (this.fixture || L?.geometry.synthetic) this.notes.append(el("p", "note note-warn", "合成地圖（fixture）：不是任何真實住家的格局，只給預覽與測試用。"));
    if (L?.mock) this.notes.append(el("p", "note note-warn", "假的 duck_nav（mock）：沒有真的規則（不貼牆、不查禁區、不規劃），結果不代表鴨子會怎麼判斷。"));
    if (this.mission && !go) this.notes.append(el("p", "note note-warn", "導航任務正在開車：可以看、可以檢查，不能儲存。先在「操控」按「停止導航」，或等任務結束。"));
    if (L?.mock && go) this.notes.append(el("p", "note note-warn", "假的導航程式（mock）：結果不代表鴨子會怎麼判斷。"));
    for (const w of L?.warnings ?? []) this.notes.append(el("p", "note note-warn", w.message));
    if (this.noToken) this.notes.append(el("p", "small muted", "這個控制台沒有 token：同一個網路裡的人也看得到、改得到這張地圖。"));
    if (this.loading) this.notes.append(el("p", "small", "讀取地圖中…"));
    if (this.loadError) this.notes.append(el("p", "note note-warn", `讀不到地圖：${this.loadError}`));
    const ready = !!L && !this.saving;
    this.autoBtn.disabled = !ready;
    this.autoBtn.setAttribute("aria-pressed", String(this.yawMode === null));
    YAWS.forEach((y, i) => {
      this.yawButtons[i].disabled = !ready;
      this.yawButtons[i].setAttribute("aria-pressed", String(this.yawMode === y.deg));
    });
    this.yawInput.disabled = !ready;
    if (document.activeElement !== this.yawInput) this.yawInput.value = this.yawMode === null ? "" : this.yawMode.toFixed(0);
    this.fromCurrent.disabled = !ready || !L?.home;
    this.reload.disabled = this.loading || this.saving;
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
    if (go && this.go) {
      this.legend.textContent = this.go.legend();
      return;
    }
    this.legend.textContent =
      "灰色虛線＝目前存著的家 · 藍＝新的家（充電座佔地與面向）· 小圈＝你點的位置 · 方塊＝起點 · 菱形＝家附近的目的地 · 紅＝禁區／樓梯 · 灰塊＝沒掃到 · 綠線＝門 · 紅字地點＝到不了";
  }

  private renderResult(): void {
    const L = this.loaded;
    this.result.replaceChildren();
    if (!L) return;
    const dl = el("dl", "kv");
    const row = (k: string, v: string) => dl.append(el("dt", undefined, k), el("dd", undefined, v));
    let r: HomeCheck | null;
    if (!this.cand) {
      this.result.append(el("h3", undefined, "目前存著的家"));
      const h = L.home;
      if (!h) {
        row("鴨子的家", "還沒放過（導航用地圖本身的起點）");
      } else {
        row("充電座（貼牆點）", poseText(h.dock_wall));
        row("起點", poseText(h.start));
        row("家附近的目的地", samePose(h.home_spot, h.start) ? "同起點" : poseText(h.home_spot));
        if (h.updated_at) row("存的時間", h.updated_at);
      }
      if (L.geometry.map_version) row("地圖版本", L.geometry.map_version);
      this.result.append(dl);
      r = this.current;
    } else {
      this.result.append(el("h3", undefined, "新的位置"));
      r = this.latest();
      const face = this.cand.yaw === null ? "面向自動" : `面向 ${wrap180(deg(this.cand.yaw)).toFixed(0)}°`;
      row("你點的", `${poseText([this.cand.x, this.cand.y])} · ${face}`);
      row("充電座（貼牆點）", poseText(r?.dock_wall));
      row("起點", poseText(r?.start));
      row("家附近的目的地", r?.home_spot && samePose(r.home_spot, r.start) ? "同起點" : poseText(r?.home_spot));
      this.result.append(dl);
      const status = el("div", "note");
      const err = this.checkError && this.checkError.seq === this.seq ? this.checkError.text : null;
      const general = (r?.errors ?? []).filter((m) => m.code !== "unreachable");
      if (err) {
        status.className = "note note-warn";
        status.textContent = `檢查失敗：${err}`;
      } else if (!r) status.textContent = "檢查中…";
      else if (r.ok) status.textContent = "檢查通過，可以儲存。";
      else {
        status.className = "note note-warn";
        const n = (r.errors ?? []).length - general.length;
        status.textContent = "檢查沒通過：" + [...general.map((m) => m.message), ...(n ? [`${n} 個地點到不了（見下表）`] : [])].join("；");
      }
      this.result.append(status);
      for (const w of r?.warnings ?? []) this.result.append(el("p", "note note-warn", w.message));
    }
    const ids = Object.keys(r?.reachable ?? {});
    if (r && ids.length) {
      const why = new Map<string, HomeMsg>();
      for (const m of r.errors ?? []) if (m.code === "unreachable" && m.detail?.place) why.set(String(m.detail.place), m);
      const table = el("table", "ptable");
      const head = el("tr");
      head.append(el("th", undefined, "地點"), el("th", undefined, "從起點到得了嗎"), el("th", undefined, "原因"));
      table.appendChild(el("thead")).appendChild(head);
      const tb = el("tbody");
      for (const id of ids) {
        const ok = r.reachable[id];
        const tr = el("tr");
        tr.append(
          el("td", undefined, id),
          el("td", ok ? undefined : "flag", ok ? "到得了" : "到不了"),
          el("td", "home-reason", ok ? "" : (why.get(id)?.message ?? "")),
        );
        tb.append(tr);
      }
      table.append(tb);
      const wrap = el("div", "table-wrap");
      wrap.append(table);
      this.result.append(wrap);
    }
  }

  // ------------------------------------------------------------ 地圖
  private view(): View | null {
    const L = this.loaded;
    if (!L) return null;
    const b = L.geometry.bounds;
    const w = this.canvas.clientWidth || 360;
    const bw = b[2] - b[0];
    const bh = b[3] - b[1];
    const pad = 10;
    const cap = this.expanded ? Math.max(560, window.innerHeight - 180) : 560;
    const h = Math.min(Math.round((w - 2 * pad) * (bh / bw)) + 2 * pad, cap);
    const s = Math.min((w - 2 * pad) / bw, (h - 2 * pad) / bh);
    return { s, ox: (w - s * bw) / 2, oy: (h - s * bh) / 2, b, w, h };
  }

  private toPx(v: View, x: number, y: number): [number, number] {
    return [v.ox + (x - v.b[0]) * v.s, v.h - (v.oy + (y - v.b[1]) * v.s)];
  }

  private toMap(ev: PointerEvent): [number, number] | null {
    const v = this.view();
    if (!v) return null;
    const r = this.canvas.getBoundingClientRect();
    const x = (ev.clientX - r.left - v.ox) / v.s + v.b[0];
    const y = (v.h - (ev.clientY - r.top) - v.oy) / v.s + v.b[1];
    return [Math.min(Math.max(x, v.b[0]), v.b[2]), Math.min(Math.max(y, v.b[1]), v.b[3])];
  }

  private bindCanvas(): void {
    const c = this.canvas;
    const yaw = () => (this.yawMode === null ? null : rad(this.yawMode));
    c.addEventListener("pointerdown", (ev) => {
      if (!this.loaded || this.saving) return;
      const p = this.toMap(ev);
      if (!p) return;
      if (this.mode === "go" && this.go) {
        c.setPointerCapture(ev.pointerId);
        this.go.pointerDown(p[0], p[1], this.view()?.s ?? 1);
        return;
      }
      this.dragging = true;
      c.setPointerCapture(ev.pointerId);
      this.setCand({ x: p[0], y: p[1], yaw: yaw() });
    });
    c.addEventListener("pointermove", (ev) => {
      if (this.mode === "go" && this.go) {
        const p = this.toMap(ev);
        if (p) this.go.pointerMove(p[0], p[1]);
        return;
      }
      if (!this.dragging) return;
      const p = this.toMap(ev);
      if (p) this.setCand({ x: p[0], y: p[1], yaw: yaw() });
    });
    const end = () => {
      if (this.mode === "go") this.go?.pointerUp();
      if (!this.dragging) return;
      this.dragging = false;
      this.renderAll();
    };
    c.addEventListener("pointerup", end);
    c.addEventListener("pointercancel", end);
    c.addEventListener("keydown", (ev) => {
      if (!this.loaded || this.saving) return;
      const d: Record<string, [number, number]> = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, 1], ArrowDown: [0, -1] };
      const m = d[ev.key];
      if (!m) return;
      ev.preventDefault();
      if (this.mode === "go") {
        this.go?.nudge(m[0], m[1]);
        return;
      }
      const h = this.loaded.home?.dock_wall;
      const base = this.cand ?? (h ? { x: h[0], y: h[1] } : null);
      if (base) this.setCand({ x: base.x + m[0] * NUDGE_M, y: base.y + m[1] * NUDGE_M, yaw: yaw() });
    });
  }

  private gridCanvas(L: HomeShow): HTMLCanvasElement | null {
    const g = L.geometry.grid;
    if (!g || g.encoding !== "rows-bottom-up" || g.rows.length !== g.height) return null;
    if (this.gridImage?.src === L) return this.gridImage.canvas;
    const off = document.createElement("canvas");
    off.width = g.width;
    off.height = g.height;
    const ctx = off.getContext("2d");
    if (!ctx) return null;
    const img = ctx.createImageData(g.width, g.height);
    const [r, gg, b] = rgb(this.color("--ink", "#1d2128"));
    for (let row = 0; row < g.height; row++) {
      const line = g.rows[row];
      const y = g.height - 1 - row; // rows-bottom-up：第 0 列在最下面
      for (let col = 0; col < g.width; col++) {
        const ch = line[col];
        if (ch === ".") continue;
        img.data.set(ch === "#" ? [r, gg, b, 190] : [128, 128, 128, 80], (y * g.width + col) * 4);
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
    const v = this.view();
    const c = this.canvas;
    if (!this.loaded || !v || !this.visible) return;
    const dpr = window.devicePixelRatio || 1;
    c.style.height = `${v.h}px`;
    c.width = Math.round(v.w * dpr);
    c.height = Math.round(v.h * dpr);
    const ctx = c.getContext("2d");
    if (!ctx) return;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    this.labels.reset();
    ctx.clearRect(0, 0, v.w, v.h);
    try {
      this.drawMap(ctx, v);
    } finally {
      this.labels.flush(ctx, v.w, v.h); // 標籤最後照重要程度放，疊在一起時換位置或不畫次要的
    }
  }

  private drawMap(ctx: CanvasRenderingContext2D, v: View): void {
    const L = this.loaded!;
    const ink = this.color("--ink", "#1d2128");
    const muted = this.color("--muted", "#5c6370");
    const accent = this.color("--accent", "#1f6fb2");
    const okc = this.color("--ok", "#18a058");
    ctx.fillStyle = this.color("--soft", "#eef0f3");
    const [bx0, by0] = this.toPx(v, v.b[0], v.b[3]);
    ctx.fillRect(bx0, by0, (v.b[2] - v.b[0]) * v.s, (v.b[3] - v.b[1]) * v.s);
    const G = L.geometry;
    const g = G.grid;
    const gc = this.gridCanvas(L);
    if (g && gc) {
      ctx.imageSmoothingEnabled = false;
      const [gx, gy] = this.toPx(v, g.origin[0], g.origin[1] + g.height * g.resolution_m);
      ctx.drawImage(gc, gx, gy, g.width * g.resolution_m * v.s, g.height * g.resolution_m * v.s);
    }
    ctx.font = `${this.expanded ? 13 : 11}px system-ui, sans-serif`;
    for (const room of G.rooms) {
      this.rect(ctx, v, room.rect, null, muted, [3, 3]);
      const [tx, ty] = this.toPx(v, room.rect[0], room.rect[3]);
      this.labels.add(room.id, tx + 4, ty + 15, muted, PRIO.low, { fixed: true });
    }
    for (const z of G.zones) {
      const unknown = z.id.startsWith("unknown_");
      this.rect(ctx, v, z.rect, unknown ? "rgba(128,128,128,0.45)" : "rgba(211,58,58,0.22)", unknown ? muted : DANGER);
      const [tx, ty] = this.toPx(v, z.rect[0], z.rect[1]);
      this.labels.add(unknown ? "沒掃到" : z.kind === "stairs" ? "樓梯" : z.kind === "no_go" ? "禁區" : z.kind, tx + 2, ty - 3, unknown ? muted : DANGER, unknown ? PRIO.low : PRIO.normal, { fixed: true });
    }
    ctx.strokeStyle = okc;
    ctx.lineWidth = 4;
    for (const d of G.doors) {
      const h = d.width_m / 2;
      if (d.axis === "x") this.line(ctx, v, d.center[0] - h, d.center[1], d.center[0] + h, d.center[1]);
      else this.line(ctx, v, d.center[0], d.center[1] - h, d.center[0], d.center[1] + h);
    }
    const go = this.mode === "go" && !!this.go;
    const r = this.cand && !go ? this.latest() : this.current;
    for (const p of G.places) {
      if (p.id === "dock") continue;
      const [px, py] = this.toPx(v, p.pose[0], p.pose[1]);
      ctx.fillStyle = r?.reachable[p.id] === false ? DANGER : ink;
      ctx.beginPath();
      ctx.arc(px, py, 3, 0, Math.PI * 2);
      ctx.fill();
      this.labels.block(px, py, 3);
      this.labels.add(p.id, px, py, r?.reachable[p.id] === false ? DANGER : ink, PRIO.normal, { gap: 4 });
    }
    // 目前存著的家（灰、虛線）
    const h = L.home;
    if (h) {
      this.dock(ctx, v, h.dock_wall, h.dock_outline, muted, true, "現在的家");
      if (!this.cand && !go) {
        this.marker(ctx, v, h.start, muted, "square", samePose(h.home_spot, h.start) ? "起點＝家附近的目的地" : "起點");
        if (!samePose(h.home_spot, h.start)) this.marker(ctx, v, h.home_spot, muted, "diamond", "家附近的目的地");
      }
    }
    if (go) {
      this.go!.draw(ctx, (x, y) => this.toPx(v, x, y), v.s, { ink, muted, accent, ok: okc, danger: DANGER }, this.labels);
      return;
    }
    if (!this.cand) return;
    // 新的：你點的（小圈）、充電座佔地與面向、起點、家附近的目的地
    const [cx, cy] = this.toPx(v, this.cand.x, this.cand.y);
    const col = r && !r.ok ? DANGER : accent;
    ctx.strokeStyle = col;
    ctx.lineWidth = 1.5;
    ctx.beginPath();
    ctx.arc(cx, cy, 5, 0, Math.PI * 2);
    ctx.stroke();
    if (r?.dock_wall) {
      ctx.setLineDash([4, 3]);
      ctx.lineWidth = 1;
      this.line(ctx, v, this.cand.x, this.cand.y, r.dock_wall[0], r.dock_wall[1]);
      ctx.setLineDash([]);
      this.dock(ctx, v, r.dock_wall, r.dock_outline, col, false, "新的家");
    }
    if (r?.start) this.marker(ctx, v, r.start, col, "square", r.home_spot && samePose(r.home_spot, r.start) ? "起點＝家附近的目的地" : "起點");
    if (r?.home_spot && !samePose(r.home_spot, r.start)) this.marker(ctx, v, r.home_spot, col, "diamond", "家附近的目的地");
  }

  private rect(ctx: CanvasRenderingContext2D, v: View, r: Rect, fill: string | null, stroke: string | null, dash: number[] = []): void {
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

  private line(ctx: CanvasRenderingContext2D, v: View, x0: number, y0: number, x1: number, y1: number): void {
    const [a, b] = this.toPx(v, x0, y0);
    const [c, d] = this.toPx(v, x1, y1);
    ctx.beginPath();
    ctx.moveTo(a, b);
    ctx.lineTo(c, d);
    ctx.stroke();
  }

  /** 充電座：佔地四角（duck_nav 給的）＋從貼牆點往面向畫箭頭。dashed＝目前存著的 */
  private dock(ctx: CanvasRenderingContext2D, v: View, wall: number[], outline: number[][] | undefined, color: string, dashed: boolean, label: string): void {
    ctx.strokeStyle = color;
    ctx.fillStyle = color;
    ctx.lineWidth = 2;
    ctx.setLineDash(dashed ? [3, 2] : []);
    if (outline && outline.length >= 3) {
      ctx.beginPath();
      outline.forEach((p, i) => {
        const [x, y] = this.toPx(v, p[0], p[1]);
        if (i === 0) ctx.moveTo(x, y);
        else ctx.lineTo(x, y);
      });
      ctx.closePath();
      if (!dashed) {
        ctx.globalAlpha = 0.35;
        ctx.fill();
        ctx.globalAlpha = 1;
      }
      ctx.stroke();
    }
    ctx.setLineDash([]);
    const [x, y] = this.toPx(v, wall[0], wall[1]);
    const yaw = wall[2] ?? 0;
    const ex = x + Math.cos(yaw) * 22;
    const ey = y - Math.sin(yaw) * 22;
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
    this.labels.add(label, x, y, color, PRIO.high, { gap: 8 });
  }

  private marker(ctx: CanvasRenderingContext2D, v: View, p: number[], color: string, shape: "square" | "diamond", label: string): void {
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
    this.labels.block(x, y, 6);
    this.labels.add(label, x, y, color, PRIO.high);
  }
}

function rgb(css: string): [number, number, number] {
  const m = /^#([0-9a-f]{6})$/i.exec(css.trim());
  if (!m) return [40, 40, 40];
  const n = parseInt(m[1], 16);
  return [(n >> 16) & 255, (n >> 8) & 255, n & 255];
}
