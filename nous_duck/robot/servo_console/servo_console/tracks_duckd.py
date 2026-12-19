"""拆腿版：控制台的「履帶」分頁**經 duckd** 開車（`--tracks-via-duckd`，2026-12-19）。

為什麼：原本的做法（tracks.py）要先「進入調校模式」，向 duckd 借走匯流排；借出期間 duckd 放下頭、不接手，
所以**一邊開車一邊對話做不到**（叫醒了頭也不會抬、不會轉向說話的人）。
duckd 本身已經能驅動履帶（`duckd --tracks`，duckd/tracks.py，和這裡共用 track_core 的安全判斷與斜坡），
這個模組只把頁面的按鍵轉成 duckd 本機控制介面的 `drive-*` 指令：匯流排一直在 duckd 手上，
對話時頭照常出力、轉向說話的人，履帶同時在走。

對應（頁面動作 → duckd 指令）：

- 履帶出力 → duckd 的頭沒有接手（匯流排沒開）時先 `engage` 再 `release`（頭維持目前位置、扭力保持、停放，
  之後叫醒時照常抬頭對話），然後 `drive-start`（ID 要回應、要是輪模式、電壓溫度正常，先寫 0 再開扭力並讀回）。
- 按住方向鍵 → `drive-cmd`，`duration` = 0.5 s（等於 deadman）：頁面 0.15 s 送一次，放開、斷線、控制台當掉，
  duckd 0.5 s 後照減速斜坡停下。
- 放開／停 → `drive-cmd` 速度 0（照斜坡停下、扭力保持；duckd 停著 10 s 沒有指令自己關扭力）。
- 履帶放鬆 → `drive-stop`（照斜坡停下後關扭力）。
- 緊急停止 → duckd `estop`（履帶照斜坡停下並鎖住、頭也停）；解除 → `clear-estop`。
- 速度上限：控制台夾住（和 tracks.py 同一組檔位）；duckd 再用 duck_tracks 的上限夾一次。

安全判斷（過熱、低電壓、堵轉、讀取失敗、斜坡、指令期限）全部在 duckd 那一側（track_core），這裡不重做。
duckd 對話結束、停放閒置時，履帶還在出力就不放開頭（duckd/core.py `tracks_active`），低電壓、過熱、緊急停止照舊立刻放。

不做的事：不碰匯流排、不改模式、不寫 EEPROM；頁面上「進入調校模式」照舊會向 duckd 借匯流排（duckd 會先讓履帶停下、
關扭力），借出期間這裡回報「匯流排借給…中」，不能開車。

驗證層級：單元測試（假的 duckd socket，tests/test_tracks_duckd.py）。**沒有在實機上跑過**。
"""
from __future__ import annotations

import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Callable

from .handoff import duckd_request
from .track_core import CalibrationStatus, DriveConfig, Limits
from .tracks import DEFAULT_SPEED_MPS, SPEED_CHOICES_MPS, TrackError

#: 每筆 drive-cmd 管多久（秒）：等於 deadman，頁面不再送就停
COMMAND_S = DriveConfig().deadman_s
DRIVE_STATUS_EVERY_S = 0.25
STATUS_EVERY_S = 1.0
FAST_TIMEOUT_S = 1.0
SLOW_TIMEOUT_S = 15.0  # engage／release 會等頭到位


