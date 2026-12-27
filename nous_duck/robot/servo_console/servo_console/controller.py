"""控制核心：連線、讀值、平滑移動、安全規則、偏移與姿勢。

全部規則在伺服器端執行，瀏覽器只送「目標」。主要安全規則：

- 目標角度一律夾在 robot.xml 的關節範圍內（往內縮 2°）。
- 目標不會直接寫給舵機：控制迴圈以「最高速度」（預設 30°/s）一步步逼近。
- 開扭力前先把目標設成舵機目前的位置，開扭力的瞬間不會跳。
- 緊急停止：全部關扭力並鎖住；沒連線時也會臨時開序列埠關扭力。要按「解除」才能再開扭力。
- 溫度、電壓超過門檻：自動緊急停止（門檻是暫定值，見下方常數）。
  舵機回報的電壓、溫度有**單拍雜訊**（2026-11-28 實測：每輪最多 1 顆讀錯，最低 6.0 V、溫度跳到 50°C，
  見 `docs/validation/duckd-posture-2026-11-28.md` §5.1），所以：電壓用 14 顆的**中位數**（同一組電源），
  溫度要**連續 `CONFIRM_READS` 次狀態讀值**都過門檻才算；某一顆自己連續偏低另外警告（可能是接線）。
- 連續讀取失敗：停止移動（維持目前指令）並警告。
- 瀏覽器超過 2 秒沒有回應：停止移動，維持目前姿勢（不關扭力，避免懸空時摔下來）。

角度：對外與對內都用關節空間的 radian（跟上游 runtime、MuJoCo 一致）；
寫給舵機時換成舵機角度（degree）= degrees(關節角度 + 偏移)。
"""
from __future__ import annotations

import json
import math
import os
import re
import shutil
import statistics
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from .body_profile import legs_present_message
from .bus import BusError
from .joints import STANCE, ZERO, JointInfo

# 暫定門檻：沒有實機依據，只是保守的起點（見 README）
TEMP_WARN_C = 55
TEMP_STOP_C = 65
VOLT_WARN_V = 6.6  # 2S 鋰電每顆 3.3 V
VOLT_STOP_V = 6.0  # 每顆 3.0 V
CONFIRM_READS = 3  # 連續幾次狀態讀值（每 STATUS_PERIOD_S 一次，約 1.5 秒）都過門檻才算
READ_FAIL_LIMIT = 5
HEARTBEAT_S = 2.0
STATUS_PERIOD_S = 0.5
SPEED_CHOICES_DEG = (15, 30, 60, 90)
DEFAULT_SPEED_DEG = 30
KP_CHOICES = (2, 8, 16, 32)
OFFSET_STEP_MAX_DEG = 2.0
OFFSET_ABS_MAX_DEG = 20.0

BUILTIN_POSES: dict[str, tuple[str, dict[str, float]]] = {
    "zero": ("零點（全部 0°）", ZERO),
    "stance": ("站姿（上游 init_pos）", STANCE),
}
POSE_NAME = re.compile(r"^[\w\-一-鿿 ]{1,30}$")


class CommandError(Exception):
    """使用者的指令不能執行（狀態不允許或參數不對）。訊息直接給使用者看。"""


@dataclass
class Joint:
    info: JointInfo
    actual: float | None = None  # 關節角度（rad），舵機回讀扣掉偏移
    target: float | None = None  # 使用者要的角度
    cmd: float | None = None  # 目前寫給舵機的角度（往 target 逼近）
    torque: bool | None = None
    temperature: int | None = None
    voltage: float | None = None
    load: float | None = None
    kp: int | None = None
    current_ma: float | None = None
    status: list[str] | None = None  # 舵機自己回報的異常旗標
    #: 最近幾次狀態讀值（過濾單拍雜訊用）
    temp_hist: deque = field(default_factory=lambda: deque(maxlen=CONFIRM_READS))
    volt_hist: deque = field(default_factory=lambda: deque(maxlen=CONFIRM_READS))

    def sustained_temperature(self) -> int | None:
        """最近 CONFIRM_READS 次的最低溫度（還沒讀滿就是 None）：連續都高才算高。"""
        if len(self.temp_hist) < CONFIRM_READS:
            return None
        return min(self.temp_hist)

    def sustained_low_voltage(self) -> float | None:
        """最近 CONFIRM_READS 次的最高電壓（還沒讀滿就是 None）：連續都低才算低。"""
        if len(self.volt_hist) < CONFIRM_READS:
            return None
        return max(self.volt_hist)


