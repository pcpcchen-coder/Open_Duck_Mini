"""導航執行器：在 Pi 上把 `Navigator` 接到 duckd（ADR-0028，家中導航第一階段）。

**沒有上過 Pi、沒有上過實機。** 閉迴路只用假 duckd（`servo_console/fake_duckd.py`，mock，裡面是真的 `track_core`）測過。

每拍（20 Hz）：

1. 讀 duckd 的 `drive-status`，組成 `SensorFrame`（ADR-0028 §2.2）：
   - `gyro_z` ＝ 兩次讀值的 `heading.yaw_deg` 差 ÷ 讀值時間差。讀值時間用 `heading.t`（duckd 給的實際取樣時間，A 線 #255）；
     舊版 duckd 沒有這個欄位時，退回「收到回覆的時間 − `heading.age_s`」。
     `heading.ok` 是 false 或讀值太舊就給 None，導航的 `require_gyro` 會停車（ADR-0027 第二層）。
   - `applied_cmd` ＝ `applied {vx, yaw}`；`stepping` ＝ `measured.moving`（輪子回讀量到的，A 線 #255）。
     `measured.moving` 是 null（讀不到或太舊）或沒有這個欄位時，**不當成沒在動**，退回 `not drive.stopped`。沒有標籤、障礙、充電訊號。
     履帶不在 ready／stopping（扭力關著）時一律當成沒在動（0 指令、`stepping` False），否則導航會以為照自己的指令在走。
2. 檢查有沒有別人在開車（ADR-0028 §2.3）。送給 duckd 的 `drive-start`／`drive-cmd`／`drive-stop` 都帶 `source: "mission"`
   （導航不用 `drive-turn`）。「人優先、導航讓」：
   - **duckd 有仲裁**（A 線 #258 之後：`drive-cmd` 成功的回覆帶 `owner.source == "mission"`，之後就以 duckd 為準）：
     任何一筆回 `{ok: false, reason: "preempted"}`，或 `drive-status` 的 `owner.source` 不是 mission → 立刻停止送指令、
     任務取消，`cause: operator_preempted`。不重試、不搶回來、不送 `drive-stop`。
   - **舊版 duckd**（沒有仲裁、`owner` 一直是 null 或沒有這個欄位）：退回下面第一階段的偵測。
   - `drive-start` 回 `{ok: true, already: true}`（已經可以開）當成功；任務結束送的 `drive-stop` 被回 `preempted` 是預期的
     （人正在開車，duckd 不讓導航停掉人的操作），不當錯誤。
   第一階段的偵測（後備）：`vx_requested`（原本要的 vx；duckd 有 `yaw_requested` 時也比轉速）連續 2 拍
   和自己上一拍送的不一樣，或有別人的「轉到角度」在跑 → 停止送指令（不送 `drive-stop`，不去停人的操作）、任務取消，`cause: console_override`。
   **不比 `last.cmd`**：那是 track_core 的輸出（讓路、補打滑之後），不是收到的指令。沒有 `yaw_requested` 時，只改轉速、vx 剛好相同的搶車偵測不到。
3. `Navigator.step(frame)` → `drive-cmd {vx, vy: 0, yaw, duration}`；`yaw` 是車身轉速。duration 0.3 s 每拍重送：
   執行器被殺掉時，duckd 最多 0.3 s 後照斜坡停車。
4. 外部停止：送出過指令之後，`drive-status` 的 `state` 變成 `stopping`／`off`（不是自己送的停止）→ 任務取消，
   `cause: stopped_externally`（這一趟發生的行駛中低電壓停車——`fault` 有 `low_voltage` 開頭的一條或 `low_voltage.hold_remaining_s` > 0——改成 `cause: low_voltage`，A 線 #288；
   `drive-start`／`drive-cmd` 回 `reason: low_voltage` 也一樣；傾斜停車 `tilt`、讀不到傾角 `tilt_unknown`（A 線 #345）同樣處理，只看 `fault`），不再 `drive-start`、不送指令、不送 `drive-stop`。重新 `drive-start` 只在任務一開始、
   還沒送出過指令時做（例如等零偏）。
5. 看門狗：`drive-status` 連續讀不到超過 0.3 s、duckd 回 estop 或 `imu_*` → 送一次 `drive-stop`，任務取消（cause 照實）。
6. 任務結束（成功、失敗、看門狗取消）→ `drive-stop`；讓給人或外部停止的取消不送。
7. 看路請求（A 線 #295；使用者 2026-12-21：移動時低頭看路、到點抬頭進入對話姿勢）：任務中每 0.5 s 送 `head-look`
   （ttl 1 s），有沒有鏡頭都送。停車之後放開：到點 `rise: true`（回到家照 `--rise-at-home`）；失敗依原因
   （`release_rise`：安全或硬體原因不抬）。頭不能用只記一筆、照樣走。

本機控制介面：unix socket（預設 `DUCKD_SOCKET` 或 `/run/duckd/duckd.sock`），一行 JSON 進、一行出，一個連線一個請求。

    python -m duck_nav.runner --map ~/duck/nav/maps/home.duckmap.json --start start go room_03
    python -m duck_nav.runner --map ... --pose 0.6,0.6,0 go room_03
    # 地圖旁有 <名稱>.home.json（控制台改的鴨子的家）就自動套用：--start start、go home_spot
    python -m duck_nav.runner --map ... --start start --speed 0.06 --turn-rate 0.29 --max-distance 4 go test_point
"""

from __future__ import annotations

import argparse
import json
import math
import os
import socket
import subprocess
import sys
import time
from dataclasses import dataclass, field, replace
from pathlib import Path

from .chassis import load_chassis
from .geometry import Pose2D
from .homebase import load_map_with_home
from .mapfile import DuckMap, MapError
from .navigator import Navigator
from .speed import nav_speeds, read_speed
from .types import SensorFrame

DEG = math.pi / 180.0
#: 導航送給 duckd 的指令來源（ADR-0028 §2.3；duckd 的優先序 operator > mission，沒帶 source 當 operator）
SOURCE = "mission"
#: 停車抬頭看標籤、門口、充電座時要的姿勢名稱（整合線 2026-12-25）：只有名稱，角度在 duckd
#: duckd 上一次說「頭給對話用」之後，這麼久內沒有新的回覆還算在對話（看路請求每 0.5 s 一次，容許漏兩次）
TALKING_VALID_S = 1.6
DEFAULT_SOCKET = "/run/duckd/duckd.sock"


def default_socket() -> str:
    return os.environ.get("DUCKD_SOCKET", DEFAULT_SOCKET)


def unix_request(path: str, timeout: float = 0.2):
    """回傳 `request(req) -> dict | None`：連不上、逾時、回覆壞掉都回 None（不丟例外）。"""

    def request(req: dict):
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
                s.settimeout(timeout)
                s.connect(path)
                s.sendall((json.dumps(req) + "\n").encode())
                buf = b""
                while not buf.endswith(b"\n"):
                    chunk = s.recv(65536)
                    if not chunk:
                        break
                    buf += chunk
            return json.loads(buf.decode() or "null")
        except (OSError, ValueError):
            return None

    return request


@dataclass
class RunnerConfig:
    hz: float = 20.0
    #: drive-cmd 的期限（s）：執行器停掉後 duckd 最多跑這麼久就照斜坡停（ADR-0028 §2.1）。
    command_s: float = 0.3
    #: drive-status 連續讀不到多久就放棄任務（s）。
    status_timeout_s: float = 0.3
    #: 航向讀值超過這麼舊就當沒有陀螺儀（s；和 duckd 本機的 0.3 s 一樣）。
    heading_max_age_s: float = 0.3
    #: 連續幾拍看到別人的指令就讓（§2.3；只在 duckd 沒有仲裁時用）。
    override_ticks: int = 2
    #: drive-start 失敗後多久再試（s）；ready 閒置 10 s 被 duckd 關扭力時要重新 start。
    restart_every_s: float = 1.0
    #: 看路請求 head-look（ADR-0029 §2.1，A 線 #295）：任務中每 look_every_s 送一次，ttl 1 s（duckd 的上限）。
    #: 有沒有鏡頭都送；停下、原地轉、重新規劃、離座靠座、倒退也照送。
    head_look: bool = True
    look_every_s: float = 0.5
    look_ttl_s: float = 1.0
    #: 失敗時的頭暈表情與音效（ADR-0029 §8.8，使用者 2026-12-20 決定）：只在 FAIL_EXPRESS 列的失敗、而且 runner 自己跑
    #: （沒有 Nous）時送；之後由 Nous 下的任務關掉，由 Nous 決定怎麼表現。`express` 的 duration_s 上限 10 s，不會動頭。
    fail_express: bool = True
    fail_express_s: float = 4.0
    #: 任務心跳（ADR-0032 §4.1.2）：本機指令 `{"cmd":"mission","id","origin","phase","ttl_s"}`，每 beat_every_s 一次，
    #: 結束送 `release`。duckd 轉給 duck-voice（停止句在任務中才偵測）。舊版 duckd 回 unknown cmd 就只記一筆、照樣走。
    mission_beat: bool = True
    beat_every_s: float = 0.5
    beat_ttl_s: float = 1.0
    #: `console`（控制台、SSH）或 `voice`（duckd 為用說的出發開的任務）
    origin: str = "console"
    #: 任務 id：語音任務是 duckd 給的 `mission_id`（`tapgo run --mission-id`），心跳、事件的 `request_id` 都用它；
    #: 沒給用導航自己的任務 id。
    mission_id: str | None = None
    #: 對外階段事件（ADR-0032 §4.3）：階段變了才發 `mission_progress`（`data.phase_change: true`），最快每 phase_min_gap_s 一則
    phase_events: bool = True
    phase_min_gap_s: float = 2.0


