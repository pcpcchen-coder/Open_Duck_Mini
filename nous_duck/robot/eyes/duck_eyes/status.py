"""狀態環：照**實際裝置狀態**決定顏色與閃法（ADR-0006 §4.2.2、§4.2.3）。

狀態環畫在最上層，表情改不到它；輸入只有裝置狀態，沒有任何「表情指令」參數。

外觀可以在設定頁挑（`RingStyle`：粗細、亮度、配色組合、對話時的樣式、待機外環）。**「鏡頭開著」不受這些影響**：
一律青色實心（需要幫忙時青色與黃色交替）、亮度不低於 `CAMERA_MIN_LEVEL`、寬度不小於 `RING_WIDTH_MIN`；
配色組合裡沒有青色系（`RESERVED_HUE_DEG` 加 `PALETTE_HUE_MARGIN_DEG`），測試逐組檢查。
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from .params import RGB

CYAN: RGB = (0.00, 0.90, 1.00)  # 鏡頭開著（保留色）
GREEN: RGB = (0.24, 1.00, 0.43)
WARM_WHITE: RGB = (1.00, 0.86, 0.66)
RED: RGB = (1.00, 0.12, 0.10)
YELLOW: RGB = (1.00, 0.84, 0.00)

NIGHT_SCALE = 0.4  # 夜間亮度倍率
CAMERA_MIN_LEVEL = 0.55  # 「鏡頭開著」的最低亮度：夜間或設定頁調暗都不能低於這個（要看得出來，ADR-0006 §4.2.2）
CAMERA_NIGHT_FLOOR = CAMERA_MIN_LEVEL  # 舊名
PRIVACY_FLASH_S = 0.4

RING_WIDTH_MIN, RING_WIDTH_MAX = 7, 15  # px；外緣固定在半徑 119。寬 7 時內緣 112（和表情層之間留 3 px）；
# 寬 10 以上會蓋到表情層的外緣（表情層到半徑 109），外環在最上層，蓋住的部分看不到（2026-12-02 使用者要求 7～15）
RING_WIDTH_DEFAULT = 7
RING_LEVEL_MIN = 0.3  # 鏡頭沒開時外環亮度倍率的下限
PALETTE_HUE_MARGIN_DEG = 10.0  # 配色組合的顏色離保留的青色色相區間至少這麼遠

#: 配色組合（鏡頭沒開時的四種狀態）。值：(顯示名稱, {conversation, standby, privacy, help})
PALETTES: dict[str, tuple[str, dict[str, RGB]]] = {
    "standard": ("標準（綠／暖白／紅／黃）", {"conversation": GREEN, "standby": WARM_WHITE, "privacy": RED, "help": YELLOW}),
    "soft": ("柔和（同色系、比較淡）", {
        "conversation": (0.45, 0.85, 0.55), "standby": (0.95, 0.88, 0.78), "privacy": (0.90, 0.35, 0.35), "help": (0.95, 0.85, 0.40),
    }),
    "warm": ("暖色（橘／琥珀／紅／黃）", {
        "conversation": (1.00, 0.55, 0.10), "standby": (1.00, 0.70, 0.35), "privacy": RED, "help": YELLOW,
    }),
}
CONVERSATION_STYLES = ("breathe", "solid")
STANDBY_STYLES = ("warm_white", "off")


@dataclass(frozen=True)
class RingStyle:
    """設定頁挑的外環外觀（只影響鏡頭沒開時的樣子，寬度除外）。用 `make` 建立：不合格的值退回預設或夾進範圍。"""

    width_px: int = RING_WIDTH_DEFAULT
    level: float = 1.0
    palette: str = "standard"
    conversation: str = "breathe"
    standby: str = "warm_white"

    @classmethod
    def make(cls, width_px=None, level=None, palette=None, conversation=None, standby=None) -> "RingStyle":
        d = cls()
        num = lambda v: isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)  # noqa: E731
        return cls(
            width_px=int(min(RING_WIDTH_MAX, max(RING_WIDTH_MIN, round(width_px)))) if num(width_px) else d.width_px,
            level=float(min(1.0, max(RING_LEVEL_MIN, level))) if num(level) else d.level,
            palette=palette if palette in PALETTES else d.palette,
            conversation=conversation if conversation in CONVERSATION_STYLES else d.conversation,
            standby=standby if standby in STANDBY_STYLES else d.standby,
        )


DEFAULT_STYLE = RingStyle()


@dataclass(frozen=True)
class DeviceState:
    """全部來自鴨子本機的真實狀態（鏡頭串流事件、實體開關 GPIO、對話工作階段、安全事件）。"""

    camera_streaming: bool
    privacy_switch_off: bool = False
    privacy_switch_changed_at: float | None = None  # 開關被關掉的時間（秒，同一個時鐘）
    conversation_active: bool = False
    needs_help: bool = False  # 跌倒、迷路、卡住
    night: bool = False


@dataclass(frozen=True)
class RingSpec:
    name: str
    color: RGB
    level: float  # 0～1
    width_px: int = RING_WIDTH_DEFAULT

    @property
    def rgb(self) -> RGB:
        return tuple(c * self.level for c in self.color)


def ring_spec(s: DeviceState, t: float, dim: float = 1.0, style: RingStyle = DEFAULT_STYLE) -> RingSpec:
    """`dim`：整體亮度倍率（設定頁的 `eyes.brightness`，0～1）。和夜間一樣，鏡頭開著時不會低於 `CAMERA_MIN_LEVEL`。

    `style`：設定頁挑的外觀。鏡頭開著時只用到它的寬度（而且不小於 `RING_WIDTH_MIN`）。
    """
    width = int(min(RING_WIDTH_MAX, max(RING_WIDTH_MIN, style.width_px)))
    pal = PALETTES.get(style.palette, PALETTES["standard"])[1]
    if s.camera_streaming:
        # 最高優先：只要鏡頭在串流就一定是青色；即使開關狀態讀值矛盾也照樣顯示（寧可多提示）
        if s.needs_help:
            spec = RingSpec("camera_on+help", CYAN if (t % 1.0) < 0.5 else pal["help"], 1.0)
        else:
            spec = RingSpec("camera_on", CYAN, 1.0)
    else:
        if s.privacy_switch_off:
            flashing = s.privacy_switch_changed_at is not None and 0 <= t - s.privacy_switch_changed_at < PRIVACY_FLASH_S
            spec = RingSpec("privacy_off", pal["privacy"], 1.0 if flashing else 0.3)
        elif s.needs_help:
            spec = RingSpec("help", pal["help"], 1.0 if (t % 1.0) < 0.5 else 0.15)
        elif s.conversation_active:
            if style.conversation == "solid":
                spec = RingSpec("conversation", pal["conversation"], 0.8)
            else:
                spec = RingSpec("conversation", pal["conversation"], 0.35 + 0.65 * (0.5 - 0.5 * math.cos(2 * math.pi * t / 3.0)))
        elif style.standby == "off":
            spec = RingSpec("standby_off", pal["standby"], 0.0)
        else:
            spec = RingSpec("standby", pal["standby"], 0.25)
        spec = RingSpec(spec.name, spec.color, spec.level * min(1.0, max(RING_LEVEL_MIN, style.level)))

    scale = (NIGHT_SCALE if s.night else 1.0) * min(1.0, max(0.0, dim))
    level = spec.level * scale
    if spec.color == CYAN:
        level = max(level, CAMERA_MIN_LEVEL)
    return RingSpec(spec.name, spec.color, level, width)
