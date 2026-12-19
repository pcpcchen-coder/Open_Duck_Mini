// 拆腿履帶版的「履帶」面板：驅動舵機（ID 與方向照這台車的校正檔）的狀態與速度控制。
// 安全規則都在伺服器（servo_console/tracks.py）：速度上限、加減速斜坡、放開就停（deadman）、緊急停止、過熱／低電壓／堵轉。
// 這裡只負責：按住方向鍵時每 SEND_MS 送一次 drive，放開、離開按鈕、頁面失焦時送 drive_stop。
import type { ConsoleState, TracksState } from "./types";

const SEND_MS = 150; // 伺服器 deadman 0.5 s，要比它短很多

type Send = (action: string, body?: Record<string, unknown>) => Promise<Record<string, unknown> | null>;

function el<K extends keyof HTMLElementTagNameMap>(tag: K, cls?: string, text?: string): HTMLElementTagNameMap[K] {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text !== undefined) e.textContent = text;
  return e;
}

const fmt = (v: number | null | undefined, digits = 1, unit = "") => (v === null || v === undefined ? "—" : `${v.toFixed(digits)}${unit}`);

interface Dir {
  key: string;
  label: string;
  vx: number; // 乘上速度上限
  yaw: number; // 乘上原地轉上限
}

const DIRS: Dir[] = [
  { key: "fwd", label: "▲ 前進", vx: 1, yaw: 0 },
  { key: "left", label: "⟲ 左轉", vx: 0, yaw: 1 },
  { key: "stop", label: "■ 停", vx: 0, yaw: 0 },
  { key: "right", label: "⟳ 右轉", vx: 0, yaw: -1 },
  { key: "back", label: "▼ 後退", vx: -1, yaw: 0 },
];

export class TracksPanel {
  private holding: Dir | null = null;
  private timer = 0;
  private state: TracksState | null = null;
  private readonly status = el("div");
  private readonly calib = el("div");
  private readonly torqueBtn = el("button", "btn");
  private readonly speed = el("select");
  private readonly pad = el("div", "drive-pad");
  private readonly buttons = new Map<string, HTMLButtonElement>();
  private readonly table = el("div", "table-wrap");
  private readonly driveInfo = el("div");
  private readonly warn = el("div");
  private readonly modeNote = el("p", "muted small");

