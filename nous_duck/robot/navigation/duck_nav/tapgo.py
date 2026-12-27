"""在控制台的家地圖上點一個位置，鴨子走過去：出發前的檢查、不確定度預估、位姿檔、任務鎖（ADR-0030）。

使用者 2026-12-20（整合線轉述原話）：「能做到讓我在家地圖上點位置，然後按啟動，鴨子就走到那個位置嗎？」→「開始做」。

控制台不 import 這個模組（它要 numpy、在 nav-venv），用命令列、JSON 進出呼叫（和 `duck_nav.homebase` 一樣）：

    python -m duck_nav.tapgo check --map M --at X,Y[,YAW]       # 點一下能不能去（ADR-0030 §2.1）
    python -m duck_nav.tapgo serve --map M                      # 常駐：stdin 一行 {"at": [x, y]}，stdout 一行 check 結果
    python -m duck_nav.tapgo pose show --map M                  # 現在的位姿與它從哪來（§5）
    python -m duck_nav.tapgo pose set-home --map M              # 「鴨子在家」：擺在起點記號上
    python -m duck_nav.tapgo pose set --map M --at X,Y,YAW      # 「在地圖上指定」
    python -m duck_nav.tapgo pose set-dock --map M              # 「鴨子在充電座上」（人確認；下一趟先直線出座）
    python -m duck_nav.tapgo run --map M --at X,Y[,YAW]         # 出發（ADR-0030 §4.2）
    python -m duck_nav.tapgo check|run --map M --place ID       # 去地圖上的地點（ADR-0032 §2.3）
    python -m duck_nav.tapgo check|run --map M --return-home --dock-installed   # 回充（ADR-0032 §2.4）
    python -m duck_nav.tapgo run ... --origin voice --mission-id ID             # 用說的出發（ADR-0032 §4.1.2）
    python -m duck_nav.tapgo places --map M                     # 地圖上的地點 id（給 duck-link `places`，只有 id）
    python -m duck_nav.tapgo where --map M                      # 現在在哪個地點、附近是哪個（給 duck-link `where`，只有 id）

- 回充沒給 `--dock-installed` 一律拒絕（`dock_not_installed`）。鴨子側沒有充電量測，回充一定以 `dock_failed` 結束。
- 結束碼：0 通過、1 檢查沒過（照常有 JSON）、2 用法錯或地圖讀不了（`error`）。
- **不寫 log**：地圖座標、位姿、路線只寫到 stdout 給呼叫的人（本機控制台），不印到 stderr、不記檔（真實地圖是私人資料）。
- 位姿檔 `<state>/pose.json`（0600，目錄 0700；`--state-dir`，預設 `~/duck/nav/state`）：真實地圖上的座標，只在 Pi 本機。
- 任務鎖 `<state>/mission.lock`（`flock`）：`run`（之後）與 SSH 手動跑的 `go` 拿；`check`、家分頁的 `set` 只查。

驗證層級：單元測試＋假 duckd（mock），合成地圖。沒在真實地圖、Pi、實機上跑過。
"""

from __future__ import annotations

import argparse
import contextlib
import fcntl
import json
import math
import os
import sys
import re
import time
from dataclasses import dataclass, replace
from pathlib import Path

from . import errand as ER
from .geometry import Pose2D, wrap
from .homebase import _atomic_write, load_map_with_home, read_home
from .localization import Localizer
from .mapfile import Dock, DuckMap, MapError
from .planner import CostMap, PlanError, plan_path
from .runner import default_socket, stage1_navigator, unix_request
from .speed import DEFAULT_SPEED, nav_speeds, read_speed
from .tagpredict import WHY as TAG_WHY, judge

POSE_FORMAT = "duck-pose"
POSE_FORMAT_VERSION = 1
DEFAULT_STATE_DIR = Path(os.environ.get("DUCK_NAV_STATE", str(Path.home() / "duck" / "nav" / "state")))
DEFAULT_TURN_RATE = 0.29
#: 距離上限（使用者 2026-12-20 選 10 m，ADR-0028 §6 第 3 項）
DEFAULT_MAX_DISTANCE = 10.0
#: 「鴨子在家」的不確定度：和現在每趟從起點出發一樣（ADR-0028 §2.4）
HOME_SIGMA_XY, HOME_SIGMA_YAW = 0.02, 0.05
#: 「在地圖上指定」的不確定度：C 線建議 0.10 m、5°，待使用者決定（ADR-0030 §9 第 2 題），命令列可改
SET_SIGMA_XY, SET_SIGMA_YAW = 0.10, math.radians(5.0)
#: 位姿寫入後，鏈輪里程或航向變化超過這些就當「有人開過或搬過」（ADR-0030 §5.2）
POSE_MAX_ODOM_M = 0.05
POSE_MAX_YAW = math.radians(3.0)
#: 點的地方站不下時，在這個範圍內找建議點
SUGGEST_RADIUS_M = 0.30
SUGGEST_TRIES = 25
#: 預估時每一步的時間
PREDICT_DT = 0.05

MESSAGES = {
    "busy": "已經有任務在跑",
    "lock_unreadable": "讀不到任務鎖（權限不對？），不知道有沒有任務在跑，先不動作",
    "operator_driving": "有人正在用控制台開車（或剛按停止，3 秒內）：等一下再啟動",
    "low_voltage": "電壓太低，身體程式剛停過車（{wait}）：請充電或換電池再出發",
    "tilt": "車身是歪的{deg}：請把鴨子扶正放平，等十幾秒再出發",
    "tilt_unknown": "讀不到車身傾角，不知道有沒有歪，不出發",
    "duckd_unreachable": "連不上鴨子的身體程式（duckd），不知道鴨子現在在哪",
    "pose_unknown": "不知道鴨子現在在哪：請先把鴨子擺回家按「鴨子在家」，或在地圖上指定",
    "outside_map": "點在地圖外",
    "unknown_area": "這裡地圖沒掃到",
    "forbidden": "這裡是禁區（或離禁區太近）",
    "not_standable": "離牆或家具太近，鴨子站不下",
    "already_here": "已經在這裡了",
    "no_path": "從現在位置過不去",
    "too_far_distance": "太遠：路徑 {length:.1f} m，超過上限 {limit:.0f} m",
    "too_far_uncertain": "太遠：只靠里程，大約走到 {reach:.1f} m 位置就會估不準（上限 {limit:.2f} m），不出發",
    "no_tag_to_localize": "回不去：沒有標籤可定位（{why}），只靠里程走到一半位置就會估不準，留在原地",
    "unknown_place": "地圖上沒有這個地點",
    "dock_not_installed": "充電座還沒設定成可以用（dock_installed 關著），不能自己回充",
    "no_dock": "不知道充電座在哪：請先在控制台的「鴨子的家」設定充電座位置",
    "voice_not_listening": "停止句沒在聽（{why}），用說的出發先不動",
    "no_dock_tags": "地圖上沒有貼在充電座上的標籤，沒辦法對準，這次不出發",
    "dock_tags_mixed": "地圖上充電座的標籤有的貼高、有的貼低，座前一次只看得到一種；請把沒在用的從地圖移除，這次不出發",
    "errand_place_only": "叫人起床只能去地圖上的地點或回充電座",
    "errand_needs_front_camera": "叫人起床一定要開前方鏡頭，這次不出發",
    "errand_needs_stop_phrase": "叫人起床一定要能用停止句停下（origin voice），這次不出發",
    "errand_fixed_speed": "叫人起床的速度是固定的，不能改",
}
POSE_WHY = {
    "no_file": "還沒有記錄過位置",
    "unreadable": "位置記錄壞掉了",
    "map_changed": "地圖換過版本",
    "rebooted": "Pi 重開過",
    "duckd_restarted": "身體程式重啟過",
    "moved": "記錄之後鴨子被開過或搬過",
    "no_heading": "讀不到陀螺儀航向",
    "heading_reset": "陀螺儀重新啟動過，不知道這段時間有沒有被轉動",
    "no_odometry": "讀不到鏈輪里程",
}


def _msg(code: str, **kw) -> str:
    return MESSAGES[code].format(**kw)


def _r(v, n: int = 3):
    return None if v is None else round(float(v), n)


# ------------------------------------------------------------------ 開機識別、duckd 狀態


def boot_id() -> str | None:
    """這次開機的識別：Linux 讀 `/proc/sys/kernel/random/boot_id`；macOS（本機預覽）用 `sysctl kern.boottime`；
    都沒有就回 None（兩邊都是 None 時視為同一次開機，重開機偵測失效，只剩里程比對）。"""
    try:
        return Path("/proc/sys/kernel/random/boot_id").read_text().strip() or None
    except OSError:
        pass
    try:
        import subprocess

        out = subprocess.run(["sysctl", "-n", "kern.boottime"], capture_output=True, text=True, timeout=2).stdout.strip()
        return f"darwin:{out}" if out else None
    except (OSError, subprocess.SubprocessError):
        return None


def low_voltage_hold(status: dict | None) -> float | None:
    """duckd 行駛中低電壓停車後的保留期（A 線 #288）：還在保留期就回剩幾秒，不在回 None。"""
    lv = (status or {}).get("low_voltage") if status and status.get("ok") else None
    rem = lv.get("hold_remaining_s") if isinstance(lv, dict) else None
    try:
        return float(rem) if rem is not None and float(rem) > 0 else None
    except (TypeError, ValueError):
        return None


def tilt_problem(status: dict | None) -> dict | None:
    """duckd 的傾角（A 線 #345）讓任務不能出發的原因：還沒解除或現在就歪著 → `tilt`；讀不到 → `tilt_unknown`。
    沒有 `tilt` 這個欄位（舊版 duckd）回 None：舊版沒有傾角保護，這裡不擋，照原本的規則。"""
    t = (status or {}).get("tilt") if status and status.get("ok") else None
    if not isinstance(t, dict):
        return None
    deg, stop = t.get("deg"), t.get("stop_deg")
    if t.get("latched") or (deg is not None and stop is not None and deg >= stop):
        return {"tilt": "tilt", "tilt_deg": deg}
    if not t.get("monitored") or deg is None:
        return {"tilt": "tilt_unknown", "tilt_deg": None}
    return None


def operator_driving(status: dict | None) -> bool:
    """人正在開車或剛按停（保留期）：duckd 的擁有者是操作者。這時任務一送 drive-cmd 就會被擋（ADR-0028 §2.3）。"""
    o = (status or {}).get("owner") if status and status.get("ok") else None
    return isinstance(o, dict) and o.get("source") == "operator"


