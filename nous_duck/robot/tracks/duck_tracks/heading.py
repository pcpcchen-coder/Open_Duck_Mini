"""航向回饋（ADR-0027）：跟硬體無關的航向來源介面、陀螺儀積分、看門狗、轉速追蹤內迴路、轉到角度、直行保持航向。

使用者 2026-12-19 決定（A 線轉述）：「只要移動，就要參考 055」。轉向、航向用 BNO055 當回饋；
鏈輪里程只當輔助；IMU 讀不到要停車。

這個模組**不碰 I2C、不 import BNO055 驅動**。航向來源只要符合 `HeadingSource`：
`read(now)` 回傳 `HeadingReading`，讀不到回傳 None（不要丟例外）。實機的讀法另外接（ADR-0027 §2.1）。

座標：yaw 逆時針（從上面看往左轉）為正，單位 rad，**不包**（轉兩圈就是 4π），從開始讀的那一刻算 0。

**比例係數與零點偏差只在來源這一層套一次**（`scale`、`bias`）：`HeadingReading` 的 yaw、rate
都是「乘過係數、扣過零點偏差」的值（rate＝scale ×（sign × 讀值 − bias））。控制器、里程、之後給導航的
gyro_z 都直接用，不要再乘（和「打滑只補一次」同一個原則，ADR-0027 §2.4）。

兩層（ADR-0027 §2.4，和 C 線對齊）：
- **內迴路＝轉速追蹤**（`YawRateTracker`）：收「車身要轉多快」（rad/s，真的轉速），用陀螺儀量到的轉速
  把實際轉速追上去，輸出給差速運動學的轉速指令（會比車身指令大，因為打滑）。導航、控制台按鍵都走這一層。
  **打滑只在這裡補一次**：上面的人（導航的反應表）就當「指令＝實際」。
- **外迴路＝角度**（`TurnToAngle`、`HoldHeading`）：台架工具與控制台的功能，輸出車身轉速給內迴路。
  導航（`duck_nav`）**不用**這兩個：它自己對定位的偏航閉角度迴路，只用內迴路。不要兩邊各做一套角度迴路。

控制器只算數字，不寫舵機；`rig.py` 每個週期讀一次航向，交給控制器。
外迴路的預設參數照 A 線 2026-12-19 實驗腳本 imu_spin.py 的做法（剩 60° 起線性減速、最低 0.15 rad/s、
剩 1° 停車、IMU 0.3 s 讀不到停車、總時間 30 s），都是**初始值**。A 線的實驗沒有內迴路（直接把角度迴路
的輸出當運動學轉速），內迴路是這裡新加的，沒上過實機。

驗證層級：單元測試＋模擬（`sim.SimChassis`）。實機閉迴路目前只有 A 線那支沒進 repo 的實驗腳本
跑過一次 360°（2026-12-19，實機 24.2 s 轉到 359.7°，使用者目視剛好一圈）；這個模組本身沒上過實機。
"""
from __future__ import annotations

import math
import threading
import time
from dataclasses import dataclass
from typing import Callable, Protocol

DEG = math.pi / 180.0