  constructor(
    root: HTMLElement,
    private readonly send: Send,
  ) {
    root.replaceChildren();
    root.appendChild(el("p", "note note-warn", "履帶底盤已經印好、裝到鴨子上（使用者 2026-12-19 自述）。驅動舵機 2026-12-19 改成 40（左）、41（右）、輪模式，架空 T3 用台架工具量過速度單位與方向；這一頁的開車流程（四個方向、deadman）12-19 已在實機架空跑過，還沒有落地（里程是架空時的輪速積分）。落地前一律把車架空。"));
    root.appendChild(this.calib);
    root.appendChild(
      el(
        "p",
        "note note-warn",
        "輪模式的舵機會照最後寫入的速度一直轉。控制台程式被強制結束、Pi 斷電或當機，而舵機電源還在時，軟體停不了車：放開就停、緊急停止都救不到這種情況。Pi 的 5 V 供電問題解決前履帶不落地，台架一律架空，手要放在能切斷舵機電源的實體開關上。",
      ),
    );
    root.appendChild(this.modeNote);
    root.appendChild(this.status);
    const row = el("div", "row-actions");
    this.torqueBtn.type = "button";
    this.torqueBtn.addEventListener("click", () => {
      const on = !this.allTorque();
      if (on && !confirm("履帶出力？請先把車架空或確認前後沒有東西。")) return;
      void this.send("drive_torque", { on });
    });
    const speedLabel = el("label", "toggle", "速度上限 ");
    this.speed.setAttribute("aria-label", "履帶速度上限");
    this.speed.addEventListener("change", () => void this.send("drive_speed", { mps: Number(this.speed.value) }));
    speedLabel.appendChild(this.speed);
    row.append(this.torqueBtn, speedLabel);
    root.appendChild(row);

    for (const d of DIRS) {
      const b = el("button", `btn drive-${d.key}`, d.label);
      b.type = "button";
      b.style.gridArea = d.key;
      if (d.key === "stop") b.addEventListener("click", () => this.release());
      else {
        b.addEventListener("pointerdown", (e) => {
          e.preventDefault();
          b.setPointerCapture(e.pointerId);
          this.hold(d);
        });
        for (const ev of ["pointerup", "pointercancel", "lostpointercapture"] as const) b.addEventListener(ev, () => this.release());
      }
      this.buttons.set(d.key, b);
      this.pad.appendChild(b);
    }
    root.appendChild(el("p", "muted small", "按住方向鍵才會走，放開就照減速斜坡停下（伺服器 0.5 秒沒收到指令也會自己停）。"));
    root.appendChild(this.pad);
    root.appendChild(this.driveInfo);
    root.appendChild(this.warn);
    root.appendChild(el("h3", undefined, "驅動舵機（輪模式）"));
    root.appendChild(this.table);
    const details = el("details", "small muted");
    details.appendChild(el("summary", undefined, "安全規則與限制"));
    const ul = el("ul");
    for (const t of [
      "速度、加減速、放開就停、緊急停止、過熱、低電壓、堵轉，全部在 Pi 上的伺服器判斷；網頁斷線或關掉，伺服器 0.5 秒後自己減速停下。",
      "減速上限 1 m/s²：放開或緊急停止時照斜坡減速，不會急煞；停下後才關扭力。",
      "緊急停止（上方按鈕或 Esc）會讓履帶減速停下並關扭力，頭頸也一起關扭力。",
      "驅動舵機要先設成輪模式（duck_tracks 的 setup，寫 EEPROM）；控制台只讀模式、不改 EEPROM。",
      "髖關節 10／11／20／21 被骨盆架鎖在車上，伺服器不讓它們出力。",
    ]) ul.appendChild(el("li", undefined, t));
    details.appendChild(ul);
    root.appendChild(details);
    // 頁面切走、視窗失焦都當成放開
    window.addEventListener("blur", () => this.release());
    document.addEventListener("visibilitychange", () => document.hidden && this.release());
  }

  private allTorque(): boolean {
    return !!this.state && this.state.wheels.length > 0 && this.state.wheels.every((w) => w.torque === true);
  }

  private canDrive(s: ConsoleState): boolean {
    const t = s.tracks;
    return !!t && this.linked(s) && !s.estop && t.available && !t.drive.estop && this.allTorque();
  }

  // 經 duckd 開車時不用進入調校模式（匯流排一直在 duckd 手上）；借匯流排的開法要先連線
  private linked(s: ConsoleState): boolean {
    return s.tracks?.via === "duckd" ? !s.connected : s.connected;
  }

  private hold(d: Dir): void {
    this.holding = d;
    this.buttons.forEach((b, k) => b.classList.toggle("is-active", k === d.key));
    const tick = () => {
      const t = this.state;
      if (!this.holding || !t) return;
      void this.send("drive", { vx: this.holding.vx * t.limits.speed_mps, yaw: this.holding.yaw * t.limits.yaw_max_rad_s });
    };
    tick();
    clearInterval(this.timer);
    this.timer = window.setInterval(tick, SEND_MS);
  }

  private release(): void {
    const was = this.holding;
    this.holding = null;
    clearInterval(this.timer);
    this.timer = 0;
    this.buttons.forEach((b) => b.classList.remove("is-active"));
    if (was || this.state?.drive.stopped === false) void this.send("drive_stop");
  }

