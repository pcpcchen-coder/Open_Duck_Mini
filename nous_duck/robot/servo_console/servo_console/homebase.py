"""拆腿版「鴨子的家」：在控制台改充電座的位置與朝向（2026-12-20）。

使用者在 C 線提出（C 線轉述，原話）：「你讓我可以變更鴨子的家位置，一樣放到控制台網頁中」。

分工（整合線 2026-12-20；介面照 C 線定稿，共用筆記 C-homebase-interface-2026-12-20.md、ADR-0028 §2.7）：
- 規則只有一份，在 duck_nav（C 線）：貼齊牆面、推出起點與家附近的目的地（home_spot）、禁區、規劃通不通、
  寫覆蓋檔 `<名稱>.home.json` 與讀回比對。這個模組**不 import duck_nav、不重寫規則**，用 nav 的 python 以子行程呼叫：
  - `python -m duck_nav.homebase show --map M`：畫圖用的幾何＋目前的家
  - `check|set --map M --at=X,Y[,YAW]`：YAW 是鴨子停好時面向的方向，可以不給（自動背最近的牆）。
    set 自己會問 duckd（`--socket`）導航任務在不在跑。
  - `serve --map M`：常駐、一行一筆 check，拖曳時用（Pi 上每次開新行程光載入 numpy 就要一段時間）；只檢查、不寫。
  - 結束碼 0 通過、1 檢查沒過（照常有 JSON 結果）、2 用法錯或地圖讀不了（`error.message`）。
- 控制台這邊只負責：功能開關、同一時間只做一件事、逾時、存檔前也先問 duckd（server.py；set 自己還會再問一次）。

預設關閉：啟動時沒有同時給 `--nav-map`（地圖檔）與 `--nav-python`（nav-venv 的 python）就不提供，API 不回任何地圖內容。
`--mock` 時改用 repo 的合成地圖（fixture）的**暫存複本**，覆蓋檔寫在暫存資料夾、不動 repo。

隱私（ADR-0006、CLAUDE.md 隱私）：
- 地圖內容只在使用者打開「家」分頁時經 API 給頁面；不進建置出來的 HTML、不寫 log、不送外部服務。
- 子行程的 stdout（地圖幾何）不寫 log；錯誤只回 duck_nav JSON 裡的 `error.message`，或 stderr 的最後一行。
- 不加保護（使用者 2026-12-20 決定，整合線轉述原話「可以，不用保護」）：控制台照舊區網開放、沒有 token，
  同一個 Wi-Fi 的人看得到格局、改得到位置。之後若要加保護，只要擋 `POST /api/homebase` 這一個端點
  （server.py 的 `ConsoleApp.homebase`）。

驗證層級：單元測試（假的 duck_nav，mock）＋對 C 線 PR #267 的 duck_nav.homebase 跑合成地圖（本機）；沒有在 Pi 上跑過。
"""
from __future__ import annotations

import json
import math
import os
import queue
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path

OPS = ("show", "check", "set")
TIMEOUT_S = 10.0
#: serve 每筆 check 等多久（Mac 上約 36 ms；Pi 4 還沒量，C 線估計慢幾倍）
SERVE_TIMEOUT_S = 3.0
#: serve 多久沒用就關掉（不讓地圖一直待在記憶體裡）
SERVE_IDLE_S = 120.0
MAX_OUTPUT = 8 * 1024 * 1024
MODULE = "duck_nav.homebase"
#: repo 裡的合成地圖（fixture），--mock 時用它的暫存複本
SYNTHETIC_MAP = Path(__file__).resolve().parents[2] / "navigation" / "maps" / "synthetic_home.duckmap.json"
NAV_DIR_REPO = Path(__file__).resolve().parents[2] / "navigation"
OFF = "沒有設定地圖：控制台啟動時沒有給 --nav-map 與 --nav-python，這個功能關著"
UNSURE = "；有沒有寫入不知道，請按「重新讀取」看目前的位置"


class HomebaseError(Exception):
    """給使用者看的錯誤（中文、不含地圖內容）。"""