def duckd_marks(status: dict | None) -> dict | None:
    """從 `drive-status` 取位姿檔要比對的值：鏈輪里程累計值與陀螺儀累積航向（度）。讀不到回 None。"""
    if not status or not status.get("ok"):
        return None
    od = status.get("odometry") or {}
    h = status.get("heading") or {}
    out = {"distance_m": od.get("distance_m"), "left_m": od.get("left_m"), "right_m": od.get("right_m"),
           "yaw_deg": h.get("yaw_deg") if h.get("ok") else None,
           "heading_epoch": h.get("epoch")}  # 陀螺儀第幾段航向（A 線 #363）；舊版 duckd 沒有，是 None
    return out


# ------------------------------------------------------------------ 位姿檔（ADR-0030 §5）


@dataclass
class PoseState:
    pose: Pose2D
    sigma_xy: float
    sigma_yaw: float
    source: str  # home / mission_end / user_set / dock_set
    updated_at: str | None = None
    #: **可能**停在充電座上（不是「已接上」、不是「在充電」：鴨子側沒有充電量測）。真的時下一趟先直線出座再規畫。
    #: 來源：控制台說「鴨子在充電座上」（`pose set-dock`）、回充倒退段走完卻等不到訊號、出座沒走完就結束。
    #: 位姿檔一失效（重開機、地圖改版、被開過或搬過）就跟著沒了；控制台重新設位姿也會清掉（ADR-0032 §2.4.1）。
    maybe_on_dock: bool = False
    #: 走到這裡的路上真的靠標籤修正成功過（回充電座的出發前檢查用，`tagpredict`）。
    #: 每趟怎麼更新見 `tag_seen_after`；人重新設位姿、Pi 重開機（位姿檔失效）就清掉。
    tag_seen: bool = False

    def to_json(self) -> dict:
        return {"pose": [_r(self.pose.x, 4), _r(self.pose.y, 4), _r(self.pose.yaw, 4)], "sigma_xy": _r(self.sigma_xy, 4),
                "sigma_yaw": _r(self.sigma_yaw, 4), "source": self.source, "updated_at": self.updated_at,
                "maybe_on_dock": self.maybe_on_dock, "tag_seen": self.tag_seen}


def pose_path(state_dir: Path) -> Path:
    return Path(state_dir) / "pose.json"


def _ensure_dir(d: Path) -> None:
    d.mkdir(parents=True, exist_ok=True)
    os.chmod(d, 0o700)


def write_pose(state_dir: Path, map_version: str, st: PoseState, marks: dict, boot: str | None,
               now: float | None = None) -> Path:
    """原子寫入位姿檔（0600）。`marks` 是寫入當下 duckd 的里程與航向（`duckd_marks`），之後用來判斷有沒有被動過。"""
    if marks is None or marks.get("distance_m") is None or marks.get("yaw_deg") is None:
        raise ValueError("寫位姿要有 duckd 當下的鏈輪里程與航向")
    _ensure_dir(Path(state_dir))
    now = time.time() if now is None else now
    st.updated_at = time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(now))
    body = {"format": POSE_FORMAT, "format_version": POSE_FORMAT_VERSION, "map_version": map_version, **st.to_json(),
            "duckd": {k: marks.get(k) for k in ("distance_m", "left_m", "right_m", "yaw_deg", "heading_epoch")},
            "boot_id": boot}
    p = pose_path(state_dir)
    _atomic_write(p, json.dumps(body, ensure_ascii=False, indent=1) + "\n")
    return p


def read_pose(state_dir: Path, map_version: str, marks: dict | None, boot: str | None) -> tuple[PoseState | None, str | None]:
    """讀位姿檔並和現在的 duckd 比對（ADR-0030 §5.2）。回傳 (位姿或 None, 不能用的原因代號或 None)。

    里程與航向在小範圍內變了（停車滑行、放鬆頭時的晃動）：位姿不動，不確定度加上變化量。"""
    p = pose_path(state_dir)
    if not p.exists():
        return None, "no_file"
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
        if d.get("format") != POSE_FORMAT:
            raise ValueError
        x, y, yaw = (float(v) for v in d["pose"])
        sxy, syaw = float(d["sigma_xy"]), float(d["sigma_yaw"])
        src = str(d["source"])
        saved = d["duckd"]
        s_dist, s_yaw = float(saved["distance_m"]), float(saved["yaw_deg"])
        if not all(math.isfinite(v) for v in (x, y, yaw, sxy, syaw, s_dist, s_yaw)):
            raise ValueError
    except (OSError, ValueError, KeyError, TypeError):
        return None, "unreadable"
    if d.get("map_version") != map_version:
        return None, "map_changed"
    if d.get("boot_id") != boot:
        return None, "rebooted"
    if marks is None:
        return None, "no_odometry"
    if marks.get("distance_m") is None:
        return None, "no_odometry"
    if marks.get("yaw_deg") is None:
        return None, "no_heading"
    dd = float(marks["distance_m"]) - s_dist
    if dd < -1e-6:
        return None, "duckd_restarted"
    if (marks.get("heading_epoch") or 0) != (saved.get("heading_epoch") or 0):
        # 陀螺儀重新初始化過（A 線 #363）：`yaw_deg` 的數字不變，中間被轉了多少沒有人知道，相減看不出來
        return None, "heading_reset"
    dyaw = abs(math.radians(float(marks["yaw_deg"]) - s_yaw))
    if dd > POSE_MAX_ODOM_M or dyaw > POSE_MAX_YAW:
        return None, "moved"
    return PoseState(Pose2D(x, y, yaw), sxy + dd, syaw + dyaw, src, d.get("updated_at"),
                     maybe_on_dock=d.get("maybe_on_dock") is True, tag_seen=d.get("tag_seen") is True), None


# ------------------------------------------------------------------ 任務鎖（ADR-0030 §4.4）


def lock_path(state_dir: Path) -> Path:
    return Path(state_dir) / "mission.lock"


