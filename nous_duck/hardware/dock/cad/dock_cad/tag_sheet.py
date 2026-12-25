"""上椅背標籤貼紙的列印檔：A4 橫放、實際尺寸，兩張標籤印在同一條紙上；第二頁是貼法。

    python -m dock_cad.tag_sheet ../tags/dock_tags_A_v1_A4.pdf

圖案用手寫的 PDF 指令畫，尺寸直接寫在檔案裡，不經過任何縮放。中文說明轉成外框路徑（不用內嵌字型），
需要 matplotlib 與 macOS 內建的 Heiti TC；CI 不重畫文字，只核對圖案那一段和程式一致。
"""

from __future__ import annotations

import sys
from pathlib import Path

from .tag import tag_bits

MM = 72 / 25.4
PAGE = (297.0, 210.0)
FONT = "Heiti TC"

#: 面對充電座，左到右
TAG_IDS = (100, 101)
BLACK_MM, PITCH_MM = 75.0, 100.0
CELL_MM = BLACK_MM / 8
#: 整條紙（含一格白邊）：193.75 × 93.75
STRIP_W, STRIP_H = PITCH_MM + CELL_MM * 10, CELL_MM * 10
X0, Y1 = (PAGE[0] - STRIP_W) / 2, PAGE[1] - 46.0  # 紙條左上角（頁面左下角為原點）
_SCALE = f"{MM:.8f} 0 0 {MM:.8f} 0 0 cm"


def pattern_stream() -> str:
    """標籤圖案、裁切線、中線記號與檢查尺的 PDF 指令。"""
    out = [_SCALE, "0 g"]
    for k, tid in enumerate(TAG_IDS):
        bits, x0 = tag_bits(tid), X0 + k * PITCH_MM
        for r in range(10):  # 相鄰的黑格合成一條，減少接縫
            c = 0
            while c < 10:
                if bits[r, c]:
                    c += 1
                    continue
                e = c
                while e < 10 and not bits[r, e]:
                    e += 1
                out.append(f"{x0 + c * CELL_MM:.4f} {Y1 - (r + 1) * CELL_MM:.4f} {(e - c) * CELL_MM:.4f} {CELL_MM:.4f} re")
                c = e
    out.append("f")
    out.append(f"0.55 G 0.2 w [2 2] 0 d {X0:.4f} {Y1 - STRIP_H:.4f} {STRIP_W:.4f} {STRIP_H:.4f} re S [] 0 d")
    cx = PAGE[0] / 2
    out.append(f"0.55 G 0.2 w {cx} {Y1} m {cx} {Y1 - 4} l {cx} {Y1 - STRIP_H} m {cx} {Y1 - STRIP_H + 4} l S")
    x, y = X0, Y1 - STRIP_H - 18
    ticks = "\n".join(f"{x + d} {y} m {x + d} {y + (5 if d % 50 == 0 else 3)} l" for d in range(0, 101, 10))
    out.append(f"0 G 0.25 w\n{x} {y} m {x + 100} {y} l\n{ticks}\nS")
    return "\n".join(out)


def text_stream(lines: list[tuple[float, float, float, str]]) -> str:
    """(x, y, 字高 mm, 文字) → 填色外框。"""
    from matplotlib.font_manager import FontProperties
    from matplotlib.textpath import TextPath

    prop, out = FontProperties(family=FONT), ["0.15 g"]
    for x, y, size, s in lines:
        cur = (0.0, 0.0)
        for v, code in TextPath((x, y), s, size=size, prop=prop).iter_segments():
            if code == 1:
                out.append(f"{v[0]:.3f} {v[1]:.3f} m")
            elif code == 2:
                out.append(f"{v[0]:.3f} {v[1]:.3f} l")
            elif code == 3:  # 二次曲線換成三次
                (qx, qy), (ex, ey) = v[:2], v[2:]
                out.append("{:.3f} {:.3f} {:.3f} {:.3f} {:.3f} {:.3f} c".format(
                    cur[0] + 2 / 3 * (qx - cur[0]), cur[1] + 2 / 3 * (qy - cur[1]), ex + 2 / 3 * (qx - ex), ey + 2 / 3 * (qy - ey), ex, ey))
            elif code == 4:
                out.append(" ".join(f"{q:.3f}" for q in v) + " c")
            elif code == 79:
                out.append("h")
                continue
            cur = (float(v[-2]), float(v[-1]))
        out.append("f")
    return "\n".join(out)


