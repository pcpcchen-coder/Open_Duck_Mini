"""元件的**示意**外形（mock），只給干涉與視野測試用，不是實物量測。

尺寸來自 `params.py`（大多是 [估] 或 [名目]）。量完元件後改 params，這裡跟著變。
"""

from __future__ import annotations

from manifold3d import Manifold

from . import params as P
from .geom import box, cyl
from .parts import eye_centers, lens_centers, mic_pad_xy  # noqa: F401  (mic_pad_xy 給呼叫端)


def eye_module(y: float, z: float) -> Manifold:
    x1 = P.FRONT_X
    disc = cyl("x", (0, y, z), P.EYE_MOD_D / 2, x1 - P.EYE_MOD_T, x1)
    # 排針座：模組下緣往下突出、針往後（[估]，到貨量）
    zb = z - P.EYE_MOD_D / 2
    header = box(x1 - P.EYE_MOD_T - 8.0, x1 - 1.0, y - 8.0, y + 8.0, zb - 3.0, zb + 3.0)
    return disc + header


def camera() -> Manifold:
    x1 = P.FRONT_X
    hw = P.CAM_BASELINE / 2 + P.CAM_LENS_D / 2 + 6.0
    board = box(x1 - P.CAM_BOARD_T, x1, -hw, hw, P.CAM_Z - 10, P.CAM_Z + 10)
    back = box(x1 - P.CAM_BOARD_T - P.CAM_BACK_H, x1 - P.CAM_BOARD_T, -hw + 6, hw - 6, P.CAM_Z - 8, P.CAM_Z + 8)
    lenses = [
        cyl("x", (0, y, z), P.CAM_LENS_D / 2, x1, x1 + P.PANEL_T + P.CAM_LENS_PROTRUDE) for y, z in lens_centers()
    ]
    return board + back + lenses[0] + lenses[1]


def mic() -> Manifold:
    z0 = P.Z_TOP - P.MIC_PAD_RECESS + P.MIC_PAD_H
    return cyl("z", (P.MIC_X, P.MIC_Y, 0), P.MIC_D / 2, z0, z0 + P.MIC_H)


def speaker() -> Manifold:
    return cyl("x", (0, P.SPK_Y, P.SPK_Z), P.SPK_D / 2, P.SPK_FRONT_X, P.SPK_FRONT_X + P.SPK_L)


def switch() -> Manifold:
    """面板安裝撥動開關的本體（[估] 8 × 13 × 10 mm，在後艙蓋內側）。"""
    return box(P.REAR_X, P.REAR_X + 10.0, P.SWITCH_Y - 4.0, P.SWITCH_Y + 4.0, P.SWITCH_Z - 6.5, P.SWITCH_Z + 6.5)


def led() -> Manifold:
    return cyl("x", (0, P.LED_Y, P.LED_Z), 1.6, P.FRONT_X - 6.0, P.FRONT_X)


def all_mocks() -> dict[str, Manifold]:
    out = {f"eye_module_{i}": eye_module(y, z) for i, (y, z) in enumerate(eye_centers())}
    out.update(camera=camera(), mic=mic(), speaker=speaker(), switch=switch(), led=led())
    return out
