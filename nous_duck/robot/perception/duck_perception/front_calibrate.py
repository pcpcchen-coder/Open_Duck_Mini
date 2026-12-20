"""前方障礙偵測的雙目校正（ADR-0029 §7）：棋盤格角點 → 雙目參數、地面平面 → 鏡頭姿勢，只存參數。

紅線（ADR-0029 §7.2）：

- 每一幀在記憶體裡找角點（`find_corners`），**只留角點座標**；影像用完就丟，不寫檔、不進 trace、不外傳。
- 校正只吃角點座標。這個模組唯一會寫的檔案是 `front_calib.save_calib` 寫的參數 JSON。
- 校正失敗時沒有影像可以回頭看，改用數字回報：每個姿勢的重投影誤差、角點覆蓋的格子、被剔除的姿勢。

流程：

1. 雙目姿勢：人拿棋盤格在鴨子前面擺 20～30 個姿勢；每次 `add_stereo_view` 只收兩眼都找到角點的。
2. `calibrate_stereo`：先各自 `calibrateCamera`，再 `stereoCalibrate`；剔除誤差特別大的姿勢重算一次。
3. 地面：棋盤格平放在地上擺 3 個位置；`add_ground_view` 用左眼角點與 `solvePnP` 求棋盤在鏡頭座標的位置，
   `ground_pose` 擬合地面平面，換到**校正後**的左眼座標，算出鏡頭離地高度、俯角、側傾。
4. `build_calib` 組成 `FrontStereoCalib`，由呼叫端 `save_calib`。

限制（照實寫）：

- 鏡頭的前後位置（機身 x）與左右位置（y）從地面平面算不出來。量了「棋盤第一個內角點離機身原點多遠」
  就能算 x（`known_first_corner_x_m`）；沒量就用名目值，`source` 會註明。偏航（yaw）假設 0。
- 輸入要是鴨子的左眼、右眼（`UvcStereoSource` 預設 `mirror=True` 會把整張鏡像的原始畫面翻回來）。只有左右放反時
  `T` 的 x 分量會變正，`calibrate_stereo` 會直接報錯，不猜。**但整張鏡像沒還原**（兩眼對調、各自左右相反）等於
  鏡中的世界，校正照樣成功、數字也好看，從這裡分不出來；互動校正程式（`front_calib_run`）用遮左鏡頭檢查擋掉。
- 合成棋盤格（`synthetic_board.py`，mock）上驗證過；**真的鏡頭沒有校正過**。
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np

from .front_calib import CameraPose, FrontStereoCalib, RawStereo, rectified_from_raw

PATTERN = (9, 6)  # 內角點（寬, 高）
SQUARE_M = 0.025
COVER_GRID = (4, 3)  # 回報角點覆蓋用的格子（寬, 高）


def board_points(pattern: tuple[int, int] = PATTERN, square_m: float = SQUARE_M) -> np.ndarray:
    """棋盤座標的內角點（N×3，z=0），順序和 `findChessboardCorners` 一樣：先沿寬、再沿高。"""
    w, h = pattern
    g = np.zeros((h * w, 3), np.float32)
    g[:, :2] = np.mgrid[0:w, 0:h].T.reshape(-1, 2) * square_m
    return g


def find_corners(gray: np.ndarray, pattern: tuple[int, int] = PATTERN) -> np.ndarray | None:
    """在記憶體裡找內角點並做次像素修正；找不到回傳 None。只回傳座標（N×2 float32），不留影像。"""
    import cv2

    if gray.ndim == 3:
        gray = cv2.cvtColor(gray, cv2.COLOR_BGR2GRAY)
    ok, corners = cv2.findChessboardCorners(gray, pattern, cv2.CALIB_CB_ADAPTIVE_THRESH | cv2.CALIB_CB_NORMALIZE_IMAGE)
    if not ok:
        return None
    crit = (cv2.TERM_CRITERIA_EPS + cv2.TERM_CRITERIA_MAX_ITER, 50, 0.001)
    corners = cv2.cornerSubPix(gray, corners, (5, 5), (-1, -1), crit)
    return corners.reshape(-1, 2).astype(np.float32)


def cover_cells(corners: np.ndarray, eye_size: tuple[int, int], grid: tuple[int, int] = COVER_GRID) -> set[tuple[int, int]]:
    """角點落在哪些格子（給「畫面四個角、中間、上下緣都要蓋到」的提示用）。"""
    w, h = eye_size
    gx, gy = grid
    cells = set()
    for u, v in corners:
        cells.add((min(int(u / w * gx), gx - 1), min(int(v / h * gy), gy - 1)))
    return cells


@dataclass
class StereoResult:
    raw: RawStereo
    rms_px: float
    per_view_px: list[float]
    rejected: list[int]
    used: int


@dataclass
class CalibSession:
    """一次校正。只存角點座標與數字，不存影像。"""

    eye_size: tuple[int, int]
    pattern: tuple[int, int] = PATTERN
    square_m: float = SQUARE_M
    left: list[np.ndarray] = field(default_factory=list)
    right: list[np.ndarray] = field(default_factory=list)
    ground: list[np.ndarray] = field(default_factory=list)
    missed: int = 0

    # ---- 收姿勢 ----

    def add_stereo_view(self, left_gray: np.ndarray, right_gray: np.ndarray) -> bool:
        """兩眼都找到角點才收。影像在這裡用完就不再被參照。"""
        cl = find_corners(left_gray, self.pattern)
        cr = find_corners(right_gray, self.pattern) if cl is not None else None
        if cl is None or cr is None:
            self.missed += 1
            return False
        self.left.append(cl)
        self.right.append(cr)
        return True

    def add_ground_view(self, left_gray: np.ndarray) -> bool:
        c = find_corners(left_gray, self.pattern)
        if c is None:
            self.missed += 1
            return False
        self.ground.append(c)
        return True

    def coverage(self) -> dict:
        """角點覆蓋：每格被幾個姿勢蓋到（左眼）。"""
        gx, gy = COVER_GRID
        counts = [[0] * gx for _ in range(gy)]
        for c in self.left:
            for x, y in cover_cells(c, self.eye_size):
                counts[y][x] += 1
        return {"grid": counts, "views": len(self.left), "missed": self.missed}

    def next_hint(self) -> str:
        """下一個姿勢往哪裡擺（中文提示，給控制台顯示或語音）。"""
        if len(self.left) >= 20 and all(all(n > 0 for n in row) for row in self.coverage()["grid"]):
            return "夠了"
        grid = self.coverage()["grid"]
        gx, gy = COVER_GRID
        empty = [(x, y) for y in range(gy) for x in range(gx) if grid[y][x] == 0]
        if not empty:
            return "換個角度，斜一點" if len(self.left) % 2 else "換個距離，近一點或遠一點"
        x, y = empty[0]
        horiz = "左" if x < gx / 2 else "右"
        vert = "上" if y == 0 else ("下" if y == gy - 1 else "中間")
        return f"往畫面{horiz}{vert}擺"

    # ---- 計算 ----

    def calibrate_stereo(self, min_views: int = 10, reject_factor: float = 2.5, fix_k3: bool = True) -> StereoResult:
        import cv2

        if len(self.left) < min_views:
            raise ValueError(f"need at least {min_views} stereo views, have {len(self.left)}")
        obj = board_points(self.pattern, self.square_m)
        flags = cv2.CALIB_FIX_K3 if fix_k3 else 0

        def run(idx):
            objs = [obj] * len(idx)
            L = [self.left[i].reshape(-1, 1, 2) for i in idx]
            R = [self.right[i].reshape(-1, 1, 2) for i in idx]
            _, K1, D1, _, _ = cv2.calibrateCamera(objs, L, self.eye_size, None, None, flags=flags)
            _, K2, D2, _, _ = cv2.calibrateCamera(objs, R, self.eye_size, None, None, flags=flags)
            crit = (cv2.TERM_CRITERIA_EPS + cv2.TERM_CRITERIA_MAX_ITER, 100, 1e-6)
            out = cv2.stereoCalibrateExtended(
                objs, L, R, K1, D1, K2, D2, self.eye_size, None, None,
                flags=cv2.CALIB_USE_INTRINSIC_GUESS | flags, criteria=crit,
            )
            rms, K1, D1, K2, D2, Rm, T, _E, _F, _rv, _tv, per = out
            return rms, K1, D1, K2, D2, Rm, T, per

        idx = list(range(len(self.left)))
        rms, K1, D1, K2, D2, Rm, T, per = run(idx)
        per_view = [float(max(p)) for p in np.asarray(per).reshape(len(idx), -1)]
        med = float(np.median(per_view))
        bad = [i for i, e in zip(idx, per_view) if e > reject_factor * max(med, 0.05)]
        if bad and len(idx) - len(bad) >= min_views:
            keep = [i for i in idx if i not in bad]
            rms, K1, D1, K2, D2, Rm, T, per = run(keep)
            per_view = [float(max(p)) for p in np.asarray(per).reshape(len(keep), -1)]
            idx = keep
        else:
            bad = []
        T = np.asarray(T).ravel()
        if T[0] >= 0:
            raise ValueError("right eye is not to the right of the left eye (T.x >= 0): left/right swapped or mirrored input")
        raw = RawStereo(
            K1=[float(v) for v in K1.ravel()], D1=[float(v) for v in D1.ravel()],
            K2=[float(v) for v in K2.ravel()], D2=[float(v) for v in D2.ravel()],
            R=[float(v) for v in np.asarray(Rm).ravel()], T=[float(v) for v in T],
        )
        return StereoResult(raw=raw, rms_px=float(rms), per_view_px=per_view, rejected=bad, used=len(idx))

    def ground_pose(
        self,
        raw: RawStereo,
        head_pitch_ref_deg: float,
        nominal_x_m: float,
        nominal_y_m: float,
        known_first_corner_x_m: list[float] | None = None,
    ) -> tuple[CameraPose, dict]:
        """由地上的棋盤格求校正後左眼的離地高度、俯角、側傾（偏航假設 0）。

        `known_first_corner_x_m`：每個地面姿勢第一個內角點的機身 x（量了才給）；給了就用它算鏡頭的 x。
        回傳 (姿勢, 數字報告)。
        """
        import cv2

        if len(self.ground) < 1:
            raise ValueError("need at least one ground view")
        K1 = np.array(raw.K1).reshape(3, 3)
        D1 = np.array(raw.D1)
        R1, *_ = cv2.stereoRectify(
            K1, D1, np.array(raw.K2).reshape(3, 3), np.array(raw.D2), self.eye_size,
            np.array(raw.R).reshape(3, 3), np.array(raw.T).reshape(3, 1), flags=cv2.CALIB_ZERO_DISPARITY, alpha=0,
        )[:1]
        obj = board_points(self.pattern, self.square_m)
        pts, firsts, reproj = [], [], []
        for c in self.ground:
            ok, rvec, tvec = cv2.solvePnP(obj, c.reshape(-1, 1, 2), K1, D1, flags=cv2.SOLVEPNP_ITERATIVE)
            if not ok:
                continue
            Rb, _ = cv2.Rodrigues(rvec)
            P = (Rb @ obj.T + tvec).T  # 原始左眼座標
            proj, _ = cv2.projectPoints(obj, rvec, tvec, K1, D1)
            reproj.append(float(np.sqrt(np.mean(np.sum((proj.reshape(-1, 2) - c) ** 2, axis=1)))))
            P = P @ R1.T  # 轉到校正後左眼座標
            pts.append(P)
            firsts.append(P[0])
        if not pts:
            raise ValueError("solvePnP failed for all ground views")
        allp = np.concatenate(pts)
        centroid = allp.mean(axis=0)
        _, sv, vt = np.linalg.svd(allp - centroid)
        n = vt[2]
        if np.dot(n, -centroid) < 0:  # 讓法向量指向鏡頭那一側（＝往上）
            n = -n
        height = float(np.dot(n, -centroid))
        flatness = float(np.sqrt(np.mean(((allp - centroid) @ n) ** 2)))
        up = n / np.linalg.norm(n)
        pitch = math.degrees(math.asin(max(-1.0, min(1.0, -up[2]))))
        roll = math.degrees(math.atan2(up[0], -up[1]))
        x_m, x_src = nominal_x_m, "nominal"
        if known_first_corner_x_m:
            from .front_calib import cam_to_base_rotation

            Rcb = cam_to_base_rotation(pitch, roll, 0.0)
            xs = [kx - float((Rcb @ f)[0]) for kx, f in zip(known_first_corner_x_m, firsts)]
            x_m, x_src = float(np.mean(xs)), "measured"
        pose = CameraPose(x_m=x_m, y_m=nominal_y_m, z_m=height, pitch_down_deg=pitch, roll_deg=roll, yaw_deg=0.0, head_pitch_ref_deg=head_pitch_ref_deg)
        report = {
            "ground_views": len(pts),
            "plane_rms_m": round(flatness, 4),
            "pnp_reprojection_px": [round(e, 3) for e in reproj],
            "x_source": x_src,
            "y_source": "nominal",
            "yaw_source": "assumed 0",
        }
        return pose, report


def build_calib(session: CalibSession, stereo: StereoResult, pose: CameraPose, self_mask: list[list[int]] | None = None, mock: bool = False, source: str = "") -> FrontStereoCalib:
    return FrontStereoCalib(
        eye_size=session.eye_size,
        rectified=rectified_from_raw(session.eye_size, stereo.raw),
        camera_pose=pose,
        raw=stereo.raw,
        self_mask=self_mask or [],
        reprojection_error_px=round(stereo.rms_px, 4),
        mock=mock,
        source=source,
    )


def self_mask_from_bumps(bump_masks: list[np.ndarray], min_fraction: float = 0.8, row_fraction: float = 0.2) -> list[list[int]]:
    """「車前淨空、看 10 秒」（ADR-0029 §7.1 第 4 步）：在 `min_fraction` 以上的幀裡都是凸起的像素，
    就是車身、履帶自己入鏡。回傳畫面底部一條矩形 [0, v0, W, H)（只處理從底部往上連續的那段；
    這種畫面裡自己入鏡只會在下緣）。

    `bump_masks` 是每幀「高出地面」的布林圖（偵測程式算的，不是影像）。
    """
    if not bump_masks:
        return []
    stack = np.mean(np.stack([m.astype(np.float32) for m in bump_masks]), axis=0) >= min_fraction
    h, w = stack.shape
    rows = stack.mean(axis=1) >= row_fraction
    v0 = h
    for v in range(h - 1, -1, -1):
        if not rows[v]:
            break
        v0 = v
    return [] if v0 == h else [[0, int(v0), int(w), int(h)]]
