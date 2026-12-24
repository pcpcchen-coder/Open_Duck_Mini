"""回充確認窗（ADR-0033 §6）：倒退到底、停下之後，用充電座那顆智慧插座的報告確認有沒有接上。

輸入是 duckd 本機 `drive-status.dock_power`（原始報告＋duckd 算好的 `received_age_s`、`oldest_age_s`、`usable`、
`usable_why`；過期規則只寫在 duckd）。這裡只決定三件事：開不開窗、確認了沒、要不要提早結束。

- 插座的讀值慢幾十秒，**不是**即時的充電訊號：不接到 `SensorFrame.charging`，倒退段不看它，也不進任何安全判斷。
- 只認停下之後才讀到的 `drawing`；沒有 `oldest_age_s` 就不確認，不退回去看 `age_s`。

驗證層級：單元測試＋假 duckd（mock）。沒有接過真的插座或 Nous，沒有上 Pi、沒有實機。秒數都是暫定、未量測。
"""
from __future__ import annotations

from dataclasses import dataclass

#: 和 duckd `dock_plug.py` 的 `REPORT_EXPIRE_S`、`EVIDENCE_MARGIN_S` 同一個數字，要改一起改（tests/test_dock_confirm.py 會核對）
REPORT_EXPIRE_S = 30.0
EVIDENCE_MARGIN_S = 5.0
#: 沒設插座或插座沒有功率可讀
NO_PLUG_WHY = ("not_configured", "no_metering")
LAN = "lan"


@dataclass(frozen=True)
class ConfirmConfig:
    margin_s: float = EVIDENCE_MARGIN_S
    #: 送出停止後，這麼久還讀不到「輪子沒在動」就不開窗；停下後又一直在動也用它
    still_timeout_s: float = 5.0
    #: 停下後又讀到在動：停下的時間重新起算。False＝只認第一次停下（實機上輪子讀值會抖時再考慮）
    restart_on_moving: bool = True
    #: 重新起算時窗會往後延，最多延這麼久（從開窗算起），免得讀值一直抖就永遠不結束
    restart_extra_s: float = 30.0


def window_s(origin: str, source: str | None) -> float:
    """窗的長度（ADR-0033 §6.4）。語音任務有 Nous 補讀；控制台開的任務沒有，只靠中控背景輪詢。"""
    if source != LAN:
        return 120.0
    return 60.0 if origin == "voice" else 90.0


def _num(v) -> float | None:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def unavailable(dp: dict | None) -> str | None:
    """等了也不可能確認的原因；可能確認是 None。**不看 `usable` 是不是 false**：讀值過期補讀一次就會恢復。"""
    if not isinstance(dp, dict):
        return "no_report"
    got = _num(dp.get("received_age_s"))
    if got is None or got > REPORT_EXPIRE_S:
        return "report_expired"
    if dp.get("why") in NO_PLUG_WHY:
        return str(dp["why"])
    if dp.get("state") == "plug_off":
        return "plug_off"
    if dp.get("usable_why") == "disconnected":
        return "disconnected"
    return None


def max_wait_s(origin: str = "voice", source: str | None = None, cfg: ConfirmConfig = ConfirmConfig()) -> float:
    """倒退到底一次，最久等多久：等停穩＋窗＋延長＋最後又在動時再等一次停穩。duckd 訂外層時限的總上限時用（一趟最多 `dock_max_attempts` 次）。"""
    return cfg.still_timeout_s + window_s(origin, source) + cfg.restart_extra_s + cfg.still_timeout_s


