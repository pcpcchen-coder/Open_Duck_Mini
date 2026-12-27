// 拆腿履帶版的「操控」分頁：經 duckd 一起控制整隻鴨子（履帶＋頭頸＋表情），同時照常對話。
// 使用者 2026-12-19（整合線轉述）：「我要鴨子移動都要參考055(IMU) ，包含控制台」「不要再切開！」「通通一起控制！」
// 安全規則都在 duckd（航向回饋、速度與角度夾限、斜坡、deadman、過熱、低電壓、緊急停止）。這裡只負責：
// - 搖桿／方向鍵：按住時每 SEND_MS 送一次 drive（停在死區內也送 0，算「出力、速度 0」），放開送一次 drive_stop。
// - 轉到角度：按一下開始，頁面每 SEND_MS 重送同一個 turn_id 當心跳；關分頁、切走、按停、動搖桿就停送（duckd 0.5 s 後停）。
// - 頭頸滑桿：拖動時每 LOOK_MS 送 look（duckd 停留 2 s），放手 2 s 交還對話；最後一個指令贏，Nous 也可以蓋過。
// - 表情按鈕：送 express（5 s、要音效），眼睛和聲音的結果分兩行照實寫。表情請求和心跳分開送，互不等待。
// 每個功能能不能用由伺服器判斷（features），不能用就 disabled 並寫原因（例如 duckd 是舊版）。
import type { AwakeState, ConsoleState, ExpressResult, Feature, HeadJoint, TracksState } from "./types";

const SEND_MS = 150; // duckd 指令期限 0.5 s，要比它短很多
const LOOK_MS = 200;
const DEADZONE = 0.12;
const HEAD: { key: HeadJoint; zh: string }[] = [
  { key: "neck_pitch", zh: "脖子前後" },
  { key: "head_pitch", zh: "頭上下" },
  { key: "head_yaw", zh: "頭左右" },
  { key: "head_roll", zh: "頭歪" },
];
const TURN_PRESETS = [45, -45, 90, -90, 180];
const TURN_RESULT: Record<string, string> = {
  reached: "到了",
  cancelled: "取消了（有新的開車指令或按了停）",
  heartbeat_lost: "頁面心跳斷了（頁面太忙，例如 3D 畫面卡住，或連線斷了），已照斜坡安全停下；請再按一次",
  imu_lost: "IMU 讀不到，照斜坡停下",
  safety: "安全停止",
  timeout: "逾時，停下",
  preempted: "被人接手：這是導航發起的轉向，有人推搖桿、按方向鍵或轉到角度時導航就讓出（duckd 規則：人優先、導航讓）",
};
const SOURCE_ZH: Record<string, string> = { operator: "人（控制台或 duckd-ctl）", mission: "導航任務" };
const MOCK_MISSION_RESULT: Record<string, string> = { done: "跑完", preempted: "被人接手、讓出", stopped: "被人按停止、結束", failed: "下一筆開車指令沒被接受（例如人按了停、車在停），任務結束" };
const OWNER: Record<string, string> = {
  conversation: "對話",
  local: "手動（這個頁面）",
  gesture: "動作",
  rest: "回休息姿勢中",
  parked: "停放（扭力保持）",
  relaxed: "放鬆",
  estop: "緊急停止",
};
const EXPR_SOURCE: Record<string, string> = { alert: "警示", local: "手動", nous: "Nous", speech: "說話情緒", presence: "對話狀態" };
// 音效沒播的原因。代碼以實際程式為準（servo_console/tests/test_sound_reasons.py 核對兩邊一致）：
// - duck-voice：robot/audio/duck_audio/expression_sound.py 的 REASON_ZH，加上 voice_service.py 的 speaker_not_found、playback_error
// - duckd：localctl.py（no_sound、voice_relay_off）、voice_out.py（no_reply、send_failed: …）
// - 這個控制台：duckd_no_sound（duckd 回覆沒有 sound 欄位）、mock（假 duckd）
// 對不到的代碼照原文顯示，不猜。
export const SOUND_REASON: Record<string, string> = {
  // duck-voice（REASON_ZH）
  unknown_sound: "鴨子不認得這個音效",
  disabled: "設定頁的「表情音效」關著",
  hard_mute: "本機靜音開著",
  conversation: "對話中不播（不蓋住說話）",
  night_quiet: "夜間時段不播",
  throttled: "太密了（節流）",
  cooldown: "同一個音效剛播過（冷卻時間）",
  preview_gap: "試聽按太快了（間隔 1 秒）",
  busy: "喇叭正在播別的聲音",
  volume_zero: "表情音效音量是 0",
  // duck-voice（播放時出錯）
  speaker_not_found: "找不到喇叭",
  playback_error: "播放失敗",
  // duckd
  no_sound: "這個表情沒有音效",
  voice_relay_off: "duckd 沒開語音轉送（不會通知 duck-voice）",
  no_reply: "duck-voice 沒回覆（沒在跑、舊版或太慢）",
  send_failed: "duckd 送不出音效提示",
  // 這個控制台
  mock: "mock：沒有播放",
  duckd_no_sound: "這版 duckd 手動表情不會出聲",
};

export function soundReasonText(reason: string | null | undefined): string {
  if (!reason) return "";
  if (SOUND_REASON[reason]) return SOUND_REASON[reason];
  const m = /^([a-z_]+):\s*(.*)$/.exec(reason); // 例如 "send_failed: [Errno 111] …"
  if (m && SOUND_REASON[m[1]]) return `${SOUND_REASON[m[1]]}（${m[2]}）`;
  return reason;
}
const PRESENCE: Record<string, string> = { idle: "待機", listening: "聽", thinking: "想", speaking: "說話", working: "工作中", sleeping: "睡覺" };

/** 每一種速度什麼時候生效 */
const SPEED_WHEN: Record<string, string> = {
  "motion.joystick_speed_cm_s": "馬上生效，轉向上限跟著變",
  "motion.voice_speed_cm_s": "下一次移動才生效。比 6 快的速度還沒有實機試過",
  "motion.nav_speed_cm_s": "所有導航任務都用，下一趟出發才生效。實機只跑過 6",
};

type Send = (action: string, body?: Record<string, unknown>) => Promise<Record<string, unknown> | null>;

function el<K extends keyof HTMLElementTagNameMap>(tag: K, cls?: string, text?: string): HTMLElementTagNameMap[K] {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text !== undefined) e.textContent = text;
  return e;
}

/** duckd battery_watch：預警解除要回到「門檻＋這個值」以上（HYSTERESIS_V）；門檻預設 7.2 V（WARN_DEFAULT_V，設定頁可改） */
const BATTERY_HYSTERESIS_V = 0.15;
const BATTERY_WARN_DEFAULT_V = 7.2;

/** 電池預警放下後不會自己再抬（ADR-0031 第二版 §2.5）：放鬆後讀不到電壓，預警一直保留。
 *  門檻是設定頁的 eyes.low_battery_warn_v：duckd 有帶（battery_alert.warn_v）就用實際值，舊版沒帶就寫預設 */