@contextlib.contextmanager
def mission_lock(state_dir: Path):
    """拿任務鎖（不等待）；別人拿著就丟 `BlockingIOError`。行程結束時作業系統會自動放掉。"""
    _ensure_dir(Path(state_dir))
    fd = os.open(str(lock_path(state_dir)), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        raise
    try:
        yield
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def mission_locked(state_dir: Path) -> bool | None:
    """有沒有別人拿著任務鎖（只查，不留著）。目錄或鎖檔不存在＝沒有（False）。
    鎖檔在、但開不了（權限不對等）回 None＝不知道：呼叫的人要當成不能動（J 線 2026-12-20 提醒，比照讀不到 duckd 就不寫）。"""
    lp = lock_path(state_dir)
    if not lp.exists():
        return False
    try:
        fd = os.open(str(lp), os.O_RDWR)
    except OSError:
        return None
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    except OSError:
        return None
    finally:
        os.close(fd)  # 關掉 fd 會一併放掉剛才拿到的鎖
    return False


# ------------------------------------------------------------------ 預估（ADR-0030 §2.2）


@dataclass
class Prediction:
    sigma_m: float  # 走到終點時的位置不確定度
    reach_m: float | None  # 走到多遠就超過上限（不會超過＝None）
    time_s: float  # 預估的行走時間（原地轉＋直走）


def predict(duck_map: DuckMap, loc_cfg, start: Pose2D, sigma_xy: float, sigma_yaw: float, path: list,
            speed: float, turn_rate: float, goal_yaw: float | None = None, dt: float = PREDICT_DT) -> Prediction:
    """從現在的位姿與不確定度出發，沿規劃的折線推一遍定位器：每段先原地轉、再直走。不送指令、不碰 duckd。

    「未定位」的判斷和導航一樣（`Localizer.localized`：位置 sigma 0.30 m、航向 sigma 20°）。
    實際導航是邊走邊修方向，花的時間略短，所以這個預估偏保守（ADR-0030 §2.2）。"""
    loc = Localizer(duck_map, loc_cfg)
    loc.set_pose(start, sigma_xy, sigma_yaw)
    yaw, walked, t, reach = start.yaw, 0.0, 0.0, None

    def turn(to: float) -> None:
        nonlocal yaw, t
        d = wrap(to - yaw)
        for _ in range(int(abs(d) / turn_rate / dt)):
            loc.predict(dt, 0.0, 0.0, math.copysign(turn_rate, d), True)
            t += dt
        yaw = to

    for a, b in zip(path, path[1:]):
        seg = math.hypot(b[0] - a[0], b[1] - a[1])
        if seg < 1e-6:
            continue
        turn(math.atan2(b[1] - a[1], b[0] - a[0]))
        n = int(seg / speed / dt)
        for _ in range(n):
            loc.predict(dt, speed, 0.0, 0.0, True)
            t += dt
            walked += speed * dt
            if reach is None and not loc.localized:
                reach = walked
    if goal_yaw is not None:
        turn(goal_yaw)
        if reach is None and not loc.localized:
            reach = walked
    return Prediction(loc.pos_sigma, reach, t)


def point_along(path: list, dist: float) -> tuple[float, float]:
    """沿折線走 `dist` 公尺的那一點（超過就是終點）。"""
    left = dist
    for a, b in zip(path, path[1:]):
        seg = math.hypot(b[0] - a[0], b[1] - a[1])
        if seg >= left and seg > 0:
            f = left / seg
            return a[0] + f * (b[0] - a[0]), a[1] + f * (b[1] - a[1])
        left -= seg
    return tuple(path[-1])


# ------------------------------------------------------------------ 檢查（ADR-0030 §2.1）


class Checker:
    """一張地圖的檢查器：代價圖、導航設定只建一次（serve 連續用）。"""

    def __init__(self, duck_map: DuckMap, speed: float = DEFAULT_SPEED, turn_rate: float = DEFAULT_TURN_RATE,
                 max_distance: float = DEFAULT_MAX_DISTANCE):
        self.map = duck_map
        nav = stage1_navigator(duck_map, speed=speed, turn_rate=turn_rate)
        self.cfg = nav.cfg
        self.cm = CostMap(duck_map, self.cfg.planner)
        self.speed, self.turn_rate, self.max_distance = speed, turn_rate, max_distance
        self.limit = self.cfg.localizer.lost_pos_sigma

    # 單點的靜態檢查（不含規劃與預估）
    def _spot_problem(self, x: float, y: float) -> str | None:
        g = self.map.grid
        x0, y0, x1, y1 = self.map.bounds
        r, c = g.cell(x, y)
        if not (x0 <= x <= x1 and y0 <= y <= y1) or not g.inside(r, c):
            return "outside_map"
        z = self.map.zone_at(x, y)
        if z is not None and z.id.startswith("unknown"):
            return "unknown_area"
        if self.cm.forbidden_xy(x, y):
            return "forbidden"
        if self.cm.blocked_xy(x, y):
            return "not_standable"
        return None

    def check(self, start: PoseState | None, x: float, y: float, yaw: float | None = None, busy: bool = False,
              pose_why: str | None = None, suggest: bool = True, operator: bool | dict = False, here_ok: bool = False,
              use_tags: bool | None = None, dock_align: bool = False) -> dict:
        """`dock_align`：這趟有座前對位（推算時要替它留抬頭的時間）。`use_tags`：只給回充電座。True＝只算里程過不了時，改算路上的標籤（`tagpredict`，ADR-0037 §6）；False＝這趟沒開找標籤，
        過不了時說「沒有標籤可定位」；None＝照舊只算里程（去程、點地圖、沒開這些功能的回充）。"""
        out = {"ok": False, "code": None, "message": None, "goal": {"at": [_r(x, 4), _r(y, 4)], "yaw": _r(yaw, 4)},
               "start": None, "path": None, "length_m": None, "doors": [], "predicted_sigma_m": None, "reach_m": None,
               "predicted_time_s": None, "limit_sigma_m": self.limit, "suggest": None, "reach_at": None, "mock": self.map.synthetic}

        def fail(code: str, **kw) -> dict:
            out["code"], out["message"] = code, _msg(code, **kw)
            if code == "pose_unknown" and pose_why:
                out["pose_why"] = pose_why
                out["message"] += f"（{POSE_WHY.get(pose_why, pose_why)}）"
            return out

        if busy is None:
            return fail("lock_unreadable")
        if busy:
            return fail("busy")
        if isinstance(operator, dict) and operator.get("tilt"):
            deg = operator.get("tilt_deg")
            return fail(operator["tilt"], deg="" if deg is None else f"（現在 {deg:.0f}°）")
        if isinstance(operator, dict) and operator.get("low_voltage_hold_s") is not None:
            return fail("low_voltage", wait=f"約 {operator['low_voltage_hold_s']:.0f} 秒內不能開")
        if operator:
            return fail("operator_driving")
        if start is None:
            return fail("duckd_unreachable" if pose_why == "duckd_unreachable" else "pose_unknown")
        out["start"] = start.to_json()
        why = self._spot_problem(x, y)
        if why is not None:
            if suggest and why in ("unknown_area", "not_standable", "forbidden"):
                out["suggest"] = self._suggest(start, x, y, yaw)
            return fail(why)
        if math.hypot(x - start.pose.x, y - start.pose.y) < self.cfg.arrive_tol_m:
            if not here_ok:
                return fail("already_here")
            # 回充：已經在座前，接著轉身、倒退（不用走路）
            out.update(path=[[_r(x, 4), _r(y, 4)]], length_m=0.0, predicted_sigma_m=_r(start.sigma_xy), reach_m=None,
                       predicted_time_s=0.0, ok=True, message="可以出發：已經在充電座前")
            return out
        try:
            plan = plan_path(self.cm, (start.pose.x, start.pose.y), (x, y))
        except PlanError:
            return fail("no_path")
        out["path"] = [[_r(px, 4), _r(py, 4)] for px, py in plan.points]
        out["length_m"], out["doors"] = _r(plan.length_m), list(plan.doors)
        if plan.length_m > self.max_distance:
            return fail("too_far_distance", length=plan.length_m, limit=self.max_distance)
        pr = predict(self.map, self.cfg.localizer, start.pose, start.sigma_xy, start.sigma_yaw, plan.points,
                     self.speed, self.turn_rate, goal_yaw=yaw)
        out["predicted_sigma_m"], out["reach_m"], out["predicted_time_s"] = _r(pr.sigma_m), _r(pr.reach_m, 2), _r(pr.time_s, 1)
        if pr.reach_m is not None:
            out["reach_at"] = [_r(v, 4) for v in point_along(plan.points, pr.reach_m)]
        if pr.reach_m is not None or pr.sigma_m >= self.limit:
            if use_tags is not None:
                j = (judge(self.map, replace(self.cfg, dock_align=dock_align), self.cm, start.pose, start.sigma_xy, start.sigma_yaw, plan.points, self.speed, self.turn_rate,
                           yaw, start.tag_seen) if use_tags else {"ok": False, "why": "tags_off"})
                out["tag_check"] = {k: _r(v) if isinstance(v, float) else v for k, v in j.items()}
                if not j["ok"]:
                    return fail("no_tag_to_localize", why=TAG_WHY[j["why"]])
                # 只算里程會估不準的那一點不再適用
                out.update(ok=True, predicted_sigma_m=_r(j["end_m"]), reach_m=None, reach_at=None,
                           message=f"可以出發：路徑 {plan.length_m:.1f} m，路上靠標籤修正位置")
                return out
            return fail("too_far_uncertain", reach=pr.reach_m if pr.reach_m is not None else plan.length_m, limit=self.limit)
        out["ok"] = True
        out["message"] = f"可以出發：路徑 {plan.length_m:.1f} m，預估到達時位置誤差約 {pr.sigma_m:.2f} m"
        return out

    def _suggest(self, start: PoseState, x: float, y: float, yaw: float | None) -> list | None:
        """0.30 m 內、所有檢查都通過、離點最近的一點。"""
        res = self.map.grid.resolution
        n = int(SUGGEST_RADIUS_M / res)
        cands = []
        for i in range(-n, n + 1):
            for j in range(-n, n + 1):
                d = math.hypot(i, j) * res
                if 0 < d <= SUGGEST_RADIUS_M:
                    cands.append((d, x + i * res, y + j * res))
        cands.sort()
        tries = 0
        for _, cx, cy in cands:
            if self._spot_problem(cx, cy) is not None:
                continue
            tries += 1
            if self.check(start, cx, cy, yaw, suggest=False)["ok"]:
                return [_r(cx, 4), _r(cy, 4)]
            if tries >= SUGGEST_TRIES:
                break
        return None


# ------------------------------------------------------------------ 目的地：點、地點、回充（ADR-0030、ADR-0032）

#: 充電座：牆到觸點平面的距離（hardware/dock；同 homebase 的尺寸說明），倒退前的站位距離（同合成的家的 dock 段）。
#: **未校準**：兩個都取自 ADR-0004 設計 v0（照雙足畫的）。使用者 2026-12-21 說實體是履帶版、已做好，但沒量過；
#: 待 ADR-0032 §2.4.1 實機步驟第 1、2 步量過再改。不用改程式：`tapgo --dock-contact-m`、`--dock-staging-m`（由 duckd 帶）。
DOCK_CONTACT_FROM_WALL_M = 0.07
DOCK_STAGING_M = 0.5
DOCK_CONTACT_RANGE = (0.02, 0.20)
#: 出座：前進多遠、開多久（只算在往前開的時間）。**未校準**（導航核心的模擬值）；命令列可調（ADR-0032 §2.4.1）
UNDOCK_RANGE = (0.30, 1.00)
UNDOCK_TIMEOUT_RANGE = (5.0, 60.0)
DOCK_STAGING_RANGE = (0.30, 1.00)
#: 用控制台設的鴨子的家當充電座時的地點 id（事件的 `place`）；不是地圖本體 dock 段那個（真實地圖上那段是掃地機的舊座）
DOCK_PLACE = "dock"
#: 回充：倒退進座最多 3 次、每次最多約 40 s（導航核心），另加轉身、退出重試的時間
DOCK_EXTRA_S = 180.0
#: 途中停車找標籤多給的時間（s；一輪約 15～30 s，ADR-0037）
TAG_EXTRA_S = 120.0
#: 座前對位（`--dock-align`）多給的時間與時限上限：抬頭看遠、近兩次，對不準要轉身開出去重來（最多 2 次）。
#: 模擬 320 趟回程最久 719 s，原本的上限 600 s 會在座前截斷（dock-align-sim-2026-12-24.json）；沒開時照原本的上限
ALIGN_EXTRA_S = 400.0
ALIGN_TIME_MAX_S = 900.0
#: 在門口抬頭看一次多給的時間（s）
DOOR_LOOK_EXTRA_S = 10.0
#: duck-link 的 id 形狀（任務 id 由 duckd 給）
MISSION_ID_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,64}$")
#: 出發前讀 mission_listen：最舊幾秒還算數（ADR-0032 §4.1.2）、最多等多久
LISTEN_MAX_AGE_S = 1.0
LISTEN_WAIT_S = 1.0
LISTEN_POLL_S = 0.1


def dock_from_home(home: dict | None, contact_m: float = DOCK_CONTACT_FROM_WALL_M,
                   staging_m: float = DOCK_STAGING_M) -> Dock | None:
    """控制台設的鴨子的家（覆蓋檔的 `dock_wall`：牆點 x, y 與鴨子面向）→ 導航核心的充電座位姿。

    充電座位姿是觸點平面：牆點往房間 0.07 m，面向房間（同導航核心的座標：x 往房間為正）。
    沒有覆蓋檔、沒有 `dock_wall`：None。**沒有標籤**（`tag_id` -1）：第一階段沒有鏡頭對位（ADR-0032 §2.4.1 第 6 項）。"""
    if not home or not home.get("dock_wall"):
        return None
    wx, wy, f = (float(v) for v in home["dock_wall"])
    return Dock(DOCK_PLACE, Pose2D(wx + contact_m * math.cos(f), wy + contact_m * math.sin(f), wrap(f)), -1, staging_m)


def undock_end(dock: Dock, undock_m: float) -> Pose2D:
    """出座開完時機身原點的位姿（面向房間）：出發前檢查從這裡規畫，和導航核心出座後的規畫起點一樣。"""
    from .navigator import BASE_TO_CONTACT_M

    k = BASE_TO_CONTACT_M + undock_m
    d = dock.pose
    return Pose2D(d.x + k * math.cos(d.yaw), d.y + k * math.sin(d.yaw), d.yaw)


def dock_base(dock: Dock) -> Pose2D:
    """停在座上時機身原點的位姿（`Navigator.set_docked` 用的同一個位置）。"""
    return undock_end(dock, 0.0)


def home_dock_goal(duck_map: DuckMap, speed: float = DEFAULT_SPEED, turn_rate: float = DEFAULT_TURN_RATE) -> tuple[float, float, float]:
    """回充的第一段（走到座前、面向充電座）的目標點，和導航核心 `return_home` 算的一樣。地圖要有 `dock`。"""
    from .geometry import to_map

    nav = stage1_navigator(duck_map, speed=speed, turn_rate=turn_rate)
    d = duck_map.dock.pose
    gx, gy = to_map(d, nav.cfg.dock_far_m, nav._dock_pre_turn_offset())
    return gx, gy, wrap(d.yaw + math.pi)