#: 失敗時不抬頭的原因（安全或硬體；A 線 2026-12-21 提案、整合線定）。其他失敗（被停下、被擋、看不清楚、迷路）抬頭：旁邊多半有人。
#: 傾斜（A 線 #345）：車歪著時抬頭會讓重心變高。
#: duckd 自己也會擋（`look.last.rise_veto`：行駛低電壓保持期、履帶 fault、頭部保護、電池預警），runner 當掉過期時也擋得到。
NO_RISE_CAUSES = frozenset({"low_voltage", "tilt", "tilt_unknown", "estop", "duckd_unreachable", "drive_mismatch", "odometry_lost"})
#: 失敗時做頭暈表情＋音效的失敗（reason, cause）：ADR-0029 的兩種（暫定範圍；要擴大另外問使用者）。
FAIL_EXPRESS = frozenset({("lost", "vision_unavailable"), ("blocked", "front_obstacle")})
FAIL_EXPRESSION = "dizzy"  # 眼睛的頭暈表情；duckd 依表情配音效 dizzy_wobble（ADR-0024）

#: 醒著時段（ADR-0031 §2.2）：回到家時，醒著時段抬頭、休息時段不抬（`--rise-at-home auto`）。
#: 讀設定的 `head.awake_start`／`head.awake_end`（和 duckd 同一份 settings.json；導航不 import duck_settings／duckd，
#: 照同樣的規則用標準函式庫讀）。讀不到或格式不對用預設；Pi 沒對時（不知道幾點）當成休息時段。
AWAKE_DEFAULT = ("06:00", "23:00")
AWAKE_KEYS = ("head.awake_start", "head.awake_end")
SYNC_FLAG = "/run/systemd/timesync/synchronized"  # systemd-timesyncd 對時成功後建立（同 duckd awake.py）


def parse_hhmm(text) -> int:
    """"HH:MM" → 當天第幾分鐘；格式不對丟 ValueError。"""
    h, m = str(text).strip().split(":")
    h, m = int(h), int(m)
    if not (0 <= h <= 23 and 0 <= m <= 59):
        raise ValueError(f"時間要是 HH:MM：{text!r}")
    return h * 60 + m


def in_awake(minute: int, start: int, end: int) -> bool:
    """minute 是否在醒著時段 [start, end)；可以跨午夜；start == end 表示沒有醒著時段（同 ADR-0031）。"""
    if start == end:
        return False
    if start < end:
        return start <= minute < end
    return minute >= start or minute < end


def settings_dir_default() -> Path:
    env = os.environ.get("DUCK_SETTINGS_DIR")
    return Path(env) if env else Path.home() / "duck" / "settings"


def awake_window(settings_dir: Path | None = None) -> dict:
    """醒著時段：`{start, end, source}`（分鐘）。source：settings（檔案裡有合格的值）／default（讀不到、沒寫、格式不對）。"""
    start, end = (parse_hhmm(t) for t in AWAKE_DEFAULT)
    source = "default"
    try:
        doc = json.loads((Path(settings_dir) if settings_dir else settings_dir_default()).joinpath("settings.json")
                         .read_text(encoding="utf-8"))
        vals = doc.get("values") if isinstance(doc, dict) else None
    except (OSError, ValueError):
        vals = None
    if isinstance(vals, dict):
        got = []
        for k, d in zip(AWAKE_KEYS, (start, end)):
            try:
                got.append((parse_hhmm(vals[k]), True) if isinstance(vals.get(k), str) else (d, False))
            except ValueError:
                got.append((d, False))
        if any(ok for _, ok in got):
            (start, _), (end, _) = got
            source = "settings"
    return {"start": start, "end": end, "source": source}


def clock_synced() -> bool | None:
    """Pi 的時鐘有沒有對時（同 duckd awake.py）：有 systemd-timesyncd 的旗標檔就是 True；否則問 timedatectl；都問不到回 None。"""
    if os.path.exists(SYNC_FLAG):
        return True
    try:
        out = subprocess.run(["timedatectl", "show", "-p", "NTPSynchronized", "--value"],
                             capture_output=True, text=True, timeout=1.0).stdout.strip()
    except Exception:  # noqa: BLE001 - 不是 Linux、沒有 timedatectl
        return None
    return out == "yes" if out in ("yes", "no") else None


def in_rest_hours(hour: int, window: dict | None = None) -> bool:
    """這個整點是不是休息時段（沒給 window 用預設 06:00～23:00 醒著）。"""
    w = window or {"start": parse_hhmm(AWAKE_DEFAULT[0]), "end": parse_hhmm(AWAKE_DEFAULT[1])}
    return not in_awake(hour * 60, w["start"], w["end"])


def home_rise(mode: str, hour: int | None = None, *, minute: int | None = None, settings_dir: Path | None = None,
              synced=clock_synced) -> bool:
    """回到家時抬不抬頭。`auto`：醒著時段（ADR-0031 設定）抬、休息時段不抬；Pi 沒對時當成休息（不抬）。`yes`／`no` 固定。
    `hour`／`minute`：指定本地時間（測試用，指定了就不查對時）。"""
    if mode == "yes":
        return True
    if mode == "no":
        return False
    if mode != "auto":
        raise ValueError(f"--rise-at-home 只能是 auto／yes／no：{mode!r}")
    if minute is None and hour is not None:
        minute = hour * 60
    if minute is None:
        if synced() is not True:
            return False  # 不知道現在幾點：照 ADR-0031 當成休息時段
        lt = time.localtime()
        minute = lt.tm_hour * 60 + lt.tm_min
    w = awake_window(settings_dir)
    return in_awake(minute, w["start"], w["end"])


#: 目的地離這些地點（鴨子的家）多近算「回到家」（m）
HOME_PLACES = ("start", "home_spot")
HOME_RADIUS_M = 0.15


def is_home_goal(duck_map, x: float, y: float) -> bool:
    """目的地是不是鴨子的家（地圖的 start 或 home_spot 附近）。"""
    for pid in HOME_PLACES:
        p = duck_map.places.get(pid)
        if p is not None and math.hypot(p.x - x, p.y - y) <= HOME_RADIUS_M:
            return True
    return False


#: 對外的階段名稱（ADR-0032 §4.3）：導航內部的階段 → 給語音、Nous、控制台看的階段。`announcing` 由 duckd 自己發（導航還沒開）。
#: 停止區停車（前方鏡頭）、原地轉另外判斷（`public_phase`）。內部名稱放在 `data.detail`。
PUBLIC_PHASE = {
    "planning": "replanning",  # 出發前的第一次規劃不發（還沒 departing）；之後回到 planning 就是重新規劃
    "navigating": "moving",
    "final_turn": "arriving",
    "final_settle": "arriving",
    "door_check": "arriving",  # 停在門前左右看（ADR-0035 §6），對外階段不加新的
    "undocking": "undocking",
    "dock_approach": "docking",
    "dock_turn": "docking",
    "dock_back": "docking",
    "dock_settle": "docking",
    "dock_settle2": "docking",
    "dock_retreat": "docking",
    "dock_look_far": "docking",  # 座前對位（`dockalign`）
    "dock_look_near": "docking",
    "dock_turn_out": "docking",
    "dock_confirm": "docking",  # 開窗另發一次 `mission_progress`（ADR-0033 §6.4），對外階段不加新的
}
#: 出發前（`tapgo run` 已開、還沒送出第一筆前進或轉動）的任務心跳階段。只在心跳裡，不發事件。
PHASE_PREPARING = "preparing"
#: 本機語音停車的原因（ADR-0032 §4.1.2）：duckd 停車時記在 `drive-status.voice_stop.cause` 與 `last_stop.cause`（A 線 2026-12-21）
VOICE_STOP_CAUSES = ("local_voice", "voice_not_listening")
MISSION_ORIGINS = ("console", "voice")


