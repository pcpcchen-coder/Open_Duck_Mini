"""實機 BNO055 的陀螺儀 z 軸讀取（台架工具用，ADR-0027 §2.1）。

照 A 線 2026-12-19 實驗腳本 imu_spin.py／imu_square.py 的讀法（A 線回答、整合線轉述）：
- `adafruit_bno055.BNO055_I2C(busio.I2C(board.SCL, board.SDA))`，位址預設 0x28，開完等 0.5 s。
- 不設模式：建構子把晶片設成 NDOF（讀回 mode 12）。不載入上游的校正檔，不套 `duckd/imu_mount.py`。
- 只用 `gyro[2]`（晶片 z 軸）。函式庫 5.4.13 的單位是 rad/s；原地左轉（逆時針）讀到正值。
  這台車的晶片 z 軸接近車身垂直軸（A 線轉一圈時 x、y 積分只有 −4.6°、−2.5°）；換裝法要重新確認。
- Pi 上 `~/duck/duckd-venv`、`~/duck/runtime-venv` 都裝了 adafruit_bno055 5.4.13。

**同一時間只能一個程式開 I2C**：用之前把控制台和 duckd 停掉（`sudo systemctl stop …`），
步態 host 不要開。控制台按「進入調校模式」時會開 I2C。

這裡只負責「讀一筆」；積分、零點偏差、看門狗都在 `heading.py`。驗證層級：**沒有在實機跑過這個檔**
（A 線跑的是它自己的腳本）；單元測試只測了函式庫不在時的錯誤訊息。
"""
from __future__ import annotations

import time

#: A 線核對過單位（rad/s）的函式庫版本
CHECKED_VERSION = "5.4.13"


class ImuOpenError(Exception):
    pass


def open_gyro_z():
    """打開 BNO055，回傳 (read_z, close, 說明)。`read_z()` 回傳 rad/s（逆時針為正），讀到 None 就回傳 None。"""
    try:
        import adafruit_bno055
        import board
        import busio
    except ImportError as exc:
        raise ImuOpenError(f"沒有 adafruit_bno055／Blinka（{exc}）。在 Pi 上用 ~/duck/runtime-venv 或 duckd-venv 跑。") from exc
    try:
        i2c = busio.I2C(board.SCL, board.SDA)
        dev = adafruit_bno055.BNO055_I2C(i2c)
        time.sleep(0.5)
    except Exception as exc:  # noqa: BLE001
        raise ImuOpenError(f"BNO055 打不開：{type(exc).__name__}: {exc}（控制台或 duckd 是不是還開著 I2C？）") from exc
    version = getattr(adafruit_bno055, "__version__", "?")
    try:
        mode = dev.mode
    except Exception:  # noqa: BLE001
        mode = "?"
    note = f"BNO055 陀螺儀 z 軸（adafruit_bno055 {version}，模式 {mode}）"
    if version != CHECKED_VERSION:
        note += f"⚠ 單位 rad/s 只在 {CHECKED_VERSION} 核對過"

    def read_z() -> float | None:
        z = dev.gyro[2]
        return None if z is None else float(z)

    def close() -> None:
        try:
            i2c.deinit()
        except Exception:  # noqa: BLE001
            pass

    return read_z, close, note