# 初始值（A 線 imu_spin.py 的參數，2026-12-19）
IMU_TIMEOUT_S = 0.3  # 超過這麼久沒有新的航向讀值就停車
TURN_MAX_RATE = 0.5  # rad/s；A 線開迴路打滑測試也是 0.5 rad/s
TURN_MIN_RATE = 0.15  # rad/s；快到時最慢的轉速（太慢履帶可能轉不動）
TURN_SLOW_ZONE = 60 * DEG  # 剩這麼多開始線性減速
TURN_TOLERANCE = 1 * DEG  # 剩這麼多就停
TURN_TIMEOUT_S = 30.0
# 直行保持航向（初始值，沒有實機調過）
HOLD_KP = 2.0  # (rad/s) / rad：偏 1° 修 0.035 rad/s
HOLD_MAX_CORRECTION = 0.3  # rad/s
HOLD_MAX_ERROR = 30 * DEG  # 偏這麼多就停（撞到東西、卡住或讀值錯）
# 陀螺儀「有沒有在動」的合理性檢查（初始值）：鏈輪說在轉、陀螺儀卻幾乎沒動或方向相反，停車。
# 木地板原地轉的有效比例約 61 %（2026-12-19，乘過陀螺儀比例係數），所以門檻放在 20 %，給打滑留餘地。
PLAUSIBLE_MIN_EXPECTED = 0.1  # rad/s：鏈輪估的轉速小於這個不檢查
PLAUSIBLE_MIN_RATIO = 0.2
PLAUSIBLE_WINDOW_S = 1.0
# 靜止時順便更新零點偏差（`BiasTracker`，ADR-0027 §2.1；初始值，沒有實機調過）
BIAS_WINDOW_S = 1.0  # 連續靜止滿這麼久才算一次
BIAS_MAX_ABS = 0.05  # rad/s：讀值（扣偏差前）比這個大就不算靜止（BNO055 零點偏差規格約 ±0.02 rad/s）
BIAS_MAX_SPREAD = 0.02  # rad/s：這一段讀值的範圍（最大 − 最小）超過就不算靜止（頭在動、車身在晃）
BIAS_MIN_SAMPLES = 10
# 轉到角度的一段（控制台、duckd 的 drive-turn；A 線與 J 線 2026-12-19 對齊）
TURN_MAX_DEG = 720.0  # |角度| 上限
TURN_HEARTBEAT_S = 0.5  # 這麼久沒收到同一個 turn_id 的心跳就照斜坡停
TURN_RESULTS = ("reached", "cancelled", "heartbeat_lost", "imu_lost", "safety", "timeout", "preempted", "low_voltage",
                "tilt", "tilt_unknown")
# 轉速追蹤內迴路（初始值，沒有實機調過）
RATE_KP = 0.5
RATE_KI = 2.0  # 1/s
#: 原地轉「真的轉速 ÷ 鏈輪估的轉速」，2026-12-19 木地板、0.5 rad/s，A 線回報、整合線轉述：
#: 開迴路 225° × 0.972 ÷ 356° ≈ 0.614；閉迴路左轉 719.8 ÷ 1177.7 ≈ 0.611、右轉 719.6 ÷ 1180.5 ≈ 0.610。
#: （最早寫的 63 % 是用沒乘比例係數 0.972 的陀螺儀算的。）
#: 只拿來算「做得到的最大轉速」；內迴路本身用陀螺儀追，不靠這個數字補償。
MEASURED_YAW_EFF = 0.61


def achievable_yaw_rate(max_track_speed: float, track_width_m: float, eff: float = MEASURED_YAW_EFF) -> float:
    """做得到的最大車身轉速（rad/s）＝有效比例 × 運動學上限（兩邊反向、各跑到速度上限）。

    3400 steps/s（0.1195 m/s）、B 0.2344 m：0.61 × 1.02 ≈ 0.62 rad/s；上限改成 0.09 m/s 時約 0.47。
    邊走邊轉時這個上限**不變**：轉速優先、vx 讓路（`yaw_priority_vx`）。0.61 是原地轉量的，弧線沒量
    （一般比原地轉高），用它算上限偏保守。"""
    return eff * 2.0 * max_track_speed / track_width_m


def yaw_priority_vx(vx: float, kin_yaw: float, max_track_speed: float, track_width_m: float) -> float:
    """轉速優先、vx 讓路：把 vx 縮到「加上轉向後兩邊都不超速」的大小（ADR-0027 §2.4 C）。

    兩邊履帶速度＝vx ∓ kin_yaw × B/2，要 |vx| + |kin_yaw| × B/2 ≤ 上限。
    縮過之後 `drive.limit_pair` 就不會再把兩邊等比例縮小，轉速指令照實送出，內迴路的飽和判斷才準；
    縮過的 vx 照實回報（紀錄檔 `body_vx_cmd`、之後的 applied_cmd）。"""
    room = max(0.0, max_track_speed - abs(kin_yaw) * track_width_m / 2.0)
    return math.copysign(min(abs(vx), room), vx) if vx else 0.0


@dataclass(frozen=True)
class HeadingReading:
    t: float  # 呼叫端時鐘的時間（s）
    yaw: float  # 累積航向（rad，逆時針為正，不包）
    rate: float | None = None  # 航向變化率（rad/s），來源有的話
    sample_t: float | None = None  # `yaw` 對應的實際取樣時間（來源自己的時鐘；背景讀取的來源才有，ADR-0028 §5 第 2 項）


