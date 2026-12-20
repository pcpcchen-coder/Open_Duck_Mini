// 拆腿版「點地圖出發」（ADR-0030，2026-12-20）：在「家」分頁的地圖上點一個位置，按「啟動」，鴨子走過去。
// 使用者（整合線轉述原話）：「能做到讓我在家地圖上點位置，然後按啟動，鴨子就走到那個位置嗎？」→「開始做」；六個題目「都照建議」。
// 規則都在 duck_nav.tapgo（C 線）：出發前的檢查與預估、位姿、任務鎖、開車。頁面只畫圖、照實顯示它回的結果。
// - 座標只經 POST api/navgo（/api/state 只有開關、在不在跑、階段）。
// - 點一下＝目的地；按住拖出箭頭＝到了以後面向這邊（不拖就不另外轉）。
// - 啟動前每次都要重新勾三條使用條件；啟動後先抬頭、檢查電壓與降頻，任一項不過就不出發並寫原因。
// - 任務進行中一直看得到大的紅色「停止」；只在任務進行中、這個分頁開著時每 0.5 s 問一次狀態。
// - 網頁關掉任務照跑（使用者決定）；到了可以直接點下一個點，誤差接著累積。
// - 文字裡的「位置誤差」一律是 σ（duck_nav 的 sigma_xy、predicted_sigma_m、上限 0.30 m 都是 σ）；只有地圖上的圈畫 2σ。
//   整合線試用時發現兩處混用（出發前 σ、到達後 ±2σ），讀起來像「預估 0.16、實際 0.30 剛好踩到上限」。
import { type MapLabels, PRIO } from "./map_labels";
import type { ConsoleState, GoCheck, GoMission, GoPose, GoStartPose, GoStatus, HeadState, HomeReply } from "./types";

export type GoCall = <T>(body: Record<string, unknown>) => Promise<HomeReply<T>>;
export interface GoHost {
  redraw(): void;
  hasMap(): boolean;
}
export type ToPx = (x: number, y: number) => [number, number];
export interface GoColors {
  ink: string;
  muted: string;
  accent: string;
  ok: string;
  danger: string;
}

const CHECK_GAP_MS = 300;
const POLL_MS = 500;
const NUDGE_M = 0.05;
const ARROW_MIN_PX = 12;
const SOURCE_ZH: Record<string, string> = { home: "在家", mission_end: "上一趟的終點", user_set: "你在地圖上指定的", mission: "行進中的估計" };
const PHASE_ZH: Record<string, string> = {
  starting: "出發準備中",
  planning: "規劃路線中",
  navigating: "行進中",
  final_turn: "到了，轉到你指定的方向",
  final_settle: "到了，停穩中",
};
const STAGE_ZH: Record<string, string> = {
  head_up: "出發前抬頭：頭抬到對話姿勢、出力，好量電壓（最多約 12 秒）",
  power: "頭抬好了：等電壓穩定後檢查電池電壓與 Pi 的欠壓、降頻（約 6 秒）",
  starting: "導航程式啟動中（再檢查一次、拿任務鎖）",
};
/** 看路請求被擋的原因（duckd head.look.blocked，A 線 #295） */
const LOOK_BLOCKED_ZH: Record<string, string> = {
  estop: "緊急停止中",
  rest: "頭在休息（放回中）",
  parked: "頭停放著",
  relaxed: "頭沒出力",
  conversation: "對話中，頭給對話用",
  gesture: "手勢動作中",
  tracking: "在追蹤臉或聲音",
  local: "操控頁正在控制頭",
};
/** 誰在控制頭（duckd head.owner） */
const HEAD_OWNER_ZH: Record<string, string> = {
  gesture: "手勢動作",
  tracking: "追蹤臉或聲音",
  local: "操控頁的頭頸",
  estop: "緊急停止（頭沒出力）",
  rest: "休息（放回中）",
  parked: "停放",
  relaxed: "沒出力",
};
const CONDITIONS: { key: string; zh: string }[] = [
  { key: "watching", zh: "有人看著鴨子" },
  { key: "clear", zh: "路上淨空（沒有東西、沒有寵物或小孩擋路）" },
  { key: "doors", zh: "要經過的門都開著" },
];

function el<K extends keyof HTMLElementTagNameMap>(tag: K, cls?: string, text?: string): HTMLElementTagNameMap[K] {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text !== undefined) e.textContent = text;
  return e;
}
const deg = (r: number) => (r * 180) / Math.PI;
const wrap180 = (d: number) => {
  const w = ((((d + 180) % 360) + 360) % 360) - 180;
  return w === -180 ? 180 : w;
};
const xy = (p: number[] | null | undefined) => (p && p.length >= 2 ? `(${p[0].toFixed(2)}, ${p[1].toFixed(2)}) m` : "—");
const face = (yaw: number | null | undefined) => (yaw === null || yaw === undefined ? "" : ` · 面向 ${wrap180(deg(yaw)).toFixed(0)}°`);
const num = (v: number | null | undefined, d: number, unit: string) => (typeof v === "number" ? `${v.toFixed(d)}${unit}` : "—");
const msgOf = (e: unknown) => (e instanceof Error ? e.message : String(e));