def resolve_target(duck_map: DuckMap, *, at=None, place: str | None = None, return_home: bool = False,
                   dock_installed: bool = False, home: dict | None = None, speed: float = DEFAULT_SPEED,
                   turn_rate: float = DEFAULT_TURN_RATE, dock_contact_m: float = DOCK_CONTACT_FROM_WALL_M,
                   dock_staging_m: float = DOCK_STAGING_M) -> tuple[DuckMap, dict]:
    """目的地 → (要用的地圖, {kind, place, x, y, yaw})；不能去時 dict 只有 {kind, place, code}。
    回充時回傳的地圖換上控制台設的充電座（不改原本的地圖物件）。"""
    if return_home:
        t = {"kind": "return_home", "place": DOCK_PLACE}
        if not dock_installed:
            return duck_map, {**t, "code": "dock_not_installed"}
        dock = dock_from_home(home, dock_contact_m, dock_staging_m)
        if dock is None:
            return duck_map, {**t, "code": "no_dock"}
        m = replace(duck_map, dock=dock)
        x, y, yaw = home_dock_goal(m, speed, turn_rate)
        return m, {**t, "x": x, "y": y, "yaw": yaw}
    if place is not None:
        p = duck_map.places.get(place)
        if p is None:
            return duck_map, {"kind": "place", "place": place, "code": "unknown_place"}
        return duck_map, {"kind": "place", "place": place, "x": p.x, "y": p.y, "yaw": p.yaw}
    x, y, yaw = at
    return duck_map, {"kind": "point", "place": None, "x": x, "y": y, "yaw": yaw}


def target_json(t: dict) -> dict:
    """輸出用：只有種類與地點 id（座標另外在 `goal`）。"""
    return {"kind": t["kind"], "place": t.get("place")}


def listen_problem(status: dict | None, mission_id: str) -> str | None:
    """語音任務出發前：duckd 回報的 `mission_listen`（duck-voice 的 `mission_ack`）要 id 對得上、`listening: true`、
    `age_s` ≤ 1.0（ADR-0032 §4.1.2）。通過回 None，否則回原因（給訊息用）。`degraded` 只記錄、不擋（第 11 題選 c）。"""
    if not status or not status.get("ok"):
        return "duckd_unreachable"
    ml = status.get("mission_listen")
    if not isinstance(ml, dict):
        return "no_listen_report"
    if ml.get("id") != mission_id:
        return "other_mission"
    if ml.get("listening") is not True:
        return str(ml.get("reason") or "not_listening")
    age = ml.get("age_s")
    if not isinstance(age, (int, float)) or isinstance(age, bool) or not 0 <= age <= LISTEN_MAX_AGE_S:
        return "stale"
    return None


LISTEN_WHY = {
    "duckd_unreachable": "連不上身體程式",
    "no_listen_report": "身體程式沒有回報停止句的狀態",
    "other_mission": "回報的是別的任務",
    "stale": "停止句的回報太舊",
    "not_listening": "停止句偵測沒在跑",
    "disabled": "停止句偵測關著",
    "no_mic": "沒有麥克風",
    "model_not_loaded": "停止句模型沒載入",
    "starting": "停止句偵測還在啟動",
    "error": "停止句偵測出錯",
}


# ------------------------------------------------------------------ 命令列


def _out(obj: dict, stdout=None) -> None:
    (stdout or sys.stdout).write(json.dumps(obj, ensure_ascii=False) + "\n")
    (stdout or sys.stdout).flush()


def _parse_at(s: str, need_yaw: bool = False) -> tuple[float, float, float | None]:
    v = [float(t) for t in s.split(",")]
    if len(v) not in ((3,) if need_yaw else (2, 3)) or not all(math.isfinite(t) for t in v):
        raise ValueError("--at 要是 X,Y,YAW" if need_yaw else "--at 要是 X,Y 或 X,Y,YAW")
    return v[0], v[1], (v[2] if len(v) == 3 else None)


def current_pose(duck_map: DuckMap, state_dir: Path, request, boot: str | None) -> tuple[PoseState | None, str | None, dict | None, bool | dict]:
    """問 duckd、讀位姿檔（每次都重讀，不快取）。回傳 (位姿, 不能用的原因, duckd 的比對值, 人是不是正在開車)。"""
    status = request({"cmd": "drive-status"})
    marks = duckd_marks(status)
    if marks is None:
        return None, "duckd_unreachable", None, False
    st, why = read_pose(state_dir, duck_map.map_version, marks, boot)
    tilt = tilt_problem(status)
    if tilt is not None:  # 最優先：歪著時誰都不能開，要人來扶
        return st, why, marks, tilt
    hold = low_voltage_hold(status)
    if hold is not None:  # 低電壓保留期優先：這時擁有權已清掉，不能當成人在開車
        return st, why, marks, {"low_voltage_hold_s": hold}
    return st, why, marks, operator_driving(status)


#: `where` 的「附近」：從現在位置走得到、可通行距離（規畫器的路徑長，含禁區、繞牆）在這以內的最近地點
NEAR_M = 1.5
#: `places`／`where` 輸出只有這些鍵，值只有 id 字串、代碼字串、布林、null（不給座標、σ、距離、路徑、名稱；ADR-0032 §2.3）
PLACES_KEYS = frozenset({"ok", "places", "home", "mock"})
WHERE_KEYS = frozenset({"ok", "localized", "at", "near", "why", "mock"})


def places_out(duck_map: DuckMap, home: dict | None) -> dict:
    """地圖上的地點 id（照地圖順序，就是 `--place` 收的那些）＋控制台有沒有設充電座的位置（回充要用）。"""
    return {"ok": True, "places": list(duck_map.places), "home": dock_from_home(home) is not None,
            "mock": bool(duck_map.synthetic)}


def where_out(chk: Checker, st: PoseState | None, why: str | None) -> dict:
    """現在在哪個地點（`at`：在到點容許距離內）、附近是哪個（`near`：可通行距離 ≤ NEAR_M 的最近地點，不穿牆）。
    位姿不可用（沒有、讀不懂、地圖改版、重開機、被開過或搬過、σ 超過上限、問不到 duckd）一律 `localized:false`，不猜。"""
    out = {"ok": True, "localized": False, "at": None, "near": None, "why": None, "mock": bool(chk.map.synthetic)}
    if st is None:
        out["why"] = why or "pose_unknown"
        return out
    if st.sigma_xy >= chk.limit:
        out["why"] = "too_uncertain"
        return out
    out["localized"] = True
    x0, y0 = st.pose.x, st.pose.y
    best = None
    for pid, p in chk.map.places.items():
        d = math.hypot(p.x - x0, p.y - y0)
        if d > NEAR_M:  # 直線都超過，可通行距離只會更長：不規畫
            continue
        if d < chk.cfg.arrive_tol_m:
            length = d
        else:
            try:
                length = plan_path(chk.cm, (x0, y0), (p.x, p.y)).length_m
            except PlanError:
                continue
        if length <= NEAR_M and (best is None or length < best[0]):
            best = (length, pid, d)
    if best is not None:
        out["near"] = best[1]
        if best[2] < chk.cfg.arrive_tol_m:
            out["at"] = best[1]
    return out


@dataclass(frozen=True)
class DockCfg:
    """控制台設的充電座與出座參數（命令列帶進來；A 線 duckd 還沒帶這些）。數值都**未校準**（ADR-0032 §2.4.1）。"""
    home: dict | None = None
    contact_m: float = DOCK_CONTACT_FROM_WALL_M
    staging_m: float = DOCK_STAGING_M
    undock_m: float = 0.55
    undock_timeout_s: float = 15.0

    def dock(self) -> Dock | None:
        return dock_from_home(self.home, self.contact_m, self.staging_m)


def errand_problem(target: dict, origin: str, speed: float, turn_rate: float, has_front: bool) -> str | None:
    """叫人起床的限制（ADR-0035 §4.1）：不符合就不出發，不自己改成別的值。"""
    if target["kind"] not in ("place", "return_home"):
        return "errand_place_only"
    if not has_front:
        return "errand_needs_front_camera"
    if origin != "voice":
        return "errand_needs_stop_phrase"
    if abs(speed - ER.SPEED) > 1e-9 or abs(turn_rate - ER.TURN_RATE) > 1e-9:
        return "errand_fixed_speed"
    return None


def dock_tag_ids(duck_map: DuckMap) -> list[int]:
    """地圖上貼在充電座上的標籤（座前對位用）。"""
    from .dockalign import AlignConfig, dock_tags

    return sorted(dock_tags(duck_map, AlignConfig()))


def dock_tag_problem(duck_map: DuckMap) -> str | None:
    """座前對位要用的標籤行不行：問題代碼，沒問題是 None。"""
    from .dockalign import AlignConfig, dock_tags_mixed

    if not dock_tag_ids(duck_map):
        return "no_dock_tags"
    return "dock_tags_mixed" if dock_tags_mixed(duck_map, AlignConfig()) else None


def undock_prep(st: PoseState | None, dcfg: DockCfg) -> tuple[Dock | None, PoseState | None, str | None]:
    """位姿檔記著「可能在座上」：回傳 (充電座, 出發前檢查用的起點＝出座開完的位置, 問題代碼)。
    不在座上：(None, st, None)。在座上但控制台沒設充電座：(None, None, "no_dock")——不知道往哪出座，不出發。"""
    if st is None or not st.maybe_on_dock:
        return None, st, None
    dock = dcfg.dock()
    if dock is None:
        return None, None, "no_dock"
    return dock, replace(st, pose=undock_end(dock, dcfg.undock_m), maybe_on_dock=False), None


def tag_seen_after(events: list[dict], before: bool) -> bool:
    """這趟結束後的 `PoseState.tag_seen`：看到的標籤對不上 → 否；修正成功過 → 是；有找卻都沒看到 → 否；
    整趟都不需要找（或沒開找標籤）→ 沿用上一趟的，所以可能是好幾趟以前看到的。"""
    data = [e.get("data") or {} for e in events]
    looked = {d.get("detail") for d in data}
    if any(d.get("cause") == "tag_mismatch" for d in data):
        return False
    return "tag_fix" in looked or (before and "tag_not_seen" not in looked)


def return_uses_tags(homing: bool, errand: bool, tags_on: bool) -> bool | None:
    """`Checker.check` 的 `use_tags`。沒開找標籤的一般回充照舊（代碼也照舊）；委託單的回程說清楚是沒有標籤。"""
    return tags_on if homing and (tags_on or errand) else None


def _check_one(chk: Checker, state_dir: Path, request, boot, x, y, yaw, here_ok: bool = False,
               dcfg: DockCfg | None = None, use_tags: bool | None = None, dock_align: bool = False) -> dict:
    busy = mission_locked(state_dir)
    st, why, _, op = (None, None, None, False) if busy is not False else current_pose(chk.map, state_dir, request, boot)
    dock, st2, problem = undock_prep(st, dcfg or DockCfg())
    if problem is not None:
        out = chk.check(st, x, y, yaw, busy=busy, pose_why=why, operator=op, here_ok=here_ok)
        out.update(ok=False, code=problem, message=_msg(problem) + "（鴨子可能在充電座上，要知道充電座在哪才能先出座）")
        return out
    out = chk.check(st2, x, y, yaw, busy=busy, pose_why=why, operator=op, here_ok=here_ok, use_tags=use_tags,
                    dock_align=dock_align)
    out["undock_first"] = dock is not None
    return out