class HeadingSource(Protocol):
    """航向來源。`read` 讀不到時回傳 None，不丟例外；`describe` 給人看（印在開始前的說明）。"""

    def read(self, now: float) -> HeadingReading | None: ...

    def describe(self) -> str: ...


class GyroIntegrator:
    """把「讀一次 z 軸角速度」的函式包成航向來源：扣掉零點偏差後用梯形積分。

    `read_rate()` 回傳 rad/s（逆時針為正），讀不到回傳 None。`sign` 給裝反時用（−1）。
    兩次讀值間隔超過 `max_gap_s` 時，那一段不積分（寧可少算也不要亂猜）；看門狗會因為讀不到而停車。
    """

    def __init__(self, read_rate: Callable[[], float | None], *, bias: float = 0.0, sign: int = 1,
                 scale: float = 1.0, max_gap_s: float = 0.25, name: str = "陀螺儀 z 軸積分"):
        if sign not in (1, -1):
            raise ValueError("sign 只能是 +1 或 −1")
        self.read_rate = read_rate
        self.bias = bias
        self.scale = scale
        self.sign = sign
        self.max_gap_s = max_gap_s
        self.name = name
        self.yaw = 0.0
        self._last: tuple[float, float] | None = None  # (t, rate)
        self.skipped_gaps = 0

    def describe(self) -> str:
        return f"{self.name}（零點偏差 {self.bias:+.4f} rad/s 已扣除，比例係數 {self.scale:g}，正負號 {self.sign:+d}）"

    def set_bias(self, bias: float) -> None:
        """換零點偏差（`BiasTracker` 靜止時估的）；之後的讀值用新的扣。"""
        self.bias = float(bias)

    def raw_rate(self) -> float | None:
        r = self.read_rate()
        return None if r is None or not math.isfinite(r) else self.sign * float(r)

    def read(self, now: float) -> HeadingReading | None:
        r = self.raw_rate()
        if r is None:
            return None
        rate = self.scale * (r - self.bias)
        if self._last is not None:
            t0, r0 = self._last
            dt = now - t0
            if 0 < dt <= self.max_gap_s:
                self.yaw += 0.5 * (r0 + rate) * dt
            elif dt > self.max_gap_s:
                self.skipped_gaps += 1
        self._last = (now, rate)
        return HeadingReading(now, self.yaw, rate)


