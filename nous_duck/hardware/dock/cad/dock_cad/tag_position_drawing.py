"""標籤貼在上椅背的位置（示意圖）。尺寸取自 `params.py` 與 `tag_sheet.py`。

    python -m dock_cad.tag_position_drawing ../images/tag_position.png

開發工具：需要 matplotlib 與系統中文字型，CI 不跑。
"""
import sys
import cv2
import numpy as np
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib import font_manager
from matplotlib.patches import Rectangle, Polygon, Circle

from . import params as P
from . import tag_sheet as T

names = {f.name for f in font_manager.fontManager.ttflist}
font = next((n for n in ("PingFang TC", "Heiti TC", "Arial Unicode MS", "PingFang HK", "STHeiti") if n in names), None)
print("字型：", font)
plt.rcParams["font.family"] = font
plt.rcParams["axes.unicode_minus"] = False

# 設計檔的數字（mm）
HW, Z0, Z1 = P.BACK_HALF_W, P.MID_TOP_Z, P.UPPER_TOP_Z  # 上椅背
EAVE, RIDGE = P.ROOF_EAVE_Z, P.ROOF_RIDGE_Z
ZC = P.TAG_CENTER_Z
BLACK, GAP, SW, SH = T.BLACK_MM, T.PITCH_MM, T.STRIP_W, T.STRIP_H
OLD = P.TAG_BLACK_SIZE * 10 / 8 / 2 + P.TAG_RECESS_MARGIN  # 原本對位框內緣半邊
SEAM = 7.0  # 縫線溝離邊

d = cv2.aruco.getPredefinedDictionary(cv2.aruco.DICT_APRILTAG_36h11)
tag = {i: cv2.aruco.generateImageMarker(d, i, 8) for i in (100, 101)}

BLUE, BLUE2, RED, ORANGE = "#5f87a3", "#8fb0c6", "#9c3d3d", "#d9a54a"
fig = plt.figure(figsize=(16, 9), dpi=150)
fig.suptitle("甲方案：標籤貼在上椅背的位置（站在充電座正前方看）", fontsize=22, y=0.965)
ax0 = fig.add_axes([0.03, 0.10, 0.27, 0.78]); ax = fig.add_axes([0.33, 0.10, 0.65, 0.78])

def strip(a, lw):
    a.add_patch(Rectangle((-SW / 2, ZC - SH / 2), SW, SH, fc="white", ec="#222", lw=lw, zorder=5))
    for i, cx in ((100, -GAP / 2), (101, GAP / 2)):
        a.imshow(tag[i], cmap="gray", vmin=0, vmax=255, interpolation="nearest", zorder=6,
                 extent=(cx - BLACK / 2, cx + BLACK / 2, ZC - BLACK / 2, ZC + BLACK / 2))

# ── 左：整座（示意）
a = ax0
a.add_patch(Rectangle((-184, 0), 84, 126, fc=BLUE2, ec="#223")); a.add_patch(Rectangle((100, 0), 84, 126, fc=BLUE2, ec="#223"))
a.add_patch(Rectangle((-HW, 0), 2 * HW, Z0, fc=BLUE, ec="#223"))
a.add_patch(Rectangle((-78, 154), 156, 99, fc=ORANGE, ec="#223"))
a.add_patch(Rectangle((-HW, Z0), 2 * HW, Z1 - Z0, fc="#cfe0ec", ec="#c0392b", lw=3, zorder=4))
a.add_patch(Polygon([(-HW, Z1), (-HW, EAVE), (0, RIDGE), (HW, EAVE), (HW, Z1)], fc=RED, ec="#223"))
a.add_patch(Circle((0, 468), 16, fc="#ffe27a", ec="#223"))
strip(a, 0.8)
a.plot([-215, 215], [0, 0], color="#222", lw=1.5)
a.annotate("", xy=(-205, ZC), xytext=(-205, 0), arrowprops=dict(arrowstyle="<->", color="#222"))
a.text(-212, ZC / 2, "黑框正中間離地 340", rotation=90, va="center", ha="right", fontsize=12)
a.plot([-205, -HW], [ZC, ZC], color="#222", lw=0.8, ls=":")
a.text(0, 205, "V 形座", ha="center", va="center", fontsize=12)
a.text(0, 484, "", ha="center")
a.annotate("上椅背\n（紅框，右圖放大）", xy=(HW, 395), xytext=(125, 470), fontsize=12, ha="left", va="center",
           arrowprops=dict(arrowstyle="->", color="#c0392b"), color="#c0392b")
a.text(0, -30, "整座（示意，沒照比例畫扶手）", ha="center", fontsize=12, color="#444")
a.set_xlim(-250, 250); a.set_ylim(-50, 530); a.set_aspect("equal"); a.axis("off")

