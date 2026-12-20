"""前方障礙偵測的雙目校正參數（ADR-0029 §7）：格式、檢查、讀寫、校正重映射。

這個檔案只處理**參數**（數字），不碰影像檔：

- 參數是 JSON，放在 Pi 本機的設定目錄，不進 repo（ADR-0029 §7.2）。
- 校正工具（PR 2）在記憶體裡從棋盤格角點算出這些參數，只存這份 JSON。
- 合成 fixture 用 `mock=True` 的參數（`synthetic_floor.py`），不能拿來宣稱真的鏡頭準。

座標慣例（和 `camera.py` 一致）：

- 鏡頭座標（OpenCV）：X 右、Y 下、Z 前（光軸）。左眼是基準，右眼在左眼的 +X 方向 `baseline_m` 處。
- 機身座標（duck_nav 的 `base`）：x 前、y 左、z 上（地面 z = 0），原點是「鴨子軀幹位置」（ADR-0029 §8.2）。

**低頭角度的修正**：`camera_pose` 是在 `head_pitch_ref_deg`（校正時頭的讀回角度 `neck_pitch + head_pitch`，duckd 負值＝往下）量的。
執行時頭的讀回和它差 Δ 度，就把鏡頭俯角加上 −Δ（頭往下多 2°，鏡頭就多朝下 2°）。
簡化：只轉角度，忽略頭繞關節轉時鏡頭的平移（關節到鏡頭幾公分，2° 只差 1～2 mm）。這個近似**沒有實機驗證**。
"""

from __future__ import annotations

import json
import math
import os
from dataclasses import asdict, dataclass, field
from pathlib import Path

import numpy as np

CALIB_TYPE = "front_stereo_calib"
CALIB_VERSION = 1


@dataclass(frozen=True)
class RectifiedIntrinsics:
    """校正（立體校正）後左眼的針孔內參，與兩眼的基線。"""

    fx: float
    fy: float
    cx: float
    cy: float
    baseline_m: float


@dataclass(frozen=True)
class RawStereo:
    """校正前的兩眼內參、畸變與相對位置（`cv2.stereoCalibrate` 的輸出）。有它才需要重映射。"""

    K1: list[float]  # 3×3，列優先攤平
    D1: list[float]
    K2: list[float]
    D2: list[float]
    R: list[float]  # 3×3，右眼相對左眼的旋轉
    T: list[float]  # 3，右眼相對左眼的平移（m）


@dataclass(frozen=True)
class CameraPose:
    """左眼光學中心在機身座標的位置與朝向（在 `head_pitch_ref_deg` 時量的）。"""

    x_m: float
    y_m: float
    z_m: float  # 離地高度
    pitch_down_deg: float  # 光軸往下的角度（正值＝朝地）
    roll_deg: float = 0.0  # 繞光軸，往右傾為正
    yaw_deg: float = 0.0  # 往左為正
    #: 量這組姿勢時 duckd 讀回的 `neck_pitch + head_pitch`（度，duckd 負值＝往下；`front_service` 用同樣的和）。
    head_pitch_ref_deg: float = 0.0


@dataclass(frozen=True)
class FrontStereoCalib:
    """一組雙目校正參數。`mock=True` 是合成的，不是量測。"""

    eye_size: tuple[int, int]  # 每眼（寬, 高）
    rectified: RectifiedIntrinsics
    camera_pose: CameraPose
    raw: RawStereo | None = None
    #: 左眼校正後影像裡，車身、履帶自己入鏡的矩形 [u0, v0, u1, v1)（ADR-0029 §7.1 第 4 步）。
    self_mask: list[list[int]] = field(default_factory=list)
    reprojection_error_px: float | None = None
    mock: bool = False
    source: str = ""

    # ---- JSON ----

    def to_dict(self) -> dict:
        d = asdict(self)
        d["eye_size"] = list(self.eye_size)
        return {"v": CALIB_VERSION, "type": CALIB_TYPE, **d}

    @classmethod
    def from_dict(cls, d: dict) -> "FrontStereoCalib":
        err = validate_calib_dict(d)
        if err:
            raise ValueError(err)
        raw = d.get("raw")
        return cls(
            eye_size=(int(d["eye_size"][0]), int(d["eye_size"][1])),
            rectified=RectifiedIntrinsics(**{k: float(v) for k, v in d["rectified"].items()}),
            camera_pose=CameraPose(**{k: float(v) for k, v in d["camera_pose"].items()}),
            raw=None if raw is None else RawStereo(**{k: [float(x) for x in v] for k, v in raw.items()}),
            self_mask=[[int(x) for x in r] for r in d.get("self_mask", [])],
            reprojection_error_px=None if d.get("reprojection_error_px") is None else float(d["reprojection_error_px"]),
            mock=bool(d.get("mock", False)),
            source=str(d.get("source", "")),
        )


