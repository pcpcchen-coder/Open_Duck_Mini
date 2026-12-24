// 簡單的時間序列折線圖（canvas，不用圖表函式庫）：電力頁的電池電壓、電流、溫度趨勢。
export interface Series {
  label: string;
  values: (number | null)[];
  color: string; // CSS 變數名稱（例如 --accent）或顏色
  band?: { lo: (number | null)[]; hi: (number | null)[] }; // 範圍帶（例如舵機電壓最低～最高）
}

export interface ChartOptions {
  unit: string;
  digits: number;
  minSpan: number; // y 軸最小跨度，避免雜訊被放大成大起伏
  marks?: { value: number; color: string; label: string }[]; // 門檻線
  empty?: string; // 沒有資料時的字
  /** 長期歷史用：固定的時間範圍、x 軸刻度、標記時段（例如充電中）、游標。沒給就是「幾分鐘前～現在」 */
  span?: [number, number];
  ticks?: { t: number; label: string }[];
  periods?: { from: number; to: number; color: string }[];
  cursor?: number | null;
}

const PAD_L = 40;
const PAD_R = 8;

/** 畫布上的 x（CSS 像素）對應的時間；給游標讀值用 */
export function timeAt(canvas: HTMLCanvasElement, px: number, span: [number, number]): number {
  return span[0] + ((px - PAD_L) / Math.max(canvas.clientWidth - PAD_L - PAD_R, 1)) * (span[1] - span[0]);
}

function cssColor(el: Element, c: string): string {
  return c.startsWith("--") ? getComputedStyle(el).getPropertyValue(c).trim() || "#888" : c;
}

