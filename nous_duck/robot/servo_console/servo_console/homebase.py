"""拆腿版「鴨子的家」：在控制台改充電座的位置與朝向（2026-12-20）。

使用者在 C 線提出（C 線轉述，原話）：「你讓我可以變更鴨子的家位置，一樣放到控制台網頁中」。

分工（整合線 2026-12-20）：
- 規則只有一份，在 duck_nav（C 線，`python -m duck_nav.homebase show|check|set`）：貼齊牆面、由充電座推出起點與客廳目的地、
  禁區邊界、規劃通不通、寫入與回讀都在那裡。這個模組**不 import duck_nav、不重寫規則**，只用 nav 的 python
  以子行程呼叫它，把使用者點的位置與朝向送過去，把它回的 JSON 原樣交給頁面。
- 控制台這邊只負責：功能開關、同一時間只做一件事、逾時、導航在開車時不准存（問 duckd，見 server.py）。

預設關閉：啟動時沒有同時給 `--nav-map`（地圖檔）與 `--nav-python`（nav-venv 的 python）就不提供，API 不回任何地圖內容。
`--mock` 時改用 repo 的合成地圖（fixture）的**暫存複本**，存檔只寫複本、不動 repo 的檔案。

隱私（ADR-0006、CLAUDE.md 隱私）：
- 地圖內容只在使用者打開「家」分頁時經 API 給頁面；不進建置出來的 HTML、不寫 log、不送外部服務。
- 子行程的 stdout（地圖內容）不寫 log；錯誤只回 C 線 JSON 裡的 `error`，或 stderr 的最後一行（例外類型與訊息）。
- 控制台沒有 token（使用者 2026-11-25 的決定）時，同一個網路裡的人都看得到、改得到。之後要加保護，
  只要擋 `POST /api/homebase` 這一個端點（server.py 的 `ConsoleApp.homebase`）。

驗證層級：單元測試（用假的 homebase 命令列，mock）；還沒接 C 線真的 `duck_nav.homebase`，也沒有在 Pi 上跑過。
"""
from __future__ import annotations

import json
import math
import os
import shutil
import subprocess
import tempfile
import threading
from pathlib import Path

OPS = ("show", "check", "set")
TIMEOUT_S = 10.0
MAX_OUTPUT = 8 * 1024 * 1024
MODULE = "duck_nav.homebase"
#: repo 裡的合成地圖（fixture），--mock 時用它的暫存複本
SYNTHETIC_MAP = Path(__file__).resolve().parents[2] / "navigation" / "maps" / "synthetic_home.duckmap.json"
NAV_DIR_REPO = Path(__file__).resolve().parents[2] / "navigation"
OFF = "沒有設定地圖：控制台啟動時沒有給 --nav-map 與 --nav-python，這個功能關著"


class HomebaseError(Exception):
    """給使用者看的錯誤（中文、不含地圖內容）。"""