def _is_num(x) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)


def validate_calib_dict(d) -> str | None:
    """參數 JSON 不合格時回傳原因（給 `no_calibration` 用）；合格回傳 None。"""
    if not isinstance(d, dict):
        return "not an object"
    if d.get("type") != CALIB_TYPE:
        return f"type is not {CALIB_TYPE}"
    if d.get("v") != CALIB_VERSION:
        return f"unsupported version {d.get('v')!r}"
    es = d.get("eye_size")
    if not (isinstance(es, list) and len(es) == 2 and all(isinstance(x, int) and x > 0 for x in es)):
        return "eye_size must be [width, height]"
    r = d.get("rectified")
    if not isinstance(r, dict) or set(r) != {"fx", "fy", "cx", "cy", "baseline_m"} or not all(_is_num(v) for v in r.values()):
        return "rectified must have numeric fx, fy, cx, cy, baseline_m"
    if r["fx"] <= 0 or r["fy"] <= 0 or r["baseline_m"] <= 0:
        return "fx, fy, baseline_m must be positive"
    p = d.get("camera_pose")
    need = {"x_m", "y_m", "z_m", "pitch_down_deg", "roll_deg", "yaw_deg", "head_pitch_ref_deg"}
    if not isinstance(p, dict) or set(p) != need or not all(_is_num(v) for v in p.values()):
        return "camera_pose must have numeric " + ", ".join(sorted(need))
    if p["z_m"] <= 0:
        return "camera_pose.z_m (height) must be positive"
    raw = d.get("raw")
    if raw is not None:
        sizes = {"K1": 9, "K2": 9, "R": 9, "T": 3}
        if not isinstance(raw, dict) or set(raw) != {"K1", "D1", "K2", "D2", "R", "T"}:
            return "raw must have K1, D1, K2, D2, R, T"
        for k, v in raw.items():
            if not (isinstance(v, list) and all(_is_num(x) for x in v)):
                return f"raw.{k} must be a list of numbers"
            if k in sizes and len(v) != sizes[k]:
                return f"raw.{k} must have {sizes[k]} numbers"
            if k in ("D1", "D2") and len(v) not in (4, 5, 8, 12, 14):
                return f"raw.{k} has an unsupported length"
    for m in d.get("self_mask", []):
        if not (isinstance(m, list) and len(m) == 4 and all(isinstance(x, int) for x in m)):
            return "self_mask entries must be [u0, v0, u1, v1]"
    return None


def load_calib(path: str | os.PathLike) -> tuple[FrontStereoCalib | None, str | None]:
    """讀參數檔。失敗回傳 (None, 原因)，不丟例外：呼叫端把原因當成 `no_calibration`。"""
    try:
        d = json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None, "calibration file not found"
    except (OSError, ValueError) as exc:
        return None, f"cannot read calibration: {exc}"[:160]
    err = validate_calib_dict(d)
    if err:
        return None, err
    return FrontStereoCalib.from_dict(d), None


