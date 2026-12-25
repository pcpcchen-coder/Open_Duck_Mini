// 「電力」分頁的充電：現在有沒有在充、這次充了多少、過去每一次（servo_console/charge_log.py 記，這裡只負責看）。
// 「不知道」和「沒有在充電」分開寫；Wh 是牆上插座送出的電，不換算成電池百分比。
import { drawChart } from "./charts";
import type { ChargeHistory, ChargeNow, ChargeSession } from "./types";
import { clockText, dayText, ticks } from "./voltage_panel";

const REFRESH_MS = 20_000;
/** 先列出最近幾次，其他收起來 */
const SHOWN = 5;

/** 不知道有沒有在充電的原因（duckd dock_plug.why） */
const WHY: Record<string, string> = {
  not_supported: "還沒收到充電座插座的資料（Nous 的插座監看沒開，或還沒連上）",
  expired: "Nous 斷線了，或一陣子沒送插座的資料",
  plug_unknown: "Nous 讀不到充電座的插座，或讀值太舊",
  foreign_load: "插座的功率超過充電座會用的範圍，可能插了別的東西",
  in_mission: "鴨子正在執行任務",
  await_reading: "插座有在供電；等鴨子停下之後的新讀值來確認",
  away_from_dock: "插座有在供電，但鴨子的定位不在充電座上",
};

const duration = (s: number) => {
  const m = Math.max(0, Math.round(s / 60));
  return m < 60 ? `${m} 分` : `${Math.floor(m / 60)} 小時 ${m % 60} 分`;
};
const volts = (v: number | null) => (v === null ? "沒有讀值" : `${v.toFixed(2)} V`);

function voltageText(s: ChargeSession): string {
  if (s.v_start === null && s.v_end === null) return "沒有讀值";
  const text = `${volts(s.v_start)} → ${volts(s.v_end)}`;
  if (s.v_start === null || s.v_end === null) return text;
  const d = s.v_end - s.v_start;
  return `${text}（${d < 0 ? "−" : "+"}${Math.abs(d).toFixed(2)}）`;
}

function table(head: string[], rows: string[][]): HTMLTableElement {
  const t = document.createElement("table");
  t.className = "ptable";
  const add = (tag: "th" | "td", cells: string[]) => {
    const tr = t.insertRow();
    for (const c of cells) tr.appendChild(document.createElement(tag)).textContent = c;
  };
  add("th", head);
  for (const r of rows) add("td", r);
  return t;
}

export class ChargePanel {
  private range = "24h";
  private data: ChargeHistory | null = null;
  private live: ChargeNow | null = null;
  private error: string | null = null;
  private loadedAt = -Infinity;
  private loading = false;

  constructor(
    private card: HTMLElement,
    private history: HTMLElement,
    private fetchRange: (range: string) => Promise<ChargeHistory>,
  ) {
    this.renderHistory();
  }

  setRange(range: string): void {
    this.range = range;
    this.data = null;
    this.loadedAt = -Infinity;
    this.renderHistory();
    void this.poll();
  }

  /** 每次拿到狀態就叫一次 */
  now(c: ChargeNow | null): void {
    if (c?.charging !== this.live?.charging) this.loadedAt = -Infinity; // 剛接上或剛拿開：馬上重抓這次的紀錄
    this.live = c;
    this.renderCard();
  }

  async poll(): Promise<void> {
    if (!this.live || this.loading || performance.now() - this.loadedAt < REFRESH_MS) return;
    this.loading = true;
    this.loadedAt = performance.now();
    const range = this.range;
    try {
      const data = await this.fetchRange(range);
      if (range === this.range) {
        this.data = data;
        this.error = null;
      }
    } catch (err) {
      if (range === this.range) this.error = err instanceof Error ? err.message : String(err);
      this.loadedAt = performance.now() - REFRESH_MS + 5_000; // 失敗：5 秒後再試
    } finally {
      this.loading = false;
    }
    if (range !== this.range) return this.poll(); // 等的時候換了範圍
    this.renderCard();
    this.renderHistory();
  }

  private q(sel: string): HTMLElement {
    return (this.card.querySelector<HTMLElement>(sel) ?? this.history.querySelector<HTMLElement>(sel))!;
  }