# ── 右：上椅背放大
a = ax
a.add_patch(Rectangle((-HW, Z1), 2 * HW, 40, fc=RED, ec="#223", alpha=0.85))
a.add_patch(Rectangle((-HW, Z0 - 40), 2 * HW, 40, fc=BLUE, ec="#223", alpha=0.85))
a.text(0, Z1 + 20, "屋頂", ha="center", va="center", fontsize=15, color="white")
a.text(0, Z0 - 27, "中椅背", ha="center", va="center", fontsize=15, color="white")
a.add_patch(Rectangle((-HW, Z0), 2 * HW, Z1 - Z0, fc="#cfe0ec", ec="#223", lw=2))
# 縫線溝（離邊 7）與原本的對位框（127 見方）
a.add_patch(Rectangle((-HW + SEAM, Z0 + SEAM), 2 * (HW - SEAM), Z1 - Z0 - 2 * SEAM, fc="none", ec="#7c93a3", lw=1.2))
a.add_patch(Rectangle((-OLD, ZC - OLD), 2 * OLD, 2 * OLD, fc="none", ec="#44586a", lw=1.6, ls=(0, (5, 3))))
strip(a, 1.5)
top, bot = ZC + SH / 2, ZC - SH / 2

def dim(x0, y0, x1, y1, text, tx, ty, ha="left", va="center", c="#c0392b", fs=15):
    a.annotate("", xy=(x1, y1), xytext=(x0, y0), arrowprops=dict(arrowstyle="<->", color=c, lw=1.8), zorder=9)
    a.text(tx, ty, text, ha=ha, va=va, fontsize=fs, color=c, zorder=9, bbox=dict(fc="white", ec="none", alpha=0.85, pad=1.5))

dim(0, top, 0, Z1, "上緣到屋頂接縫 33 mm", 4, (top + Z1) / 2 + 5)
dim(0, Z0, 0, bot, "下緣到底邊 33 mm", 4, (Z0 + bot) / 2 - 5)
dim(-40, top, -40, ZC + OLD, "約 17", -44, (top + ZC + OLD) / 2, ha="right", c="#1f5fa8", fs=13)
dim(-40, ZC - OLD, -40, bot, "約 17", -44, (bot + ZC - OLD) / 2, ha="right", c="#1f5fa8", fs=13)
for sgn, ha in ((-1, "right"), (1, "left")):
    a.annotate("左右各露出約 3 mm 椅背" if sgn < 0 else "", xy=(sgn * (HW - 1.5), ZC), xytext=(sgn * 118, ZC),
               fontsize=14, color="#c0392b", ha=ha, va="center", arrowprops=dict(arrowstyle="->", color="#c0392b", lw=1.8))
a.text(118, ZC, " 約 3 mm", fontsize=14, color="#c0392b", ha="left", va="center")
for i, cx, side in ((100, -GAP / 2, "左"), (101, GAP / 2, "右")):
    a.text(cx, Z0 - 58, f"{side}邊：{i} 號", ha="center", va="center", fontsize=17, weight="bold")
    a.plot([cx, cx], [Z0 - 50, ZC - BLACK / 2 - 1], color="#222", lw=0.9, ls=":", zorder=8)
a.annotate("原本的對位框（淺溝）\n上、下橫溝各露出約 17 mm", xy=(OLD - 12, ZC + OLD), xytext=(125, Z1 + 26), fontsize=13, color="#1f5fa8",
           ha="left", va="center", arrowprops=dict(arrowstyle="->", color="#1f5fa8"))
a.annotate("縫線溝（紙會蓋過左右兩條，拉平跨過去）", xy=(HW - SEAM, Z0 + 16), xytext=(125, Z0 - 22), fontsize=13, color="#44586a",
           ha="left", va="center", arrowprops=dict(arrowstyle="->", color="#44586a"))
a.text(-HW - 6, top + 3, "紙上「這一邊朝上」↑", ha="right", va="bottom", fontsize=13)
a.text(-HW - 6, Z1 - 4, "上椅背 200 × 160 mm", ha="right", va="top", fontsize=13, color="#444")
a.text(-HW - 6, bot - 3, "紙條約 194 × 94 mm\n兩張不要剪開", ha="right", va="top", fontsize=13, color="#444")
a.set_xlim(-235, 300); a.set_ylim(Z0 - 72, Z1 + 48); a.set_aspect("equal"); a.axis("off")

fig.text(0.5, 0.035, "尺寸取自充電座設計檔，不是實量；貼的時候以「上下置中、左右置中」為準。標籤圖樣是真的 100、101 號。只在合成畫面與模擬驗證過，沒有實機。",
         ha="center", fontsize=12.5, color="#444")
fig.savefig(sys.argv[1], facecolor="white")
print("紙條", round(SW, 2), "×", round(SH, 2), "；上緣留", round(Z1 - top, 2), "；左右留", round(HW - SW / 2, 2), "；對位框橫溝露出", round(ZC + OLD - top, 2))