def public_phase(nav) -> str | None:
    """導航現在的對外階段（ADR-0032 §4.3）；沒有任務是 None。"""
    m = nav.mission
    if m is None:
        return None
    if getattr(nav, "_stopzone_since", None) is not None:
        return "stopped_obstacle"
    p = PUBLIC_PHASE.get(m.phase, m.phase)
    if p == "moving" and getattr(nav, "_turning", False):
        return "turning"
    return p


def voice_stop(st: dict | None, baseline, mission_id: str | None, id_unique: bool = False) -> dict | None:
    """這一趟是不是被本機語音停下（停止句、停止句沒在聽）。`baseline` 是任務開始時的 (`voice_stop`, `last_stop`)。

    先看 duckd 的 `voice_stop {mission_id, keyword_id, t_ms, at, stale, cause}`（A 線 2026-12-21），和開始時不同才算；
    沒有這個欄位（舊版）就看 `last_stop.cause`。`mission_id` 對不上（duckd 寧可多停）照樣算，另外標 `stale`。
    `id_unique`：`mission_id` 是 duckd 給的（每趟不同）時，帶這個 id 的那筆就算和開始時一樣也算（duckd 開 `tapgo run`
    之後、第一次讀到之前就停了）。控制台任務的 id 是導航自己的 `m_0001`，每趟重複，不能這樣認。
    回傳 {cause, mission_id, stale} 或 None。"""
    if not isinstance(st, dict):
        return None
    base_vs, base_ls = baseline if isinstance(baseline, tuple) else (None, baseline)
    for cur, base in ((st.get("voice_stop"), base_vs), (st.get("last_stop"), base_ls)):
        if not isinstance(cur, dict) or cur.get("cause") not in VOICE_STOP_CAUSES:
            continue
        mid = cur.get("mission_id")
        if cur == base and not (id_unique and mission_id is not None and mid == mission_id):
            continue
        stale = bool(cur.get("stale")) or (mid is not None and mission_id is not None and mid != mission_id)
        return {"cause": cur["cause"], "mission_id": mid, "stale": stale}
    return None


def release_rise(ok: bool, reason: str | None, cause: str | None, arrive_rise: bool = True) -> bool:
    """任務結束放開看路時要不要抬頭：到點照 `arrive_rise`；失敗看原因（NO_RISE_CAUSES、imu_* 不抬）。"""
    if ok:
        return arrive_rise
    c = cause or reason or ""
    return not (c in NO_RISE_CAUSES or c.startswith("imu_"))


@dataclass
class RunResult:
    done: bool = False
    ok: bool = False
    reason: str | None = None
    cause: str | None = None
    events: list[dict] = field(default_factory=list)
    sent: int = 0
    #: 被 duckd 擋下時的回覆（`reason: preempted`，含當時的 `owner`）；結束時 drive-stop 被擋也記在這裡，不當錯誤
    preempted: dict | None = None
    #: 外部停止時 duckd 當時的狀態（`state`、`fault`）
    stopped: dict | None = None
    #: 航向對照（診斷用，2026-12-20 L 形實機導航 turn_deg 和 duckd yaw 差約 0.9°，原因未知）：
    #: 第一個有航向的 frame（`start`）與任務結束那一拍（`end`，完成、失敗、取消都記）的 duckd `heading.yaw_deg`、
    #: `heading.t`，和當下導航自己的偏航與時間。只印到 stdout，不進事件、不改 schema。
    yaw_check: dict = field(default_factory=dict)
    #: 看路請求的紀錄：送了幾次、失敗幾次（舊版 duckd 回 unknown cmd）、頭不能用的原因（`blocked`）、結束時放開的結果、
    #: 回充確認窗開著時放開的結果與停車找標籤（`raised`，每次一筆；`blocked` 是那一次被 duckd 擋下的原因）
    head_look: dict = field(default_factory=lambda: {"sent": 0, "failed": 0, "error": None, "blocked_first": None,
                                                      "last_blocked": None, "at_pose": None, "released": None, "raised": []})
    #: 失敗時的頭暈表情（§8.8）：沒送是 None；送了記 {expression, ok, error, sound}。`sound` 照抄 duckd 回覆
    #: （`played` true／false／null），不推定有聲音
    fail_express: dict | None = None
    #: 任務心跳的紀錄：送了幾次、失敗幾次與第一個錯誤（舊版 duckd：unknown cmd）、結束時放開的結果
    mission_beat: dict = field(default_factory=lambda: {"id": None, "origin": None, "sent": 0, "failed": 0, "error": None,
                                                         "released": None})
    #: 被本機語音停下時：{cause, mission_id, stale}（`voice_stop`）
    voice_stop: dict | None = None
    #: 供電欄位（`_power_data`）：`pi_unmonitored_s`、`low_voltage_kind`，有才有
    power: dict = field(default_factory=dict)
    #: 發過的對外階段（依序）：{phase, detail, t（從執行器建立起算的秒數）}
    phases: list = field(default_factory=list)


class FrameBuilder:
    """`drive-status` 回覆 → `SensorFrame`。"""

    def __init__(self, max_age_s: float = 0.3, odom_max_age_s: float = 0.5):
        self.max_age_s = max_age_s
        self.odom_max_age_s = odom_max_age_s
        #: 鏈輪里程（累計值，`drive-start` 不歸零：只用增量）
        self._od_d: float | None = None
        self._od_t: float | None = None
        self._od_src: str | None = None
        self._od_speed: float | None = None
        self._dock_power: dict | None = None  # 上一次讀到的插座報告
        self._t: float | None = None
        self._yaw: float | None = None  # rad，累積
        self._read_t: float | None = None
        self._rate: float | None = None
        self._t_src: str | None = None  # "heading.t"／"age_s"：兩種時間不同時鐘，換來源就重新起算
        #: 最近一拍用了哪些欄位（測試與記錄用）
        self.used: dict[str, str | None] = {"time": None, "moving": None, "odom": None}

    def build(self, st: dict | None, now: float) -> SensorFrame:
        dt = 0.0 if self._t is None else max(0.0, now - self._t)
        self._t = now
        gyro = None
        if st and st.get("ok"):
            h = st.get("heading") or {}
            age = h.get("age_s")
            if h.get("ok") and h.get("yaw_deg") is not None and age is not None and age <= self.max_age_s:
                yaw = float(h["yaw_deg"]) * DEG
                # 讀值時間：duckd 有 `heading.t`（實際取樣時間，duckd 的單調時鐘）就用它，只拿來算差；
                # 沒有（舊版 duckd）就退回「收到回覆的時間 − age_s」
                src = "heading.t" if h.get("t") is not None else "age_s"
                read_t = float(h["t"]) if src == "heading.t" else now - float(age)
                if src != self._t_src:  # 不能跨時鐘相減；上一個轉速沿用一拍
                    self._read_t = self._yaw = None
                    self._t_src = src
                self.used["time"] = src
                if self._read_t is not None and read_t - self._read_t > 1e-4:
                    self._rate = (yaw - self._yaw) / (read_t - self._read_t)
                    self._yaw, self._read_t = yaw, read_t
                elif self._read_t is None:
                    self._yaw, self._read_t = yaw, read_t
                gyro = self._rate if self._rate is not None else 0.0
            else:
                self._read_t = self._yaw = self._rate = None
                self.used["time"] = None
            ap = st.get("applied")
            drv = st.get("drive") or {}
            if st.get("state") in ("ready", "stopping"):
                applied = (float(ap["vx"]), 0.0, float(ap["yaw"])) if ap else (0.0, 0.0, 0.0)
                moving = (st.get("measured") or {}).get("moving")
                if moving is not None:  # 量到的（輪子回讀）；null＝讀不到或太舊，不能當成沒在動，退回指令端
                    stepping, self.used["moving"] = bool(moving), "measured"
                else:
                    stepping = None if "stopped" not in drv else not drv["stopped"]
                    self.used["moving"] = "drive.stopped"
                track = self._track_speed(st.get("odometry"), now)
            else:  # 扭力關著（還沒 start、閒置關掉、急停後）：車不會動，不要讓導航以為照自己的指令在走
                applied, stepping = (0.0, 0.0, 0.0), False
                track = self._track_speed(None, now)  # off 時 duckd 不讀鏈輪：t 是 null 或舊值，不算故障
        else:
            self._read_t = self._yaw = self._rate = None
            applied, stepping = None, None
            track = self._track_speed(None, now)
            self.used = {"time": None, "moving": None, "odom": None}
        if st and st.get("ok"):
            measured = (st.get("measured") or {}).get("moving")
            dp = self._dock_power = st.get("dock_power") if isinstance(st.get("dock_power"), dict) else None
        else:  # 這一拍沒讀到：不能當成「沒有插座」而提早關窗，也不能拿舊報告來確認
            measured = None
            dp = None if self._dock_power is None else {**self._dock_power, "usable": False, "usable_why": "status_missing"}
        return SensorFrame(t=now, dt=dt, gyro_z=gyro, applied_cmd=applied, stepping=stepping, track_speed=track,
                           moving=None if measured is None else bool(measured), dock_power=dp)

    def _track_speed(self, od: dict | None, now: float) -> float | None:
        """鏈輪里程增量 ÷ 讀值時間差。讀值時間：有 `odometry.t`（duckd 的單調時鐘，#273）就用；
        沒有但有 `age_s` 就用「收到回覆的時間 − age_s」；兩個都沒有（舊版 duckd）就用收到回覆的時間。
        沒有 `distance_m`、或 `age_s` 超過 `odom_max_age_s`：給 None 並重新起算。"""
        d = None if not od else od.get("distance_m")
        age = None if not od else od.get("age_s")
        if d is None or (age is not None and age > self.odom_max_age_s):
            self._od_d = self._od_t = self._od_speed = None
            self.used["odom"] = None
            return None
        if od.get("t") is not None:
            src, read_t = "odometry.t", float(od["t"])
        elif age is not None:
            src, read_t = "age_s", now - float(age)
        else:
            src, read_t = "reply", now
        if src != self._od_src:  # 不能跨時鐘相減
            self._od_d = self._od_t = self._od_speed = None
            self._od_src = src
        self.used["odom"] = src
        d = float(d)
        if self._od_t is None:
            self._od_d, self._od_t = d, read_t
        elif read_t - self._od_t > 1e-4:
            self._od_speed = abs(d - self._od_d) / (read_t - self._od_t)
            self._od_d, self._od_t = d, read_t
        # 讀值時間沒變（duckd 這一圈沒讀到新的鏈輪位置）：沿用上一個速率；太舊由 age_s 擋
        return self._od_speed


