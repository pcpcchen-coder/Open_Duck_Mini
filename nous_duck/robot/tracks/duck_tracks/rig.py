"""台架控制迴圈：每個週期 讀回 → 安全判斷 → 斜坡 → 寫速度 → 里程 → 紀錄。

停車一律走減速斜坡（`ramp_to_stop`），停下後關扭力（`torque_off`）。Ctrl-C 的處理在
`run_guarded`：第一次 Ctrl-C 走減速斜坡；斜坡途中再按一次就直接關扭力（輪模式下關扭力＝履帶
滑行，不會急煞）。

有航向來源（`heading`，ADR-0027）時，每個週期也讀一次航向：超過 0.3 s 讀不到、或陀螺儀和鏈輪對不上
（`heading.PlausibilityCheck`）就照減速斜坡停車；里程的轉角改用航向來源，鏈輪估的轉角另外記。

這是筆電上的台架工具，不經過 duckd、沒有 duck-link。驗證層級：單元測試＋模擬匯流排。
"""
from __future__ import annotations

import csv
import json
import os
import re
from dataclasses import dataclass

from .drive import DifferentialDrive, DriveConfig, DriveOutput
from .heading import (HeadingReading, HeadingSource, HeadingWatchdog, PlausibilityCheck, RateOutput, YawRateTracker,
                      yaw_priority_vx)
from .odom import Odometry
from .safety import Limits, SafetyMonitor
from .sts import PORT_GONE_ADVICE, Bus, BusError, PortGone
from .wheel import (
    ADDR_GOAL_SPEED,
    ADDR_TORQUE,
    MODE_WHEEL,
    Telemetry,
    Unwrapper,
    read_mode,
    read_telemetry,
    set_torque,
    write_speeds,
)

STOPPED_STEPS = 30  # 回讀速度小於這個值（steps/s）才算「確認停下」
STOP_SETTLE_S = 1.0  # 斜坡到 0 之後，最多再等多久等回讀速度歸零


class RigError(Exception):
    pass


@dataclass
class RigConfig:
    left_id: int = 40
    right_id: int = 41
    rate_hz: float = 20.0
    sync_write: bool = False


class RecordLog:
    """每個週期一筆。副檔名 .csv 寫 CSV（欄位取第一筆），其他寫 JSONL。"""

    def __init__(self, path: str):
        self.path = path
        self.csv = path.lower().endswith(".csv")
        d = os.path.dirname(os.path.abspath(path))
        os.makedirs(d, exist_ok=True)
        self.f = open(path, "w", encoding="utf-8", newline="")
        self.writer = None
        self.count = 0

    def write(self, rec: dict) -> None:
        if self.csv:
            if self.writer is None:
                self.writer = csv.DictWriter(self.f, fieldnames=list(rec), extrasaction="ignore")
                self.writer.writeheader()
            self.writer.writerow(rec)
        else:
            self.f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        self.count += 1

    def close(self) -> None:
        self.f.close()


