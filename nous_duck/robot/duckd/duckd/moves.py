"""具名動作（語音動作對應表，`~/duck/settings/moves.json`）：讀表、轉成可以播放的動作。

格式、驗證與讀寫都用 E 線的 `duck_settings.moves`（同一份程式，提案 `nous_adapter/docs/voice-move-mapping-proposal.md` §2.2）。
這裡只做 duckd 的部分：

- `MovesSource`：讀表（帶 duckd 的頭部上限與動作庫名稱），每秒看一次檔案有沒有變。`duck_settings` 匯入不了時照常運作，只是沒有具名動作。
- `compile_move`：一筆 → `CompiledMove`，介面和動作庫的 `Gesture` 一樣（`id`、`duration_s`、`sample(t)`），所以共用 `GesturePlayer`
  與 `gesture_done` 的所有中止路徑。
  - 起點是**播放當下的頭部設定值**（不是假設從 0 開始）。
  - `pose`：沒給的軸不動；角度用「當下實際能到的範圍」（程式上限 ∩ 接手位置 ± 視窗）**再夾一次**，夾到的寫進 `clamp_detail`。
  - 到位時間太短、限速下做不到時**拉長**（min-jerk 的最大速度＝1.875 × 距離 ÷ 時間），寫進 `slowed`。
  - `gesture`：播動作庫的動作；動作庫的動作從 0 開始、回到 0 結束，所以頭不在 0 時先以限速回正。
  - `home`：四軸回到 0。
- 總長（加上動作庫動作的長度）超過 `TOTAL_MAX_S`（20 秒）就拒絕，不截短（A 線 2026-11-29 和 B 線約定）。
"""
from __future__ import annotations

import logging
import math
from dataclasses import dataclass, field
from pathlib import Path

from ._paths import ensure_sibling_packages
from .gestures import Gesture, min_jerk
from .limits import HEAD_JOINTS

log = logging.getLogger("duckd.moves")

TOTAL_MAX_S = 20.0
MIN_JERK_PEAK = 1.875  # min-jerk 的最大速度是平均速度的 1.875 倍
TO_NEUTRAL_MIN_S = 0.3  # gesture 步驟前回正，最少這麼久

ensure_sibling_packages()
try:
    from duck_settings import moves as _mv  # noqa: E402
except Exception as exc:  # noqa: BLE001  部署時沒有 duck_settings：照常啟動，只是沒有具名動作
    _mv = None
    _IMPORT_ERROR = f"duck_settings.moves 匯入不了：{exc}"
else:
    _IMPORT_ERROR = None

POSE_AXES = {"neck_pitch_deg": "neck_pitch", "head_pitch_deg": "head_pitch", "head_yaw_deg": "head_yaw", "head_roll_deg": "head_roll"}


class MoveCompileError(ValueError):
    pass


@dataclass
class _Seg:
    t0: float
    t1: float
    kind: str  # "move" | "hold" | "gesture"
    step: int
    start: dict[str, float] = field(default_factory=dict)
    end: dict[str, float] = field(default_factory=dict)
    gesture: Gesture | None = None


@dataclass
class CompiledMove:
    id: str
    duration_s: float
    segments: list[_Seg]
    final: dict[str, float]
    clamp_detail: dict = field(default_factory=dict)
    slowed: list[int] = field(default_factory=list)  # 哪幾步被拉長（限速）
    steps: int = 0

    @property
    def clamped(self) -> bool:
        return bool(self.clamp_detail)

    def _seg(self, t: float) -> _Seg | None:
        for s in self.segments:
            if t < s.t1:
                return s
        return None

    def step_at(self, t: float) -> int:
        s = self._seg(t)
        return s.step if s else max(self.steps - 1, 0)

    def sample(self, t: float) -> dict[str, float]:
        s = self._seg(t)
        if s is None:
            return dict(self.final)
        if s.kind == "gesture":
            g = s.gesture.sample(t - s.t0)
            return {n: g.get(n, 0.0) for n in HEAD_JOINTS}
        if s.kind == "hold":
            return dict(s.end)
        k = min_jerk((t - s.t0) / (s.t1 - s.t0)) if s.t1 > s.t0 else 1.0
        return {n: s.start[n] + (s.end[n] - s.start[n]) * k for n in HEAD_JOINTS}