export function batteryRestNote(warnV: number | null | undefined): string {
  const line =
    typeof warnV === "number"
      ? `回到預警門檻 ${warnV.toFixed(2)} V 以上 ${BATTERY_HYSTERESIS_V} V（${(warnV + BATTERY_HYSTERESIS_V).toFixed(2)} V）`
      : `回到預警門檻以上 ${BATTERY_HYSTERESIS_V} V（預設門檻 ${BATTERY_WARN_DEFAULT_V} V，也就是 ${(BATTERY_WARN_DEFAULT_V + BATTERY_HYSTERESIS_V).toFixed(2)} V；這版 duckd 沒帶實際門檻）`;
  return `頭放下後讀不到電壓，不會自己再抬；要等下一次頭出力（例如被叫醒對話、換電池重開機）讀到電壓連續 30 秒${line}，才再整天抬頭。充一下電不會讓頭自己抬起來`;
}

/** 醒著時段整天抬頭被擋的原因（`awake.all_day.veto`，A 線 #313）→ 一句話 */
export function awakeVetoText(veto: string, breakRemainingS: number | null | undefined, warnV?: number | null): string {
  if (veto === "battery_warn") return `電池預警。${batteryRestNote(warnV)}`;
  if (veto === "battery_critical") return `電池危險（快沒電）。${batteryRestNote(warnV)}`;
  if (veto === "temperature") return "頭部舵機過熱（≥ 55 °C）：至少休息 15 分鐘，再出力時仍高於 45 °C 就再休息";
  if (veto.startsWith("head_block:")) return `頭部保護（${veto.slice("head_block:".length)}）：保護解除才再抬`;
  if (veto === "break") {
    const left = breakRemainingS === null || breakRemainingS === undefined ? "" : `，還剩約 ${Math.max(1, Math.ceil(breakRemainingS / 60))} 分鐘`;
    return `連續出力 2 小時，休息 10 分鐘${left}`;
  }
  return veto;
}

/** duckd status.awake → 一句話（ADR-0031）。舊版 duckd 沒有這個欄位。充電沒有量測時照實說「不知道」。 */
export function awakeText(a: AwakeState | null | undefined, warnV?: number | null): string {
  if (!a) return "這版 duckd 沒有醒著時段（頭閒置時照舊）";
  const win = `${a.window[0]}～${a.window[1]}`;
  let s: string;
  if (!a.enabled) s = `功能關閉（設定頁 features.awake_head_up）：頭閒置時照舊，不抬頭`;
  else if (a.period === "awake") {
    const allDay = a.all_day ?? a.dock_all_day; // dock_all_day：#313 之前的名字
    s = allDay?.veto
      ? `醒著（時段 ${win}），但閒置時頭放下休息：${awakeVetoText(allDay.veto, allDay.break_remaining_s, warnV)}`
      : `醒著（時段 ${win}）：頭閒置時抬到對話姿勢、東張西望`;
  } else if (a.reason === "clock_unsynced") s = "休息：Pi 的時鐘還沒對時，不知道幾點，先當成休息";
  else s = `休息時段（醒著時段是 ${win}）`;
  const charge = a.docked_charging === null ? "不知道有沒有在充電（還沒有充電量測）" : a.docked_charging ? "在充電座上充電中" : "沒在充電";
  return `${s} · ${charge}${a.mock ? " · mock" : ""}`;
}

const REST_GUARD_WHAT: Record<string, string> = {
  auto_engage: "接手頭",
  look: "look",
  gesture: "手勢",
  track: "追蹤",
  presence_motion: "對話動作",
};

/** 休息時段擋 Nous 的頭部指令（`awake.rest_guard`，A 線 #315，ADR-0031 §2.7）→ 一句話。本機操作不受影響 */
export function restGuardText(a: AwakeState | null | undefined): string {
  if (!a) return "—";
  const g = a.rest_guard;
  if (!g) return "這版 duckd 沒有這條規則（休息時段 Nous 也能動頭）";
  let s: string;
  if (g.active)
    s = "擋著：休息時段、不是本機喚醒的對話，Nous 不能讓頭出力、不能送 look／手勢／追蹤，頭已出力時也不做對話動作（控制台、duckd-ctl、導航看路不受影響）";
  else if (a.period === "awake") s = "不擋：醒著時段";
  else if (g.local_conversation) s = `不擋：本機喚醒的對話中，照白天（對話結束 ${g.tail_s} 秒後恢復擋）`;
  else s = "不擋";
  const counts = Object.entries(g.blocked ?? {}).filter(([, n]) => n > 0);
  if (counts.length) {
    const total = counts.reduce((x, [, n]) => x + n, 0);
    s += ` · duckd 啟動後擋過 ${total} 次（${counts.map(([k, n]) => `${REST_GUARD_WHAT[k] ?? k} ${n}`).join("、")}）`;
    if (g.last) s += `，最近一次是${REST_GUARD_WHAT[g.last.what] ?? g.last.what}`;
  }
  return s;
}

const fmt = (v: number | null | undefined, digits = 1, unit = "") => (v === null || v === undefined ? "—" : `${v.toFixed(digits)}${unit}`);
/** 累積航向（可以超過 ±180°）換成 ±180°，好讀；累積值另外放括號（轉幾圈、轉向進度看得到）。 */
export function wrapDeg(deg: number): number {
  const w = ((((deg + 180) % 360) + 360) % 360) - 180;
  return w === -180 && deg > 0 ? 180 : w;
}
export function headingText(deg: number | null | undefined): string {
  if (deg === null || deg === undefined) return "—";
  const w = wrapDeg(deg);
  return Math.abs(deg - w) < 0.05 ? `${w.toFixed(1)}°` : `${w.toFixed(1)}°（累積 ${deg.toFixed(1)}°）`;
}
const NO: Feature = { ok: false, reason: "伺服器沒有回報（舊版控制台伺服器）" };

interface Dir {
  key: string;
  label: string;
  vx: number;
  yaw: number;
}

const DIRS: Dir[] = [
  { key: "fwd", label: "▲", vx: 1, yaw: 0 },
  { key: "left", label: "◀", vx: 0, yaw: 1 },
  { key: "stop", label: "■", vx: 0, yaw: 0 },
  { key: "right", label: "▶", vx: 0, yaw: -1 },
  { key: "back", label: "▼", vx: -1, yaw: 0 },
];

