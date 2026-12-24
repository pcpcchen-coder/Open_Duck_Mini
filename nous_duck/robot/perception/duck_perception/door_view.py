"""停在門口抬頭看：前面這片是不是**確定不是**關著的門（給 ADR-0035 叫人起床的導航用；C 線 2026-12-24 提出）。

導航只有地面的 2D 點，「門關著」和「門口放了一個和門一樣寬的箱子」看起來一樣。這裡用雙目看門口那個平面的上半部：

- `open_above_m`：從這個高度往上到畫面上緣，都看得到門口後面至少 `BEYOND_M` 的東西。箱子就算是素色，上方也看得到後面的房間，
  所以這一項低於約 0.8 m 就**不是**關著的門。值不會低於畫面下緣（站 0.6 m 時約 0.52 m）。
- `top_m`：門口那片平面看得到的最高點；碰到畫面上緣時就是上緣的高度，實際可能更高。
- 門口沒看到東西、卻在別的距離量到一片 → `distance_mismatch`（門的位置估錯，或後面不到 1 m 就有東西）。
- 門中心離機身超過 `MAX_DOOR_M` → `too_far`，不看。
- 素色門板沒有花紋，比對不到 → 兩項都沒有 → `valid: false`、`low_texture`。**不猜。**

分不出來的：素色門板和 1 m 以上的素色高箱子（都是 `low_texture`）。看錯的可能：門實際比導航給的位置遠 1 m 以上；鏡面或玻璃門會看到「後面」有東西。
這項結果只會讓「門關著」改判成「通的」，所以**任何不確定都要落在「不知道」**。
所以導航只能拿它來否定「門關著」，不能拿它來更肯定是門。

作法：校正後的左右眼 → StereoBM 視差（參數和前方障礙相同）→ 用讀回的頭角度換到機身座標。每個像素的視線先算會穿過門口平面的
哪個高度，再看實際量到的東西是在平面上還是後面；沒有視差的像素也算在分母裡，所以大片看不清楚時不會成立。

驗證層級：**單元測試（合成雙目畫面 mock）**。沒有看過真的門，門檻全部是假設值。影像只在記憶體裡。
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

from .front_calib import FrontStereoCalib, rectify_maps
from .front_obstacles import DetectorParams
from .tag_detect import HeadAngles, camera_at_head

#: 門口後面至少這麼遠的東西才算「看得到後面」。導航把門的位置估近了，關著的門也會落在「後面」，所以要比位置誤差大很多
BEYOND_M = 1.0
#: 門中心離機身超過這個距離不看（只在 0.6～0.9 m 驗過；再遠視差太小，校正歪一點就會看錯）
MAX_DOOR_M = 1.0
REASONS = ("ok", "low_texture", "distance_mismatch", "too_far", "out_of_view", "head_moving", "head_pose", "too_dark", "no_calibration", "privacy", "eyes_down",
           "ring_not_shown", "camera_off")


@dataclass(frozen=True)
class DoorSpec:
    """導航估計的門口（機身座標）：門中心、門面朝鴨子這邊的方向、門寬。"""

    x: float
    y: float
    yaw: float
    width_m: float

    @property
    def too_far(self) -> bool:
        return math.hypot(self.x, self.y) > MAX_DOOR_M


@dataclass(frozen=True)
class DoorParams:
    bin_m: float = 0.05
    side_margin_m: float = 0.08  # 兩邊各扣掉多少（門框與位置誤差）
    front_m: float = 0.35  # 平面可以比門口線近多少（箱子放在門前）
    back_m: float = 0.20
    beyond_frac: float = 0.6
    on_frac: float = 0.4
    max_near_in_open: float = 0.1  # 「通的」高度格裡，比 `BEYOND_M` 近的最多佔多少
    mismatch_frac: float = 0.3  # 沒看到門口平面、但有這麼多像素量到別的距離
    min_open_m: float = 0.15  # 看得到後面的部分至少要有多高
    min_px: int = 150  # 一個高度格至少要有幾個像素
    flat_rms_m: float = 0.02
    dark_mean: float = 20.0


@dataclass(frozen=True)
class DoorView:
    reason: str
    dist_m: float | None = None  # 機身原點沿著門面法線到那片平面
    width_m: float | None = None  # 看得到的寬度（受畫面限制，不是實際寬度）
    top_m: float | None = None
    open_above_m: float | None = None
    flat: bool | None = None

    @property
    def valid(self) -> bool:
        return self.reason == "ok"


class DoorViewer:
    def __init__(self, calib: FrontStereoCalib, params: DoorParams | None = None, maps=None) -> None:
        import cv2

        self.calib, self.p = calib, params or DoorParams()
        self.maps = maps if maps is not None else rectify_maps(calib)
        d = DetectorParams()
        self._bm = cv2.StereoBM_create(numDisparities=d.num_disparities, blockSize=d.block_size)
        self._bm.setUniquenessRatio(d.uniqueness_ratio)
        self._bm.setTextureThreshold(d.texture_threshold)
        self._bm.setSpeckleWindowSize(d.speckle_window)
        self._bm.setSpeckleRange(d.speckle_range)
        w, h = calib.eye_size
        half = d.block_size // 2 + 1
        #: StereoBM 算得到的範圍；外面的像素不算「看不清楚」
        self._usable = np.zeros((h, w), dtype=bool)
        self._usable[half:h - half, d.num_disparities + half:w - half] = True
        ri = calib.rectified
        u, v = np.meshgrid(np.arange(w, dtype=np.float64), np.arange(h, dtype=np.float64))
        self._rays = np.stack([(u - ri.cx) / ri.fx, (v - ri.cy) / ri.fy, np.ones_like(u)], axis=-1)

    def look(self, left: np.ndarray, right: np.ndarray, head: HeadAngles, door: DoorSpec) -> DoorView:
        import cv2

        p, ri = self.p, self.calib.rectified
        if door.too_far:
            return DoorView("too_far")
        gl, gr = (g if g.ndim == 2 else cv2.cvtColor(g, cv2.COLOR_BGR2GRAY) for g in (left, right))
        if self.maps is not None:
            gl, gr = cv2.remap(gl, *self.maps[0], cv2.INTER_LINEAR), cv2.remap(gr, *self.maps[1], cv2.INTER_LINEAR)
        if float(gl[::4, ::4].mean()) < p.dark_mean:
            return DoorView("too_dark")

        R, cam = camera_at_head(self.calib, head)
        into = -np.array([math.cos(door.yaw), math.sin(door.yaw), 0.0])  # 穿過門往裡面
        side = np.array([-into[1], into[0], 0.0])
        centre = np.array([door.x, door.y, 0.0])
        rays = self._rays @ R.T
        fwd = rays @ into
        gap = float((centre - cam) @ into)  # 鏡頭到門口平面
        if gap < 0.15:
            return DoorView("out_of_view")
        with np.errstate(divide="ignore", invalid="ignore"):
            t = np.where(fwd > 0.05, gap / fwd, np.nan)  # 視線走到門口平面的深度
        height = cam[2] + t * rays[..., 2]
        across = (cam - centre) @ side + t * (rays @ side)
        roi = self._usable & np.isfinite(t) & (np.abs(across) <= door.width_m / 2 - p.side_margin_m) & (height > 0)
        if roi.sum() < 4 * p.min_px:
            return DoorView("out_of_view")

        disp = self._bm.compute(gl, gr).astype(np.float32) / 16.0
        seen = roi & (disp > 0.5)
        with np.errstate(divide="ignore", invalid="ignore"):
            z = np.where(seen, ri.fx * ri.baseline_m / disp, np.nan)
        past = z * fwd - gap  # 比門口平面遠多少
        beyond = seen & (past >= BEYOND_M)
        near = seen & (past < BEYOND_M)
        on = seen & (past >= -p.front_m) & (past <= p.back_m)

        idx = np.floor(height[roi] / p.bin_m).astype(int)
        lo, n = idx.min(), idx.max() - idx.min() + 1
        total = np.bincount(idx - lo, minlength=n)
        f_beyond = np.bincount(idx - lo, weights=beyond[roi], minlength=n) / np.maximum(total, 1)
        f_on = np.bincount(idx - lo, weights=on[roi], minlength=n) / np.maximum(total, 1)
        f_near = np.bincount(idx - lo, weights=near[roi], minlength=n) / np.maximum(total, 1)
        bins = np.nonzero(total >= p.min_px)[0]
        if len(bins) == 0:
            return DoorView("out_of_view")

        open_from = None
        for b in bins[::-1]:  # 從畫面上緣往下，中間不能斷
            if f_beyond[b] < p.beyond_frac or f_near[b] > p.max_near_in_open:
                break
            open_from = b
        open_above = None
        if open_from is not None and (bins[-1] - open_from + 1) * p.bin_m >= p.min_open_m - 1e-9:
            open_above = float(max((open_from + lo) * p.bin_m, height[roi].min()))

        dist = width = top = flat = None
        solid = [b for b in bins if f_on[b] >= p.on_frac]
        if solid:
            pts = cam + rays[on] * z[on][:, None]
            along, lateral = pts @ into, pts @ side
            dist = float(np.median(along))
            top = float(min((solid[-1] + lo + 1) * p.bin_m, np.percentile(pts[:, 2], 99)))
            width = float(np.percentile(lateral, 98) - np.percentile(lateral, 2))
            A = np.stack([lateral, pts[:, 2], np.ones(len(pts))], axis=1)
            fit = np.abs(along - dist) < 0.10
            res = along[fit] - A[fit] @ np.linalg.lstsq(A[fit], along[fit], rcond=None)[0]
            flat = bool(fit.mean() > 0.9 and np.sqrt(np.mean(res**2)) < p.flat_rms_m)
        if open_above is None and top is None:
            return DoorView("distance_mismatch" if seen.sum() >= p.mismatch_frac * roi.sum() else "low_texture")
        return DoorView("ok", dist, width, top, open_above, flat)


# ---- 格式（請求的 `door`、送出的 `door_view`） ----

VERSION = 1


def _num(x) -> bool:
    if not isinstance(x, (int, float)) or isinstance(x, bool):
        return False
    try:
        return math.isfinite(x)
    except OverflowError:  # 大到轉不成浮點數的整數
        return False


def parse_door(d) -> DoorSpec | None:
    if not isinstance(d, dict) or not all(_num(d.get(k)) for k in ("x", "y", "yaw", "width_m")):
        return None
    if not 0.4 <= d["width_m"] <= 1.5 or not 0.2 <= math.hypot(d["x"], d["y"]) <= 2.0:
        return None
    return DoorSpec(float(d["x"]), float(d["y"]), float(d["yaw"]), float(d["width_m"]))


def door_view_message(mission_id: str, req: int, seq: int, t_capture: float, view: DoorView, head: HeadAngles | None, mock: bool) -> dict:
    def r(x):
        return None if x is None or not view.valid else round(x, 3)

    return {
        "type": "door_view", "v": VERSION, "seq": seq, "mission_id": mission_id, "req": req, "t_capture": round(t_capture, 3), "frame": "base",
        "valid": view.valid, "reason": view.reason,
        "head": None if head is None else {"pitch_deg": round(head.pitch, 2), "yaw_deg": round(head.head_yaw, 2)},
        "dist_m": r(view.dist_m), "width_m": r(view.width_m), "top_m": r(view.top_m), "open_above_m": r(view.open_above_m),
        "flat": view.flat if view.valid else None, "mock": bool(mock),
    }


_KEYS = {"type", "v", "seq", "mission_id", "req", "t_capture", "frame", "valid", "reason", "head", "dist_m", "width_m", "top_m", "open_above_m",
         "flat", "mock"}


def check_message(m) -> str | None:
    """格式不合時回傳原因；合格回 None。給兩端的測試用。"""
    if not isinstance(m, dict) or set(m) != _KEYS:
        return "keys"
    if m["type"] != "door_view" or m["v"] != VERSION or m["frame"] != "base" or not isinstance(m["mission_id"], str):
        return "type, v, frame or mission_id"
    if not (isinstance(m["seq"], int) and isinstance(m["req"], int) and _num(m["t_capture"]) and isinstance(m["mock"], bool)):
        return "seq, req, t_capture or mock"
    if m["reason"] not in REASONS or m["valid"] is not (m["reason"] == "ok"):
        return "valid or reason"
    vals = [m[k] for k in ("dist_m", "width_m", "top_m", "open_above_m")]
    if any(v is not None and not _num(v) for v in vals) or m["flat"] not in (None, True, False):
        return "numbers"
    if m["valid"] is False and (any(v is not None for v in vals) or m["flat"] is not None):
        return "numbers without valid"
    if m["valid"] and (m["head"] is None or (m["top_m"] is None and m["open_above_m"] is None)):
        return "valid without head or height"
    return None
