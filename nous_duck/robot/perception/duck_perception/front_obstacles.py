"""前方障礙偵測（ADR-0029）：雙目視差 → 高出地面的點 → 機身座標的障礙點。

輸入是**沒有鏡像**的左右眼影像（真的鏡頭用 `UvcStereoSource` 的預設 `mirror=True`，它已經把原始的整張鏡像翻回來；ADR-0029 §7.2）、
校正參數（`front_calib.py`）與 duckd 讀回的頭角度。輸出是 `FrontObstacleResult`，再用
`front_obstacles_message` 變成送給 duck-nav 的 JSON（ADR-0029 §8.2）。

做法（ADR-0029 §1）：

1. 依校正參數重映射（合成畫面本來就是校正後的，略過）。
2. `cv2.StereoBM` 算視差；每個有效像素換成鏡頭座標的 3D 點，再用鏡頭姿勢（含低頭角度修正）換到機身座標。
3. 機身座標裡離地 ≥ `min_height_m`、≤ `max_height_m`，並且在偵測範圍（|y| ≤ `detect_half_w_m`、x ≤ `max_range_m`）
   裡的像素算「凸起」。偵測範圍比停車走廊（`half_w_m`）寬，給導航繞路用（C 線 2026-12-20）。
4. 凸起像素分到 `cell_m` 的格子，像素太少的格子丟掉，再把相連的格子分團，太小的團丟掉（雜訊）。
5. 每格留一點（格內最近的那幾個像素的 x），照 x 由近到遠排序，最多 `max_points` 點。
6. **看不到的洞也當成可能有東西**（ADR-0029「看不清楚時停」）：走廊裡照幾何應該看得到地面、卻比對不到視差的
   成片區域（素色的箱子、櫃腳、桶子，也可能是反光或素色地墊），取它在畫面上的下緣換成地面位置，當成障礙點回報。
   比 `hole_min_width_m` 窄的洞不報（素色細柱可能漏），門檻未校準。每個點標來源 `point_src`：`bump`（凸起）或
   `hole`（洞；被擋住、只有一眼看到的地面也是洞，會讓障礙看起來比真的寬）。
7. `coverage` 是停車走廊裡這一幀地面真的有比對到的那段（從近往遠連續的列）：一列走廊裡有夠大的洞就不算看過；
   遇到走廊裡最近的障礙點（含洞）就截止（後面被擋住，不能當成看過）。
8. `seen`（給繞路用）：地面分成 x 每 `seen_bin_m`、y 每 `seen_cell_y_m` 的格子；格子裡照幾何該看到的地面像素，
   有一半以上比對到「在地面上」（離地 < `min_height_m`）的視差，而且格子裡沒有凸起、沒有洞，才算看過。
   每一段 x 從中線往兩側找連續看過的格子；中線本身沒看過就不放。障礙後面的影子沒有地面像素，自然不算看過。
   點超過 `max_points` 時，先留停車走廊裡的點（由近到遠），剩下的名額再給走廊外的（由近到遠），輸出仍照 x 排序；
   `coverage` 用截斷前的走廊點截止；`seen` 只留到第一個被丟掉的點之前（被丟掉的點所在的地方不能當成看過）。

`valid` 是 false 時一定帶 `reason`（ADR-0029 §4.1）。門檻都是**起點值，未實機校準**。

驗證層級：合成雙目 fixture（`synthetic_floor.py`，mock）。**沒有用真的鏡頭驗證。**
影像只在記憶體裡處理，這個模組沒有任何寫檔功能。
"""

from __future__ import annotations

import math
import time
from dataclasses import dataclass, field

import numpy as np

from .front_calib import CameraPose, FrontStereoCalib, cam_to_base_rotation, pose_at_head, rectify_maps

MESSAGE_TYPE = "front_obstacles"
MESSAGE_VERSION = 1
REASONS = ("ok", "camera_off", "no_calibration", "head_pose", "too_dark", "low_texture", "overloaded",
           "privacy", "eyes_down", "ring_not_shown")  # 最後三個 2026-12-24 從 camera_off 分出來；導航對原因不分種類，一律當看不清楚