export class OperatePanel {
  private t: TracksState | null = null;
  private s: ConsoleState | null = null;
  // 搖桿與方向鍵
  private stick: { x: number; y: number } | null = null; // 按住中（-1～1，y 往上為正）
  private dir: Dir | null = null;
  private driveTimer = 0;
  // 轉到角度
  private turnId: string | null = null;
  private turnTimer = 0;
  private readonly myTurns = new Set<string>();
  private readonly lostSeen = new Set<string>();
  /** 開車／轉向中的說明（給 3D 暫停重繪用）；null＝沒在開 */
  private activity: string | null = null;
  /** 開始／結束開車或轉向時呼叫（main.ts 用來暫停 3D 重繪，主執行緒留給心跳） */
  onActivity: (what: string | null) => void = () => {};
  /** 這個頁面發起的轉向因為心跳斷掉停下時呼叫，每個 turn_id 一次（main.ts 用來自動降 3D 畫質） */
  onHeartbeatLost: () => void = () => {};
  // 頭頸
  private dragging = false;
  private lookDirty = false;
  private lookTimer = 0;
  private lookIdleSince = 0;
  private readonly sliders = new Map<HeadJoint, { input: HTMLInputElement; val: HTMLElement; actual: HTMLElement; lo: HTMLElement; hi: HTMLElement }>();
  // 表情
  private exprKey = "";
  private exprBusy = false;
  private lastExpr: ExpressResult | null = null;
  // 元素
  private readonly banner = el("div");
  /** 「導航任務進行中」與停止按鈕（owner 是 mission 時才顯示；元素固定，不在每次 render 重建，按鈕才按得到） */
  private readonly missionBox = el("div", "note note-warn op-mission");
  private readonly missionText = el("span");
  private readonly missionStop = el("button", "btn estop", "停止導航");
  private readonly missionNote = el("p", "small");
  private prevOwner: string | null = null;
  private ownerChange: { text: string; until: number } | null = null;
  private readonly statusBox = el("div", "op-status");
  private readonly featureBox = el("div");
  private readonly torqueBtn = el("button", "btn");
  private readonly speedBox = el("div", "op-speeds");
  private readonly speeds = new Map<string, { row: HTMLElement; select: HTMLSelectElement; note: HTMLElement }>();
  private readonly speedNote = el("p", "small");
  /** 正在存的那一項：存好之前不用舊的狀態蓋回去 */
  private savingSpeed: string | null = null;
  private readonly canvas = el("canvas", "joystick");
  private readonly pad = el("div", "drive-pad drive-pad-small");
  private readonly padButtons = new Map<string, HTMLButtonElement>();
  private readonly driveInfo = el("div");
  private readonly turnButtons: HTMLButtonElement[] = [];
  private readonly turnInput = el("input");
  private readonly turnGo = el("button", "btn", "轉");
  private readonly turnInfo = el("p", "small");
  private readonly qualityNote = el("p", "note");
  private readonly headNote = el("p", "small");
  private readonly headBox = el("div", "head-sliders");
  private readonly centerBtn = el("button", "btn", "轉回正前方");
  private readonly exprNote = el("p", "small");
  private readonly exprGrid = el("div", "button-grid expr-grid");
  private readonly exprResult = el("div", "small");
  private readonly lightState = el("p");
  private readonly lightOn = el("button", "btn", "開燈");
  private readonly lightOff = el("button", "btn", "關燈");
  private readonly lightNote = el("div", "small");
  private lightBusy = false;
  private readonly warn = el("div");
  private readonly table = el("div", "table-wrap");
  private readonly calib = el("div");
  private readonly driveTitle = el("h3", undefined, "移動（參考 IMU 航向）");

  constructor(
    root: HTMLElement,
    private readonly send: Send,
    /** 心跳用：不重新輪詢、不跳「夾到上限」提示；錯誤照樣提示（同一個錯誤 2 秒內不重複） */
    private readonly sendQuiet: Send,
  ) {
    root.replaceChildren();
    root.appendChild(this.banner);
    this.missionStop.type = "button";
    this.missionStop.title = "送 operator 的 drive-stop：車照減速斜坡停下後放鬆，導航之後送的指令會被擋";
    this.missionStop.addEventListener("click", () => {
      this.releaseDrive();
      this.stopTurn();
      void this.send("drive_stop_mission", {});
    });
    this.missionBox.append(this.missionText, this.missionStop);
    this.missionBox.hidden = true;
    root.appendChild(this.missionBox);
    root.appendChild(this.missionNote);
    root.appendChild(this.statusBox);
    root.appendChild(this.featureBox);

    // ---- 履帶
    const drive = el("section", "op-section");
    drive.appendChild(this.driveTitle);
    const row = el("div", "row-actions");
    this.torqueBtn.type = "button";
    this.torqueBtn.addEventListener("click", () => {
      const on = !this.torqueOn();
      if (on && !confirm("履帶出力？請確認前後沒有東西、人在旁邊。")) return;
      void this.send("drive_torque", { on });
    });
    row.append(this.torqueBtn);
    drive.appendChild(row);
    drive.append(el("h4", undefined, "移動速度"), this.speedBox, this.speedNote);

    const sticks = el("div", "op-sticks");
    this.canvas.width = this.canvas.height = 180;
    this.canvas.setAttribute("aria-label", "搖桿：按住拖動，往上前進、往左左轉；放開就停");
    this.canvas.setAttribute("role", "img");
    this.canvas.addEventListener("pointerdown", (e) => {
      if (!this.canDrive()) return;
      e.preventDefault();
      this.canvas.setPointerCapture(e.pointerId);
      this.stopTurn();
      this.stick = this.stickAt(e);
      this.startDrive();
      this.draw();
    });
    this.canvas.addEventListener("pointermove", (e) => {
      if (!this.stick) return;
      this.stick = this.stickAt(e);
      this.draw();
    });
    for (const ev of ["pointerup", "pointercancel", "lostpointercapture"] as const) this.canvas.addEventListener(ev, () => this.releaseDrive());
    sticks.appendChild(this.canvas);
    for (const d of DIRS) {
      const b = el("button", `btn drive-${d.key}`, d.label);
      b.type = "button";
      b.style.gridArea = d.key;
      b.title = d.key === "stop" ? "停（也會取消轉到角度）" : { fwd: "前進", back: "後退", left: "原地左轉", right: "原地右轉" }[d.key] ?? "";
      if (d.key === "stop") b.addEventListener("click", () => this.stopAll());
      else {
        b.addEventListener("pointerdown", (e) => {
          e.preventDefault();
          b.setPointerCapture(e.pointerId);
          this.stopTurn();
          this.dir = d;
          this.padButtons.forEach((x, k) => x.classList.toggle("is-active", k === d.key));
          this.startDrive();
        });
        for (const ev of ["pointerup", "pointercancel", "lostpointercapture"] as const) b.addEventListener(ev, () => this.releaseDrive());
      }
      this.padButtons.set(d.key, b);
      this.pad.appendChild(b);
    }
    sticks.appendChild(this.pad);
    drive.appendChild(sticks);
    drive.appendChild(el("p", "muted small", "按住搖桿或方向鍵才會走，放開就照減速斜坡停下（duckd 0.5 秒沒收到指令也會自己停）。按住但停在中間＝出力、速度 0。轉向是車身真的轉速（陀螺儀回饋），不是輪子差速。"));

    const turn = el("div", "op-turn");
    turn.appendChild(el("span", "small", "轉到角度（正值左轉）："));
    for (const deg of TURN_PRESETS) {
      const b = el("button", "btn", `${deg > 0 ? "+" : ""}${deg}°`);
      b.type = "button";
      b.addEventListener("click", () => this.startTurn(deg));
      this.turnButtons.push(b);
      turn.appendChild(b);
    }
    this.turnInput.type = "number";
    this.turnInput.min = "-720";
    this.turnInput.max = "720";
    this.turnInput.step = "5";
    this.turnInput.value = "30";
    this.turnInput.className = "num";
    this.turnInput.setAttribute("aria-label", "轉到角度（度，正值左轉）");
    this.turnGo.type = "button";
    this.turnGo.addEventListener("click", () => {
      const v = Number(this.turnInput.value);
      if (!Number.isFinite(v) || Math.abs(v) > 720) return void alert("角度要在 −720～720 度");
      this.startTurn(v);
    });
    turn.append(this.turnInput, this.turnGo);
    drive.appendChild(turn);
    drive.appendChild(this.turnInfo);
    this.qualityNote.hidden = true;
    drive.appendChild(this.qualityNote);
    drive.appendChild(this.driveInfo);
    drive.appendChild(this.warn);
    root.appendChild(drive);

    // ---- 頭頸
    const head = el("section", "op-section");
    head.appendChild(el("h3", undefined, "頭頸"));
    head.appendChild(this.headNote);
    for (const h of HEAD) {
      const rowEl = el("div", "head-row");
      const label = el("label", "small", h.zh);
      const input = el("input");
      input.type = "range";
      input.step = "1";
      input.id = `look-${h.key}`;
      label.htmlFor = input.id;
      const lo = el("span", "muted small lo");
      const hi = el("span", "muted small hi");
      const val = el("span", "small num-out val");
      const actual = el("span", "muted small num-out act");
      input.addEventListener("pointerdown", () => this.startLook(true));
      for (const ev of ["pointerup", "pointercancel"] as const) input.addEventListener(ev, () => this.endLook());
      input.addEventListener("input", () => {
        this.lookDirty = true;
        val.textContent = `目標 ${input.value}°`;
        this.startLook(false);
      });
      rowEl.append(label, lo, input, hi, val, actual);
      this.sliders.set(h.key, { input, val, actual, lo, hi });
      this.headBox.appendChild(rowEl);
    }
    head.appendChild(this.headBox);
    this.centerBtn.type = "button";
    this.centerBtn.addEventListener("click", () => {
      for (const k of ["head_yaw", "head_roll"] as HeadJoint[]) {
        const sl = this.sliders.get(k);
        if (sl) sl.input.value = "0";
      }
      this.lookDirty = true;
      this.startLook(false);
    });
    head.appendChild(this.centerBtn);
    head.appendChild(el("p", "muted small", "最後一個指令贏：拖動時頭聽這裡；放手 2 秒交還對話（叫醒、轉向說話的人照常）。醒著時段（預設 06:00～23:00）交還後，頭會自己回到對話姿勢、每 20～40 秒東張西望一下，不會停在你拖到的角度，這是正常的。Nous 的轉頭、動作可以蓋過手動，再拖一下就蓋回來。範圍、速度、低電壓、過熱、緊急停止都由 duckd 判斷，超出範圍會被夾住。"));
    root.appendChild(head);

    // ---- 表情
    const expr = el("section", "op-section");
    expr.appendChild(el("h3", undefined, "表情"));
    expr.appendChild(this.exprNote);
    expr.appendChild(this.exprGrid);
    expr.appendChild(this.exprResult);
    root.appendChild(expr);

    // ---- 鴨子燈：開、關分成兩個按鈕，讀不到狀態時也知道按下去要的是什麼
    const light = el("section", "op-section op-light");
    light.appendChild(el("h3", undefined, "鴨子燈"));
    const lightRow = el("div", "row-actions");
    for (const [b, on] of [[this.lightOn, true], [this.lightOff, false]] as const) {
      b.type = "button";
      b.addEventListener("click", () => void this.setLight(on));
      lightRow.appendChild(b);
    }
    light.append(this.lightState, lightRow, this.lightNote);
    root.appendChild(light);

    // ---- 履帶舵機狀態
    const wheels = el("details", "op-section");
    wheels.appendChild(el("summary", undefined, "驅動舵機與方向校正"));
    wheels.append(this.calib, this.table);
    root.appendChild(wheels);
    const details = el("details", "small muted");
    details.appendChild(el("summary", undefined, "安全規則與限制"));
    const ul = el("ul");
    for (const t of [
      "匯流排、BNO055、眼睛都在 duckd 手上；這一頁只把操作轉給 duckd。安全判斷全部在鴨子本機，網頁斷線或關掉，duckd 0.5 秒後自己減速停下。",
      "移動一律參考 BNO055：IMU 讀不到、零點偏差還沒估過（開機後要靜止 1 秒）、IMU 校正檔壞了，duckd 就不出力、不開車。",
      "減速上限 1 m/s²：放開或緊急停止時照斜坡減速，不會急煞。停著 10 秒沒有指令，duckd 自己關扭力，要再按「履帶出力」。",
      "緊急停止（上方按鈕或 Esc）：履帶照斜坡停下並鎖住，頭也停；要按「解除緊急停止」。",
      "調校（維修）模式：duckd 讓出匯流排，先把頭放下、車停下、對話暫停；那時只能調偏移、舵機設定、掃描、單顆測試，不能開車。",
      "輪模式的舵機會照最後寫入的速度一直轉：Pi 斷電或 duckd 當掉而舵機電源還在時，軟體停不了車。手要放在能切斷舵機電源的實體開關上。",
    ]) ul.appendChild(el("li", undefined, t));
    details.appendChild(ul);
    root.appendChild(details);

    window.addEventListener("blur", () => this.stopAll(false));
    document.addEventListener("visibilitychange", () => document.hidden && this.stopAll(false));
    this.draw();
  }

