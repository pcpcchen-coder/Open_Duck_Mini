"""電池快放光時讓 Pi 自己關機（使用者 2027-01-02；ADR-0012 補充）。

01-01 晚上鴨子在休息時充電中斷，電池從 7.4 V 一路放到 4.4 V，沒有任何程式出聲或關機。

- **只看頭放鬆時的讀值**（沒有出力、沒有移動），所以不會被動作時的瞬間掉壓觸發。讀值由舵機控制台每 3 分鐘讀一次
  交過來（`rest-voltage`）；緊急停止而匯流排還開著時，duckd 用自己的過濾值。
- 連續 `REST_NEED` 筆低於關機線（`power.auto_off_volt`）→ 先告訴 Nous → `NOTICE_S` 秒後關機。
- 取消：頭又出力、匯流排借出去、插座說正在取電、開關關掉。正在對話就等它結束，最多 `BUSY_MAX_S` 秒。
- **插座的資訊只能讓它「不關」**，而且要確定在取電；不知道、過期、沒連上都只看電壓。這是 ADR-0033 §5 的例外。
- 真的會關機只有一條路：啟動參數 `--auto-off systemctl`。沒給就只有通知（電腦上的模擬不會把電腦關掉）。

驗證層級：單元測試（假的關機指令、假時間）。沒有在 Pi 上關過機。
"""
from __future__ import annotations

import logging
import math
import subprocess
import threading
from typing import Callable

from .battery_watch import REST_NEED, Consecutive

log = logging.getLogger("duckd.auto_off")

ENABLED_KEY = "power.auto_off"
VOLT_KEY = "power.auto_off_volt"
DEFAULT_V = 6.2
#: 上限＝安全門檻可調的最低值：一定是頭先放下，之後才可能關機。下限＝舵機自動關掉出力的電壓。兩端都是自訂
RANGE_V = (6.0, 6.4)
#: 告訴 Nous 之後等多久才關（秒）：讓它來得及說或通知，也留時間取消
NOTICE_S = 60.0
#: 正在對話時最多再等多久（秒）
BUSY_MAX_S = 300.0
#: 關機指令失敗後隔多久再試（秒）
RETRY_S = 600.0

COMMAND = ("sudo", "-n", "/usr/bin/systemctl", "poweroff")
#: 只問「准不准」，不會執行。權限要不要密碼，部署時另外看一次 `sudo -n -l` 的內容（deploy/pi4/README.md）
CHECK = ("sudo", "-n", "-l", "/usr/bin/systemctl", "poweroff")


def _run(cmd: tuple[str, ...]) -> str | None:
    """跑一個指令。成功回 None，失敗回原因。"""
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=20, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError) as exc:
        return f"{type(exc).__name__}: {exc}"[:160]
    return None if r.returncode == 0 else ((r.stderr or r.stdout).strip() or f"結束代碼 {r.returncode}")[:160]


def systemctl_poweroff() -> str | None:
    return _run(COMMAND)


def systemctl_allowed() -> str | None:
    return _run(CHECK)