@dataclass(frozen=True)
class HeadReading:
    """duckd status 的頭部讀回（ADR-0029 §2.1；欄位跟著 A 線的看路請求定案再對）。"""

    #: 讀回的頭俯仰（度，duckd 負值＝往下）；讀不到為 None。
    pitch_deg: float | None
    yaw_deg: float | None = None
    #: duckd 判斷的「在看路姿勢」；None＝duckd 沒給，改用 `tol_deg` 自己比。
    at_pose: bool | None = None
    #: duckd 的 `head.owner`（estop／rest／parked／relaxed／gesture／local／conversation／之後的 nav_look）。
    owner: str | None = None
    #: 看路請求有效但沒照做的原因（A 線提案的 `look.blocked`）。
    blocked: str | None = None


@dataclass(frozen=True)
class DetectorParams:
    """偵測參數。標「未校準」的都是起點值，要用 Pi 上的量測調（ADR-0029 §10 層 2）。"""

    min_height_m: float = 0.04  # ADR-0029 暫用建議值（§12.2 第 4 項）
    max_height_m: float = 0.45  # 鴨子身高以內才算（§1.3）
    half_w_m: float = 0.16  # 車前停車走廊半寬（ADR-0029 §1）：coverage 與 low_texture 用
    detect_half_w_m: float = 0.40  # 偵測與 seen 的半寬（C 線繞路用；近處畫面比它窄，照實際看到的）
    max_range_m: float = 1.5  # 機身 x 上限
    cell_m: float = 0.04  # 分格（§8.2：3～4 cm）
    min_cell_pixels: int = 6  # 未校準
    min_component_pixels: int = 40  # 未校準
    nearest_quantile: float = 0.05  # 每格取第 5 百分位的 x 當「最近」，避開單一雜訊像素
    max_points: int = 64
    num_disparities: int = 80  # 640 寬時 Z ≥ f·B/80 ≈ 0.33 m 才比得到（§6）
    block_size: int = 11
    uniqueness_ratio: int = 10
    texture_threshold: int = 10
    speckle_window: int = 100
    speckle_range: int = 2
    dark_mean: float = 20.0  # 地面區域平均亮度低於它 → too_dark（未校準）
    min_valid_ratio: float = 0.30  # 地面區域有效視差比例低於它 → low_texture（§4.1，未校準）
    row_seen_ratio: float = 0.5  # 一列地面有這麼多有效視差才算「看過」（coverage 用）
    row_gap_allow: int = 3  # coverage 往遠處延伸時容許連續幾列沒看到
    hole_min_width_m: float = 0.03  # 洞的下緣在地面上至少這麼寬才報（未校準）
    hole_min_rows: int = 3  # 洞至少跨這麼多列（未校準）
    hole_min_px: int = 30  # 洞至少這麼多像素（未校準）
    seen_bin_m: float = 0.05  # seen 每筆的 x 長度（C 線定）
    seen_cell_y_m: float = 0.02  # seen 橫向的格子寬
    seen_ratio: float = 0.5  # 格子裡比對到地面的比例至少這麼多才算看過（未校準）
    head_tol_deg: float = 3.0  # duckd 沒給 at_pose 時自己比的容差
    max_age_s: float = 0.3  # 處理完時離拍攝超過它 → overloaded（§8.3）


@dataclass
class FrontObstacleResult:
    valid: bool
    reason: str
    points: list[tuple[float, float]] = field(default_factory=list)
    coverage: dict | None = None
    head: HeadReading | None = None
    #: 量測用的數字（不送給導航）：有效比例、平均亮度、凸起像素數、處理毫秒……
    stats: dict = field(default_factory=dict)
    #: 和 points 一一對應：`bump`（凸起）或 `hole`（沒視差的洞）
    point_src: list[str] = field(default_factory=list)
    #: 給繞路用的看過範圍：`[[x, y_right, y_left], ...]`，每筆代表地面 [x, x + seen_bin_m)；invalid 時 None
    seen: list[list[float]] | None = None


