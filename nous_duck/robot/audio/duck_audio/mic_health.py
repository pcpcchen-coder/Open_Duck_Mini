"""麥克風健康狀態與自動恢復的規則（純邏輯，沒有 I/O；時間由呼叫端給）。

背景（`docs/validation/mic-stuck-2026-11-29.md`）：XVF3800（韌體 2.0.6）開機後偶爾起在異常模式——
USB 描述元的收音端點變成 64 bytes／`bInterval 1`（125 µs），正常是 32 bytes／`bInterval 3`（500 µs）。
這時 ALSA 開得起來、arecord 在跑，但一直沒有資料。送晶片自己的 `REBOOT` 指令（只有麥克風從 USB 掉線約 2 秒，
不影響同一個 hub 上的舵機驅動板與喇叭）就恢復；之前要人拔插。

規則：

1. **開收音之前**看封包間隔：是 125 µs 就先重開晶片（已知的異常模式，不必等卡住）。
2. **收音卡住**（`STALL_S` 秒沒有一整框）：第一次先重開收音；連續第二次就重開晶片。
3. 重開晶片有上限：`MAX_QUICK_REBOOTS` 次都沒救回來，就停在「麥克風沒有聲音」，照實回報，
   之後每 `SLOW_RETRY_S` 秒再試一次（不會一直讓 USB 掉線）。
4. 連續收到 `HEALTHY_AFTER_S` 秒的資料才算恢復，計數歸零。
5. 找不到裝置（沒插上）不重開任何東西，只回報。

狀態（給設定頁與 log）：`off`（設定關掉）、`starting`（剛開收音、確認有資料中）、`ok`、`recovering`、`silent`（麥克風沒有聲音，自動恢復失敗）、`absent`（沒插上）。
"""

from __future__ import annotations

from dataclasses import dataclass, field

#: XVF3800 異常模式的收音封包間隔（µs）。
BAD_INTERVAL_US = 125
MAX_QUICK_REBOOTS = 3
SLOW_RETRY_S = 600.0
HEALTHY_AFTER_S = 5.0

LABELS = {
    "off": "麥克風關著（設定關掉常駐聆聽）",
    "starting": "麥克風剛開，確認有資料中",
    "ok": "麥克風正常",
    "recovering": "麥克風沒有聲音，正在自動恢復",
    "silent": "麥克風沒有聲音：自動恢復失敗，喚醒詞現在聽不到。請把麥克風的 USB 拔插一次",
    "absent": "找不到麥克風（XVF3800 沒有插上）",
}


@dataclass
class MicHealth:
    state: str = "off"
    #: 最近一次的原因（給人看的一句話）。
    detail: str = ""
    reboots: int = 0
    reboots_total: int = 0
    _stalls: int = 0
    _t_first_ok: float | None = None
    _t_last_reboot: float | None = None
    history: list[tuple[float, str]] = field(default_factory=list)

    @property
    def label(self) -> str:
        base = LABELS.get(self.state, self.state)
        return f"{base}（{self.detail}）" if self.detail and self.state != "ok" else base

    @property
    def alert(self) -> str | None:
        """要在設定頁明確顯示的問題；正常或關著時是 None。"""
        return self.label if self.state in ("recovering", "silent", "absent") else None

    def _set(self, t: float, state: str, detail: str = "") -> None:
        if state != self.state or detail != self.detail:
            self.history.append((t, f"{state}: {detail}" if detail else state))
            del self.history[:-20]
        self.state, self.detail = state, detail

    def _may_reboot(self, t: float) -> bool:
        if self.reboots < MAX_QUICK_REBOOTS:
            return True
        return self._t_last_reboot is None or t - self._t_last_reboot >= SLOW_RETRY_S

    def _reboot(self, t: float, why: str) -> str:
        self.reboots += 1
        self.reboots_total += 1
        self._t_last_reboot = t
        self._stalls = 0
        self._set(t, "recovering", why)
        return "reboot"

    def _give_up(self, t: float, why: str) -> str:
        self._set(t, "silent", why)
        return "wait"

    # ---- 事件；回傳要呼叫端做的事：`open`（照常開收音）、`reopen`（關掉重開收音）、`reboot`（重開晶片再開收音）、`wait`（先不開） ----

    def disabled(self, t: float) -> None:
        self._stalls, self._t_first_ok = 0, None
        self._set(t, "off")

    def before_open(self, t: float, device_present: bool | None, interval_us: int | None) -> str:
        """要開收音之前。`device_present`／`interval_us` 是 None＝不是 XVF3800 或查不到（照常開）。"""
        if device_present is False:
            self._stalls, self._t_first_ok = 0, None
            self._set(t, "absent")
            return "wait"
        if interval_us == BAD_INTERVAL_US:
            why = f"麥克風起在異常模式（收音封包間隔 {interval_us} µs，正常 500 µs）"
            return self._reboot(t, why) if self._may_reboot(t) else self._give_up(t, why)
        if self.state in ("off", "absent"):
            self._set(t, "starting")
        return "open"

    def on_stall(self, t: float, detail: str) -> str:
        self._t_first_ok = None
        self._stalls += 1
        if self._stalls == 1 and self.state in ("starting", "ok"):
            self._set(t, "recovering", detail)
            return "reopen"
        return self._reboot(t, detail) if self._may_reboot(t) else self._give_up(t, detail)

    def on_frame(self, t: float) -> bool:
        """收到一框。回傳 True＝狀態剛變成正常（呼叫端要回報）。"""
        if self.state == "ok":
            return False
        if self._t_first_ok is None:
            self._t_first_ok = t
            return False
        if t - self._t_first_ok >= HEALTHY_AFTER_S:
            self.reboots, self._stalls = 0, 0
            self._set(t, "ok")
            return True
        return False

    def on_reboot_failed(self, t: float, why: str) -> None:
        self._set(t, "recovering" if self.reboots < MAX_QUICK_REBOOTS else "silent", f"重開麥克風失敗：{why}")