def low_voltage_stop(st: dict | None) -> bool:
    """duckd 是不是**這一趟**因為行駛中低電壓停車（A 線 #288）。只認有新鮮度的訊號：
    `fault` 裡有 `low_voltage` 開頭的一條（fault 在 drive-start 時清掉），或 `low_voltage.hold_remaining_s` > 0
    （保留期內不能出發，任務中途看到一定是這一趟剛觸發）。
    不看 `last_stop.cause`：安全監看的停車（過熱、堵轉……）不更新 last_stop，上一趟的低電壓會留著，會回報錯原因（整合線 2026-12-20）。"""
    if not st:
        return False
    if any(str(f).startswith("low_voltage") for f in (st.get("fault") or [])):
        return True
    lv = st.get("low_voltage")
    try:
        return isinstance(lv, dict) and float(lv.get("hold_remaining_s") or 0) > 0
    except (TypeError, ValueError):
        return False


#: duckd 傾角停車的原因（A 線 #345）：`fault` 那一條的開頭，也是 `drive-*` 回覆的 `reason`
TILT_CAUSES = ("tilt_unknown", "tilt")


def tilt_stop(st: dict | None) -> str | None:
    """duckd 是不是**這一趟**因為傾斜（`tilt`）或讀不到傾角（`tilt_unknown`）停車。只看 `fault`（drive-start 時清掉）：
    `tilt.latched` 也可能是別的原因先停、之後車才歪，`last_trip`、`last_stop` 可能是上一趟的，都不拿來當原因。"""
    for f in (st or {}).get("fault") or []:
        code = str(f).partition("：")[0]
        if code in TILT_CAUSES:
            return code
    return None


def tilt_latched(st: dict | None) -> bool:
    t = (st or {}).get("tilt")
    return isinstance(t, dict) and bool(t.get("latched"))


def low_voltage_trip(st: dict | None) -> dict | None:
    lv = (st or {}).get("low_voltage")
    trip = lv.get("last_trip") if isinstance(lv, dict) else None
    return trip if isinstance(trip, dict) else None


def pi_unmonitored(st: dict | None) -> float | None:
    """duckd 累計「行駛中讀不到 Pi 供電」的秒數；舊版 duckd 沒有這個欄位是 None。"""
    lv = (st or {}).get("low_voltage")
    pi = lv.get("pi") if isinstance(lv, dict) else None
    v = pi.get("unmonitored_s") if isinstance(pi, dict) else None
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