  // ------------------------------------------------------------ 狀態
  private f(name: keyof NonNullable<TracksState["features"]>): Feature {
    return this.t?.features?.[name] ?? NO;
  }

  private torqueOn(): boolean {
    const t = this.t;
    return !!t && t.wheels.length > 0 && t.wheels.every((w) => w.torque === true);
  }

  private estopped(): boolean {
    return !!this.s?.estop || !!this.t?.drive.estop;
  }

  private canDrive(): boolean {
    return this.f("drive").ok && !this.estopped() && this.torqueOn() && (this.f("heading").ok || !this.t?.heading);
  }

  // ------------------------------------------------------------ 搖桿
  private stickAt(e: PointerEvent): { x: number; y: number } {
    const r = this.canvas.getBoundingClientRect();
    let x = ((e.clientX - r.left) / r.width) * 2 - 1;
    let y = -(((e.clientY - r.top) / r.height) * 2 - 1);
    const m = Math.hypot(x, y);
    if (m > 1) {
      x /= m;
      y /= m;
    }
    return { x, y };
  }

  private command(): { vx: number; yaw: number } {
    const t = this.t;
    if (!t) return { vx: 0, yaw: 0 };
    if (this.dir) return { vx: this.dir.vx * t.limits.speed_mps, yaw: this.dir.yaw * t.limits.yaw_max_rad_s };
    const s = this.stick;
    if (!s || Math.hypot(s.x, s.y) < DEADZONE) return { vx: 0, yaw: 0 };
    return { vx: s.y * t.limits.speed_mps, yaw: -s.x * t.limits.yaw_max_rad_s };
  }

  private startDrive(): void {
    const tick = () => {
      if (!this.stick && !this.dir) return;
      const c = this.command();
      void this.sendQuiet("drive", { vx: +c.vx.toFixed(4), yaw: +c.yaw.toFixed(4) });
    };
    tick();
    clearInterval(this.driveTimer);
    this.driveTimer = window.setInterval(tick, SEND_MS);
    this.syncActivity();
  }

  private syncActivity(): void {
    const what = this.turnId ? "轉向中" : this.stick || this.dir ? "開車中" : null;
    if (what === this.activity) return;
    this.activity = what;
    this.onActivity(what);
  }

  /** 畫面上說明 3D 畫質為什麼被降（main.ts 降完畫質後呼叫）。 */
  setQualityNote(text: string): void {
    this.qualityNote.textContent = text;
    this.qualityNote.hidden = !text;
  }

  private releaseDrive(): void {
    const was = !!(this.stick || this.dir);
    this.stick = null;
    this.dir = null;
    clearInterval(this.driveTimer);
    this.driveTimer = 0;
    this.padButtons.forEach((b) => b.classList.remove("is-active"));
    this.draw();
    this.syncActivity();
    if (was) void this.send("drive_stop");
  }