interface Pt {
  x: number;
  y: number;
  yaw: number | null;
}

export class GoPanel {
  readonly box = el("div", "go-box");
  private enabled = false;
  private active = false;
  private serverRunning = false;
  private serverPhase: string | null = null;
  /** /api/state 的 tracks.head（duckd status.head，約每秒更新） */
  private headNow: HeadState | null = null;
  private tool: "dest" | "pose" = "dest";
  private pose: GoPose | null = null;
  private poseErr: string | null = null;
  private poseBusy = false;
  private poseNote: { ok: boolean; text: string } | null = null;
  private cand: Pt | null = null;
  private poseCand: Pt | null = null;
  private drag: { x: number; y: number; scale: number } | null = null;
  private seq = 0;
  private check: { seq: number; r: GoCheck } | null = null;
  private checkErr: { seq: number; text: string } | null = null;
  private checking = false;
  private lastSent = 0;
  private pumpTimer = 0;
  private status: GoStatus | null = null;
  private pollTimer = 0;
  private starting = false;
  private stopping = false;
  private actionErr: string | null = null;
  private seenDone = 0;
  // 元素
  private readonly toolDest = el("button", "btn mini", "點目的地");
  private readonly toolPose = el("button", "btn mini", "告訴它現在在哪");
  private readonly poseLine = el("p", "note");
  private readonly poseHome = el("button", "btn", "鴨子在家");
  private readonly poseReload = el("button", "btn", "重新讀取位置");
  private readonly poseSetBox = el("div", "go-poseset");
  private readonly poseSave = el("button", "btn primary", "確定這個位置");
  private readonly poseNoteEl = el("p", "note");
  private readonly destBox = el("div", "home-result");
  private readonly suggestBtn = el("button", "btn mini", "改去建議點");
  private readonly clearYaw = el("button", "btn mini", "到了不另外轉");
  private readonly checks: HTMLInputElement[] = [];
  private readonly startBtn = el("button", "btn primary go-start", "啟動");
  private readonly startWhy = el("p", "small muted");
  /** 任務進行中的停止列：固定在畫面底部，捲到哪裡都看得到 */
  readonly runBox = el("div", "go-run");
  private readonly stopBtn = el("button", "btn estop go-stop", "停止");
  private readonly runText = el("p", "go-run-text");
  private readonly runDetail = el("p", "small");
  private readonly runNotes = el("div");
  private readonly doneBox = el("div");

  constructor(
    private readonly call: GoCall,
    private readonly host: GoHost,
  ) {
    const intro = el("p", "small muted");
    intro.textContent =
      "在地圖上點一下目的地；按住往外拖可以拉出箭頭，指定到了以後面向哪邊（不拖就停在到達時的方向）。能不能去、路線、預估誤差都由鴨子上的導航程式（duck_nav）判斷。只靠鏈輪里程與陀螺儀估位置：走越遠越不準，太遠會直接說到不了。" +
      "頭：出發前先抬頭量電壓；行進中由導航程式請 duckd 低頭看路；到了 duckd 自己把頭抬回對話姿勢待命（不會自己開始講話）。導航程式還沒送看路請求的版本，頭整趟抬著；行進中下面會照實顯示頭現在的狀態。";
    const toolRow = el("div", "row-actions");
    for (const b of [this.toolDest, this.toolPose, this.poseHome, this.poseReload, this.poseSave, this.suggestBtn, this.clearYaw, this.startBtn, this.stopBtn])
      b.type = "button";
    this.toolDest.addEventListener("click", () => this.setTool("dest"));
    this.toolPose.addEventListener("click", () => this.setTool("pose"));
    toolRow.append(el("span", "small", "地圖上點的是："), this.toolDest, this.toolPose);
    const poseRow = el("div", "row-actions");
    this.poseHome.title = "把鴨子擺在家的記號上（充電座前、方向對好）再按：位置誤差和從家出發一樣小";
    this.poseHome.addEventListener("click", () => void this.setPose("pose_home"));
    this.poseReload.addEventListener("click", () => void this.loadPose());
    poseRow.append(this.poseHome, this.poseReload);
    this.poseSave.addEventListener("click", () => void this.setPose("pose_set"));
    this.poseSetBox.append(
      el("p", "small", "在地圖上點鴨子現在的位置，按住往車頭的方向拖出箭頭，再按「確定這個位置」。靠眼睛對地圖不準：位置誤差（σ）當作 0.10 m、方向 5°，大多只夠走 2～3 m（例如開回家附近）。"),
      this.poseSave,
    );
    this.poseNoteEl.hidden = true;
    this.suggestBtn.addEventListener("click", () => {
      const s = this.check?.r.suggest;
      if (s) this.setCand({ x: s[0], y: s[1], yaw: this.cand?.yaw ?? null });
    });
    this.clearYaw.addEventListener("click", () => {
      if (this.cand) this.setCand({ ...this.cand, yaw: null });
    });
    const cond = el("fieldset", "go-cond");
    cond.append(el("legend", undefined, "出發前確認（每次都要重新勾）"));
    for (const c of CONDITIONS) {
      const label = el("label");
      const box = el("input");
      box.type = "checkbox";
      box.dataset.key = c.key;
      box.addEventListener("change", () => this.renderAll());
      this.checks.push(box);
      label.append(box, ` ${c.zh}`);
      cond.append(label);
    }
    this.startBtn.addEventListener("click", () => void this.doStart());
    this.stopBtn.title = "先用操作者身分送停車（人的停止一定有效），再結束導航程式";
    this.stopBtn.addEventListener("click", () => void this.doStop());
    const runHead = el("div", "go-run-head");
    runHead.append(this.stopBtn, this.runText);
    this.runBox.append(runHead, this.runDetail, this.runNotes);
    this.runBox.hidden = true;
    const startRow = el("div", "row-actions");
    startRow.append(this.startBtn);
    this.box.append(intro, toolRow, this.poseLine, poseRow, this.poseSetBox, this.poseNoteEl, this.destBox, cond, startRow, this.startWhy, this.doneBox);
  }