class TrackRig:
    def __init__(self, bus: Bus, cfg: RigConfig, drive_cfg: DriveConfig, clock,
                 limits: Limits | None = None, log: RecordLog | None = None, out=print,
                 heading: HeadingSource | None = None, heading_timeout_s: float | None = None):
        self.bus = bus
        self.cfg = cfg
        self.drive_cfg = drive_cfg
        self.clock = clock
        self.drive = DifferentialDrive(drive_cfg)
        self.safety = SafetyMonitor(limits)
        self.odom = Odometry(drive_cfg)
        self.log = log
        self.out = out
        self.unwrap = {sid: Unwrapper() for sid in self.ids}
        self._odom_prev: dict[int, int] | None = None
        self.write_fail_streak = 0
        self.phase = ""
        self.last: dict = {}
        self.last_samples: dict[int, Telemetry | None] = {}
        self.t0: float | None = None
        self._warned: dict[str, float] = {}
        # 航向（ADR-0027）
        self.heading = heading
        self.heading_watch = HeadingWatchdog() if heading_timeout_s is None else HeadingWatchdog(heading_timeout_s)
        self.plausible = PlausibilityCheck()
        self.heading_last: HeadingReading | None = None
        self.heading_now: HeadingReading | None = None  # 最近一個週期讀到的（讀不到是 None）
        self.heading_start: float | None = None
        self._odom_heading: HeadingReading | None = None
        self.tracks_turned = 0.0  # 鏈輪估的累積轉角（rad），和航向來源比較打滑
        self.rate_loop: YawRateTracker | None = None  # 轉速追蹤內迴路（有的話，command_body 用）
        self.rate_out: RateOutput | None = None
        self.heading_rate_avg: float | None = None  # 這個週期的平均轉速 Δyaw ÷ Δt（rad/s）；內迴路、合理性檢查用
        self._prev_heading: HeadingReading | None = None
        self.drive_limited = False  # 上一拍送出的速度被夾住或還在斜坡上（內迴路不往同一邊積分）
        self.vx_requested: float | None = None  # command_body 收到的 vx（讓路前）

    @property
    def ids(self) -> list[int]:
        return [self.cfg.left_id, self.cfg.right_id]

    @property
    def period(self) -> float:
        return 1.0 / self.cfg.rate_hz

    # 開始與結束 ---------------------------------------------------------

    def check_ready(self) -> None:
        """兩顆都要回應、都在輪模式，不然拒絕（不會自己改模式）。"""
        for side, sid in (("左", self.cfg.left_id), ("右", self.cfg.right_id)):
            try:
                if not self.bus.ping(sid, retries=2):
                    raise RigError(f"{side}履帶 ID {sid} 沒有回應。先跑 `scan` 確認 ID 與接線。")
                mode = read_mode(self.bus, sid)
            except BusError as e:
                raise RigError(f"{side}履帶 ID {sid} 通訊失敗：{e}") from e
            if mode != MODE_WHEEL:
                raise RigError(f"{side}履帶 ID {sid} 目前是模式 {mode}，不是輪模式（1）。先跑 `setup`。")

    def start(self) -> None:
        """速度先寫 0 再開扭力，讀回確認扭力已開。"""
        try:
            write_speeds(self.bus, {sid: 0 for sid in self.ids})
            for sid in self.ids:
                set_torque(self.bus, sid, True)
            bad = [sid for sid in self.ids if self.bus.read_u8(sid, ADDR_TORQUE) != 1]
        except BusError as e:
            raise RigError(f"開扭力時通訊失敗：{e}") from e
        if bad:
            raise RigError(f"ID {bad} 扭力讀回不是 1")
        self.t0 = self.clock.now()

    def torque_off(self) -> bool:
        """速度寫 0、關扭力、讀回確認。回傳是否兩顆都確認關掉（序列埠不見了：不試，直接 False）。"""
        if self.bus.gone is not None:
            return False
        ok = True
        for sid in self.ids:
            try:
                self.bus.write_u16(sid, ADDR_GOAL_SPEED, 0)
                set_torque(self.bus, sid, False)
                ok = ok and self.bus.read_u8(sid, ADDR_TORQUE) == 0
            except BusError:
                ok = False
        return ok

    # 每個週期 -----------------------------------------------------------

    def _warn(self, text: str, now: float) -> None:
        """同一類警告每秒最多印一次（紀錄檔裡每個週期都有）。"""
        key = re.sub(r"[\d.]+", "#", text)
        last = self._warned.get(key)
        if last is None or now - last >= 1.0:
            self._warned[key] = now
            self.out(f"⚠ {text}")

    def _read(self) -> dict[int, Telemetry | None]:
        samples: dict[int, Telemetry | None] = {}
        for sid in self.ids:
            try:
                samples[sid] = read_telemetry(self.bus, sid)
            except PortGone:
                raise  # 序列埠不見：不是「這一筆沒讀到」，交給 run_guarded
            except BusError:
                samples[sid] = None
        return samples

    def step(self) -> dict:
        now = self.clock.now()
        if self.t0 is None:
            self.t0 = now
        samples = self._read()
        self.last_samples = samples
        reading = self._read_heading(samples, now)
        verdict = self.safety.check(samples, now)
        for w in verdict.warnings:
            self._warn(w, now)
        if verdict.stop and self.drive.estop_reason is None:
            reason = "安全：" + "；".join(verdict.reasons)
            self.out(f"⛔ {reason} → 照減速斜坡停下")
            self.drive.estop(reason)

        out = self.drive.update(now)
        self.drive_limited = out.clamped or abs(out.left_mps - out.target_left) > 1e-9 \
            or abs(out.right_mps - out.target_right) > 1e-9
        write_ok = True
        try:
            write_speeds(self.bus, {self.cfg.left_id: out.left_steps, self.cfg.right_id: out.right_steps},
                         limit=self.drive_cfg.max_steps, sync=self.cfg.sync_write)
            self.write_fail_streak = 0
        except PortGone:
            raise
        except BusError:
            write_ok = False
            self.write_fail_streak += 1
            if self.write_fail_streak >= self.safety.limits.bus_fail_limit:
                self.safety.trip("bus_write", f"匯流排連續 {self.write_fail_streak} 次寫入失敗")
                if self.drive.estop_reason is None:
                    reason = "安全：" + "；".join(self.safety.reasons)
                    self.out(f"⛔ {reason} → 照減速斜坡停下")
                    self.drive.estop(reason)

        for sid, t in samples.items():
            if t is not None:
                self.unwrap[sid].update(t.position_raw)
        ambiguous = any(self.unwrap[sid].last_ambiguous for sid in self.ids)
        if all(samples[sid] is not None for sid in self.ids):
            totals = {sid: self.unwrap[sid].total for sid in self.ids}
            if self._odom_prev is not None:
                dl = totals[self.cfg.left_id] - self._odom_prev[self.cfg.left_id]
                dr = totals[self.cfg.right_id] - self._odom_prev[self.cfg.right_id]
                ml, mr = self.odom.steps_to_track_m(dl, self.cfg_sign("left")), self.odom.steps_to_track_m(dr, self.cfg_sign("right"))
                self.tracks_turned += (mr - ml) / self.drive_cfg.track_width_m
                gyro = None
                if reading is not None and self._odom_heading is not None and now > self._odom_heading.t:
                    gyro = ((reading.yaw - self._odom_heading.yaw) / (now - self._odom_heading.t), now - self._odom_heading.t)
                if gyro is not None:
                    self.odom.update(dl, dr, gyro_yaw_rate=gyro[0], dt=gyro[1])
                else:
                    self.odom.update(dl, dr)
            self._odom_prev = totals
            self._odom_heading = reading

        rec = self._record(now, out, samples, write_ok, verdict.warnings, ambiguous, verdict.outliers)
        self.last = rec
        if self.log:
            self.log.write(rec)
        return rec

    def command_body(self, vx: float, yaw_rate: float, now: float) -> bool:
        """車身指令（yaw_rate 是真的轉速）。

        有內迴路就用上一拍的平均轉速追；沒有就直接當運動學指令。兩種都是**轉速優先、vx 讓路**
        （`heading.yaw_priority_vx`）：不讓 `limit_pair` 把轉速一起縮小；縮過的 vx 記在紀錄檔 `body_vx_cmd`。"""
        if self.rate_loop is None:
            self.rate_out = None
            kin = yaw_rate
        else:
            self.rate_out = self.rate_loop.update(yaw_rate, self.heading_rate_avg, now, limited=self.drive_limited)
            kin = self.rate_out.kin_rate
        self.vx_requested = vx
        vx_ok = yaw_priority_vx(vx, kin, self.drive_cfg.max_track_speed, self.drive_cfg.track_width_m)
        return self.drive.command(vx_ok, kin, now)

    def cfg_sign(self, side: str) -> int:
        return self.drive_cfg.left_sign if side == "left" else self.drive_cfg.right_sign

    def _read_heading(self, samples, now: float) -> HeadingReading | None:
        """讀一次航向；讀不到超過期限、或和鏈輪對不上，就觸發安全停車（照減速斜坡）。"""
        if self.heading is None:
            return None
        reading = self.heading.read(now)
        self.heading_now = reading
        prev = self._prev_heading
        self.heading_rate_avg = None
        if reading is not None and prev is not None and reading.t > prev.t:
            self.heading_rate_avg = (reading.yaw - prev.yaw) / (reading.t - prev.t)
        if reading is not None:
            self._prev_heading = reading
            self.heading_last = reading
            if self.heading_start is None:
                self.heading_start = reading.yaw
        problem = self.heading_watch.feed(reading, now)
        rate = self.heading_rate_avg if self.heading_rate_avg is not None else (reading.rate if reading else None)
        if problem is None and rate is not None:
            problem = self.plausible.feed(self._expected_yaw_rate(samples), rate, now)
        if problem is not None:  # 同一種類只記第一次（SafetyMonitor.trip）
            self.safety.trip("imu", problem)
        return reading

    def _expected_yaw_rate(self, samples) -> float | None:
        """用兩顆的回讀速度算的轉速（rad/s，沒算打滑）。"""
        tl, tr = samples.get(self.cfg.left_id), samples.get(self.cfg.right_id)
        if tl is None or tr is None:
            return None
        spm = self.drive_cfg.steps_per_meter
        vl = tl.speed_steps * self.drive_cfg.left_sign / spm
        vr = tr.speed_steps * self.drive_cfg.right_sign / spm
        return (vr - vl) / self.drive_cfg.track_width_m

    def heading_turned(self) -> float | None:
        """航向來源量到的累積轉角（rad）；沒有航向來源或還沒讀到回傳 None。"""
        if self.heading_last is None or self.heading_start is None:
            return None
        return self.heading_last.yaw - self.heading_start

    def _record(self, now: float, out: DriveOutput, samples, write_ok: bool, warnings, ambiguous,
                outliers=None) -> dict:
        p = self.odom.pose
        rec = {
            "t": round(now - self.t0, 4) if self.t0 is not None else 0.0,
            "phase": self.phase,
            "cmd_vx": round(out.cmd_vx, 5),
            "cmd_yaw": round(out.cmd_yaw, 5),
            "target_left_mps": round(out.target_left, 5),
            "target_right_mps": round(out.target_right, 5),
            "left_mps": round(out.left_mps, 5),
            "right_mps": round(out.right_mps, 5),
            "left_cmd_steps": round(out.left_steps, 1),
            "right_cmd_steps": round(out.right_steps, 1),
            "clamped": out.clamped,
            "deadman": out.deadman,
            "write_ok": write_ok,
        }
        for side, sid in (("left", self.cfg.left_id), ("right", self.cfg.right_id)):
            t = samples.get(sid)
            rec[f"{side}_read_ok"] = t is not None
            rec[f"{side}_pos_raw"] = t.position_raw if t else None
            rec[f"{side}_pos_unwrapped"] = self.unwrap[sid].total if t else None
            rec[f"{side}_speed_steps"] = t.speed_steps if t else None
            rec[f"{side}_load_pct"] = t.load_pct if t else None
            rec[f"{side}_current_ma"] = round(t.current_ma, 1) if t else None
            rec[f"{side}_voltage_v"] = t.voltage_v if t else None
            rec[f"{side}_temp_c"] = t.temp_c if t else None
            rec[f"{side}_status"] = t.status if t else None
            # 原始讀值在上面（voltage_v、temp_c）；下面是安全判斷用的最近 3 筆中位數與離群標記，不蓋掉原始值
            med = self.safety.filtered.get(sid) if t else None
            rec[f"{side}_voltage_med_v"] = round(med["voltage_v"], 2) if med else None
            rec[f"{side}_temp_med_c"] = med["temp_c"] if med else None
            rec[f"{side}_outlier"] = "、".join((outliers or {}).get(sid, []))
        rec.update({
            "odom_x": round(p.x, 4),
            "odom_y": round(p.y, 4),
            "odom_theta": round(p.theta, 4),
            "odom_turned": round(p.turned, 4),
            "odom_distance": round(p.distance, 4),
            "odom_yaw_source": p.yaw_source,
            "tracks_turned": round(self.tracks_turned, 4),
            "unwrap_ambiguous": ambiguous,
            "warnings": "；".join(warnings),
            "estop_reason": out.estop_reason or "",
        })
        # 車身指令（applied_cmd 的定義，ADR-0027 §2.4 D）：斜坡與夾限**之後**、這一拍真的送出去的
        kin_vx = (out.left_mps + out.right_mps) / 2.0
        kin_yaw = (out.right_mps - out.left_mps) / self.drive_cfg.track_width_m
        rec["body_vx_cmd"] = round(kin_vx, 5)
        if self.vx_requested is not None:
            rec["vx_requested"] = round(self.vx_requested, 5)  # 讓路前（command_body 收到的）
        if self.rate_out is not None:
            # 內迴路：運動學轉速換回車身轉速（× 夾限後車身指令 ÷ 給運動學的轉速）。斜坡走完時＝夾限後的車身指令
            k = self.rate_out.kin_rate
            rec["body_yaw_cmd"] = round(kin_yaw * self.rate_out.applied / k, 5) if k else 0.0
            rec["kin_yaw_cmd"] = round(k, 5)  # 內迴路給差速運動學的轉速
            rec["rate_saturated"] = self.rate_out.saturated
        else:
            rec["body_yaw_cmd"] = round(kin_yaw, 5)  # 沒有內迴路：運動學轉速就是指令（沒算打滑）
        rec["drive_limited"] = self.drive_limited
        if self.heading is not None:
            h = self.heading_last if self.heading_last is not None and self.heading_last.t == now else None
            rec["imu_ok"] = h is not None
            rec["imu_yaw"] = round(h.yaw - (self.heading_start or 0.0), 5) if h else None
            rec["imu_rate"] = round(h.rate, 5) if h and h.rate is not None else None  # 最後一筆瞬時值
            avg = self.heading_rate_avg if h else None
            rec["imu_rate_avg"] = round(avg, 5) if avg is not None else None  # 這個週期的平均（Δyaw ÷ Δt）
        return rec

    # 迴圈 ---------------------------------------------------------------

    def loop(self, seconds: float, command=None, phase: str = "", on_step=None) -> None:
        """跑 seconds 秒。command(now) 每個週期呼叫一次（用來重送指令、避開 deadman）。

        緊急停止（安全條件或其他原因）時提早結束，交給 `ramp_to_stop`。
        """
        self.phase = phase
        start = self.clock.now()
        k = 0
        while True:
            now = self.clock.now()
            if now - start >= seconds - 1e-9 or self.drive.estop_reason is not None:
                break
            if command is not None:
                command(now)
            rec = self.step()
            if on_step is not None:
                on_step(rec)
            k += 1
            self.clock.sleep(start + k * self.period - self.clock.now())

    def ramp_to_stop(self, phase: str = "stop") -> bool:
        """照減速斜坡停到 0，再等回讀速度歸零。回傳是否「確認停下」（回讀速度 < 30 steps/s）。

        序列埠不見了（一開始就不見，或斜坡途中拔掉）：沒辦法停，回傳 False。"""
        self.phase = phase
        if self.bus.gone is not None:
            self.drive.stop()
            return False
        try:
            return self._ramp_to_stop()
        except PortGone:
            return False

    def _ramp_to_stop(self) -> bool:
        self.drive.stop()
        limit = self.drive.time_to_stop() + STOP_SETTLE_S + 0.5
        start = self.clock.now()
        k = 0
        confirmed = False
        settle_start = None
        while self.clock.now() - start < limit:
            self.step()
            if self.drive.stopped:
                if settle_start is None:
                    settle_start = self.clock.now()
                speeds = [t.speed_steps for t in self.last_samples.values() if t is not None]
                if len(speeds) == len(self.ids) and all(abs(s) < STOPPED_STEPS for s in speeds):
                    confirmed = True
                    break
                if self.clock.now() - settle_start > STOP_SETTLE_S:
                    break
            k += 1
            self.clock.sleep(start + k * self.period - self.clock.now())
        return confirmed


