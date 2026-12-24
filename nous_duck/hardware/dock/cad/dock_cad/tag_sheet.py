"""立板標籤的列印檔：A4、實際尺寸的 PDF（向量），一頁一張。

圖案用手寫的 PDF 指令畫，尺寸直接寫在檔案裡，不經過任何縮放。中文說明轉成外框路徑（不用內嵌字型），
需要 matplotlib 與系統中文字型；CI 不重畫文字，只核對圖案那一段和程式一致。
"""

from __future__ import annotations

from pathlib import Path

from .tag import tag_bits

MM = 72 / 25.4
A4 = (210.0, 297.0)
TOP = 40.0  # 標籤紙上緣離頁面上緣
FONT = "Heiti TC"  # macOS 內建


def tag_stream(tag_id: int, black_mm: float) -> str:
    """標籤圖案與裁切線的 PDF 指令。單位先換成 mm，原點在頁面左下角。"""
    cell, outer = black_mm / 8, black_mm * 10 / 8
    x0, y1 = (A4[0] - outer) / 2, A4[1] - TOP
    bits = tag_bits(tag_id)
    out = [f"{MM:.8f} 0 0 {MM:.8f} 0 0 cm", "0 g"]
    # 相鄰的黑格合成一條，減少接縫
    for r in range(10):
        c = 0
        while c < 10:
            if bits[r, c]:
                c += 1
                continue
            e = c
            while e < 10 and not bits[r, e]:
                e += 1
            out.append(f"{x0 + c * cell:.4f} {y1 - (r + 1) * cell:.4f} {(e - c) * cell:.4f} {cell:.4f} re")
            c = e
    out.append("f")
    out.append(f"0.6 G 0.2 w [2 2] 0 d {x0:.4f} {y1 - outer:.4f} {outer:.4f} {outer:.4f} re S [] 0 d")
    return "\n".join(out)


def ruler_stream(black_mm: float) -> str:
    x, y = (A4[0] - black_mm) / 2, A4[1] - TOP - black_mm * 10 / 8 - 14
    ticks = [f"{x + d:.4f} {y:.4f} m {x + d:.4f} {y + (5 if d % 50 == 0 else 3):.4f} l" for d in range(0, int(black_mm) + 1, 10)]
    return "0 G 0.25 w\n" + f"{x:.4f} {y:.4f} m {x + black_mm:.4f} {y:.4f} l\n" + "\n".join(ticks) + "\nS"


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
        objs.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {A4[0] * MM:.4f} {A4[1] * MM:.4f}] /Resources << >> /Contents {4 + 2 * i} 0 R >>")
        objs.append(f"<< /Length {len(s)} >>\nstream\n{s}\nendstream")
    out, offs = b"%PDF-1.4\n", []
    for i, o in enumerate(objs, 1):
        offs.append(len(out))
        out += f"{i} 0 obj\n{o}\nendobj\n".encode("ascii")
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode() + b"".join(f"{o:010d} 00000 n \n".encode() for o in offs)
    return out + f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()


def write_sheets(out_dir: Path, tags: dict[int, float], black_mm: float) -> Path:
    pages = []
    for i, y in tags.items():
        side = "右邊" if y > 0 else "左邊"
        base = A4[1] - TOP - black_mm * 10 / 8
        lines = [
            (22, A4[1] - 16, 6.0, f"標籤 {i}　貼在{side}（面對充電座看）"),
            (22, A4[1] - 26, 4.2, "這一邊朝上 ↑　　沿灰色虛線裁下，白邊要留著"),
            (30, base - 22, 4.0, f"印完用尺量：這條線與黑色方框的邊長都要是 {black_mm:g} mm（差超過 1 mm 就重印）"),
            (30, base - 30, 4.0, "列印選「實際大小」或 100%，不要選「符合頁面」。A4、霧面紙。"),
            (30, base - 40, 3.2, f"tag36h11 id {i}"),
        ]
        pages.append("\n".join([tag_stream(i, black_mm), ruler_stream(black_mm), text_stream(lines)]))
    path = out_dir / "dock_tags_100_101_A4.pdf"
    path.write_bytes(pdf(pages))
    return path