def invalid(reason: str, head: HeadReading | None = None, **stats) -> FrontObstacleResult:
    if reason not in REASONS or reason == "ok":
        raise ValueError(reason)
    return FrontObstacleResult(False, reason, [], None, head, dict(stats))


@dataclass
class _Geometry:
    """某個鏡頭姿勢下，每個像素看到的地面位置（只和姿勢有關，快取起來）。"""

    pose: CameraPose
    R: np.ndarray
    origin: np.ndarray
    ground_x: np.ndarray  # H×W，看不到地面（往上看）是 inf
    ground_y: np.ndarray
    roi: np.ndarray  # H×W bool：停車走廊裡的地面、不在自己入鏡的區域
    roi_wide: np.ndarray  # H×W bool：偵測範圍（|y| ≤ detect_half_w_m）裡的地面，扣掉自己入鏡與 StereoBM 邊緣
    row_x: np.ndarray  # 每列中間那個像素的地面 x
    row_half_w: np.ndarray  # 每列地面在畫面裡的半寬（兩側較窄的那邊）
    seen_cell: np.ndarray  # H×W int：seen 格子編號（不在偵測範圍是 -1）
    seen_expect: np.ndarray  # 每個 seen 格子照幾何該看到的像素數


class FrontObstacleDetector:
    """一台鏡頭一個；不是執行緒安全的（StereoBM 物件共用）。"""

    def __init__(self, calib: FrontStereoCalib | None, params: DetectorParams | None = None):
        import cv2

        self.calib = calib
        self.params = params or DetectorParams()
        self.calib_error: str | None = None if calib is not None else "no calibration"
        self.maps = None
        if calib is not None:
            try:
                self.maps = rectify_maps(calib)
            except ValueError as exc:
                self.calib_error = str(exc)
        p = self.params
        bm = cv2.StereoBM_create(numDisparities=p.num_disparities, blockSize=p.block_size)
        bm.setUniquenessRatio(p.uniqueness_ratio)
        bm.setTextureThreshold(p.texture_threshold)
        bm.setSpeckleWindowSize(p.speckle_window)
        bm.setSpeckleRange(p.speckle_range)
        bm.setMinDisparity(0)
        self._bm = bm
        #: 校正程式找「自己入鏡的區域」用：設成 True 時 `detect` 會把這一幀高出地面的像素留在 `last_bump_mask`、
        #: 比對不到視差的像素（扣掉 StereoBM 永遠算不到的邊緣）留在 `last_unseen_mask`。都是布林圖，不是影像。
        self.keep_bump_mask = False
        self.last_bump_mask: np.ndarray | None = None
        self.last_unseen_mask: np.ndarray | None = None
        self._geo: _Geometry | None = None
        self._bm_ok = None
        if calib is not None:
            w, h = calib.eye_size
            half = p.block_size // 2
            ok = np.zeros((h, w), dtype=bool)
            ok[half + 1 : h - half - 1, p.num_disparities + half + 1 : w - half - 1] = True
            self._bm_ok = ok

    # ---- 幾何 ----

    def geometry(self, pose: CameraPose) -> _Geometry:
        key = (round(pose.pitch_down_deg, 2), round(pose.roll_deg, 2), round(pose.yaw_deg, 2))
        g = self._geo
        if g is not None and (round(g.pose.pitch_down_deg, 2), round(g.pose.roll_deg, 2), round(g.pose.yaw_deg, 2)) == key:
            return g
        c, p = self.calib, self.params
        w, h = c.eye_size
        ri = c.rectified
        R = cam_to_base_rotation(pose.pitch_down_deg, pose.roll_deg, pose.yaw_deg)
        origin = np.array([pose.x_m, pose.y_m, pose.z_m])
        u, v = np.meshgrid(np.arange(w, dtype=np.float64), np.arange(h, dtype=np.float64))
        d = np.stack([(u - ri.cx) / ri.fx, (v - ri.cy) / ri.fy, np.ones_like(u)], axis=-1) @ R.T
        with np.errstate(divide="ignore", invalid="ignore"):
            t = np.where(d[..., 2] < -1e-9, -origin[2] / d[..., 2], np.inf)
        gx = np.where(np.isfinite(t), origin[0] + d[..., 0] * t, np.inf)
        gy = np.where(np.isfinite(t), origin[1] + d[..., 1] * t, np.inf)
        ground = np.isfinite(gx) & (gx > 0) & (gx <= p.max_range_m)
        for u0, v0, u1, v1 in c.self_mask:
            ground[max(v0, 0) : max(v1, 0), max(u0, 0) : max(u1, 0)] = False
        roi = ground & (np.abs(gy) <= p.half_w_m)
        roi_wide = ground & (np.abs(gy) < p.detect_half_w_m) & self._bm_ok
        row_x = gx[:, w // 2]
        row_half_w = np.minimum(np.abs(gy[:, 0]), np.abs(gy[:, -1]))
        nx, ny = self._seen_shape()
        cell = np.full((h, w), -1, dtype=np.int64)
        ix = np.floor(gx[roi_wide] / p.seen_bin_m).astype(np.int64)
        iy = np.floor((gy[roi_wide] + p.detect_half_w_m) / p.seen_cell_y_m).astype(np.int64)
        inside = (ix < nx) & (iy >= 0) & (iy < ny)
        idx = np.where(inside, ix * ny + iy, -1)
        cell[roi_wide] = idx
        expect = np.bincount(idx[idx >= 0], minlength=nx * ny)
        self._geo = _Geometry(pose, R, origin, gx, gy, roi, roi_wide, row_x, row_half_w, cell, expect)
        return self._geo

    def _seen_shape(self) -> tuple[int, int]:
        p = self.params
        nx = int(math.floor(p.max_range_m / p.seen_bin_m + 1e-9))  # 只放整段都在 max_range 內的
        ny = int(round(2 * p.detect_half_w_m / p.seen_cell_y_m))
        return nx, ny

    # ---- 主流程 ----

    def detect(
        self,
        left: np.ndarray,
        right: np.ndarray,
        head: HeadReading | None,
        t_capture: float | None = None,
        now: float | None = None,
    ) -> FrontObstacleResult:
        import cv2

        t0 = time.perf_counter()
        p, c = self.params, self.calib
        if c is None or self.calib_error:
            return invalid("no_calibration", head, error=self.calib_error)
        w, h = c.eye_size
        if left is None or right is None or left.shape[:2] != (h, w) or right.shape[:2] != (h, w):
            return invalid("no_calibration", head, error="image size does not match calibration")
        if head is None or head.pitch_deg is None:
            return invalid("head_pose", head, error="no head reading")
        if head.at_pose is False:
            return invalid("head_pose", head)
        if head.at_pose is None and abs(head.pitch_deg - c.camera_pose.head_pitch_ref_deg) > p.head_tol_deg:
            return invalid("head_pose", head)

        gl = left if left.ndim == 2 else cv2.cvtColor(left, cv2.COLOR_BGR2GRAY)
        gr = right if right.ndim == 2 else cv2.cvtColor(right, cv2.COLOR_BGR2GRAY)
        if self.maps is not None:
            (m1a, m1b), (m2a, m2b) = self.maps
            gl = cv2.remap(gl, m1a, m1b, cv2.INTER_LINEAR)
            gr = cv2.remap(gr, m2a, m2b, cv2.INTER_LINEAR)

        pose = pose_at_head(c, head.pitch_deg)
        geo = self.geometry(pose)
        n_roi = int(geo.roi.sum())
        if n_roi == 0:
            return invalid("head_pose", head, error="no ground in view")
        mean_luma = float(gl[geo.roi].mean())
        if mean_luma < p.dark_mean:
            return invalid("too_dark", head, mean_luma=round(mean_luma, 1))

        disp = self._bm.compute(gl, gr).astype(np.float32) / 16.0
        valid_px = disp > 0.5
        for u0, v0, u1, v1 in c.self_mask:
            valid_px[max(v0, 0) : max(v1, 0), max(u0, 0) : max(u1, 0)] = False
        if self.keep_bump_mask:
            self.last_unseen_mask = ~valid_px & self._bm_ok
            self.last_bump_mask = None
        roi = geo.roi & self._bm_ok
        valid_ratio = float(valid_px[roi].mean()) if roi.any() else 0.0
        stats = {"mean_luma": round(mean_luma, 1), "valid_ratio": round(valid_ratio, 3)}
        if valid_ratio < p.min_valid_ratio:
            return invalid("low_texture", head, **stats)

        # 3D：只算有效像素
        ri = c.rectified
        vv, uu = np.nonzero(valid_px)
        d = disp[vv, uu].astype(np.float64)
        Z = ri.fx * ri.baseline_m / d
        cam = np.stack([(uu - ri.cx) * Z / ri.fx, (vv - ri.cy) * Z / ri.fy, Z], axis=1)
        base = cam @ geo.R.T + geo.origin
        x, y, z = base[:, 0], base[:, 1], base[:, 2]
        bump = (z >= p.min_height_m) & (z <= p.max_height_m) & (np.abs(y) <= p.detect_half_w_m) & (x > 0) & (x <= p.max_range_m)
        if self.keep_bump_mask:
            m = np.zeros(valid_px.shape, dtype=bool)
            m[vv[bump], uu[bump]] = True
            self.last_bump_mask = m
        bump_pts = self._cluster(x[bump], y[bump])
        stats["bump_px"] = int(bump.sum())
        hole_pts, hole_mask = self._holes(geo, geo.roi_wide, valid_px)
        stats["hole_points"] = len(hole_pts)
        tagged = sorted([(pt, "bump") for pt in bump_pts] + [(pt, "hole") for pt in hole_pts], key=lambda t: t[0])
        # 截斷時停車走廊裡的點優先（整合線 2026-12-20）：走廊外近處的雜物不能把走廊裡較遠的障礙擠掉
        in_c = [t for t in tagged if abs(t[0][1]) <= p.half_w_m]
        out_c = [t for t in tagged if abs(t[0][1]) > p.half_w_m]
        keep_c = in_c[: p.max_points]
        n_out = p.max_points - len(keep_c)
        dropped = in_c[p.max_points :] + out_c[n_out:]
        kept = sorted(keep_c + out_c[:n_out], key=lambda t: t[0])
        points = [pt for pt, _ in kept]
        point_src = [src for _, src in kept]
        cut_x = min(t[0][0] for t in dropped) if dropped else None
        stats["truncated"] = bool(dropped)

        hole_rows = (hole_mask & roi).any(axis=1)
        # coverage 用截斷前的走廊點截止（最近的走廊點一定 ≤ 第一個被丟掉的走廊點）
        coverage = self._coverage(geo, roi, valid_px, [t[0] for t in in_c], hole_rows)
        on_ground = np.abs(z) < p.min_height_m
        # seen 只留到第一個被丟掉的點（不分走廊內外）之前
        seen = self._seen(geo, (x[on_ground], y[on_ground]), (x[bump], y[bump]), hole_mask, cut_x)
        if t_capture is not None and now is not None and now - t_capture > p.max_age_s:
            stats["age_s"] = round(now - t_capture, 3)
            return invalid("overloaded", head, **stats)
        stats["ms"] = round((time.perf_counter() - t0) * 1000, 1)
        return FrontObstacleResult(True, "ok", points, coverage, head, stats, point_src, seen)

    def _cluster(self, x: np.ndarray, y: np.ndarray) -> list[tuple[float, float]]:
        import cv2

        p = self.params
        if len(x) == 0:
            return []
        nx = int(math.ceil(p.max_range_m / p.cell_m)) + 1
        ny = int(math.ceil(2 * p.detect_half_w_m / p.cell_m)) + 1
        ix = np.clip(np.floor(x / p.cell_m).astype(np.int64), 0, nx - 1)
        iy = np.clip(np.floor((y + p.detect_half_w_m) / p.cell_m).astype(np.int64), 0, ny - 1)
        counts = np.zeros((nx, ny), dtype=np.int64)
        np.add.at(counts, (ix, iy), 1)
        occ = (counts >= p.min_cell_pixels).astype(np.uint8)
        if not occ.any():
            return []
        n, labels = cv2.connectedComponents(occ, connectivity=8)
        comp_px = np.bincount(labels.ravel(), weights=(counts * occ).ravel(), minlength=n)
        keep = occ.astype(bool) & (comp_px[labels] >= p.min_component_pixels)
        cell_ok = keep[ix, iy]
        if not cell_ok.any():
            return []
        x, y, ix, iy = x[cell_ok], y[cell_ok], ix[cell_ok], iy[cell_ok]
        cid = ix * ny + iy
        order = np.lexsort((x, cid))
        cid_s, x_s, y_s = cid[order], x[order], y[order]
        starts = np.flatnonzero(np.r_[True, cid_s[1:] != cid_s[:-1]])
        ends = np.r_[starts[1:], len(cid_s)]
        out = []
        for s, e in zip(starts, ends):
            k = s + int((e - s) * p.nearest_quantile)
            out.append((round(float(x_s[k]), 3), round(float(y_s[k]), 3)))
        out.sort()
        return out[: p.max_points]

    def _holes(self, geo: _Geometry, roi: np.ndarray, valid_px: np.ndarray) -> tuple[list[tuple[float, float]], np.ndarray]:
        """偵測範圍裡該看到地面卻沒有視差的成片區域 → 下緣的地面位置當成障礙點；回傳 (點, 算數的洞像素)。"""
        import cv2

        p = self.params
        hole_mask = np.zeros(roi.shape, dtype=bool)
        hole = (roi & ~valid_px).astype(np.uint8)
        if not hole.any():
            return [], hole_mask
        hole = cv2.morphologyEx(hole, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))  # 去掉零星的點
        n, labels, st, _ = cv2.connectedComponentsWithStats(hole, connectivity=8)
        xs, ys = [], []
        for k in range(1, n):
            if st[k, cv2.CC_STAT_AREA] < p.hole_min_px or st[k, cv2.CC_STAT_HEIGHT] < p.hole_min_rows:
                continue
            v0, hh = st[k, cv2.CC_STAT_TOP], st[k, cv2.CC_STAT_HEIGHT]
            u0, ww = st[k, cv2.CC_STAT_LEFT], st[k, cv2.CC_STAT_WIDTH]
            sub = labels[v0 : v0 + hh, u0 : u0 + ww] == k
            cols = np.flatnonzero(sub.any(axis=0))
            vb = v0 + hh - 1 - np.argmax(sub[::-1, cols], axis=0)  # 每一行最下面的洞像素
            ub = u0 + cols
            gx, gy = geo.ground_x[vb, ub], geo.ground_y[vb, ub]
            ok = np.isfinite(gx)
            if not ok.any() or float(gy[ok].max() - gy[ok].min()) < p.hole_min_width_m:
                continue
            xs.append(gx[ok])
            ys.append(gy[ok])
            hole_mask[v0 : v0 + hh, u0 : u0 + ww] |= sub
        if not xs:
            return [], hole_mask
        x, y = np.concatenate(xs), np.concatenate(ys)
        cell = (np.floor(x / p.cell_m).astype(np.int64), np.floor((y + p.detect_half_w_m) / p.cell_m).astype(np.int64))
        best: dict[tuple[int, int], tuple[float, float]] = {}
        for cx, cy, xv, yv in zip(cell[0], cell[1], x, y):
            key = (int(cx), int(cy))
            if key not in best or xv < best[key][0]:
                best[key] = (round(float(xv), 3), round(float(yv), 3))
        return sorted(best.values()), hole_mask

    def _seen(
        self,
        geo: _Geometry,
        ground_xy: tuple[np.ndarray, np.ndarray],
        bump_xy: tuple[np.ndarray, np.ndarray],
        hole_mask: np.ndarray,
        cut_x: float | None,
    ) -> list[list[float]]:
        """給繞路用的看過範圍（C 線 2026-12-20 定的格式）。"""
        p = self.params
        nx, ny = self._seen_shape()
        cell = geo.seen_cell

        def cells_of(xa: np.ndarray, ya: np.ndarray) -> np.ndarray:
            ix = np.floor(xa / p.seen_bin_m).astype(np.int64)
            iy = np.floor((ya + p.detect_half_w_m) / p.seen_cell_y_m).astype(np.int64)
            ok = (xa >= 0) & (ix < nx) & (iy >= 0) & (iy < ny)
            return ix[ok] * ny + iy[ok]

        # 用比對到的 3D 位置算（不是照幾何的位置）：擋住地面的東西最下面那一小段（離地 < 門檻）落在它自己的位置，
        # 不會被算成它後面的地面
        got = np.bincount(cells_of(*ground_xy), minlength=nx * ny)
        good = (geo.seen_expect > 0) & (got >= p.seen_ratio * np.maximum(geo.seen_expect, 1))
        bad = np.zeros(nx * ny, dtype=bool)
        bad[cells_of(*bump_xy)] = True
        hc = cell[hole_mask & (cell >= 0)]
        bad[hc] = True
        good = (good & ~bad).reshape(nx, ny)
        mid = ny // 2  # 中線在格子 mid−1 和 mid 中間
        out = []
        for i in range(nx):
            x0 = i * p.seen_bin_m
            if cut_x is not None and x0 + p.seen_bin_m > cut_x:
                break
            row = good[i]
            if not (row[mid - 1] and row[mid]):
                continue
            jl = mid
            while jl + 1 < ny and row[jl + 1]:
                jl += 1
            jr = mid - 1
            while jr - 1 >= 0 and row[jr - 1]:
                jr -= 1
            y_left = (jl + 1) * p.seen_cell_y_m - p.detect_half_w_m
            y_right = jr * p.seen_cell_y_m - p.detect_half_w_m
            out.append([round(x0, 3), round(y_right, 3), round(y_left, 3)])
        return out

    def _coverage(
        self, geo: _Geometry, roi: np.ndarray, valid_px: np.ndarray, points: list[tuple[float, float]], hole_rows: np.ndarray
    ) -> dict | None:
        p = self.params
        roi_rows = roi.sum(axis=1)
        seen_rows = (valid_px & roi).sum(axis=1)
        h = len(roi_rows)
        first = last = None
        gap = 0
        for v in range(h - 1, -1, -1):  # 從畫面底部（最近）往上（遠）
            if roi_rows[v] < 4:
                if first is not None:
                    gap += 1
                    if gap > p.row_gap_allow:
                        break
                continue
            if not hole_rows[v] and seen_rows[v] >= p.row_seen_ratio * roi_rows[v]:
                if first is None:
                    first = v
                last, gap = v, 0
            elif first is not None:
                gap += 1
                if gap > p.row_gap_allow:
                    break
        if first is None:
            return None
        x_min, x_max = float(geo.row_x[first]), float(min(geo.row_x[last], p.max_range_m))
        if points:
            x_max = min(x_max, points[0][0])  # 最近的障礙後面被擋住，不能當成看過
        half_w = float(min(p.half_w_m, geo.row_half_w[first]))
        return {"x_min": round(x_min, 3), "x_max": round(max(x_max, x_min), 3), "half_w": round(half_w, 3)}


