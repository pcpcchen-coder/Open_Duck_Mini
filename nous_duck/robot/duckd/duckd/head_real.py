"""頭部實機後端：預設只操作頭頸 4 顆舵機（ID 30–33），沿用舵機控制台的控制核心。

`legs=True`（duckd `--legs`，ADR-0020 草案）時白名單再加上腿部 10 顆，給原地蹲低／起立用：
接手頭部時**不碰腿的扭力**；要另外 `engage_legs()` 才會把沒出力的腿開扭力（先寫目前位置，不跳）、
開始送腿部目標。釋放時腿的扭力**不關**（站著時關掉會往前倒），只是不再送目標。
注意：`legs=True` 時 Controller 管 14 顆，緊急停止（包含過熱、低電壓的自動停止）會讓 14 顆都放鬆。

- 重用 `servo_console.controller.Controller`（限速、開扭力不跳、溫度電壓保護、讀取失敗處理）與
  `servo_console.bus.FeetechBus`，**不改它們**：Controller 只拿到 4 個頭部關節，所以它的
  「全部」（包含緊急停止關扭力）就只是這 4 顆。
- `HeadOnlyBus` 再包一層：任何讀寫只要帶到白名單以外的 ID（腿是 10–14、20–24）就丟例外，
  不會送到匯流排。就算上層程式寫錯，也不會對腿部舵機寫入任何東西（tests/test_head_real.py）。
- 接手前檢查序列埠有沒有被別的程式開著（舵機控制台、上游腳本）；有就不搶。
- 釋放時把頭部 4 顆的扭力恢復成接手前的狀態。腿的扭力從頭到尾不碰。
"""
from __future__ import annotations

import logging
import math
import tempfile
from pathlib import Path
from typing import Callable

from ._paths import ensure_sibling_packages
from .body import BodyReading, EngageError
from .limits import (
    HEAD_JOINTS,
    HEAD_SERVO_IDS,
    LEG_JOINTS,
    LEG_SERVO_ID_BY_NAME,
    LEG_SERVO_IDS,
    ROBOT_XML_LEG_RANGE,
    ROBOT_XML_MARGIN_RAD,
    TEMP_REFUSE_C,
    rest_range,
    VOLT_REFUSE_V,
    Limits,
)

ensure_sibling_packages()
from servo_console.bus import BusError  # noqa: E402
from servo_console.body_profile import legs_present, legs_present_message  # noqa: E402
from servo_console.controller import SPEED_CHOICES_DEG, CommandError, Controller, scan_port_users  # noqa: E402

log = logging.getLogger("duckd.head_real")
from servo_console.joints import JointInfo  # noqa: E402

HEAD_IDS: frozenset[int] = frozenset(HEAD_SERVO_IDS.values())
assert not HEAD_IDS & LEG_SERVO_IDS

ZH = {"neck_pitch": "脖子・俯仰", "head_pitch": "頭・俯仰", "head_yaw": "頭・左右轉", "head_roll": "頭・側傾"}
LEG_ZH = {
    "left_hip_yaw": "左髖・左右轉", "left_hip_roll": "左髖・側擺", "left_hip_pitch": "左髖・前後擺", "left_knee": "左膝",
    "left_ankle": "左踝", "right_hip_yaw": "右髖・左右轉", "right_hip_roll": "右髖・側擺", "right_hip_pitch": "右髖・前後擺",
    "right_knee": "右膝", "right_ankle": "右踝",
}


class LegAccessBlocked(BusError):
    """有程式想透過頭部後端碰白名單以外的舵機。"""


