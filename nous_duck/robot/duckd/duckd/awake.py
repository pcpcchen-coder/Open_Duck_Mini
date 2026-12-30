"""醒著時段與東張西望（ADR-0031，草案）。

- 醒著／休息時段：用 Pi 的本地時間，預設 06:00～23:00 醒著、23:00～06:00 休息（設定 `head.awake_start`／`head.awake_end`）。
  **不知道現在幾點（Pi 沒對時）時當成休息時段**（比較保守：頭不會在沒人知道幾點時整天出力）。
- 東張西望（`Glance`）：醒著閒置時在對話姿勢上加的小幅偏移。每 20～40 s（隨機）換一個方向，2.5 s 內平滑移過去。
  幅度先保守（俯仰 ±5°、左右 ±10°）：12-19 頭往左轉時眼睛螢幕花過，實機看過再放大（ADR-0031 §4）。

這個模組不碰硬體，時間與對時狀態都可以注入（測試用）。
"""

from __future__ import annotations

import datetime
import math
import os
import random
import subprocess
import time
from typing import Callable

AWAKE_START_DEFAULT = "06:00"
AWAKE_END_DEFAULT = "23:00"
SYNC_FLAG = "/run/systemd/timesync/synchronized"  # systemd-timesyncd 對時成功後建立
SYNC_CHECK_EVERY_S = 60.0

GLANCE_YAW_DEFAULT_DEG = 10.0
GLANCE_PITCH_DEFAULT_DEG = 5.0
GLANCE_YAW_RANGE_DEG = (0.0, 30.0)
GLANCE_PITCH_RANGE_DEG = (0.0, 10.0)
GLANCE_INTERVAL_S = (20.0, 40.0)
GLANCE_MOVE_S = 2.5


def parse_hhmm(text: str) -> int:
    """"HH:MM" → 當天第幾分鐘。格式不對丟 ValueError。"""
    h, m = str(text).strip().split(":")
    h, m = int(h), int(m)
    if not (0 <= h <= 23 and 0 <= m <= 59):
        raise ValueError(f"時間要是 HH:MM：{text!r}")
    return h * 60 + m


def in_window(minute: int, start: int, end: int) -> bool:
    """minute 是否在 [start, end)；可以跨午夜。start == end 表示沒有醒著時段。"""
    if start == end:
        return False
    if start < end:
        return start <= minute < end
    return minute >= start or minute < end


def clock_synced() -> bool | None:
    """Pi 的時鐘有沒有對時：有 systemd-timesyncd 的旗標檔就是 True；否則問 timedatectl；都問不到回 None。"""
    if os.path.exists(SYNC_FLAG):
        return True
    try:
        out = subprocess.run(["timedatectl", "show", "-p", "NTPSynchronized", "--value"],
                             capture_output=True, text=True, timeout=1.0).stdout.strip()
    except Exception:  # noqa: BLE001 - 不是 Linux、沒有 timedatectl
        return None
    if out in ("yes", "no"):
        return out == "yes"
    return None


class AwakeSchedule:
    def __init__(self, wall: Callable[[], float] = time.time, synced: Callable[[], bool | None] | None = None):
        self._wall = wall
        self._synced_fn = synced  # None＝用模組的 clock_synced（測試可以整個換掉）
        self.start = parse_hhmm(AWAKE_START_DEFAULT)
        self.end = parse_hhmm(AWAKE_END_DEFAULT)
        self._synced: bool | None = None
        self._synced_at = -math.inf

    def set_window(self, start: str | None = None, end: str | None = None) -> None:
        if start is not None:
            self.start = parse_hhmm(start)
        if end is not None:
            self.end = parse_hhmm(end)

    def synced(self, now: float) -> bool | None:
        if now - self._synced_at >= SYNC_CHECK_EVERY_S:
            fn = self._synced_fn or clock_synced
            self._synced, self._synced_at = fn(), now
        return self._synced

    def period(self, now: float) -> tuple[str, str]:
        """("awake"／"rest", 原因)。原因：schedule（照時段）、clock_unsynced（不知道幾點，當成休息）。"""
        if self.synced(now) is not True:
            return "rest", "clock_unsynced"
        lt = time.localtime(self._wall())
        return ("awake" if in_window(lt.tm_hour * 60 + lt.tm_min, self.start, self.end) else "rest"), "schedule"

    def today(self) -> datetime.date:
        """Pi 的本地日期。沒對時的時候不能信，呼叫端先看 `period`。"""
        return datetime.date.fromtimestamp(self._wall())

    def window_text(self) -> list[str]:
        return [f"{self.start // 60:02d}:{self.start % 60:02d}", f"{self.end // 60:02d}:{self.end % 60:02d}"]


class Glance:
    """東張西望：回傳加在對話姿勢上的 (head_pitch, head_yaw) 偏移（rad），平滑、間隔隨機。"""

    def __init__(self, rng: random.Random | None = None):
        self.rng = rng or random.Random()
        self.yaw_max = math.radians(GLANCE_YAW_DEFAULT_DEG)
        self.pitch_max = math.radians(GLANCE_PITCH_DEFAULT_DEG)
        self.reset()

    def set_amplitude(self, yaw_deg: float | None = None, pitch_deg: float | None = None) -> None:
        if yaw_deg is not None:
            self.yaw_max = math.radians(min(max(float(yaw_deg), GLANCE_YAW_RANGE_DEG[0]), GLANCE_YAW_RANGE_DEG[1]))
        if pitch_deg is not None:
            self.pitch_max = math.radians(min(max(float(pitch_deg), GLANCE_PITCH_RANGE_DEG[0]), GLANCE_PITCH_RANGE_DEG[1]))

    def reset(self) -> None:
        self._from = (0.0, 0.0)
        self._to = (0.0, 0.0)
        self._t0: float | None = None
        self._next: float | None = None

    def offset(self, now: float) -> tuple[float, float]:
        if self._next is None:  # 剛開始閒置：先看正前方一陣子
            self._next = now + self.rng.uniform(*GLANCE_INTERVAL_S)
        if now >= self._next:
            self._from = self._current(now)
            self._to = (self.rng.uniform(-self.pitch_max, self.pitch_max), self.rng.uniform(-self.yaw_max, self.yaw_max))
            self._t0 = now
            self._next = now + self.rng.uniform(*GLANCE_INTERVAL_S)
        return self._current(now)

    def _current(self, now: float) -> tuple[float, float]:
        if self._t0 is None:
            return self._to
        k = min(1.0, max(0.0, (now - self._t0) / GLANCE_MOVE_S))
        s = 0.5 - 0.5 * math.cos(math.pi * k)  # 平滑起停
        p = self._from[0] + (self._to[0] - self._from[0]) * s
        y = self._from[1] + (self._to[1] - self._from[1]) * s
        # 幅度改小時立刻收進新範圍
        return (max(-self.pitch_max, min(self.pitch_max, p)), max(-self.yaw_max, min(self.yaw_max, y)))
