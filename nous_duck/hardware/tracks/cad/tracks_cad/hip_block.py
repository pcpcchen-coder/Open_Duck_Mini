"""假髖塊（方案 B）：頂替髖 yaw、髖 roll 舵機與 roll_motor_top／bottom，原來的骨盆架直接鎖上。

**設計草案，未列印、未實機。** 使用者 2026-12-27 選的順序：「先只拔線 ／等有空做假髖塊換上」（整合線轉述）。
比較與裝法見 `../../hip-servo-removal-options.md`、`../../hip-block.md`。

    python -m tracks_cad.hip_block            # 輸出 STL 與 hip_block.json 到 ../stl/
    python -m tracks_cad.hip_block --images   # 另外重畫 ../images/hip_block_*.png（要 matplotlib）

刻意不放進 `parts.build_all()`：現在車上裝的還是舵機，`parts.json` 與控制台的 3D 擺放資料要照現況。

座標：車座標（x 前、y 左、z 上）。只算左邊；右邊用同一個 STL（對 y = 35 對稱，搬到 y = −35 就是右邊）。

- `hip_block`：xz 外形沿 y 擠出，側面平躺列印。上段卡進 trunk_top 裡髖 yaw 舵機的位置，下段頂替髖 roll 舵機。
- `hip_block_pin`：插進 roll_bearing 的定位銷，頂上一條沿 y 的凸肋，配合假髖塊底部的溝。
- 裝的方向：定位銷從上面放進軸承 → 假髖塊從側面沿 −y 推進去（上蓋 body_middle_top 要先拆）→ 骨盆架也從外側推進去。
- 舊舵機要先拿出來：拆底殼與上蓋後，整串從正前方抽（上游組裝的反向；見 hip-block.md）。CAD 檢查過，沒有實機確認。
"""

from __future__ import annotations

import argparse
import json
from functools import lru_cache
from pathlib import Path

from manifold3d import Manifold

from . import params as P
from .geom import box, cyl, extrude_xz, subtract_all, to_trimesh, union_all

YC = P.HIP_ROLL_Y  # 髖 yaw、roll 軸都在 y = 35
YAW_X = -19.0  # 髖 yaw 軸、軸承中心
HALF_T = 12.2  # 厚 24.4（舵機 24.8，trunk_top 內牆在 y 22.6 → 留 0.2）
Y0, Y1 = YC - HALF_T, YC + HALF_T

#: 上段（髖 yaw 舵機的位置）。trunk_top：後牆 x −54.15、下片墊高處頂面 z 215.62、上片螺絲凸台底面約 z 247.8
TOP_X = (-53.9, -9.0)
TOP_Z = (215.75, 247.6)
#: 頸：trunk_top 的下片只到 x −22.3，從那裡往前才能上下相連
NECK_X0 = -21.9
#: 下段（髖 roll 舵機的位置）。骨盆架夾板內側面 x 0.05 與 −36.85；頂面讓開 trunk_top 下片底面 z 211.62
COL_X = (-36.65, -0.15)
COL_Z = (156.8, 211.2)
#: 前後兩隻腳往下伸到法蘭外側，讓最下面那顆螺母孔底下有 3 mm 的料（軸承頂 z 153.45、法蘭 x −31～−7）
FOOT_Z0 = 154.7
FOOT_L = 5.3  # 沿 x；後腳到 −31.35、前腳到 −5.45
#: 凸台：坐進骨盆架夾板內側的淺凹槽（Ø22、深 1.45），每面留 0.1
BOSS_GAP = 0.1
BOSS_R_FACE, BOSS_R_BASE = 9.8, 10.8
INSERT_D, INSERT_HOLE = P.INSERT_D, 8.5

#: 舵機原來的自攻螺絲孔（trunk_top 的 Ø2.5 孔位，從上游 STL 量）；y 是 35 ± 10.25
SCREW_DY = 10.25
TOP_SCREW_X = (-51.8, -27.3)
BOTTOM_SCREW_X = (-48.0,)  # x −27.3 那兩個被下段擋住，不用
PILOT_D, PILOT_DEPTH = 1.8, 9.0

