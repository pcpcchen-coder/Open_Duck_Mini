"""表情的使用規則（誠實規則寫成程式，見 `docs/eye_expressions.md` §6）。"""

from __future__ import annotations

from .expressions import EXPRESSIONS
from .status import DeviceState

# Nous（透過之後的 app.duck.express）可以叫的表情：社交回應，不代表鴨子的實際狀態
NOUS_ALLOWED: frozenset[str] = frozenset(
    {
        "neutral",
        "happy",
        "joy",
        "love",
        "sad",
        "sorry",
        "grumpy",
        "surprised",
        "curious",
        "confused",
        "thinking",
        "proud",
        "greeting",
        "wink",
        "sleepy",
    }
)

# Nous 說話時，依「正在說的那句話」的情緒換的表情（ADR-0023；duck-link `express` 加 `until: speech_end`）。
# 是 NOUS_ALLOWED 的子集合：不含 neutral（沒有情緒就留在「說話」表情，虹膜跟著音量亮）、thinking（那是對話狀態）、
# sleepy（說話時半閉眼不對）、wink（動作型，0.7 秒就結束）。順序就是 hello 的 speech_emotions。
SPEECH_EMOTIONS: tuple[str, ...] = (
    "happy",
    "joy",
    "love",
    "sad",
    "sorry",
    "surprised",
    "curious",
    "confused",
    "proud",
    "greeting",
    "grumpy",
)

# 只能由鴨子本機依真實狀態觸發：代表電量、安全、收音、播音、導航、鏡頭等實際狀態，Nous 叫不出來
LOCAL_ONLY: frozenset[str] = frozenset(EXPRESSIONS) - NOUS_ALLOWED


def nous_can_request(expression: str) -> bool:
    return expression in NOUS_ALLOWED


def speech_emotion_ok(expression: str) -> bool:
    return expression in SPEECH_EMOTIONS


def resting_expression(device: DeviceState, charging: bool) -> str:
    """休息時（待在充電座、夜間）的表情。

    鏡頭在串流時**不顯示閉眼睡著**：閉眼會讓人以為鴨子沒在看，但鏡頭其實開著（ADR-0013 §2.2）。
    """
    if device.camera_streaming:
        return "sleepy" if device.night else ("charging" if charging else "neutral")
    return "sleeping" if device.night else ("charging" if charging else "sleepy")
