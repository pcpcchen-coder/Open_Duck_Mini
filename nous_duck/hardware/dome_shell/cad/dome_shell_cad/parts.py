"""可列印的零件（車座標；`Part.printable()` 轉成列印方向）。設計 v0、未列印。

鎖架直接用箱型外殼的 `rail_left`／`rail_right`，不另外做一份。
"""

from __future__ import annotations

from functools import lru_cache

from . import params as P
from .deps import BP, BX, Manifold, box, cyl
from .shape import belly_solid, crown, cut_planes, keepout, outer

Part = BX.Part
unsupported_mm2 = BX.unsupported_mm2
csk_x = BX.csk_x


def _mirror(m: Manifold) -> Manifold:
    return m.mirror([0, 1, 0])


@lru_cache(maxsize=None)
def side_shell_left(plain: bool = False) -> Manifold:
    """左側殼：四分之一多一點的圓筒加圓頂。前緣平面朝下印，後面敞開。

    plain：不開斜孔、不加側面螺絲座，給投影機版再加工。
    """
    left = box(-400, 400, 0, 400, 0, 400)
    keep = keepout()
    m = (cut_planes(outer(), rear=1) - cut_planes(outer(P.WALL), P.WALL, rear=10))
    # 開口邊緣加厚，每 0.2 mm 收 0.2 mm
    step, w0 = 0.2, BP.BODY_HALF_W + BP.BODY_GAP
    for i in range(round((P.EDGE_T - P.WALL) / step)):
        w = P.EDGE_W - i * step
        near = box(-400, 400, 0, w0 + w, 0, 400) + box(-400, P.SIDE_X0 + w, 0, 400, 0, 400)
        a, b = P.WALL + i * step - 0.05, P.WALL + (i + 1) * step
        m += ((cut_planes(outer(a), a, rear=1) - cut_planes(outer(b), b, rear=10)) ^ near)
    m = ((m ^ left) - keep).trim_by_plane([1, 0, 0], P.SIDE_X0)  # 機身面與後緣各只切一次，STL 才會封閉
    for x in () if plain else P.SLOT_X:
        (za, zb), y = P.SLOT_Z, P.RADIUS
        m -= Manifold.batch_hull([cyl("y", (xe, 0, z), P.SLOT_W / 2, y - 25, y + 5, 24) for xe, z in ((x - 13, za), (x - 13 + zb - za, zb))])
    # `BX._csk_y` 是箱型外殼的私有函式，唯讀借用，沉頭才會一模一樣
    # 側面四顆：內側平台貼著鎖架的臂，外側銑平
    ya = BP.ARM_END_Y
    for x in () if plain else BP.FOOT_X:
        for z in BP.ARM_SCREW_Z:
            pad = Manifold.batch_hull([cyl("y", (x, 0, z), 6.0, ya, ya + 1, 40), cyl("y", (x + 5, 0, z), 11.0, ya + 6, ya + 7, 40)])
            m += pad ^ cut_planes(outer(P.WALL - 0.1), P.WALL - 0.1)
            m -= cyl("y", (x, 0, z), P.SEAT_D / 2, P.SEAT_Y, 130, 40)
            m -= cyl("y", (x, 0, z), BP.M3_CLEAR / 2, 90, 130, 32) + BX._csk_y(x, z, P.SEAT_Y)
    # 前緣兩顆：圓肚的熱熔螺母座
    for y, z in P.BELLY_SCREW:
        x1 = P.SIDE_X1
        m += box(x1 - P.WALL - BP.INSERT_DEPTH - 0.6, x1 - 0.5, y - 4.6, y + 4.6, z - 4.6, z + 4.6)
        m -= cyl("x", (0, y, z), BP.INSERT_D / 2, x1 - P.WALL - BP.INSERT_DEPTH, x1 + 1, 32)
    return m


@lru_cache(maxsize=None)
def belly(slot_y: tuple[float, ...] = P.BELLY_SLOT_Y) -> Manifold:
    """圓肚：接在側殼前面，用箱型外殼前裙板同樣的 4 顆螺絲。頂面朝下印。開燈窗的版本見 `belly_window.py`。"""
    x0 = P.SIDE_X1
    inner = belly_solid(P.WALL)
    m = belly_solid() - inner - inner.translate([0, 0, -P.WALL - 0.02])  # 底下敞開
    solid = belly_solid(0.3)
    y, zs, r = P.BELLY_SCREW[0][0], [z for _, z in P.BELLY_SCREW], P.BELLY_TUBE_D / 2
    for s in (1, -1):
        web = box(x0, 200, s * y - 1.2, s * y + 1.2, zs[0], P.BELLY_Z1 - 0.5)
        for z in zs:
            web += Manifold.batch_hull([cyl("x", (0, s * y, z), r, x0, 200, 40), box(x0, 200, s * y - 1.2, s * y + 1.2, z, z + r * 1.5)])
        m += web ^ solid
        for z in zs:
            m -= cyl("x", (0, s * y, z), P.BELLY_ACCESS_D / 2, x0 + P.BELLY_SEAT_T, 200, 40)
            m -= cyl("x", (0, s * y, z), BP.M3_CLEAR / 2, x0 - 1, 200, 32)
            m -= csk_x(s * y, z, x0 + P.BELLY_SEAT_T)
    za, zb = P.BELLY_SLOT_Z
    for y in slot_y:
        for s in (1, -1):
            m -= Manifold.batch_hull([cyl("x", (0, s * (y + d), z), P.SLOT_W / 2, x0 + 20, 200, 24) for d, z in ((0, za), (zb - za, zb))])
    return m


def placed() -> dict[str, Manifold]:
    left, rail = side_shell_left(), BX.rail_left()
    return {
        "side_shell_left": left,
        "side_shell_right": _mirror(left),
        "rail_left": rail,
        "rail_right": _mirror(rail),
        "belly": belly(),
    }


def print_parts() -> list[Part]:
    """這個資料夾要出 STL 的零件；鎖架用 `box_shell/stl/`。"""
    p = placed()
    return [
        Part("side_shell_left", p["side_shell_left"], (0, 90, 0), "前緣平面朝下、後面開口朝上"),
        Part("side_shell_right", p["side_shell_right"], (0, 90, 0), "前緣平面朝下、後面開口朝上"),
        Part("belly", p["belly"], (180, 0, 0), "頂面朝下"),
        Part("crown", crown(), (180, 0, 0), "內圈朝下、鎖耳朝上，要支撐"),
    ]