  /** 停：放開搖桿、停止轉向心跳，送一次 drive_stop（duckd 會取消轉向）。 */
  private stopAll(explicit = true): void {
    const active = !!(this.stick || this.dir || this.turnId);
    this.stick = null;
    this.dir = null;
    clearInterval(this.driveTimer);
    this.driveTimer = 0;
    this.padButtons.forEach((b) => b.classList.remove("is-active"));
    this.stopTurn();
    this.endLook();
    this.draw();
    this.syncActivity();
    if (explicit || active) void this.send("drive_stop");
  }

  private draw(): void {
    const g = this.canvas.getContext("2d");
    if (!g) return;
    const w = this.canvas.width;
    const r = w / 2;
    g.clearRect(0, 0, w, w);
    const css = getComputedStyle(this.canvas);
    const line = css.getPropertyValue("--line").trim() || "#c9ced6";
    const accent = css.getPropertyValue("--accent").trim() || "#2f6fd6";
    const on = this.canDrive();
    g.globalAlpha = on ? 1 : 0.4;
    g.strokeStyle = line;
    g.lineWidth = 2;
    g.beginPath();
    g.arc(r, r, r - 3, 0, Math.PI * 2);
    g.stroke();
    g.setLineDash([4, 4]);
    g.beginPath();
    g.arc(r, r, (r - 3) * DEADZONE, 0, Math.PI * 2);
    g.stroke();
    g.setLineDash([]);
    g.fillStyle = line;
    g.font = "12px system-ui, sans-serif";
    g.textAlign = "center";
    g.fillText("前進", r, 16);
    g.fillText("後退", r, w - 6);
    g.fillText("左轉", 20, r + 4);
    g.fillText("右轉", w - 20, r + 4);
    const s = this.stick ?? { x: 0, y: 0 };
    g.fillStyle = this.stick ? accent : line;
    g.beginPath();
    g.arc(r + s.x * (r - 22), r - s.y * (r - 22), 18, 0, Math.PI * 2);
    g.fill();
    g.globalAlpha = 1;
  }

  // ------------------------------------------------------------ 轉到角度
  private startTurn(deg: number): void {
    if (!this.f("turn").ok) return;
    this.releaseDriveSilently();
    const id = `p${Date.now().toString(36)}${Math.floor(Math.random() * 1e4)}`;
    this.turnId = id;
    this.myTurns.add(id);
    const beat = () => {
      if (this.turnId !== id) return;
      void this.sendQuiet("drive_turn", { deg, turn_id: id }).then((r) => {
        if (r === null && this.turnId === id) this.stopTurn(); // 被拒絕：停送（錯誤已提示）
      });
    };
    beat();
    clearInterval(this.turnTimer);
    this.turnTimer = window.setInterval(beat, SEND_MS);
    this.syncActivity();
  }

  private stopTurn(): void {
    this.turnId = null;
    clearInterval(this.turnTimer);
    this.turnTimer = 0;
    this.syncActivity();
  }

  private releaseDriveSilently(): void {
    this.stick = null;
    this.dir = null;
    clearInterval(this.driveTimer);
    this.driveTimer = 0;
    this.padButtons.forEach((b) => b.classList.remove("is-active"));
    this.syncActivity();
  }

  // ------------------------------------------------------------ 頭頸
  private startLook(pointer: boolean): void {
    if (pointer) this.dragging = true;
    if (!this.f("head").ok) return;
    if (this.lookTimer) return;
    const tick = () => {
      if (this.dragging || this.lookDirty) {
        this.lookDirty = false;
        this.lookIdleSince = performance.now();
        const targets: Record<string, number> = {};
        for (const [k, sl] of this.sliders) targets[k] = Number(sl.input.value);
        void this.sendQuiet("look", { targets_deg: targets });
      } else if (performance.now() - this.lookIdleSince > 400) {
        clearInterval(this.lookTimer);
        this.lookTimer = 0;
      }
    };
    tick();
    this.lookTimer = window.setInterval(tick, LOOK_MS);
  }

  private endLook(): void {
    this.dragging = false;
  }

  // ------------------------------------------------------------ 表情
  private async express(id: string): Promise<void> {
    if (this.exprBusy) return;
    this.exprBusy = true;
    this.renderExprButtons();
    try {
      // 心跳另外送：這個請求最多多等 0.3 s（duck-voice 回報），不影響搖桿與頭頸
      const r = await this.sendQuiet("express", { name: id });
      if (r?.express) this.lastExpr = r.express as ExpressResult;
    } finally {
      this.exprBusy = false;
      this.renderExprButtons();
    }
  }

  // ------------------------------------------------------------ 鴨子燈
  private async setLight(on: boolean): Promise<void> {
    if (this.lightBusy) return;
    this.lightBusy = true;
    if (this.t) this.renderLight(this.t);
    try {
      await this.send("light", { on }); // 結果與狀態都看下一次讀到的 tracks.light，不在這裡先改畫面
    } finally {
      this.lightBusy = false;
      if (this.t) this.renderLight(this.t);
    }
  }

  private renderLight(t: TracksState): void {
    const li = t.light;
    const ok = !!li?.ok;
    this.lightState.textContent = !li
      ? "不能控制燈：這個控制台沒有經 duckd 操控"
      : !ok
        ? li.reason ?? "原因不明"
        : `現在：${li.on === null ? "未確認（讀不到燈的狀態）" : li.on ? "開" : "關"}${li.mock ? " · 模擬，沒有真的燈" : ""}`;
    this.lightState.className = !ok ? "note note-warn" : "";
    this.lightOn.disabled = this.lightOff.disabled = !ok || this.lightBusy;
    const lines: string[] = [];
    if (li?.last) lines.push(`上一次按「${li.last.requested ? "開燈" : "關燈"}」：${li.last.text}`);
    if (ok && li?.problem) lines.push(`duckd 回報：${li.problem}`);
    if (ok) {
      lines.push("「開」是控制燈的腳位回讀到開。鴨子沒有感測器知道燈是不是真的亮了，要用眼睛看。");
      if (!li?.mock) lines.push("緊急停止不會關燈。這盞燈還沒量過溫度，先不要長時間開著。");
    }
    this.lightNote.replaceChildren(...lines.map((x) => el("p", "muted", x)));
  }

  private renderExprButtons(): void {
    const t = this.t;
    const list = t?.expressions ?? [];
    const f = this.f("expressions");
    const key = JSON.stringify([list.map((e) => e.id + (e.sound ? "*" : "")), f.ok]);
    if (key !== this.exprKey) {
      this.exprKey = key;
      this.exprGrid.replaceChildren(
        ...list.map((e) => {
          const b = el("button", "btn", `${e.name_zh}${e.sound ? " 🔊" : ""}`);
          b.type = "button";
          b.dataset.expr = e.id;
          b.title = `${e.id}${e.sound ? `（音效 ${e.sound}）` : "（沒有音效）"}`;
          b.setAttribute("aria-label", `${e.name_zh}${e.sound ? "（有音效）" : ""}`);
          b.addEventListener("click", () => void this.express(e.id));
          return b;
        }),
      );
    }
    this.exprGrid.querySelectorAll<HTMLButtonElement>("button").forEach((b) => (b.disabled = !f.ok || this.exprBusy));
  }