def compile_move(move: dict, start: dict[str, float], bounds: dict[str, tuple[float, float]], max_speed: float,
                 library: dict[str, Gesture]) -> CompiledMove:
    """`move` 是 `duck_settings.moves.normalize_move` 整理過的一筆。`start`、`bounds` 是 rad；`max_speed` 是 rad/s。"""
    cur = {n: float(start.get(n, 0.0)) for n in HEAD_JOINTS}
    t = 0.0
    segs: list[_Seg] = []
    clamp: dict = {}
    slowed: list[int] = []

    def travel(i: int, goal: dict[str, float], asked_s: float) -> None:
        nonlocal t, cur
        dist = max(abs(goal[n] - cur[n]) for n in HEAD_JOINTS)
        need = MIN_JERK_PEAK * dist / max_speed if dist > 0 else 0.0
        dur = max(asked_s, need)
        if dur > asked_s + 1e-6:
            slowed.append(i)
        if dur > 0:
            segs.append(_Seg(t, t + dur, "move", i, dict(cur), dict(goal)))
            t += dur
        cur = dict(goal)

    for i, st in enumerate(move["steps"]):
        kind = st["kind"]
        if kind == "pose":
            goal = dict(cur)
            for key, joint in POSE_AXES.items():
                if key not in st:
                    continue
                asked = math.radians(float(st[key]))
                lo, hi = bounds[joint]
                applied = min(max(asked, lo), hi)
                if abs(applied - asked) > 1e-4:
                    clamp[f"steps[{i}].{key}"] = {"asked": round(float(st[key]), 1), "applied": round(math.degrees(applied), 1)}
                goal[joint] = applied
            travel(i, goal, float(st.get("duration_s", 0.8)))
            hold = float(st.get("hold_s", 0.0))
            if hold > 0:
                segs.append(_Seg(t, t + hold, "hold", i, dict(cur), dict(cur)))
                t += hold
        elif kind == "home":
            travel(i, {n: 0.0 for n in HEAD_JOINTS}, float(st.get("duration_s", 0.8)))
        elif kind == "gesture":
            g = library.get(st.get("name"))
            if g is None:
                raise MoveCompileError(f"steps[{i}]：動作庫裡沒有 {st.get('name')!r}")
            if any(abs(v) > 1e-4 for v in cur.values()):
                travel(i, {n: 0.0 for n in HEAD_JOINTS}, TO_NEUTRAL_MIN_S)
            segs.append(_Seg(t, t + g.duration_s, "gesture", i, gesture=g))
            t += g.duration_s
            cur = {n: 0.0 for n in HEAD_JOINTS}
        else:
            raise MoveCompileError(f"steps[{i}]：不認得的步驟 {kind!r}")
    if t > TOTAL_MAX_S + 1e-6:
        raise MoveCompileError(f"總長 {t:.1f} 秒超過上限 {TOTAL_MAX_S:g} 秒（含動作庫動作的長度與限速拉長）")
    return CompiledMove(move["id"], round(t, 3), segs, dict(cur), clamp, slowed, len(move["steps"]))


def head_limits_deg(head_range: dict[str, tuple[float, float]]) -> dict[str, list[float]]:
    if _mv is not None:
        return {j: list(v) for j, v in _mv.head_limits_from_rad(head_range).items()}
    return {j: [round(math.degrees(lo), 1), round(math.degrees(hi), 1)] for j, (lo, hi) in head_range.items()}


class MovesSource:
    """讀 `moves.json`。`poll()` 每秒呼叫一次：檔案的 mtime／大小變了才重讀。"""

    def __init__(self, directory: Path | None, head_range: dict[str, tuple[float, float]], gesture_names):
        self.directory = Path(directory) if directory else None
        self.head_range = head_range
        self.gesture_names = sorted(gesture_names)
        self.view = None
        self.problems: tuple[str, ...] = ()
        self._sig = None
        self.loads = 0
        if _mv is None:
            self.problems = (_IMPORT_ERROR,)
        elif self.directory is None:
            self.problems = ("duckd 沒有帶 --settings-dir：沒有讀語音動作對應表",)
        self.poll(force=True)

    @property
    def available(self) -> bool:
        return self.view is not None

    def _stat(self):
        try:
            st = (self.directory / _mv.MOVES_FILE).stat()
            return (st.st_mtime_ns, st.st_size)
        except OSError:
            return None

    def poll(self, force: bool = False) -> bool:
        """有重讀就回 True。"""
        if _mv is None or self.directory is None:
            return False
        sig = self._stat()
        if not force and sig == self._sig:
            return False
        self._sig = sig
        self.view = _mv.load_moves(self.directory, head_limits=_mv.head_limits_from_rad(self.head_range),
                                   gestures=self.gesture_names)
        self.problems = tuple(self.view.problems)
        self.loads += 1
        for p in self.problems:
            log.warning("語音動作對應表：%s", p)
        return True

    @property
    def revision(self):
        return self.view.revision if self.view else None

    def by_id(self) -> dict[str, dict]:
        return self.view.by_id() if self.view else {}

    def enabled(self) -> list[dict]:
        return self.view.enabled() if self.view else []

    def normalize_draft(self, raw: dict) -> dict:
        """還沒存的一筆（試播用）。不合格丟 `duck_settings.moves.MoveError`。"""
        if _mv is None:
            raise MoveCompileError(_IMPORT_ERROR)
        return _mv.normalize_move({"id": "draft", **raw}, head_limits=_mv.head_limits_from_rad(self.head_range),
                                  gestures=self.gesture_names)

    @staticmethod
    def move_error_type():
        return _mv.MoveError if _mv is not None else MoveCompileError