class NavRunner:
    """一個任務的執行器。`request(req) -> dict | None` 是 duckd 本機控制介面（測試時換成假 duckd）。"""

    def __init__(self, nav: Navigator, request, clock=time.monotonic, cfg: RunnerConfig | None = None, front=None,
                 arrive_rise: bool = True, stop_baseline=None, tags=None, look=None):
        """`front`：前方鏡頭的來源（`duck_nav.front.FrontReceiver` 或測試的假來源，要有 `poll(now)`）。
        只有 navigator 開了 `front_vision` 才有意義；None＝第一階段，沒有鏡頭。
        `arrive_rise`：到點放開看路時抬不抬頭（回到家由呼叫端照 `home_rise` 決定；其他地點抬頭進入對話姿勢）。"""
        self.nav, self.request, self.clock = nav, request, clock
        #: 標籤觀測的來源（`poll(now) -> list[TagObservation]`）；只有 `NavConfig.tag_localization` 或 `dock_align` 打開才讀（ADR-0037）
        self.tags = tags
        #: 向感知端要標籤或門口觀測的收送（`look_link.LookLink`）；None＝沒有打開
        self.look = look
        self.arrive_rise = arrive_rise
        self._look_t = -math.inf
        self._talking_t = -math.inf  # duckd 上一次說頭給對話用的時間
        self._look_paused = False  # 回充確認窗開著：不送看路請求
        self.front = front
        self.cfg = cfg or RunnerConfig()
        self.frames = FrameBuilder(self.cfg.heading_max_age_s)
        self.result = RunResult()
        self._last_sent: tuple[float, float] | None = None
        self._status_ok_t: float | None = None
        self._mismatch = 0
        self._started = False
        self._last_start_try = -math.inf
        self._stopped_sent = False
        self._last_heading: dict | None = None
        #: duckd 有沒有做來源仲裁（看到自己的 drive-cmd 回覆帶 owner.source == mission 才算；之前用後備的偵測）
        self.arbitrated = False
        if self.cfg.origin not in MISSION_ORIGINS:
            raise ValueError(f"origin 要是 {MISSION_ORIGINS} 之一，收到 {self.cfg.origin!r}")
        self._beat_t = -math.inf
        self._departed = False
        self._phase_last: str | None = None
        self._phase_t = -math.inf
        #: 任務開始前 duckd 的 `last_stop`（之後不同才算這一趟的停車）；None＝還沒讀到
        #: 呼叫端可以給（`tapgo` 拿鎖後第一次讀到的 (`voice_stop`, `last_stop`)），出發前那段的停車才不會被當成基準吃掉
        self._stop_baseline = stop_baseline
        self._baseline_read = stop_baseline is not None
        self._last_st: dict | None = None
        self._t0 = clock()
        #: 任務第一次讀到的狀態：`last_trip` 會留著上一趟的、`unmonitored_s` 是累計，都要和這個比
        self._power_base: tuple[dict | None, float | None] | None = None

    def _drive(self, cmd: str, **fields) -> dict | None:
        return self.request({"cmd": cmd, **fields, "source": SOURCE})

    # ------------------------------------------------------------ 開始
    def begin(self, place: str, start_pose: Pose2D, sigma_xy: float = 0.02, sigma_yaw: float = 0.05) -> dict:
        """設定起點並開始任務（ADR-0028 §2.4：每個任務都從人擺好的起點出發）。"""
        self.nav.on_dock = False
        self.nav.loc.set_pose(start_pose, sigma_xy, sigma_yaw)
        r = self.nav.go_to(place, request_id=self.cfg.mission_id)
        if r.get("status") != "accepted":
            self._finish(False, r.get("reason"), "rejected")
            return r
        self._status_ok_t = self.clock()
        self._drive_start(self.clock())
        return r

    def begin_point(self, x: float, y: float, yaw: float | None, start_pose: Pose2D, sigma_xy: float = 0.02,
                    sigma_yaw: float = 0.05, on_dock: bool = False) -> dict:
        """從給定的位姿與不確定度出發，走到地圖上的任意一點（ADR-0030）。
        `on_dock`：可能停在充電座上（`tapgo` 位姿檔的 `maybe_on_dock`）：先直線出座再規畫（地圖要有 `dock`）。"""
        self.nav.on_dock = bool(on_dock)
        self.nav.loc.set_pose(start_pose, sigma_xy, sigma_yaw)
        r = self.nav.go_to_point(x, y, yaw, request_id=self.cfg.mission_id)
        if r.get("status") != "accepted":
            self._finish(False, r.get("reason"), "rejected")
            return r
        self._status_ok_t = self.clock()
        self._drive_start(self.clock())
        return r

    def begin_home(self, start_pose: Pose2D, sigma_xy: float = 0.02, sigma_yaw: float = 0.05, on_dock: bool = False) -> dict:
        """回充（ADR-0032 §2.4）：走到座前 → 轉身 → 倒退進座 → 等充電訊號（導航核心的 `return_home`）。
        地圖要有充電座（`nav.map.dock`）。`on_dock`：可能已在座上時先直線出座，再照常回充。"""
        self.nav.on_dock = bool(on_dock)
        self.nav.loc.set_pose(start_pose, sigma_xy, sigma_yaw)
        r = self.nav.return_home(request_id=self.cfg.mission_id)
        if r.get("status") != "accepted":
            self._finish(False, r.get("reason"), "rejected")
            return r
        self._status_ok_t = self.clock()
        self._drive_start(self.clock())
        return r

    def _drive_start(self, now: float) -> bool:
        self._last_start_try = now
        r = self._drive("drive-start")
        if r and r.get("ok"):  # 包括 {ok: true, already: true}：已經可以開
            self._started = True
            return True
        if r and r.get("reason") == "preempted":  # 人擁有開車權（A 線預定讓 start 也看擁有權）
            self.result.preempted = {"from": "drive-start", "owner": r.get("owner")}
            self._abort(self._voice_stop(self._last_st) or "operator_preempted", send_stop=False)
            return False
        if r and str(r.get("reason", "")) in ("imu_unavailable", "imu_calibration_invalid", "low_voltage", *TILT_CAUSES):
            # imu_bias_not_ready 是暫時的：靜止 1 s 後再試。low_voltage：duckd 剛因行駛中低電壓停車、保留期內（A 線 #288）。
            # tilt：要人扶正才會解除，重試沒有用（A 線 #345）
            self._abort(str(r["reason"]), send_stop=False)
        return False

    # ------------------------------------------------------------ 每拍
    def tick(self) -> RunResult:
        if self.result.done:
            return self.result
        now = self.clock()
        self._look(now)
        self._beat(now)
        self._look_request(now)
        st = self.request({"cmd": "drive-status"})
        if st and st.get("ok"):
            self._status_ok_t = now
            self._last_st = st
            if self._power_base is None:
                self._power_base = (low_voltage_trip(st), pi_unmonitored(st))
            if not self._baseline_read:
                self._stop_baseline, self._baseline_read = (st.get("voice_stop"), st.get("last_stop")), True
        elif self._status_ok_t is not None and now - self._status_ok_t > self.cfg.status_timeout_s:
            self._abort("duckd_unreachable")
            return self.result
        frame = self.frames.build(st, now)
        # 看路請求的回覆說頭給對話用：有沒有鏡頭都知道。太久沒有成功的回覆就不算，免得一直等到上限。
        # 放開看路（抬頭看、確認窗）時不送請求，那時導航也不看它
        frame.talking = now - self._talking_t <= TALKING_VALID_S
        if self.front is not None:
            frame.front = self.front.poll(now)  # 沒過期的最新一包；過期或沒收到是 None（navigator 當成看不清楚）
        use_tags = self.nav.cfg.tag_localization or self.nav.cfg.dock_align  # 路上找標籤，或座前對位
        if self.tags is not None and use_tags:
            frame.tags = list(self.tags.poll(now))
            frame.head_down = None if self._look_paused else self.result.head_look["at_pose"]
        if self.look is not None:
            tags, frame.door_looks = self.look.poll(now)
            if use_tags:
                frame.tags, frame.tag_views = tags, self.look.tag_views
                frame.head_down = None if self._look_paused else self.result.head_look["at_pose"]
            frame.look_ok = self.look.allowed(self.nav._dr_distance)
        h = (st or {}).get("heading") or {} if st and st.get("ok") else {}
        if h.get("yaw_deg") is not None:
            self._last_heading = {"duckd_yaw_deg": float(h["yaw_deg"]), "duckd_t": h.get("t"), "runner_t": now}
            if "start" not in self.result.yaw_check:
                self.result.yaw_check["start"] = self._yaw_sample()

        if st and st.get("ok"):
            if self.arbitrated:
                o = st.get("owner")
                if isinstance(o, dict) and o.get("source") not in (None, SOURCE):
                    self.result.preempted = {"from": "drive-status", "owner": o}
                    self._abort(self._voice_stop(st) or "operator_preempted", send_stop=False)
                    return self.result
            elif self._override_seen(st):
                self._abort("console_override", send_stop=False)
                return self.result
        if st and st.get("ok") and st.get("drive", {}).get("estop"):
            self._abort("estop")
            return self.result
        if st and st.get("ok") and self.result.sent > 0 and st.get("state") in ("stopping", "off"):
            # 任務進行中每拍都在送指令，duckd 不會閒置關扭力：送過指令之後變成 stopping／off 一定是外面停的
            # （人按停止、安全條件、匯流排被借走）。讓：任務取消，不再 drive-start、不送指令（人的 drive-stop 會清掉擁有權，
            # 只看 owner 抓不到）。
            self.result.stopped = {"state": st.get("state"), "fault": list(st.get("fault") or [])}
            vs = self._voice_stop(st)
            self._abort(vs or tilt_stop(st) or ("low_voltage" if low_voltage_stop(st) else "stopped_externally"), send_stop=False)
            return self.result

        out = self.nav.step(frame)
        self._take(out.events)
        if self.nav.mission is None:
            last = self.nav.last_mission
            self._send_stop()  # 先停車，再放開看路（_finish 裡）
            self._finish(last is not None and last.status == "done", None if last is None else last.reason, None)
            return self.result

        if (st and st.get("ok") and self.result.sent == 0 and st.get("state") == "off"
                and now - self._last_start_try >= self.cfg.restart_every_s):
            self._drive_start(now)  # 只在任務一開始、還沒送出過指令時重試（例如等零偏）
            if self.result.done:
                return self.result
        if not self._departed and (abs(out.vx) > 1e-4 or abs(out.yaw_rate) > 1e-4):
            self._departed = True  # 第一筆前進或轉動之前發 departing（ADR-0032 §3.3 第 5 步）
            self._phase_event("departing", "first_motion", now)
        elif self._departed:
            self._phase_tick(now)
        r = self._drive("drive-cmd", vx=round(out.vx, 4), vy=0.0, yaw=round(out.yaw_rate, 4), duration=self.cfg.command_s)
        if r and r.get("ok"):
            self._last_sent = (round(out.vx, 4), round(out.yaw_rate, 4))
            self.result.sent += 1
            o = r.get("owner")
            if isinstance(o, dict) and o.get("source") == SOURCE:
                self.arbitrated = True  # duckd 有仲裁：之後以它為準，不用後備的偵測
        elif r is not None:
            reason = str(r.get("reason") or "")
            if reason == "preempted":  # 人在開車：讓，不重試、不搶回來（§2.3 第 1 點）；本機語音停車也是操作者身分
                self.result.preempted = {"from": "drive-cmd", "owner": r.get("owner")}
                self._abort(self._voice_stop(self._last_st) or "operator_preempted", send_stop=False)
            elif reason == "low_voltage" or reason in TILT_CAUSES:  # duckd 已照斜坡停車（A 線 #288、#345）：不送 drive-stop，任務失敗
                self._abort(reason, send_stop=False)
            elif reason.startswith("imu_") or reason == "estop" or "estop" in str(r.get("error", "")).lower() or "緊急停止" in str(r.get("error", "")):
                self._abort(reason or "estop")
        return self.result

    def _override_seen(self, st: dict) -> bool:
        """別人在開車（ADR-0028 §2.3 第一階段：只能偵測，不能防止）。"""
        mine = self._last_sent
        turn = st.get("turn") or {}
        other_turn = bool(turn.get("active"))  # 導航不用 drive-turn：有轉到角度在跑就是別人
        diff = False
        if mine is not None:
            req = st.get("vx_requested")
            if req is not None and abs(float(req) - mine[0]) > 1e-3:
                diff = True
            # 不能比 `last.cmd`：真 duckd 那是 track_core 這一圈的輸出（vx 讓路後、轉速內迴路補過打滑），
            # 只要在轉就對不上（2026-12-19 J 線發現）。`yaw_requested`（原本要的車身轉速）有才比（A 線 PR-1 會加）。
            yreq = st.get("yaw_requested")
            if yreq is not None and abs(float(yreq) - mine[1]) > 1e-3:
                diff = True
        self._mismatch = self._mismatch + 1 if (diff or other_turn) else 0
        return self._mismatch >= self.cfg.override_ticks

    # ------------------------------------------------------------ 頭
    def _look(self, now: float) -> None:
        """看路請求（A 線 #295）：每 look_every_s 送一次。頭不能用（`look.blocked`）只記一筆、照樣走：
        沒有鏡頭時頭的姿勢不影響導航（整合線定）；有鏡頭時 navigator 從鏡頭資料的 `head` 照 ADR-0029 判斷。"""
        if not self.cfg.head_look:
            return
        if self.nav.confirming:
            self._pause_look(now, self.arrive_rise)
            return
        if self.nav.looking_up:  # 停車找標籤：任務中，照「停下才抬頭」，和到了哪裡、休息時段無關；安全原因由 duckd 擋
            self._pause_look(now, True, self.nav.look_pose)
            return
        if self._look_paused:  # 窗結束、要開出去重試：馬上再低頭
            self._look_paused, self._look_t = False, -math.inf
        if now - self._look_t < self.cfg.look_every_s:
            return
        self._look_t = now
        hl = self.result.head_look
        hl["sent"] += 1
        r = self.request({"cmd": "head-look", "source": SOURCE, "ttl_s": self.cfg.look_ttl_s})
        if not r or not r.get("ok"):
            hl["failed"] += 1
            if r is not None and hl["error"] is None:
                hl["error"] = r.get("reason") or r.get("error")
            return
        look = r.get("look") if isinstance(r.get("look"), dict) else {}
        blocked = look.get("blocked")
        if blocked and blocked != hl["last_blocked"]:
            if hl["blocked_first"] is None:
                hl["blocked_first"] = blocked
            self.nav.note("head_unavailable", {"head_blocked": blocked})
        hl["last_blocked"] = blocked
        self._talking_t = now if blocked == "conversation" else -math.inf
        hl["at_pose"] = look.get("at_pose")

    def _look_request(self, now: float) -> None:
        """抬頭看標籤或門口的請求。在心跳之後送：感知端只認 duckd 心跳裡的任務編號，心跳還沒成功過就先不送。"""
        if self.look is None:
            return
        mb = self.result.mission_beat
        self.look.request(self.nav.look_request() if mb["sent"] > mb["failed"] else None, self.beat_id(), now, self.nav._dr_distance)

    def _pause_look(self, now: float, rise: bool, pose: str | None = None) -> None:
        """回充確認窗開著（車停穩、在座上等 1～2 分鐘）：放開看路，頭回對話姿勢（整合線 2026-12-24 定；移動＝低頭、到了＝抬頭）。
        抬不抬照 `arrive_rise`，和回到家一樣：休息時段不抬。只送頭的請求，開車的 0 速度指令照送，扭力與開車權不變。

        `pose`：停車抬頭看標籤、門口或充電座時帶 `look_up`，請 duckd 抬到看得到的固定角度，不跟使用者設定的對話姿勢走；角度只在 duckd 定。
        看的期間每 `look_every_s` 重送同一則：途中有人對話時頭會被借走，對話結束後 duckd 收到才會再抬上來。舊版 duckd 不認得這個欄位，
        而且看路請求已經放開，重送不會有動作。"""
        hl = self.result.head_look
        if hl["sent"] == 0:
            return
        req = {"cmd": "head-look", "source": SOURCE, "release": True, "rise": rise, **({"pose": pose} if pose else {})}
        if self._look_paused:
            if pose and now - self._look_t >= self.cfg.look_every_s:
                self._look_t = now
                self._note_up_blocked(self.request(req))
            return
        self._look_paused, self._look_t = True, now
        hl["at_pose"] = None
        rep = self.request(req)
        last = (((rep or {}).get("look") or {}).get("last") or {}) if isinstance(rep, dict) else {}
        hl["raised"].append({"rise": rise, "ok": bool(rep and rep.get("ok")), "rise_veto": last.get("rise_veto"), "blocked": []})
        self._note_up_blocked(rep)

    def _note_up_blocked(self, rep) -> None:
        """這一次抬頭被 duckd 擋下的原因（`look.last.blocked`，不重複、照出現順序）：只供查原因，導航不靠它決定任何事。"""
        look = rep.get("look") if isinstance(rep, dict) else None
        last = look.get("last") if isinstance(look, dict) else None
        why = last.get("blocked") if isinstance(last, dict) else None
        seen = self.result.head_look["raised"][-1]["blocked"]
        if isinstance(why, str) and why not in seen:
            seen.append(why)

    def _release_look(self) -> None:
        """任務結束：放開看路。到點照 arrive_rise；失敗照原因（release_rise）。只在送過看路請求時送。"""
        hl = self.result.head_look
        if not self.cfg.head_look or hl["sent"] == 0 or hl["released"] is not None:
            return
        r = self.result
        # 別的原因先停、之後車才歪也一樣不抬（A 線 #345 的 latched）
        rise = release_rise(r.ok, r.reason, r.cause, self.arrive_rise) and not tilt_latched(self._last_st)
        rep = self.request({"cmd": "head-look", "source": SOURCE, "release": True, "rise": rise})
        last = (((rep or {}).get("look") or {}).get("last") or {}) if isinstance(rep, dict) else {}
        hl["released"] = {"rise": rise, "ok": bool(rep and rep.get("ok")), "rise_veto": last.get("rise_veto")}

    # ------------------------------------------------------------ 任務心跳與對外階段（ADR-0032）
    def beat_id(self) -> str | None:
        if self.cfg.mission_id:
            return self.cfg.mission_id
        m = self.nav.mission or self.nav.last_mission
        return None if m is None else m.mission_id

    def current_phase(self) -> str | None:
        return public_phase(self.nav) if self._departed else PHASE_PREPARING

    def _beat(self, now: float) -> None:
        """任務心跳：每 beat_every_s 送一次，帶現在的對外階段。duckd 只轉送、不解讀 `phase`。"""
        if not self.cfg.mission_beat or now - self._beat_t < self.cfg.beat_every_s - 1e-6:  # 1e-6：浮點的 0.5 s 不多等一拍
            return
        mid = self.beat_id()
        if mid is None:
            return
        self._beat_t = now
        mb = self.result.mission_beat
        mb["id"], mb["origin"] = mid, self.cfg.origin
        mb["sent"] += 1
        r = self.request({"cmd": "mission", "id": mid, "origin": self.cfg.origin, "phase": self.current_phase(),
                          "ttl_s": self.cfg.beat_ttl_s})
        if not r or not r.get("ok"):
            mb["failed"] += 1
            if mb["error"] is None:
                mb["error"] = "no_reply" if r is None else (r.get("reason") or r.get("error"))

    def _release_beat(self) -> None:
        mb = self.result.mission_beat
        if not self.cfg.mission_beat or mb["sent"] == 0 or mb["released"] is not None:
            return
        r = self.request({"cmd": "mission", "id": mb["id"], "release": True})
        mb["released"] = {"ok": bool(r and r.get("ok"))}

    def _phase_event(self, phase: str, detail: str | None, now: float) -> None:
        self._phase_last, self._phase_t = phase, now
        self.result.phases.append({"phase": phase, "detail": detail, "t": round(now - self._t0, 2)})
        if not self.cfg.phase_events or self.nav.mission is None:
            return
        m = self.nav.mission
        self.nav._emit("mission_progress", None, {"kind": m.kind, "phase": phase, "detail": detail, "phase_change": True,
                                                  "origin": self.cfg.origin, "progress": round(m.progress, 3)})
        self.result.events += self.nav.take_events()

    def _phase_tick(self, now: float) -> None:
        """階段變了才發；和上一則相隔不到 phase_min_gap_s 就先不發，時間到了還是不同的階段再發（中間的短暫階段會被跳過）。"""
        p = public_phase(self.nav)
        if p is None or p == self._phase_last or now - self._phase_t < self.cfg.phase_min_gap_s:
            return
        self._phase_event(p, self.nav.event_phase(), now)

    def _voice_stop(self, st: dict | None) -> str | None:
        vs = (voice_stop(st, self._stop_baseline, self.beat_id(), id_unique=self.cfg.mission_id is not None)
              if self._baseline_read else None)
        if vs is None:
            return None
        self.result.voice_stop = vs
        return vs["cause"]

    # ------------------------------------------------------------ 結束
    def _power_data(self, cause: str | None) -> dict:
        """任務結果的供電欄位：有幾秒沒監看到 Pi 供電（沒停不代表沒欠壓）；低電壓停車時是哪一種
        （`drive_servo`／`pi_under_voltage`）。`last_trip` 和任務開始時一樣就是上一趟的，不拿來當原因。"""
        trip0, gap0 = self._power_base or (None, None)
        out, gap = {}, pi_unmonitored(self._last_st)
        if gap is not None and gap0 is not None and round(gap - gap0, 1) > 0:
            out["pi_unmonitored_s"] = round(gap - gap0, 1)
        trip = low_voltage_trip(self._last_st)
        if cause == "low_voltage" and self._power_base is not None and trip is not None and trip != trip0 and trip.get("kind"):
            out["low_voltage_kind"] = str(trip["kind"])
        return out

    def _take(self, events: list[dict], cause: str | None = None) -> None:
        for e in events:
            if e.get("event") in ("mission_done", "mission_failed"):
                self.result.power = self._power_data(cause)
                if self.result.power:
                    e["data"] = {**(e.get("data") or {}), **self.result.power}
        self.result.events += events

    def _abort(self, cause: str, send_stop: bool = True) -> None:
        if self.nav.mission is not None:
            self.nav.cancel(detail={"cause": cause})
            self._take(self.nav.take_events(), cause)  # cancel 在 step 外面，事件要自己拿
        if send_stop:
            self._send_stop()
        self._finish(False, "cancelled", cause)

    def _send_stop(self) -> None:
        if not self._stopped_sent:
            self._stopped_sent = True
            r = self._drive("drive-stop")
            if r and r.get("reason") == "preempted" and self.result.preempted is None:
                # 預期的：人正在開車，duckd 不讓導航停掉人的操作。照實記下，不改任務結果
                self.result.preempted = {"from": "drive-stop", "owner": r.get("owner")}

    def _finish(self, ok: bool, reason: str | None, cause: str | None) -> None:
        r = self.result
        if r.done:
            return
        r.done, r.ok, r.reason = True, ok, reason
        if cause is None and not ok:
            for e in reversed(r.events):
                if e.get("event") == "mission_failed":
                    cause = (e.get("data") or {}).get("cause")
                    break
        r.cause = cause
        if self._last_heading is not None:
            r.yaw_check["end"] = self._yaw_sample()
        if self.look is not None:
            self.look.stop(self.clock())  # 先讓感知端結束，再放開心跳
        self._release_look()
        self._release_beat()
        self._fail_express()

    def _fail_express(self) -> None:
        """ADR-0029 的兩種失敗：送 duckd 本機 `express`（頭暈＋音效）。在放開看路之後送：頭照 release 的規則抬起來，眼睛再換表情。
        duck-voice 的靜音、夜間、對話中、冷卻照舊，所以不保證有聲音；回覆照實記下。"""
        r = self.result
        if r.ok or not self.cfg.fail_express or (r.reason, r.cause) not in FAIL_EXPRESS:
            return
        rep = self.request({"cmd": "express", "name": FAIL_EXPRESSION, "duration_s": self.cfg.fail_express_s, "sound": True})
        ok = bool(isinstance(rep, dict) and rep.get("ok"))
        r.fail_express = {"expression": FAIL_EXPRESSION, "ok": ok,
                          "error": None if ok else ((rep or {}).get("error") if isinstance(rep, dict) else "no_reply"),
                          "sound": rep.get("sound") if isinstance(rep, dict) else None}

    def _yaw_sample(self) -> dict:
        """航向對照的一筆：最近一次讀到的 duckd 航向，和導航現在的偏航（地圖座標，度）。"""
        pose = self.nav.loc.pose
        # runner_t：執行器讀到這筆 drive-status 的時間（就是導航這一拍 frame.t 的時鐘）；duckd_t：duckd 的讀值時間
        return {**self._last_heading, "nav_yaw_deg": None if pose is None else round(math.degrees(pose.yaw), 2)}


