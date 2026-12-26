"""電路板盤點的尺寸資料、外殼外形估算與示意圖（批次 1，還沒有可列印的零件）。

    python board_inventory.py            # 印出估算表
    python board_inventory.py --draw     # 另外重畫 ../images/boards.png（要有中文字型）

長度單位 mm。來源標記：
  [官]   廠商官方尺寸圖或產品頁
  [賣]   賣家或第三方頁面，不是原廠規格書
  [上游] 上游 STL／模型量測
  [圖]   從官方照片量的像素換算，約 ±0.5
  [估]   估計，待卡尺量
網址與查詢日期在 ../README.md §2。
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass, field
from pathlib import Path

# ---------------------------------------------------------------- 外殼的共同假設（[設計]）
WALL = 1.6  # 4 條 0.4 mm 線寬
GAP = 0.5  # 板子四周每邊的間隙
PLA = 1.24e-3  # g/mm³
OPEN = 0.75  # 扣掉通風孔與接頭開口後，表面還剩多少料（[估]）

# ---------------------------------------------------------------- 散熱手算的假設（[估]，沒有量過）
H = 10.0  # W/m²K，自然對流加輻射的概略值
PLA_SOFT_C = 55.0  # PLA 開始變軟，取保守的下緣


@dataclass(frozen=True)
class Board:
    key: str
    name: str
    length: float
    width: float
    below: float  # 板底到外殼內底要留的高度（焊點、螺柱）
    stack: float  # 板厚加最高零件
    above: float  # 最高零件到上蓋（托架是到護欄頂）的餘隙
    closed: bool  # True＝有蓋；False＝開放托架
    holes: tuple[tuple[float, float], ...] = ()
    hole_d: float = 0.0
    #: 接頭：(名稱, x0, y0, x1, y1)，板子左下角是原點
    ports: tuple[tuple[str, float, float, float, float], ...] = field(default=())
    note: str = ""

    def outer(self) -> tuple[float, float, float]:
        side = 2 * (GAP + WALL)
        z = WALL + self.below + self.stack + self.above + (WALL if self.closed else 0.0)
        return self.length + side, self.width + side, z

    def grams(self) -> float:
        """薄殼面積 × 壁厚 × 剩料比例 × 密度。開放托架沒有上面那一片。"""
        a, b, c = self.outer()
        area = a * b * (2 if self.closed else 1) + 2 * c * (a + b)
        return area * WALL * OPEN * PLA


BOARDS = [
    Board(
        "servo", "舵機板（Waveshare Bus Servo Adapter (A) V1.1）",
        42.0, 33.0,  # [官]
        below=3.5, stack=1.6 + 11.0, above=1.5,  # [估] 最高的是 DC 圓座，約 11；餘隙和 case_cad/params.py 相同
        closed=True,
        holes=((2.5, 2.5), (39.5, 2.5), (2.5, 30.5), (39.5, 30.5)), hole_d=2.5,  # [官] 孔距 37 × 28
        ports=(  # [圖]
            ("DC 圓座", 4.9, -1.1, 14.3, 13.7),
            ("端子", 17.1, -0.9, 25.0, 6.2),
            ("USB-C", 27.5, -1.0, 36.5, 7.0),
            ("舵機 1", 5.2, 27.7, 15.7, 32.9),
            ("舵機 2", 17.3, 27.7, 27.8, 32.9),
            ("UART", 29.1, 30.2, 36.9, 33.0),
        ),
        note="有蓋。舵機插頭從正上方插拔，蓋子在那裡開口",
    ),
    Board(
        "bms", "保護板（HW-391，2S 20 A 均衡版）",
        48.0, 20.0,  # [賣]
        below=0.5, stack=3.4 + 3.0, above=0.5,  # [賣] 板含零件 3.4；[估] 焊線再高 3
        closed=True,
        note="有蓋，重點是蓋住裸露焊盤。沒有找到固定孔的資料",
    ),
    Board(
        "charger", "充電板（USB-C 升壓 2S 8.4 V）",
        39.0, 18.0,  # [賣] 1 A、2 A、4 A 版只列一個外形
        below=1.0, stack=6.3, above=0.0,  # [賣]
        closed=False,
        ports=(("USB-C", 31.6, 4.5, 39.5, 13.5),),  # [上游]
        note="開放托架，不加蓋。USB-C 在短邊",
    ),
    Board(
        "imu", "IMU 小板（BNO055，照 Adafruit 2472）",
        26.67, 20.32,  # [官] 1.05 × 0.80 吋
        below=0.0, stack=1.6 + 2.4, above=0.5,  # [估]
        closed=False,
        holes=((2.54, 2.54), (24.13, 2.54), (2.54, 17.78), (24.13, 17.78)), hole_d=2.5,  # [官] 孔距；孔徑 [上游]
        ports=(("排針（6）", 5.7, 0.0, 21.0, 2.5), ("排針（4）", 8.3, 17.8, 18.4, 20.3)),  # [圖]
        note="只做壓線夾，板子的位置與方向不動",
    ),
]


def temp_rise(watts: float, dims: tuple[float, float, float]) -> float:
    """密閉小盒子的外壁平均溫升：ΔT = P ÷（h × 外表面積）。只看數量級。"""
    a, b, c = dims
    return watts / (H * 2 * (a * b + b * c + a * c) * 1e-6)


def report() -> None:
    print("外形估算（含牆）與重量：")
    total = 0.0
    for b in BOARDS:
        a, w, z = b.outer()
        g = b.grams()
        total += g
        print(f"  {b.key:8s} 板 {b.length:g} × {b.width:g}  →  外殼 {a:.1f} × {w:.1f} × {z:.1f}  約 {g:.1f} g")
    print(f"  合計約 {total:.1f} g（不含降壓板，尺寸未知）")

    charger = next(b for b in BOARDS if b.key == "charger")
    dims = (*charger.outer()[:2], charger.outer()[2] + WALL)  # 假設硬是加上蓋子
    print("充電板如果裝進密閉的盒子（輸入功率 × 10 % 當發熱，效率 90 % 是假設）：")
    for label, amps in (("2 A 版", 2.0), ("4 A 版", 4.0)):
        p = 5.0 * amps * 0.10
        d = temp_rise(p, dims)
        print(f"  {label}：約 {p:.1f} W，外壁比周圍高約 {d:.0f} °C；周圍 25 °C 時約 {25 + d:.0f} °C（PLA 約 {PLA_SOFT_C:.0f} °C 開始變軟）")
    pi_w = 5.0 * 1.5
    print(f"降壓板：Pi 與周邊以 5 V 1.5 A 算（假設），效率 85 %（假設）→ 發熱約 {pi_w / 0.85 - pi_w:.1f} W")


def draw(path: Path) -> None:
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.patches import Circle, Rectangle

    plt.rcParams["font.sans-serif"] = ["PingFang TC", "Heiti TC", "Arial Unicode MS", "Noto Sans CJK TC"]
    plt.rcParams["axes.unicode_minus"] = False
    fig, ax = plt.subplots(figsize=(14, 9.6))
    case_c, pcb_c, port_c, dim_c = "#c2571a", "#2f6f4f", "#8a8f98", "#333333"

    def one(b: Board, x: float, y: float, title: str) -> None:
        a, w, z = b.outer()
        m = GAP + WALL
        ax.add_patch(Rectangle((x - m, y - m), a, w, fill=False, ec=case_c, lw=1.8, ls=(0, (5, 3))))
        ax.add_patch(Rectangle((x, y), b.length, b.width, fc="#e3efe8", ec=pcb_c, lw=1.6))
        for name, x0, y0, x1, y1 in b.ports:
            ax.add_patch(Rectangle((x + x0, y + y0), x1 - x0, y1 - y0, fc="#dfe2e6", ec=port_c, lw=1))
            if x1 - x0 > 4 and y1 - y0 > 2:
                ax.text(x + (x0 + x1) / 2, y + (y0 + y1) / 2, name, ha="center", va="center", fontsize=8.5)
        for hx, hy in b.holes:
            ax.add_patch(Circle((x + hx, y + hy), b.hole_d / 2, fc="white", ec=pcb_c, lw=1.2))
        # 尺寸線：板子的長（下）與寬（左）
        yd, xd = y - m - 3.2, x - m - 3.2
        ax.annotate("", (x, yd), (x + b.length, yd), arrowprops=dict(arrowstyle="<->", color=dim_c, lw=1))
        ax.text(x + b.length / 2, yd - 0.8, f"{b.length:g}", ha="center", va="top", fontsize=10, color=dim_c)
        ax.annotate("", (xd, y), (xd, y + b.width), arrowprops=dict(arrowstyle="<->", color=dim_c, lw=1))
        ax.text(xd - 0.8, y + b.width / 2, f"{b.width:g}", ha="right", va="center", fontsize=10, color=dim_c)
        ax.text(x - m, y + b.width + m + 6.2, title, fontsize=12.5, weight="bold", va="bottom")
        ax.text(x - m, y + b.width + m + 1.6, f"外殼約 {a:.0f} × {w:.0f} × 高 {z:.0f}，約 {b.grams():.0f} g",
                fontsize=10.5, color=case_c, va="bottom")
        ax.text(x - m, yd - 5.2, b.note, fontsize=9.5, va="top", color="#444444")

    by = {b.key: b for b in BOARDS}
    one(by["servo"], 8, 62, "① 舵機板：有蓋的盒子")
    ax.text(8 + 42 / 2, 62 + 20, "孔距 37 × 28，Ø2.5", ha="center", fontsize=9, color=pcb_c)
    one(by["bms"], 76, 72, "② 保護板：有蓋，蓋住焊盤")
    one(by["charger"], 8, 14, "③ 充電板：開放托架")
    one(by["imu"], 149, 14, "⑤ IMU：只做壓線夾")

    # 降壓板：尺寸未知，只畫一個問號，不按比例
    x, y = 76, 14
    ax.add_patch(Rectangle((x, y), 48, 20, fill=False, ec="#999999", lw=1.4, ls=":"))
    ax.text(x + 24, y + 10, "尺寸查不到，要量\n（這個框不是比例）", ha="center", va="center", fontsize=11, color="#777777")
    ax.text(x, y + 20 + 8.3, "④ 降壓板 P05C：開放托架", fontsize=12.5, weight="bold", va="bottom")
    ax.text(x, y + 20 + 3.7, "外殼大小等量完才知道", fontsize=10.5, color=case_c, va="bottom")

    ax.add_patch(Rectangle((140, 74), 6, 4, fc="#e3efe8", ec=pcb_c, lw=1.4))
    ax.text(148, 76, "電路板（實線）", va="center", fontsize=10.5)
    ax.add_patch(Rectangle((140, 67), 6, 4, fill=False, ec=case_c, lw=1.6, ls=(0, (4, 2))))
    ax.text(148, 69, "外殼外緣（虛線，估計）", va="center", fontsize=10.5)
    ax.add_patch(Rectangle((140, 60), 6, 4, fc="#dfe2e6", ec=port_c))
    ax.text(148, 62, "接頭，要留開口", va="center", fontsize=10.5)
    ax.plot([140, 160], [54, 54], color=dim_c, lw=3)
    ax.text(150, 52.6, "20 mm", ha="center", va="top", fontsize=10)
    ax.text(0, 114, "電路板與外殼的大小（同一比例，單位 mm）", fontsize=16, weight="bold")
    ax.text(0, 110, "① 的外殼有 CAD，其他還是估計；全部沒有列印過", fontsize=11, color="#555555")
    ax.set_xlim(-4, 190)
    ax.set_ylim(-4, 119)
    ax.set_aspect("equal")
    ax.axis("off")
    path.parent.mkdir(exist_ok=True)
    fig.savefig(path, dpi=110, bbox_inches="tight", facecolor="white")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--draw", action="store_true", help="重畫 ../images/boards.png")
    args = ap.parse_args()
    report()
    if args.draw:
        out = Path(__file__).resolve().parent.parent / "images" / "boards.png"
        draw(out)
        print(f"已畫 {out.name}")