class Homebase:
    """呼叫 duck_nav 的「鴨子的家」命令列。`enabled` 為 False 時什麼都不做。"""

    def __init__(self, map_path: Path | str | None = None, nav_python: str | None = None, nav_dir: Path | str | None = None,
                 fixture: bool = False, duckd_socket: Path | str | None = None, timeout: float = TIMEOUT_S,
                 serve_timeout: float = SERVE_TIMEOUT_S, run=subprocess.run, popen=subprocess.Popen):
        self.map_path = Path(map_path) if map_path else None
        self.nav_python = nav_python or None
        self.nav_dir = Path(nav_dir) if nav_dir else None
        #: 用的是 repo 的合成地圖（fixture）：頁面要明確標示
        self.fixture = fixture
        #: set 時給 duck_nav 的 `--socket`（它自己問 duckd 導航任務在不在跑）；None＝用 duck_nav 的預設
        self.duckd_socket = str(duckd_socket) if duckd_socket else None
        self.timeout = timeout
        self.serve_timeout = serve_timeout
        self._run = run
        self._popen = popen
        self._busy = threading.Lock()
        self._tmp: Path | None = None
        self._serve: _Serve | None = None
        self._seq = 0
        #: 任務鎖的目錄（ADR-0030 §4.4；set 時給 duck_nav 的 `--state-dir`）；None＝用 duck_nav 的預設 ~/duck/nav/state
        self.state_dir: Path | None = None

    @classmethod
    def from_args(cls, map_path, nav_python, nav_dir, mock: bool, duckd_socket=None) -> "Homebase":
        """啟動參數 → Homebase。實機：兩個都要明確給才開；`--mock` 沒給地圖時用合成地圖的暫存複本。"""
        if mock and not map_path:
            tmp = Path(tempfile.mkdtemp(prefix="duck-homebase-fixture-"))
            copy = tmp / SYNTHETIC_MAP.name
            shutil.copyfile(SYNTHETIC_MAP, copy)
            hb = cls(copy, nav_python or _sys_python(), nav_dir or NAV_DIR_REPO, fixture=True, duckd_socket=duckd_socket)
            hb._tmp = tmp
            return hb
        if not map_path or not nav_python:
            return cls()
        return cls(Path(map_path).expanduser(), os.path.expanduser(str(nav_python)),
                   Path(nav_dir).expanduser() if nav_dir else None, duckd_socket=duckd_socket)

    @property
    def enabled(self) -> bool:
        return self.map_path is not None and self.nav_python is not None

    def view(self) -> dict:
        """給 /api/state：只有開關與是不是 fixture，**沒有**地圖內容或路徑。"""
        return {"enabled": self.enabled, "fixture": self.fixture, "reason": None if self.enabled else OFF}

    def call(self, op: str, at=None) -> dict:
        """op＝show｜check｜set；at＝[x, y] 或 [x, y, yaw]（check、set）。check 走常駐的 serve，壞了改用一次性的 check。"""
        if not self.enabled:
            raise HomebaseError(OFF)
        if op not in OPS:
            raise HomebaseError(f"不認得的操作：{op}（只有 {'、'.join(OPS)}）")
        point = _at(at) if op in ("check", "set") else None
        if not self._busy.acquire(timeout=self.timeout):
            raise HomebaseError("上一個地圖操作還沒做完，等一下再按")
        try:
            if op == "check":
                try:
                    return self._serve_check(point)
                except _ServeFailed:
                    self._close_serve()
            return self._invoke(op, point)
        finally:
            self._busy.release()

    # ------------------------------------------------------------ 子行程
    def _env(self) -> dict:
        env = {k: v for k, v in os.environ.items() if k in ("PATH", "HOME", "LANG", "LC_ALL", "TZ")}
        if self.nav_dir is not None:
            env["PYTHONPATH"] = str(self.nav_dir)
        env["PYTHONIOENCODING"] = "utf-8"
        return env

    def _base(self, op: str) -> list[str]:
        return [self.nav_python, "-m", MODULE, op, "--map", str(self.map_path)]

    def _invoke(self, op: str, point: list[float] | None) -> dict:
        cmd = self._base(op)
        if point is not None:
            cmd.append("--at=" + ",".join(repr(v) for v in point))  # 用 = 接：負數開頭不會被當成選項
        if op == "set" and self.duckd_socket:
            cmd += ["--socket", self.duckd_socket]
        if op == "set" and self.state_dir is not None:
            cmd += ["--state-dir", str(self.state_dir)]  # 點地圖出發的任務拿著鎖就不寫
        try:
            r = self._run(cmd, stdin=subprocess.DEVNULL, capture_output=True, timeout=self.timeout,
                          cwd=str(self.nav_dir) if self.nav_dir else None, env=self._env())
        except subprocess.TimeoutExpired as exc:
            raise HomebaseError(f"duck_nav {op} 超過 {self.timeout:g} 秒沒有回應{UNSURE if op == 'set' else ''}") from exc
        except OSError as exc:
            raise HomebaseError(f"叫不起 nav 的 python（{exc.strerror or exc}）：--nav-python 對嗎？") from exc
        out = r.stdout or b""
        if len(out) > MAX_OUTPUT:
            raise HomebaseError(f"duck_nav {op} 回的資料太大（{len(out)} bytes），不處理")
        data = _json_obj(out)
        if data is None:
            raise HomebaseError(f"duck_nav {op} 沒有回 JSON（exit {r.returncode}）{_tail(r.stderr)}{UNSURE if op == 'set' else ''}")
        _raise_error(op, data)
        if r.returncode not in (0, 1):
            raise HomebaseError(f"duck_nav {op} 結束碼 {r.returncode}{_tail(r.stderr)}{UNSURE if op == 'set' else ''}")
        return data

    def _serve_check(self, point: list[float]) -> dict:
        if self._serve is None or not self._serve.alive() or self._serve.stale(self.map_path):
            self._close_serve()
            try:
                self._serve = _Serve(self._popen, self._base("serve"), self._env(), self.nav_dir, self.map_path)
            except OSError as exc:
                raise _ServeFailed from exc
        self._seq += 1
        data = self._serve.ask({"at": point, "id": self._seq}, self._seq, self.serve_timeout)
        _raise_error("check", data)
        data.pop("id", None)
        return data

    def _close_serve(self) -> None:
        if self._serve is not None:
            self._serve.close()
            self._serve = None

    def close(self) -> None:
        self._close_serve()
        if self._tmp is not None:
            shutil.rmtree(self._tmp, ignore_errors=True)
            self._tmp = None