def yaw_check_delta(yc: dict) -> dict:
    """航向對照：起訖之間 duckd 轉了幾度、導航轉了幾度、兩者差多少（度，wrap 到 ±180）。缺一筆就不算。"""
    a, b = yc.get("start"), yc.get("end")
    if not a or not b or a.get("nav_yaw_deg") is None or b.get("nav_yaw_deg") is None:
        return {}

    def w(d):
        return (d + 180.0) % 360.0 - 180.0

    dd = w(b["duckd_yaw_deg"] - a["duckd_yaw_deg"])
    dn = w(b["nav_yaw_deg"] - a["nav_yaw_deg"])
    return {"duckd_turn_deg": round(dd, 2), "nav_turn_deg": round(dn, 2), "diff_deg": round(w(dd - dn), 2)}


ODOM_CAL_FORMAT = "duck-odom-cal"
#: 校正值的合理範圍：超出多半是量錯或填錯（木地板三趟約 1.009，ADR-0028 §2.9）
ODOM_K_RANGE = (0.8, 1.2)


def read_odom_cal(path: Path | None) -> tuple[float, bool]:
    """本機的鏈輪里程比例校正檔 → (k, 有沒有校正)。沒給檔案：(1.0, False)。
    格式：`{"format": "duck-odom-cal", "format_version": 1, "k": 1.009, ...}`（其他欄位如地面、量測日期只供人看）。"""
    if path is None:
        return 1.0, False
    d = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(d, dict) or d.get("format") != ODOM_CAL_FORMAT or d.get("format_version") != 1:
        raise ValueError(f"{Path(path).name} 不是 {ODOM_CAL_FORMAT} 第 1 版")
    k = d.get("k")
    if isinstance(k, bool) or not isinstance(k, (int, float)) or not ODOM_K_RANGE[0] <= k <= ODOM_K_RANGE[1]:
        raise ValueError(f"{Path(path).name} 的 k 要是 {ODOM_K_RANGE[0]}～{ODOM_K_RANGE[1]} 的數字，收到 {k!r}")
    return float(k), True


