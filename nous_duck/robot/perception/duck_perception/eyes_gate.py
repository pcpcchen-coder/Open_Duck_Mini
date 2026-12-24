"""鏡頭的開機條件：眼睛螢幕在顯示（有心跳）才准開，串流中每 0.25 秒再查一次（ADR-0013 §2.3、ADR-0006）。

為什麼：眼睛外環要顯示「鏡頭開著」。畫眼睛的程式當掉時，螢幕會停在最後一幀（可能是「鏡頭關」），
所以鏡頭端要自己確認眼睛還活著，不然就不開、已開就關。這道檢查放在 `uvc.UvcStereoSource` 裡
（資料產生的地方），所有用鏡頭的程式都會經過；**沒有旁路**。

怎麼查：連 duckd 的本機控制介面（UNIX socket `/run/duckd/duckd.sock`，只有 duck 帳號能連），送 `{"cmd":"status"}`，看 `eyes`：

- `panel` 要是 `gc9a01`（實體螢幕；`virtual_png` 只是預覽圖，外環沒人看得到）。
- 沒有 `hardware_error`；眼睛子行程（`process.alive`）要活著。
- **心跳年齡** `last_sent_age_s` 要存在、而且 ≤ `MAX_HEARTBEAT_AGE_S`（1.0 秒，F 線 PR #85 定的；正常時 ≤ 0.8 秒）。
  SPI 卡住時 `panel` 仍是 `gc9a01`，只有年齡看得出來，所以兩個都看。從沒送過幀時沒有這個欄位＝不合格。

兩種 duckd：
- **PR #85 之後**：父行程用「現在」重算 `last_sent_age_s`（回覆裡有 `last_sent_mono`），子行程卡住或死掉年齡照樣變大，直接用它。
- **PR #85 之前**（回覆裡沒有 `last_sent_mono`）：`last_sent_age_s` 是子行程回報那一刻的值，子行程卡住時會停在一個小數字；
  要加上 `process.stats_age_s` 才是真的年齡。2026-11-29 在這種 duckd 上量到正常時相加最大 1.17 秒，所以舊版 duckd 偶爾會被誤關
  （寧可誤關，不會誤開）。

串流中每 0.25 秒查一次，所以眼睛停掉後最慢約 1.25 秒鏡頭會關（計算值，沒在實機上重量）。

**青色環沒在畫就關**（ADR-0036 1b；整合線 2026-12-24 裁定套用到所有開鏡頭的程式，不是使用者的決定）：心跳只代表眼睛
有在畫，不代表畫的是「鏡頭開著」。duckd status 的 `eyes.ring` 是畫眼睛的程式最近一幀畫的環：

- 沒有這個欄位（舊版 duckd）：不准開。
- 開了之後 `RING_GRACE_S` 內要變成 `RING_CYAN` 其中一個，不然就關。環跟著「鏡頭真的開著」走，所以一定是先開、環才變色
  （2026-11-29 實機約 1.6 秒）。
- 之後不是青色超過 `RING_LOST_S` 就關。這兩條在 `uvc.UvcStereoSource` 裡。

3 秒與 1 秒是起點，沒有用新的程式在實機上量過；休息時眼睛的幀率較低，可能更慢。

**測不到的事（已知限制）**：面板沒有回讀。螢幕斷電或排線鬆了、duckd 還在送，心跳與 `eyes.ring` 照樣正常——2026-11-29 下午
兩片螢幕全暗時就是這樣。這時鏡頭開著而**沒有任何看得見的提示**。看臉功能（1b）使用者 2026-12-24 決定不裝硬體指示燈，
所以這個洞沒有別的東西補。
"""

from __future__ import annotations

import json
import socket
from dataclasses import dataclass
from pathlib import Path

DUCKD_SOCKET = Path("/run/duckd/duckd.sock")
#: 心跳年齡上限（秒）。
MAX_HEARTBEAT_AGE_S = 1.0
#: 串流中多久查一次（秒；ADR-0013 §2.3）。2026-12-24 之前是 1.0。
CHECK_EVERY_S = 0.25
#: 「鏡頭開著」的環（`duck_eyes.status.ring_spec` 的名字；需要幫忙時青黃交替）。
RING_CYAN = ("camera_on", "camera_on+help")
#: 開鏡頭後最多等多久環要變青色；變過之後最多多久可以不是青色（秒）。
RING_GRACE_S = 3.0
RING_LOST_S = 1.0
#: 不准開的種類：眼睛沒在顯示（含連不到 duckd）、環沒畫出來。
EYES_DOWN, RING_NOT_SHOWN = "eyes_down", "ring_not_shown"
_TIMEOUT_S = 0.5


@dataclass(frozen=True)
class GateResult:
    ok: bool
    #: 不准開的原因（給人看、也放進送給 duckd 的狀態）；ok 時是空字串。
    reason: str = ""
    heartbeat_age_s: float | None = None
    #: ok 是 False 時的種類
    kind: str = EYES_DOWN
    #: 眼睛最近一幀畫的環
    ring: str | None = None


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
    if "last_sent_mono" not in eyes and isinstance(proc, dict) and isinstance(proc.get("stats_age_s"), (int, float)):
        age += float(proc["stats_age_s"])  # PR #85 之前的 duckd：回報本身的年齡也要算
    if age > max_age_s:
        return GateResult(False, f"eyes heartbeat stale ({age:.1f} s)", round(age, 2))
    ring = eyes.get("ring")
    if not isinstance(ring, str):
        return GateResult(False, "duckd does not report the eye ring", round(age, 2), RING_NOT_SHOWN)
    return GateResult(True, "", round(age, 2), ring=ring)


def query_duckd(path: Path = DUCKD_SOCKET, timeout_s: float = _TIMEOUT_S) -> dict | None:
    """送 `{"cmd":"status"}`，回傳解析後的回覆；連不到、逾時、格式不對都回 None。"""
    return request_duckd({"cmd": "status"}, path, timeout_s)


def request_duckd(payload: dict, path: Path = DUCKD_SOCKET, timeout_s: float = _TIMEOUT_S) -> dict | None:
    """送一個本機控制指令（一行 JSON），回傳解析後的回覆；連不到、逾時、格式不對都回 None。"""
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(timeout_s)
            s.connect(str(path))
            s.sendall(json.dumps(payload).encode("utf-8") + b"\n")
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