export function drawChart(canvas: HTMLCanvasElement, times: number[], series: Series[], opt: ChartOptions): void {
  const dpr = Math.min(window.devicePixelRatio || 1, 2);
  const w = canvas.clientWidth;
  const h = canvas.clientHeight;
  if (!w || !h) return;
  canvas.width = Math.round(w * dpr);
  canvas.height = Math.round(h * dpr);
  const ctx = canvas.getContext("2d");
  if (!ctx) return;
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, w, h);
  const ink = cssColor(canvas, "--muted");
  const line = cssColor(canvas, "--line");
  ctx.font = "11px system-ui, sans-serif";

  const all: number[] = [];
  for (const s of series) {
    for (const v of s.values) if (v !== null) all.push(v);
    for (const v of [...(s.band?.lo ?? []), ...(s.band?.hi ?? [])]) if (v !== null) all.push(v);
  }
  for (const m of opt.marks ?? []) all.push(m.value);
  const padL = PAD_L;
  const padR = PAD_R;
  const padT = 8;
  const padB = opt.periods ? 26 : 16; // 標記時段的橫條畫在圖和刻度字之間，不蓋住線
  const pw = w - padL - padR;
  const ph = h - padT - padB;
  if (!series.some((s) => s.values.some((v) => v !== null)) || (!opt.span && times.length < 2)) {
    ctx.fillStyle = ink;
    ctx.fillText(opt.empty ?? "還沒有資料（要連線匯流排）", padL, padT + ph / 2);
    return;
  }
  let lo = Math.min(...all);
  let hi = Math.max(...all);
  if (hi - lo < opt.minSpan) {
    const mid = (hi + lo) / 2;
    lo = mid - opt.minSpan / 2;
    hi = mid + opt.minSpan / 2;
  }
  if (lo < 0 && Math.min(...all) >= 0) {
    // 電流、溫度這類不會是負的：y 軸從 0 開始
    hi -= lo;
    lo = 0;
  }
  const [t0, t1] = opt.span ?? [times[0], times[times.length - 1]];
  const x = (t: number) => padL + ((t - t0) / Math.max(t1 - t0, 1)) * pw;
  const y = (v: number) => padT + (1 - (v - lo) / (hi - lo)) * ph;

  // 格線與 y 軸
  ctx.strokeStyle = line;
  ctx.lineWidth = 1;
  ctx.fillStyle = ink;
  for (const v of [lo, (lo + hi) / 2, hi]) {
    ctx.beginPath();
    ctx.moveTo(padL, y(v));
    ctx.lineTo(w - padR, y(v));
    ctx.stroke();
    ctx.fillText(v.toFixed(opt.digits), 2, y(v) + 4);
  }
  if (opt.ticks) {
    let end = -Infinity;
    for (const k of opt.ticks) {
      const half = ctx.measureText(k.label).width / 2;
      const at = Math.min(Math.max(x(k.t), padL + half), w - padR - half);
      ctx.beginPath();
      ctx.moveTo(x(k.t), padT);
      ctx.lineTo(x(k.t), padT + ph);
      ctx.stroke();
      if (at - half < end + 8) continue; // 窄螢幕：會疊在一起的字不畫，格線照畫
      ctx.fillText(k.label, at - half, h - 3);
      end = at + half;
    }
  } else {
    const minutes = Math.round((t1 - t0) / 60);
    ctx.fillText(minutes >= 1 ? `${minutes} 分鐘前` : `${Math.round(t1 - t0)} 秒前`, padL, h - 3);
    ctx.textAlign = "right";
    ctx.fillText("現在", w - padR, h - 3);
    ctx.textAlign = "left";
  }
  for (const p of opt.periods ?? []) {
    ctx.fillStyle = cssColor(canvas, p.color);
    ctx.fillRect(x(p.from), padT + ph + 3, Math.max(x(p.to) - x(p.from), 1), 5);
  }

  for (const m of opt.marks ?? []) {
    if (m.value < lo || m.value > hi) continue;
    ctx.strokeStyle = cssColor(canvas, m.color);
    ctx.setLineDash([4, 3]);
    ctx.beginPath();
    ctx.moveTo(padL, y(m.value));
    ctx.lineTo(w - padR, y(m.value));
    ctx.stroke();
    ctx.setLineDash([]);
    ctx.fillStyle = cssColor(canvas, m.color);
    ctx.fillText(m.label, padL + 4, y(m.value) - 3);
  }

  for (const s of series) {
    const color = cssColor(canvas, s.color);
    // 連續有值的區段；中間沒有讀值的地方線和範圍帶都斷開，不跨過去
    const runs: number[][] = [];
    times.forEach((_, i) => {
      if (s.values[i] === null) return;
      if (i > 0 && s.values[i - 1] !== null) runs[runs.length - 1].push(i);
      else runs.push([i]);
    });
    if (s.band) {
      ctx.fillStyle = color;
      ctx.globalAlpha = 0.18;
      for (const run of runs) {
        const ok = run.filter((i) => s.band!.lo[i] !== null && s.band!.hi[i] !== null);
        if (!ok.length) continue;
        ctx.beginPath();
        for (const i of ok) ctx.lineTo(x(times[i]), y(s.band.hi[i]!));
        for (const i of ok.reverse()) ctx.lineTo(x(times[i]), y(s.band.lo[i]!));
        ctx.fill();
      }
      ctx.globalAlpha = 1;
    }
    ctx.strokeStyle = color;
    ctx.lineWidth = 2;
    ctx.fillStyle = color;
    for (const run of runs) {
      ctx.beginPath();
      if (run.length === 1) {
        ctx.arc(x(times[run[0]]), y(s.values[run[0]]!), 1.5, 0, Math.PI * 2); // 前後都沒有讀值：畫成一點
        ctx.fill();
        continue;
      }
      for (const i of run) ctx.lineTo(x(times[i]), y(s.values[i]!));
      ctx.stroke();
    }
  }
  if (opt.cursor != null) {
    ctx.strokeStyle = ink;
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.moveTo(x(opt.cursor), padT);
    ctx.lineTo(x(opt.cursor), padT + ph);
    ctx.stroke();
  }
}