  // ------------------------------------------------------------ 畫面
  /** 三種移動速度：選了就存，和設定頁「移動」區是同一個值。 */
  private renderSpeeds(s: ConsoleState): void {
    const m = s.motion;
    for (const it of m?.items ?? []) {
      let r = this.speeds.get(it.key);
      if (!r) {
        const row = el("div", "op-speed");
        const label = el("label", undefined, it.label);
        const select = el("select");
        select.id = `speed-${it.key}`;
        label.htmlFor = select.id;
        for (let v = it.min; v <= it.max; v++) select.add(new Option(`${v} 公分／秒${v === it.default ? "（預設）" : ""}`, String(v)));
        select.addEventListener("change", () => void this.saveSpeed(it.key, Number(select.value)));
        const note = el("span", "muted small");
        row.append(label, select, note);
        r = { row, select, note };
        this.speeds.set(it.key, r);
        this.speedBox.appendChild(row);
      }
      r.select.disabled = !it.writable || this.savingSpeed === it.key;
      if (document.activeElement !== r.select && this.savingSpeed !== it.key) r.select.value = String(it.value);
      r.note.textContent = it.writable ? SPEED_WHEN[it.key] ?? "" : `還不能設定：${it.why}`;
    }
    this.speedNote.textContent = !m
      ? "這版控制台程式沒有速度設定。"
      : (m.saved ? "選了就會存起來，設定頁「移動」區是同一個值。" : "鴨子設定讀不到或是舊版：搖桿速度改了會套用，但沒有存，控制台重啟就回到預設。") +
        "越快，停下來之前走得越遠；這裡的速度不會改變傾斜、低電壓這些停車保護。";
  }

  private async saveSpeed(key: string, cm: number): Promise<void> {
    this.savingSpeed = key;
    const select = this.speeds.get(key)?.select;
    if (select) select.disabled = true;
    try {
      const ok = await this.send("motion_speed", { key, cm_s: cm });
      const it = this.s?.motion?.items.find((x) => x.key === key);
      if (ok && it) it.value = cm; // 下一次輪詢之前先照剛存的值顯示
    } finally {
      this.savingSpeed = null;
      select?.blur();
      if (this.s) this.renderSpeeds(this.s); // 沒存成：回到伺服器上的值
    }
  }

  render(s: ConsoleState): void {
    const t = s.tracks;
    if (!t) return;
    this.s = s;
    this.t = t;
    const service = !!t.service || s.connected;
    const mock = t.mock_duckd ? "（假 duckd：mock，沒有真的鴨子、眼睛、聲音）" : "";
    this.banner.replaceChildren(
      ...(t.via !== "duckd"
        ? [el("p", "note note-warn", "這個控制台沒有經 duckd 操控（啟動時沒加 --tracks-via-duckd）：不能開車、不能從這裡動頭或按表情。履帶狀態只在調校模式讀。")]
        : service
          ? [el("p", "note note-warn", "調校（維修）模式中：duckd 已讓出匯流排（頭放下、車停下、對話暫停）。先按上方「結束調校」才能操控。")]
          : []),
      ...(mock ? [el("p", "note note-warn", `這是預覽${mock}。`)] : []),
    );
    this.renderMission(t);
    this.renderStatus(t);
    this.renderFeatures(t);

    // 履帶
    this.driveTitle.textContent = t.heading ? "移動（參考 IMU 航向）" : "移動（這版 duckd 還沒有航向回饋：沒有參考 IMU）";
    const driveF = this.f("drive");
    const torque = this.torqueOn();
    this.torqueBtn.textContent = torque ? "履帶放鬆" : "履帶出力";
    this.torqueBtn.disabled = !driveF.ok || (!torque && (this.estopped() || (!!t.heading && !this.f("heading").ok)));
    this.renderSpeeds(s);
    const can = this.canDrive();
    this.canvas.classList.toggle("is-disabled", !can);
    this.canvas.setAttribute("aria-disabled", String(!can));
    this.padButtons.forEach((b, k) => (b.disabled = k === "stop" ? !driveF.ok : !can));
    if (!can && (this.stick || this.dir)) this.releaseDrive();
    const turnOk = this.f("turn").ok && !this.estopped();
    for (const b of [...this.turnButtons, this.turnGo]) b.disabled = !turnOk;
    this.turnInput.disabled = !turnOk;
    this.renderTurn(t);
    this.draw();
    const d = t.drive;
    const a = t.applied;
    this.driveInfo.replaceChildren(
      el(
        "p",
        "small",
        // 三個轉速分開寫，不放在一起比：
        // - 要求（applied）：夾過上限後 duckd 要追的車身轉速
        // - 陀螺儀量到：車身真的轉速
        // - 給輪子的（drive.cmd_yaw）：內迴路補償打滑後給運動學的轉速，地面滑時會比車身上限大，是正常的
        (a
          ? `要求：前進 ${fmt(a.vx, 3, " m/s")}、車身轉速 ${fmt(a.yaw, 2, " rad/s")}` +
            (t.heading?.rate_avg !== undefined && t.heading?.rate_avg !== null ? ` · 陀螺儀量到的車身轉速 ${fmt(t.heading.rate_avg, 2, " rad/s")}` : "")
          : `指令：前進 ${fmt(d.cmd_vx, 3, " m/s")}、轉 ${fmt(d.cmd_yaw, 2, " rad/s")}（運動學，沒有航向回饋）`) +
          (d.stopped ? " · 停止" : "") +
          (d.deadman ? " · 沒收到指令，減速中" : "") +
          (t.rate_saturated ? " · 轉向內迴路飽和（地面打滑或已到上限）" : "") +
          (t.vx_yielded ? ` · 前進讓路給轉向（原本要 ${fmt(t.vx_requested, 3, " m/s")}）` : ""),
      ),
      ...(a
        ? [el("p", "muted small", `給輪子的轉速（含打滑補償）：${fmt(d.cmd_yaw, 2, " rad/s")}、前進 ${fmt(d.cmd_vx, 3, " m/s")}。地面打滑時這個數字會比車身轉速上限大，是正常的。`)]
        : []),
      el(
        "p",
        "muted small",
        t.yaw_max_body
          ? `搖桿現在的上限：前進 ${t.limits.speed_mps.toFixed(2)} m/s、車身轉速上限 ${t.limits.yaw_max_rad_s.toFixed(2)} rad/s（最高檔 ${t.yaw_max_body.toFixed(2)} rad/s，按檔位比例縮）`
          : `前進上限 ${t.limits.speed_mps.toFixed(2)} m/s、轉向上限 ${t.limits.yaw_max_rad_s.toFixed(2)} rad/s（運動學，沒有航向回饋）`,
      ),
      el("p", "muted small", `加速 ${t.limits.accel_mps2} m/s²、減速 ${t.limits.decel_mps2} m/s²`),
    );
    const warns = [...(d.estop ? [`履帶緊急停止：${d.estop}`] : []), ...t.warnings];
    this.warn.replaceChildren(...warns.map((w) => el("p", "note note-warn", w)));

    this.renderHead(t);
    this.renderExpr(t);
    this.renderLight(t);
    this.renderWheels(t);
  }