#: 定位銷。軸承 20 × 32 × 7：z 146.45～153.45（上游 roll_motor_bottom 的插銷是 Ø19.9）
PIN_D = 19.8
PIN_Z = (146.7, 153.55)
FLANGE_D, FLANGE_Z1 = 24.0, 156.6
RIB_W, RIB_Z1, RIB_HALF_L = 10.0, 163.0, 11.0
RIB_GAP = 0.2  # 每側
RIB_CHAMFER = 1.0


def boss_faces() -> tuple[float, float]:
    """前、後凸台端面的 x（骨盆架凹槽底再退 BOSS_GAP）。"""
    return P.HIP_PLATE_FRONT_X[0] + P.HIP_POCKET_DEPTH - BOSS_GAP, P.HIP_PLATE_REAR_X[1] - P.HIP_POCKET_DEPTH + BOSS_GAP


def horn_holes() -> list[tuple[float, float]]:
    """8 顆 M3 的 (y, z)：和骨盆架、上游舵盤同一組孔位。"""
    r, z = P.HIP_HOLE_PCD / 2, P.HIP_ROLL_Z
    return [(YC + r, z), (YC - r, z), (YC, z + r), (YC, z - r)]


def profile() -> list[tuple[float, float]]:
    """側面輪廓（x, z）。"""
    (tx0, tx1), (tz0, tz1) = TOP_X, TOP_Z
    (cx0, cx1), (cz0, cz1) = COL_X, COL_Z
    return [
        (cx0, FOOT_Z0), (cx0 + FOOT_L, FOOT_Z0), (cx0 + FOOT_L, cz0), (cx1 - FOOT_L, cz0), (cx1 - FOOT_L, FOOT_Z0), (cx1, FOOT_Z0), (cx1, cz1), (cx1, tz0 + 1.0), (tx1, tz0 + 1.0 + (cx1 - tx1)), (tx1, tz1),
        (tx0, tz1), (tx0, tz0), (NECK_X0, tz0), (NECK_X0, cz1), (cx0, cz1),
    ]


@lru_cache(maxsize=1)
def block_left() -> Manifold:
    """假髖塊（車座標，左邊）。"""
    f, r = boss_faces()
    zc = P.HIP_ROLL_Z
    d = P.HIP_POCKET_DEPTH
    cone = Manifold.cylinder(d + 0.6, BOSS_R_BASE, BOSS_R_FACE, 96)  # 沿 +z：底大端小；底伸進本體 0.6
    front = cone.rotate([0, 90, 0]).translate([f - d - 0.6, YC, zc])
    rear = cone.rotate([0, -90, 0]).translate([r + d + 0.6, YC, zc])
    m = union_all([extrude_xz(profile(), Y0, Y1), front, rear])
    cuts = []
    for y, z in horn_holes():
        cuts += [cyl("x", (0, y, z), INSERT_D / 2, f - INSERT_HOLE, f + 1, 32), cyl("x", (0, y, z), INSERT_D / 2, r - 1, r + INSERT_HOLE, 32)]
    for s in (1, -1):
        cuts += [cyl("z", (x, YC + s * SCREW_DY, 0), PILOT_D / 2, TOP_Z[1] - PILOT_DEPTH, TOP_Z[1] + 1, 24) for x in TOP_SCREW_X]
        cuts += [cyl("z", (x, YC + s * SCREW_DY, 0), PILOT_D / 2, TOP_Z[0] - 1, TOP_Z[0] + PILOT_DEPTH, 24) for x in BOTTOM_SCREW_X]
    # 底部的溝：沿 y 整條貫穿，從側面推進去時才不會被凸肋擋住
    w = RIB_W / 2 + RIB_GAP
    cuts.append(box(YAW_X - w, YAW_X + w, Y0 - 1, Y1 + 1, COL_Z[0] - 1, RIB_Z1 + 0.4))
    return subtract_all(m, cuts)


