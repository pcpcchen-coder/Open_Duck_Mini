// 「電力」分頁的電壓歷史記錄：伺服器每 3 分鐘記一筆（servo_console/voltage_log.py），這裡只負責看。
// 沒有讀值的時段（關機、舵機沒電）斷開，不補線。
import { drawChart, timeAt } from "./charts";
import type { VoltageHistory, VoltageRow } from "./types";

const RANGES: [string, string][] = [
  ["24h", "24 小時"],
  ["7d", "7 天"],
  ["30d", "30 天"],
  ["90d", "90 天"],
];
const REFRESH_MS = 60_000;

const two = (n: number) => String(n).padStart(2, "0");
export const dayText = (t: number) => {
  const d = new Date(t * 1000);
  return `${d.getMonth() + 1}/${d.getDate()}`;
};
export const clockText = (t: number) => {
  const d = new Date(t * 1000);
  return `${two(d.getHours())}:${two(d.getMinutes())}`;
};

/** x 軸刻度：24 小時每 4 小時一格，其他對齊當地的半夜 */
export function ticks(from: number, to: number): { t: number; label: string }[] {
  const out: { t: number; label: string }[] = [];
  const days = (to - from) / 86_400;
  const d = new Date(from * 1000);
  d.setHours(0, 0, 0, 0);
  const step = days <= 7 ? 1 : days <= 30 ? 5 : 15;
  while (d.getTime() / 1000 <= to) {
    const t = d.getTime() / 1000;
    if (t >= from) out.push({ t, label: days <= 1 && d.getHours() !== 0 ? clockText(t) : dayText(t) });
    if (days <= 1) d.setHours(d.getHours() + 4);
    else d.setDate(d.getDate() + step);
  }
  return out;
}

export class VoltagePanel {
  private range = "24h";
  private data: VoltageHistory | null = null;
  private error: string | null = null;
  private loadedAt = -Infinity;
  private loading = false;
  private again = false;
  private cursor: number | null = null; // rows 的索引
  private marks: { value: number; color: string; label: string }[] = [];
  private canvas: HTMLCanvasElement;

  constructor(
    private root: HTMLElement,
    private fetchRange: (range: string) => Promise<VoltageHistory>,
    private onRange: (range: string) => void = () => {},
  ) {
    this.canvas = this.q<HTMLCanvasElement>("#chart-vh");
    for (const [key, label] of RANGES) {
      const b = document.createElement("button");
      b.type = "button";
      b.textContent = label;
      b.dataset.range = key;
      b.addEventListener("click", () => {
        this.range = key;
        this.data = null;
        this.cursor = null;
        this.loadedAt = -Infinity;
        this.render();
        this.onRange(key);
        void this.poll();
      });
      this.q("#vh-ranges").appendChild(b);
    }
    const point = (e: PointerEvent) => this.pointAt(e.clientX - this.canvas.getBoundingClientRect().left);
    this.canvas.addEventListener("pointermove", point);
    this.canvas.addEventListener("pointerdown", point);
    this.canvas.addEventListener("pointerleave", (e) => e.pointerType === "mouse" && this.setCursor(null));
    this.canvas.addEventListener("keydown", (e) => {
      const n = this.data?.rows.length ?? 0;
      const step = e.key === "ArrowLeft" ? -1 : e.key === "ArrowRight" ? 1 : 0;
      if (!n || !step) return;
      e.preventDefault();
      this.setCursor(this.cursor === null ? n - 1 : Math.min(n - 1, Math.max(0, this.cursor + step)));
    });
    this.render();
  }

  private q<T extends HTMLElement>(sel: string): T {
    return this.root.querySelector<T>(sel)!;
  }

  /** 分頁開著時常常呼叫；一分鐘才真的問一次 */
  async poll(): Promise<void> {
    if (performance.now() - this.loadedAt < REFRESH_MS) return;
    if (this.loading) {
      this.again = true;
      return;
    }
    this.loading = true;
    this.loadedAt = performance.now();
    const range = this.range;
    try {
      const data = await this.fetchRange(range);
      if (range === this.range) {
        const at = this.cursor === null ? null : this.data?.rows[this.cursor]?.t;
        this.data = data;
        this.error = null;
        const i = at == null ? -1 : data.rows.findIndex((r) => r.t === at);
        this.cursor = i < 0 ? null : i;
      }
    } catch (err) {
      if (range === this.range) this.error = err instanceof Error ? err.message : String(err);
      this.loadedAt = performance.now() - REFRESH_MS + 5_000; // 失敗：5 秒後再試
    } finally {
      this.loading = false;
    }
    this.render();
    if (this.again) {
      this.again = false;
      await this.poll();
    }
  }

  /** 門檻線：控制台的警告、停止（調校模式用），和 duckd 的電池預警（平常用；舊版 duckd 沒有就不畫） */
  draw(warnV: number, stopV: number, alertV: number | null): void {
    this.marks = [
      ...(alertV === null ? [] : [{ value: alertV, color: "--warn-ink", label: "電池預警" }]),
      { value: warnV, color: "--warn-ink", label: "調校模式警告" },
      { value: stopV, color: "--danger", label: "調校模式停止" },
    ];
    this.drawCanvas();
  }