  // ------------------------------------------------------------ 外面呼叫
  render(s: ConsoleState): void {
    const g = s.navgo;
    this.enabled = !!g?.enabled;
    const was = this.serverRunning;
    this.serverRunning = !!g?.running;
    this.serverPhase = g?.phase ?? null;
    this.headNow = s.tracks?.head ?? null;
    if (this.active && this.serverRunning !== was) void this.poll(); // 開始或結束：馬上問一次
    this.renderAll();
  }

  /** 分頁開著而且在「點地圖出發」模式：讀位置、任務在跑就開始問狀態。 */
  setActive(on: boolean): void {
    const was = this.active;
    this.active = on;
    if (on && !was && this.enabled) {
      void this.loadPose();
      void this.poll();
    }
    if (!on) {
      window.clearTimeout(this.pollTimer);
    }
  }

  running(): boolean {
    // 分頁沒開時不輪詢，status 可能是舊的：只看 /api/state 的開關
    return this.active ? !!this.status?.running || this.serverRunning : this.serverRunning;
  }

  legend(): string {
    return "藍虛線圈＝鴨子大約在圈內（半徑 2σ；文字寫的「位置誤差」都是 σ）· 箭頭＝車頭方向 · 藍線＝規劃的路線（紅＝不能去）· 小圈＝你點的目的地 · ✕＝大約走到這裡就估不準 · 綠圈＝建議點 · 紅＝禁區／樓梯 · 灰塊＝沒掃到 · 綠線＝門";
  }

  pointerDown(x: number, y: number, scale: number): void {
    if (this.running() && this.tool === "dest") return;
    this.drag = { x, y, scale };
    if (this.tool === "pose") {
      this.poseCand = { x, y, yaw: null };
      this.poseNote = null;
      this.renderAll();
      this.host.redraw();
    } else this.setCand({ x, y, yaw: null }, false);
  }

  pointerMove(x: number, y: number): void {
    const d = this.drag;
    if (!d) return;
    const far = Math.hypot(x - d.x, y - d.y) * d.scale >= ARROW_MIN_PX;
    const yaw = far ? Math.atan2(y - d.y, x - d.x) : null;
    if (this.tool === "pose") this.poseCand = { x: d.x, y: d.y, yaw };
    else if (this.cand) this.cand = { x: d.x, y: d.y, yaw };
    this.host.redraw();
  }

  pointerUp(): void {
    if (!this.drag) return;
    this.drag = null;
    if (this.tool === "dest" && this.cand) this.setCand(this.cand); // 放手才送 check（含方向）
    this.renderAll();
  }

  nudge(dx: number, dy: number): void {
    if (this.tool === "pose" && this.poseCand) this.poseCand = { ...this.poseCand, x: this.poseCand.x + dx * NUDGE_M, y: this.poseCand.y + dy * NUDGE_M };
    else if (this.tool === "dest" && this.cand && !this.running()) this.setCand({ ...this.cand, x: this.cand.x + dx * NUDGE_M, y: this.cand.y + dy * NUDGE_M });
    this.host.redraw();
  }