def scan_port_users(paths: list[str]) -> list[tuple[int, str]]:
    """找出其他正在開這些裝置的程序（讀 /proc/*/fd）。只在 Linux 有效，其他系統回傳空清單。"""
    real = {os.path.realpath(p) for p in paths if os.path.exists(p)}
    users: list[tuple[int, str]] = []
    proc = Path("/proc")
    if not real or not proc.exists():
        return users
    me = os.getpid()
    for entry in proc.iterdir():
        if not entry.name.isdigit() or int(entry.name) == me:
            continue
        try:
            for fd in (entry / "fd").iterdir():
                if os.path.realpath(fd) in real:
                    cmd = (entry / "cmdline").read_bytes().replace(b"\0", b" ").decode(errors="replace").strip()
                    users.append((int(entry.name), cmd[:120]))
                    break
        except (PermissionError, FileNotFoundError, ProcessLookupError):
            continue
    return users


class Controller:
    def __init__(
        self,
        joints: list[JointInfo],
        bus_factory: Callable[[], object],
        config_path: Path,
        poses_path: Path,
        clock: Callable[[], float] = time.monotonic,
        port_users: Callable[[], list[tuple[int, str]]] = lambda: [],
        i2c_users: Callable[[], list[tuple[int, str]]] = lambda: [],
        mock: bool = False,
        torque_locked: frozenset[str] = frozenset(),
        absent_ids: frozenset[int] = frozenset(),
        builtin_poses: dict[str, tuple[str, dict[str, float]]] | None = None,
    ):
        self.joints: dict[str, Joint] = {j.name: Joint(j) for j in joints}
        #: 拆腿版（body_profile.py）：這些關節一律關扭力——不能開扭力；連線時發現開著就關掉並讀回
        self.torque_locked: frozenset[str] = frozenset(n for n in torque_locked if n in self.joints)
        #: 設定說沒接線的髖舵機 ID：連線時還有回應就拒絕（設定與實機不符）。空的就不查
        self.absent_ids = frozenset(absent_ids)
        #: 內建姿勢（站姿、零位）；拆腿版沒有腿，傳空的（server 的 --body-profile legless）
        self.builtin_poses = BUILTIN_POSES if builtin_poses is None else builtin_poses
        self.ids = [j.servo_id for j in joints]
        self.name_of = {j.servo_id: j.name for j in joints}
        self.bus_factory = bus_factory
        self.bus = None
        self.config_path = Path(config_path)
        self.poses_path = Path(poses_path)
        self.clock = clock
        self.port_users = port_users
        #: I2C 分開查：BNO055 由 duckd 持有時控制台不開 I2C，duckd 開著它不算衝突（connect(check_i2c=False)）
        self.i2c_users = i2c_users
        self.mock = mock
        self.lock = threading.RLock()
        self.speed = math.radians(DEFAULT_SPEED_DEG)
        self.estop_reason: str | None = None
        self.alarms: dict[str, tuple[str, str]] = {}  # key -> (level, message)
        self.events: deque = deque(maxlen=200)
        self.fail_count = 0
        self.last_status = -math.inf
        self.last_tick: float | None = None
        self.last_client = clock()
        self.heartbeat_frozen = False
        self.offsets: dict[str, float] = {}
        self.offsets_saved: dict[str, float] = {}
        #: 電源電壓：每次狀態讀值取各顆的中位數，保留最近 CONFIRM_READS 次
        self.bus_volt_hist: deque = deque(maxlen=CONFIRM_READS)
        self._load_offsets()

    # ------------------------------------------------------------------ 共用
    def log(self, level: str, message: str) -> None:
        self.events.append({"t": time.time(), "level": level, "message": message})

    @property
    def connected(self) -> bool:
        return self.bus is not None

    def _require_connected(self) -> None:
        if not self.connected:
            raise CommandError("還沒連線匯流排")

    def _require_no_estop(self) -> None:
        if self.estop_reason:
            raise CommandError(f"緊急停止中（{self.estop_reason}），先按「解除緊急停止」")

    def _joint(self, name: str) -> Joint:
        if name not in self.joints:
            raise CommandError(f"沒有這個關節：{name}")
        return self.joints[name]

    def _refuse_locked(self, joints: list[Joint], what: str) -> None:
        """拆腿版：鎖定關扭力的關節不能改 kp、調偏移（出力的擋法在 set_torque）。"""
        locked = sorted(j.info.servo_id for j in joints if j.info.name in self.torque_locked)
        if locked:
            raise CommandError(f"拆腿版：ID {locked} 鎖定關扭力（骨盆架鎖在履帶底盤上），不能{what}")

    def _servo_deg(self, name: str, joint_rad: float) -> float:
        return math.degrees(joint_rad + self.offsets.get(name, 0.0))

    def _joint_rad(self, name: str, servo_deg: float) -> float:
        return math.radians(servo_deg) - self.offsets.get(name, 0.0)

    def client_seen(self) -> None:
        with self.lock:
            self.last_client = self.clock()
            if self.heartbeat_frozen:
                self.heartbeat_frozen = False

    # ------------------------------------------------------------------ 偏移
    def _load_offsets(self) -> None:
        offsets = {name: 0.0 for name in self.joints}
        try:
            config = json.loads(self.config_path.read_text(encoding="utf-8"))
            for name, value in config.get("joints_offsets", {}).items():
                if name in offsets:
                    offsets[name] = float(value)
            self.log("info", f"讀取偏移：{self.config_path}")
        except FileNotFoundError:
            self.log("warn", f"找不到 {self.config_path}，偏移全部當 0")
        except (ValueError, json.JSONDecodeError) as exc:
            self.log("warn", f"{self.config_path} 讀不了（{exc}），偏移全部當 0")
        self.offsets = offsets
        self.offsets_saved = dict(offsets)

    def adjust_offset(self, name: str, delta_deg: float) -> None:
        with self.lock:
            j = self._joint(name)
            self._refuse_locked([j], "調偏移")
            if not math.isfinite(delta_deg) or abs(delta_deg) > OFFSET_STEP_MAX_DEG:
                raise CommandError(f"每次最多調 ±{OFFSET_STEP_MAX_DEG}°")
            new = self.offsets[name] + math.radians(delta_deg)
            if abs(math.degrees(new)) > OFFSET_ABS_MAX_DEG:
                raise CommandError(f"偏移不能超過 ±{OFFSET_ABS_MAX_DEG}°（可能是舵盤裝錯一齒）")
            self.offsets[name] = new
            # 關節角度不變、偏移變了：出力中的舵機會轉 delta 度
            if self.connected and j.torque and j.cmd is not None:
                self._write({j.info.servo_id: self._servo_deg(name, j.cmd)})
            self.log("info", f"ID {j.info.servo_id} 偏移調 {delta_deg:+.1f}° → {math.degrees(new):+.2f}°（還沒存檔）")

    def save_offsets(self) -> str:
        with self.lock:
            if self.config_path.exists():
                backup = self.config_path.with_name(f"{self.config_path.name}.bak-{time.strftime('%Y%m%d-%H%M%S')}")
                shutil.copy2(self.config_path, backup)
                config = json.loads(self.config_path.read_text(encoding="utf-8"))
            else:
                backup = None
                config = {}
            target = config.setdefault("joints_offsets", {})
            changed = []
            for name, value in self.offsets.items():
                rounded = round(value, 4)
                if target.get(name) != rounded:
                    changed.append(name)
                target[name] = rounded
            tmp = self.config_path.with_name(self.config_path.name + ".tmp")
            tmp.write_text(json.dumps(config, indent=4, ensure_ascii=False) + "\n", encoding="utf-8")
            os.replace(tmp, self.config_path)
            # 檔案存的是四捨五入到 0.0001 rad 的值；記憶體裡也換成一樣的值（差 < 0.003°）
            self.offsets = {n: round(v, 4) for n, v in self.offsets.items()}
            self.offsets_saved = dict(self.offsets)
            note = f"，備份 {backup.name}" if backup else ""
            self.log("info", f"偏移已寫入 {self.config_path.name}（改了 {len(changed)} 個{note}）")
            return backup.name if backup else ""

    def reload_offsets(self) -> None:
        with self.lock:
            self._load_offsets()
            for name, j in self.joints.items():
                if self.connected and j.torque and j.cmd is not None:
                    self._write({j.info.servo_id: self._servo_deg(name, j.cmd)})

    # ------------------------------------------------------------------ 連線
    def connect(self, check_i2c: bool = True) -> None:
        """`check_i2c=False`：這次連線控制台不會開 I2C（BNO055 由 duckd 持有），所以不管誰開著它。舵機序列埠與 GPIO 照樣檢查。"""
        with self.lock:
            if self.connected:
                return
            users = self.port_users()
            if check_i2c:
                users = list(dict.fromkeys([*users, *self.i2c_users()]))
            if users:
                who = "；".join(f"PID {pid} {cmd}" for pid, cmd in users)
                raise CommandError(f"序列埠／I2C／GPIO 正被其他程式使用：{who}。先停掉它（例如上游的走路程式）再連線")
            bus = self.bus_factory()
            try:
                bus.open()
                found = bus.ping(self.ids)
                missing = [i for i in self.ids if i not in found]
                if missing:
                    raise CommandError(f"沒有回應的舵機 ID：{missing}（舵機電源有開嗎？）")
                back = bus.ping(sorted(self.absent_ids)) if self.absent_ids else []
                if back:
                    raise CommandError(legs_present_message(back))
                positions = bus.read_positions(self.ids)
                status = bus.read_status(self.ids)
                kps = bus.read_kp(self.ids)
            except BusError as exc:
                bus.close()
                raise CommandError(f"連線失敗：{exc}") from exc
            except CommandError:
                bus.close()
                raise
            except Exception as exc:  # 例如序列埠打不開
                try:
                    bus.close()
                finally:
                    raise CommandError(f"連線失敗：{exc}") from exc
            self.bus = bus
            self.bus_volt_hist.clear()  # 上一次連線留下的讀值不算
            for j in self.joints.values():
                j.temp_hist.clear()
                j.volt_hist.clear()
            for i, servo_id in enumerate(self.ids):
                j = self.joints[self.name_of[servo_id]]
                j.actual = self._joint_rad(j.info.name, positions[i])
                j.cmd = j.target = j.actual
                j.kp = kps[i]
            self._apply_status(status)
            self.fail_count = 0
            self.last_status = self.clock()
            self.last_tick = None
            on = sum(1 for j in self.joints.values() if j.torque)
            self.log("info", f"已連線：{len(self.ids)} 顆都回應，{on} 顆出力中" + ("（模擬匯流排）" if self.mock else ""))
            if self.torque_locked:
                self._enforce_torque_locked()

    def _enforce_torque_locked(self) -> None:
        """拆腿版：鎖定的關節如果開著扭力就關掉，再讀回確認。讀回還是開著就發停止等級的警報。"""
        on = [n for n in sorted(self.torque_locked) if self.joints[n].torque]
        if not on:
            return
        ids = [self.joints[n].info.servo_id for n in on]
        try:
            self.bus.set_torque(ids, False)
            back = self.bus.read_status(ids)["torque"]
        except BusError as exc:
            self._set_alarm("torque_locked", "stop", f"拆腿版鎖定關扭力的 ID {ids} 關不掉（{exc}），請直接關舵機電源")
            self.log("error", f"拆腿版：ID {ids} 開著扭力，關扭力失敗：{exc}")
            return
        still = [i for i, t in zip(ids, back) if t]
        for n, t in zip(on, back):
            self.joints[n].torque = bool(t)
            self.joints[n].target = self.joints[n].cmd = self.joints[n].actual
        if still:
            self._set_alarm("torque_locked", "stop", f"拆腿版鎖定關扭力的 ID {still} 讀回還是出力中，請直接關舵機電源")
            self.log("error", f"拆腿版：ID {still} 關扭力後讀回還是出力中")
        else:
            self.log("warn", f"拆腿版：ID {ids} 原本開著扭力，已關掉（讀回確認）")

    def release(self) -> None:
        with self.lock:
            if not self.connected:
                return
            on = sum(1 for j in self.joints.values() if j.torque)
            try:
                self.bus.close()
            finally:
                self.bus = None
            for j in self.joints.values():
                j.target = j.cmd
            self.alarms.pop("comm", None)
            self.log("info", f"已釋放序列埠。扭力狀態不變（{on} 顆出力中）")

    # ------------------------------------------------------------------ 緊急停止
    def estop(self, reason: str = "使用者按下緊急停止") -> None:
        with self.lock:
            self.estop_reason = reason
            ok = self._torque_off_all()
            self.log("error", f"緊急停止：{reason}" + ("" if ok else "（關扭力失敗，請直接關舵機電源）"))

    def _torque_off_all(self) -> bool:
        try:
            if self.connected:
                self.bus.set_torque(self.ids, False)
            else:
                bus = self.bus_factory()
                bus.open()
                try:
                    bus.set_torque(self.ids, False)
                finally:
                    bus.close()
        except Exception as exc:  # noqa: BLE001 安全優先：記下來，不中斷
            self.log("error", f"關扭力失敗：{exc}")
            return False
        for j in self.joints.values():
            j.torque = False
            j.target = j.cmd = j.actual
        return True

    def reset_estop(self) -> None:
        with self.lock:
            stops = [msg for level, msg in self.alarms.values() if level == "stop"]
            if stops:
                raise CommandError("還有停止等級的警報：" + "；".join(stops))
            if self.estop_reason:
                self.log("info", f"解除緊急停止（原因：{self.estop_reason}）。扭力維持關閉")
            self.estop_reason = None

    # ------------------------------------------------------------------ 指令
    def set_torque(self, names: list[str], on: bool) -> None:
        with self.lock:
            self._require_connected()
            if on:
                self._require_no_estop()
                locked = [n for n in names if n in self.torque_locked]
                if locked:
                    ids_locked = sorted(self._joint(n).info.servo_id for n in locked)
                    names = [n for n in names if n not in self.torque_locked]
                    if not names:
                        raise CommandError(f"拆腿版：ID {ids_locked} 鎖定關扭力，不能出力")
                    self.log("warn", f"拆腿版：ID {ids_locked} 鎖定關扭力，略過")
            joints = [self._joint(n) for n in names]
            ids = [j.info.servo_id for j in joints]
            try:
                if on:
                    # 先讀目前位置、把目標設成目前位置，開扭力的瞬間才不會跳
                    positions = self.bus.read_positions(ids)
                    self.bus.write_goals(dict(zip(ids, positions)))
                    for j, pos in zip(joints, positions):
                        j.actual = self._joint_rad(j.info.name, pos)
                        j.cmd = j.target = j.actual
                    self.bus.set_torque(ids, True)
                else:
                    self.bus.set_torque(ids, False)
            except BusError as exc:
                raise CommandError(f"設定扭力失敗：{exc}") from exc
            for j in joints:
                j.torque = on
                if not on:
                    j.target = j.cmd = j.actual
            label = "全部" if len(ids) == len(self.ids) else "ID " + "、".join(map(str, ids))
            self.log("info", f"{label} {'出力' if on else '放鬆'}")

    def set_targets(self, targets: dict[str, float]) -> list[str]:
        """設定目標（rad）。回傳提示（被夾住或跳過的關節）。"""
        with self.lock:
            self._require_connected()
            self._require_no_estop()
            if "comm" in self.alarms:
                raise CommandError("匯流排讀取一直失敗，先檢查連線")
            notes = []
            for name, value in targets.items():
                j = self._joint(name)
                if not isinstance(value, (int, float)) or not math.isfinite(value):
                    raise CommandError(f"{name} 的角度不是數字")
                if not j.torque:
                    notes.append(f"ID {j.info.servo_id} 沒有出力，略過")
                    continue
                clamped = min(max(float(value), j.info.lo), j.info.hi)
                if clamped != value:
                    notes.append(f"ID {j.info.servo_id} 超出範圍，夾到 {math.degrees(clamped):.1f}°")
                j.target = clamped
            self.heartbeat_frozen = False
            return notes

    def hold(self) -> None:
        with self.lock:
            for j in self.joints.values():
                j.target = j.cmd
            self.log("info", "停止移動，維持目前姿勢")

    def set_speed(self, deg_s: float) -> None:
        with self.lock:
            if deg_s not in SPEED_CHOICES_DEG:
                raise CommandError(f"速度只能是 {SPEED_CHOICES_DEG} °/s")
            self.speed = math.radians(deg_s)
            self.log("info", f"最高速度 {deg_s}°/s")

    def set_kp(self, names: list[str], kp: int) -> None:
        with self.lock:
            self._require_connected()
            if kp not in KP_CHOICES:
                raise CommandError(f"kp 只能是 {KP_CHOICES}")
            joints = [self._joint(n) for n in names]
            self._refuse_locked(joints, "改 kp")
            try:
                self.bus.set_kp({j.info.servo_id: kp for j in joints})
            except BusError as exc:
                raise CommandError(f"設定 kp 失敗：{exc}") from exc
            for j in joints:
                j.kp = kp
            label = "全部" if len(joints) == len(self.ids) else "ID " + "、".join(str(j.info.servo_id) for j in joints)
            self.log("info", f"{label} kp 設為 {kp}")

    # ------------------------------------------------------------------ 姿勢
    def _read_poses(self) -> dict[str, dict[str, float]]:
        try:
            data = json.loads(self.poses_path.read_text(encoding="utf-8"))
            return {k: v for k, v in data.get("poses", {}).items() if isinstance(v, dict)}
        except (FileNotFoundError, ValueError, json.JSONDecodeError):
            return {}

    def poses(self) -> list[dict]:
        out = [{"key": k, "label": label, "builtin": True} for k, (label, _) in self.builtin_poses.items()]
        out += [{"key": f"user:{k}", "label": k, "builtin": False} for k in sorted(self._read_poses())]
        return out

    def apply_pose(self, key: str) -> list[str]:
        if key in self.builtin_poses:
            pose = self.builtin_poses[key][1]
        elif key.startswith("user:") and key[5:] in self._read_poses():
            pose = self._read_poses()[key[5:]]
        else:
            raise CommandError(f"沒有這個姿勢：{key}")
        notes = self.set_targets({k: float(v) for k, v in pose.items() if k in self.joints})
        self.log("info", f"套用姿勢：{key}")
        return notes

    def save_pose(self, name: str) -> None:
        name = name.strip()
        if not POSE_NAME.match(name):
            raise CommandError("姿勢名稱 1–30 字，只能用中英文、數字、空白、- 和 _")
        with self.lock:
            pose = {}
            for n, j in self.joints.items():
                value = j.target if j.target is not None else j.actual
                if value is None:
                    raise CommandError("還沒讀到全部關節的角度")
                pose[n] = round(value, 4)
            poses = self._read_poses()
            poses[name] = pose
            self._write_poses(poses)
            self.log("info", f"儲存姿勢：{name}")

    def delete_pose(self, name: str) -> None:
        with self.lock:
            poses = self._read_poses()
            if poses.pop(name, None) is None:
                raise CommandError(f"沒有這個姿勢：{name}")
            self._write_poses(poses)
            self.log("info", f"刪除姿勢：{name}")

    def _write_poses(self, poses: dict) -> None:
        self.poses_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.poses_path.with_name(self.poses_path.name + ".tmp")
        tmp.write_text(json.dumps({"schema": "nous-duck/console-poses@1", "poses": poses}, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
        os.replace(tmp, self.poses_path)

    # ------------------------------------------------------------------ 控制迴圈
    def _write(self, goals: dict[int, float]) -> None:
        try:
            self.bus.write_goals(goals)
        except BusError as exc:
            self._read_failed(f"寫入失敗：{exc}")

    def _read_failed(self, why: str) -> None:
        self.fail_count += 1
        if self.fail_count >= READ_FAIL_LIMIT and "comm" not in self.alarms:
            self.alarms["comm"] = ("warn", f"匯流排連續 {self.fail_count} 次失敗（{why}），停止移動")
            for j in self.joints.values():
                j.target = j.cmd
            self.log("error", self.alarms["comm"][1])

    def _apply_status(self, status: dict[str, list]) -> None:
        for i, servo_id in enumerate(self.ids):
            j = self.joints[self.name_of[servo_id]]
            j.temperature = status["temperature"][i]
            j.voltage = status["voltage"][i]
            j.load = status["load"][i]
            j.torque = status["torque"][i]
            if "current_ma" in status:
                j.current_ma = status["current_ma"][i]
            if "status" in status:
                j.status = status["status"][i]
            if j.temperature is not None:
                j.temp_hist.append(j.temperature)
            if j.voltage:
                j.volt_hist.append(j.voltage)
        volts = [j.voltage for j in self.joints.values() if j.voltage]
        if volts:
            self.bus_volt_hist.append(statistics.median(volts))
        self._check_limits()
        if self.torque_locked and self.bus is not None:  # 定期讀值也檢查：不管是誰開的，拆腿版的髖部都關回去
            self._enforce_torque_locked()

    def bus_voltage(self) -> float | None:
        """最近一次的電源電壓（各顆的中位數）。"""
        return self.bus_volt_hist[-1] if self.bus_volt_hist else None

    def sustained_bus_voltage(self) -> float | None:
        """最近 CONFIRM_READS 次電源電壓的最高值（還沒讀滿就是 None）：連續都低才算低。"""
        if len(self.bus_volt_hist) < CONFIRM_READS:
            return None
        return max(self.bus_volt_hist)

    def sustained_temp_max(self) -> tuple[int, int] | None:
        """(溫度, ID)：各顆「連續 CONFIRM_READS 次的最低溫度」裡最高的那顆。"""
        temps = [(t, j.info.servo_id) for j in self.joints.values() if (t := j.sustained_temperature()) is not None]
        return max(temps) if temps else None

    def _set_alarm(self, key: str, level: str | None, message: str = "") -> None:
        if level is None:
            if self.alarms.pop(key, None):
                self.log("info", f"警報解除：{key}")
            return
        if self.alarms.get(key) != (level, message):
            self.alarms[key] = (level, message)
            self.log("error" if level == "stop" else "warn", message)

    def _check_limits(self) -> None:
        hot = self.sustained_temp_max()
        if hot:
            t, sid = hot
            if t >= TEMP_STOP_C:
                self._set_alarm("temp", "stop", f"ID {sid} 溫度 {t} °C ≥ {TEMP_STOP_C} °C")
            elif t >= TEMP_WARN_C:
                self._set_alarm("temp", "warn", f"ID {sid} 溫度 {t} °C ≥ {TEMP_WARN_C} °C")
            else:
                self._set_alarm("temp", None)
        v = self.sustained_bus_voltage()
        if v is not None:
            if v < VOLT_STOP_V:
                self._set_alarm("volt", "stop", f"電源電壓 {v:.1f} V < {VOLT_STOP_V} V（各顆中位數，連續 {CONFIRM_READS} 次；電池快沒電）")
            elif v < VOLT_WARN_V:
                self._set_alarm("volt", "warn", f"電源電壓 {v:.1f} V < {VOLT_WARN_V} V（各顆中位數，連續 {CONFIRM_READS} 次）")
            else:
                self._set_alarm("volt", None)
        # 單顆自己連續偏低（其他顆正常）：只警告，可能是那顆的接線或電源接頭
        low = [(lv, j.info.servo_id) for j in self.joints.values() if (lv := j.sustained_low_voltage()) is not None and lv < VOLT_WARN_V]
        bus = self.bus_voltage()
        if low and bus is not None and bus >= VOLT_WARN_V:
            lv, sid = min(low)
            self._set_alarm("volt_servo", "warn", f"ID {sid} 電壓連續 {CONFIRM_READS} 次低於 {VOLT_WARN_V} V（{lv:.1f} V），其他顆正常：檢查那顆的接線")
        else:
            self._set_alarm("volt_servo", None)
        flagged = [f"ID {j.info.servo_id}（{'、'.join(j.status)}）" for j in self.joints.values() if j.status]
        if flagged:
            self._set_alarm("servo_status", "warn", "舵機回報異常旗標：" + "、".join(flagged))
        else:
            self._set_alarm("servo_status", None)
        stops = [msg for level, msg in self.alarms.values() if level == "stop"]
        if stops and not self.estop_reason:
            self.estop("自動：" + "；".join(stops))

    def tick(self) -> None:
        with self.lock:
            if not self.connected:
                return
            now = self.clock()
            dt = 0.02 if self.last_tick is None else min(max(now - self.last_tick, 0.0), 0.1)
            self.last_tick = now
            try:
                positions = self.bus.read_positions(self.ids)
            except BusError as exc:
                self._read_failed(str(exc))
                return
            self.fail_count = 0
            if "comm" in self.alarms:
                self._set_alarm("comm", None)
            for i, servo_id in enumerate(self.ids):
                j = self.joints[self.name_of[servo_id]]
                j.actual = self._joint_rad(j.info.name, positions[i])

            if now - self.last_status >= STATUS_PERIOD_S:
                self.last_status = now
                try:
                    self._apply_status(self.bus.read_status(self.ids))
                except BusError as exc:
                    self._read_failed(str(exc))

            if now - self.last_client > HEARTBEAT_S and not self.heartbeat_frozen:
                moving = [j for j in self.joints.values() if j.torque and j.target != j.cmd]
                if moving:
                    for j in moving:
                        j.target = j.cmd
                    self.log("warn", f"瀏覽器超過 {HEARTBEAT_S:.0f} 秒沒有回應，停止移動（維持目前姿勢）")
                self.heartbeat_frozen = True

            goals = {}
            step = self.speed * dt
            for name, j in self.joints.items():
                if not j.torque or self.estop_reason:
                    j.target = j.cmd = j.actual
                    continue
                if j.cmd is None or j.target is None:
                    continue
                diff = j.target - j.cmd
                if abs(diff) < 1e-6:
                    continue
                j.cmd += max(-step, min(step, diff))
                goals[j.info.servo_id] = self._servo_deg(name, j.cmd)
            if goals:
                self._write(goals)

    # ------------------------------------------------------------------ 電力
    def power_summary(self) -> dict:
        """舵機回報的電壓、電流彙總。電池電壓用舵機電壓的中位數推估（舵機直接吃 2S 電池，經驅動板）。"""
        with self.lock:
            if not self.connected:
                return {"available": False}
            volts = [j.voltage for j in self.joints.values() if j.voltage]
            currents = [j.current_ma for j in self.joints.values() if j.current_ma is not None]
            temps = [j.temperature for j in self.joints.values() if j.temperature is not None]
            watts = [
                j.voltage * j.current_ma / 1000.0
                for j in self.joints.values()
                if j.voltage and j.current_ma is not None
            ]
            if not volts:
                return {"available": False}
            battery = statistics.median(volts)
            return {
                "available": True,
                "battery_v": round(battery, 2),
                "cell_v": round(battery / 2, 3),
                "servo_v_min": min(volts),
                "servo_v_max": max(volts),
                "current_a": round(sum(currents) / 1000.0, 3) if currents else None,
                "power_w": round(sum(watts), 2) if watts else None,
                "temp_max_c": max(temps) if temps else None,
                "torque_on": sum(1 for j in self.joints.values() if j.torque),
                "flagged": [j.info.servo_id for j in self.joints.values() if j.status],
            }

    # ------------------------------------------------------------------ 狀態
    def snapshot(self) -> dict:
        def deg(v):
            return None if v is None else round(math.degrees(v), 2)

        with self.lock:
            joints = []
            for name, j in self.joints.items():
                joints.append(
                    {
                        "name": name,
                        "id": j.info.servo_id,
                        "zh": j.info.zh,
                        "group": j.info.group,
                        "lo_deg": deg(j.info.lo),
                        "hi_deg": deg(j.info.hi),
                        "actual_deg": deg(j.actual),
                        "target_deg": deg(j.target),
                        "cmd_deg": deg(j.cmd),
                        "torque": j.torque,
                        "temperature": j.temperature,
                        "voltage": j.voltage,
                        "load": None if j.load is None else round(j.load, 1),
                        "kp": j.kp,
                        "current_ma": j.current_ma,
                        "status": j.status or [],
                        "offset_deg": round(math.degrees(self.offsets[name]), 3),
                        "offset_saved_deg": round(math.degrees(self.offsets_saved.get(name, 0.0)), 3),
                    }
                )
            return {
                "mock": self.mock,
                "connected": self.connected,
                "estop": self.estop_reason,
                "alarms": [{"key": k, "level": lv, "message": m} for k, (lv, m) in self.alarms.items()],
                "speed_deg": round(math.degrees(self.speed)),
                "speed_choices": list(SPEED_CHOICES_DEG),
                "kp_choices": list(KP_CHOICES),
                "offsets_dirty": any(abs(self.offsets[n] - self.offsets_saved.get(n, 0.0)) > 1e-6 for n in self.offsets),
                "config_path": str(self.config_path),
                "torque_locked": sorted(self.torque_locked),
                "joints": joints,
                "poses": self.poses(),
                "limits": {
                    "temp_warn_c": TEMP_WARN_C,
                    "temp_stop_c": TEMP_STOP_C,
                    "volt_warn_v": VOLT_WARN_V,
                    "volt_stop_v": VOLT_STOP_V,
                    "heartbeat_s": HEARTBEAT_S,
                },
                "events": list(self.events)[-60:],
            }
