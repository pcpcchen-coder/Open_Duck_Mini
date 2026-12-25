"""叫人起床（ADR-0035 §5、§6、§7）：叫人心跳、播本機句、聽回答的規則。

這個模組只有規則（不碰麥克風、喇叭、網路），`voice_service.py` 接到真的收音、播放與 UDP 上。
**預設關**：服務要加 `--call-out`。叫幾次、隔多久、暫停、最後的結果都由 duckd 決定；這裡只管「播一次」和「有沒有在聽、聽到回答」。

介面（A 線 2026-12-25 定稿；`"v":1`，都只走 loopback；`id` 是委託單的代號，**沒有姓名**）：

| duckd → 8794 | duck-voice → 8793 |
|---|---|
| `{"kind":"call","id","active":true,"n":0..3,"where":"inside"或"at_door","ttl_s":1.0}`，每 0.5 s；`active:false` 或過期就不聽、也停掉正在播的 | `{"kind":"call_ack","id","n","listening","reason","answer"}`（`active:false` 不回） |
| `{"kind":"call_say","id","n":1..3,"where"}`：播第 n 次。已經在播或播完的同一次重送，只回目前的狀態、不重播；失敗的可以再試 | `{"kind":"call_say_result","id","n","status":"started"或"done"或"failed","reason"}` |
| `{"kind":"call_ready","req"}` | `{"kind":"call_ready_result","req","ready","reason","clip_mock"}` |

`answer` 是 null 或 `{"keyword_id","n","t_ms"}`（`n`：第幾次叫的時候聽到的）：聽到就馬上多送一則 `call_ack`，之後每一則都帶著，直到這個
`id` 結束，掉一包也不會漏。只有代號和時間，**沒有音訊、沒有辨識文字**。

- `listening` 只在回答引擎最近真的吃到麥克風的聲音時才是 true。**沒在聽的時候不能當成「沒有人回答」**。
- 鴨子自己在出聲（`self_playback`）和對話中（`conversation`）都不聽回答：「起床了」和「起來了」很像。
- `started` 只代表第一段聲音交給了 `aplay`，**喇叭打不開時也會先回 `started`**；要看 `done`。`done` 也不代表有人聽到。
- 播太久（`PLAY_LIMIT_S`）就強制停掉，回 `failed`／`playback_timeout`。

驗證層級：單元測試（假 duckd、假麥克風、假喇叭）＋合成語音。**沒有量過真人的漏聽率、誤認次數、喇叭音量**。
"""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from .stop_phrase import FRESH_AUDIO_S, MAX_ID_LEN, MAX_TTL_S, MIC_BAD_STATES, REASONS, STARTING_GRACE_S
from .wavio import read_wav

WHERE = ("inside", "at_door")
MAX_CALLS = 3
#: 本機句的長度範圍（秒）與最小峰值：太短、太長或沒有聲音的檔案不能用
CLIP_MIN_S, CLIP_MAX_S, CLIP_MIN_PEAK = 0.2, 5.0, 0.05

#: 從開始播到播完最多多久（秒）：最長的音檔再加 3 秒。喇叭或驅動卡住時，不能等到很久以後才突然出聲
PLAY_LIMIT_S = CLIP_MAX_S + 3.0


class ClipError(ValueError):
    """`reason`：`clip_missing`、`clip_bad`，任務短句另有 `clip_mock`。"""

    def __init__(self, reason: str, detail: str) -> None:
        super().__init__(detail)
        self.reason = reason


#: 合成佔位檔的內容雜湊（`fixtures/` 不會部署到 Pi，所以另外放一份）
MOCK_CLIPS = Path(__file__).resolve().parents[1] / "config" / "mock_clips.json"
#: 正式音檔只會放這裡。別的地方不比對內容：整段測試會把佔位檔複製到暫存資料夾，假裝是正式的
SOUNDS_DIR = Path(__file__).resolve().parents[1] / "sounds"


def is_mock_clip(path: Path) -> bool:
    """合成的佔位檔：檔名有 `synthetic` 或 `fixture`，或放在正式的 `sounds/` 裡、內容卻是記錄過的佔位檔（改了檔名）。"""
    if any(w in path.name for w in ("synthetic", "fixture")):
        return True
    if path.resolve().parent != SOUNDS_DIR or not path.is_file():
        return False
    known = json.loads(MOCK_CLIPS.read_text(encoding="utf-8"))["sha256"]
    return hashlib.sha256(path.read_bytes()).hexdigest() in known


def read_local_clip(path: Path) -> tuple[np.ndarray, int]:
    if not path.is_file():
        raise ClipError("clip_missing", f"沒有本機句的音檔：{path.name}")
    try:
        x, rate = read_wav(path)
    except Exception as e:  # noqa: BLE001  壞檔會丟各種例外，一律當成不能用
        raise ClipError("clip_bad", f"本機句的音檔讀不了：{e}") from e
    if rate <= 0 or not CLIP_MIN_S <= len(x) / rate <= CLIP_MAX_S or float(np.max(np.abs(x))) < CLIP_MIN_PEAK:
        raise ClipError("clip_bad", "本機句的音檔長度不對或沒有聲音")
    return x, rate


