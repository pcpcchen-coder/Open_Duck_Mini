"""跌倒偵測（走路前提第 7 項；ADR-0009 §2.7、ADR-0022 §2.5）。純計算，輸入是機身座標的 IMU 讀值。

驗證層級：**單元測試（合成資料）**。實機沒有跌倒過，門檻是初始值。相對傾角的互補濾波（2026-12-05）另有 C 線模擬（PR #160），**還沒在實機跑過**。

輸入（機身座標：x 往前、y 往左、z 往上；上游 `Imu.last_imu_data`，經 `imu_mount` 修正軸向）：
- `accel`：m/s²，三軸。
- `gyro`：rad/s，三軸。
- `feet`：（左, 右）足底開關，踩下＝True。

判斷，以及每一項依賴什麼：

| 判斷 | 怎麼算 | 依賴 | 可信度（2026-12-04） |
|---|---|---|---|
| `tilt_deg`：機身和重力的夾角 | `acos(az / |a|)` | 加速度計的 **z 軸方向**（機身直立時 z 朝上） | 2026-11-28 傾斜測試確認重力方向正確 → **可以用** |
| `fallen`：傾角 > 45° 持續 0.2 s | 只用 `tilt_deg` | 同上 | 可以用（門檻是初始值，ADR-0009 §2.7） |
| `rel_tilt_deg`：相對「剛站好時」的傾角變化（走路時停下用） | **互補濾波**：陀螺儀轉 g，再用加速度慢慢修正（時間常數 0.5 s；`||a|−g| ≥ 25%` 的那一筆不修正） | 陀螺儀的單位與軸向（2026-12-05 週末第 1 項已確認）、加速度計 | 2026-12-05 實機：只用加速度計時，原地轉的第一步被落地衝擊算成 28.5°（C 線模擬真值 ≤ 4.6°），所以改成互補濾波（C 線 PR #160，`validation/tilt-replay-sim-2026-12-05.md`）。舊算法保留在 `rel_tilt_raw_deg` 只回報 |
| `direction`：往前／後／左／右倒 | 加速度計 x、y 的正負 | 加速度計 **x、y 的正負號**（軸向修正後） | 傾斜測試只做過一次，推出軸向；**週末第 1 項（`tools/gyro_direction_check.py`）一起確認**之前只當參考，不拿來做決定 |
| `falling`：快倒了的預警 | 角速度的**大小** `|ω|` > 2.5 rad/s 且傾角 > 25° | 陀螺儀的**單位與量級**（不依賴正負號與軸向：大小在旋轉下不變） | 陀螺儀沒在實機看過讀值；**週末第 1 項之前不能信**，所以只回報、不觸發任何動作 |

陀螺儀正負號錯的話，真正受影響的是**上游的步態策略本身**（它的觀測值包含陀螺儀），不是這裡：走路前一定要先做週末第 1 項。
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

FALL_TILT_DEG = 45.0  # ADR-0009 §2.7
FALL_HOLD_S = 0.2
FALLING_RATE = 2.5  # rad/s（約 143°/s），初始值
FALLING_TILT_DEG = 25.0
#: 相對「剛站好時」的傾角變化超過這個值、持續 REL_HOLD_S → 停下（不是跌倒）。C 線 2026-12-04 模擬推的初值
#: （walk-weekend-sim-2026-12-04.md §6：模型站著本來就有 roll −5.1°，所以要用相對值；走路時最大約 6°）
REL_STOP_DEG = 15.0
#: 現場可以收緊到這個範圍（walk-start --tilt-stop-deg）；只能比預設嚴，不能放寬
REL_STOP_RANGE = (5.0, 15.0)
REL_HOLD_S = 0.2
#: 互補濾波（C 線 2026-12-05，PR #160）：時間常數、加速度可信的範圍（|a| 和 g 差不到這個比例才拿來修正）
COMP_TAU_S = 0.5
COMP_GATE = 0.25
G = 9.81
#: 兩筆 IMU 之間隔超過這麼久（例如暫停過）：不積分陀螺儀，直接用加速度重新對齊
COMP_MAX_DT_S = 0.1
#: 基準取靜止的幾筆平均：|ω| 小於這個值、加速度可信的前 BASE_N 筆。
#: 等了 BASE_WAIT 筆還湊不滿：改用互補濾波當下的重力方向當基準，並標記 `baseline_fallback`（不拿擺動中某一筆當基準）
BASE_N = 5
BASE_MAX_RATE = 0.3
BASE_WAIT = 15
#: 每次重新取基準時，先丟掉這麼多筆「新」讀值：上游 imu_queue 是 maxsize=1，暫停時佇列裡留一筆、worker 卡在 put
#: 另一筆，兩筆都是上次停下那一刻讀的（整合線 2026-12-05 審 PR #161 指出）。丟掉之後下一筆隔了很久，濾波會直接對齊加速度
BASE_SKIP = 2


def angle_between(a, b) -> float | None:
    try:
        ax, ay, az = (float(v) for v in a)
        bx, by, bz = (float(v) for v in b)
    except (TypeError, ValueError):
        return None
    na, nb = math.sqrt(ax * ax + ay * ay + az * az), math.sqrt(bx * bx + by * by + bz * bz)
    if na < 1e-6 or nb < 1e-6:
        return None
    c = (ax * bx + ay * by + az * bz) / (na * nb)
    return math.degrees(math.acos(max(-1.0, min(1.0, c))))


def _vec(v) -> tuple | None:
    try:
        x, y, z = (float(c) for c in v)
    except (TypeError, ValueError):
        return None
    return (x, y, z) if all(math.isfinite(c) for c in (x, y, z)) else None


def _unit(v) -> tuple | None:
    n = math.sqrt(sum(c * c for c in v))
    if n < 1e-9 or not math.isfinite(n):
        return None
    return tuple(c / n for c in v)


def _trusted(a) -> bool:
    """加速度的大小和 g 差不到 COMP_GATE：沒有明顯的落地衝擊或加減速，可以拿來修正重力方向。"""
    n = math.sqrt(sum(c * c for c in a))
    return abs(n - G) < COMP_GATE * G


def tilt_deg(accel) -> float | None:
    try:
        ax, ay, az = (float(v) for v in accel)
    except (TypeError, ValueError):
        return None
    n = math.sqrt(ax * ax + ay * ay + az * az)
    if n < 1e-6 or not math.isfinite(n):
        return None
    return math.degrees(math.acos(max(-1.0, min(1.0, az / n))))


def direction(accel) -> str | None:
    """往哪邊倒（參考用；依賴 x、y 的正負號，週末第 1 項確認前不拿來做決定）。

    BNO055 靜止時在朝上的軸讀到 +9.8（量到的是支撐力）。機身往前倒 θ 時，機身 x 軸（往前）往下轉，
    讀值 ax ≈ −g·sinθ < 0；往左倒時 ay ≈ −g·sinφ < 0。所以 ax < 0＝往前、ax > 0＝往後、ay < 0＝往左、ay > 0＝往右。"""
    try:
        ax, ay, _ = (float(v) for v in accel)
    except (TypeError, ValueError):
        return None
    if max(abs(ax), abs(ay)) < 1.0:
        return None
    if abs(ax) >= abs(ay):
        return "back" if ax > 0 else "forward"
    return "right" if ay > 0 else "left"


@dataclass
class FallState:
    tilt_deg: float | None = None
    rate: float | None = None  # |ω|，rad/s
    falling: bool = False
    fallen: bool = False
    direction: str | None = None
    since: float | None = None
    rel_tilt_deg: float | None = None  # 相對 baseline（剛站好時）的傾角變化；互補濾波（停下用這個）
    rel_tilt_raw_deg: float | None = None  # 同上，只用加速度計（2026-12-05 以前的算法；只回報，對照用）
    baseline_ready: bool = False  # False＝基準還沒建立：rel_tilt_deg 是 null，相對傾角保護還沒作用（45° 跌倒照樣判斷）
    baseline_fallback: bool = False  # 湊不到靜止的讀值，改用濾波當下的重力方向當基準
    rel_over: bool = False  # 相對變化 > REL_STOP_DEG 持續 REL_HOLD_S
    events: list = field(default_factory=list)


class FallDetector:
    """每圈呼叫 `update()`。`fallen` 一旦成立就鎖住，要 `reset()`（本機人工復位，ADR-0009 §2.7）。"""

    def __init__(self, tilt_limit: float = FALL_TILT_DEG, hold_s: float = FALL_HOLD_S,
                 falling_rate: float = FALLING_RATE, falling_tilt: float = FALLING_TILT_DEG,
                 rel_stop_deg: float = REL_STOP_DEG):
        self.tilt_limit, self.hold_s = tilt_limit, hold_s
        self.falling_rate, self.falling_tilt = falling_rate, falling_tilt
        lo, hi = REL_STOP_RANGE
        self.rel_stop_deg = min(max(float(rel_stop_deg), lo), hi)  # 只能收緊：超出範圍就夾回去
        self.state = FallState()
        self._over_since: float | None = None
        self.baseline = None  # 基準時的加速度（平均過）；舊算法直接跟它比
        self._g0: tuple | None = None  # 基準時的重力方向（單位向量）
        self._g: tuple | None = None  # 互補濾波估的重力方向（機身座標，單位向量）
        self._last_t: float | None = None
        self._base_pending = True
        self._base_samples: list = []
        self._base_seen = 0
        self._skip = 0  # 剛建立：還沒有「暫停前」的讀值，不用丟
        self._rel_since: float | None = None

    def set_baseline(self, accel) -> bool:
        """直接指定「剛站好」時的加速度。之後的相對傾角都跟它比。"""
        if accel is None or tilt_deg(accel) is None:
            return False
        self.baseline = tuple(float(v) for v in accel)
        self._g0 = _unit(self.baseline)
        self._g = self._g0
        self._base_pending, self._base_samples, self._base_seen, self._skip = False, [], 0, 0
        self._rel_since = None
        self.state.rel_over = False
        self.state.baseline_ready = True
        return True

    def begin_baseline(self, skip: int = BASE_SKIP) -> None:
        """從接下來的 IMU 讀值重新取基準（例如每次 resume）：靜止、加速度可信的前 BASE_N 筆平均。"""
        self._base_pending, self._base_samples, self._base_seen = True, [], 0
        self._skip = max(0, int(skip))
        self._rel_since = None
        self.state.rel_over = False
        self.state.rel_tilt_deg = self.state.rel_tilt_raw_deg = None
        self.state.baseline_ready = self.state.baseline_fallback = False

    def _collect_baseline(self, a, rate) -> None:
        self._base_seen += 1
        if _trusted(a) and (rate is None or rate < BASE_MAX_RATE):
            self._base_samples.append(a)
        if len(self._base_samples) >= BASE_N:
            n = len(self._base_samples)
            avg = tuple(sum(v[i] for v in self._base_samples) / n for i in range(3))
            self.set_baseline(avg)
        elif self._base_seen >= BASE_WAIT:
            still = len(self._base_samples)
            g = self._g if self._g is not None else _unit(a)
            gx, gy, gz = g
            self.set_baseline((gx * G, gy * G, gz * G))
            self._g = g
            self.state.baseline_fallback = True
            self.state.events.append(("baseline_fallback", {"still_samples": still}))

    def _filter(self, now: float, a, gyro) -> None:
        """互補濾波一步：g ← g − (ω×g)·dt；加速度可信就 g ← (1−k)·g + k·a/|a|，k = dt/(τ+dt)；再正規化。"""
        dt = None if self._last_t is None else now - self._last_t
        self._last_t = now
        if self._g is None or dt is None or dt <= 0 or dt > COMP_MAX_DT_S:
            if _trusted(a):
                self._g = _unit(a)  # 第一筆或中間斷過：直接對齊加速度
            return
        gx, gy, gz = self._g
        if gyro is not None:
            wx, wy, wz = gyro
            cx, cy, cz = wy * gz - wz * gy, wz * gx - wx * gz, wx * gy - wy * gx
            gx, gy, gz = gx - cx * dt, gy - cy * dt, gz - cz * dt
        if _trusted(a):
            k = dt / (COMP_TAU_S + dt)
            ux, uy, uz = _unit(a)
            gx, gy, gz = (1 - k) * gx + k * ux, (1 - k) * gy + k * uy, (1 - k) * gz + k * uz
        self._g = _unit((gx, gy, gz)) or self._g

    def update(self, now: float, accel=None, gyro=None, fresh: bool = True) -> FallState:
        """`fresh`＝這是一筆新的 IMU 讀值。上游暫停時 IMU 不更新，同一筆不要重複餵進濾波。"""
        s = self.state
        t = tilt_deg(accel) if accel is not None else None
        s.tilt_deg = None if t is None else round(t, 1)
        a = _vec(accel)
        w = _vec(gyro)
        rate_now = None if w is None else math.sqrt(sum(v * v for v in w))
        if fresh and a is not None and t is not None and self._skip > 0:
            self._skip -= 1  # 重新取基準後的前幾筆可能是暫停前的舊讀值：不進濾波、不進基準
            fresh = False
        if fresh and a is not None and t is not None:
            self._filter(now, a, w)
            if self._base_pending:
                self._collect_baseline(a, rate_now)
        if self.baseline is not None and not self._base_pending:
            raw = angle_between(accel, self.baseline) if accel is not None else None
            s.rel_tilt_raw_deg = None if raw is None else round(raw, 1)
            rel = angle_between(self._g, self._g0) if self._g is not None else None
        else:
            rel = None
        s.rel_tilt_deg = None if rel is None else round(rel, 1)
        if rel is not None and rel > self.rel_stop_deg:
            if self._rel_since is None:
                self._rel_since = now
            elif now - self._rel_since >= REL_HOLD_S and not s.rel_over:
                s.rel_over = True
                s.events.append(("tilt_stop", {"rel_tilt_deg": s.rel_tilt_deg}))
        else:
            self._rel_since = None
            s.rel_over = False
        rate = None
        if gyro is not None:
            try:
                gx, gy, gz = (float(v) for v in gyro)
                rate = math.sqrt(gx * gx + gy * gy + gz * gz)
                if not math.isfinite(rate):
                    rate = None
            except (TypeError, ValueError):
                rate = None
        s.rate = None if rate is None else round(rate, 2)
        was_falling = s.falling
        s.falling = bool(rate is not None and t is not None and rate > self.falling_rate and t > self.falling_tilt)
        if s.falling and not was_falling:
            s.events.append(("falling", {"tilt_deg": s.tilt_deg, "rate": s.rate}))
        if s.fallen or t is None:
            return s
        if t > self.tilt_limit:
            if self._over_since is None:
                self._over_since = now
            elif now - self._over_since >= self.hold_s:
                s.fallen, s.since = True, now
                s.direction = direction(accel)
                s.events.append(("fallen", {"tilt_deg": s.tilt_deg, "direction": s.direction}))
        else:
            self._over_since = None
        return s

    def reset(self) -> bool:
        was = self.state.fallen
        self.state = FallState()
        self._over_since = self._rel_since = None
        self._g = self._last_t = None
        self.begin_baseline()
        return was

    def pop_events(self) -> list:
        ev, self.state.events = self.state.events, []
        return ev
