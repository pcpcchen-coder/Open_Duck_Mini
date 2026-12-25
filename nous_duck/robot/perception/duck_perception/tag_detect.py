"""牆上標籤（tag36h11）→ 機身座標的位置與方向（ADR-0037；停車抬頭修正位置用）。

用 OpenCV 內建的 `cv2.aruco`（`DICT_APRILTAG_36h11`），沒有新增套件。步驟：

1. 左眼影像照雙目校正檔重映射（內參用校正後的）。
2. 找標籤的四個角。**只留呼叫端要的編號**，其他編號不回報。
3. 已知黑框邊長 → `cv2.solvePnPGeneric(IPPE_SQUARE)`，得到兩個可能的姿勢。
4. 用讀回的頭角度換到機身座標（`camera_at_head`）。標籤貼在牆上，所以標籤面應該是直立的：兩個解一起看投影誤差與直不直立。
   還是分不出來時取比較好的那個，並把 `sigma_yaw` 放大到涵蓋兩個解。

`yaw` 是標籤面朝的方向（法線），貼倒或轉 90° 不影響。

**頭抬起時鏡頭會移動**：看路到抬頭，鏡頭位置（名目）會往上約 11 cm、往後約 4 cm。`front_calib.pose_at_head` 不修這個（低頭附近才用，差幾公釐），
這裡用 `robot.xml` 的關節位置修正。鏡頭離頭部轉軸的距離（`LEVER_*`）裡，鏡頭在頭殼的位置是 2026-11-16 模擬用的**假設值**，沒有量過。

`sigma_*` 是單張影像的估計：角點雜訊 `px_sigma` 與頭角度誤差 `head_sigma_deg` 都是假設值。沒有包含貼的位置、焦距與鏡頭歪斜。

驗證層級：**單元測試（合成畫面 mock）**。沒有拍過真的標籤，辨識距離與誤差要實機量（ADR-0037 §5）。
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import cv2
import numpy as np

from .front_calib import FrontStereoCalib, cam_to_base_rotation, rectify_maps

FAMILY = "tag36h11"
MAX_ID = 586  # tag36h11 有 587 個編號
#: 脖子轉軸到抬頭轉軸（robot.xml `head_pitch_to_yaw` 的 pos，m）
NECK_LINK_M = 0.066
#: 抬頭轉軸到鏡頭：頭平視時往前、往上（robot.xml 各段相加，加上鏡頭在頭殼的假設位置 (0.095, 0, −0.03)）
LEVER_X_M = 0.100
LEVER_Z_M = 0.050
#: 銳化（合成畫面挑的）：原圖加上 `GAIN` 倍的（原圖減去模糊圖）
SHARPEN_GAIN, SHARPEN_SIGMA_PX = 3.0, 2.0


@dataclass(frozen=True)
class HeadAngles:
    """讀回的頭角度（度）。俯仰往上為正，左右往左為正。"""

    neck_pitch: float
    head_pitch: float
    head_yaw: float

    @property
    def pitch(self) -> float:
        return self.neck_pitch + self.head_pitch


@dataclass(frozen=True)
class TagParams:
    px_sigma: float = 0.5
    px_sigma_fallback: float = 1.0
    head_sigma_deg: float = 2.0
    #: 直立的容許（度）：牆不完全垂直、頭角度不準
    upright_sigma_deg: float = 5.0
    #: 法線偏離水平超過這個就不當成牆上的標籤
    max_tilt_deg: float = 25.0
    max_view_deg: float = 65.0
    max_reproj_px: float = 2.0
    #: 兩個解的分數差不到這個，當成分不出來
    ambiguous_cost: float = 9.0
    dark_mean: float = 20.0


@dataclass(frozen=True)
class TagPose:
    id: int
    x: float
    y: float
    z: float  # 離地高度；不送出去，給測試與量測看
    yaw: float
    sigma_xy: float
    sigma_yaw: float
    range_m: float  # 鏡頭到標籤中心
    ambiguous: bool


def _wrap(a: float) -> float:
    return (a + math.pi) % (2 * math.pi) - math.pi


def _pitch_up(deg: float) -> np.ndarray:
    c, s = math.cos(math.radians(deg)), math.sin(math.radians(deg))
    return np.array([[c, 0, -s], [0, 1, 0], [s, 0, c]])


def _yaw_left(deg: float) -> np.ndarray:
    c, s = math.cos(math.radians(deg)), math.sin(math.radians(deg))
    return np.array([[c, -s, 0], [s, c, 0], [0, 0, 1]])


def camera_at_head(calib: FrontStereoCalib, head: HeadAngles) -> tuple[np.ndarray, np.ndarray]:
    """讀回的頭角度下，左眼的朝向（鏡頭座標 → 機身座標的 3×3）與位置（m）。

    以校正時（看路姿勢：脖子 0°、頭 `head_pitch_ref_deg`、左右 0°）的鏡頭姿勢為準，加上頭轉過的部分。
    """
    p = calib.camera_pose
    ref = _pitch_up(p.head_pitch_ref_deg)
    now = _pitch_up(head.pitch) @ _yaw_left(head.head_yaw)
    lever = np.array([LEVER_X_M, p.y_m, LEVER_Z_M])
    neck = np.array([0.0, 0.0, NECK_LINK_M])
    pos = np.array([p.x_m, p.y_m, p.z_m]) + (_pitch_up(head.neck_pitch) @ neck - neck) + (now - ref) @ lever
    return now @ ref.T @ cam_to_base_rotation(p.pitch_down_deg, p.roll_deg, p.yaw_deg), pos


class TagDetector:
    """`detect(左眼影像, 頭角度, {編號: 邊長 m})`。`maps` 可以共用前方障礙偵測已經算好的重映射表。

    `calib=None`：還沒校正，只能用 `prepare` 與 `corners`（認編號、量模糊），不能用 `detect`（算不出距離）。
    """

    def __init__(self, calib: FrontStereoCalib | None, params: TagParams | None = None, maps=None) -> None:
        self.calib, self.p = calib, params or TagParams()
        self.maps, self.K = maps, None
        if calib is not None:
            self.maps = maps if maps is not None else rectify_maps(calib)
            ri = calib.rectified
            self.K = np.array([[ri.fx, 0, ri.cx], [0, ri.fy, ri.cy], [0, 0, 1.0]])
        # 兩種找角的方法（合成畫面量的）：APRILTAG 準（2 m 的距離偏差約 1 cm，另一種約 3 cm）、慢約 10 倍，標籤小於約 35 像素時會漏；
        # SUBPIX 補它漏掉的，角點雜訊當成比較大。
        self._finders = [(self._finder(cv2.aruco.CORNER_REFINE_APRILTAG), self.p.px_sigma), (self._finder(cv2.aruco.CORNER_REFINE_SUBPIX), self.p.px_sigma_fallback)]
        #: `sharpen` 用：每格多取幾個點，糊掉的格子比較分得出黑白
        self._sharp_finder = self._finder(cv2.aruco.CORNER_REFINE_SUBPIX, cell_px=8)

    @staticmethod
    def _finder(method: int, cell_px: int = 4):
        dp = cv2.aruco.DetectorParameters()
        dp.cornerRefinementMethod = method
        dp.perspectiveRemovePixelPerCell = cell_px
        dp.errorCorrectionRate = 0.4  # 最多修 2 個位元（預設 3）：寧可少看到，不要認錯編號
        return cv2.aruco.ArucoDetector(cv2.aruco.getPredefinedDictionary(cv2.aruco.DICT_APRILTAG_36h11), dp)

    def prepare(self, left: np.ndarray) -> np.ndarray:
        g = left if left.ndim == 2 else cv2.cvtColor(left, cv2.COLOR_BGR2GRAY)
        return g if self.maps is None else cv2.remap(g, *self.maps[0], cv2.INTER_LINEAR)

    def too_dark(self, gray: np.ndarray) -> bool:
        return float(gray[::4, ::4].mean()) < self.p.dark_mean

    def _passes(self, gray: np.ndarray, sharpen: bool):
        yield from ((f, gray, s) for f, s in self._finders)
        if sharpen:
            soft = cv2.GaussianBlur(gray, (0, 0), SHARPEN_SIGMA_PX)
            yield self._sharp_finder, cv2.addWeighted(gray, 1 + SHARPEN_GAIN, soft, -SHARPEN_GAIN, 0), self.p.px_sigma_fallback

    def detect(self, gray: np.ndarray, head: HeadAngles, sizes: dict[int, float], sharpen: bool = False) -> list[TagPose]:
        """`sharpen`：前面的方法漏掉時，再用銳化過的畫面找一次（小標籤加失焦；用在充電座）。都找到就不花這個時間。"""
        found: dict[int, TagPose] = {}
        twice: set[int] = set()  # 同一個編號出現兩次：不知道哪張是真的，都不用
        for finder, image, px_sigma in self._passes(gray, sharpen):
            corners, ids, _ = finder.detectMarkers(image)
            ids = [] if ids is None else [int(i) for i in np.asarray(ids).ravel()]
            twice |= {i for i in ids if ids.count(i) > 1}
            for quad, tid in zip(corners, ids):
                if tid in sizes and tid not in found and tid not in twice:
                    pose = self._pose(np.asarray(quad, dtype=np.float64).reshape(4, 2), tid, sizes[tid], head, px_sigma)
                    if pose is not None:
                        found[tid] = pose
            if len(found) == len(sizes):
                break
        return [found[i] for i in sorted(found) if i not in twice]

    def corners(self, gray: np.ndarray, wanted, sharpen: bool = True) -> dict[int, np.ndarray]:
        """認得到的標籤四個角（像素，左上起順時針）。給量模糊程度用；不用校正。"""
        out: dict[int, np.ndarray] = {}
        for finder, image, _ in self._passes(gray, sharpen):
            quads, ids, _ = finder.detectMarkers(image)
            for quad, i in zip(quads, [] if ids is None else np.asarray(ids).ravel()):
                if int(i) in wanted:
                    out.setdefault(int(i), np.asarray(quad, dtype=np.float64).reshape(4, 2))
        return out

    def _pose(self, quad: np.ndarray, tid: int, size: float, head: HeadAngles, px_sigma: float) -> TagPose | None:
        p, h = self.p, size / 2
        obj = np.array([[-h, h, 0], [h, h, 0], [h, -h, 0], [-h, -h, 0]])
        n, rvecs, tvecs, _ = cv2.solvePnPGeneric(obj, quad, self.K, None, flags=cv2.SOLVEPNP_IPPE_SQUARE)
        R_bc, origin = camera_at_head(self.calib, head)
        cands = []
        for rvec, tvec in zip(rvecs[:n], tvecs[:n]):
            t = tvec.ravel()
            if not np.all(np.isfinite(t)) or not np.all(np.isfinite(rvec)) or t[2] <= 0.05:
                continue
            normal = cv2.Rodrigues(rvec)[0][:, 2]
            view = math.degrees(math.acos(float(np.clip(-normal @ t / np.linalg.norm(t), -1, 1))))
            nb = R_bc @ normal
            tilt = math.degrees(math.asin(float(np.clip(nb[2], -1, 1))))
            uv, jac = cv2.projectPoints(obj, rvec, tvec, self.K, None)
            err = uv.reshape(4, 2) - quad
            if view > p.max_view_deg or abs(tilt) > p.max_tilt_deg or math.sqrt(float((err**2).sum(1).mean())) > p.max_reproj_px:
                continue
            cost = float((err**2).sum()) / px_sigma**2 + (tilt / p.upright_sigma_deg) ** 2
            cands.append((cost, math.atan2(nb[1], nb[0]), rvec, t, jac[:, :6]))
        if not cands:
            return None
        cands.sort(key=lambda c: c[0])
        cost, yaw, rvec, t, jac = cands[0]
        pos = origin + R_bc @ t
        s_xy, s_yaw = self._sigma(jac, rvec, R_bc, pos - origin, px_sigma)
        ambiguous = len(cands) > 1 and cands[1][0] - cost < p.ambiguous_cost
        if ambiguous:
            s_yaw = max(s_yaw, abs(_wrap(cands[1][1] - yaw)))
        return TagPose(tid, float(pos[0]), float(pos[1]), float(pos[2]), yaw, s_xy, s_yaw, float(np.linalg.norm(t)), ambiguous)

    def _sigma(self, jac: np.ndarray, rvec: np.ndarray, R_bc: np.ndarray, rel: np.ndarray, px_sigma: float) -> tuple[float, float]:
        """角點雜訊照投影的導數傳到位置與方向，再加上頭角度誤差。位置取前後與左右裡比較大的。"""
        cov = px_sigma**2 * np.linalg.pinv(jac.T @ jac)
        c_xy = (R_bc @ cov[3:, 3:] @ R_bc.T)[:2, :2]
        head = math.radians(self.p.head_sigma_deg)
        c_xy = c_xy + head**2 * (np.diag([rel[2] ** 2, 0.0]) + np.array([[rel[1] ** 2, -rel[0] * rel[1]], [-rel[0] * rel[1], rel[0] ** 2]]))

        def yaw(r: np.ndarray) -> float:
            n = R_bc @ cv2.Rodrigues(r)[0][:, 2]
            return math.atan2(n[1], n[0])

        r0 = rvec.astype(np.float64).reshape(3, 1)
        y0, g = yaw(r0), np.zeros(3)
        for i in range(3):
            d = np.zeros((3, 1))
            d[i] = 1e-4
            g[i] = _wrap(yaw(r0 + d) - y0) / 1e-4
        return float(math.sqrt(np.linalg.eigvalsh(c_xy)[-1])), float(math.sqrt(g @ cov[:3, :3] @ g + head**2))