class BackgroundGyro:
    """在背景執行緒固定頻率讀 z 軸角速度並積分（A 線實驗腳本 imu_spin.py 的做法：sleep 0.02 s，實測約 46 Hz）。

    比在 20 Hz 控制迴圈裡讀再積分準（取樣快一倍多），而且讀 I2C 不拖慢控制迴圈。
    `read(now)` 給最新的累積航向；最新一筆比 `stale_s` 舊（執行緒卡住、I2C 一直失敗）就回傳 None，
    交給看門狗。`read_rate()` 丟例外也當成這一筆讀不到。
    """

    def __init__(self, read_rate: Callable[[], float | None], *, period_s: float = 0.02, stale_s: float = 0.1,
                 bias: float = 0.0, sign: int = 1, scale: float = 1.0, max_gap_s: float = 0.25,
                 clock: Callable[[], float] = time.monotonic,
                 name: str = "陀螺儀 z 軸積分（背景讀取）"):
        if sign not in (1, -1):
            raise ValueError("sign 只能是 +1 或 −1")
        self.read_rate = read_rate
        self.period_s, self.stale_s, self.max_gap_s = period_s, stale_s, max_gap_s
        self.bias, self.sign, self.scale, self.clock, self.name = bias, sign, scale, clock, name
        self.yaw = 0.0
        self.samples = 0
        self.errors = 0
        self.last_error = ""
        self._last: tuple[float, float] | None = None  # (t, 扣偏差後的 rate)
        self._raw: float | None = None
        #: 第幾段航向。晶片重新初始化後 +1（`new_epoch`）：之前記下的航向與零點偏差都不能再用
        self.epoch = 0
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def describe(self) -> str:
        return (f"{self.name}（零點偏差 {self.bias:+.4f} rad/s 已扣除，比例係數 {self.scale:g}，正負號 {self.sign:+d}，"
                f"每 {self.period_s:g} s 讀一次）")

    def set_bias(self, bias: float) -> None:
        """換零點偏差（`BiasTracker` 靜止時估的）；之後的讀值用新的扣，已經積分的航向不重算。"""
        with self._lock:
            self.bias = float(bias)

    def new_epoch(self) -> None:
        """航向斷過、接不回來（晶片重新初始化）：開始新的一段。

        `yaw` 的數字不歸零：歸零會讓拿兩次讀值相減算轉速的人（導航）看到一下很大的假轉動。中間真的轉了多少
        沒有人知道，所以拿舊讀值當基準的都要看 `epoch` 作廢；下一筆讀值不和舊的那一筆積分。"""
        with self._lock:
            self.epoch += 1
            self._last = self._raw = None

    def start(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, name="gyro", daemon=True)
            self._thread.start()

    def close(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=1.0)
            self._thread = None

    def sample_once(self) -> None:
        """讀一筆並積分（執行緒每個週期呼叫；測試可以直接呼叫）。"""
        try:
            r = self.read_rate()
        except Exception as exc:  # noqa: BLE001 I2C 讀取的錯誤種類很多，一律當成這一筆讀不到
            r = None
            self.last_error = f"{type(exc).__name__}: {exc}"
        t = self.clock()
        with self._lock:
            if r is None or not math.isfinite(r):
                self.errors += 1
                return
            raw = self.sign * float(r)
            rate = self.scale * (raw - self.bias)
            if self._last is not None:
                dt = t - self._last[0]
                if 0 < dt <= self.max_gap_s:
                    self.yaw += 0.5 * (self._last[1] + rate) * dt
            self._last = (t, rate)
            self._raw = raw
            self.samples += 1

    def _run(self) -> None:
        while not self._stop.is_set():
            self.sample_once()
            self._stop.wait(self.period_s)

    def _fresh(self) -> bool:
        return self._last is not None and self.clock() - self._last[0] <= self.stale_s

    def raw_rate(self) -> float | None:
        with self._lock:
            return self._raw if self._fresh() else None

    def read(self, now: float) -> HeadingReading | None:
        with self._lock:
            if not self._fresh():
                return None
            return HeadingReading(now, self.yaw, self._last[1], sample_t=self._last[0])


class AngleHeading:
    """把「讀一次絕對方位角」的函式（例如晶片融合的 heading，0～360° 或 −180～180°）包成累積航向。

    `read_angle()` 回傳 rad（逆時針為正），讀不到回傳 None。每次讀值跟上一次的差包到 ±π 之後累加，
    所以兩次讀值之間不能轉超過半圈（20 Hz 時就是 < 10π rad/s，履帶不可能）。
    """

    def __init__(self, read_angle: Callable[[], float | None], *, sign: int = 1, name: str = "融合方位角"):
        if sign not in (1, -1):
            raise ValueError("sign 只能是 +1 或 −1")
        self.read_angle = read_angle
        self.sign = sign
        self.name = name
        self.yaw = 0.0
        self._last: tuple[float, float] | None = None  # (t, angle)

    def describe(self) -> str:
        return f"{self.name}（正負號 {self.sign:+d}）"

    def read(self, now: float) -> HeadingReading | None:
        a = self.read_angle()
        if a is None or not math.isfinite(a):
            return None
        a = self.sign * float(a)
        rate = None
        if self._last is not None:
            t0, a0 = self._last
            d = (a - a0 + math.pi) % (2 * math.pi) - math.pi
            self.yaw += d
            if now > t0:
                rate = d / (now - t0)
        self._last = (now, a)
        return HeadingReading(now, self.yaw, rate)


def estimate_bias(samples: list[float], max_spread: float = 0.05) -> float:
    """靜止時的一串角速度讀值（rad/s）→ 零點偏差（平均）。讀值範圍超過 `max_spread` 表示車子在動，拒絕。"""
    vals = [s for s in samples if s is not None and math.isfinite(s)]
    if len(vals) < 5:
        raise ValueError(f"靜止讀值只有 {len(vals)} 筆，不夠估零點偏差（IMU 讀不到？）")
    spread = max(vals) - min(vals)
    if spread > max_spread:
        raise ValueError(f"靜止時角速度讀值差到 {spread:.3f} rad/s（> {max_spread}），車子可能在動，先放穩再試")
    return sum(vals) / len(vals)


