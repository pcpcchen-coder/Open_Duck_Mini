"""投影的設定值。鍵名與範圍給設定頁用；預設與範圍是我們自訂的起始值，沒有量過（ADR-0040 §7）。"""
from __future__ import annotations

from dataclasses import dataclass, fields

PREFIX = "projector."
#: 數字項目的範圍（含兩端）。
RANGES = {
    "keystone_v": (-80, 80), "keystone_h": (-80, 80), "aspect": (0.2, 6.0), "scale": (20, 100),
    "shift_x": (-50, 50), "shift_y": (-50, 50), "warmup_s": (0, 120), "hold_s": (0, 3600), "max_on_s": (0, 14400),
    "ir_off_presses": (1, 2), "ir_boot_s": (2, 15),
}
CHOICES = {"rotation": (0, 90, 180, 270), "theme": ("dark", "light"), "power": ("none", "ir"), "ir_code": ("a8", "1d")}
#: 改了要重畫的項目
PICTURE_KEYS = ("rotation", "keystone_v", "keystone_h", "aspect", "scale", "shift_x", "shift_y", "theme")


@dataclass(frozen=True)
class Settings:
    enabled: bool = False
    rotation: int = 0
    keystone_v: float = 0.0  # %：正值縮上緣，負值縮下緣
    keystone_h: float = 0.0  # %：正值縮右緣，負值縮左緣
    aspect: float = 1.0  # 1＝照面板的比例；調到測試圖的圓是圓的
    scale: float = 100.0  # %
    shift_x: float = 0.0  # %，占畫面寬
    shift_y: float = 0.0  # %，占畫面高
    theme: str = "dark"
    warmup_s: float = 10.0
    hold_s: float = 60.0  # 0＝不自動關
    max_on_s: float = 0.0  # 0＝不限。自訂的保護，不是投影機的規格
    power: str = "none"  # 鴨子怎麼開關投影機：none＝不管、ir＝紅外線遙控
    ir_code: str = "a8"  # 哪一組遙控碼（ir.CODES）
    ir_off_presses: int = 1  # 關機要按幾次電源鍵。YG300 有的 1 次，有的 2 次
    ir_hdmi_keys: bool = False  # 開機後再送「訊號源、上、OK」
    ir_boot_s: float = 8.0  # 開或關之後，幾秒內投影機收不到鍵

    def __post_init__(self) -> None:
        for name in ("enabled", "ir_hdmi_keys"):
            if not isinstance(getattr(self, name), bool):
                raise ValueError(f"{name} 要是開或關")
        for name, (lo, hi) in RANGES.items():
            v = getattr(self, name)
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not lo <= v <= hi:
                raise ValueError(f"{name} 超出範圍 {lo}～{hi}")
        for name, allowed in CHOICES.items():
            if getattr(self, name) not in allowed:
                raise ValueError(f"{name} 只能是 {allowed}")

    @classmethod
    def from_values(cls, values: dict) -> "Settings":
        """從設定頁的扁平鍵（`projector.*`）組出來；沒有的用預設，其他鍵忽略。"""
        known = {f.name for f in fields(cls)}
        kw = {k[len(PREFIX):]: v for k, v in values.items() if k.startswith(PREFIX) and k[len(PREFIX):] in known}
        if isinstance(kw.get("rotation"), str):  # 設定頁的選項一律是字串
            kw["rotation"] = int(kw["rotation"])
        return cls(**kw)

    def to_values(self) -> dict:
        """`from_values` 的反向，給 duckd 回報「實際在用的值」。"""
        out = {PREFIX + f.name: getattr(self, f.name) for f in fields(self)}
        return {**out, PREFIX + "rotation": str(self.rotation)}

    def picture(self) -> tuple:
        return tuple(getattr(self, k) for k in PICTURE_KEYS)