class DockConfirm:
    """一個任務一個。時間都是導航的 `frame.t`。"""

    def __init__(self, origin: str = "console", cfg: ConfirmConfig | None = None):
        self.origin, self.cfg = origin, cfg or ConfirmConfig()
        self.idle_seen = False
        self._exit_t: float | None = None
        #: 花在確認窗（含等停下）的總秒數：不算進任務時限（§6.5）
        self.spent_s = 0.0
        #: 每次倒退到底的紀錄，進任務結果
        self.log: list[dict] = []
        self._stop_t = self._still_t = self._opened_t = self._moving_t = None
        self._window = 0.0

    # ------------------------------------------------------------ 每拍（不論階段）
    def watch(self, t: float, dp: dict | None) -> None:
        """記住有沒有看過「空的」。雲端讀值要先看過它，之後的 `drawing` 才算新的（§6.3 第 4 條）。"""
        if not isinstance(dp, dict) or dp.get("usable") is not True or dp.get("state") != "idle":
            return
        if self._exit_t is not None:
            oldest = _num(dp.get("oldest_age_s"))
            if oldest is None or oldest > t - self._exit_t:
                return  # 退出充電座之前留下的
        self.idle_seen = True

    def left_dock(self, t: float) -> None:
        """開始往外開。"""
        self.idle_seen, self._exit_t = False, t

    # ------------------------------------------------------------ 一次確認
    def skip_reason(self, dp: dict | None) -> str | None:
        why = unavailable(dp)
        if why is None and dp.get("source") != LAN and not self.idle_seen:
            return "no_idle_seen"
        return why

    @property
    def is_open(self) -> bool:
        """窗開著（已經停穩）。還在等停下、已經結束都不算。"""
        return self._opened_t is not None and self.log[-1]["end"] is None

    def begin(self, t: float, attempt: int) -> None:
        """導航這一拍送出停止。"""
        self._stop_t = self._moving_t = t
        self._still_t = self._opened_t = None
        self.log.append({"attempt": attempt, "opened": False, "end": None, "restarts": 0})

    def skip(self, attempt: int, why: str) -> None:
        self.log.append({"attempt": attempt, "opened": False, "end": why, "restarts": 0})

    def _end(self, t: float, why: str) -> str:
        rec = self.log[-1]
        rec["end"] = why
        rec["waited_s"] = round(t - self._stop_t, 1)
        return "confirmed" if why == "confirmed" else "ended"

    def step(self, t: float, moving: bool | None, dp: dict | None) -> tuple[str, float | None]:
        """窗內每拍一次。回傳 (狀態, 窗長)：`wait`／`opened`（這一拍開窗，只有一次）／`confirmed`／`ended`。"""
        cfg, rec = self.cfg, self.log[-1]
        if moving is True:
            if self._still_t is not None and cfg.restart_on_moving:
                self._still_t, self._moving_t = None, t
                rec["restarts"] += 1
        elif moving is False and self._still_t is None:
            self._still_t = t
        # moving 是 None：不能當成停下；已經停下的不重算（扭力關掉後就不讀輪子了）

        if self._still_t is None:
            if t - self._moving_t > cfg.still_timeout_s:
                return self._end(t, "not_still"), None
            return "wait", None
        if self._opened_t is None:
            why = self.skip_reason(dp)
            if why is not None:
                return self._end(t, why), None
            self._opened_t, self._window = t, window_s(self.origin, dp.get("source"))
            rec.update(opened=True, window_s=self._window)
            return "opened", self._window
        why = unavailable(dp)
        if why is not None:
            return self._end(t, why), None
        if self._confirmed(t, dp):
            rec["confirm_s"] = round(t - self._still_t, 1)
            return self._end(t, "confirmed"), None
        if t - self._still_t >= self._window or t - self._opened_t >= self._window + cfg.restart_extra_s:
            return self._end(t, "expired"), None
        return "wait", None

    def _confirmed(self, t: float, dp: dict) -> bool:
        if dp.get("state") != "drawing" or dp.get("usable") is not True:
            return False
        oldest = _num(dp.get("oldest_age_s"))
        if oldest is None or oldest > t - self._still_t - self.cfg.margin_s:
            return False
        return dp.get("source") == LAN or self.idle_seen