  /** 誰在開車（ADR-0028 §2.3 第 3 點）。舊版 duckd 沒有 owner 欄位（owner_known false）：全部不顯示、不報錯。 */
  private renderMission(t: TracksState): void {
    const known = !!t.owner_known && t.via === "duckd";
    const held = t.owner?.hold === "stop"; // 人按停之後的保留期：沒有在開車（duckd #263）
    const src = known ? (held ? "stop" : (t.owner?.source ?? null)) : null;
    const mission = src === "mission";
    this.missionBox.hidden = !mission;
    if (mission) {
      this.missionText.textContent =
        "導航任務進行中：duckd 回報現在開車的是導航（mission）。推搖桿、按方向鍵或轉到角度會直接接手，導航會讓出並結束任務。" +
        (t.owner?.turn_id ? ` 導航正在轉向（${t.owner.turn_id}）。` : "");
    }
    // 擁有者換手的提示（頁面自己比對前後兩次狀態；duckd 的 last_preempted 時間是 duckd 的時鐘，不拿來和頁面比）
    const now = Date.now();
    // 行駛中低電壓停車（A 線 #288）：不看來源都停，不是被別人接手；停車後一段時間任何來源都不能出發
    const lv = t.last_stop?.cause === "low_voltage" ? t.low_voltage : null;
    const lvLeft = lv?.hold_remaining_s ?? 0;
    const lowText =
      lv && lvLeft > 0
        ? `驅動電壓太低，鴨子自己停車了（${lv.last_trip?.why?.replace(/^low_voltage[：:]\s*/, "") ?? `低於 ${lv.stop_v} V`}）：約 ${Math.ceil(lvLeft)} 秒後才能再出發。不是被別人接手；電壓還撐不住會再停一次。`
        : "";
    if (known && this.prevOwner !== src) {
      if (this.prevOwner === "mission" && src === null && t.last_stop?.cause === "low_voltage")
        this.ownerChange = { text: "導航任務因為驅動電壓太低停車而結束（不是被別人接手）。", until: now + 10000 };
      else if (this.prevOwner === "mission" && src === "operator") this.ownerChange = { text: "人接手了：導航已讓出（preempted），導航任務會結束，不會搶回來。", until: now + 8000 };
      else if (this.prevOwner === "mission" && src === "stop") this.ownerChange = { text: "人按了停止：導航已結束，車照斜坡停下後放鬆。", until: now + 8000 };
      else if (this.prevOwner === "mission" && src === null) this.ownerChange = { text: "導航沒有在開車了（任務結束或被停止）。", until: now + 5000 };
      else if (src !== null) this.ownerChange = null;
    }
    if (known) this.prevOwner = src;
    const m = t.mock_mission;
    const mockText = m
      ? `假 duckd 的模擬導航（mock，沒有地圖與路徑規劃）：${m.running ? `開車中，剩 ${fmt(m.remaining_s, 0, " s")}` : m.restart_in_s !== null ? `${fmt(m.restart_in_s, 0, " s")} 後再開始` : "沒有在跑"}` +
        (m.last ? ` · 上一次：${MOCK_MISSION_RESULT[m.last.result] ?? m.last.result}` : "")
      : "";
    const change = this.ownerChange && this.ownerChange.until > now ? this.ownerChange.text : "";
    this.missionNote.textContent = [lowText, change, mockText].filter(Boolean).join(" ");
    this.missionNote.hidden = !this.missionNote.textContent;
  }

  private ownerText(t: TracksState): string {
    const o = t.owner;
    if (!o) return "沒有人";
    if (o.hold === "stop") return `已停止（人按停；${fmt(o.until_s, 1, " s")} 內導航不能重新開車）`;
    return `${SOURCE_ZH[o.source] ?? o.source}${o.turn_id ? `（轉向 ${o.turn_id}）` : ""}`;
  }

  /** 頭由誰控制；醒著閒置時標出來源，頭自己在動不是故障（ADR-0031） */
  private headOwnerText(t: TracksState): string {
    const head = t.head!;
    const hold = head.hold_until_s ? `（手動再 ${head.hold_until_s.toFixed(1)} s）` : "";
    if (head.owner === "conversation" && t.awake?.idle_pose === "talk")
      return "醒著閒置：對話姿勢＋東張西望（頭自己在動是正常的）";
    return `${OWNER[head.owner] ?? head.owner}${hold}`;
  }

  private renderStatus(t: TracksState): void {
    const h = t.heading;
    const dk = t.duckd;
    const head = t.head;
    const volts = t.wheels.map((w) => w.voltage).filter((v): v is number => v !== null);
    const temps = t.wheels.map((w) => w.temperature).filter((v): v is number => v !== null);
    const items: [string, string, boolean?][] = [
      ["duckd", t.reason && !t.available && /連不上/.test(t.reason) ? "連不上" : `履帶 ${dk?.state ?? "—"}`, !!t.reason && /連不上/.test(t.reason)],
      ["對話", `${PRESENCE[t.presence ?? ""] ?? t.presence ?? "—"} · 自動接手 ${dk?.auto_engage ?? "—"}`],
      ["頭", head ? this.headOwnerText(t) : dk ? (dk.engaged ? "出力中" : dk.parked ? "停放" : "沒出力") : "—"],
      ["醒著／休息", awakeText(t.awake, t.battery_alert?.warn_v)],
      ["休息時段擋 Nous 動頭", restGuardText(t.awake)],
      [
        "航向（IMU）",
        h
          ? h.ok
            ? `${headingText(h.yaw_deg)} · ${fmt(h.age_s === null ? null : h.age_s * 1000, 0, " ms")} 前 · 零偏 ${h.bias_ready ? fmt(h.bias, 4, " rad/s") : "估算中"}` +
              (h.scale_source === "default" ? " · 比例未校正（1.0）" : h.scale_source === "mock" ? " · mock" : "")
            : (h.reason_text ?? h.reason ?? "不能用")
          : "這版 duckd 沒有航向回饋",
        !h || !h.ok,
      ],
      ...(t.owner_known && t.via === "duckd"
        ? ([["開車", this.ownerText(t), t.owner?.source === "mission" && t.owner?.hold !== "stop"]] as [string, string, boolean][])
        : []),
      ["電壓／溫度", `${volts.length ? Math.min(...volts).toFixed(1) + " V" : "—"} · ${temps.length ? Math.max(...temps) + " °C" : "—"}（驅動舵機）`],
    ];
    const dl = el("dl", "kv");
    for (const [k, v, bad] of items) dl.append(el("dt", undefined, k), el("dd", bad ? "flag" : undefined, v));
    this.statusBox.replaceChildren(dl);
  }

  private renderFeatures(t: TracksState): void {
    if (!t.features) {
      this.featureBox.replaceChildren();
      return;
    }
    const zh: Record<string, string> = { drive: "開車", heading: "IMU 航向回饋", turn: "轉到角度", head: "頭頸", expressions: "表情", imu: "IMU 讀值" };
    const bad = Object.entries(t.features).filter(([k, v]) => !v.ok && !(k === "turn" && /履帶出力/.test(v.reason ?? "")));
    const box = el("div");
    if (bad.length) {
      const ul = el("ul", "small feature-list");
      for (const [k, v] of bad) ul.appendChild(el("li", undefined, `${zh[k] ?? k}不能用：${v.reason ?? "原因不明"}`));
      box.appendChild(ul);
    }
    this.featureBox.replaceChildren(box);
  }