  render(s: ConsoleState): void {
    const t = s.tracks;
    if (!t) return;
    this.state = t;
    this.renderCalibration(t);
    const viaDuckd = t.via === "duckd";
    const ready = this.linked(s) && t.available;
    this.modeNote.textContent = viaDuckd
      ? "經 duckd 開車：不用進入調校模式，匯流排一直在 duckd 手上；開車時照常可以叫醒鴨子對話（頭會抬起、轉向說話的人）。安全判斷都在 duckd。進入調校模式會先讓履帶停下、關扭力。停著 10 秒沒有指令，duckd 自己關扭力，要再按「履帶出力」。"
      : "控制台連線（調校模式）期間由這裡驅動履帶，duckd 不驅動；同一時間只有一個地方能讓車動。結束調校時履帶先停下、關扭力，duckd 收回後也不會自己開動。";
    const dk = t.duckd;
    const duckdLine = viaDuckd && dk
      ? ` duckd：履帶 ${dk.state ?? "—"}；頭${dk.engaged ? "出力中" : dk.parked ? "停放（扭力保持）" : "沒出力"}；對話接手 ${dk.auto_engage ?? "—"}。`
      : "";
    this.status.replaceChildren(
      el(
        "p",
        "note " + (ready ? "muted" : "note-warn"),
        viaDuckd && s.connected
          ? "經 duckd 開車時不用調校模式：先按上方「結束調校」，把匯流排還給 duckd。"
          : !this.linked(s)
            ? "還沒連線匯流排：按上方「進入調校模式」。"
            : t.available
              ? `驅動舵機 ${t.wheels.map((w) => w.id).join("／")} 已連上（輪模式）。${duckdLine}`
              : `履帶不能用：${t.reason ?? "未知原因"}`,
      ),
    );
    const torque = this.allTorque();
    this.torqueBtn.textContent = torque ? "履帶放鬆" : "履帶出力";
    this.torqueBtn.disabled = !ready || (!torque && (!!s.estop || !!t.drive.estop));
    if (this.speed.options.length !== t.limits.speed_choices_mps.length) {
      this.speed.replaceChildren(...t.limits.speed_choices_mps.map((v) => new Option(`${v.toFixed(2)} m/s`, String(v))));
    }
    if (document.activeElement !== this.speed) this.speed.value = String(t.limits.speed_mps);
    const can = this.canDrive(s);
    this.buttons.forEach((b, k) => (b.disabled = k === "stop" ? !ready : !can));
    if (!can && this.holding) this.release();
    const d = t.drive;
    this.driveInfo.replaceChildren(
      el(
        "p",
        "small",
        `指令：前進 ${fmt(d.cmd_vx, 3, " m/s")}、轉 ${fmt(d.cmd_yaw, 2, " rad/s")} · 輸出（斜坡後）左 ${fmt(d.left_mps, 3)}／右 ${fmt(d.right_mps, 3)} m/s` +
          (d.stopped ? " · 停止" : "") +
          (d.deadman ? " · 沒收到指令，減速中" : "") +
          (d.clamped ? " · 已夾到上限" : "") +
          (d.pending_torque_off ? " · 停下後關扭力" : ""),
      ),
      el("p", "muted small", `上限 ${t.limits.speed_mps.toFixed(2)} m/s、原地轉 ${t.limits.yaw_max_rad_s.toFixed(2)} rad/s；加速 ${t.limits.accel_mps2} m/s²、減速 ${t.limits.decel_mps2} m/s²；輪距 ${t.limits.track_width_m} m（設計值）`),
    );
    const warns = [...(d.estop ? [`履帶緊急停止：${d.estop}`] : []), ...t.warnings];
    this.warn.replaceChildren(...warns.map((w) => el("p", "note note-warn", w)));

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

  // 目前用的左右 ID、安裝正負號與來源（伺服器讀 ~/duck/tracks_calibration.json）。沒有校正就明講，不顯示假的正負號。
  private renderCalibration(t: TracksState): void {
    const c = t.calibration;
    const sign = (v: number | null) => (v === null ? "—" : v > 0 ? "+1" : "−1");
    if (!c) {
      this.calib.replaceChildren(el("p", "note note-warn", "伺服器沒有回報方向校正（舊版伺服器）：左右正負號未知，不要開車。"));
      return;
    }
    this.calib.replaceChildren(
      c.calibrated
        ? el("p", "small", `方向校正：左 ID ${c.left_id}（${sign(c.left_sign)}）、右 ID ${c.right_id}（${sign(c.right_sign)}）。來源：${c.source ?? "—"}（${c.path}）`)
        : el("p", "note note-warn", `${c.reason ?? "方向未校正"}。校正前履帶不出力、不開車。`),
    );
  }
}
