"""任務途中的本機短句（ADR-0032、ADR-0035；使用者 2026-12-25 採用）：走到一半有人講話，等超過 10 秒才接著走時，說一句「我繼續走了」。

這個模組只有規則，`voice_service.py` 接到播放與 UDP 上。**預設關**：服務要加 `--mission-say`。什麼時候說由 duckd 決定。

介面（A 線提案、D 線 2026-12-25 確認；`"v":1`，都只走 loopback）：

- duckd → 8794：`{"kind":"mission_say","id","n":1..99,"say":"resume"}`。`id` 是任務心跳的 id；`n` 是這一趟第幾次。只送一次。
- duck-voice → 8793：`{"kind":"mission_say_result","id","n","status":"done"或"failed","reason"}`，播完或確定沒播成才回一則。
  格式不對、不認得的 `say` 不回。duckd 只拿來記錄，不等它。

規則：

- 只在同一個 `id` 的任務心跳有效時播；同一個 (`id`,`n`) 不重播，再收到只回上一次的結果。
- 不排隊：對話中、鴨子正在出別的聲音，就不說。任務結束、聽到停止句、開始對話，馬上停。
- 最多晚 `SLACK_S`：超過「音檔長度＋`SLACK_S`」就停掉。晚幾秒才冒出來比不說更怪。
- 不聽回答。停止句照聽，`mission_ack` 照回 `listening`（帶 `degraded: self_playback`）。

`done` 只代表聲音交給了播放裝置，不代表有人聽到。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from .stop_phrase import MAX_ID_LEN

SAYS = ("resume",)
MAX_N = 99
#: 比音檔長度最多多花這麼久（秒）；包含讀檔、開喇叭的時間。未實機量測
SLACK_S = 1.0


@dataclass(frozen=True)
class Line:
    clip: Path
    volume: float


def load_lines(path: Path, root: Path) -> dict[str, Line]:
    d = json.loads(Path(path).read_text(encoding="utf-8"))
    out = {}
    for key in SAYS:
        e = d["lines"][key]
        v = e["volume"]
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not 0 < v <= 1:
            raise ValueError("任務短句的音量要在 0～1")
        out[key] = Line(Path(root) / e["clip"], float(v))
    return out


class SaidLog:
    """目前這個任務說過哪幾次。`None`＝還在播。"""

    def __init__(self) -> None:
        self._id: str | None = None
        self._said: dict[int, dict | None] = {}

    @staticmethod
    def valid(m: dict, lines) -> bool:
        i, n, say = m.get("id"), m.get("n"), m.get("say")
        return (isinstance(i, str) and 0 < len(i) <= MAX_ID_LEN and isinstance(n, int) and not isinstance(n, bool) and 1 <= n <= MAX_N
                and isinstance(say, str) and say in lines)

    def seen(self, mid: str, n: int) -> bool:
        return self._id == mid and n in self._said

    def result(self, mid: str, n: int) -> dict | None:
        return self._said.get(n) if self._id == mid else None

    def begin(self, mid: str, n: int) -> None:
        if self._id != mid:
            self._id, self._said = mid, {}
        self._said[n] = None

    def finish(self, mid: str, n: int, reason: str | None) -> dict:
        r = result(mid, n, reason)
        if self.seen(mid, n):  # 上一個任務晚到的結果不記進這一個
            self._said[n] = r
        return r


def result(mid: str, n: int, reason: str | None) -> dict:
    return {"v": 1, "kind": "mission_say_result", "id": mid, "n": n, "status": "done" if reason is None else "failed", "reason": reason}