SERVE_IDLE_S = 120.0


def _lines(stdin, idle_s: float | None):
    """一行一行讀；是真的檔案（有 fileno）時，閒置超過 `idle_s` 就結束（不讓地圖一直待在記憶體裡）。"""
    try:
        fd = stdin.fileno()
    except (AttributeError, OSError, ValueError):
        fd = None
    if fd is None or idle_s is None:
        yield from stdin
        return
    import select

    while True:
        ready, _, _ = select.select([fd], [], [], idle_s)
        if not ready:
            return
        line = stdin.readline()
        if not line:
            return
        yield line


def _serve(chk: Checker, state_dir: Path, request, boot, stdin=None, stdout=None, idle_s: float | None = SERVE_IDLE_S, speed=None) -> int:
    """`speed`：每次點選時重讀巡航速度的函式，預估才會和接著出發的那一趟一致。"""
    for line in _lines(stdin or sys.stdin, idle_s):
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
            at = req["at"]
            if not isinstance(at, list) or len(at) not in (2, 3):
                raise ValueError("at 要是 [x, y] 或 [x, y, yaw]")
            vals = [float(v) for v in at]
            if not all(math.isfinite(v) for v in vals):
                raise ValueError("at 要是有限的數字")
            if speed is not None:
                chk.speed = speed()
            out = _check_one(chk, state_dir, request, boot, vals[0], vals[1], vals[2] if len(vals) == 3 else None)
            if "id" in req:
                out["id"] = req["id"]
        except (ValueError, KeyError, TypeError) as exc:
            out = {"ok": False, "error": {"code": "bad_input", "message": str(exc)}, "mock": chk.map.synthetic}
        _out(out, stdout)
    return 0


def _pose(op: str, duck_map: DuckMap, state_dir: Path, request, boot, at, sigma_xy: float, sigma_yaw: float,
          dcfg: DockCfg | None = None) -> tuple[int, dict]:
    if op == "show":
        st, why, _, _ = current_pose(duck_map, state_dir, request, boot)
        out = {"ok": st is not None, "known": st is not None, "busy": mission_locked(state_dir)}
        if st is None:
            code = "duckd_unreachable" if why == "duckd_unreachable" else "pose_unknown"
            out.update(code=code, pose_why=why, message=_msg(code) + ("" if why == "duckd_unreachable" else f"（{POSE_WHY.get(why, why)}）"))
        else:
            out.update(st.to_json(), message={"home": "在家", "mission_end": "上一趟的終點", "user_set": "你在地圖上指定的"}.get(st.source, st.source))
        return (0 if st is not None else 1), out
    locked = mission_locked(state_dir)
    if locked is not False:
        code = "busy" if locked else "lock_unreadable"
        return 1, {"ok": False, "code": code, "message": _msg(code)}
    marks = duckd_marks(request({"cmd": "drive-status"}))
    if marks is None or marks.get("distance_m") is None or marks.get("yaw_deg") is None:
        return 1, {"ok": False, "code": "duckd_unreachable", "message": _msg("duckd_unreachable") + "：沒有里程與航向就沒辦法記位置"}
    if op == "set-home":
        p = duck_map.places.get("start")
        if p is None or p.yaw is None:
            return 2, {"ok": False, "error": {"code": "no_start", "message": "地圖沒有起點（start，要有方向）"}}
        st = PoseState(Pose2D(p.x, p.y, p.yaw), HOME_SIGMA_XY, HOME_SIGMA_YAW, "home")
    elif op == "set-dock":
        # 「鴨子在充電座上」：人確認的（鴨子側沒有充電量測，自己判斷不了）。位置由控制台設的充電座推出，
        # 不確定度同「鴨子在家」（人擺的記號）。**未校準**：充電座位置是控制台點的、觸點距離沒量過
        dock = (dcfg or DockCfg()).dock()
        if dock is None:
            return 1, {"ok": False, "code": "no_dock", "message": _msg("no_dock")}
        st = PoseState(dock_base(dock), HOME_SIGMA_XY, HOME_SIGMA_YAW, "dock_set", maybe_on_dock=True)
    else:
        x, y, yaw = at
        chk = Checker(duck_map)
        why = chk._spot_problem(x, y)
        if why in ("outside_map", "not_standable", "unknown_area"):
            return 1, {"ok": False, "code": why, "message": _msg(why)}
        st = PoseState(Pose2D(x, y, wrap(yaw)), sigma_xy, sigma_yaw, "user_set")
    write_pose(state_dir, duck_map.map_version, st, marks, boot)
    back, bwhy = read_pose(state_dir, duck_map.map_version, marks, boot)
    if back is None:
        return 1, {"ok": False, "code": "write_verify_failed", "message": f"位置寫入後讀回失敗（{bwhy}）"}
    return 0, {"ok": True, "known": True, **back.to_json(), "written": True}


# ------------------------------------------------------------------ run（ADR-0030 §4.2、§6.2）

#: 任務時間上限：預估行走時間 × 1.5 ＋ 30 s，不超過導航原本的 600 s（ADR-0030 §4.1）
TIME_FACTOR, TIME_EXTRA_S, TIME_MAX_S = 1.5, 30.0, 600.0
PROGRESS_EVERY_S = 0.5

RESULT_ZH = {
    None: "到了",
    "operator_preempted": "你接手了，任務結束",
    "console_override": "有人在開車，任務結束",
    "stopped_externally": "被停止了（停止鈕、安全條件或電壓）",
    "dead_reckoning_limit": "位置估不準，停下來了",
    "tag_mismatch": "看到的標籤和估計的位置對不上，停下來了",
    "drive_mismatch": "履帶好像卡住或沒出力，停下來了",
    "odometry_lost": "讀不到鏈輪里程，停下來了",
    "imu_unavailable": "讀不到陀螺儀，停下來了",
    "estop": "緊急停止",
    "duckd_unreachable": "連不上身體程式，停下來了",
    "console_gone": "控制台斷了，任務取消",
    "timeout": "超過預估時間，停下來了",
    "conversation_timeout": "等講話結束等了 5 分鐘，先停在這裡",
    "internal_error": "導航程式出錯，已停車",
    "low_voltage": "電壓太低，停下來了，請充電或換電池",
    "tilt": "車身歪了，停下來了，請把鴨子扶正",
    "tilt_unknown": "讀不到車身傾角，停下來了",
    "local_voice": "聽到停止，任務取消",
    "voice_not_listening": "停止句沒在聽了，先停下來",
    "dock_failed": "沒有接上充電座",
    "dock_align": "看充電座上的標籤對不準，沒有接上，停在充電座附近",
    "undock_failed": "沒能開出充電座（往前開了一段時間還沒開出去，可能卡住了；下一趟會再先出座）",
}


def time_limit(predicted_s: float, max_s: float = TIME_MAX_S) -> float:
    return round(min(max_s, predicted_s * TIME_FACTOR + TIME_EXTRA_S), 1)


def _remaining(nav) -> float | None:
    m, pose = nav.mission, nav.loc.pose
    if m is None or m.plan is None or pose is None:
        return None
    pts = m.plan.points
    i = min(m.seg + 1, len(pts) - 1)
    d = math.hypot(pts[i][0] - pose.x, pts[i][1] - pose.y)
    for a, b in zip(pts[i:], pts[i + 1:]):
        d += math.hypot(b[0] - a[0], b[1] - a[1])
    return d


def _pose_json(nav, source: str) -> dict | None:
    pose = nav.loc.pose
    if pose is None:
        return None
    return PoseState(pose, nav.loc.pos_sigma, nav.loc.yaw_sigma, source).to_json()