def stage1_navigator(duck_map: DuckMap, chassis: str = "tracks_legless", speed: float | None = None,
                     turn_rate: float | None = None, **nav_overrides) -> Navigator:
    """第一階段（純里程）的導航器：設定檔＋`dead_reckoning`、`require_gyro`、`vel_frac` 0.05（ADR-0028 §2.4）。

    `speed`（m/s）、`turn_rate`（rad/s）：慢速跑（ADR-0028 §6，首跑用慢速）。**只能調慢**：比設定檔的前進指令
    （`FWD_CMD`）或原地轉指令（`TURN_CMD`）大就拒絕。給了 `speed`：前進用它、後退不超過它；給了 `turn_rate`：
    原地轉用它、小角度用一半、邊走邊修方向的轉向也不超過它（`steer_yaw_max`）。沒給就照設定檔。
    注意：走得慢，同樣距離花的時間長，里程的不確定度底噪（`vel_floor`、陀螺儀的 `yaw_rate_floor_gyro`）
    累積得多，到「未定位」門檻的距離會比全速短。"""
    prof = load_chassis(chassis)
    gait = prof.gait()
    cruise = nav_overrides.get("cruise_mps")
    if cruise is not None and not 0.0 < cruise <= gait.FWD_CMD:
        raise ValueError(f"cruise_mps 要在 0～{gait.FWD_CMD} m/s（設定檔的前進指令）之間，收到 {cruise}")
    if speed is not None:
        if not 0.0 < speed <= gait.FWD_CMD:
            raise ValueError(f"speed 要在 0～{gait.FWD_CMD} m/s（設定檔的前進指令）之間，收到 {speed}")
        gait.FWD_CMD = float(speed)
        gait.BACK_CMD = -min(abs(gait.BACK_CMD), float(speed))
    if turn_rate is not None:
        if not 0.0 < turn_rate <= gait.TURN_CMD:
            raise ValueError(f"turn_rate 要在 0～{gait.TURN_CMD} rad/s（設定檔的原地轉指令）之間，收到 {turn_rate}")
        gait.TURN_CMD = float(turn_rate)
        gait.TURN_CMD_FINE = float(turn_rate) / 2
        nav_overrides.setdefault("steer_yaw_max", float(turn_rate))
    cfg = prof.nav_config(dead_reckoning=True, require_gyro=True, **{"drive_check": True, "odom_source": True, **nav_overrides})
    cfg = replace(cfg, localizer=replace(cfg.localizer, vel_frac=0.05))
    return Navigator(duck_map, config=cfg, gait=gait, mock=False)