@dataclass(frozen=True)
class CallConfig:
    clip: Path
    volume_inside: float
    volume_at_door: float

    @classmethod
    def load(cls, path: Path, root: Path, clip: Path | None = None) -> "CallConfig":
        d = json.loads(Path(path).read_text(encoding="utf-8"))
        vols = [d["volume_inside"], d["volume_at_door"]]
        if any(isinstance(v, bool) or not isinstance(v, (int, float)) or not 0 < v <= 1 for v in vols) or vols[0] > vols[1]:
            raise ValueError("叫人的音量要在 0～1，而且門口不能比房間內小聲")
        return cls(Path(clip) if clip is not None else Path(root) / d["clip"], float(vols[0]), float(vols[1]))

    def volume(self, where: str) -> float:
        return self.volume_at_door if where == "at_door" else self.volume_inside

    @property
    def clip_mock(self) -> bool:
        return is_mock_clip(self.clip)

    def read_clip(self) -> tuple[np.ndarray, int]:
        return read_local_clip(self.clip)


@dataclass(frozen=True)
class CallInputs:
    """回覆時要看的現況（由 `voice_service` 收集）。"""

    enabled: bool  # 設定允許開麥克風
    engine_error: str | None
    mic_state: str
    fed_at: float | None  # 回答引擎最後一次吃到聲音的時間
    self_playback: bool
    conversation: bool


def _valid_id(v) -> bool:
    return isinstance(v, str) and 0 < len(v) <= MAX_ID_LEN


def _valid_n(v, low: int) -> bool:
    return isinstance(v, int) and not isinstance(v, bool) and low <= v <= MAX_CALLS


class CallListen:
    """叫人心跳與每一次播放的狀態。"""

    def __init__(self) -> None:
        self.id: str | None = None
        self.n = 0
        self.expires_at = 0.0
        #: 這一段從什麼時候開始可以聽（心跳開始、或自己出聲／對話結束）；更早吃到的聲音不算
        self.since: float | None = None
        #: 聽到的第一個回答，屬於哪一張單
        self._answer: dict | None = None
        self._answer_for: str | None = None
        self._said_for: str | None = None
        self._said: dict[int, tuple[str, str | None]] = {}

    def active(self, now: float) -> bool:
        return self.id is not None and now < self.expires_at

    def end(self) -> None:
        self.id, self.since = None, None

    def on_heartbeat(self, m: dict, now: float) -> bool:
        """格式不對就不理。回傳「要不要回 ack」。"""
        cid, active = m.get("id"), m.get("active")
        if not _valid_id(cid):
            return False
        if active is False:
            if self.id == cid:
                self.end()
            if self._answer_for == cid:
                self._answer = self._answer_for = None
            return False
        ttl = m.get("ttl_s", MAX_TTL_S)
        if (active is not True or not _valid_n(m.get("n"), 0) or m.get("where") not in WHERE
                or isinstance(ttl, bool) or not isinstance(ttl, (int, float)) or not 0 < ttl < math.inf):
            return False
        if not self.active(now) or self.id != cid:
            self.id, self.since = cid, None
        if self._answer_for != cid:
            self._answer = self._answer_for = None
        self.n = m["n"]
        self.expires_at = now + min(ttl, MAX_TTL_S)
        return True

    def gate(self, blocked: bool, now: float) -> bool:
        """現在要不要聽回答。`blocked`：自己在出聲、對話中，或剛結束的餘音。"""
        if blocked or not self.active(now):
            self.since = None
            return False
        if self.since is None:
            self.since = now
        return True

    def ack(self, i: CallInputs, now: float) -> dict:
        reason = None
        if not i.enabled:
            reason = "disabled"
        elif i.engine_error is not None:
            reason = i.engine_error if i.engine_error in REASONS else "error"
        elif i.mic_state in MIC_BAD_STATES:
            reason = "no_mic"
        elif i.conversation:
            reason = "conversation"
        elif i.self_playback:
            reason = "self_playback"
        elif self.since is None or i.fed_at is None or i.fed_at < self.since or now - i.fed_at > FRESH_AUDIO_S:
            reason = "starting" if self.since is None or now - self.since < STARTING_GRACE_S else "no_mic"
        return {"v": 1, "kind": "call_ack", "id": self.id, "n": self.n, "listening": reason is None, "reason": reason,
                "answer": self._answer}

    def heard(self, keyword_id: str, now: float) -> bool:
        """聽到回答。不在聽的時候（過期、自己在出聲、對話中）不算；只記第一個。回傳「這是新的」。"""
        if not self.active(now) or self.since is None or self._answer is not None:
            return False
        self._answer, self._answer_for = {"keyword_id": keyword_id, "n": self.n, "t_ms": int(now * 1000)}, self.id
        return True

    # ---- 播第 n 次

    @staticmethod
    def valid_say(m: dict) -> bool:
        return _valid_id(m.get("id")) and _valid_n(m.get("n"), 1) and m.get("where") in WHERE

    def said(self, cid: str, n: int) -> tuple[str, str | None] | None:
        """這一次已經在播或播完了：回目前的狀態。沒播過或失敗過：None（可以播）。"""
        got = self._said.get(n) if self._said_for == cid else None
        return None if got is None or got[0] == "failed" else got

    def set_said(self, cid: str, n: int, status: str, reason: str | None) -> dict:
        """`pending`＝開始播這一次。其他狀態只更新目前這張單：上一張晚到的結果不能洗掉這一張的紀錄。"""
        if status == "pending" and self._said_for != cid:
            self._said_for, self._said = cid, {}
        if self._said_for == cid:
            self._said[n] = (status, reason)
        return say_result(cid, n, status, reason)


def say_result(cid: str, n: int, status: str, reason: str | None) -> dict:
    return {"v": 1, "kind": "call_say_result", "id": cid, "n": n, "status": status, "reason": reason}