class Homebase:
    """呼叫 duck_nav 的「鴨子的家」命令列。`enabled` 為 False 時什麼都不做。"""

    def __init__(self, map_path: Path | str | None = None, nav_python: str | None = None, nav_dir: Path | str | None = None,
                 fixture: bool = False, timeout: float = TIMEOUT_S, run=subprocess.run):
        self.map_path = Path(map_path) if map_path else None
        self.nav_python = nav_python or None
        self.nav_dir = Path(nav_dir) if nav_dir else None
        #: 用的是 repo 的合成地圖（fixture）：頁面要明確標示
        self.fixture = fixture
        self.timeout = timeout
        self._run = run
        self._busy = threading.Lock()
        self._tmp: Path | None = None

    @classmethod
    def from_args(cls, map_path, nav_python, nav_dir, mock: bool) -> "Homebase":
        """啟動參數 → Homebase。實機：兩個都要明確給才開；`--mock` 沒給地圖時用合成地圖的暫存複本。"""
        if mock and not map_path:
            tmp = Path(tempfile.mkdtemp(prefix="duck-homebase-fixture-"))
            copy = tmp / SYNTHETIC_MAP.name
            shutil.copyfile(SYNTHETIC_MAP, copy)
            hb = cls(copy, nav_python or _sys_python(), nav_dir or NAV_DIR_REPO, fixture=True)
            hb._tmp = tmp
            return hb
        if not map_path or not nav_python:
            return cls()
        return cls(Path(map_path).expanduser(), os.path.expanduser(str(nav_python)), Path(nav_dir).expanduser() if nav_dir else None)

    @property
    def enabled(self) -> bool:
        return self.map_path is not None and self.nav_python is not None

    def view(self) -> dict:
        """給 /api/state：只有開關與是不是 fixture，**沒有**地圖內容或路徑。"""
        return {"enabled": self.enabled, "fixture": self.fixture, "reason": None if self.enabled else OFF}

    def call(self, op: str, pose=None) -> dict:
        if not self.enabled:
            raise HomebaseError(OFF)
        if op not in OPS:
            raise HomebaseError(f"不認得的操作：{op}（只有 {'、'.join(OPS)}）")
        payload = None
        if op in ("check", "set"):
            payload = {"pose": _pose(pose)}
        if not self._busy.acquire(blocking=False):
            raise HomebaseError("上一個地圖操作還沒做完，等一下再按")
        try:
            return self._invoke(op, payload)
        finally:
            self._busy.release()

    def _invoke(self, op: str, payload: dict | None) -> dict:
        cmd = [self.nav_python, "-m", MODULE, op, "--map", str(self.map_path)]
        env = {k: v for k, v in os.environ.items() if k in ("PATH", "HOME", "LANG", "LC_ALL", "TZ")}
        if self.nav_dir is not None:
            env["PYTHONPATH"] = str(self.nav_dir)
        env["PYTHONIOENCODING"] = "utf-8"
        try:
            r = self._run(cmd, input=json.dumps(payload).encode() if payload is not None else b"", capture_output=True,
                          timeout=self.timeout, cwd=str(self.nav_dir) if self.nav_dir else None, env=env)
        except subprocess.TimeoutExpired as exc:
            what = "；有沒有寫入不知道，請按「重新讀取」看目前的位置" if op == "set" else ""
            raise HomebaseError(f"duck_nav {op} 超過 {self.timeout:g} 秒沒有回應{what}") from exc
        except OSError as exc:
            raise HomebaseError(f"叫不起 nav 的 python（{exc.strerror or exc}）：--nav-python 對嗎？") from exc
        out = r.stdout or b""
        if len(out) > MAX_OUTPUT:
            raise HomebaseError(f"duck_nav {op} 回的資料太大（{len(out)} bytes），不處理")
        try:
            data = json.loads(out.decode("utf-8"))
            if not isinstance(data, dict):
                raise ValueError
        except ValueError:
            data = None
        if data is None:
            unsure = "；有沒有寫入不知道，請按「重新讀取」看目前的位置" if op == "set" else ""
            raise HomebaseError(f"duck_nav {op} 沒有回 JSON（exit {r.returncode}）{_tail(r.stderr)}{unsure}")
        if r.returncode != 0 or data.get("ok") is False:
            err = str(data.get("error") or f"exit {r.returncode}")[:500]
            raise HomebaseError(f"duck_nav {op}：{err}")
        return data

    def close(self) -> None:
        if self._tmp is not None:
            shutil.rmtree(self._tmp, ignore_errors=True)
            self._tmp = None


def _pose(v) -> list[float]:
    if not isinstance(v, (list, tuple)) or len(v) != 3:
        raise HomebaseError("位置要是 [x, y, 朝向]（公尺、公尺、弧度）")
    out = []
    for x in v:
        if isinstance(x, bool) or not isinstance(x, (int, float)) or not math.isfinite(x) or abs(x) > 1000:
            raise HomebaseError("位置要是有限的數字")
        out.append(float(x))
    return out


def _tail(stderr: bytes | None) -> str:
    """stderr 只取最後一行（通常是例外類型與訊息），不整段轉出（可能有地圖內容）。"""
    lines = [ln for ln in (stderr or b"").decode("utf-8", "replace").splitlines() if ln.strip()]
    return f"：{lines[-1].strip()[:200]}" if lines else ""


def _sys_python() -> str:
    import sys  # noqa: PLC0415

    return sys.executable