  private renderTurn(t: TracksState): void {
    const tr = t.turn;
    if (this.turnId && tr && tr.turn_id === this.turnId && !tr.active) this.stopTurn();
    if (tr && !tr.active && tr.result === "heartbeat_lost" && this.myTurns.has(tr.turn_id) && !this.lostSeen.has(tr.turn_id)) {
      this.lostSeen.add(tr.turn_id);
      this.onHeartbeatLost();
    }
    if (!tr) {
      this.turnInfo.textContent = this.f("turn").ok ? "" : `不能轉到角度：${this.f("turn").reason ?? ""}`;
      return;
    }
    this.turnInfo.textContent = tr.active
      ? `轉向中：目標 ${fmt(tr.target_deg, 0, "°")}，已轉 ${fmt(tr.turned_deg, 1, "°")}，還差 ${fmt(tr.remaining_deg, 1, "°")}（最多 ${fmt(tr.timeout_s, 0, " s")}）`
      : `上一次轉向：目標 ${fmt(tr.target_deg, 0, "°")}，轉了 ${fmt(tr.turned_deg, 1, "°")}（陀螺儀量的）· ${TURN_RESULT[tr.result ?? ""] ?? tr.result ?? "—"}${tr.detail ? `：${tr.detail}` : ""}`;
  }

  private renderHead(t: TracksState): void {
    const f = this.f("head");
    const head = t.head;
    const auto = t.last_look?.auto_engaged ? " · 上一次拖滑桿時頭本來沒出力，duckd 照對話的方式接手了" : "";
    this.headNote.textContent = f.ok ? (head ? `現在聽：${OWNER[head.owner] ?? head.owner}${auto}` : "") : `不能動頭：${f.reason ?? ""}`;
    this.headNote.className = f.ok ? "small" : "note note-warn";
    for (const h of HEAD) {
      const sl = this.sliders.get(h.key)!;
      const b = head?.bounds_deg?.[h.key];
      sl.input.disabled = !f.ok || !b;
      if (b) {
        sl.input.min = String(Math.ceil(b[0]));
        sl.input.max = String(Math.floor(b[1]));
        sl.lo.textContent = `${Math.ceil(b[0])}`;
        sl.hi.textContent = `${Math.floor(b[1])}`;
      }
      const act = head?.actual_deg?.[h.key];
      sl.actual.textContent = act === undefined || act === null ? "實際 —" : `實際 ${act.toFixed(0)}°`;
      // 沒在拖的時候，滑桿跟著目標走（對話、Nous 轉頭時也看得到）
      if (!this.dragging && !this.lookDirty && !this.lookTimer && document.activeElement !== sl.input) {
        const goal = head?.goal_deg?.[h.key] ?? act;
        if (goal !== undefined && goal !== null) sl.input.value = String(Math.round(goal));
      }
      sl.val.textContent = `目標 ${sl.input.value}°`;
    }
    this.centerBtn.disabled = !f.ok || !head;
  }

  private renderExpr(t: TracksState): void {
    const f = this.f("expressions");
    const anySound = (t.expressions ?? []).some((e) => !!e.sound);
    this.exprNote.textContent = !f.ok
      ? `不能按表情：${f.reason ?? ""}`
      : anySound
        ? "有喇叭標記的表情按了會出聲；靜音、夜間等情況鴨子不出聲，會顯示原因。表情維持 5 秒，之後回到對話狀態的表情；快沒電的警示永遠優先。"
        : "表情維持 5 秒，之後回到對話狀態的表情。";
    this.exprNote.className = f.ok ? "small" : "note note-warn";
    this.renderExprButtons();
    const eyes = t.eyes;
    const last = t.last_express ?? this.lastExpr;
    const lines: HTMLElement[] = [];
    if (eyes) {
      const src = eyes.expression_source ? `（${EXPR_SOURCE[eyes.expression_source] ?? eyes.expression_source}${eyes.expression_until_s ? `，剩 ${eyes.expression_until_s.toFixed(1)} 秒` : ""}）` : "";
      const name = (t.expressions ?? []).find((e) => e.id === eyes.expression)?.name_zh ?? eyes.expression ?? "—";
      lines.push(el("p", undefined, `現在的表情：${name}${src}${eyes.panel === "mock" ? " · mock：沒有眼睛" : ""}`));
    }
    if (last) {
      const nm = (t.expressions ?? []).find((e) => e.id === last.name)?.name_zh ?? last.name;
      lines.push(el("p", undefined, `上一次按「${nm}」 · 眼睛：${last.eyes.ok ? `已切換 ${fmt(last.eyes.seconds, 0, " 秒")}` : "沒有切換"}`));
      const sd = last.sound;
      const why = soundReasonText(sd.reason);
      const text =
        sd.played === true
          ? `聲音：開始播了（第一段聲音已寫進播放裝置${sd.waited_ms !== undefined && sd.waited_ms !== null ? `，等了 ${sd.waited_ms} ms` : ""}；沒有麥克風回讀，不保證喇叭真的有聲音）`
          : sd.played === false
            ? `聲音：沒有出聲（${why || "原因不明"}）`
            : `聲音：不知道有沒有出聲（${why || "沒有回報"}）`;
      lines.push(el("p", sd.played === true ? undefined : "muted", text));
    }
    this.exprResult.replaceChildren(...lines);
  }

  private renderWheels(t: TracksState): void {
    const c = t.calibration;
    const sign = (v: number | null) => (v === null ? "—" : v > 0 ? "+1" : "−1");
    this.calib.replaceChildren(
      !c
        ? el("p", "note note-warn", "伺服器沒有回報方向校正（舊版伺服器）。")
        : c.calibrated
          ? el("p", "small", `方向校正：左 ID ${c.left_id}（${sign(c.left_sign)}）、右 ID ${c.right_id}（${sign(c.right_sign)}）。來源：${c.source ?? "—"}${c.path.startsWith("（") ? c.path : `（${c.path}）`}`)
          : el("p", "note note-warn", `${c.reason ?? "方向未校正"}。校正前履帶不出力、不開車。`),
    );
    const table = el("table", "ptable");
    const head = el("tr");
    for (const h of ["舵機", "出力", "m/s", "rpm", "負載%", "mA", "°C", "V", "旗標"]) head.appendChild(el("th", undefined, h));
    table.appendChild(el("thead")).appendChild(head);
    const body = el("tbody");
    for (const w of t.wheels) {
      const tr = el("tr");
      const hot = w.temperature !== null && w.temperature >= t.limits.temp_warn_c;
      tr.append(
        el("td", undefined, `${w.id} ${w.zh}`),
        el("td", undefined, w.torque === null ? "—" : w.torque ? "是" : "否"),
        el("td", undefined, fmt(w.speed_mps, 3)),
        el("td", undefined, fmt(w.rpm, 1)),
        el("td", undefined, fmt(w.load_pct, 1)),
        el("td", undefined, fmt(w.current_ma, 0)),
        el("td", hot ? "flag" : undefined, w.temperature === null ? "—" : String(w.temperature)),
        el("td", undefined, fmt(w.voltage, 1)),
        el("td", w.status.length ? "flag" : undefined, w.status.length ? w.status.join("、") : w.mode !== null && w.mode !== 1 ? `模式 ${w.mode}（不是輪模式）` : "—"),
      );
      body.appendChild(tr);
    }
    table.appendChild(body);
    this.table.replaceChildren(table, el("p", "muted small", t.unverified));
  }
}
