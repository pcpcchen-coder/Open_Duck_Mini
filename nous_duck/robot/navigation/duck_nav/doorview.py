"""門口那一片是不是關著的門板（ADR-0035 §6）。純幾何，輸入是前方鏡頭記下的地面 2D 點（ADR-0029 §8.2）。

只有「整個門寬都被擋住、排成一條平的線、位置在門口那條線附近、後面看不到地面」才說 `flat`；其他一律不說是門。
**限制**：一片和門一樣寬、放在門口的平面箱子，2D 點分不出來。`above_door` 用感知端抬頭看的結果否定它（預設關，ADR-0035 §6.1）。
驗證層級：單元測試＋mock 點。沒有真的深度資料、沒有實機；數值都是暫定。
"""

from __future__ import annotations

import math

#: 門寬切成這麼寬一格算涵蓋率（m）
BIN_M = 0.08
#: 要涵蓋門寬的這麼多才算整片（兩端各容許約一格：門框邊緣、位置誤差）
MIN_COVER = 0.85
#: 門板離門口那條線最遠（m）：牆厚＋位置誤差
MAX_OFFSET_M = 0.30
#: 點離擬合的直線這麼近才算平（m，取第 90 百分位）
MAX_RESIDUAL_M = 0.05
#: 直線最斜（tan）：航向誤差；半開的門板斜得多
MAX_SLOPE = 0.35
#: 門板後面這麼遠以外看到地面，就不是關著（m）；幾格才算
BEYOND_M = 0.12
BEYOND_CELLS = 3


def door_frame(door, from_xy) -> tuple[tuple[float, float], tuple[float, float]]:
    """門口的座標軸：(沿門板的單位向量, 指向 `from_xy` 那一側的法線)。"""
    if door.axis == "x":
        return (1.0, 0.0), (0.0, 1.0 if from_xy[1] > door.center[1] else -1.0)
    return (0.0, 1.0), (1.0 if from_xy[0] > door.center[0] else -1.0, 0.0)


def door_view(door, from_xy, points, ground) -> dict:
    """`points`：障礙點、`ground`：看過是地面的點（都是地圖座標）。回傳
    `{face: flat|partial|none, cover, offset_m, ground_beyond}`；只有相對量，沒有地圖座標。"""
    (ux, uy), (nx, ny) = door_frame(door, from_xy)
    cx, cy = door.center
    half = door.width_m / 2

    def uv(p):
        dx, dy = p[0] - cx, p[1] - cy
        return dx * ux + dy * uy, dx * nx + dy * ny

    n = max(1, int(math.ceil(door.width_m / BIN_M - 1e-9)))
    front: dict[int, tuple[float, float]] = {}  # 每一格最靠近鴨子的點
    for p in points:
        u, v = uv(p)
        if abs(u) > half or abs(v) > 0.6:
            continue
        k = min(n - 1, int((u + half) / door.width_m * n))
        if k not in front or v > front[k][1]:
            front[k] = (u, v)
    if not front:
        return {"face": "none", "cover": 0.0, "offset_m": None, "ground_beyond": False}
    us, vs = [p[0] for p in front.values()], [p[1] for p in front.values()]
    mu, mv = sum(us) / len(us), sum(vs) / len(vs)
    suu = sum((u - mu) ** 2 for u in us)
    slope = sum((u - mu) * (v - mv) for u, v in front.values()) / suu if suu > 1e-9 else 0.0
    res = sorted(abs(v - mv - slope * (u - mu)) for u, v in front.values())
    r90 = res[min(len(res) - 1, int(0.9 * len(res)))]
    beyond = 0
    for p in ground:
        u, v = uv(p)
        if abs(u) <= half and -0.8 <= v < mv + slope * (u - mu) - BEYOND_M:
            beyond += 1
    cover = len(front) / n
    offset = mv - slope * mu
    flat = (cover >= MIN_COVER and abs(offset) <= MAX_OFFSET_M and r90 <= MAX_RESIDUAL_M and abs(slope) <= MAX_SLOPE
            and beyond < BEYOND_CELLS)
    return {"face": "flat" if flat else "partial", "cover": round(cover, 2), "offset_m": round(offset, 2),
            "ground_beyond": beyond >= BEYOND_CELLS}


#: 頭還沒抬到位時一定會先收到的原因：只有在第一張看得清楚的之前才不算數
HEAD_RISING = ("head_moving", "head_pose")


def above_door(looks, min_obs: int, open_m: float) -> tuple[str, str]:
    """抬頭看到的（`look_link.DoorObs` 清單，依時間）→ (`open`｜`unknown`, 原因)。`open`＝門口上方看得到後面，**不是**關著的門。

    頭抬到位之後的**每一張**都要說是通的，而且至少 `min_obs` 張。只要有一張是「不知道」（不論原因）或量到別的東西，
    就是不知道，維持 2D 的判斷。開頭頭還在抬的那幾張（`HEAD_RISING`）不算；看清楚過之後又出現就算。
    """
    k = next((i for i, o in enumerate(looks) if o.valid or o.reason not in HEAD_RISING), None)
    if k is None:
        return "unknown", looks[-1].reason if looks else "no_reply"
    seen = looks[k:]
    bad = next((o.reason for o in seen if not o.valid), None)
    if bad is not None:
        return "unknown", bad
    if any(o.open_above_m is None or o.open_above_m >= open_m or (o.top_m is not None and o.top_m >= open_m) for o in seen):
        return "unknown", "not_open"
    return ("open", "ok") if len(seen) >= min_obs else ("unknown", "too_few")