  private renderCard(): void {
    const c = this.live;
    this.card.hidden = this.history.hidden = !c; // 雙足、舊版伺服器沒有這一塊
    if (!c) return;
    this.q("#ch-mock").hidden = !this.data?.mock;
    const now = this.q("#ch-now");
    now.textContent = c.charging === null ? "不知道有沒有在充電" : c.charging ? "在家，充電中" : "沒有在充電";
    now.classList.toggle("ok", c.charging === true);
    const parts = [];
    if (c.charging === null) parts.push(c.duckd ? (WHY[c.why ?? ""] ?? "沒有說明原因") : "連不上 duckd");
    // 那顆插座只供電給充電座（使用者 2026-12-25）：有送電就是在家而且接上了；沒送電分不出是不在家還是沒接好
    if (c.charging === false) parts.push(c.plug === "plug_off" ? "插座是關的，充電座沒有電" : "不在充電座上，或是在座上但沒接好");
    if (c.watts !== null) parts.push(`插座 ${c.watts.toFixed(1)} W${c.age_s === null ? "" : `（${Math.round(c.age_s)} 秒前的讀值）`}`);
    this.q("#ch-plug").textContent = parts.join("・");

    const s = this.data?.sessions[0];
    const box = this.q("#ch-session");
    if (!s) return box.replaceChildren();
    const dl = document.createElement("dl");
    dl.className = "kv";
    const ongoing = this.ongoing(s);
    const rows: [string, string][] = [
      [ongoing ? "這次開始" : "上次充電", ongoing ? this.startText(s) : this.whenText(s)],
      [ongoing ? "已經充了" : "充了多久", duration(s.end - s.start)],
      ["插座送出的電（推算）", `約 ${s.wh.toFixed(1)} Wh`],
      ["電池電壓", voltageText(s)],
    ];
    for (const [k, v] of rows) {
      dl.appendChild(document.createElement("dt")).textContent = k;
      dl.appendChild(document.createElement("dd")).textContent = v;
    }
    box.replaceChildren(dl);
  }

  /** 紀錄一分鐘一筆，剛停時還會說「進行中」；以現在的插座讀值為準 */
  private ongoing(s: ChargeSession): boolean {
    return s.ongoing && this.live?.usable === true && this.live.plug === "drawing";
  }

  private startText(s: ChargeSession): string {
    return `${dayText(s.start)} ${clockText(s.start)}${s.start_seen ? "" : "（或更早）"}`;
  }

  private whenText(s: ChargeSession): string {
    const end = this.ongoing(s) ? "現在" : `${dayText(s.end) === dayText(s.start) ? "" : `${dayText(s.end)} `}${clockText(s.end)}${s.end_seen || s.ongoing ? "" : "（之後沒有讀值）"}`;
    return `${this.startText(s)}～${end}`;
  }

  draw(): void {
    const d = this.data;
    const times: number[] = [];
    const watts: (number | null)[] = [];
    d?.rows.forEach((r, i) => {
      if (i > 0 && r.t - d.rows[i - 1].t > d.bin_s) {
        times.push(r.t - 1);
        watts.push(null); // 中間沒有讀值：斷開
      }
      times.push(Math.min(r.t + d.bin_s / 2, d.to));
      watts.push(r.w);
    });
    const now = Date.now() / 1000;
    drawChart(this.history.querySelector<HTMLCanvasElement>("#chart-ch")!, times, [{ label: "插座", values: watts, color: "--ok" }], {
      unit: "W",
      digits: 0,
      minSpan: 15,
      empty: this.error ? "讀不到充電紀錄" : d ? "這段時間沒有插座的讀值" : "讀取中…",
      span: d ? [d.from, d.to] : [now - 1, now],
      ticks: d ? ticks(d.from, d.to) : [],
    });
  }

  private renderHistory(): void {
    const d = this.data;
    const list = this.q("#ch-list");
    if (d?.sessions.length) {
      const items = (from: number, to?: number) => {
        const ul = document.createElement("ul");
        ul.className = "ch-list";
        for (const s of d.sessions.slice(from, to)) {
          const li = ul.appendChild(document.createElement("li"));
          li.appendChild(document.createElement("strong")).textContent = `插座送出約 ${s.wh.toFixed(1)} Wh（推算）`;
          li.append(`　${duration(s.end - s.start)}・${this.whenText(s)}`, document.createElement("br"), `電池 ${voltageText(s)}`);
        }
        return ul;
      };
      list.replaceChildren(items(0, SHOWN));
      if (d.sessions.length > SHOWN) {
        const more = document.createElement("details");
        more.appendChild(document.createElement("summary")).textContent = `更早的 ${d.sessions.length - SHOWN} 次`;
        more.appendChild(items(SHOWN));
        list.appendChild(more);
      }
    } else list.textContent = this.error ? "" : d ? "這段時間沒有充電紀錄。" : "讀取中…";
    this.q("#ch-days").replaceChildren(table(["日期", "插座送出 Wh（推算）"], [...(d?.days ?? [])].reverse().map((x) => [x.day, x.wh.toFixed(1)])));
    const notes = [];
    if (this.error) notes.push(`讀不到充電紀錄：${this.error}${d ? "（上面是之前讀到的）" : ""}`);
    if (d?.error) notes.push(`現在記不進去：${d.error}`);
    const gap = d?.sessions.reduce((a, s) => a + (s.gap_s >= 120 ? s.gap_s : 0), 0) ?? 0;
    if (gap) notes.push(`充電中有 ${duration(gap)}讀不到插座，那段的電沒有算進去，實際會多一點。`);
    notes.push("Wh 是推算的：插座的功率（十幾到幾十秒一筆）乘上時間，不是電表讀數。它是牆上那一端的電，包含變壓器和充電板的損耗，不等於充進電池的電。充電中的電壓會比拿開後高一點。");
    this.q("#ch-note").textContent = notes.join(" ");
    this.draw();
  }
}
