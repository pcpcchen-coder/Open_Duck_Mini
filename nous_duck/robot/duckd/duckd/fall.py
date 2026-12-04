"""跌倒偵測（走路前提第 7 項；ADR-0009 §2.7、ADR-0022 §2.5）。純計算，輸入是機身座標的 IMU 讀值。

驗證層級：**單元測試（合成資料）**。實機沒有跌倒過，門檻是初始值。

輸入（機身座標：x 往前、y 往左、z 往上；上游 `Imu.last_imu_data`，經 `imu_mount` 修正軸向）：
- `accel`：m/s²，三軸。
- `gyro`：rad/s，三軸。
- `feet`：（左, 右）足底開關，踩下＝True。

判斷，以及每一項依賴什麼：

| 判斷 | 怎麼算 | 依賴 | 可信度（2026-12-04） |
|---|---|---|---|
| `tilt_deg`：機身和重力的夾角 | `acos(az / |a|)` | 加速度計的 **z 軸方向**（機身直立時 z 朝上） | 2026-11-28 傾斜測試確認重力方向正確 → **可以用** |
| `fallen`：傾角 > 45° 持續 0.2 s | 只用 `tilt_deg` | 同上 | 可以用（門檻是初始值，ADR-0009 §2.7） |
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
    rel_tilt_deg: float | None = None  # 相對 baseline（剛站好時）的傾角變化；只依賴加速度計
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
        self.baseline = None
        self._rel_since: float | None = None

    def set_baseline(self, accel) -> bool:
        """「剛站好」時的加速度（例如每次 resume 前）。之後的相對傾角都跟它比。"""
        if accel is None or tilt_deg(accel) is None:
            return False
        self.baseline = tuple(float(v) for v in accel)
        self._rel_since = None
        self.state.rel_over = False
        return True

    def update(self, now: float, accel=None, gyro=None) -> FallState:
        s = self.state
        t = tilt_deg(accel) if accel is not None else None
        s.tilt_deg = None if t is None else round(t, 1)
        rel = angle_between(accel, self.baseline) if (accel is not None and self.baseline is not None) else None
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
        return was

    def pop_events(self) -> list:
        ev, self.state.events = self.state.events, []
        return ev