def save_calib(calib: FrontStereoCalib, path: str | os.PathLike) -> None:
    """只寫參數 JSON（先寫暫存檔再改名，寫到一半斷電不會留下壞檔）。"""
    p = Path(path)
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_text(json.dumps(calib.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, p)


# ---- 幾何 ----


def cam_to_base_rotation(pitch_down_deg: float, roll_deg: float = 0.0, yaw_deg: float = 0.0) -> np.ndarray:
    """鏡頭座標（X 右、Y 下、Z 前）的向量轉到機身座標（x 前、y 左、z 上）的 3×3 旋轉。

    先把鏡頭軸對到機身（水平、朝前），再依序套用繞光軸的 roll、往下的 pitch、往左的 yaw。
    """
    level = np.array([[0.0, 0.0, 1.0], [-1.0, 0.0, 0.0], [0.0, -1.0, 0.0]])  # 光軸→x、右→−y、下→−z
    r, p, y = math.radians(roll_deg), math.radians(pitch_down_deg), math.radians(yaw_deg)
    # roll：繞機身 x（往右傾為正 → 從後面看順時針，右手定則是繞 +x 的負角度）
    Rx = np.array([[1, 0, 0], [0, math.cos(-r), -math.sin(-r)], [0, math.sin(-r), math.cos(-r)]])
    # pitch 往下為正：繞機身 +y 轉正角度會讓 +x 往 −z（朝地）
    Ry = np.array([[math.cos(p), 0, math.sin(p)], [0, 1, 0], [-math.sin(p), 0, math.cos(p)]])
    Rz = np.array([[math.cos(y), -math.sin(y), 0], [math.sin(y), math.cos(y), 0], [0, 0, 1]])
    return Rz @ Ry @ Rx @ level


def pose_at_head(calib: FrontStereoCalib, head_pitch_deg: float | None) -> CameraPose:
    """執行時頭的讀回角度下的鏡頭姿勢（見模組說明的近似）。讀不到角度就照校正時的。"""
    p = calib.camera_pose
    if head_pitch_deg is None:
        return p
    delta = head_pitch_deg - p.head_pitch_ref_deg  # duckd 負值＝往下
    return CameraPose(p.x_m, p.y_m, p.z_m, p.pitch_down_deg - delta, p.roll_deg, p.yaw_deg, head_pitch_deg)


def rectify_maps(calib: FrontStereoCalib):
    """校正重映射表。`raw` 是 None（輸入已經是校正後的，例如合成畫面）時回傳 None，呼叫端不必重映射。

    有 `raw` 時用 `cv2.stereoRectify`（alpha=0），並把結果的左眼內參與基線寫回 `RectifiedIntrinsics`
    比對：差太多代表參數檔和這組 raw 不一致，丟 ValueError。
    """
    if calib.raw is None:
        return None
    import cv2

    w, h = calib.eye_size
    raw = calib.raw
    K1, K2 = np.array(raw.K1).reshape(3, 3), np.array(raw.K2).reshape(3, 3)
    D1, D2 = np.array(raw.D1), np.array(raw.D2)
    R, T = np.array(raw.R).reshape(3, 3), np.array(raw.T).reshape(3, 1)
    R1, R2, P1, P2, _Q, _r1, _r2 = cv2.stereoRectify(K1, D1, K2, D2, (w, h), R, T, flags=cv2.CALIB_ZERO_DISPARITY, alpha=0)
    fx, cx, cy = P1[0, 0], P1[0, 2], P1[1, 2]
    baseline = -P2[0, 3] / P2[0, 0]
    ri = calib.rectified
    if abs(fx - ri.fx) > 0.5 or abs(cx - ri.cx) > 0.5 or abs(cy - ri.cy) > 0.5 or abs(baseline - ri.baseline_m) > 1e-4:
        raise ValueError("rectified intrinsics do not match raw stereo parameters")
    m1 = cv2.initUndistortRectifyMap(K1, D1, R1, P1, (w, h), cv2.CV_16SC2)
    m2 = cv2.initUndistortRectifyMap(K2, D2, R2, P2, (w, h), cv2.CV_16SC2)
    return m1, m2


def rectified_from_raw(eye_size: tuple[int, int], raw: RawStereo) -> RectifiedIntrinsics:
    """由 raw 算出校正後左眼內參與基線（校正工具用來填 `rectified`）。"""
    import cv2

    w, h = eye_size
    K1, K2 = np.array(raw.K1).reshape(3, 3), np.array(raw.K2).reshape(3, 3)
    _R1, _R2, P1, P2, *_ = cv2.stereoRectify(
        K1, np.array(raw.D1), K2, np.array(raw.D2), (w, h), np.array(raw.R).reshape(3, 3), np.array(raw.T).reshape(3, 1),
        flags=cv2.CALIB_ZERO_DISPARITY, alpha=0,
    )
    return RectifiedIntrinsics(fx=float(P1[0, 0]), fy=float(P1[1, 1]), cx=float(P1[0, 2]), cy=float(P1[1, 2]), baseline_m=float(-P2[0, 3] / P2[0, 0]))