class BiasTracker:
    """靜止時順便更新零點偏差（ADR-0027 §2.1：「靜止順便更新、出發不等」）。

    每個控制週期餵一筆**扣偏差前**的讀值（`raw_rate()`）和「這一拍是不是靜止」（兩顆回讀速度 0、
    指令 0、沒有在轉向；由呼叫端判斷）。連續 `window_s` 秒都靜止、每筆 |讀值| ≤ `max_abs`、
    讀值範圍 ≤ `max_spread`，就用這一段的平均當新的零點偏差，然後重新開始下一段（靜止多久就更新多久）。
    任何一筆不符合就把這一段丟掉重來。

    `ready`：開機後估過至少一次。呼叫端用它擋「開機後第一次出發」；之後出發不等。
    頭在動（點頭、轉頭）會讓車身微晃：範圍門檻會把那一段丟掉，但小幅晃動可能讓偏差估偏，
    實機要量（A 線，整合線 2026-12-19 列進量測）。
    """

    def __init__(self, window_s: float = BIAS_WINDOW_S, max_abs: float = BIAS_MAX_ABS,
                 max_spread: float = BIAS_MAX_SPREAD, min_samples: int = BIAS_MIN_SAMPLES):
        self.window_s, self.max_abs, self.max_spread, self.min_samples = window_s, max_abs, max_spread, min_samples
        self.bias: float | None = None
        self.updated_at: float | None = None
        self.updates = 0
        self._win: list[float] = []
        self._win_t0: float | None = None

    @property
    def ready(self) -> bool:
        return self.bias is not None

    def _restart(self, raw: float | None = None, now: float | None = None) -> None:
        self._win = [] if raw is None else [raw]
        self._win_t0 = None if raw is None else now

    def feed(self, raw: float | None, still: bool, now: float) -> float | None:
        """回傳新的零點偏差（這一拍剛估完一段）；沒有就回 None。"""
        if raw is None or not math.isfinite(raw) or not still or abs(raw) > self.max_abs:
            self._restart()
            return None
        if self._win_t0 is None:
            self._restart(raw, now)
            return None
        self._win.append(raw)
        if max(self._win) - min(self._win) > self.max_spread:
            self._restart(raw, now)
            return None
        if now - self._win_t0 >= self.window_s - 1e-9 and len(self._win) >= self.min_samples:
            self.bias = sum(self._win) / len(self._win)
            self.updated_at = now
            self.updates += 1
            self._restart()
            return self.bias
        return None


class HeadingWatchdog:
    """超過 `timeout_s` 沒有新的航向讀值就回報錯誤（呼叫端照減速斜坡停車）。"""

    def __init__(self, timeout_s: float = IMU_TIMEOUT_S):
        self.timeout_s = timeout_s
        self.last_ok: float | None = None
        self.started: float | None = None
        self.misses = 0

    def feed(self, reading: HeadingReading | None, now: float) -> str | None:
        if self.started is None:
            self.started = now
        if reading is not None:
            self.last_ok = now
            return None
        self.misses += 1
        since = now - (self.last_ok if self.last_ok is not None else self.started)
        if since > self.timeout_s + 1e-9:
            return f"IMU 超過 {self.timeout_s:g} s 讀不到航向（{since:.2f} s）"
        return None