@dataclass
class Outcome:
    result: str  # "完成"、"Ctrl-C 中斷"、"安全停車"、"通訊失敗"、"匯流排已斷"、"無法開始"
    stopped_confirmed: bool
    torque_off_confirmed: bool
    reasons: list[str]

    @property
    def ok(self) -> bool:
        return self.result == "完成" and self.stopped_confirmed and self.torque_off_confirmed


def run_guarded(rig: TrackRig, body, out=print) -> Outcome:
    """開扭力 → body() → 照減速斜坡停 → 關扭力。Ctrl-C 與通訊失敗都會走到停車與關扭力。"""
    result = "完成"
    try:
        rig.start()
        body()
    except RigError as e:
        out(f"\n無法開始：{e}")
        rig.drive.estop(str(e))
        result = "無法開始"
    except KeyboardInterrupt:
        out("\nCtrl-C：照減速斜坡停下……（再按一次 Ctrl-C 直接關扭力，履帶會滑行）")
        rig.drive.estop("Ctrl-C")
        result = "Ctrl-C 中斷"
    except PortGone as e:
        out(f"\n⛔ {e}")
        rig.drive.estop(str(e))
        result = "匯流排已斷"
    except BusError as e:
        out(f"\n通訊失敗：{e}")
        rig.drive.estop(f"通訊失敗：{e}")
        result = "通訊失敗"
    stopped = False
    try:
        stopped = rig.ramp_to_stop()
    except KeyboardInterrupt:
        out("\n第二次 Ctrl-C：直接關扭力")
    finally:
        torque_off = rig.torque_off()
    if rig.safety.tripped and result == "完成":
        result = "安全停車"
    if rig.bus.gone is not None:  # 開始前、跑的中途或停車途中序列埠不見
        result = "匯流排已斷"
        out(f"⛔ {PORT_GONE_ADVICE}")
    elif not torque_off:
        out("❌ 沒辦法確認扭力已關。請直接切斷舵機電源。")
    elif not stopped:
        out("⚠ 扭力已關，但沒有確認回讀速度歸零（履帶可能還在滑行）。")
    return Outcome(result, stopped, torque_off, list(rig.safety.reasons))