class HeadOnlyBus:
    """匯流排的白名單包裝：預設只放行 ID 30–33；`allowed` 可以加上腿（`--legs`）。"""

    def __init__(self, inner, allowed: frozenset[int] = HEAD_IDS, passive: frozenset[int] = frozenset(),
                 drive: frozenset[int] = frozenset(), probe: frozenset[int] = frozenset()):
        self._inner = inner
        self.allowed = frozenset(allowed)
        #: 拆腿版不該在線上的 ID（拆掉的腿；設定說沒接線的髖也算）：只能 ping（確認它們真的不在），其他一律擋
        self.probe = frozenset(probe) - self.allowed
        #: 拆腿版的履帶驅動（ID 40、41，輪模式）：只能用輪模式的讀寫（read_mode、read_drive_fast、write_speeds）、
        #: 讀狀態、開關扭力；不能寫目標位置
        self.drive = frozenset(drive) - self.allowed
        #: 拆腿版鎖定關扭力的舵機（ID 10、11、20、21）：只能讀、只能關扭力；寫目標、開扭力都擋
        self.passive = frozenset(passive) - self.allowed
        self.mock = getattr(inner, "mock", False)
        self.blocked = 0

    def _check(self, ids, *, passive_ok: bool = False, drive_ok: bool = False) -> None:
        ok = self.allowed | (self.passive if passive_ok else frozenset()) | (self.drive if drive_ok else frozenset())
        bad = sorted(set(int(i) for i in ids) - ok)
        if bad:
            self.blocked += 1
            locked = sorted(set(bad) & self.passive)
            if locked:
                raise LegAccessBlocked(f"拆腿版：舵機 ID {locked} 鎖定關扭力，只能讀、只能關扭力")
            raise LegAccessBlocked(f"這個後端不能碰舵機 ID {bad}")

    def open(self) -> None:
        self._inner.open()

    def close(self) -> None:
        self._inner.close()

    def ping(self, ids):
        probe = set(int(i) for i in ids) & self.probe
        self._check(set(int(i) for i in ids) - probe, passive_ok=True, drive_ok=True)
        return self._inner.ping(list(ids))

    def read_positions(self, ids):
        self._check(ids, passive_ok=True)
        return self._inner.read_positions(list(ids))

    def read_status(self, ids):
        self._check(ids, passive_ok=True, drive_ok=True)
        return self._inner.read_status(list(ids))

    def read_kp(self, ids):
        self._check(ids)
        return self._inner.read_kp(list(ids))

    def write_goals(self, goals):
        self._check(goals.keys())
        self._inner.write_goals(dict(goals))

    def set_torque(self, ids, on):
        self._check(ids, passive_ok=not on, drive_ok=True)
        self._inner.set_torque(list(ids), on)

    # 輪模式：只放行履帶驅動的 ID
    def read_mode(self, ids):
        self._check(ids, drive_ok=True)
        return self._inner.read_mode(list(ids))

    def read_drive_fast(self, ids):
        bad = sorted(set(int(i) for i in ids) - self.drive)
        if bad:
            self.blocked += 1
            raise LegAccessBlocked(f"輪模式回讀只給履帶驅動 ID {sorted(self.drive)}，不能讀 {bad}")
        return self._inner.read_drive_fast(list(ids))

    def write_speeds(self, regs):
        bad = sorted(set(int(i) for i in regs) - self.drive)
        if bad:
            self.blocked += 1
            raise LegAccessBlocked(f"輪模式速度只能寫給履帶驅動 ID {sorted(self.drive)}，不能寫 {bad}")
        self._inner.write_speeds(dict(regs))

    def set_kp(self, values):
        # duckd 不改 kp（EEPROM 區的暫存器）
        raise LegAccessBlocked("頭部後端不寫 kp")


def head_joint_infos(limits: Limits) -> list[JointInfo]:
    # 第二道夾限用 rest_range：脖子要能慢慢放到休息姿勢（−63.5°），從休息姿勢接手時也不會被一下子拉回 −18°。
    # 一般動作的範圍由仲裁器管（第一道），沒有放寬。
    rng = rest_range(limits.head_range)
    return [JointInfo(n, HEAD_SERVO_IDS[n], ZH[n], "head", *rng[n]) for n in HEAD_JOINTS]