class PlausibilityCheck:
    """鏈輪估的轉速明顯不是 0，陀螺儀卻持續幾乎沒動或方向相反 → 回報錯誤。

    擋的是「陀螺儀卡住、讀到 0、或正負號設錯」：那時轉到角度會一直轉、保持航向會越修越偏。
    打滑只會讓陀螺儀比鏈輪小，不會反向，所以門檻放在「比鏈輪估的 20 % 還小或反向，持續 1 s」。
    """

    def __init__(self, min_expected: float = PLAUSIBLE_MIN_EXPECTED, min_ratio: float = PLAUSIBLE_MIN_RATIO,
                 window_s: float = PLAUSIBLE_WINDOW_S):
        self.min_expected = min_expected
        self.min_ratio = min_ratio
        self.window_s = window_s
        self._bad_since: float | None = None

    def feed(self, expected_rate: float | None, measured_rate: float | None, now: float) -> str | None:
        if expected_rate is None or measured_rate is None or abs(expected_rate) < self.min_expected:
            self._bad_since = None
            return None
        ratio = measured_rate / expected_rate  # 負的＝方向相反
        if ratio >= self.min_ratio:
            self._bad_since = None
            return None
        if self._bad_since is None:
            self._bad_since = now
        if now - self._bad_since >= self.window_s - 1e-9:
            what = "方向相反" if ratio < 0 else f"只有 {ratio * 100:.0f} %"
            return (f"陀螺儀和鏈輪對不上 {now - self._bad_since:.1f} s：鏈輪估 {expected_rate:+.2f} rad/s，"
                    f"陀螺儀 {measured_rate:+.2f} rad/s（{what}）。可能是陀螺儀卡住或正負號設錯")
        return None


@dataclass
class RateOutput:
    kin_rate: float  # 給差速運動學的轉速指令（rad/s）
    applied: float  # 限幅後的車身轉速指令（rad/s）：applied_cmd 要回報的是這個，不是鏈輪速度
    saturated: bool  # 運動學轉速已經到上限，或車身指令被做得到的上限夾住


class YawRateTracker:
    """轉速追蹤內迴路：用陀螺儀把車身實際轉速追到指令（PI，前饋＝指令本身）。

    - 車身指令先夾到 `max_body_rate`（做得到的最大轉速，`achievable_yaw_rate`）。
    - 輸出夾到 `max_kin_rate`（運動學上限）。輸出已經頂到上限、誤差還往同一邊推時**不積分**
      （防止積分累積過頭；指令一降下來就不會過衝）。
    - 指令是 0：輸出 0、清掉積分（停就是停，不用內迴路去修殘餘的轉速）。
    - 這一拍沒有陀螺儀讀值：維持積分、不更新（讀不到多久要停車由看門狗決定）。
    - `limited`：上一拍實際送出的速度被夾住或還在加速斜坡上（呼叫端從 `DriveOutput` 判斷）。
      這時實際轉速追不上不是比例不夠，往同一邊推的誤差**不積分**。
    - `measured` 要用「這個控制週期的平均轉速」（Δ航向 ÷ Δt），不要用最後一筆瞬時值（ADR-0027 §2.4 E）。
    """

    def __init__(self, max_body_rate: float, max_kin_rate: float, kp: float = RATE_KP, ki: float = RATE_KI):
        if not 0 < max_body_rate <= max_kin_rate:
            raise ValueError("要 0 < 做得到的最大轉速 ≤ 運動學上限")
        self.max_body = max_body_rate
        self.max_kin = max_kin_rate
        self.kp, self.ki = kp, ki
        self.integral = 0.0
        self._last_t: float | None = None

    def reset(self) -> None:
        self.integral = 0.0
        self._last_t = None

    def update(self, desired: float, measured: float | None, now: float, limited: bool = False) -> RateOutput:
        applied = max(-self.max_body, min(self.max_body, desired))
        clipped = applied != desired
        if applied == 0.0:
            self.reset()
            return RateOutput(0.0, 0.0, clipped)
        dt = 0.0 if self._last_t is None else max(0.0, min(now - self._last_t, 0.1))
        self._last_t = now
        if measured is None:
            u = applied + self.integral
        else:
            e = applied - measured
            u = applied + self.kp * e + self.integral
            pushing_out = (abs(u) >= self.max_kin or limited) and (e > 0) == (u > 0)
            if not pushing_out:
                self.integral += self.ki * e * dt
                self.integral = max(-self.max_kin, min(self.max_kin, self.integral))
            u = applied + self.kp * e + self.integral
        sat = abs(u) >= self.max_kin
        u = max(-self.max_kin, min(self.max_kin, u))
        return RateOutput(u, applied, sat or clipped)


@dataclass
class HeadingCommand:
    vx: float
    yaw_rate: float
    done: bool = False
    fault: str | None = None


