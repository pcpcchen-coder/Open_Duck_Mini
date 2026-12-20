"""在控制台的家地圖上點一個位置，鴨子走過去：出發前的檢查、不確定度預估、位姿檔、任務鎖（ADR-0030）。

使用者 2026-12-20（整合線轉述原話）：「能做到讓我在家地圖上點位置，然後按啟動，鴨子就走到那個位置嗎？」→「開始做」。

控制台不 import 這個模組（它要 numpy、在 nav-venv），用命令列、JSON 進出呼叫（和 `duck_nav.homebase` 一樣）：

    python -m duck_nav.tapgo check --map M --at X,Y[,YAW]       # 點一下能不能去（ADR-0030 §2.1）
    python -m duck_nav.tapgo serve --map M                      # 常駐：stdin 一行 {"at": [x, y]}，stdout 一行 check 結果
    python -m duck_nav.tapgo pose show --map M                  # 現在的位姿與它從哪來（§5）
    python -m duck_nav.tapgo pose set-home --map M              # 「鴨子在家」：擺在起點記號上
    python -m duck_nav.tapgo pose set --map M --at X,Y,YAW      # 「在地圖上指定」

- 這一版還**沒有** `run`（真的出發）：等 ADR-0030 §9 的使用者決定與頭部姿勢的做法定案後另開 PR。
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
import time
from dataclasses import dataclass
from pathlib import Path

from .geometry import Pose2D, wrap
from .homebase import _atomic_write, load_map_with_home
from .localization import Localizer
from .mapfile import DuckMap, MapError
from .planner import CostMap, PlanError, plan_path
from .runner import default_socket, stage1_navigator, unix_request

POSE_FORMAT = "duck-pose"
POSE_FORMAT_VERSION = 1
DEFAULT_STATE_DIR = Path(os.environ.get("DUCK_NAV_STATE", str(Path.home() / "duck" / "nav" / "state")))
#: 首跑決定的慢速（ADR-0028 §6 第 5 項）；頁面不給速度選項（ADR-0030 §7）
DEFAULT_SPEED = 0.06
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
}
POSE_WHY = {
    "no_file": "還沒有記錄過位置",
    "unreadable": "位置記錄壞掉了",
    "map_changed": "地圖換過版本",
    "rebooted": "Pi 重開過",
    "duckd_restarted": "身體程式重啟過",
    "moved": "記錄之後鴨子被開過或搬過",
    "no_heading": "讀不到陀螺儀航向",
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
           "yaw_deg": h.get("yaw_deg") if h.get("ok") else None}
    return out


# ------------------------------------------------------------------ 位姿檔（ADR-0030 §5）


@dataclass
class PoseState:
    pose: Pose2D
    sigma_xy: float
    sigma_yaw: float
    source: str  # home / mission_end / user_set
    updated_at: str | None = None

    def to_json(self) -> dict:
        return {"pose": [_r(self.pose.x, 4), _r(self.pose.y, 4), _r(self.pose.yaw, 4)], "sigma_xy": _r(self.sigma_xy, 4),
                "sigma_yaw": _r(self.sigma_yaw, 4), "source": self.source, "updated_at": self.updated_at}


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
            "duckd": {k: marks.get(k) for k in ("distance_m", "left_m", "right_m", "yaw_deg")}, "boot_id": boot}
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
    dyaw = abs(math.radians(float(marks["yaw_deg"]) - s_yaw))
    if dd > POSE_MAX_ODOM_M or dyaw > POSE_MAX_YAW:
        return None, "moved"
    return PoseState(Pose2D(x, y, yaw), sxy + dd, syaw + dyaw, src, d.get("updated_at")), None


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
              pose_why: str | None = None, suggest: bool = True, operator: bool = False) -> dict:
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
            return fail("already_here")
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


# ------------------------------------------------------------------ 命令列


def _out(obj: dict, stdout=None) -> None:
    (stdout or sys.stdout).write(json.dumps(obj, ensure_ascii=False) + "\n")
    (stdout or sys.stdout).flush()


def _parse_at(s: str, need_yaw: bool = False) -> tuple[float, float, float | None]:
    v = [float(t) for t in s.split(",")]
    if len(v) not in ((3,) if need_yaw else (2, 3)) or not all(math.isfinite(t) for t in v):
        raise ValueError("--at 要是 X,Y,YAW" if need_yaw else "--at 要是 X,Y 或 X,Y,YAW")
    return v[0], v[1], (v[2] if len(v) == 3 else None)


def current_pose(duck_map: DuckMap, state_dir: Path, request, boot: str | None) -> tuple[PoseState | None, str | None, dict | None, bool]:
    """問 duckd、讀位姿檔（每次都重讀，不快取）。回傳 (位姿, 不能用的原因, duckd 的比對值, 人是不是正在開車)。"""
    status = request({"cmd": "drive-status"})
    marks = duckd_marks(status)
    if marks is None:
        return None, "duckd_unreachable", None, False
    st, why = read_pose(state_dir, duck_map.map_version, marks, boot)
    return st, why, marks, operator_driving(status)


def _check_one(chk: Checker, state_dir: Path, request, boot, x, y, yaw) -> dict:
    busy = mission_locked(state_dir)
    st, why, _, op = (None, None, None, False) if busy is not False else current_pose(chk.map, state_dir, request, boot)
    return chk.check(st, x, y, yaw, busy=busy, pose_why=why, operator=op)


def _serve(chk: Checker, state_dir: Path, request, boot, stdin=None, stdout=None) -> int:
    for line in stdin or sys.stdin:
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
            out = _check_one(chk, state_dir, request, boot, vals[0], vals[1], vals[2] if len(vals) == 3 else None)
            if "id" in req:
                out["id"] = req["id"]
        except (ValueError, KeyError, TypeError) as exc:
            out = {"ok": False, "error": {"code": "bad_input", "message": str(exc)}, "mock": chk.map.synthetic}
        _out(out, stdout)
    return 0


def _pose(op: str, duck_map: DuckMap, state_dir: Path, request, boot, at, sigma_xy: float, sigma_yaw: float) -> tuple[int, dict]:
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


def main(argv=None, request=None, boot: str | None | bool = False, stdin=None, stdout=None) -> int:
    """`request`、`boot`、`stdin`、`stdout` 給測試注入（假 duckd、假的開機 id）。"""
    ap = argparse.ArgumentParser(prog="python -m duck_nav.tapgo", description="點地圖出發：check／serve／pose，JSON 輸出（ADR-0030）")
    ap.add_argument("action", choices=["check", "serve", "pose"])
    ap.add_argument("pose_op", nargs="?", choices=["show", "set-home", "set"], help="pose 的子命令")
    ap.add_argument("--map", required=True, type=Path, help="本機的 .duckmap.json（旁邊的鴨子的家覆蓋檔會套上）")
    ap.add_argument("--home", type=Path, help="鴨子的家覆蓋檔（預設地圖旁的 <名稱>.home.json）")
    ap.add_argument("--at", help="check：X,Y[,YAW]；pose set：X,Y,YAW（m、m、rad）")
    ap.add_argument("--state-dir", type=Path, default=DEFAULT_STATE_DIR, help="位姿檔與任務鎖的目錄（預設 ~/duck/nav/state）")
    ap.add_argument("--socket", default=default_socket())
    ap.add_argument("--speed", type=float, default=DEFAULT_SPEED)
    ap.add_argument("--turn-rate", type=float, default=DEFAULT_TURN_RATE)
    ap.add_argument("--max-distance", type=float, default=DEFAULT_MAX_DISTANCE)
    ap.add_argument("--sigma-xy", type=float, default=SET_SIGMA_XY, help="pose set 的位置不確定度（m）")
    ap.add_argument("--sigma-yaw-deg", type=float, default=math.degrees(SET_SIGMA_YAW), help="pose set 的航向不確定度（度）")
    a = ap.parse_args(argv)
    request = request or unix_request(a.socket, timeout=1.0)
    boot = boot_id() if boot is False else boot
    try:
        if (a.action == "pose") != (a.pose_op is not None):
            raise ValueError("pose 要接 show／set-home／set；其他動作不接子命令")
        at = None
        if a.action == "check" or a.pose_op == "set":
            if not a.at:
                raise ValueError("要給 --at")
            at = _parse_at(a.at, need_yaw=a.pose_op == "set")
        if not (0 < a.sigma_xy <= 1.0 and 0 < a.sigma_yaw_deg <= 45):
            raise ValueError("--sigma-xy 要在 0～1 m、--sigma-yaw-deg 要在 0～45 度")
        duck_map, _ = load_map_with_home(a.map, a.home)
    except (OSError, ValueError, MapError) as exc:
        _out({"ok": False, "error": {"code": "usage", "message": str(exc)}, "mock": None}, stdout)
        return 2
    if a.action == "pose":
        code, out = _pose(a.pose_op, duck_map, a.state_dir, request, boot, at, a.sigma_xy, math.radians(a.sigma_yaw_deg))
        out.setdefault("mock", duck_map.synthetic)
        _out(out, stdout)
        return code
    try:
        chk = Checker(duck_map, speed=a.speed, turn_rate=a.turn_rate, max_distance=a.max_distance)
    except ValueError as exc:
        _out({"ok": False, "error": {"code": "usage", "message": str(exc)}, "mock": duck_map.synthetic}, stdout)
        return 2
    if a.action == "serve":
        return _serve(chk, a.state_dir, request, boot, stdin, stdout)
    out = _check_one(chk, a.state_dir, request, boot, *at)
    _out(out, stdout)
    return 0 if out["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
