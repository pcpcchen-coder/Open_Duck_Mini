"""這台車的 IMU 校正值：陀螺儀 z 軸的比例係數（ADR-0027 §2.1）。

和履帶方向校正檔（`calibration.py`）**分開放**，理由見 ADR-0027：
係數屬於 IMU（晶片與安裝），不屬於履帶；`tracks_calibration.json` 的欄位檢查是嚴格的，
已經部署的控制台、duckd 讀到多一個欄位會當成「方向未校正」而不開車。

- 檔案：`~/duck/imu_calibration.json`，放在 `tracks_calibration.json` 旁邊。內容：

      {"gyro_z_scale": 0.972,
       "source": "2026-12-19 閉迴路正方形一圈、使用者對照地板接縫（A 線）"}

  - `gyro_z_scale`：**實際轉角＝陀螺儀積分 × 係數**。只接受 0.8～1.2（差更多就是讀法或軸向錯了，不是比例誤差）。
  - `source`：怎麼量的（日期、做法）。必填。
  - 兩個欄位都必填，不認得的欄位拒絕。
- 檔案不存在：**未校正**，係數用 1.0，並明講。
- 檔案壞掉、值不合規則：**不猜**，用到航向的指令拒絕開始。

係數只在「IMU 來源」那一層套一次（`heading.GyroIntegrator`、`BackgroundGyro` 的 `scale`）；
之後給控制器、里程、導航的轉速和轉角都是套過係數、扣過零點偏差的值，不要在別的地方再乘一次。

寫檔用 `python -m duck_tracks gyro-scale … --write`（先印出要寫的內容、問 yes）。只用標準函式庫。
"""
from __future__ import annotations

import json
import math
import os
from dataclasses import dataclass
from pathlib import Path

DEFAULT_PATH = Path.home() / "duck" / "imu_calibration.json"
FIELDS = ("gyro_z_scale", "source")
SCALE_MIN, SCALE_MAX = 0.8, 1.2


class ImuCalibrationError(ValueError):
    pass


@dataclass(frozen=True)
class ImuCalibration:
    gyro_z_scale: float
    source: str

    def __post_init__(self):
        v = self.gyro_z_scale
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
            raise ImuCalibrationError(f"gyro_z_scale 要是數字（現在是 {v!r}）")
        if not SCALE_MIN <= v <= SCALE_MAX:
            raise ImuCalibrationError(
                f"gyro_z_scale {v} 不在 {SCALE_MIN}～{SCALE_MAX}：差這麼多比較像讀法、單位或軸向錯了，不是比例誤差")
        if not isinstance(self.source, str) or not self.source.strip():
            raise ImuCalibrationError("source 要寫這個係數怎麼來的（日期、怎麼量），不能空白")

    def to_json(self) -> dict:
        return {"gyro_z_scale": self.gyro_z_scale, "source": self.source}


def parse_imu_calibration(data, where: str = "IMU 校正檔") -> ImuCalibration:
    if not isinstance(data, dict):
        raise ImuCalibrationError(f"{where} 要是 JSON 物件，欄位 {', '.join(FIELDS)}")
    missing = [k for k in FIELDS if k not in data]
    extra = sorted(k for k in data if k not in FIELDS)
    if missing:
        raise ImuCalibrationError(f"{where} 少了欄位 {', '.join(missing)}")
    if extra:
        raise ImuCalibrationError(f"{where} 有不認得的欄位 {', '.join(extra)}（只接受 {', '.join(FIELDS)}）")
    try:
        return ImuCalibration(data["gyro_z_scale"], data["source"])
    except ImuCalibrationError as exc:
        raise ImuCalibrationError(f"{where}：{exc}") from exc


@dataclass(frozen=True)
class ImuCalibrationStatus:
    path: str
    calibration: ImuCalibration | None = None
    error: str | None = None

    @property
    def scale(self) -> float:
        return self.calibration.gyro_z_scale if self.calibration else 1.0

    def describe(self) -> str:
        if self.calibration:
            return f"陀螺儀比例係數 {self.calibration.gyro_z_scale:g}；來源：{self.calibration.source}（{self.path}）"
        if self.error:
            return f"IMU 校正檔讀不懂：{self.error}"
        return f"陀螺儀比例係數 1.0（**未校正**：沒有 {self.path}；用 python -m duck_tracks gyro-scale 量）"


def load_imu_calibration(path: Path | str | None = None) -> ImuCalibrationStatus:
    """不存在＝未校正（1.0）；讀不懂、值不合規則＝error（呼叫端要拒絕，不猜）。不丟例外。"""
    p = Path(path) if path is not None else DEFAULT_PATH
    if not p.exists():
        return ImuCalibrationStatus(str(p))
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return ImuCalibrationStatus(str(p), error=f"{p}：{exc}")
    try:
        return ImuCalibrationStatus(str(p), parse_imu_calibration(data, f"IMU 校正檔 {p}"))
    except ImuCalibrationError as exc:
        return ImuCalibrationStatus(str(p), error=str(exc))


def write_imu_calibration(cal: ImuCalibration, path: Path | str | None = None) -> Path:
    p = Path(path) if path is not None else DEFAULT_PATH
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(json.dumps(cal.to_json(), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, p)
    return p


def scale_from_observation(current_scale: float, measured: float, short: float) -> float:
    """由一次閉迴路轉圈算新係數。

    - `measured`：這次航向來源報的轉角（rad，已經乘過 `current_scale`）。
    - `short`：人對照地面基準看，車頭**還要往同一個方向再轉**多少才回到基準（rad）；轉過頭填負的。
    - 實際轉角＝measured − short（往轉的方向算）；新係數＝current × 實際 ÷ measured。

    例：2026-12-19 正方形一圈，陀螺儀報 359.7°（係數 1.0），使用者說還要往左補約 10°：
    1.0 × 349.7 ÷ 359.7 ≈ 0.972（A 線回報、整合線轉述）。
    """
    if abs(measured) < math.radians(90):
        raise ValueError("轉不到 90°，算不準係數；至少轉一圈")
    direction = 1.0 if measured > 0 else -1.0
    actual = measured - direction * short
    if actual * measured <= 0:
        raise ValueError("還要補的角度比轉過的還多，不合理")
    return current_scale * actual / measured