def pdf(streams: list[str]) -> bytes:
    n = len(streams)
    objs = ["<< /Type /Catalog /Pages 2 0 R /ViewerPreferences << /PrintScaling /None >> >>",
            f"<< /Type /Pages /Count {n} /Kids [{' '.join(f'{3 + 2 * i} 0 R' for i in range(n))}] >>"]
    for i, s in enumerate(streams):
        objs.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {PAGE[0] * MM:.4f} {PAGE[1] * MM:.4f}] /Resources << >> /Contents {4 + 2 * i} 0 R >>")
        objs.append(f"<< /Length {len(s)} >>\nstream\n{s}\nendstream")
    out, offs = b"%PDF-1.4\n", []
    for i, o in enumerate(objs, 1):
        offs.append(len(out))
        out += f"{i} 0 obj\n{o}\nendobj\n".encode("ascii")
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode() + b"".join(f"{o:010d} 00000 n \n".encode() for o in offs)
    return out + f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()


def _page1() -> list[tuple[float, float, float, str]]:
    H, rx, ry = PAGE[1], X0, Y1 - STRIP_H - 18
    return [(X0, H-14, 6.0, "充電座標籤　甲方案 v1（2026-12-25）"),
         (X0, H-23, 4.0, "100% 實際大小列印，不要縮放到適合頁面。A4 橫放、霧面紙。"),
         (X0, H-32, 4.0, "沿灰色虛線裁成一整條，白邊要留著，不要把兩張剪開"),
         (X0, H-41, 4.0, "↑ 這一邊朝上　　左：標籤 100"), (X0+PITCH_MM + 10, H-41, 4.0, "右：標籤 101（面對充電座看）"),
         (rx, ry-7, 4.0, "檢查尺：這條線要是 100 mm"),
         (rx+110, ry-1, 4.0, "黑框應為 75 mm（每個黑色方框的邊長）"), (rx+110, ry-7, 4.0, "差超過 1 mm 就重印"),
         (X0, ry-19, 4.0, "貼法：左右置中，左右各露出約 3 mm；上緣離上椅背頂邊 33 mm，下緣離底邊 33 mm"),
         (X0, ry-28, 3.4, "只在合成畫面與模擬上驗證過，沒有實機；鏡頭在 1.25 m 有多模糊還沒量過"),
         (X0, ry-35, 3.0, "tag36h11　id 100、101　黑框 75 mm　中心相距 100 mm")]


STEPS = ["1. 印完先量：檢查尺 100 mm、黑框 75 mm。差超過 1 mm 就重印。",
     "2. 沿灰色虛線裁成一整條（約 194 × 94 mm）。白邊留著，兩張不要剪開。",
     "3. 上椅背如果貼了原本的標籤，先整張撕掉，殘膠清乾淨。",
     "4. 面對充電座：100 在左，101 在右，「這一邊朝上」的那一側朝上。",
     "5. 左右置中：紙的左右各露出約 3 mm 椅背。",
     "6. 紙的上緣離上椅背頂邊（和屋頂的接縫）33 mm，下緣離底邊也是 33 mm。",
     "7. 椅背的淺溝會在紙底下：紙拉平直接跨過去，不要壓進溝裡，邊角不要翹。"]
MEASURE = ["- 黑框的邊長，左右各一（應為 75 mm）",
     "- 左框左邊到右框左邊（應為 100 mm）",
     "- 紙的上緣到上椅背頂邊，左端、右端各量一次（應為 33 mm，兩端差 2 mm 以上就是貼歪）",
     "- 紙的左緣、右緣到椅背邊（各約 3 mm）",
     "- 地板到黑框的正中間（應為 340 mm）"]


def _page2() -> list[tuple[float, float, float, str]]:
    x, y = 30, PAGE[1] - 22
    out = [(x, y, 6.5, "貼法　甲方案 v1（2026-12-25）")]
    y -= 13
    for line in STEPS:
        out.append((x, y, 4.4, line))
        y -= 9.5
    y -= 4
    out.append((x, y, 5.2, "貼完量這幾個數字（mm）"))
    y -= 10
    for line in MEASURE:
        out.append((x, y, 4.4, line))
        y -= 9
    out.append((x, y - 5, 3.6, "尺寸取自設計檔，不是實量。只在合成畫面與模擬上驗證過，沒有實機；程式還沒更新前，貼了不會有作用。"))
    return out


def build_pdf() -> bytes:
    return pdf([pattern_stream() + "\n" + text_stream(_page1()), _SCALE + "\n" + text_stream(_page2())])


if __name__ == "__main__":
    Path(sys.argv[1]).write_bytes(build_pdf())