def run_mission(duck_map: DuckMap, x: float, y: float, yaw: float | None, state_dir: Path, request, boot, *,
                emit, stop_requested=lambda: False, clock=time.monotonic, sleep=time.sleep,
                speed: float = DEFAULT_SPEED, turn_rate: float = DEFAULT_TURN_RATE, max_distance: float = DEFAULT_MAX_DISTANCE,
                odom_scale: float = 1.0, odom_cal: bool = False, front=None, rise_at_home: str = "auto",
                hour: int | None = None, fail_express: bool = True, settings_dir: Path | None = None,
                target: dict | None = None, origin: str = "console", mission_id: str | None = None,
                dock_cfg: DockCfg | None = None, tags=None, errand: bool = False, look=None, find_tags: bool | None = None,
                dock_align: bool = False) -> int:
    """拿鎖 → 再檢查一次 → `accepted` → 跑任務（20 Hz）→ 寫位姿檔 → `result`。`emit(dict)` 印一行 JSON。
    `stop_requested()` 為真（stdin EOF、SIGTERM）就取消任務（`console_gone`）。回傳結束碼。

    `target`：`resolve_target` 的結果（點、地點或回充；沒給就是 x, y, yaw 這一點）。回充時 `duck_map` 要是換上充電座的那份。
    `origin`／`mission_id`：ADR-0032 §4.1.2。語音任務（`voice`）出發前要讀到 duck-voice 正在聽停止句，否則 `voice_not_listening`。
    `dock_cfg`：控制台設的充電座與出座參數。位姿檔記著「可能在座上」時先直線出座（ADR-0032 §2.4.1），沒設充電座就不出發。
    `tags`：標籤觀測的來源（ADR-0037）；沒給＝不用標籤，行為不變。
    出發前的「太遠」檢查：去程只算里程；回充電座而且這趟會找標籤時，把路上的標籤算進去（`tagpredict`，ADR-0037 §6）。
    `look`：向感知端要標籤或門口觀測的收送（`look_link.LookLink`，預設不給）。
    `find_tags`：路上要不要停車找標籤；None＝有給標籤來源就找。
    `dock_align`：回充倒退前先看充電座上的標籤對準（`dockalign`），同時把原地轉的位移算進里程；兩件要一起開才有用。只給回充。
    打開時路上也會停車找標籤（出發前的檢查就是這樣算的）。
    `errand`：叫人起床的一趟（ADR-0035 批 5）：一定要有前方鏡頭、固定慢速、只收地點或回充；門口過不去時左右看清楚，
    結果多一段 `errand`（`errand.summarize`）。duckd 去一次、回一次，中間自己叫人。"""
    dcfg = dock_cfg or DockCfg()
    from .runner import (PHASE_PREPARING, NavRunner, RunnerConfig, home_rise,  # 延後 import：避免和 runner 互相 import
                         is_home_goal)

    target = target or {"kind": "point", "place": None, "x": x, "y": y, "yaw": yaw}
    homing = target["kind"] == "return_home"
    leg = "return" if homing else "go"
    beats = {"pre": 0}

    mock = duck_map.synthetic
    out_ok = [True]
    raw_emit = emit

    def emit(o: dict) -> None:
        """stdout 寫不出去（控制台關掉讀端：BrokenPipeError 等）就不再寫，交給迴圈當成控制台斷了。"""
        if not out_ok[0]:
            return
        try:
            raw_emit(o)
        except (OSError, ValueError):
            out_ok[0] = False

    def result(ok: bool, code=None, message=None, **kw) -> int:
        kw.setdefault("mission_id", mission_id)
        if errand:  # 還沒出發就結束的都走這裡；出發後的由下面算好帶進來
            kw.setdefault("errand", ER.summarize(leg, started=False, ok=False, cause=kw.get("cause")))
            if not ok:  # duckd 只看 cause（tilt、tilt_unknown 會關掉總開關）：沒出發的原因也放進去
                kw["cause"] = kw.get("cause") or code
        emit({"type": "result", "ok": ok, "code": code, "reason": kw.pop("reason", None), "cause": kw.pop("cause", None),
              "message": message, "pose": kw.pop("pose", None), "travel_m": kw.pop("travel_m", None),
              "final_yaw": kw.pop("final_yaw", None), "target": target_json(target), "origin": origin, "mock": mock, **kw})
        return 0 if ok else 1

    def pre_beat() -> None:
        """出發前的任務心跳（語音任務：接續 duckd 自己送的那段，同一個 id；ADR-0032 §4.1.2「交接」）。"""
        if mission_id is None:
            return
        beats["pre"] += 1
        request({"cmd": "mission", "id": mission_id, "origin": origin, "phase": PHASE_PREPARING, "ttl_s": 1.0})

    def pre_fail(code: str, message: str, **kw) -> int:
        if beats["pre"]:
            request({"cmd": "mission", "id": mission_id, "release": True})
        return result(False, code, message, **kw)

    if errand:
        bad = errand_problem(target, origin, speed, turn_rate, front is not None)
        if bad is not None:
            return result(False, bad, _msg(bad))
    if "code" in target:  # 目的地本身不行（地點不存在、回充沒打開、沒有充電座）：不拿鎖、不動
        return result(False, target["code"], _msg(target["code"]))
    if dock_align and (bad := dock_tag_problem(duck_map)) is not None:
        return result(False, bad, _msg(bad))

    try:
        lock = mission_lock(state_dir)
        lock.__enter__()
    except BlockingIOError:
        return result(False, "busy", _msg("busy"))
    except OSError:
        return result(False, "lock_unreadable", _msg("lock_unreadable"))
    from .runner import voice_stop as _voice_stop

    def status_baseline() -> tuple:
        st0 = request({"cmd": "drive-status"})
        st0 = st0 if isinstance(st0, dict) and st0.get("ok") else {}
        return st0.get("voice_stop"), st0.get("last_stop")

    def pre_voice_stop(status) -> dict | None:
        """出發前（執行器還沒建立）被本機語音停下：duckd 已經停車、記了 voice_stop（ADR-0032 §4.1.2）。"""
        return _voice_stop(status, baseline, mission_id, id_unique=mission_id is not None)

    def stopped_before_start(vs: dict) -> int:
        return pre_fail("cancelled", RESULT_ZH[vs["cause"]], reason="cancelled", cause=vs["cause"], voice_stop=vs)

    try:
        baseline = status_baseline()
        pre_beat()
        x, y, yaw = target["x"], target["y"], target["yaw"]
        chk = Checker(duck_map, speed=speed, turn_rate=turn_rate, max_distance=max_distance)
        st, why, _, op = current_pose(duck_map, state_dir, request, boot)
        dock, st_chk, problem = undock_prep(st, dcfg)
        if problem is not None:
            return pre_fail(problem, _msg(problem) + "（鴨子可能在充電座上，要知道充電座在哪才能先出座）")
        if dock is not None:
            duck_map = replace(duck_map, dock=dock)  # 出座照控制台設的充電座（不用地圖本體的 dock 段）
        find_tags = dock_align or (tags is not None or (look is not None and look.want_tags) if find_tags is None else find_tags)
        c = chk.check(st_chk, x, y, yaw, pose_why=why, operator=op, suggest=False, here_ok=homing,
                      use_tags=return_uses_tags(homing, errand, find_tags), dock_align=dock_align)
        if not c["ok"]:
            return pre_fail(c["code"], c["message"], **{k: c[k] for k in ("pose_why", "tag_check") if k in c})
        if origin == "voice":
            # 停止句要在聽才出發（ADR-0032 §4.1.2 缺口 2）：送一次心跳，等 duck-voice 回 ack、duckd 回報（最多 1 s）
            pre_beat()
            t_end, lp = clock() + LISTEN_WAIT_S, "no_listen_report"
            while True:
                ls = request({"cmd": "drive-status"})
                vs = pre_voice_stop(ls)
                if vs is not None:
                    return stopped_before_start(vs)
                lp = listen_problem(ls, mission_id)
                if lp is None or clock() >= t_end:
                    break
                sleep(LISTEN_POLL_S)
            if lp is not None:
                return pre_fail("voice_not_listening", _msg("voice_not_listening", why=LISTEN_WHY.get(lp, lp)), listen_why=lp)
        vs = pre_voice_stop(request({"cmd": "drive-status"}))
        if vs is not None:
            return stopped_before_start(vs)
        door_look = errand and look is not None and look.want_door
        limit = time_limit(c["predicted_time_s"] + (DOCK_EXTRA_S / TIME_FACTOR if homing else 0.0)
                           + (dcfg.undock_timeout_s / TIME_FACTOR if dock is not None else 0.0)
                           + (TAG_EXTRA_S / TIME_FACTOR if find_tags else 0.0)
                           + (DOOR_LOOK_EXTRA_S / TIME_FACTOR if door_look else 0.0)
                           + (ALIGN_EXTRA_S / TIME_FACTOR if dock_align else 0.0), **({"max_s": ALIGN_TIME_MAX_S} if dock_align else {}))
        nav = stage1_navigator(duck_map, **nav_speeds(speed), turn_rate=turn_rate, dr_max_distance_m=max_distance,
                               mission_timeout_s=limit, odom_scale=odom_scale, odom_scale_calibrated=odom_cal,
                               front_vision=front is not None, door_check=errand, door_look=door_look, tag_localization=find_tags, undock_m=dcfg.undock_m,
                               undock_timeout_s=dcfg.undock_timeout_s, dock_confirm_origin=origin,
                               **({"dock_align": True, "odom_turn_shift": True} if dock_align else {}))
        # 到點放開看路：回到家照 --rise-at-home（auto：休息時段不抬），其他地點抬頭進入對話姿勢
        # 醒著時段讀設定 head.awake_start／awake_end（ADR-0031）；Pi 沒對時當成休息
        home_goal = homing or is_home_goal(duck_map, x, y)
        arrive_rise = home_rise(rise_at_home, hour, settings_dir=settings_dir) if home_goal else True
        # 失敗時的頭暈表情與音效（ADR-0029 §8.8）：控制台開的任務沒有 Nous，由執行器做；Nous 下的任務用 --no-fail-express
        runner = NavRunner(nav, request, clock=clock, front=front, tags=tags, look=look, arrive_rise=arrive_rise, stop_baseline=baseline,
                           cfg=RunnerConfig(fail_express=fail_express and not errand, origin=origin, mission_id=mission_id))
        if homing:
            r = runner.begin_home(st.pose, st.sigma_xy, st.sigma_yaw, on_dock=dock is not None)
        else:
            r = runner.begin_point(x, y, yaw, st.pose, st.sigma_xy, st.sigma_yaw, on_dock=dock is not None)
        if r.get("status") != "accepted":
            return pre_fail("rejected", f"導航沒有接受這個任務（{r.get('reason')}）")
        emit({"type": "accepted", **{k: c[k] for k in ("start", "goal", "path", "length_m", "doors", "predicted_sigma_m",
                                                       "predicted_time_s")}, "time_limit_s": limit, "speed_mps": speed,
              "undock_first": dock is not None, "target": target_json(target), "origin": origin, "mission_id": runner.beat_id(), "mock": mock})
        period = 1.0 / runner.cfg.hz
        t0 = clock()
        next_progress, n_ev = t0, 0
        try:
            while not runner.result.done:
                if stop_requested() or not out_ok[0]:
                    # stdin 被關（duckd 在語音停車後 3.5 s 也會關）：先看是不是本機語音停車，是就用那個原因
                    cause = runner._voice_stop(request({"cmd": "drive-status"})) if stop_requested() else None
                    _safe_abort(runner, cause or "console_gone")
                    break
                runner.tick()
                for e in runner.result.events[n_ev:]:
                    emit({"type": "event", **e, "mock": mock})
                n_ev = len(runner.result.events)
                now = clock()
                if now >= next_progress and not runner.result.done:
                    next_progress = now + PROGRESS_EVERY_S
                    pj = _pose_json(nav, "mission")
                    emit({"type": "progress", "phase": nav.event_phase(),
                          "pose": pj and pj["pose"], "sigma_xy": pj and pj["sigma_xy"], "sigma_yaw": pj and pj["sigma_yaw"],
                          "travel_m": round(nav._dr_distance, 3), "remaining_m": _r(_remaining(nav), 2),
                          # 不計入任務時限的累計等待（回充確認窗、停著等對話）：duckd 的外層時限要跟著加
                          "paused_s": round(nav.paused_s, 1),
                          # 等對話超過 10 s 又接著走的累計次數：duckd 看到變大就播「我繼續走了」，導航不等它
                          "resumes": nav.resumes, "waiting": "conversation" if nav.talk_waiting else None, "t": round(now - t0, 2), "mock": mock})
                sleep(period)
        except Exception as exc:  # noqa: BLE001  迴圈裡任何例外都要先停車，再照樣寫位姿、印 result（整合線 2026-12-20）
            print(f"任務迴圈出錯，停車：{exc!r}", file=sys.stderr)
            _safe_abort(runner, "console_gone" if not out_ok[0] or isinstance(exc, (BrokenPipeError, ConnectionResetError)) else "internal_error")
        for e in runner.result.events[n_ev:]:
            emit({"type": "event", **e, "mock": mock})
        res = runner.result
        done_ev = next((e for e in reversed(res.events) if e.get("event") in ("mission_done", "mission_failed")), None)
        data = (done_ev or {}).get("data") or {}
        # 「可能在座上」（ADR-0032 §2.4.1，整合線 2026-12-24 定、往保守方向）：
        # 出座沒開完就結束（被停、被擋、失敗）、回充倒退段走完卻等不到訊號（最後一次不退出來）、回充成功。
        # 倒退段沒走完（被停、被擋、逾時）不記。寧可多出座一次，也不要在扶手之間原地轉
        undocked = any(e.get("event") == "undocked" for e in res.events)
        maybe_on_dock = ((dock is not None and not undocked) or (homing and (res.ok or nav.maybe_on_dock))
                         or (homing and res.reason == "dock_failed" and data.get("reached_contact") is True))
        # 位姿檔：完成、失敗、取消都寫終點的估計與當時的不確定度（下一趟接著算，ADR-0030 §5.1）
        tag_seen = tag_seen_after(res.events, st.tag_seen)
        end = (PoseState(nav.loc.pose, nav.loc.pos_sigma, nav.loc.yaw_sigma, "mission_end", maybe_on_dock=maybe_on_dock, tag_seen=tag_seen)
               if nav.loc.pose is not None else None)
        written = False  # 讀不到 duckd 或寫不了：下一趟會判成不知道位置（照實，不寫猜的）
        try:
            marks = duckd_marks(request({"cmd": "drive-status"}))
            if end is not None and marks and marks.get("distance_m") is not None and marks.get("yaw_deg") is not None:
                write_pose(state_dir, duck_map.map_version, end, marks, boot)
                written = True
        except Exception as exc:  # noqa: BLE001
            print(f"位姿檔寫不了：{exc!r}", file=sys.stderr)
        last = nav.last_mission
        if res.ok:
            key = None
        elif res.cause is not None and res.cause in RESULT_ZH:
            key = res.cause
        else:
            key = res.reason if res.reason in RESULT_ZH and res.reason is not None else "__other__"
        msg = RESULT_ZH.get(key) or f"沒有完成（{res.reason}，{res.cause}）"
        if res.ok and homing:
            msg = "接上充電座了" + ("（充電座的插座量到在供電）" if data.get("charging_signal") == "dock_plug" else "")
        elif key == "dock_failed" and data.get("detail") == "no_charging_signal":
            msg += "（等不到充電訊號：" + ("等過充電座插座的讀值，還是沒有確認到）" if any(
                r.get("opened") for r in data.get("dock_confirm") or []) else "鴨子側還沒有充電量測，插座的讀值也用不了，倒退到底也確認不了）")
        extra = {} if look is None else {"look": look.stats}
        if dock_align:
            looks = [e["data"] for e in res.events if (e.get("data") or {}).get("detail") == "dock_align" and "at" in e["data"]]
            extra["dock_align"] = {"realigns": None if last is None else last.align_retries,
                                   "looks": [{k: q.get(k) for k in ("at", "result", "tags", "lateral_mm", "end_95_mm")} for q in looks]}
        if errand:
            trusted = nav.loc.pose is not None and nav.loc.localized
            info = ER.summarize(leg, started=True, ok=res.ok, reason=res.reason, cause=res.cause, data=data, duck_map=duck_map,
                                pose=nav.loc.pose, trusted=trusted, goal_xy=None if homing else (x, y),
                                near=nav.where()["place"] if trusted else None, sigma=nav.loc.pos_sigma)
            extra["errand"] = info
            # 失敗表情與音效：停在門口還要叫人，不做；休息時段不出聲（ADR-0035 §4.4）
            if fail_express and info["call"] == "none" and home_rise("auto", hour, settings_dir=settings_dir):
                runner.cfg = replace(runner.cfg, fail_express=True)
                runner._fail_express()
        travel = round(nav._dr_distance, 2)
        if not res.ok and key in ("dead_reckoning_limit", "timeout", "drive_mismatch"):
            msg += f"（走了 {travel:.1f} m）"
        code = result(res.ok, None, msg, reason=res.reason, cause=res.cause,
                      pose=None if end is None else end.to_json(), travel_m=travel,
                      final_yaw=data.get("final_yaw") if yaw is not None and not homing else None, pose_written=written,
                      mission_id=mission_id or (None if last is None else last.mission_id), head_look=res.head_look,
                      fail_express=res.fail_express, mission_beat=res.mission_beat, voice_stop=res.voice_stop,
                      phases=res.phases, undock_first=dock is not None, undocked=undocked, maybe_on_dock=maybe_on_dock,
                      **({"dock": {k: data.get(k) for k in ("detail", "attempts", "charging", "charging_signal_mock",
                                                            "reached_contact", "docked", "charging_signal",
                                                            "dock_confirm")}} if homing else {}), **extra, **res.power)
        return code if out_ok[0] else (code or 1)
    finally:
        lock.__exit__(None, None, None)