@dataclass
class TurnConfig:
    max_rate: float = TURN_MAX_RATE
    min_rate: float = TURN_MIN_RATE
    slow_zone: float = TURN_SLOW_ZONE
    tolerance: float = TURN_TOLERANCE
    timeout_s: float = TURN_TIMEOUT_S

    def __post_init__(self):
        if not 0 < self.min_rate <= self.max_rate:
            raise ValueError("要 0 < 最低轉速 ≤ 最高轉速")
        if self.tolerance <= 0 or self.slow_zone <= self.tolerance:
            raise ValueError("要 0 < 容許誤差 < 減速區")
        if self.timeout_s <= 0:
            raise ValueError("逾時要大於 0")


class TurnToAngle:
    """原地轉 `angle`（rad，逆時針為正）。以第一次讀到的航向為起點。

    轉速：剩超過減速區用最高轉速，減速區裡線性降到最低轉速；剩 ≤ 容許誤差，或已經轉過頭，就停。
    轉過頭不往回修（避免來回振盪），結果照實回報最後的誤差。
    """

    def __init__(self, angle: float, cfg: TurnConfig | None = None):
        self.angle = float(angle)
        self.cfg = cfg or TurnConfig()
        self.start_yaw: float | None = None
        self.start_t: float | None = None
        self.turned = 0.0
        self.done = False  # 到了（在容許範圍內或轉過頭）

    def remaining(self) -> float:
        return self.angle - self.turned

    def speed_for(self, remaining: float) -> float:
        c = self.cfg
        mag = abs(remaining)
        if mag >= c.slow_zone:
            rate = c.max_rate
        else:
            k = (mag - c.tolerance) / (c.slow_zone - c.tolerance)
            rate = c.min_rate + max(0.0, k) * (c.max_rate - c.min_rate)
        return math.copysign(rate, remaining)

    def update(self, reading: HeadingReading | None, now: float) -> HeadingCommand:
        if self.start_t is None:
            self.start_t = now
        if reading is None:  # 讀不到：這一拍維持停在原地的指令；停不停車由看門狗決定
            return HeadingCommand(0.0, 0.0)
        if self.start_yaw is None:
            self.start_yaw = reading.yaw
        self.turned = reading.yaw - self.start_yaw
        rem = self.remaining()
        if abs(rem) <= self.cfg.tolerance or (self.angle != 0 and rem * self.angle < 0):
            self.done = True
            return HeadingCommand(0.0, 0.0, done=True)
        if now - self.start_t > self.cfg.timeout_s:
            return HeadingCommand(0.0, 0.0, fault=f"轉向超過 {self.cfg.timeout_s:g} s 還沒到（剩 {rem / DEG:+.1f}°）")
        return HeadingCommand(0.0, self.speed_for(rem))


@dataclass
class HoldConfig:
    kp: float = HOLD_KP
    max_correction: float = HOLD_MAX_CORRECTION
    max_error: float = HOLD_MAX_ERROR

    def __post_init__(self):
        if self.kp < 0 or self.max_correction < 0 or self.max_error <= 0:
            raise ValueError("kp、修正上限不能是負的，最大誤差要大於 0")


class HoldHeading:
    """以 `vx` 前進（或後退），用比例控制把航向保持在起點（第一次讀到的航向＋`offset`）。"""

    def __init__(self, vx: float, offset: float = 0.0, cfg: HoldConfig | None = None):
        self.vx = float(vx)
        self.offset = float(offset)
        self.cfg = cfg or HoldConfig()
        self.target: float | None = None
        self.error = 0.0
        self.max_abs_error = 0.0

    def update(self, reading: HeadingReading | None, now: float) -> HeadingCommand:
        if reading is None:  # 讀不到：先不修正，維持直行；停不停車由看門狗決定
            return HeadingCommand(self.vx, 0.0)
        if self.target is None:
            self.target = reading.yaw + self.offset
        self.error = self.target - reading.yaw
        self.max_abs_error = max(self.max_abs_error, abs(self.error))
        if abs(self.error) > self.cfg.max_error:
            return HeadingCommand(0.0, 0.0, fault=f"航向偏了 {self.error / DEG:+.1f}°（> {self.cfg.max_error / DEG:.0f}°），停車")
        c = self.cfg.max_correction
        return HeadingCommand(self.vx, max(-c, min(c, self.cfg.kp * self.error)))