  private pointAt(px: number): void {
    const d = this.data;
    if (!d?.rows.length) return;
    const t = timeAt(this.canvas, px, [d.from, d.to]);
    let best = 0;
    d.rows.forEach((r, i) => {
      if (Math.abs(this.mid(r) - t) < Math.abs(this.mid(d.rows[best]) - t)) best = i;
    });
    // 指到沒有讀值的地方就說沒有，不借旁邊的數字
    this.setCursor(Math.abs(this.mid(d.rows[best]) - t) <= Math.max(d.bin_s, (d.to - d.from) / 200) ? best : null, true);
  }

  private setCursor(i: number | null, hovering = false): void {
    this.cursor = i;
    this.drawCanvas();
    this.readout(hovering);
  }

  private mid(r: VoltageRow): number {
    return Math.min(r.t + this.data!.bin_s / 2, this.data!.to);
  }

  private rowText(r: VoltageRow, bin: number): string {
    const chg = r.chg === null ? "不知道有沒有在充電" : r.chg ? "充電中" : "沒有在充電";
    const when = `${dayText(r.t)} ${clockText(r.t)}${bin > 60 ? `～${clockText(r.t + bin)}` : ""}`;
    return `${when}：平均 ${r.v.toFixed(2)} V（最低 ${r.lo.toFixed(1)}、最高 ${r.hi.toFixed(1)}）・${chg}${r.uv ? `・Pi 供電不足 ${r.uv} 秒` : ""}`;
  }

  private readout(hovering = false): void {
    const d = this.data;
    const out = this.q("#vh-readout");
    if (!d) out.textContent = "";
    else if (this.cursor !== null) out.textContent = this.rowText(d.rows[this.cursor], d.bin_s);
    else if (hovering) out.textContent = "這段時間沒有讀值";
    else if (d.latest) out.textContent = `最後一筆　${this.rowText(d.latest, d.step_s)}`;
    else out.textContent = "";
  }

  private drawCanvas(): void {
    const d = this.data;
    const times: number[] = [];
    const rows: (VoltageRow | null)[] = [];
    const periods: { from: number; to: number; color: string }[] = [];
    d?.rows.forEach((r, i) => {
      if (i > 0 && r.t - d.rows[i - 1].t > d.bin_s) {
        times.push(r.t - 1);
        rows.push(null); // 中間缺格：斷開
      }
      times.push(this.mid(r));
      rows.push(r);
      if (!r.chg) return;
      const last = periods[periods.length - 1];
      if (last && last.to === r.t) last.to = r.t + d.bin_s;
      else periods.push({ from: Math.max(r.t, d.from), to: r.t + d.bin_s, color: "--ok" });
    });
    for (const p of periods) p.to = Math.min(p.to, d!.to);
    const pick = (f: (r: VoltageRow) => number) => rows.map((r) => (r ? f(r) : null));
    const now = Date.now() / 1000;
    drawChart(this.canvas, times, [{ label: "電池", values: pick((r) => r.v), color: "--accent", band: { lo: pick((r) => r.lo), hi: pick((r) => r.hi) } }], {
      unit: "V",
      digits: 1,
      minSpan: 0.6,
      marks: this.marks,
      empty: this.error ? "讀不到歷史" : d ? "這段時間沒有讀值" : "讀取中…",
      span: d ? [d.from, d.to] : [now - 1, now],
      ticks: d ? ticks(d.from, d.to) : [],
      periods,
      cursor: d && this.cursor !== null ? this.mid(d.rows[this.cursor]) : null,
    });
  }

  private render(): void {
    const d = this.data;
    this.root.querySelectorAll<HTMLButtonElement>("[data-range]").forEach((b) => {
      b.setAttribute("aria-pressed", String(b.dataset.range === this.range));
    });
    this.q("#vh-mock").hidden = !d?.mock;
    const notes = [];
    if (this.error) notes.push(`讀不到歷史：${this.error}${d ? "（下面是之前讀到的）" : ""}`);
    if (d?.error) notes.push(`現在記不進去：${d.error}`);
    if (d?.why) notes.push(`現在讀不到電壓：${d.why}`);
    if (d) {
      const uv = d.rows.reduce((a, r) => a + r.uv, 0);
      notes.push(`每 ${d.step_s / 60} 分鐘記一筆，留 ${d.keep_days} 天；沒開這個網頁也會記，頭放鬆時也會記（沒有出力，電壓會略高）。空白是沒有讀值（關機、舵機沒電），不是 0 V。`);
      notes.push(`這段期間有電壓讀值時，Pi 供電不足共 ${uv} 秒（Pi 量不到自己的輸入電壓，只有這個旗標）。`);
    }
    this.q("#vh-note").textContent = notes.join(" ");
    this.table(d);
    this.drawCanvas();
    this.readout();
  }

  private table(d: VoltageHistory | null): void {
    const table = document.createElement("table");
    table.className = "ptable";
    const row = (tag: "th" | "td", cells: string[]) => {
      const tr = table.insertRow();
      for (const c of cells) tr.appendChild(document.createElement(tag)).textContent = c;
    };
    row("th", ["日期", "最低 V", "最高 V", "有充電紀錄"]);
    for (const x of [...(d?.days ?? [])].reverse()) row("td", [x.day, x.lo.toFixed(1), x.hi.toFixed(1), x.charged ? "有" : "—"]);
    this.q("#vh-table").replaceChildren(table);
  }
}