def leg_joint_infos() -> list[JointInfo]:
    """腿部 10 顆：上游 robot.xml 的範圍往內縮 2°（跟舵機控制台一樣）。"""
    out = []
    for n in LEG_JOINTS:
        lo, hi = ROBOT_XML_LEG_RANGE[n]
        group = "left_leg" if n.startswith("left") else "right_leg"
        out.append(JointInfo(n, LEG_SERVO_ID_BY_NAME[n], LEG_ZH[n], group, lo + ROBOT_XML_MARGIN_RAD, hi - ROBOT_XML_MARGIN_RAD))
    return out


def _legs_from_settings(values: dict | None) -> list[JointInfo]:
    """`--legs`：腿的範圍和鴨子設定頁「舵機」區的腿部上下限取交集（只能收緊，和舵機控制台同一份規則）。"""
    infos = leg_joint_infos()
    if not values:
        return infos
    from servo_console.joints import narrow_from_settings  # noqa: PLC0415

    return narrow_from_settings(infos, values)[0]


class HeadBody:
    kind = "head"

    def __init__(
        self,
        limits: Limits,
        bus_factory: Callable[[], object],
        config_path: Path,
        port_users: Callable[[], list[tuple[int, str]]] = lambda: [],
        clock: Callable[[], float] | None = None,
        restore_torque: bool = False,
        mock: bool = False,
        legs: bool = False,
        leg_settings: dict | None = None,
        torque_locked_ids: frozenset[int] = frozenset(),
        drive_ids: frozenset[int] = frozenset(),
        absent_ids: frozenset[int] = frozenset(),
    ):
        self.limits = limits
        self.mock = mock
        self.legs_supported = legs
        self.kind = "head+legs" if legs else "head"
        allowed = HEAD_IDS | LEG_SERVO_IDS if legs else HEAD_IDS
        self.restore_torque = restore_torque
        self.bus: HeadOnlyBus | None = None

        if torque_locked_ids and legs:
            raise ValueError("拆腿版（鎖定關扭力的髖部）不能和 legs=True 一起用")
        #: 拆腿版：髖 yaw、髖 roll（ID 10、11、20、21）鎖定關扭力。接手時檢查一次：開著就關掉並讀回
        self.torque_locked_ids = frozenset(torque_locked_ids)
        self.locked_report: dict | None = None
        self._next_locked_check = 0.0
        #: 拆腿版的履帶驅動（ID 40、41）：duckd/tracks.py 透過 drive_io() 用同一條匯流排；放開匯流排前關扭力（滑行）
        self.drive_ids = frozenset(drive_ids)
        self.last_drive_off: dict | None = None
        #: 拆腿版拆掉的腿（ID 12～14、22～24），以及設定說沒接線或拆掉的髖（10、11、20、21）：接手時 ping，還在就拒絕（設定與實機不符，ADR-0026 §2.5）
        self.absent_ids = frozenset(absent_ids)
        if self.absent_ids and legs:
            raise ValueError("拆腿版（拆掉的腿）不能和 legs=True 一起用")
        if self.drive_ids & (HEAD_IDS | LEG_SERVO_IDS):
            raise ValueError(f"履帶驅動 ID {sorted(self.drive_ids)} 不能和頭、腿的 ID 重複")

        def factory():
            self.bus = HeadOnlyBus(bus_factory(), allowed, passive=self.torque_locked_ids, drive=self.drive_ids,
                                   probe=self.absent_ids)
            return self.bus

        kwargs = {"clock": clock} if clock else {}
        self.controller = Controller(
            head_joint_infos(limits) + (_legs_from_settings(leg_settings) if legs else []),
            factory,
            Path(config_path),
            Path(tempfile.gettempdir()) / "duckd-unused-poses.json",  # 姿勢功能不用
            port_users=port_users,
            mock=mock,
            **kwargs,
        )
        # Controller 的限速是第二道：取不低於仲裁器上限的最小檔
        want = math.degrees(limits.head_max_speed)
        self.controller.set_speed(next((c for c in SPEED_CHOICES_DEG if c >= want - 1e-6), SPEED_CHOICES_DEG[-1]))
        self.torque_before: dict[str, bool] | None = None
        self.engaged = False
        self.legs_engaged = False
        self._clock = self.controller.clock
        self._last_read = 0.0
        self.step_errors = 0

    @classmethod
    def real(cls, limits: Limits, serial: str, config_path: Path, **kw) -> "HeadBody":
        from servo_console.bus import FeetechBus

        return cls(limits, lambda: FeetechBus(serial), config_path, port_users=lambda: scan_port_users([serial]), **kw)

    # ------------------------------------------------------------ 接手／釋放
    def engage(self) -> dict[str, float]:
        """開匯流排、讀目前位置、把沒出力的頭部舵機開扭力（先寫目前位置，不跳）。回傳目前角度。"""
        if self.engaged:
            return self._actual()
        try:
            self.controller.connect()
        except CommandError as exc:
            raise EngageError(str(exc)) from exc
        if self.controller.estop_reason:
            self.controller.release()
            raise EngageError(f"頭部後端在緊急停止狀態：{self.controller.estop_reason}")
        if self.absent_ids:
            with self.controller.lock:
                present = legs_present(self.controller.bus, self.absent_ids)
            if present:
                self.controller.release()
                raise EngageError(legs_present_message(present))
        self.torque_before = {n: bool(self.controller.joints[n].torque) for n in HEAD_JOINTS}
        off = [n for n, on in self.torque_before.items() if not on]
        try:
            if off:
                self.controller.set_torque(off, True)
        except CommandError as exc:
            self.controller.release()
            raise EngageError(str(exc)) from exc
        self.engaged = True
        self._last_read = self._clock()
        if self.torque_locked_ids:
            self.locked_report = self._enforce_torque_locked()
        return self._actual()

    def _enforce_torque_locked(self) -> dict:
        """拆腿版：讀鎖定關扭力的髖部；開著就關掉再讀回。讀不到不擋頭部接手，照實回報。"""
        ids = sorted(self.torque_locked_ids)
        out = {"ids": ids, "torque_off_confirmed": False, "turned_off": [], "error": ""}
        try:
            with self.controller.lock:
                torque = self.controller.bus.read_status(ids)["torque"]
                on = [i for i, t in zip(ids, torque) if t]
                if on:
                    self.controller.bus.set_torque(on, False)
                    torque = self.controller.bus.read_status(ids)["torque"]
                    out["turned_off"] = on
            still = [i for i, t in zip(ids, torque) if t]
            out["torque_off_confirmed"] = not still
            if still:
                out["error"] = f"ID {still} 關扭力後讀回還是出力中，請直接關舵機電源"
        except Exception as exc:  # noqa: BLE001 - 讀不到（例如沒接）只回報，不擋頭
            out["error"] = f"讀不到 ID {ids}：{exc}"
        return out

    def engage_legs(self) -> dict[str, float]:
        """`--legs` 模式：把沒出力的腿開扭力（先寫目前位置，不跳），之後才接受腿部目標。回傳腿的角度。"""
        if not self.legs_supported:
            raise EngageError("這個 duckd 沒有用 --legs 啟動，不能接手腿")
        if not self.engaged:
            raise EngageError("先 engage（接手頭部與匯流排）")
        if self.controller.estop_reason:
            raise EngageError(f"緊急停止中：{self.controller.estop_reason}")
        off = [n for n in LEG_JOINTS if not self.controller.joints[n].torque]
        try:
            if off:
                self.controller.set_torque(off, True)
        except CommandError as exc:
            raise EngageError(str(exc)) from exc
        self.legs_engaged = True
        return self._legs_actual()

    def relax_legs(self) -> dict:
        """關掉 10 顆腿的扭力並回讀確認（倒地後用：躺著時腿一直出力會發熱、和地板互頂）。
        回傳 {torque_off_confirmed, error}；關不掉或讀不到照實回報，不推定成功。"""
        if not self.legs_supported:
            raise EngageError("這個 duckd 沒有用 --legs 啟動")
        if not self.engaged:
            raise EngageError("先 engage（接手頭部與匯流排）")
        self.legs_engaged = False
        out = {"torque_off_confirmed": None, "error": ""}
        try:
            self.controller.set_torque(list(LEG_JOINTS), False)
        except CommandError as exc:
            out.update(torque_off_confirmed=False, error=f"關腿部扭力失敗：{exc}")
            return out
        try:
            ids = [LEG_SERVO_ID_BY_NAME[n] for n in LEG_JOINTS]
            on = self.controller.bus.read_status(ids)["torque"]
            out["torque_off_confirmed"] = not any(on)
            if any(on):
                out["error"] = "回讀腿部扭力還開著：" + "、".join(str(i) for i, x in zip(ids, on) if x)
        except Exception as exc:  # noqa: BLE001
            out.update(torque_off_confirmed=False, error=f"讀不到腿部扭力狀態：{exc}")
        return out

    def _legs_actual(self) -> dict[str, float]:
        return {n: float(self.controller.joints[n].actual) for n in LEG_JOINTS}

    def release(self, relax: bool = False) -> None:
        """釋放序列埠。頭部扭力預設**保持**（2026-11-29：接手前沒出力時，恢復成「關」會讓頭往前垂下）；
        `restore_torque=True`（`--release-torque restore`）才恢復接手前的扭力狀態。緊急停止不走這裡，由 Controller 立刻放鬆。
        腿的扭力不碰（`--legs` 也一樣：站著時關掉會倒）。"""
        self.legs_engaged = False
        if not self.engaged:
            return
        self.last_release = {"relax": relax, "torque_off_confirmed": None, "error": ""}
        try:
            if relax and not self.controller.estop_reason:
                # 休息：duckd 已經把頭慢慢放到休息姿勢，這裡關掉頭部 4 顆的扭力（ADR-0014 §G）
                self.controller.set_torque(list(HEAD_JOINTS), False)
                # 回讀確認真的關了（舵機控制台要接手匯流排前，duckd 要確定頭沒有出力）
                try:
                    ids = [HEAD_SERVO_IDS[n] for n in HEAD_JOINTS]
                    on = self.controller.bus.read_status(ids)["torque"]
                    self.last_release["torque_off_confirmed"] = not any(on)
                    if any(on):
                        self.last_release["error"] = "回讀頭部扭力還開著：" + "、".join(str(i) for i, x in zip(ids, on) if x)
                except Exception as exc:  # noqa: BLE001
                    self.last_release.update(torque_off_confirmed=False, error=f"讀不到頭部扭力狀態：{exc}")
            elif self.restore_torque and self.torque_before and not self.controller.estop_reason:
                off = [n for n, on in self.torque_before.items() if not on]
                if off:
                    self.controller.set_torque(off, False)
        except CommandError as exc:
            if relax:
                self.last_release.update(torque_off_confirmed=False, error=f"關頭部扭力失敗：{exc}")
        finally:
            self._drive_torque_off("release")
            self.controller.release()
            self.engaged = False

    # ------------------------------------------------------------ 履帶驅動（拆腿版）
    def drive_io(self):
        """給 duckd/tracks.py：回傳 (lock, bus)；沒接手（匯流排沒開）或沒有履帶驅動回傳 None。"""
        if not self.drive_ids or not self.engaged or self.controller.bus is None:
            return None
        return self.controller.lock, self.controller.bus

    def _drive_torque_off(self, why: str) -> None:
        """放開匯流排前：履帶驅動先寫速度 0 再關扭力（輪模式關扭力＝滑行，不會急煞）。失敗只記錄，不擋釋放。"""
        if not self.drive_ids or self.controller.bus is None:
            return
        ids = sorted(self.drive_ids)
        try:
            with self.controller.lock:
                self.controller.bus.write_speeds({i: 0 for i in ids})
                self.controller.bus.set_torque(ids, False)
            self.last_drive_off = {"why": why, "ok": True, "error": ""}
        except Exception as exc:  # noqa: BLE001
            self.last_drive_off = {"why": why, "ok": False, "error": f"履帶驅動 ID {ids} 關扭力失敗：{exc}，請直接關舵機電源"}

    def _actual(self) -> dict[str, float]:
        return {n: float(self.controller.joints[n].actual) for n in HEAD_JOINTS}

    # ------------------------------------------------------------ 每圈
    def step(self, head: dict[str, float] | None, velocity, now: float, legs: dict[str, float] | None = None) -> None:
        if not self.engaged:
            return
        c = self.controller
        c.client_seen()  # duckd 的租約由仲裁器管；這裡只是讓 Controller 的 2 s 看門狗知道迴圈還活著
        targets = dict(head) if head is not None else {}
        if legs is not None and self.legs_engaged:
            targets.update({n: legs[n] for n in LEG_JOINTS})
        if targets and not c.estop_reason and "comm" not in c.alarms:
            try:
                c.set_targets(targets)
            except CommandError:
                self.step_errors += 1
        c.tick()
        if c.fail_count == 0:  # 這一圈位置讀成功
            self._last_read = now

    def estop(self, reason: str) -> None:
        """本機緊急停止：頭部 4 顆關扭力並鎖住（Controller 的規則）。腿不碰。"""
        self.controller.estop(reason)

    def reset_estop(self) -> None:
        try:
            self.controller.reset_estop()
        except CommandError as exc:
            raise EngageError(str(exc)) from exc

    @property
    def comm_error(self) -> str | None:
        """匯流排連續讀取失敗時 Controller 記下的原因（給 log 用）；沒有失敗是 None。"""
        a = self.controller.alarms.get("comm")
        return None if a is None else a[1]

    #: 安全門檻（V）：不接新動作、頭放下。core 套用設定 `power.refuse_volt` 時改
    volt_refuse_v: float = VOLT_REFUSE_V

    #: 拆腿版：duckd 長時間持有匯流排（開履帶），定期確認髖部還是關扭力（控制台是每次讀狀態都查）
    LOCKED_CHECK_S = 2.0

    def read(self, now: float) -> BodyReading:
        c = self.controller
        if not self.engaged:
            return BodyReading(engaged=False)
        if self.torque_locked_ids and now >= self._next_locked_check:
            self._next_locked_check = now + self.LOCKED_CHECK_S
            rep = self._enforce_torque_locked()
            if rep["turned_off"] or rep["error"] != (self.locked_report or {}).get("error", ""):
                log.warning("髖部鎖定檢查：%s", rep)
            self.locked_report = rep
        # 舵機的電壓、溫度讀值有單拍雜訊：用 Controller 過濾後的值（電壓＝各顆中位數、溫度＝連續 3 次都高）
        hot = c.sustained_temp_max()
        bus_v = c.bus_voltage()
        low_v = c.sustained_bus_voltage()
        block = None
        faults = []
        if "comm" in c.alarms:
            block = ("hardware_fault", "servo bus read failures")
            faults.append("servo_comm")
        if hot and hot[0] >= TEMP_REFUSE_C:
            block = block or ("overheat", f"servo ID {hot[1]} {hot[0]} C")
            faults.append("servo_overheat")
        if low_v is not None and low_v < self.volt_refuse_v:
            block = block or ("low_battery", f"servo bus {low_v:.1f} V")
            faults.append("low_voltage")
        return BodyReading(
            engaged=True,
            head=self._actual(),
            head_torque=all(bool(c.joints[n].torque) for n in HEAD_JOINTS),
            head_age_ms=max(0, int((now - self._last_read) * 1000)),
            voltage_v=bus_v,
            servo_temp_max_c=float(hot[0]) if hot else None,
            estop=c.estop_reason,
            block=block,
            faults=faults,
            legs_engaged=self.legs_engaged,
            legs=self._legs_actual() if self.legs_supported else None,
            legs_torque=self.legs_supported and all(bool(c.joints[n].torque) for n in LEG_JOINTS),
        )
