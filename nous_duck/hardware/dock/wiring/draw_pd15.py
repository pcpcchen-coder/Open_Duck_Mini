"""畫 PD 15 V 版接線圖（開發工具，CI 不跑）：python draw_pd15.py → pd15_wiring.svg

元件值從 ../cad/dock_cad/electrical_pd.py 來。
"""
import sys
from html import escape
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "cad"))
from dock_cad import electrical_pd as P  # noqa: E402

R, K, B, G = "#c62828", "#222", "#1565c0", "#777"
o = []


def k(r):
    return f"{r / 1000:g} kΩ"


def text(x, y, s, size=15, c=K, a="middle", w="normal"):
    for i, t in enumerate(s.split("\n")):
        o.append(f'<text x="{x}" y="{y + i * size * 1.35:.1f}" font-size="{size}" fill="{c}" text-anchor="{a}" font-weight="{w}">{escape(t)}</text>')


def box(x, y, w, h, title, body="", c=K, fill="#fff"):
    o.append(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="7" fill="{fill}" stroke="{c}" stroke-width="2"/>')
    text(x + w / 2, y + 23, title, 15, c, w="bold")
    if body:
        text(x + w / 2, y + 44, body, 13)


def line(pts, c=K, w=3, dash=""):
    d = " ".join(f"{x},{y}" for x, y in pts)
    o.append(f'<polyline points="{d}" fill="none" stroke="{c}" stroke-width="{w}"' + (f' stroke-dasharray="{dash}"' if dash else "") + "/>")


def dot(x, y, c=K):
    o.append(f'<circle cx="{x}" cy="{y}" r="5" fill="{c}"/>')


W, H = 1500, 900
text(W / 2, 34, "充電座 PD 15 V 版接線（設計 v1：還沒做、沒實測）", 22, w="bold")
o.append('<rect x="15" y="55" width="935" height="820" rx="12" fill="#f7f9fc" stroke="#9ab"/>')
o.append('<rect x="1010" y="55" width="475" height="820" rx="12" fill="#fdf8f1" stroke="#cb9"/>')
text(35, 82, "充電座", 18, a="start", w="bold")
text(1030, 82, "鴨子", 18, a="start", w="bold")

YP, YN = 170, 830
# 正極主線（先畫線，再畫方塊蓋住）
line([(150, YP), (980, YP)], R, 4)
line([(980, YP), (1120, YP), (1420, YP), (1420, 420)], R, 4)
# 負極主線
line([(90, 215), (90, YN), (1450, YN)], K, 4)
box(30, 125, 150, 90, "PD 取電板", "固定要 15 V 3 A\nUSB-C 進", R)
box(215, 135, 95, 70, "F1", "PTC ≥ 3.5 A\n耐壓 ≥ 30 V", R)
box(460, 125, 130, 90, "Q1 主開關", "AO4407A\nP-MOSFET", R)
box(640, 125, 130, 90, "INA219", "分流 0.01 Ω\nI²C → D4、D5", R)
text(345, 157, "15V_RAIL", 13, R)

# 5 V 降壓
dot(340, YP, R)
line([(340, YP), (340, 262), (160, 262), (160, 300)], R)
box(110, 300, 150, 72, "5 V 降壓模組", "輸入耐壓 ≥ 28 V\n≥ 0.5 A", K)
line([(185, 372), (185, 470)], R)
text(195, 420, "5 V 經 D1 1N5819\n（燈另經 D2）", 13, R, "start")
line([(125, 372), (125, YN)])
dot(125, YN)
# 電源電壓量測
dot(405, YP, R)
line([(405, YP), (405, 520), (330, 520)], B, 2)
text(415, 262, f"R8 {k(P.R_BUS_TOP)} → A1\nR9 {k(P.R_BUS_BOT)} 到地\n＋100 nF", 13, B, "start")
# 閘極
line([(525, 215), (525, 330)], K, 2)
box(425, 330, 200, 118, "Q1 閘極驅動", f"R4 {k(P.R_G_TOP)}、R5 {k(P.R_G_BOT)}\nC4 220 nF（緩啟動）\nQ3＋D5（快速關斷）\nQ2 S8050", K)
line([(525, 448), (525, 560), (330, 560)], B, 2)
text(430, 553, "D7：高電位＝送電", 13, B)
line([(600, 448), (600, YN)])
dot(600, YN)
# XIAO
box(140, 470, 190, 215, "XIAO RP2040", "\nA1 量電源電壓\nD7 開關\nA0 認鴨子\n3V3 供 R1、INA219\nD6 → 狀態燈", B)
line([(235, 685), (235, YN)])
dot(235, YN)
# 偵測
dot(815, YP, R)
line([(815, YP), (815, 500), (840, 500), (840, 625), (330, 625)], B, 2)
box(660, 590, 150, 70, "D4 BAT54", "擋住 15 V\n陰極朝頂針", B)
box(440, 590, 170, 70, f"R1 {k(P.R_DET)}", "從 3V3 上拉", B)
dot(635, 625, B)
line([(635, 625), (635, 725), (290, 725), (290, 685)], B, 2)
text(445, 745, "SENSE 經 R11 10 kΩ → A0（＋100 nF 到地）", 13, B)
# TVS、洩放
dot(905, YP, R)
line([(905, YP), (905, YN)], K, 2)
dot(905, YN)
box(832, 330, 112, 118, "D3、R10", f"SMBJ16A\n單向 TVS\n並 {k(P.R_BLEED)}\n洩放", K)

# 觸點
for y, c, s in ((YP, R, "＋"), (YN, K, "−")):
    o.append(f'<circle cx="980" cy="{y}" r="13" fill="#fff" stroke="{c}" stroke-width="4"/>')
    text(980, y - 22, s, 20, c, w="bold")
text(980, 470, "頂針\n／\n觸片", 14, G)

# 鴨子側
dot(1070, YP, R)
line([(1070, YP), (1070, YN)], K, 2)
dot(1070, YN)
box(1022, 250, 125, 92, "TVS", "SMBJ16A 單向\n陰極朝＋", K)
dot(1190, YP, R)
line([(1190, YP), (1190, YN)], K, 2)
dot(1190, YN)
box(1155, 365, 140, 92, "識別", f"1N4148 串\n{k(P.R_ID_NEW)} 0.5 W", B)
box(1250, 125, 130, 90, "理想二極體", "≥ 30 V、≥ 5 A\n不准倒流", R)
line([(1420, 420), (1420, 640)], R, 4)
dot(1420, 500, R)
line([(1420, 500), (1390, 500)], R)
line([(1420, 640), (1390, 640)], R)
box(1215, 475, 175, 92, "充電板 #1", "15 V → 8.4 V 2 A\n→ 舵機電池 P+／P−", R)
box(1215, 615, 175, 92, "充電板 #2", "15 V → 8.2 V 2 A\n→ Pi 電池 P+／P−", R)
line([(1235, 567), (1235, 590), (1205, 590), (1205, 725), (1290, 725)], K)
line([(1290, 707), (1290, YN)], K)
dot(1290, YN)
dot(1290, 725)
text(1300, 760, "舊的 5 V 充電板\n一定要先從觸片拆掉", 14, R, "start", "bold")
text(480, 862, "紅＝正極，黑＝負極，藍＝訊號。所有負極接在一起。", 13, G)

svg = f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" font-family="\'Noto Sans TC\',\'Noto Sans CJK TC\',\'PingFang TC\',\'Microsoft JhengHei\',\'WenQuanYi Zen Hei\',sans-serif"><rect width="{W}" height="{H}" fill="#fff"/>' + "".join(o) + "</svg>\n"
(HERE / "pd15_wiring.svg").write_text(svg, encoding="utf-8")
