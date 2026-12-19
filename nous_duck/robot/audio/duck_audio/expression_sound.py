"""表情音效的本機規則（ADR-0024 §2.4）：換到有音效的表情時，`duck-voice` 播不播。

純邏輯，不碰喇叭、不讀設定檔；時間由呼叫端傳入，所以每條規則都能單元測試。
`duck-voice` 收到 duckd 的提示（`kind: "expression_sound"`）或設定頁的試聽（`kind: "sound_preview"`）時呼叫 `decide`，
通過了才真的播，播出去之後呼叫 `played`。

檢查順序（第一個不過就不播，回傳原因代碼）：

| # | 檢查 | 原因 | 試聽也檢查 |
|---|---|---|---|
| 1 | 不認得的音效 | `unknown_sound` | 是 |
| 2 | 設定「表情音效」關著 | `disabled` | 否 |
| 3 | 本機靜音 | `hard_mute` | 是 |
| 4 | 對話中 | `conversation` | 是 |
| 5 | 夜間時段而且「夜間不播」開著 | `night_quiet` | 否 |
| 6 | 節流（只算社交音效） | `throttled` | 否 |
| 7 | 同一音效的冷卻時間 | `cooldown` | 否 |
| 8 | 試聽連按（距上一次試聽不到 1 秒） | `preview_gap` | 只有試聽 |
| 9 | 喇叭正在播別的本機聲音 | `busy` | 是 |
| 10 | 音量 0 | `volume_zero` | 是 |

**試聽不看總開關、也不看夜間時段**（總開關預設關，要先聽過才決定開）：設定頁對區網開放、不用密碼，
所以區網裡的裝置半夜也能讓鴨子喇叭出聲；擋得住的是本機靜音（`audio.mute`）、對話中、連按間隔，音量一樣夾到提示音上限。

數字（間隔 4 秒、60 秒內 6 個、試聽間隔 1 秒、喚醒詞尾端 0.5 秒）是初值，**沒有在實機上試過**。
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field

#: 距離上一個社交表情音效至少這麼久（秒）
MIN_GAP_S = 4.0
#: 這段時間內（秒）最多播幾個社交表情音效
WINDOW_S = 60.0
MAX_PER_WINDOW = 6
#: 鴨子自己出聲後，這麼久內（秒）還不偵測喚醒詞：麥克風的緩衝與房間的殘響
KWS_TAIL_S = 0.5
#: 兩次試聽至少間隔這麼久（秒）：設定頁對區網開放，連按不能讓鴨子一直叫
PREVIEW_GAP_S = 1.0
#: 代表真實狀態的音效（求救、低電量、充電）：不受社交節流限制，但有自己的冷卻時間（manifest 的 cooldown_s）。
#: duckd 的快沒電預警（2026-12-05，cause `low_battery`）會提示 battery_low；help_call、charge_start 還沒有程式觸發，只有試聽。
STATE_SOUNDS = frozenset({"help_call", "battery_low", "charge_start"})
#: duckd 送來的原因
#: local_express：本機操控頁的手動表情（2026-12-19 使用者決定要有音效；ADR-0024）
CAUSES = ("nous_express", "low_battery", "local_express")

REASON_ZH = {
    "unknown_sound": "不認得這個音效",
    "disabled": "設定頁的「表情音效」關著",
    "hard_mute": "本機靜音開著",
    "conversation": "對話中不播（不蓋住說話、不被當成你在說話）",
    "night_quiet": "夜間時段不播",
    "throttled": "太密了（節流）",
    "cooldown": "同一個音效剛播過（冷卻時間）",
    "preview_gap": "試聽按太快了（間隔 1 秒）",
    "busy": "喇叭正在播別的聲音",
    "volume_zero": "表情音效音量是 0",
}


def parse_hhmm(text: str) -> int:
    """"22:00" → 一天中的第幾分鐘。格式不對丟 ValueError。"""
    h, m = str(text).split(":")
    h, m = int(h), int(m)
    if not (0 <= h <= 23 and 0 <= m <= 59):
        raise ValueError(f"時間不對：{text}")
    return h * 60 + m


def in_window(start: str, end: str, minute_of_day: int) -> bool:
    """`minute_of_day` 是否在 [start, end) 之內；可以跨午夜（22:00～07:00）。start＝end 表示沒有時段。"""
    s, e = parse_hhmm(start), parse_hhmm(end)
    if s == e:
        return False
    if s < e:
        return s <= minute_of_day < e
    return minute_of_day >= s or minute_of_day < e


@dataclass
class SoundSettings:
    """`duck-voice` 從鴨子設定讀到的值（ADR-0024 §2.5）。"""

    enabled: bool = False  # features.expression_sounds
    volume: float = 0.3  # audio.expression_volume
    night_quiet: bool = True  # audio.expression_night_quiet
    night_start: str = "22:00"
    night_end: str = "07:00"
    mute: bool = False  # audio.mute


@dataclass(frozen=True)
class Decision:
    allowed: bool
    reason: str | None = None

    @property
    def reason_zh(self) -> str:
        return REASON_ZH.get(self.reason or "", self.reason or "")


@dataclass
class ExpressionSoundGate:
    known: frozenset[str]
    #: 每個音效的冷卻時間（秒），來自 manifest；沒列的用 3 秒
    cooldown_s: dict[str, float] = field(default_factory=dict)
    settings: SoundSettings = field(default_factory=SoundSettings)
    _last: dict[str, float] = field(default_factory=dict)
    _social: deque = field(default_factory=deque)
    _last_preview: float | None = None
    counts: dict[str, int] = field(default_factory=dict)

    def decide(self, sound: str, now: float, minute_of_day: int, *, preview: bool, conversation: bool, playing: bool) -> Decision:
        """`now`：單調時鐘（秒）；`minute_of_day`：Pi 的本地時間；`conversation`：對話中；`playing`：喇叭正在播本機聲音。"""
        s = self.settings
        if sound not in self.known:
            return self.refuse("unknown_sound")
        if not preview and not s.enabled:
            return self.refuse("disabled")
        if s.mute:
            return self.refuse("hard_mute")
        if conversation:
            return self.refuse("conversation")
        if not preview and s.night_quiet:
            try:
                night = in_window(s.night_start, s.night_end, minute_of_day)
            except ValueError:
                night = True  # 時段讀不懂就當作夜間（往安靜的方向錯）
            if night:
                return self.refuse("night_quiet")
        if not preview and sound not in STATE_SOUNDS:
            while self._social and now - self._social[0] >= WINDOW_S:
                self._social.popleft()
            if self._social and (now - self._social[-1] < MIN_GAP_S or len(self._social) >= MAX_PER_WINDOW):
                return self.refuse("throttled")
        if not preview:
            last = self._last.get(sound)
            if last is not None and now - last < self.cooldown_s.get(sound, 3.0):
                return self.refuse("cooldown")
        if preview and self._last_preview is not None and now - self._last_preview < PREVIEW_GAP_S:
            return self.refuse("preview_gap")
        if playing:
            return self.refuse("busy")
        if s.volume <= 0.0:
            return self.refuse("volume_zero")
        if preview:
            self._last_preview = now  # 從「准了」算起：就算之後播放失敗，連按也一樣被擋
        return Decision(True)

    def played(self, sound: str, now: float, *, preview: bool) -> None:
        """真的送到喇叭之後呼叫（被擋下或播放失敗不算）。試聽不算進節流與冷卻。"""
        self.counts["played"] = self.counts.get("played", 0) + 1
        if preview:
            return
        self._last[sound] = now
        if sound not in STATE_SOUNDS:
            self._social.append(now)

    def refuse(self, reason: str) -> Decision:
        self.counts[reason] = self.counts.get(reason, 0) + 1
        return Decision(False, reason)