# ---- 送給 duck-nav 的 JSON（ADR-0029 §8.2） ----


def _head_dict(head: HeadReading | None) -> dict | None:
    if head is None:
        return None
    r = lambda v: None if v is None else round(float(v), 1)  # noqa: E731
    return {"pitch_deg": r(head.pitch_deg), "yaw_deg": r(head.yaw_deg), "at_pose": head.at_pose, "owner": head.owner, "blocked": head.blocked}


def front_obstacles_message(result: FrontObstacleResult, seq: int, t_capture: float, mock: bool) -> dict:
    return {
        "v": MESSAGE_VERSION,
        "type": MESSAGE_TYPE,
        "seq": int(seq),
        "t_capture": round(float(t_capture), 4),
        "valid": bool(result.valid),
        "reason": result.reason,
        "frame": "base",
        "points": [[x, y] for x, y in result.points] if result.valid else [],
        "coverage": result.coverage if result.valid else None,
        "seen": [list(s) for s in result.seen] if result.valid and result.seen is not None else None,
        "point_src": list(result.point_src) if result.valid else [],
        "head": _head_dict(result.head),
        "mock": bool(mock),
    }


def check_message(m) -> str | None:
    """格式檢查（感知送出前、導航收到後都可以用）。合格回傳 None。"""
    if not isinstance(m, dict):
        return "not an object"
    need = {"v", "type", "seq", "t_capture", "valid", "reason", "frame", "points", "coverage", "head", "mock"}
    optional = {"seen", "point_src"}  # C 線 2026-12-20：可選欄位、不升版；沒給時導航只信 coverage、點全當 bump
    if not need <= set(m) <= need | optional:
        return f"keys must be {sorted(need)} plus optional {sorted(optional)}"
    if m["v"] != MESSAGE_VERSION or m["type"] != MESSAGE_TYPE or m["frame"] != "base":
        return "wrong v, type or frame"
    if not isinstance(m["seq"], int) or isinstance(m["seq"], bool) or m["seq"] < 0:
        return "seq must be a non-negative int"
    if not isinstance(m["t_capture"], (int, float)) or not math.isfinite(m["t_capture"]):
        return "t_capture must be a number"
    if not isinstance(m["valid"], bool) or not isinstance(m["mock"], bool):
        return "valid and mock must be bool"
    if m["reason"] not in REASONS or (m["reason"] == "ok") != m["valid"]:
        return "reason must be ok exactly when valid"
    pts = m["points"]
    if not isinstance(pts, list) or len(pts) > 64:
        return "points must be a list of at most 64"
    for pt in pts:
        if not (isinstance(pt, list) and len(pt) == 2 and all(isinstance(v, (int, float)) for v in pt)):
            return "each point must be [x, y]"
    if [pt[0] for pt in pts] != sorted(pt[0] for pt in pts):
        return "points must be sorted by x"
    if not m["valid"] and (pts or m["coverage"] is not None):
        return "invalid results carry no points or coverage"
    cov = m["coverage"]
    if cov is not None:
        if not (isinstance(cov, dict) and set(cov) == {"x_min", "x_max", "half_w"}):
            return "coverage must have x_min, x_max, half_w"
        if not cov["x_min"] <= cov["x_max"]:
            return "coverage x_min > x_max"
    if "point_src" in m:
        src = m["point_src"]
        if not isinstance(src, list) or len(src) != len(pts) or any(s not in ("bump", "hole") for s in src):
            return "point_src must match points, each bump or hole"
    if "seen" in m:
        seen = m["seen"]
        if not m["valid"]:
            if seen is not None:
                return "invalid results carry seen null"
        elif seen is not None:
            if not isinstance(seen, list) or len(seen) > 64:
                return "seen must be a list"
            for row in seen:
                if not (isinstance(row, list) and len(row) == 3 and all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in row)):
                    return "each seen row must be [x, y_right, y_left]"
                if not row[1] <= 0 <= row[2]:
                    return "seen needs y_right <= 0 <= y_left"
            xs = [row[0] for row in seen]
            if any(b <= a for a, b in zip(xs, xs[1:])):
                return "seen must be sorted by x"
    return None