  // ------------------------------------------------------------ 伺服器
  private async loadPose(): Promise<void> {
    try {
      this.pose = (await this.call<GoPose>({ op: "pose" })).result;
      this.poseErr = null;
    } catch (err) {
      this.poseErr = msgOf(err);
    }
    this.seq++; // 起點變了：目的地要重新檢查
    this.pump();
    this.renderAll();
    this.host.redraw();
  }

  private async setPose(op: "pose_home" | "pose_set"): Promise<void> {
    const p = this.poseCand;
    if (op === "pose_set" && (!p || p.yaw === null)) {
      this.poseNote = { ok: false, text: "先在地圖上點位置，按住往車頭的方向拖出箭頭" };
      this.renderAll();
      return;
    }
    this.poseBusy = true;
    this.renderAll();
    try {
      const r = (await this.call<GoPose>(op === "pose_home" ? { op } : { op, at: [p!.x, p!.y, p!.yaw] })).result;
      if (r.written) {
        this.poseNote = { ok: true, text: `已記下（寫完讀回一致）：${op === "pose_home" ? "鴨子在家" : "你指定的位置"}。` };
        this.poseCand = null;
        if (op === "pose_set") this.tool = "dest";
      } else this.poseNote = { ok: false, text: `沒有記下：${r.message ?? r.code ?? "原因不明"}` };
    } catch (err) {
      this.poseNote = { ok: false, text: `沒有記下：${msgOf(err)}` };
    } finally {
      this.poseBusy = false;
    }
    await this.loadPose();
  }

  private setCand(c: Pt, send = true): void {
    this.cand = c;
    this.seq++;
    this.actionErr = null;
    if (send) this.pump();
    this.renderAll();
    this.host.redraw();
  }

