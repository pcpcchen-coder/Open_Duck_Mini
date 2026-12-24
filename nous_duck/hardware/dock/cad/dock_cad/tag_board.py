"""充電座後上方的標籤立板：兩張 AprilTag 並排，給鴨子倒退進座前對位用（ADR-0035、ADR-0037）。

    cd nous_duck/hardware/dock/cad
    python -m dock_cad.tag_board            # 輸出到 ../stl/tag_board/

不改已印好的充電座，也不用鑽孔：兩支 C 形夾座從左右兩側套住中椅背與上椅背，底端坐在扶手側翼的頂面（離地 125 mm），
往上接兩段立柱，最上面是左右兩片面板。左右是鏡像。座標同 `params.py`（X 朝房間、Y 朝鴨子坐好時的左邊、Z 朝上）。

**只有幾何檢查，還沒印、沒裝過、沒有實機驗證。**
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from manifold3d import Manifold

from . import params as P
from .build import OUT_DIR, estimate_grams
from .geom import box, cyl, extrude_xz, subtract_all, to_trimesh, union_all
from .tag_sheet import write_sheets

BOARD_DIR = OUT_DIR / "tag_board"
#: X1C 的列印範圍 256 mm，留 6 mm
BED = 250.0

# ---- 標籤（和 robot/navigation 的地圖一致；改了要一起改地圖）
TAG_BLACK = 150.0
TAG_PAPER = TAG_BLACK * 10 / 8  # 含一格白邊
#: id → 標籤中心的 y
TAGS = {100: -150.0, 101: 150.0}
TAG_Z = 800.0
#: 標籤面和椅背正面同一個平面
FACE_X = P.BACK_FRONT_X

# ---- 夾座：套在椅背側面
FIT = 0.4  # 每一面的間隙
LIP = 3.5
LIP_IN_Y = 86.0  # 夾唇往內伸到哪裡（V 形座到 78）
HALF = 10.0  # 半搭接的厚度
Y0 = P.BACK_HALF_W + FIT  # 立柱內面
Y1, Y2 = Y0 + HALF, Y0 + 2 * HALF
SLEEVE_Z = (P.ARM_TOP_Z, 375.0)

# ---- 立柱：20 × 20
PAD = 9.0  # 面板背面墊塊的厚度（含面板）；螺帽孔底離正面 2.5 mm，燙螺帽時正面不會鼓起來
POST_X = (FACE_X - PAD - 20.0, FACE_X - PAD)
XC = sum(POST_X) / 2
LAP = 50.0
LOWER_Z = (SLEEVE_Z[1] - LAP, 570.0)
UPPER_Z = (LOWER_Z[1] - LAP, 765.0)

# ---- 面板
PANEL_HALF_W = 248.0
PANEL_Z = (690.0, 900.0)
PLATE = 2.0
RIB_W = 3.0
PANEL_SCREW_Z = (703.0, 752.0)
SPLICE_Y, SPLICE_Z = 25.0, (778.0, 822.0)
TIE_Z = 260.0
#: 後撐腳：從椅背後面再往後伸多遠（地板上會多佔這麼深）
BRACE_BACK = 125.0
BRACE_SCREW_Z = (145.0, 200.0)
INSERT_HOLE = 6.5  # 熱熔螺帽 ≤ 6 mm，孔多留 0.5

SCREWS = {"M3×16": 16, "M3×8": 8}
INSERTS = 24


@dataclass
class BoardPart:
    key: str
    title: str
    solid: Manifold  # 充電座座標
    print_rot: tuple[float, float, float]
    note: str
    qty: int = 1

    def printable(self) -> Manifold:
        m = self.solid.rotate(list(self.print_rot))
        x0, y0, z0, x1, y1, _ = m.bounding_box()
        return m.translate([-(x0 + x1) / 2, -(y0 + y1) / 2, -z0])


def lap_screws(z0: float) -> tuple[float, float]:
    """搭接段（從 z0 起 LAP 長）的兩顆螺絲高度。"""
    return z0 + LAP / 2 - 13, z0 + LAP / 2 + 13


def sleeve() -> Manifold:
    fx, rx, (z0, z1) = P.BACK_FRONT_X + FIT, P.BACK_REAR_X - FIT, SLEEVE_Z
    body = union_all([
        box(rx - LIP, fx + LIP, Y0, Y1, z0, z1),
        box(fx, fx + LIP, LIP_IN_Y, Y1, z0, z1),
        box(rx - LIP, rx, LIP_IN_Y, Y1, z0, z1),
    ])
    cuts = [cyl("y", (XC, 0, z), P.INSERT_D / 2, Y1 - INSERT_HOLE, Y1 + 1) for z in lap_screws(LOWER_Z[0])]
    cuts += [cyl("x", (0, (Y0 + Y1) / 2, z), P.INSERT_D / 2, rx - LIP - 1, rx - LIP + INSERT_HOLE) for z in (TIE_Z - 8, TIE_Z + 8, *BRACE_SCREW_Z)]
    cuts.append(box(rx + 9, fx - 9, Y0 - 1, Y1 + 1, z0 + 12, TIE_Z - 24))  # 減重開窗
    return subtract_all(body, cuts)


def lower_post() -> Manifold:
    """兩端都是外半邊的榫，中間全厚。左右共用同一個零件（繞直軸轉 180°）。"""
    z0, z1 = LOWER_Z
    body = box(*POST_X, Y0, Y2, z0, z1)
    cuts = [box(POST_X[0] - 1, POST_X[1] + 1, Y0 - 1, Y1 + 0.1, z0 - 1, z0 + LAP + 0.3),
            box(POST_X[0] - 1, POST_X[1] + 1, Y0 - 1, Y1 + 0.1, z1 - LAP - 0.3, z1 + 1)]
    cuts += [cyl("y", (XC, 0, z), P.M3_CLEAR / 2, Y0 - 1, Y2 + 1) for z in (*lap_screws(z0), *lap_screws(z1 - LAP))]
    return subtract_all(body, cuts)


def upper_post() -> Manifold:
    z0, z1 = UPPER_Z
    body = box(*POST_X, Y0, Y2, z0, z1)
    cuts = [box(POST_X[0] - 1, POST_X[1] + 1, Y1, Y2 + 1, z0 - 1, z0 + LAP + 0.3)]
    cuts += [cyl("y", (XC, 0, z), P.INSERT_D / 2, Y1 - INSERT_HOLE, Y1 + 1) for z in lap_screws(z0)]
    yc = (Y0 + Y2) / 2
    for z in PANEL_SCREW_Z:  # 從後面鎖；沉孔 10 mm，剩 10 mm 實心，M3×16 剛好吃進螺帽 6 mm
        cuts += [cyl("x", (0, yc, z), P.M3_CLEAR / 2, POST_X[0] - 1, POST_X[1] + 1), cyl("x", (0, yc, z), 3.5, POST_X[0] - 1, POST_X[0] + 10)]
    return subtract_all(body, cuts)


def panel() -> Manifold:
    (z0, z1), w = PANEL_Z, PANEL_HALF_W
    back, y0 = FACE_X - PAD, 0.15  # 中間接縫留 0.3 mm
    yc = (Y0 + Y2) / 2
    ribs = [(y0, w, z0, z0 + RIB_W), (y0, w, z1 - RIB_W, z1), (y0, y0 + RIB_W, z0, z1), (w - RIB_W, w, z0, z1),
            (y0, w, TAG_Z - RIB_W / 2, TAG_Z + RIB_W / 2), (yc - RIB_W / 2, yc + RIB_W / 2, z0, z1), (yc + 65, yc + 65 + RIB_W, z0, z1)]
    solids = [box(FACE_X - PLATE, FACE_X, y0, w, z0, z1)] + [box(back, FACE_X, *r) for r in ribs]
    solids.append(box(back, FACE_X, yc - 13, yc + 13, z0, UPPER_Z[1] + 5))  # 立柱貼這一塊
    solids.append(box(back, FACE_X, y0, SPLICE_Y + 9, SPLICE_Z[0] - 9, SPLICE_Z[1] + 9))
    holes = [(yc, z) for z in PANEL_SCREW_Z] + [(SPLICE_Y, z) for z in SPLICE_Z]
    cuts = [cyl("x", (0, y, z), P.INSERT_D / 2, back - 1, back + INSERT_HOLE) for y, z in holes]
    for za, zb in ((z0 + 8, SPLICE_Z[0] - 14), (SPLICE_Z[1] + 14, z1 - 8)):
        cuts.append(box(back - 1, FACE_X + 1, y0 + 8, TAGS[101] - TAG_PAPER / 2 - 8, za, zb))  # 標籤紙蓋不到的地方開窗減重
    # 正面四角的淺溝：對準標籤紙的角（溝寬 1.2、深 0.6）
    yt, h, g, a = TAGS[101], TAG_PAPER / 2, 1.2, 14.0
    for sy in (-1, 1):
        for sz in (-1, 1):
            y, z = yt + sy * h, TAG_Z + sz * h
            cuts += [box(FACE_X - 0.6, FACE_X + 1, *sorted((y, y - sy * a)), *sorted((z, z + sz * g))),
                     box(FACE_X - 0.6, FACE_X + 1, *sorted((y, y + sy * g)), *sorted((z - sz * a, z + sz * g)))]
    return subtract_all(union_all(solids), cuts)


def splice() -> Manifold:
    back = FACE_X - PAD
    body = box(back - 4, back, -(SPLICE_Y + 9), SPLICE_Y + 9, SPLICE_Z[0] - 9, SPLICE_Z[1] + 9)
    return subtract_all(body, [cyl("x", (0, y, z), P.M3_CLEAR / 2, back - 5, back + 1) for y in (-SPLICE_Y, SPLICE_Y) for z in SPLICE_Z])


def tie() -> Manifold:
    """椅背後面的橫桿：不讓左右夾座往外張開。"""
    x1, yc = P.BACK_REAR_X - FIT - LIP, (Y0 + Y1) / 2
    body = box(x1 - 4, x1, -Y1, Y1, TIE_Z - 15, TIE_Z + 15)
    return subtract_all(body, [cyl("x", (0, y, z), P.M3_CLEAR / 2, x1 - 5, x1 + 1) for y in (-yc, yc) for z in (TIE_Z - 8, TIE_Z + 8)])


def brace() -> Manifold:
    """後撐腳：立板讓重心變高，沒有它，椅背頂端輕推就會往後倒。左右共用。"""
    x1 = P.BACK_REAR_X - FIT - LIP
    x0 = x1 - BRACE_BACK
    outer = extrude_xz([(x1, 0), (x1, 240), (x1 - 34, 240), (x0, 14), (x0, 0)], Y0, Y1)
    inner = extrude_xz([(x1 - 12, 12), (x1 - 12, 222), (x1 - 26, 222), (x0 + 22, 12)], Y0 - 1, Y1 + 1)
    yc, cuts = (Y0 + Y1) / 2, [inner]
    for z in BRACE_SCREW_Z:  # 沉 2 mm，剩 10 mm：M3×16
        cuts += [cyl("x", (0, yc, z), P.M3_CLEAR / 2, x1 - 13, x1 + 1), cyl("x", (0, yc, z), 3.5, x1 - 13, x1 - 10)]
        cuts.append(cyl("x", (0, yc, z), 2.5, x0, x1 - 12))  # 起子通道
    return subtract_all(outer, cuts)


def mirrored(m: Manifold) -> Manifold:
    return m.mirror([0, 1, 0])


def build_board() -> list[BoardPart]:
    out_l, out_r = (-90, 0, 0), (90, 0, 0)  # 外側面朝下
    face = (0, 90, 0)  # 正面朝下
    s, u, p = sleeve(), upper_post(), panel()
    return [
        BoardPart("tag_sleeve_left", "夾座（左）", s, out_l, "外側平面朝下、夾唇朝上，免支撐"),
        BoardPart("tag_sleeve_right", "夾座（右）", mirrored(s), out_r, "外側平面朝下、夾唇朝上，免支撐"),
        BoardPart("tag_post_lower", "下立柱（左右共用）", lower_post(), out_l, "沒有缺口的平面朝下，免支撐", 2),
        BoardPart("tag_post_upper_left", "上立柱（左）", u, (90, 0, 0), "內側平面朝下、缺口朝上，免支撐"),
        BoardPart("tag_post_upper_right", "上立柱（右）", mirrored(u), (-90, 0, 0), "內側平面朝下、缺口朝上，免支撐"),
        BoardPart("tag_panel_left", "面板（左，貼 id 101）", p, face, "正面（貼標籤那面）朝下，免支撐"),
        BoardPart("tag_panel_right", "面板（右，貼 id 100）", mirrored(p), face, "正面（貼標籤那面）朝下，免支撐"),
        BoardPart("tag_splice", "面板接合片", splice(), face, "平放"),
        BoardPart("tag_tie", "後橫桿", tie(), face, "平放"),
        BoardPart("tag_brace", "後撐腳（左右共用）", brace(), out_l, "平放", 2),
    ]


def assembled(parts: list[BoardPart] | None = None) -> list[Manifold]:
    """裝好之後的全部實體（共用的零件左右各一）。"""
    parts = parts or build_board()
    out = [p.solid for p in parts]
    return out + [mirrored(p.solid) for p in parts if p.qty == 2]


def summary(parts: list[BoardPart]) -> dict:
    rows = []
    for p in parts:
        m = p.printable()
        x0, y0, z0, x1, y1, z1 = m.bounding_box()
        rows.append({"file": f"{p.key}.stl", "title": p.title, "qty": p.qty, "print_size_mm": [round(v, 1) for v in (x1 - x0, y1 - y0, z1 - z0)],
                     "estimated_pla_g_each": round(estimate_grams(m.volume(), m.surface_area())), "orientation": p.note})
    return {
        "generated_by": "nous_duck/hardware/dock/cad (python -m dock_cad.tag_board)",
        "status": "只有幾何檢查；還沒列印、沒裝過、沒有實機驗證",
        "tags": [{"id": i, "family": P.TAG_FAMILY, "black_mm": TAG_BLACK, "center_dock_mm": [FACE_X, y, TAG_Z]} for i, y in TAGS.items()],
        "screws": SCREWS, "heat_inserts_m3": INSERTS, "parts": rows,
        "estimated_pla_g_total": sum(r["qty"] * r["estimated_pla_g_each"] for r in rows),
    }


def main() -> None:
    BOARD_DIR.mkdir(parents=True, exist_ok=True)
    parts = build_board()
    for p in parts:
        to_trimesh(p.printable()).export(BOARD_DIR / f"{p.key}.stl")
    info = summary(parts)
    (BOARD_DIR / "parts.json").write_text(json.dumps(info, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    write_sheets(BOARD_DIR, TAGS, TAG_BLACK)
    print(json.dumps(info, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