def _parse_pose(s: str) -> Pose2D:
    x, y, yaw = (float(v) for v in s.split(","))
    return Pose2D(x, y, yaw)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m duck_nav.runner", description=__doc__.splitlines()[0])
    ap.add_argument("--map", type=Path, required=True, help="本機的 .duckmap.json（真實地圖不進 repo）")
    ap.add_argument("--socket", default=default_socket())
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--start", help="起點地點 id（地圖 places 裡，要有 yaw）")
    g.add_argument("--pose", help="人工指定起始姿態 x,y,yaw（m、m、rad）")
    ap.add_argument("--home", type=Path, help="鴨子的家覆蓋檔（預設：地圖旁的 <名稱>.home.json，有就套用；ADR-0028 §2.7）")
    ap.add_argument("--max-distance", type=float, default=8.0, help="純里程模式的距離上限（m）")
    ap.add_argument("--speed", type=float, help="前進速度（m/s），上限是底盤設定檔的前進指令；沒給就讀設定的導航速度（讀不到用 0.06）")
    ap.add_argument("--turn-rate", type=float, help="原地轉的車身轉速（rad/s），只能比設定檔慢；邊走邊轉也不超過它")
    ap.add_argument("--odom-cal", type=Path, help="鏈輪里程比例的本機校正檔（duck-odom-cal；沒給＝k 1.0、未校正；ADR-0028 §2.9）")
    ap.add_argument("--front-camera", action="store_true",
                    help="用前方鏡頭的障礙資料（ADR-0029）：收 UDP 127.0.0.1:8796；看不清楚不前進、停滿 4 s 才繞。"
                         "倒退（回充）沒有鏡頭保護；停止區在鏡頭盲區，靠記憶。沒給＝第一階段（沒有鏡頭保護，要有人看著）")
    ap.add_argument("--state-dir", type=Path, default=None,
                    help="任務鎖與位姿檔的目錄（預設 ~/duck/nav/state；和控制台點地圖出發共用，ADR-0030 §4.4）")
    ap.add_argument("--rise-at-home", choices=["auto", "yes", "no"], default="auto",
                    help="目的地是鴨子的家（start／home_spot）時，到了抬不抬頭：auto＝醒著時段（設定 head.awake_start／"
                         "awake_end，預設 06:00～23:00）抬、休息時段與 Pi 沒對時不抬（ADR-0031）。其他地點到了一律抬頭進入對話姿勢")
    ap.add_argument("--settings-dir", type=Path, default=None,
                    help="設定資料夾（讀導航速度與醒著時段 head.awake_start／awake_end；預設 $DUCK_SETTINGS_DIR 或 ~/duck/settings）")
    ap.add_argument("--no-fail-express", action="store_true",
                    help="失敗時不做頭暈表情與音效（ADR-0029 §8.8；由 Nous 下的任務用，讓 Nous 自己決定怎麼表現）")
    ap.add_argument("action", choices=["go"])
    ap.add_argument("place")
    a = ap.parse_args(argv)
    try:
        m, used_home = load_map_with_home(a.map, a.home)
    except (OSError, ValueError, MapError) as exc:
        print(f"地圖或鴨子的家讀不了：{exc}", file=sys.stderr)
        return 2
    if used_home is not None:
        print(f"套用鴨子的家：{used_home.name}（起點 start、家附近的目的地 home_spot）", file=sys.stderr)
    if a.start:
        p = m.places.get(a.start)
        if p is None or p.yaw is None:
            print(f"起點 {a.start} 不在地圖裡或沒有 yaw", file=sys.stderr)
            return 2
        pose = Pose2D(p.x, p.y, p.yaw)
    else:
        pose = _parse_pose(a.pose)
    try:
        k, k_cal = read_odom_cal(a.odom_cal)
        speed = read_speed(a.settings_dir) if a.speed is None else a.speed
        nav = stage1_navigator(m, **nav_speeds(speed), turn_rate=a.turn_rate, dr_max_distance_m=a.max_distance,
                               odom_scale=k, odom_scale_calibrated=k_cal, front_vision=a.front_camera)
    except (OSError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    g = nav.gait
    print(f"前進 {speed:.3f} m/s（最後 {100 * nav.cfg.cruise_slow_m:.0f} 公分 {g.FWD_CMD:.3f}）、原地轉 {g.TURN_CMD:.3f} rad/s、邊走邊轉上限 {nav.cfg.steer_yaw_max:.3f} rad/s、"
          f"距離上限 {a.max_distance:.1f} m、鏈輪里程比例 k {k:.4f}（{'校正檔 ' + a.odom_cal.name if k_cal else '未校正'}）",
          file=sys.stderr)
    from . import tapgo  # 延後 import：tapgo 也 import 這個模組

    state_dir = a.state_dir or tapgo.DEFAULT_STATE_DIR
    # 拿鎖和跑任務分開接：任務中途的 OSError 不能被當成「拿不到鎖」（整合線 2026-12-20）
    lock = tapgo.mission_lock(state_dir)
    try:
        lock.__enter__()
    except BlockingIOError:
        print("已經有任務在跑（任務鎖被拿著，例如控制台點地圖出發），這次不開始", file=sys.stderr)
        return 1
    except OSError as exc:
        print(f"拿不到任務鎖（{exc}），這次不開始", file=sys.stderr)
        return 1
    try:
        return _go(a, m, nav, pose, state_dir)
    finally:
        lock.__exit__(None, None, None)


def _go(a, m, nav, pose, state_dir) -> int:
    from . import tapgo

    request = unix_request(a.socket)
    front = None
    if getattr(a, "front_camera", False):
        from .front import PORT, FrontReceiver

        try:
            front = FrontReceiver(port=PORT)
        except OSError as exc:
            print(f"收不了前方鏡頭的資料（UDP 127.0.0.1:{PORT}：{exc}），這次不開始", file=sys.stderr)
            return 1
        print(f"前方鏡頭模式：收 UDP 127.0.0.1:{PORT}；看不清楚不前進，停滿 4 s 才繞（ADR-0029）", file=sys.stderr)
    else:
        print("第一階段模式：沒有前方鏡頭保護，要有人看著（ADR-0028 §2.5）", file=sys.stderr)
    try:
        return _go_run(a, m, nav, pose, state_dir, request, front)
    finally:
        if front is not None:
            front.close()


def _go_run(a, m, nav, pose, state_dir, request, front) -> int:
    from . import tapgo

    p = m.places.get(a.place)
    home = p is not None and is_home_goal(m, p.x, p.y)
    runner = NavRunner(nav, request, front=front, cfg=RunnerConfig(fail_express=not getattr(a, "no_fail_express", False)),
                       arrive_rise=home_rise(getattr(a, "rise_at_home", "auto"), settings_dir=getattr(a, "settings_dir", None))
                       if home else True)
    r = runner.begin(a.place, pose)
    if r.get("status") != "accepted":
        print(f"任務沒有開始：{r}", file=sys.stderr)
        return 1
    period = 1.0 / runner.cfg.hz
    nxt = time.monotonic()
    try:
        while not runner.result.done:
            runner.tick()
            nxt += period
            time.sleep(max(0.0, nxt - time.monotonic()))
    except KeyboardInterrupt:
        tapgo._safe_abort(runner, "interrupted")
    except Exception as exc:  # noqa: BLE001  任務中途出錯：先停車，再照樣寫位姿、印結果
        print(f"任務迴圈出錯，停車：{exc!r}", file=sys.stderr)
        tapgo._safe_abort(runner, "internal_error")
    res = runner.result
    # 位姿檔：和控制台點地圖出發共用（ADR-0030 §5.1），完成、失敗、取消都寫終點的估計；讀不到 duckd 就不寫
    try:
        marks = tapgo.duckd_marks(request({"cmd": "drive-status"}))
        if nav.loc.pose is not None and marks and marks.get("distance_m") is not None and marks.get("yaw_deg") is not None:
            tapgo.write_pose(state_dir, m.map_version,
                             tapgo.PoseState(nav.loc.pose, nav.loc.pos_sigma, nav.loc.yaw_sigma, "mission_end"), marks, tapgo.boot_id())
            print("已記下終點位置（位姿檔）", file=sys.stderr)
        else:
            print("讀不到 duckd 的里程或航向：沒有記終點位置，下一趟要先回家或在地圖上指定", file=sys.stderr)
    except Exception as exc:  # noqa: BLE001
        print(f"位姿檔寫不了（{exc!r}）：下一趟要先回家或在地圖上指定", file=sys.stderr)
    for e in res.events:
        if e.get("event") in ("mission_done", "mission_failed"):
            print(json.dumps(e, ensure_ascii=False))
    print(f"結果：{'完成' if res.ok else '沒有完成'}（reason={res.reason}，cause={res.cause}）")
    print(json.dumps({"diag": "head_look", **res.head_look}, ensure_ascii=False))
    if res.fail_express is not None:
        print(json.dumps({"diag": "fail_express", **res.fail_express}, ensure_ascii=False))
    yc = res.yaw_check
    if yc:  # 診斷用：導航與 duckd 的航向對照（0.9° 差的原因未知，ADR-0028 §2.10 之後的實機觀察）
        print(json.dumps({"diag": "yaw_check", **yc, **yaw_check_delta(yc)}, ensure_ascii=False))
    return 0 if res.ok else 1


if __name__ == "__main__":
    sys.exit(main())