@lru_cache(maxsize=1)
def pin_left() -> Manifold:
    """定位銷（車座標，左邊）。"""
    c = RIB_CHAMFER
    stub = Manifold.batch_hull([cyl("z", (YAW_X, YC, 0), PIN_D / 2 - 0.8, PIN_Z[0], PIN_Z[0] + 0.1, 96), cyl("z", (YAW_X, YC, 0), PIN_D / 2, PIN_Z[0] + 0.8, PIN_Z[1] + 0.2, 96)])
    # 法蘭底面做 45° 斜面：插銷朝下印不用支撐；斜面也剛好坐在軸承內圈的孔緣上
    taper = (FLANGE_D - PIN_D) / 2
    flange = Manifold.batch_hull([cyl("z", (YAW_X, YC, 0), PIN_D / 2, PIN_Z[1], PIN_Z[1] + 0.01, 96), cyl("z", (YAW_X, YC, 0), FLANGE_D / 2, PIN_Z[1] + taper, FLANGE_Z1, 96)])
    x0, x1 = YAW_X - RIB_W / 2, YAW_X + RIB_W / 2
    rib = Manifold.batch_hull([
        box(x0, x1, YC - RIB_HALF_L, YC + RIB_HALF_L, FLANGE_Z1 - 0.5, RIB_Z1 - c),
        box(x0 + c, x1 - c, YC - RIB_HALF_L + c, YC + RIB_HALF_L - c, RIB_Z1 - 0.1, RIB_Z1),
    ]) ^ cyl("z", (YAW_X, YC, 0), FLANGE_D / 2, 0, 400, 96)
    return union_all([stub, flange, rib])


def right(m: Manifold) -> Manifold:
    """左邊的零件搬到右邊（同一個 STL：對 y = 35 對稱）。"""
    return m.translate([0, -2 * YC, 0])


def _bed(m: Manifold) -> Manifold:
    x0, y0, z0, x1, y1, _ = m.bounding_box()
    return m.translate([-(x0 + x1) / 2, -(y0 + y1) / 2, -z0])


def printables() -> dict[str, Manifold]:
    """列印方向：假髖塊側躺（側面整片貼床）；定位銷插銷朝下、凸肋朝上。"""
    return {"hip_block": _bed(block_left().rotate([90, 0, 0])), "hip_block_pin": _bed(pin_left())}


def summary() -> dict:
    from .build import est_grams  # noqa: PLC0415

    f, r = boss_faces()
    # 螺絲從夾板沉頭槽底到凸台端面：夾板 5 − 沉頭 2 − 凹槽 1.45 ＋ 間隙
    plate = P.HIP_PLATE_FRONT_X[1] - P.HIP_PLATE_FRONT_X[0]
    grip = plate - P.HIP_CBORE_DEPTH - P.HIP_POCKET_DEPTH + BOSS_GAP
    notes = {
        "hip_block": "側面（平的那面）朝下，不用支撐；左右共用",
        "hip_block_pin": "插銷朝下、凸肋朝上，不用支撐；左右共用；零件小，加 brim",
    }
    out = {
        "generated_by": "nous_duck/hardware/tracks/cad (python -m tracks_cad.hip_block)",
        "status": "設計草案，未列印、未實機",
        "decision": "使用者 2026-12-27：「先只拔線 ／等有空做假髖塊換上」（整合線轉述）",
        "parts": [],
        "boss_face_x_mm": [round(f, 2), round(r, 2)],
        "m3_grip_mm": round(grip, 2),
        "hardware": ["M3 熱熔螺母 × 16（每邊 8；孔 Ø4.0、深 8.5）", "M3 × 8 × 16（骨盆架鎖假髖塊）", "舵機原來的自攻小螺絲 × 8（每邊上面 4；下面 2 顆選配，另加 4）"],
    }
    for k, m in printables().items():
        b = m.bounding_box()
        out["parts"].append({
            "file": f"{k}.stl", "material": "PLA", "qty": 2, "print_size_mm": [round(b[i + 3] - b[i], 1) for i in range(3)],
            "solid_volume_cm3": round(m.volume() / 1000, 1), "estimated_g_each": round(est_grams(m, P.PLA_DENSITY), 0), "orientation": notes[k],
        })
    return out


def write(out_dir: Path) -> None:
    for k, m in printables().items():
        to_trimesh(m).export(out_dir / f"{k}.stl")
    (out_dir / "hip_block.json").write_text(json.dumps(summary(), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--images", action="store_true")
    a = ap.parse_args()
    from .build import OUT_DIR  # noqa: PLC0415

    write(OUT_DIR)
    print(json.dumps(summary(), ensure_ascii=False, indent=1))
    if a.images:
        from .hip_block_render import draw_all  # noqa: PLC0415

        draw_all()


if __name__ == "__main__":
    main()
