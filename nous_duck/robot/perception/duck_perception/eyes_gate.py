"""鏡頭的開機條件：眼睛螢幕在顯示（有心跳）才准開，串流中每秒再查一次（ADR-0013 §2.3、ADR-0006）。

為什麼：眼睛外環要顯示「鏡頭開著」。畫眼睛的程式當掉時，螢幕會停在最後一幀（可能是「鏡頭關」），
所以鏡頭端要自己確認眼睛還活著，不然就不開、已開就關。這道檢查放在 `uvc.UvcStereoSource` 裡
（資料產生的地方），所有用鏡頭的程式都會經過；**沒有旁路**。

怎麼查：連 duckd 的本機控制介面（UNIX socket `/run/duckd/duckd.sock`，只有 duck 帳號能連），送 `{"cmd":"status"}`，看 `eyes`：

- `panel` 要是 `gc9a01`（實體螢幕；`virtual_png` 只是預覽圖，外環沒人看得到）。
- 沒有 `hardware_error`；眼睛子行程（`process.alive`）要活著。
- **心跳年齡**＝`last_sent_age_s`（子行程回報時，最後一幀送出多久了）＋`process.stats_age_s`（那份回報是多久前的）。
  要 ≤ `MAX_HEARTBEAT_AGE_S`。

門檻 2.0 秒（ADR-0013 寫 1.0 秒當起點）：2026-11-29 在 Pi 上每 0.25 秒查 60 次，眼睛正常時心跳年齡中位數 0.57 秒、
最大 1.17 秒（子行程大約每秒回報一次狀態），1.0 秒會誤關。串流中每秒查一次，所以眼睛停掉後最慢約 3 秒鏡頭會關。

**測不到的事（已知限制）**：面板沒有回讀。螢幕斷電或排線鬆了、duckd 還在送，心跳照樣是新的——2026-11-29 下午
兩片螢幕全暗時就是這樣。硬體直連的鏡頭指示燈也還沒裝。所以在這兩件事解決之前，鏡頭只在使用者知情的測試時開。
"""

from __future__ import annotations

import json
import socket
from dataclasses import dataclass
from pathlib import Path

DUCKD_SOCKET = Path("/run/duckd/duckd.sock")
#: 心跳年齡上限（秒）。
MAX_HEARTBEAT_AGE_S = 2.0
#: 串流中多久查一次（秒）。
CHECK_EVERY_S = 1.0
_TIMEOUT_S = 0.5


@dataclass(frozen=True)
class GateResult:
    ok: bool
    #: 不准開的原因（給人看、也放進送給 duckd 的狀態）；ok 時是空字串。
    reason: str = ""
    heartbeat_age_s: float | None = None


def judge(status: dict | None, max_age_s: float = MAX_HEARTBEAT_AGE_S) -> GateResult:
    """看 duckd `status` 的回覆決定准不准開（純邏輯）。`status` 是 None＝duckd 連不到。"""
    if status is None:
        return GateResult(False, "duckd unreachable")
    if not status.get("ok", False):
        return GateResult(False, "duckd status not ok")
    eyes = status.get("eyes")
    if not isinstance(eyes, dict):
        return GateResult(False, "duckd has no eyes")
    panel = eyes.get("panel")
    if panel != "gc9a01":
        return GateResult(False, f"eyes panel is {panel}, not gc9a01")
    if eyes.get("hardware_error"):
        return GateResult(False, f"eyes hardware error: {eyes['hardware_error']}"[:80])
    proc = eyes.get("process")
    if isinstance(proc, dict) and proc.get("alive") is False:
        return GateResult(False, "eyes renderer process not alive")
    last = eyes.get("last_sent_age_s")
    if not isinstance(last, (int, float)):
        return GateResult(False, "no eyes heartbeat")
    age = float(last)
    if isinstance(proc, dict) and isinstance(proc.get("stats_age_s"), (int, float)):
        age += float(proc["stats_age_s"])
    if age > max_age_s:
        return GateResult(False, f"eyes heartbeat stale ({age:.1f} s)", round(age, 2))
    return GateResult(True, "", round(age, 2))


def query_duckd(path: Path = DUCKD_SOCKET, timeout_s: float = _TIMEOUT_S) -> dict | None:
    """送 `{"cmd":"status"}`，回傳解析後的回覆；連不到、逾時、格式不對都回 None。"""
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(timeout_s)
            s.connect(str(path))
            s.sendall(b'{"cmd": "status"}\n')
            buf = b""
            while not buf.endswith(b"\n") and len(buf) < 1 << 20:
                chunk = s.recv(65536)
                if not chunk:
                    break
                buf += chunk
        reply = json.loads(buf.decode("utf-8"))
        return reply if isinstance(reply, dict) else None
    except (OSError, ValueError, UnicodeDecodeError):
        return None


class DuckdEyesGate:
    """真的檢查：問 duckd。"""

    def __init__(self, path: Path = DUCKD_SOCKET, max_age_s: float = MAX_HEARTBEAT_AGE_S) -> None:
        self.path, self.max_age_s = path, max_age_s

    def check(self) -> GateResult:
        return judge(query_duckd(self.path), self.max_age_s)
