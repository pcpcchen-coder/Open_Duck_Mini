"""鏡頭服務用到的設定（設定頁「鏡頭」分區）：讀進來、回報實際在用的值、寫即時狀態。

誰說了算（一項一項看；規則在 `duck_settings.reader.View.pick`）：

| 設定檔裡 | 開關（`camera.photo`） | 秒數 |
|---|---|---|
| 有寫、合格 | 用設定 | 用設定 |
| 有寫、不合格，或整個檔壞掉 | **當成關**，不退回啟動參數 | 程式預設 |
| 沒寫 | 啟動參數（`--photo`） | 程式預設 |

沒寫時沿用啟動參數，更新之後才不會無聲打開或關掉功能；頁面要看回報才知道實際在用什麼。
隱私設定不在這裡判斷，照舊由 `camera_service.read_privacy` 每秒看檔案，讀不到就不准開鏡頭。

寫兩個檔，**都沒有影像，也沒有看到臉的時間或次數**：

- `<設定資料夾>/applied/duck-camera.json`：`duck_settings.reader.Watcher.report` 的共用格式，內容有變才寫。
- `$RUNTIME_DIRECTORY/status.json`（systemd 的 `/run/duck-camera`，在記憶體裡；服務停了就消失）：現在開或關、在做什麼，
  每 `STATUS_EVERY_S` 秒與有變時寫。不放進上面那個檔，才不會一直寫 SD 卡、在磁碟上留下鏡頭開關的時間。
"""

from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from .photo import IDLE_S, OPEN_MAX_S

SERVICE = "duck-camera"
STATUS_VERSION = 1
STATUS_EVERY_S = 2.0
PRIVACY_KEY, PHOTO_KEY, IDLE_KEY, OPEN_MAX_KEY = "privacy.camera", "camera.photo", "camera.photo_idle_s", "camera.photo_open_max_s"

#: 鏡頭關著的原因 → 頁面直接顯示的話。沒列到的照代碼寫
WHY_TEXT = {
    "idle": "現在沒有事要用鏡頭", "privacy": "鏡頭總開關關著，或讀不到隱私設定", "busy": "手動工具或別的程式在用",
    "no_camera": "沒有接鏡頭，或開不起來", "camera_off": "鏡頭還沒開起來", "no_calibration": "沒有能用的校正檔",
    "eyes_down": "眼睛螢幕沒在顯示，不准開", "ring_not_shown": "青色外環沒有畫出來，不准開", "starting": "正在開",
    "resting": "休息時段", "no_status": "讀不到 duckd 的狀態", "no_model": "沒有看臉的模型檔",
}


@dataclass(frozen=True)
class CameraValues:
    photo: bool = False
    photo_idle_s: float = IDLE_S
    photo_open_max_s: float = OPEN_MAX_S
    #: 設定檔沒寫、照啟動參數的項目
    from_args: tuple[str, ...] = ()
    problems: tuple[str, ...] = ()


class CameraSettings:
    """`duck_settings` 匯入得到才能用（`camera_service.add_settings_path`）。"""

    def __init__(self, directory: Path | None = None, photo_arg: bool = False) -> None:
        from duck_settings import reader, schema  # noqa: PLC0415

        self._schema = schema
        self.photo_arg = photo_arg
        self.watcher = reader.Watcher(directory, SERVICE)

    def read(self) -> CameraValues:
        self.watcher.poll()
        view = self.watcher.view
        problems = [f"{self._schema.BY_KEY[k].label}：設定檔裡的值不合格，{'已當成關' if k == PHOTO_KEY else '先用預設值'}"
                    for k in (PHOTO_KEY, IDLE_KEY, OPEN_MAX_KEY) if view.source(k) == "invalid"]
        if view.source(PHOTO_KEY) == "unreadable":
            problems.append("設定檔讀不到，拍照已當成關")
        return CameraValues(view.pick(PHOTO_KEY, self.photo_arg), float(view[IDLE_KEY]), float(view[OPEN_MAX_KEY]),
                            (PHOTO_KEY,) if view.source(PHOTO_KEY) == "unset" else (), tuple(problems))

    def report(self, v: CameraValues, camera_allowed: bool, idle_why: str | None, privacy_problem: str = "") -> None:
        """`idle_why`：拍照打開了但現在不會有作用的原因。寫不進去不影響服務。"""
        applied = {PRIVACY_KEY: camera_allowed, PHOTO_KEY: v.photo, IDLE_KEY: v.photo_idle_s, OPEN_MAX_KEY: v.photo_open_max_s}
        alerts = [f"讀不到隱私設定，不開鏡頭：{privacy_problem}"] if privacy_problem else []
        alerts += list(v.problems)
        self.watcher.report(applied, "照啟動參數（設定檔沒寫）：" + "、".join(v.from_args) if v.from_args else "",
                            inactive={PHOTO_KEY: idle_why} if v.photo and idle_why else None, alerts=alerts or None)


class StatusFile:
    """即時狀態。`body()` 的欄位固定；頁面看 `at` 判斷過期。"""

    def __init__(self, path: Path | None, clock: Callable[[], float] = time.monotonic, wall: Callable[[], float] = time.time) -> None:
        self.path, self.clock, self.wall = path, clock, wall
        self._last: dict | None = None
        self._next = 0.0

    @staticmethod
    def default_path() -> Path | None:
        """systemd 給的執行期資料夾；不是 systemd 跑的就不寫。"""
        base = os.environ.get("RUNTIME_DIRECTORY", "").split(":")[0]
        return Path(base) / "status.json" if base else None

    def write(self, *, camera: str, doing: str, why: str | None, calibration: str, args_in_use: list[str]) -> None:
        now = self.clock()
        body = {"v": STATUS_VERSION, "camera": camera, "doing": doing, "why": WHY_TEXT.get(why, why), "calibration": calibration, "args_in_use": args_in_use}
        if self.path is None or (body == self._last and now < self._next):
            return
        self._last, self._next = body, now + STATUS_EVERY_S  # 寫失敗也等下一次，不要每個週期都試
        tmp = self.path.with_name(f".{self.path.name}.tmp")
        try:
            tmp.write_text(json.dumps({**body, "at": round(self.wall(), 3)}, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, self.path)
        except OSError:
            pass