class DuckdTrackDrive:
    via = "duckd"

    def __init__(self, controller, calibration: CalibrationStatus, socket_path: Path | str,
                 request: Callable[[Path | str, dict, float], dict | None] = duckd_request,
                 clock: Callable[[], float] = time.monotonic):
        self.controller = controller
        self.calibration = calibration
        self.path = Path(socket_path)
        self._request = request
        self.clock = clock
        self.log = controller.log
        self.lock = threading.RLock()
        self.speed_mps = DEFAULT_SPEED_MPS
        self._cfg = DriveConfig()
        self._limits = Limits()
        self.reason: str | None = "還沒讀到 duckd 狀態"
        self._estop: str | None = None
        self._drive_status: dict | None = None
        self._status: dict | None = None
        self._next_drive = 0.0
        self._next_status = 0.0

    # ------------------------------------------------------------ duckd
    def _call(self, cmd: str, timeout: float = FAST_TIMEOUT_S, **fields) -> dict:
        reply = self._request(self.path, {"cmd": cmd, **fields}, timeout)
        if reply is None:
            raise TrackError(f"連不上 duckd（{self.path}）：duckd 有在跑嗎？不知道履帶的狀態，請看車子、必要時切舵機電源")
        return reply

    def _ok(self, cmd: str, timeout: float = FAST_TIMEOUT_S, **fields) -> dict:
        reply = self._call(cmd, timeout, **fields)
        if not reply.get("ok"):
            err = str(reply.get("error") or reply)
            if "unknown cmd" in err:
                err = "執行中的 duckd 是舊版，還不會開履帶；請更新 duckd 並加 --tracks"
            raise TrackError(f"duckd {cmd}：{err}")
        return reply

    @property
    def drive(self):
        """伺服器迴圈看 `drive.estop_reason` 決定要不要把控制台的緊急停止轉給履帶。"""
        d = (self._drive_status or {}).get("drive") or {}
        return SimpleNamespace(estop_reason=self._estop or d.get("estop"))

    def yaw_max(self) -> float:
        return self.speed_mps / (self._cfg.track_width_m / 2)

    # ------------------------------------------------------------ 伺服器的連線／釋放（經 duckd 時不用做事）
    def attach(self) -> None:
        """控制台「進入調校模式」借走匯流排時，duckd 已經先讓履帶停下、關扭力；這裡不碰匯流排。"""

    def detach(self) -> None:
        """同上：匯流排在 duckd 手上，結束調校不用另外停履帶。"""

    # ------------------------------------------------------------ 指令
    def command(self, vx: float, yaw: float) -> dict:
        with self.lock:
            if self._estop:
                raise TrackError(f"履帶緊急停止中（{self._estop}），先按「解除緊急停止」")
            v = max(-self.speed_mps, min(self.speed_mps, vx))
            w = max(-self.yaw_max(), min(self.yaw_max(), yaw))
            notes = []
            if abs(v - vx) > 1e-3 or abs(w - yaw) > 1e-2:
                notes.append(f"超過速度上限，夾到 {v:.3f} m/s、{w:.2f} rad/s")
            reply = self._ok("drive-cmd", vx=v, vy=0.0, yaw=w, duration=COMMAND_S)
            if reply.get("clamped"):
                notes.append("duckd 又夾了一次（履帶速度上限）")
            return {"notes": notes}

    def stop(self) -> None:
        """放開方向鍵：速度 0（照斜坡停下、扭力保持）。履帶沒在 ready 就不用送。"""
        with self.lock:
            if ((self._drive_status or {}).get("state")) != "ready":
                return
            try:
                self._ok("drive-cmd", vx=0.0, vy=0.0, yaw=0.0, duration=COMMAND_S)
            except TrackError as exc:  # 停不了要讓使用者知道；duckd 自己 0.5 s 後也會停
                self.log("error", f"履帶停止指令沒送到：{exc}")
                raise

    def set_speed(self, mps: float) -> None:
        with self.lock:
            if mps not in SPEED_CHOICES_MPS:
                raise TrackError(f"履帶速度上限只能是 {SPEED_CHOICES_MPS} m/s")
            self.speed_mps = mps
            self.log("info", f"履帶速度上限 {mps:.2f} m/s")

    def set_torque(self, on: bool) -> str:
        with self.lock:
            if not on:
                self._ok("drive-stop")
                self.log("info", "履帶照減速斜坡停下後放鬆（duckd）")
                self._next_drive = 0.0
                return "先照減速斜坡停下，停了再放鬆"
            if self._estop:
                raise TrackError(f"履帶緊急停止中（{self._estop}），先按「解除緊急停止」")
            st = self._ok("status", FAST_TIMEOUT_S * 2)
            if st.get("bus_lent"):
                raise TrackError(f"匯流排借給{st['bus_lent'].get('holder', '別的程式')}中：先按「結束調校模式」")
            if st.get("tracks") is None:
                raise TrackError("這個 duckd 沒有啟用履帶驅動（拆腿版要加 --tracks）")
            msg = ""
            if not st.get("engaged") and not st.get("parked"):
                # 頭沒接手（匯流排沒開）：接手後馬上停放，頭維持目前位置、扭力保持；叫醒時照常抬頭對話
                self._ok("engage", SLOW_TIMEOUT_S)
                rel = self._ok("release", SLOW_TIMEOUT_S)
                msg = "duckd 接手匯流排（頭維持目前位置並停放）；"
                self.log("info", f"履帶：duckd 先接手匯流排，頭停放（parked={rel.get('parked')}）")
            self._ok("drive-start", FAST_TIMEOUT_S * 3)
            self._next_drive = 0.0
            self.log("info", "履帶出力（duckd，目標速度 0）")
            return msg + "履帶出力"

    def estop(self, reason: str) -> None:
        with self.lock:
            first = self._estop is None
            self._estop = reason
            try:
                self._ok("estop")
            except TrackError as exc:
                self.log("error", f"履帶緊急停止沒送到 duckd：{exc}。請直接切斷舵機電源")
                return
            if first:
                self.log("error", f"履帶緊急停止：{reason}（duckd 照減速斜坡停下並鎖住）")

    def reset_estop(self) -> None:
        with self.lock:
            if self._estop is None and not self.drive.estop_reason:
                return
            try:
                self._ok("clear-estop")
            except TrackError as exc:
                self.log("error", f"解除緊急停止沒送到 duckd：{exc}")
                return
            self.log("info", f"履帶解除緊急停止（原因：{self._estop or self.drive.estop_reason}）。要再按「履帶出力」")
            self._estop = None

    # ------------------------------------------------------------ 每個週期：讀 duckd 狀態
    def tick(self, force: bool = False) -> None:
        with self.lock:
            now = self.clock()
            if force or now >= self._next_status:
                self._next_status = now + STATUS_EVERY_S
                self._status = self._request(self.path, {"cmd": "status"}, FAST_TIMEOUT_S)
            if not force and now < self._next_drive:
                return
            self._next_drive = now + DRIVE_STATUS_EVERY_S
            reply = self._request(self.path, {"cmd": "drive-status"}, FAST_TIMEOUT_S)
            if reply is None:
                self._drive_status = None
                self.reason = f"連不上 duckd（{self.path}）"
            elif not reply.get("ok"):
                self._drive_status = None
                err = str(reply.get("error") or reply)
                self.reason = ("執行中的 duckd 是舊版，還不會開履帶；請更新 duckd 並加 --tracks"
                               if "unknown cmd" in err else err)
            else:
                self._drive_status = reply
                lent = (self._status or {}).get("bus_lent")
                self.reason = f"匯流排借給{lent.get('holder', '別的程式')}中（調校模式）" if lent else None

    # ------------------------------------------------------------ 狀態（欄位和 tracks.TrackDrive.snapshot 相同，多 via／duckd）
    def snapshot(self) -> dict:
        with self.lock:
            ds = self._drive_status or {}
            st = self._status or {}
            d = ds.get("drive") or {}
            state = ds.get("state")
            fault = list(ds.get("fault") or [])
            wheels = list(ds.get("wheels") or [])
            for w in wheels:  # duckd 停在 off 時扭力讀值可能是 None：照狀態補
                if w.get("torque") is None:
                    w["torque"] = state in ("ready", "stopping") if state else None
            return {
                "via": self.via,
                "available": self.reason is None and bool(ds) and bool((ds.get("calibration") or {}).get("calibrated")),
                "reason": self.reason or (None if (ds.get("calibration") or {}).get("calibrated", True) else "方向未校正"),
                "wheels": wheels,
                "drive": {
                    "cmd_vx": d.get("cmd_vx", 0.0),
                    "cmd_yaw": d.get("cmd_yaw", 0.0),
                    "left_mps": d.get("left_mps", 0.0),
                    "right_mps": d.get("right_mps", 0.0),
                    "stopped": d.get("stopped", True),
                    "deadman": bool(d.get("deadman")),
                    "clamped": bool(d.get("clamped")),
                    "estop": self._estop or d.get("estop"),
                    "pending_torque_off": state == "stopping",
                },
                "limits": {
                    "speed_mps": self.speed_mps,
                    "speed_choices_mps": list(SPEED_CHOICES_MPS),
                    "yaw_max_rad_s": round(self.yaw_max(), 3),
                    "accel_mps2": self._cfg.accel,
                    "decel_mps2": self._cfg.decel,
                    "deadman_s": self._cfg.deadman_s,
                    "track_width_m": self._cfg.track_width_m,
                    "temp_warn_c": self._limits.temp_warn_c,
                    "temp_stop_c": self._limits.temp_stop_c,
                    "volt_stop_v": self._limits.volt_stop_v,
                    "stall_current_a": self._limits.stall_current_a,
                },
                "warnings": list(ds.get("warnings") or []) + [f"停車原因：{f}" for f in fault],
                "calibration": ds.get("calibration") or self.calibration.snapshot(),
                "duckd": {
                    "state": state,
                    "engaged": st.get("engaged"),
                    "parked": st.get("parked"),
                    "auto_engage": (st.get("auto_engage") or {}).get("state"),
                    "bus_lent": bool(st.get("bus_lent")),
                    "odometry": ds.get("odometry"),
                },
                "unverified": "經 duckd 開車（邊開邊對話）只有單元測試，還沒有在實機上跑過；"
                              "速度單位與方向 12-19 架空 T3 量過，控制台借匯流排的開法 12-19 落地跑過",
            }