def _safe_abort(runner, cause: str) -> None:
    """取消任務並送 drive-stop；取消本身再出錯時，至少直接送一次 drive-stop（duckd 的 0.3 s deadman 是最後一層）。"""
    try:
        runner._abort(cause)
    except Exception as exc:  # noqa: BLE001
        print(f"取消任務時又出錯：{exc!r}，直接送 drive-stop", file=sys.stderr)
        try:
            runner.request({"cmd": "drive-stop", "source": "mission"})
        except Exception:  # noqa: BLE001
            pass
        runner._finish(False, "cancelled", cause)


def main(argv=None, request=None, boot: str | None | bool = False, stdin=None, stdout=None) -> int:
    """`request`、`boot`、`stdin`、`stdout` 給測試注入（假 duckd、假的開機 id）。"""
    ap = argparse.ArgumentParser(prog="python -m duck_nav.tapgo", description="點地圖出發：check／serve／pose，JSON 輸出（ADR-0030）")
    ap.add_argument("action", choices=["check", "serve", "pose", "run", "places", "where"])
    ap.add_argument("pose_op", nargs="?", choices=["show", "set-home", "set", "set-dock"], help="pose 的子命令")
    ap.add_argument("--map", required=True, type=Path, help="本機的 .duckmap.json（旁邊的鴨子的家覆蓋檔會套上）")
    ap.add_argument("--home", type=Path, help="鴨子的家覆蓋檔（預設地圖旁的 <名稱>.home.json）")
    ap.add_argument("--at", help="check／run：X,Y[,YAW]；pose set：X,Y,YAW（m、m、rad）")
    ap.add_argument("--place", help="check／run：地圖上的地點 id（ADR-0032 §2.3；用地點的朝向）")
    ap.add_argument("--return-home", action="store_true",
                    help="check／run：回充（走到座前、轉身、倒退進座、等充電訊號；ADR-0032 §2.4）。充電座位置取自控制台設的鴨子的家")
    ap.add_argument("--dock-installed", action="store_true",
                    help="check／run：充電座已設定成可以用（duckd 的 dock_installed）。沒給時 --return-home 一律拒絕（dock_not_installed）")
    ap.add_argument("--dock-contact-m", type=float, default=DOCK_CONTACT_FROM_WALL_M,
                    help="check／run --return-home：牆到充電座觸點的距離（m，未校準，預設 0.07；ADR-0032 §2.4.1）")
    ap.add_argument("--dock-staging-m", type=float, default=DOCK_STAGING_M,
                    help="check／run --return-home：倒退前的站位離觸點多遠（m，未校準，預設 0.5）")
    ap.add_argument("--undock-m", type=float, default=DockCfg.undock_m,
                    help="run：可能在充電座上時，先直線往前開多遠才算出座（m，未校準，預設 0.55；ADR-0032 §2.4.1）")
    ap.add_argument("--undock-timeout-s", type=float, default=DockCfg.undock_timeout_s,
                    help="run：出座最多往前開多久（s，只算在往前開的時間，未校準，預設 15）")
    ap.add_argument("--origin", choices=["console", "voice"], default="console",
                    help="run：任務從哪來（ADR-0032 §4.1.2）。voice：出發前要讀到停止句正在聽，要給 --mission-id")
    ap.add_argument("--mission-id", help="run：任務 id（duckd 給的；任務心跳與事件的 request_id 都用它）")
    ap.add_argument("--state-dir", type=Path, default=DEFAULT_STATE_DIR, help="位姿檔與任務鎖的目錄（預設 ~/duck/nav/state）")
    ap.add_argument("--socket", default=default_socket())
    ap.add_argument("--speed", type=float, help="巡航速度（m/s）；沒給就讀設定的導航速度，讀不到用 0.06；--errand 固定 0.06")
    ap.add_argument("--turn-rate", type=float, default=DEFAULT_TURN_RATE)
    ap.add_argument("--max-distance", type=float, default=DEFAULT_MAX_DISTANCE)
    ap.add_argument("--sigma-xy", type=float, default=SET_SIGMA_XY, help="pose set 的位置不確定度（m）")
    ap.add_argument("--sigma-yaw-deg", type=float, default=math.degrees(SET_SIGMA_YAW), help="pose set 的航向不確定度（度）")
    ap.add_argument("--odom-cal", type=Path, help="run：鏈輪里程比例的本機校正檔（同 duck_nav.runner）")
    ap.add_argument("--front-camera", action="store_true",
                    help="run（check 只在 --errand 時看有沒有給）：用前方鏡頭的障礙資料（ADR-0029，收 UDP 127.0.0.1:8796）；倒退沒有鏡頭保護；沒給＝第一階段，沒有鏡頭保護")
    ap.add_argument("--find-tags", action="store_true",
                    help="check／run：停車抬頭找地圖上的標籤來修正位置（ADR-0037，預設關；向 camera_service --tags 要，沒有回覆就照舊用里程走）。"
                         "run 要 --front-camera；check 帶了，回充電座的「太遠」檢查會把路上的標籤算進去")
    ap.add_argument("--dock-align", action="store_true",
                    help="check／run --return-home：倒退進座前先停車抬頭，看充電座上的標籤對準；對不準就不倒退（dockalign，預設關；"
                         "向 camera_service --tags 要）。run 要 --front-camera；check 只查地圖上有沒有貼在充電座上的標籤")
    ap.add_argument("--door-look", action="store_true",
                    help="run --errand：門看起來關著時再抬頭看上方通不通（ADR-0035 §6.1，預設關；向 camera_service --door-view 要）")
    ap.add_argument("--errand", action="store_true",
                    help="check／run：叫人起床的一趟（ADR-0035，預設關）。只收 --place 或 --return-home，一定要 --front-camera，速度固定；"
                         "run 另外要 --origin voice，結果行多一段 errand")
    ap.add_argument("--rise-at-home", choices=["auto", "yes", "no"], default="auto",
                    help="run：目的地是鴨子的家時到了抬不抬頭（auto＝醒著時段抬、休息時段與 Pi 沒對時不抬，ADR-0031）；其他地點一律抬頭")
    ap.add_argument("--settings-dir", type=Path, default=None,
                    help="設定資料夾（讀導航速度；run 另外讀醒著時段 head.awake_start／awake_end；預設 $DUCK_SETTINGS_DIR 或 ~/duck/settings）")
    ap.add_argument("--no-fail-express", action="store_true",
                    help="run：看不清楚或繞不過失敗時不做頭暈表情與音效（ADR-0029 §8.8；Nous 下的任務用）")
    a = ap.parse_args(argv)
    # run 每拍都問 duckd：逾時要短（同執行器 0.2 s），不然一次卡住就拖過 deadman；其他動作一次一問，給 1 s
    request = request or unix_request(a.socket, timeout=0.2 if a.action == "run" else 1.0)
    boot = boot_id() if boot is False else boot
    try:
        if (a.action == "pose") != (a.pose_op is not None):
            raise ValueError("pose 要接 show／set-home／set；其他動作不接子命令")
        at = None
        if a.action in ("check", "run"):
            if sum((a.at is not None, a.place is not None, a.return_home)) != 1:
                raise ValueError("--at、--place、--return-home 要給其中一個")
            if a.at is not None:
                at = _parse_at(a.at)
        elif a.pose_op == "set":
            if not a.at:
                raise ValueError("要給 --at")
            at = _parse_at(a.at, need_yaw=True)
        if a.action != "run" and (a.origin != "console" or a.mission_id is not None):
            raise ValueError("--origin、--mission-id 只給 run")
        if a.mission_id is not None and not MISSION_ID_RE.match(a.mission_id):
            raise ValueError("--mission-id 只能用英數字與 _ . : -，最長 64 字")
        if not (DOCK_CONTACT_RANGE[0] <= a.dock_contact_m <= DOCK_CONTACT_RANGE[1]
                and DOCK_STAGING_RANGE[0] <= a.dock_staging_m <= DOCK_STAGING_RANGE[1]):
            raise ValueError(f"--dock-contact-m 要在 {DOCK_CONTACT_RANGE[0]}～{DOCK_CONTACT_RANGE[1]} m、"
                             f"--dock-staging-m 要在 {DOCK_STAGING_RANGE[0]}～{DOCK_STAGING_RANGE[1]} m")
        if not (UNDOCK_RANGE[0] <= a.undock_m <= UNDOCK_RANGE[1]
                and UNDOCK_TIMEOUT_RANGE[0] <= a.undock_timeout_s <= UNDOCK_TIMEOUT_RANGE[1]):
            raise ValueError(f"--undock-m 要在 {UNDOCK_RANGE[0]}～{UNDOCK_RANGE[1]} m、"
                             f"--undock-timeout-s 要在 {UNDOCK_TIMEOUT_RANGE[0]:.0f}～{UNDOCK_TIMEOUT_RANGE[1]:.0f} s")
        if a.errand and a.action not in ("check", "run"):
            raise ValueError("--errand 只給 check、run")
        if a.find_tags and not (a.action == "check" or (a.action == "run" and a.front_camera)):
            raise ValueError("--find-tags 只給 check、run，run 還要 --front-camera（用同一個鏡頭）")
        if a.dock_align and not (a.return_home and (a.action == "check" or (a.action == "run" and a.front_camera))):
            raise ValueError("--dock-align 只給 check、run 的 --return-home，run 還要 --front-camera（用同一個鏡頭）")
        if a.door_look and not (a.action == "run" and a.errand):
            raise ValueError("--door-look 只給 run --errand")
        if a.origin == "voice" and a.mission_id is None:
            raise ValueError("--origin voice 要給 --mission-id（duckd 給的任務 id）")
        if not (0 < a.sigma_xy <= 1.0 and 0 < a.sigma_yaw_deg <= 45):
            raise ValueError("--sigma-xy 要在 0～1 m、--sigma-yaw-deg 要在 0～45 度")
        duck_map, hp = load_map_with_home(a.map, a.home)
        home_doc = read_home(hp) if hp is not None and a.action != "serve" else None
        dcfg = DockCfg(home_doc, a.dock_contact_m, a.dock_staging_m, a.undock_m, a.undock_timeout_s)
    except (OSError, ValueError, MapError) as exc:
        _out({"ok": False, "error": {"code": "usage", "message": str(exc)}, "mock": None}, stdout)
        return 2
    if a.action == "places":
        _out(places_out(duck_map, home_doc), stdout)
        return 0
    if a.action == "pose":
        code, out = _pose(a.pose_op, duck_map, a.state_dir, request, boot, at, a.sigma_xy, math.radians(a.sigma_yaw_deg),
                          dcfg)
        out.setdefault("mock", duck_map.synthetic)
        _out(out, stdout)
        return code
    target, follow = None, a.speed is None and not a.errand
    if a.speed is None:
        a.speed = ER.SPEED if a.errand else read_speed(a.settings_dir)
    try:
        if a.action in ("check", "run"):
            duck_map, target = resolve_target(duck_map, at=at, place=a.place, return_home=a.return_home,
                                              dock_installed=a.dock_installed, home=home_doc, speed=a.speed,
                                              turn_rate=a.turn_rate, dock_contact_m=a.dock_contact_m,
                                              dock_staging_m=a.dock_staging_m)
        chk = Checker(duck_map, speed=a.speed, turn_rate=a.turn_rate, max_distance=a.max_distance)
    except ValueError as exc:
        _out({"ok": False, "error": {"code": "usage", "message": str(exc)}, "mock": duck_map.synthetic}, stdout)
        return 2
    if a.action == "where":
        st, why, _, _ = current_pose(duck_map, a.state_dir, request, boot)
        _out(where_out(chk, st, why), stdout)
        return 0
    if a.action == "serve":
        return _serve(chk, a.state_dir, request, boot, stdin, stdout, speed=(lambda: read_speed(a.settings_dir)) if follow else None)
    if a.action == "run":
        return _run_cli(a, duck_map, target, request, boot, stdin, stdout, dcfg)
    # check 不聽停止句，也不開鏡頭的埠：這裡只查參數，和 run 同一套限制
    # duckd 出發前要算抬頭夠不夠高：告訴它這一版抬頭看時會要固定姿勢（舊版沒有這一欄，duckd 就用對話姿勢算）
    extra = {"look_pose": "look_up"} if a.errand else {}
    if a.dock_align:  # 座前那幾次看標籤用的姿勢（標籤貼得低時是 dock_look）：duckd 要確定自己有這個姿勢才出發
        from .dockalign import AlignConfig, dock_look_pose

        extra["dock_look_pose"] = dock_look_pose(duck_map, AlignConfig())
    bad = errand_problem(target, "voice", a.speed, a.turn_rate, a.front_camera) if a.errand else None
    if bad is not None:
        _out({"ok": False, "code": bad, "message": _msg(bad), "target": target_json(target), "mock": duck_map.synthetic, **extra}, stdout)
        return 1
    if "code" in target:
        _out({"ok": False, "code": target["code"], "message": _msg(target["code"]), "target": target_json(target),
              "mock": duck_map.synthetic, **extra}, stdout)
        return 1
    if a.dock_align and (bad := dock_tag_problem(duck_map)) is not None:
        _out({"ok": False, "code": bad, "message": _msg(bad), "target": target_json(target),
              "mock": duck_map.synthetic, **extra}, stdout)
        return 1
    out = _check_one(chk, a.state_dir, request, boot, target["x"], target["y"], target["yaw"],
                     here_ok=target["kind"] == "return_home", dcfg=dcfg,
                     use_tags=return_uses_tags(target["kind"] == "return_home", a.errand, a.find_tags or a.dock_align),
                     dock_align=a.dock_align)
    out.update(target=target_json(target), **extra)
    _out(out, stdout)
    return 0 if out["ok"] else 1