def turn_timeout_s(deg: float) -> float:
    """轉到角度的總時限（A 線實驗腳本的算法）：max(30, |角度| ÷ 360 × 30 + 10) 秒；720° 是 70 s。"""
    return max(TURN_TIMEOUT_S, abs(deg) / 360.0 * 30.0 + 10.0)


class TurnSession:
    """一段「轉到角度」：`TurnToAngle`＋turn_id＋心跳＋結果（控制台按鈕、duckd 的 drive-turn）。

    - `deg`：相對於開始時的航向，正值左轉（逆時針），和 yaw 同號；|deg| ≤ 720。0 立刻 reached。
    - 心跳：同一個 turn_id 再送一次就延長 `duration_s`；過期就結束（heartbeat_lost），呼叫端照斜坡停。
    - 結果只會設一次：reached／cancelled／heartbeat_lost／imu_lost／safety／timeout／preempted（`TURN_RESULTS`；
      preempted＝優先序高的來源接手，duckd 的開車擁有權，ADR-0028 §2.3）。
    - `update` 回傳這一拍要的**車身轉速**（rad/s），交給內迴路；結束了回 0。
    """

    def __init__(self, turn_id: str, deg: float, now: float, *, duration_s: float = TURN_HEARTBEAT_S,
                 max_rate: float = TURN_MAX_RATE):
        if not isinstance(turn_id, str) or not turn_id.strip():
            raise ValueError("turn_id 要是非空字串")
        if not isinstance(deg, (int, float)) or not math.isfinite(deg) or abs(deg) > TURN_MAX_DEG:
            raise ValueError(f"deg 要是數字，|deg| ≤ {TURN_MAX_DEG:g}")
        if not 0 < duration_s <= 3.0:
            raise ValueError("duration_s 要在 0～3 秒")
        if not max_rate > 0:
            raise ValueError("max_rate 要大於 0")
        self.turn_id = turn_id
        self.deg = float(deg)
        self.started = now
        self.duration_s = float(duration_s)
        self.heartbeat_until = now + self.duration_s
        cfg = TurnConfig(max_rate=max_rate, min_rate=min(TURN_MIN_RATE, max_rate), timeout_s=turn_timeout_s(deg))
        self.ctl = TurnToAngle(self.deg * DEG, cfg)
        self.result: str | None = None
        self.detail = ""
        self.ended_at: float | None = None
        if self.deg == 0.0:
            self.finish("reached", now)

    @property
    def active(self) -> bool:
        return self.result is None

    def heartbeat(self, now: float, duration_s: float | None = None) -> None:
        if self.active:
            if duration_s is not None:
                if not 0 < duration_s <= 3.0:
                    raise ValueError("duration_s 要在 0～3 秒")
                self.duration_s = float(duration_s)
            self.heartbeat_until = now + self.duration_s

    def finish(self, result: str, now: float, detail: str = "") -> None:
        if result not in TURN_RESULTS:
            raise ValueError(f"不認得的結果 {result!r}")
        if self.result is None:
            self.result, self.detail, self.ended_at = result, detail, now

    def update(self, reading: HeadingReading | None, now: float) -> float:
        if not self.active:
            return 0.0
        if now > self.heartbeat_until + 1e-9:
            self.finish("heartbeat_lost", now, f"超過 {self.duration_s:g} s 沒有收到心跳")
            return 0.0
        cmd = self.ctl.update(reading, now)
        if cmd.done:
            self.finish("reached", now)
            return 0.0
        if cmd.fault:
            self.finish("timeout", now, cmd.fault)
            return 0.0
        return cmd.yaw_rate

    def snapshot(self) -> dict:
        turned = self.ctl.turned / DEG
        return {"active": self.active, "turn_id": self.turn_id, "target_deg": round(self.deg, 2),
                "turned_deg": round(turned, 2), "remaining_deg": round(self.deg - turned, 2),
                "result": self.result, "detail": self.detail,
                "timeout_s": round(self.ctl.cfg.timeout_s, 1), "max_rate": round(self.ctl.cfg.max_rate, 3)}
