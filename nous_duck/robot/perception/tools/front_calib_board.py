"""產生雙目校正用的棋盤格圖檔（SVG，A4 橫式，ADR-0029 §7.1）。

    python tools/front_calib_board.py -o front_calib_board.svg

- 內角點 9×6（10×7 個方格）、方格 25 mm、四周留白。用 SVG 是因為尺寸以 mm 寫死，印 100%（不要「符合頁面」）就準。
- 印完用尺量一格，確認是 25.0 mm；貼在平的硬板上，霧面紙不反光。
- 這是程式畫的圖案，不是照片；輸出檔不要放進 repo（使用者自己印）。
"""

from __future__ import annotations

import argparse
from pathlib import Path

PAGE_W_MM, PAGE_H_MM = 297, 210
SQUARES = (10, 7)  # 方格數（內角點 9×6）
SQUARE_MM = 25


def board_svg() -> str:
    sw, sh = SQUARES
    bw, bh = sw * SQUARE_MM, sh * SQUARE_MM
    x0, y0 = (PAGE_W_MM - bw) / 2, (PAGE_H_MM - bh) / 2
    rects = [f'<rect x="0" y="0" width="{PAGE_W_MM}" height="{PAGE_H_MM}" fill="#fff"/>']
    for j in range(sh):
        for i in range(sw):
            if (i + j) % 2 == 0:
                rects.append(f'<rect x="{x0 + i * SQUARE_MM:g}" y="{y0 + j * SQUARE_MM:g}" width="{SQUARE_MM}" height="{SQUARE_MM}" fill="#000"/>')
    note = f"Nous Duck front stereo calibration: 9x6 inner corners, squares 25 mm. Print at 100%, check one square = 25 mm."
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{PAGE_W_MM}mm" height="{PAGE_H_MM}mm" viewBox="0 0 {PAGE_W_MM} {PAGE_H_MM}">\n'
        + "\n".join(rects)
        + f'\n<text x="{x0:g}" y="{PAGE_H_MM - 4}" font-size="3.5" font-family="sans-serif" fill="#888">{note}</text>\n</svg>\n'
    )


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("-o", "--output", required=True, type=Path)
    args = ap.parse_args()
    args.output.write_text(board_svg(), encoding="utf-8")
    print(f"寫好 {args.output}（A4 橫式；印 100%，量一格要是 25.0 mm）")


if __name__ == "__main__":
    main()