class AutoOff:
    """除了背景執行的關機指令，所有方法都在 core.lock 裡呼叫。`power_off` 是 None＝這個 duckd 不能關機。"""

    def __init__(self, power_off: Callable[[], str | None] | None = None, why_not: str | None = None) -> None:
        self.enabled, self.off_v = True, DEFAULT_V
        self.power_off = power_off
        self.why_not = why_not  # 有接關機指令，但系統不准（啟動時問過一次）
        self._low = Consecutive()
        self.armed = False  # 連續低成立了
        self.due_at: float | None = None
        self._give_up_waiting_at = 0.0
        self._announced = False  # 這一次放電說過了；恢復或取消才清掉
        self.running = False
        self.issued = 0  # 送出過幾次關機指令
        self.error: str | None = None
        self.last_cancel: str | None = None

    def configure(self, values: dict) -> None:
        v = values.get(ENABLED_KEY)
        self.enabled = v if isinstance(v, bool) else True
        v = values.get(VOLT_KEY)
        ok = isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)
        self.off_v = round(min(max(float(v), RANGE_V[0]), RANGE_V[1]), 2) if ok else DEFAULT_V

    def unavailable(self) -> str | None:
        """現在關不了機的原因；可以是 None。"""
        if self.power_off is None:
            return "duckd 沒有打開自動關機（--auto-off systemctl）：只會通知，不會關機"
        if self.why_not:
            return f"系統沒有准許 duckd 關機：{self.why_not}"
        return f"上次關機沒有成功：{self.error}" if self.error else None

    def reading(self, now: float, v: float) -> None:
        """頭放鬆時的一筆電壓。"""
        if v >= self.off_v:
            self.cancel(f"電壓回到 {v:g} V")
            self.error = None
        elif self._low.add(now, True):
            self.armed = True

    def cancel(self, why: str) -> None:
        if self.due_at is not None:
            log.warning("取消自動關機：%s", why)
            self.last_cancel = why
        self._low.reset()
        self.armed, self.due_at, self._announced = False, None, False

    def step(self, now: float, *, resting: bool, charging: bool | None, talking: bool) -> bool:
        """每圈一次。要告訴 Nous「要關機了」時回傳 True（每次放電只有一次）。"""
        if self.running:
            return False
        if not resting or not self.enabled or charging is True:
            self.cancel("頭又出力或匯流排借出去了" if not resting else "自動關機關掉了" if not self.enabled else "充電座正在供電")
            return False
        if not self.armed or self.power_off is None or self.why_not:
            return False
        if self.due_at is None:
            self.due_at, self._give_up_waiting_at = now + NOTICE_S, now + NOTICE_S + BUSY_MAX_S
            first, self._announced = not self._announced, True
            log.warning("電池低於關機線 %.1f V（連續 %d 筆、沒有在充電）：%d 秒後關機", self.off_v, REST_NEED, NOTICE_S)
            return first
        if now >= self.due_at and (not talking or now >= self._give_up_waiting_at):
            self._fire(now)
        return False

    def _fire(self, now: float) -> None:
        self.running, self.issued = True, self.issued + 1
        self.due_at = now + RETRY_S  # 失敗才用得到；成功的話 duckd 會先被 systemd 停掉
        self._give_up_waiting_at = self.due_at + BUSY_MAX_S
        log.warning("電池電量過低：現在關機")
        threading.Thread(target=self._power_off, name="duckd-auto-off", daemon=True).start()

    def _power_off(self) -> None:
        try:
            self.error = self.power_off()
        except Exception as exc:  # noqa: BLE001
            self.error = f"{type(exc).__name__}: {exc}"[:160]
        if self.error:
            log.error("自動關機失敗，%d 分鐘後再試：%s", RETRY_S / 60, self.error)
        self.running = False

    def view(self, now: float) -> dict:
        return {"enabled": self.enabled, "off_v": self.off_v, "why_not": self.unavailable(), "low_readings": self._low.n,
                "off_in_s": None if self.due_at is None else round(max(0.0, self.due_at - now), 1),
                "issued": self.issued, "error": self.error, "last_cancel": self.last_cancel}


def add_args(p) -> None:
    p.add_argument("--auto-off", choices=("off", "systemctl"), default="off",
                   help="電池低到設定頁的關機線時讓 Pi 關機：systemctl＝sudo systemctl poweroff（要先給權限）；"
                        "預設 off＝只通知、不關機。關機後要人重新上電，鴨子不會自己開機")


def from_args(args) -> AutoOff:
    if getattr(args, "auto_off", "off") != "systemctl":
        return AutoOff()
    why = systemctl_allowed()
    if why:
        log.error("自動關機：系統不准 duckd 關機（%s）", why)
    return AutoOff(systemctl_poweroff, why)