  private pump(): void {
    window.clearTimeout(this.pumpTimer);
    if (!this.cand || this.drag || this.checking || this.check?.seq === this.seq || this.checkErr?.seq === this.seq) return;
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
      const r = await this.call<GoCheck>({ op: "check", at: c.yaw === null ? [c.x, c.y] : [c.x, c.y, c.yaw] });
      if (seq === this.seq) {
        this.check = { seq, r: r.result };
        this.checkErr = null;
      }
    } catch (err) {
      if (seq === this.seq) this.checkErr = { seq, text: msgOf(err) };
    } finally {
      this.checking = false;
      this.renderAll();
      this.host.redraw();
      this.pump();
    }
  }

  private latest(): GoCheck | null {
    return this.cand && this.check?.seq === this.seq ? this.check.r : null;
  }

  private confirm(): Record<string, boolean> {
    return Object.fromEntries(this.checks.map((b) => [b.dataset.key!, b.checked]));
  }

  private startBlock(): string | null {
    if (!this.enabled) return "功能關著";
    if (this.running()) return "任務進行中";
    if (this.starting) return "啟動中…";
    if (this.tool === "pose") return "先按「確定這個位置」，或切回「點目的地」";
    if (!this.pose?.known) return "不知道鴨子現在在哪：先把鴨子擺回家按「鴨子在家」，或在地圖上指定";
    if (!this.cand) return "先在地圖上點目的地";
    const r = this.latest();
    if (this.drag || this.checking || !r) return "檢查中…";
    if (!r.ok) return "這個點不能去（原因見上面）";
    if (!this.checks.every((b) => b.checked)) return "先勾選上面三條出發前確認";
    return null;
  }

  private async doStart(): Promise<void> {
    const c = this.cand;
    if (this.startBlock() || !c) return;
    this.starting = true;
    this.actionErr = null;
    this.renderAll();
    try {
      this.status = (await this.call<GoStatus>({ op: "start", at: c.yaw === null ? [c.x, c.y] : [c.x, c.y, c.yaw], confirm: this.confirm() })).result;
      for (const b of this.checks) b.checked = false; // 每次都要重新勾
      this.poseNote = null; // 「已記下…」是出發前的事，任務開始就清掉
    } catch (err) {
      this.actionErr = `沒有啟動：${msgOf(err)}`;
    } finally {
      this.starting = false;
    }
    this.renderAll();
    this.schedulePoll();
  }

  private async doStop(): Promise<void> {
    this.stopping = true;
    this.renderAll();
    try {
      const r = (await this.call<GoStatus>({ op: "stop" })).result;
      this.status = r;
      this.actionErr = r.message && !r.stopped ? r.message : null;
    } catch (err) {
      this.actionErr = `停止沒送到：${msgOf(err)}。請用操控頁的停止或緊急停止`;
    } finally {
      this.stopping = false;
    }
    this.renderAll();
    this.schedulePoll();
  }

  private async poll(): Promise<void> {
    window.clearTimeout(this.pollTimer);
    if (!this.active || !this.enabled) return;
    try {
      this.status = (await this.call<GoStatus>({ op: "status" })).result;
    } catch {
      // 問不到就下次再問；畫面保留上一次的
    }
    const m = this.status?.mission;
    if (m && m.stage !== "done") this.poseNote = null; // 例如重新整理頁面時任務正在跑
    if (m && m.stage === "done" && this.seenDone !== m.id) {
      this.seenDone = m.id;
      this.poseNote = null;
      void this.loadPose(); // 結束後位置換成終點（或不知道）
    }
    this.renderAll();
    this.host.redraw();
    this.schedulePoll();
  }

  private schedulePoll(): void {
    window.clearTimeout(this.pollTimer);
    // 結束後還在等 duckd 收掉看路請求（最多約 3 s）：再問幾次，才看得到頭有沒有抬回
    const waitingHead = this.status?.mission?.head_end?.state === "waiting";
    if (this.active && (this.running() || waitingHead)) this.pollTimer = window.setTimeout(() => void this.poll(), POLL_MS);
  }

  private setTool(t: "dest" | "pose"): void {
    this.tool = t;
    this.poseCand = null;
    this.poseNote = null;
    this.renderAll();
    this.host.redraw();
  }

  // ------------------------------------------------------------ 畫面
  private renderAll(): void {
    const ready = this.enabled && this.host.hasMap();
    const run = this.running();
    this.toolDest.setAttribute("aria-pressed", String(this.tool === "dest"));
    this.toolPose.setAttribute("aria-pressed", String(this.tool === "pose"));
    this.toolPose.disabled = !ready || run;
    this.poseHome.disabled = !ready || run || this.poseBusy;
    this.poseReload.disabled = !ready || this.poseBusy;
    this.poseSetBox.hidden = this.tool !== "pose";
    this.poseSave.disabled = this.poseBusy || !this.poseCand || this.poseCand.yaw === null;
    this.renderPose();
    this.poseNoteEl.hidden = !this.poseNote;
    if (this.poseNote) {
      this.poseNoteEl.className = this.poseNote.ok ? "note" : "note note-warn";
      this.poseNoteEl.textContent = this.poseNote.text;
    }
    this.renderDest();
    for (const b of this.checks) b.disabled = run;
    const why = this.startBlock();
    this.startBtn.disabled = !!why;
    this.startBtn.textContent = this.starting ? "啟動中…" : "啟動";
    this.startWhy.textContent = this.actionErr ?? (why && this.cand && !run ? `還不能啟動：${why}` : "");
    this.startWhy.className = this.actionErr ? "note note-warn" : "small muted";
    this.renderRun();
  }

  private renderPose(): void {
    const p = this.pose;
    const m = this.status?.mission;
    if (this.running() && m) {
      // 任務進行中：位姿檔是出發前的值，改顯示導航回報的行進中估計（地圖上的圈也是這個）
      const g = m.progress;
      this.poseLine.className = "note";
      this.poseLine.textContent = g?.pose
        ? `鴨子現在（行進中的估計）：${xy(g.pose)}${face(g.pose[2])} · 位置誤差（σ）約 ${num(g.sigma_xy, 2, " m")}`
        : "鴨子現在：任務準備中，出發後這裡顯示行進中的估計";
      return;
    }
    if (this.poseErr) {
      this.poseLine.className = "note note-warn";
      this.poseLine.textContent = `讀不到鴨子的位置：${this.poseErr}`;
      return;
    }
    if (!p) {
      this.poseLine.className = "small muted";
      this.poseLine.textContent = "讀取鴨子的位置中…";
      return;
    }
    if (!p.known) {
      this.poseLine.className = "note note-warn";
      // duck_nav 的訊息已經是完整的一句（含「不知道鴨子現在在哪」與原因），不再加前綴或重講
      this.poseLine.textContent = p.message || "不知道鴨子現在在哪：把鴨子擺回家按「鴨子在家」，或用「告訴它現在在哪」在地圖上指定。";
      return;
    }
    this.poseLine.className = "note";
    const when = p.updated_at ? ` · 記錄時間 ${p.updated_at}` : "";
    this.poseLine.textContent =
      `鴨子現在：${xy(p.pose)}${face(p.pose?.[2])} · 位置誤差（σ）約 ${num(p.sigma_xy, 2, " m")} · 來源：${SOURCE_ZH[p.source ?? ""] ?? p.source}${when}` +
      (p.source === "mission_end" || p.source === "user_set" ? "。搬過或開過它就要重新指定（用手直直搬走，里程比對抓不到）。" : "");
  }

  private renderDest(): void {
    const box = this.destBox;
    box.replaceChildren();
    if (!this.cand || this.tool !== "dest") return;
    const r = this.latest();
    const dl = el("dl", "kv");
    const row = (k: string, v: string) => dl.append(el("dt", undefined, k), el("dd", undefined, v));
    row("目的地", xy([this.cand.x, this.cand.y]));
    row("到了以後", this.cand.yaw === null ? "不另外轉（停在到達時的方向）" : `轉到面向 ${wrap180(deg(this.cand.yaw)).toFixed(0)}°`);
    if (typeof r?.length_m === "number") {
      row("路徑長", num(r?.length_m, 1, " m"));
      row("預估到達時位置誤差（σ）", `${num(r?.predicted_sigma_m, 2, " m")}（上限 ${num(r?.limit_sigma_m, 2, " m")}）`);
      if (r?.predicted_time_s !== undefined) row("預估時間", num(r.predicted_time_s, 0, " s"));
    }
    box.append(el("h3", undefined, "目的地"), dl);
    const note = el("p", "note");
    const err = this.checkErr?.seq === this.seq ? this.checkErr.text : null;
    if (err) {
      note.className = "note note-warn";
      note.textContent = `檢查失敗：${err}`;
    } else if (!r) note.textContent = this.drag ? "放手後檢查" : "檢查中…";
    else if (r.code === "pose_unknown") note.textContent = "先告訴它鴨子現在在哪（見上面），才能檢查這個點。";
    else {
      note.className = r.ok ? "note" : "note note-warn";
      note.textContent = r.message;
    }
    box.append(note);
    const acts = el("div", "row-actions");
    if (r?.suggest) acts.append(this.suggestBtn);
    if (this.cand.yaw !== null) acts.append(this.clearYaw);
    this.suggestBtn.disabled = this.clearYaw.disabled = this.running();
    if (acts.childElementCount) box.append(acts);
  }

  private renderRun(): void {
    const m = this.status?.mission ?? null;
    const run = this.running();
    this.runBox.hidden = !run;
    document.body.classList.toggle("go-running", run); // 底部留白，固定的停止列不蓋住內容
    this.stopBtn.disabled = this.stopping;
    this.stopBtn.textContent = this.stopping ? "停止中…" : "停止";
    if (run && !this.active) {
      // 在別的分頁：停止列照樣在（拆腿版每個分頁都看得到），細節不輪詢，只用 /api/state 的階段
      const ph = this.serverPhase;
      this.runText.textContent = `點地圖出發任務進行中${ph ? `：${PHASE_ZH[ph] ?? STAGE_ZH[ph]?.split("：")[0] ?? ph}` : ""}`;
      const hd = this.headText();
      this.runDetail.textContent = `${hd ? `${hd.text} · ` : ""}已走多遠、位置誤差在「家」分頁的「點地圖出發」看`;
      this.runNotes.replaceChildren();
      this.doneBox.replaceChildren();
      return;
    }
    this.doneBox.replaceChildren();
    if (run) {
      if (!m) {
        this.runText.textContent = "任務進行中（讀取狀態中）";
        this.runDetail.textContent = "";
        this.runNotes.replaceChildren();
        return;
      }
      this.runText.textContent =
        m.stage === "running" ? `${PHASE_ZH[m.progress?.phase ?? ""] ?? m.progress?.phase ?? "行進中"}` : (STAGE_ZH[m.stage] ?? m.stage);
      const p = m.progress;
      this.runDetail.textContent = p
        ? `已走 ${num(p.travel_m, 2, " m")} · 還剩 ${num(p.remaining_m, 2, " m")} · 位置誤差（σ）約 ${num(p.sigma_xy, 2, " m")} · 已過 ${num(p.t, 0, " s")}${m.accepted ? `／上限 ${num(m.accepted.time_limit_s, 0, " s")}` : ""}`
        : m.accepted
          ? `路徑 ${num(m.accepted.length_m, 1, " m")} · 預估 ${num(m.accepted.predicted_time_s, 0, " s")}`
          : "";
      this.runNotes.replaceChildren(...this.missionNotes(m));
      return;
    }
    if (!m || m.stage !== "done") return;
    const res = m.result;
    const head = el("p", m.error || (res && !res.ok) ? "note note-warn" : "note");
    if (m.error && !res) head.textContent = m.error;
    else if (m.stop_requested && res && !res.ok)
      // 停止的順序是先停車再關 stdin，導航程式回的是 console_gone／operator_preempted：照使用者做的事說
      head.textContent = `已停止（${m.stop_requested}）：鴨子停在半路${res.pose_written ? "，位置已記下，可以直接點下一個點" : ""}。`;
    else if (res?.ok) head.textContent = `到了${res.travel_m !== null && res.travel_m !== undefined ? `（走了 ${res.travel_m.toFixed(2)} m）` : ""}。${this.finalYawText(res)}`;
    else if (res) head.textContent = `${res.message}${res.code ? `（${res.code}）` : ""}`;
    else head.textContent = "任務結束";
    this.doneBox.append(el("h3", undefined, "上一趟"), head, ...this.missionNotes(m));
    if (res?.pose_written === false) this.doneBox.append(el("p", "note note-warn", "終點的位置沒寫成（讀不到 duckd）：下一趟出發前要重新告訴它現在在哪。"));
    if (m.error && res) this.doneBox.append(el("p", "note note-warn", m.error));
  }

  private finalYawText(res: { final_yaw?: { ok: boolean; err_deg: number; tol_deg: number } | null }): string {
    const f = res.final_yaw;
    if (!f) return "";
    const e = Math.abs(f.err_deg).toFixed(1);
    return f.ok ? `方向對好了（差 ${e}°）。` : `方向沒對準：還差 ${e}°（容差 ${f.tol_deg}°）。`;
  }

  /** 行進中頭現在在做什麼（duckd status.head；導航程式送不送看路請求都照實說，不寫死會低頭） */
  private headText(): { text: string; warn: boolean } | null {
    const h = this.headNow;
    if (!h) return null;
    const lk = h.look;
    if (lk?.requested) {
      if (lk.blocked) return { text: `頭：看路請求被擋（${LOOK_BLOCKED_ZH[lk.blocked] ?? lk.blocked}），頭沒在看路`, warn: true };
      return { text: lk.at_pose ? "頭：低頭看路中" : "頭：正在低下去看路", warn: false };
    }
    if (HEAD_OWNER_ZH[h.owner]) return { text: `頭：由${HEAD_OWNER_ZH[h.owner]}控制`, warn: h.owner === "estop" };
    if (lk === undefined || lk === null) return { text: "頭：抬著（這個 duckd 沒有看路請求的功能）", warn: false };
    return { text: "頭：抬著（導航程式沒有送看路請求，頭維持對話姿勢）", warn: false };
  }

  /** 結束後頭有沒有抬回對話姿勢（navgo 讀 duckd look.last） */
  private headEndText(m: GoMission): { text: string; warn: boolean } | null {
    const e = m.head_end;
    if (!e) return null;
    if (e.state === "waiting") return { text: "頭：等 duckd 收掉看路請求…", warn: false };
    if (e.state === "none") return { text: "頭：這趟導航程式沒有送看路請求，頭整趟維持對話姿勢", warn: false };
    if (e.state === "unknown") return { text: "頭：讀不到 duckd 的看路狀態，不知道頭有沒有抬回對話姿勢", warn: true };
    if (e.rise) return { text: m.result?.ok ? "頭：已抬回對話姿勢待命" : "頭：已抬回對話姿勢", warn: false };
    if (e.veto_text) return { text: `頭：沒有抬回對話姿勢（${e.veto_text}）`, warn: true };
    return { text: "頭：沒有抬回對話姿勢，交給閒置動作（頭沒低到看路姿勢，或導航程式要它不抬）", warn: false };
  }

  private missionNotes(m: GoMission): HTMLElement[] {
    const out: HTMLElement[] = [];
    const pw = m.power;
    if (pw) {
      const thr = typeof pw.throttled === "number" ? `0x${pw.throttled.toString(16)}` : "讀不到";
      out.push(el("p", "small", `出發前：電池 ${num(pw.filtered_v, 2, " V")}（頭抬著量的，門檻 ${pw.min_v} V）· Pi throttled ${thr}`));
      if (pw.throttled_history)
        out.push(el("p", "note note-warn", `Pi 開機以來發生過欠壓或降頻（throttled=${thr}），現在沒有，所以照規則出發了；電源要留意。`));
    }
    if (m.stage === "running") {
      const hd = this.headText();
      if (hd) out.push(el("p", hd.warn ? "note note-warn" : "small", hd.text));
    }
    const he = this.headEndText(m);
    if (he) out.push(el("p", he.warn ? "note note-warn" : "small", he.text));
    if (m.head_note) out.push(el("p", "note note-warn", m.head_note));
    if (m.stop_requested && m.stage !== "done") out.push(el("p", "small", `停止中：${m.stop_requested}`));
    return out;
  }

  // ------------------------------------------------------------ 地圖
  private labels: MapLabels | null = null;

  draw(ctx: CanvasRenderingContext2D, toPx: ToPx, scale: number, col: GoColors, labels: MapLabels): void {
    this.labels = labels;
    const m = this.status?.mission ?? null;
    const run = this.running() && m !== null;
    if (run && m.accepted?.path) this.path(ctx, toPx, m.accepted.path, col.accent, false);
    else if (this.tool === "dest" && this.cand) {
      const r = this.latest();
      if (r?.path && r.path.length >= 2) this.path(ctx, toPx, r.path, r.ok ? col.accent : col.danger, !r.ok);
      if (r?.reach_at) this.cross(ctx, toPx, r.reach_at, col.danger, "大約走到這裡就估不準");
      if (r?.suggest) this.ring(ctx, toPx, r.suggest, col.ok, "建議點");
    }
    // 鴨子：任務中用行進中的估計，平常用位姿檔
    let duck: GoStartPose | null = null;
    if (run && m.progress?.pose) duck = { pose: m.progress.pose, sigma_xy: m.progress.sigma_xy ?? 0, sigma_yaw: m.progress.sigma_yaw ?? 0, source: "mission" };
    else if (run && m.accepted?.start) duck = m.accepted.start;
    else if (this.pose?.known && this.pose.pose) duck = { pose: this.pose.pose, sigma_xy: this.pose.sigma_xy ?? 0, sigma_yaw: this.pose.sigma_yaw ?? 0, source: this.pose.source ?? "" };
    if (duck) this.duck(ctx, toPx, scale, duck, col.accent);
    const goal = run ? { x: m.at[0], y: m.at[1], yaw: m.at.length > 2 ? m.at[2] : null } : this.tool === "dest" ? this.cand : null;
    if (goal) this.point(ctx, toPx, goal, run ? col.accent : this.latest()?.ok === false ? col.danger : col.accent, "目的地");
    if (this.tool === "pose" && this.poseCand) this.point(ctx, toPx, this.poseCand, col.ok, this.poseCand.yaw === null ? "拖出車頭方向" : "鴨子在這裡");
  }

  private path(ctx: CanvasRenderingContext2D, toPx: ToPx, pts: number[][], color: string, dashed: boolean): void {
    ctx.strokeStyle = color;
    ctx.lineWidth = 2.5;
    ctx.setLineDash(dashed ? [6, 4] : []);
    ctx.beginPath();
    pts.forEach((p, i) => {
      const [x, y] = toPx(p[0], p[1]);
      if (i === 0) ctx.moveTo(x, y);
      else ctx.lineTo(x, y);
    });
    ctx.stroke();
    ctx.setLineDash([]);
  }

  private duck(ctx: CanvasRenderingContext2D, toPx: ToPx, scale: number, d: GoStartPose, color: string): void {
    const [x, y] = toPx(d.pose[0], d.pose[1]);
    const r = Math.max(5, 2 * d.sigma_xy * scale);
    ctx.fillStyle = color;
    ctx.globalAlpha = 0.15;
    ctx.beginPath();
    ctx.arc(x, y, r, 0, Math.PI * 2);
    ctx.fill();
    ctx.globalAlpha = 1;
    ctx.strokeStyle = color;
    ctx.lineWidth = 1.5;
    ctx.setLineDash([4, 3]);
    ctx.stroke();
    ctx.setLineDash([]);
    this.arrow(ctx, x, y, d.pose[2] ?? 0, 20, color);
    this.labels?.block(x, y, 7);
    this.labels?.add("鴨子", x, y, color, PRIO.must, { gap: 9 });
  }

  private point(ctx: CanvasRenderingContext2D, toPx: ToPx, p: Pt, color: string, label: string): void {
    const [x, y] = toPx(p.x, p.y);
    ctx.strokeStyle = color;
    ctx.fillStyle = color;
    ctx.lineWidth = 2;
    ctx.beginPath();
    ctx.arc(x, y, 6, 0, Math.PI * 2);
    ctx.stroke();
    if (p.yaw !== null) this.arrow(ctx, x, y, p.yaw, 26, color);
    this.labels?.block(x, y, 8);
    this.labels?.add(label, x, y, color, PRIO.must, { gap: 9 });
  }

  private arrow(ctx: CanvasRenderingContext2D, x: number, y: number, yaw: number, len: number, color: string): void {
    const ex = x + Math.cos(yaw) * len;
    const ey = y - Math.sin(yaw) * len;
    ctx.strokeStyle = color;
    ctx.fillStyle = color;
    ctx.lineWidth = 2;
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
  }

  private cross(ctx: CanvasRenderingContext2D, toPx: ToPx, p: number[], color: string, label: string): void {
    const [x, y] = toPx(p[0], p[1]);
    ctx.strokeStyle = color;
    ctx.lineWidth = 2.5;
    ctx.beginPath();
    ctx.moveTo(x - 6, y - 6);
    ctx.lineTo(x + 6, y + 6);
    ctx.moveTo(x + 6, y - 6);
    ctx.lineTo(x - 6, y + 6);
    ctx.stroke();
    this.labels?.block(x, y, 7);
    this.labels?.add(label, x, y, color, PRIO.high, { gap: 8 });
  }

  private ring(ctx: CanvasRenderingContext2D, toPx: ToPx, p: number[], color: string, label: string): void {
    const [x, y] = toPx(p[0], p[1]);
    ctx.strokeStyle = color;
    ctx.lineWidth = 2;
    ctx.beginPath();
    ctx.arc(x, y, 8, 0, Math.PI * 2);
    ctx.stroke();
    this.labels?.block(x, y, 9);
    this.labels?.add(label, x, y, color, PRIO.high, { gap: 10 });
  }
}
