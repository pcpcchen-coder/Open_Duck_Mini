"""隱私模式（ADR-0006 §2.3）：現在生效的是哪個模式、它要求哪些限制。只用標準函式庫。

各服務（duckd、導航、控制台）都用這兩個函式，不要直接讀 `view["privacy.mode"]`：

    from duck_settings.privacy import effective_mode, restrictions
    mode = effective_mode(view)                # normal | guest | night | full
    if NO_BEDROOM in restrictions(mode): ...

- `reader` 讀到壞掉的檔案時會退回預設值，模式的預設值是最寬的 `normal`。照用就等於檔案一壞就放寬，
  所以讀不到、解析不了、或值不合格時，`effective_mode` 回最嚴的 `full`（ADR-0006 §4、duck-link 協定的 `privacy_mode`）。
- 檔案不存在也回 `full`：讀的時候分不出「從來沒存過」和「在訪客模式時被刪掉」（ADR-0006 §4：從來沒有拿到過就用最嚴的）。
  檔案好的、只是沒有這個 key，才照預設算 `normal`。
- 這裡只定義「要限制什麼」。真的擋下來是各服務的事（ADR-0006 §4：在資料產生處執行）。
"""
from __future__ import annotations

from .reader import View

MODE_KEY = "privacy.mode"
MODES = ("normal", "guest", "night", "full")  # 由寬到嚴；和 schema 的 tighten 一致（測試會核對）
STRICTEST = MODES[-1]

NO_IDENTITY = "no_identity"  # 不做任何身分辨識（臉、聲紋）。只偵測「有沒有臉、在哪個方向」不算辨識身分
NO_SEEK_PEOPLE = "no_seek_people"  # 不主動找人
NO_BEDROOM = "no_bedroom"  # 不進入臥室；分不出哪裡是臥室時要當成是臥室
NO_FAMILY_MEMORY = "no_family_memory"  # 不取用、不寫入家人記憶（Nous 執行，看 duck-link 的 privacy_mode）

GUEST = frozenset({NO_IDENTITY, NO_SEEK_PEOPLE, NO_BEDROOM, NO_FAMILY_MEMORY})


def effective_mode(view: View) -> str:
    """現在生效的模式。不確定使用者設了什麼時回最嚴的 `full`。"""
    mode = view.values.get(MODE_KEY)
    return mode if view.preference_file and view.privacy_known and mode in MODES else STRICTEST


def restrictions(mode: str) -> frozenset[str]:
    """這個模式要求的限制。比訪客嚴的模式至少包含訪客的全部；不認得的值當成最嚴的。

    夜間（不主動走動、不出聲）與完全隱私（鏡頭、麥克風都關）**自己的**限制還沒有程式，所以不列在這裡，
    設定頁也不能選這兩個。"""
    return frozenset() if mode == "normal" else GUEST


__all__ = ["GUEST", "MODES", "MODE_KEY", "NO_BEDROOM", "NO_FAMILY_MEMORY", "NO_IDENTITY", "NO_SEEK_PEOPLE", "STRICTEST",
           "effective_mode", "restrictions"]