class _ServeFailed(Exception):
    pass


class _Serve:
    """常駐的 `duck_nav.homebase serve`：一行一筆。逾時、行程死掉、回應對不上就丟 _ServeFailed（呼叫的人改用一次性 check）。
    閒置 SERVE_IDLE_S 自動關掉。stderr 丟掉（duck_nav 不往 stderr 印地圖；也避免管線塞滿卡住）。"""

    def __init__(self, popen, cmd, env, cwd, map_path: Path):
        self.proc = popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          cwd=str(cwd) if cwd else None, env=env)
        self.mtime = _mtime(map_path)
        self.lines: queue.Queue = queue.Queue()
        self.last_used = time.monotonic()
        threading.Thread(target=self._reader, name="homebase-serve", daemon=True).start()
        self._idle = threading.Thread(target=self._idle_watch, name="homebase-serve-idle", daemon=True)
        self._closed = threading.Event()
        self._idle.start()

    def _reader(self) -> None:
        for line in self.proc.stdout:
            self.lines.put(line)
        self.lines.put(None)

    def _idle_watch(self) -> None:
        while not self._closed.wait(5.0):
            if time.monotonic() - self.last_used > SERVE_IDLE_S:
                self.close()

    def alive(self) -> bool:
        return not self._closed.is_set() and self.proc.poll() is None

    def stale(self, map_path: Path) -> bool:
        return _mtime(map_path) != self.mtime  # 地圖換了：serve 只在啟動時載入一次

    def ask(self, req: dict, rid: int, timeout: float) -> dict:
        self.last_used = time.monotonic()
        try:
            self.proc.stdin.write((json.dumps(req) + "\n").encode())
            self.proc.stdin.flush()
        except (OSError, ValueError) as exc:
            raise _ServeFailed from exc
        end = time.monotonic() + timeout
        while True:
            left = end - time.monotonic()
            if left <= 0:
                raise _ServeFailed
            try:
                line = self.lines.get(timeout=left)
            except queue.Empty as exc:
                raise _ServeFailed from exc
            if line is None:
                raise _ServeFailed
            data = _json_obj(line)
            if data is None:
                raise _ServeFailed
            if data.get("id") == rid:
                self.last_used = time.monotonic()
                return data
            # 前一筆逾時後才回來的舊回應：丟掉

    def close(self) -> None:
        self._closed.set()
        try:
            self.proc.stdin.close()
        except (OSError, ValueError):
            pass
        try:
            self.proc.wait(timeout=1.0)
        except subprocess.TimeoutExpired:
            self.proc.kill()


def _raise_error(op: str, data: dict) -> None:
    """duck_nav 的「用法錯或地圖讀不了」（結束碼 2）：`{"ok": false, "error": {"code", "message"}}`。"""
    err = data.get("error")
    if err:
        msg = err.get("message") if isinstance(err, dict) else err
        raise HomebaseError(f"duck_nav {op}：{str(msg)[:500]}")


def _json_obj(raw: bytes) -> dict | None:
    try:
        d = json.loads(raw.decode("utf-8"))
    except ValueError:
        return None
    return d if isinstance(d, dict) else None


def _at(v) -> list[float]:
    if not isinstance(v, (list, tuple)) or len(v) not in (2, 3):
        raise HomebaseError("位置要是 [x, y] 或 [x, y, 朝向]（公尺、公尺、弧度）")
    out = []
    for x in v:
        if isinstance(x, bool) or not isinstance(x, (int, float)) or not math.isfinite(x) or abs(x) > 1000:
            raise HomebaseError("位置要是有限的數字")
        out.append(float(x))
    return out


def _mtime(p: Path) -> float | None:
    try:
        return p.stat().st_mtime
    except OSError:
        return None


def _tail(stderr: bytes | None) -> str:
    """stderr 只取最後一行（通常是例外類型與訊息），不整段轉出。"""
    lines = [ln for ln in (stderr or b"").decode("utf-8", "replace").splitlines() if ln.strip()]
    return f"：{lines[-1].strip()[:200]}" if lines else ""


def _sys_python() -> str:
    import sys  # noqa: PLC0415

    return sys.executable
