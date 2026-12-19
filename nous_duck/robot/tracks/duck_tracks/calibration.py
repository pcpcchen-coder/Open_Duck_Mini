"""這台車的履帶校正值：左右各是哪顆舵機、各自的安裝正負號。

台架 CLI（`python -m duck_tracks`）、控制台（servo_console 的履帶分頁）、duckd `--tracks` 讀**同一份**檔案：

- 檔案：`~/duck/tracks_calibration.json`，放在 `body_profile.json` 旁邊。內容：

      {"left_id": 40, "right_id": 41, "left_sign": -1, "right_sign": 1,
       "source": "2026-12-19 實機 T3（單邊方向）＋T4（vx、yaw），使用者目視"}

  - `left_id`／`right_id`：鴨子**自己的**左邊、右邊各是哪顆舵機。萬一左右裝反，改這兩個 ID，不要改正負號。
  - `left_sign`／`right_sign`：+1 表示「給正速度時，這條履帶往前」，−1 表示往後。
  - `source`：這組值怎麼來的（日期、怎麼量）。必填，頁面和 CLI 都會顯示。
  - 五個欄位都必填，不認得的欄位也拒絕（打錯字不會被默默忽略）。
- 檔案不存在：**方向未校正**。控制台、duckd 的履帶不出力、不開車，並說明原因；台架 CLI 照樣能用
  （它就是拿來校正的工具），但會明顯警告「用的是預設 +1／−1，可能相反」。
- 檔案壞掉、值不合規則：當成未校正（理由寫出讀不懂的地方），**不猜**。

寫檔用 `python -m duck_tracks calibration --write …`（會先印出要寫的內容、問 yes），或照上面的格式手寫。

只用標準函式庫：Pi 上的台架環境只有 pyserial。
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path

DEFAULT_PATH = Path.home() / "duck" / "tracks_calibration.json"
#: 沒有校正檔時，ID 用這組（只拿來讀；方向未校正時不出力）
DEFAULT_LEFT_ID, DEFAULT_RIGHT_ID = 40, 41
#: 沒有校正檔時 DriveConfig 的預設正負號（鏡像安裝的猜測；2026-12-19 實機 T3 證實這台車兩邊都相反）
DEFAULT_LEFT_SIGN, DEFAULT_RIGHT_SIGN = +1, -1
#: 鴨子關節用的 ID（10–33）：不能當履帶
DUCK_IDS = range(10, 34)
FIELDS = ("left_id", "right_id", "left_sign", "right_sign", "source")


class CalibrationError(ValueError):
    """校正檔讀不懂或值不合規則。"""


@dataclass(frozen=True)
class TrackCalibration:
    left_id: int
    right_id: int
    left_sign: int
    right_sign: int
    source: str

    def __post_init__(self):
        for name in ("left_id", "right_id", "left_sign", "right_sign"):
            v = getattr(self, name)
            if isinstance(v, bool) or not isinstance(v, int):
                raise CalibrationError(f"{name} 要是整數（現在是 {v!r}）")
        for name in ("left_sign", "right_sign"):
            if getattr(self, name) not in (1, -1):
                raise CalibrationError(f"{name} 只能是 1 或 -1（現在是 {getattr(self, name)}）")
        for name in ("left_id", "right_id"):
            v = getattr(self, name)
            if not 0 <= v <= 253:
                raise CalibrationError(f"{name} 要在 0–253（現在是 {v}）")
            if v in DUCK_IDS:
                raise CalibrationError(f"{name} {v} 是鴨子關節用的 10–33，不能當履帶")
        if self.left_id == self.right_id:
            raise CalibrationError(f"left_id 和 right_id 不能相同（都是 {self.left_id}）")
        if not isinstance(self.source, str) or not self.source.strip():
            raise CalibrationError("source 要寫這組值怎麼來的（日期、怎麼量），不能空白")

    def to_json(self) -> dict:
        return {k: getattr(self, k) for k in FIELDS}


def parse_calibration(data, where: str = "校正檔") -> TrackCalibration:
    if not isinstance(data, dict):
        raise CalibrationError(f"{where} 要是 JSON 物件，欄位 {', '.join(FIELDS)}")
    missing = [k for k in FIELDS if k not in data]
    extra = sorted(k for k in data if k not in FIELDS)
    if missing:
        raise CalibrationError(f"{where} 少了欄位 {', '.join(missing)}")
    if extra:
        raise CalibrationError(f"{where} 有不認得的欄位 {', '.join(extra)}（只接受 {', '.join(FIELDS)}）")
    try:
        return TrackCalibration(**{k: data[k] for k in FIELDS})
    except CalibrationError as exc:
        raise CalibrationError(f"{where}：{exc}") from exc


@dataclass(frozen=True)
class CalibrationStatus:
    """讀校正檔的結果。`calibration` 是 None 時就是未校正，`reason` 說明為什麼。不丟例外。"""

    path: str
    calibration: TrackCalibration | None = None
    error: str | None = None  # 檔案在但讀不懂；None＝讀得懂，或檔案不存在

    @property
    def calibrated(self) -> bool:
        return self.calibration is not None

    @property
    def left_id(self) -> int:
        return self.calibration.left_id if self.calibration else DEFAULT_LEFT_ID

    @property
    def right_id(self) -> int:
        return self.calibration.right_id if self.calibration else DEFAULT_RIGHT_ID

    @property
    def signs(self) -> tuple[int, int]:
        """未校正時回傳預設 (+1, -1)，只給台架 CLI 和顯示用；控制台、duckd 未校正時不出力。"""
        c = self.calibration
        return (c.left_sign, c.right_sign) if c else (DEFAULT_LEFT_SIGN, DEFAULT_RIGHT_SIGN)

    @property
    def reason(self) -> str | None:
        """不能開車的原因（給人看）；已校正回傳 None。"""
        if self.calibrated:
            return None
        if self.error:
            return f"方向未校正：{self.error}"
        return (f"方向未校正：沒有 {self.path}。先在架空的車上用 python -m duck_tracks calibrate 看方向，"
                "再用 python -m duck_tracks calibration --write 寫入")

    def describe(self) -> str:
        """一行說明目前用的值與來源。"""
        if self.calibration:
            c = self.calibration
            return (f"左 ID {c.left_id}（正負號 {c.left_sign:+d}）、右 ID {c.right_id}（{c.right_sign:+d}）；"
                    f"來源：{c.source}（{self.path}）")
        return self.reason or ""

    def snapshot(self) -> dict:
        c = self.calibration
        return {
            "calibrated": self.calibrated,
            "path": self.path,
            "left_id": self.left_id,
            "right_id": self.right_id,
            "left_sign": c.left_sign if c else None,
            "right_sign": c.right_sign if c else None,
            "source": c.source if c else None,
            "reason": self.reason,
        }


def calibrated(cal: TrackCalibration, path: str = "（程式內）") -> CalibrationStatus:
    """已知校正值（測試、或呼叫端自己決定）包成 CalibrationStatus。"""
    return CalibrationStatus(str(path), cal)


def load_calibration(path: Path | str | None = None) -> CalibrationStatus:
    """讀校正檔。不存在、讀不懂、值不合規則都回傳未校正（附原因），不丟例外。"""
    p = Path(path) if path is not None else DEFAULT_PATH
    if not p.exists():
        return CalibrationStatus(str(p))
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return CalibrationStatus(str(p), error=f"校正檔 {p} 讀不懂：{exc}")
    try:
        return CalibrationStatus(str(p), parse_calibration(data, f"校正檔 {p}"))
    except CalibrationError as exc:
        return CalibrationStatus(str(p), error=str(exc))


def write_calibration(cal: TrackCalibration, path: Path | str | None = None) -> Path:
    """寫校正檔（先寫暫存檔再改名，寫到一半斷電不會留下半個檔案）。"""
    p = Path(path) if path is not None else DEFAULT_PATH
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(json.dumps(cal.to_json(), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, p)
    return p
