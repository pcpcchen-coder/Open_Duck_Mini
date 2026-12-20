// 「家」分頁地圖的文字標籤：先收集，最後照重要程度放，疊在一起時換位置，放不下的次要標籤就不畫。
// 整合線 2026-12-20 試用後的意見：家門口一帶「hallway／現在的家／鴨子／目的地」的字疊在一起看不清楚。

type Box = [number, number, number, number]; // x0, y0, x1, y1

interface Req {
  text: string;
  x: number;
  y: number;
  color: string;
  prio: number;
  fixed: boolean;
  gap: number;
}

/** 重要程度：越大越先放，放不下也照畫（目的地、鴨子） */
export const PRIO = { must: 3, high: 2, normal: 1, low: 0 } as const;

export class MapLabels {
  private q: Req[] = [];
  private blocks: Box[] = [];

  reset(): void {
    this.q = [];
    this.blocks = [];
  }

  /** 標一個點：(x, y) 是點的位置（畫面像素），gap 是離點多遠。fixed＝只放在 (x, y)（例如房間名稱在角落） */
  add(text: string, x: number, y: number, color: string, prio: number, opts: { fixed?: boolean; gap?: number } = {}): void {
    this.q.push({ text, x, y, color, prio, fixed: !!opts.fixed, gap: opts.gap ?? 6 });
  }

  /** 不讓標籤蓋住的地方（鴨子、目的地的圈） */
  block(x: number, y: number, r: number): void {
    this.blocks.push([x - r, y - r, x + r, y + r]);
  }

  flush(ctx: CanvasRenderingContext2D, w: number, h: number): void {
    const placed: Box[] = [...this.blocks];
    const hit = (b: Box, list: Box[]) => list.some((o) => b[0] < o[2] && b[2] > o[0] && b[1] < o[3] && b[3] > o[1]);
    const inside = (b: Box) => b[0] >= 0 && b[1] >= 0 && b[2] <= w && b[3] <= h;
    const fh = parseInt(ctx.font, 10) || 11;
    const order = this.q.map((r, i) => ({ r, i })).sort((a, b) => b.r.prio - a.r.prio || a.i - b.i);
    for (const { r } of order) {
      const tw = ctx.measureText(r.text).width;
      const g = r.gap;
      // 候選位置（文字左上角）：右上、右下、左上、左下、正上、正下
      const cands: [number, number][] = r.fixed
        ? [[r.x, r.y - fh]]
        : [
            [r.x + g, r.y - g - fh],
            [r.x + g, r.y + g],
            [r.x - g - tw, r.y - g - fh],
            [r.x - g - tw, r.y + g],
            [r.x - tw / 2, r.y - g - fh - 4],
            [r.x - tw / 2, r.y + g + 4],
          ];
      const boxes = cands.map(([x, y]): Box => [x - 1, y - 1, x + tw + 1, y + fh + 2]);
      let pick = boxes.find((b) => inside(b) && !hit(b, placed));
      if (!pick && r.prio >= PRIO.must) pick = boxes.find(inside) ?? boxes[0];
      if (!pick) continue; // 次要標籤放不下就不畫
      placed.push(pick);
      ctx.fillStyle = r.color;
      ctx.textBaseline = "top";
      ctx.fillText(r.text, pick[0] + 1, pick[1] + 1);
      ctx.textBaseline = "alphabetic";
    }
    this.reset();
  }
}
