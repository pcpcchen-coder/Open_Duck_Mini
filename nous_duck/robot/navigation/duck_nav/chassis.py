"""底盤設定檔：同一套導航，依機體（雙足或履帶）換「指令 → 機身速度」表、指令常數與幾個設定值。

設定檔放在 `data/chassis/<name>.json`：

- `biped`：雙足。**和不給設定檔完全一樣**（`NavConfig()` 預設值＋`gait_response.sim.json`），只是把現況寫成一份檔案。
- `tracks_legless`：拆腿版履帶（ADR-0026）。由 `nous_duck/sim/tracks_sim/profile.py` 從 `hardware/tracks/stl/parts.json`
  與 `robot/tracks` 的 `DriveConfig` **產生**，不要手改；改了硬體參數就重新產生，sim 的測試會檢查檔案和產生結果一致。

設定檔的 `assumptions` 是還沒量到、導航只能先假設的東西（例如履帶滑移轉向的 `yaw_eff`、duckd 有沒有送陀螺儀）。
導航不會讀它來改行為，只是讓用設定檔的人看得到「這份參數建立在哪些假設上」。

用法：

    profile = load_chassis("tracks_legless")
    nav = Navigator(duck_map, config=profile.nav_config(), gait=profile.gait())
    # 或 make_navigator(duck_map, "tracks_legless", mock=True)

由誰選設定檔：之後由 duckd 回報的機體類型決定（duck-link 目前沒有這個欄位，要改協定時另外升版）；現在由呼叫端指定名稱。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field, fields, replace
from pathlib import Path

from .gait import DATA, GaitModel
from .localization import LocalizerConfig
from .navigator import NavConfig, Navigator
from .planner import PlannerConfig

CHASSIS_DIR = DATA / "chassis"
CHASSIS_NAMES = ("biped", "tracks_legless")
_COMMAND_KEYS = {"fwd": "FWD_CMD", "back": "BACK_CMD", "turn": "TURN_CMD", "turn_fine": "TURN_CMD_FINE"}


@dataclass(frozen=True)
class ChassisProfile:
    name: str
    kind: str  # biped | tracks
    simulated: bool
    gait_table: Path
    #: 指令常數（`GaitModel.FWD_CMD` 等）與速度建立的時間常數；沒寫的維持 `GaitModel` 預設。
    commands: dict = field(default_factory=dict)
    tau_s: float | None = None
    #: 覆寫 `NavConfig`／`PlannerConfig`／`LocalizerConfig` 的欄位；沒寫的維持預設。
    nav: dict = field(default_factory=dict)
    planner: dict = field(default_factory=dict)
    localizer: dict = field(default_factory=dict)
    assumptions: dict = field(default_factory=dict)
    source: str = ""
    notes: tuple[str, ...] = ()

    @classmethod
    def from_file(cls, path: str | Path) -> "ChassisProfile":
        path = Path(path)
        d = json.loads(path.read_text(encoding="utf-8"))
        unknown = set(d) - {f.name for f in fields(cls)}
        if unknown:
            raise ValueError(f"{path.name}：不認得的欄位 {sorted(unknown)}")
        for key, cfg in (("nav", NavConfig), ("planner", PlannerConfig), ("localizer", LocalizerConfig)):
            bad = set(d.get(key, {})) - {f.name for f in fields(cfg)}
            if key == "nav":
                bad |= set(d.get(key, {})) & {"planner", "localizer"}  # 這兩個寫在設定檔的 planner／localizer 段
            if bad:
                raise ValueError(f"{path.name}：{key} 裡有 {cfg.__name__} 沒有的欄位 {sorted(bad)}")
        bad_cmd = set(d.get("commands", {})) - set(_COMMAND_KEYS)
        if bad_cmd:
            raise ValueError(f"{path.name}：commands 只能有 {sorted(_COMMAND_KEYS)}，多了 {sorted(bad_cmd)}")
        table = Path(d["gait_table"])
        if not table.is_absolute():
            table = DATA / table
        return cls(
            name=d["name"],
            kind=d["kind"],
            simulated=bool(d["simulated"]),
            gait_table=table,
            commands=dict(d.get("commands", {})),
            tau_s=d.get("tau_s"),
            nav=dict(d.get("nav", {})),
            planner=dict(d.get("planner", {})),
            localizer=dict(d.get("localizer", {})),
            assumptions=dict(d.get("assumptions", {})),
            source=d.get("source", ""),
            notes=tuple(d.get("notes", ())),
        )

    def gait(self) -> GaitModel:
        g = GaitModel.load(self.gait_table)
        for k, attr in _COMMAND_KEYS.items():
            if k in self.commands:
                setattr(g, attr, float(self.commands[k]))
        if self.tau_s is not None:
            g.tau_s = float(self.tau_s)
        return g

    def nav_config(self, **overrides) -> NavConfig:
        """這個底盤的 `NavConfig`。`overrides` 再蓋在設定檔上面（例如實機量到的回充校正量）。"""
        cfg = replace(
            NavConfig(),
            planner=replace(PlannerConfig(), **self.planner),
            localizer=replace(LocalizerConfig(), **self.localizer),
            **self.nav,
        )
        return replace(cfg, **overrides)


def load_chassis(name_or_path: str | Path) -> ChassisProfile:
    """依名稱（`biped`、`tracks_legless`）或檔案路徑載入設定檔。"""
    p = Path(name_or_path)
    if p.suffix != ".json":
        if str(name_or_path) not in CHASSIS_NAMES:
            raise ValueError(f"沒有這個底盤設定檔：{name_or_path}（可用：{', '.join(CHASSIS_NAMES)}）")
        p = CHASSIS_DIR / f"{name_or_path}.json"
    return ChassisProfile.from_file(p)


def make_navigator(duck_map, chassis: str | Path | ChassisProfile = "biped", nav_overrides: dict | None = None, **kwargs) -> Navigator:
    profile = chassis if isinstance(chassis, ChassisProfile) else load_chassis(chassis)
    return Navigator(duck_map, config=profile.nav_config(**(nav_overrides or {})), gait=profile.gait(), **kwargs)