def _run_cli(a, duck_map: DuckMap, target: dict, request, boot, stdin, stdout, dcfg: DockCfg | None = None) -> int:
    """`run` 的命令列外殼：stdin 讀到 EOF、SIGTERM、SIGINT 都當「控制台斷了」，取消任務後照樣寫位姿、印 result。"""
    import signal
    import threading

    from .runner import read_odom_cal

    try:
        k, k_cal = read_odom_cal(a.odom_cal)
    except (OSError, ValueError) as exc:
        _out({"ok": False, "error": {"code": "usage", "message": str(exc)}, "mock": duck_map.synthetic}, stdout)
        return 2
    front = None
    if a.front_camera:
        from .front import PORT, FrontReceiver

        try:
            front = FrontReceiver(port=PORT)
        except OSError as exc:
            _out({"type": "result", "ok": False, "code": "front_camera_unavailable",
                  "message": f"收不了前方鏡頭的資料（UDP 127.0.0.1:{PORT}：{exc}），這次不出發", "mock": duck_map.synthetic,
                  **({"errand": ER.summarize("return" if target["kind"] == "return_home" else "go", started=False, ok=False)} if a.errand else {})},
                 stdout)
            return 1
    look = None
    if front is not None and (a.find_tags or a.door_look or a.dock_align):  # 沒開前方鏡頭的由 `errand_problem` 擋下，不用先佔埠
        from .look_link import OBS_PORT, open_link

        try:
            look = open_link(tags=a.find_tags or a.dock_align, door=a.door_look, accept_mock=duck_map.synthetic)
        except OSError as exc:
            front.close()
            _out({"type": "result", "ok": False, "code": "look_link_unavailable",
                  "message": f"收不了抬頭看的結果（UDP 127.0.0.1:{OBS_PORT}：{exc}），這次不出發", "mock": duck_map.synthetic,
                  **({"errand": ER.summarize("return" if target["kind"] == "return_home" else "go", started=False, ok=False)} if a.errand else {})},
                 stdout)
            return 1
    stop = threading.Event()
    src = stdin or sys.stdin

    def watch():
        try:
            while src.readline():
                pass
        except (OSError, ValueError):
            pass
        stop.set()

    threading.Thread(target=watch, daemon=True).start()
    old = {}
    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            old[sig] = signal.signal(sig, lambda *_: stop.set())
        except ValueError:  # 不在主執行緒（測試）就不裝
            pass
    try:
        return run_mission(duck_map, target.get("x"), target.get("y"), target.get("yaw"), a.state_dir, request, boot,
                           emit=lambda o: _out(o, stdout), target=target, origin=a.origin, mission_id=a.mission_id,
                           stop_requested=stop.is_set, speed=a.speed, turn_rate=a.turn_rate, max_distance=a.max_distance,
                           odom_scale=k, odom_cal=k_cal, front=front, rise_at_home=a.rise_at_home,
                           fail_express=not a.no_fail_express, settings_dir=a.settings_dir, dock_cfg=dcfg, errand=a.errand, look=look,
                           find_tags=a.find_tags, dock_align=a.dock_align)
    finally:
        for sig, h in old.items():
            signal.signal(sig, h)
        if front is not None:
            front.close()
        if look is not None:
            look.close()


if __name__ == "__main__":
    sys.exit(main())
