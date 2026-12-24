"""充電座插座的報告（duck-link `dock_power`）→「有沒有在充電」（ADR-0033 §4.2、§10）。

Nous 讀充電座那顆智慧插座的功率、分類好，約每 10 s 送一次。鴨子只拿它**回報**有沒有在充電：
**任何安全判斷都不讀這裡**（ADR-0033 §5；tests/test_dock_plug.py 有靜態檢查）。

- `charging` 是 true／false／None，None＝不知道，不是沒在充。
- 動過之後，只認停下之後才讀到的 `drawing`：插座的讀值慢幾十秒，剛離座時舊的讀值還在說「有在供電」。
  「動過」看 duckd 最後一次送出的非零履帶速度（`TrackDrive.last_motion_t`），不分是誰在開。
  匯流排借給控制台調校時，duckd 不知道輪子有沒有被轉動，整段都當成在動。
- 人用手把鴨子拿走時履帶沒動，這裡不會知道，要等新的讀值。

驗證層級：單元測試（假的插座報告，mock）。沒有接過真的 Nous 或插座，沒有上 Pi。時間門檻都是暫定、未量測。
"""
from __future__ import annotations

#: 這麼久沒收到報告就當不知道（Nous 每 10 s 送一次，連漏 3 次）
REPORT_EXPIRE_S = 30.0
#: 停下之後再留這麼多餘裕，讀值才算「停下之後的」。導航的確認窗（ADR-0033 §6.3）用同一個數字，要改一起改
EVIDENCE_MARGIN_S = 5.0
#: 定位在離充電座這麼遠以外卻說在供電：矛盾，當不知道
AWAY_FROM_DOCK_M = 1.0


class DockPlug:
    """所有方法都在 core.lock 裡呼叫。`now` 是 duckd 的單調時鐘。"""

    def __init__(self) -> None:
        self.report: dict | None = None
        self._received_at = 0.0
        self._still_since: float | None = None  # 最後一次可能動過的時間；剛啟動時不知道之前動過沒有，用啟動時間
        self.connected = False
        self.charging: bool | None = None
        self.why: str | None = "not_supported"
        #: 上一次產生的充電事件是不是「開始」。中間變成不知道時不清掉；重啟後當成沒送過
        self._started = False

    def receive(self, params: dict, now: float) -> None:
        self.report, self._received_at = dict(params), now

    # ------------------------------------------------------------ 年齡（每次用當下時間重算）
    def _ages(self, now: float) -> dict:
        r = self.report
        got = max(0.0, now - self._received_at)
        reading, evidence = r.get("reading_age_s"), r.get("evidence_age_s")
        if evidence is not None and (reading is None or evidence < reading):
            evidence = None  # 最舊的一筆不可能比最新的還新：送錯了，不能當成證據
        return {"received_age_s": got, "age_s": None if reading is None else reading + got,
                "oldest_age_s": None if evidence is None else evidence + got}

    def _unusable(self, ages: dict) -> str | None:
        r = self.report
        if not self.connected:
            return "disconnected"
        if ages["received_age_s"] > REPORT_EXPIRE_S:
            return "report_expired"
        if r["state"] == "unknown":
            return "plug_unknown"
        if ages["age_s"] is None or ages["age_s"] > r["valid_s"]:
            return "reading_expired"
        return None

    # ------------------------------------------------------------ 判斷
    def step(self, now: float, *, connected: bool, last_motion_t: float | None, bus_lent: bool, in_mission: bool,
             dock_distance_m: float | None = None) -> str | None:
        """每圈一次。回傳要送的事件名稱（`charging_started`／`charging_stopped`）或 None。

        `dock_distance_m` 是導航定位的離座距離；duckd 目前沒有這個來源，一律 None（不套用這條規則）。"""
        self.connected = connected
        if self._still_since is None or bus_lent:
            self._still_since = now
        if last_motion_t is not None:
            self._still_since = max(self._still_since, last_motion_t)
        self.charging, self.why = self._judge(now, in_mission, dock_distance_m)
        if self.charging is None or self.charging is self._started:
            return None  # 不知道不等於停了；同一種事件不重送
        self._started = self.charging
        return "charging_started" if self.charging else "charging_stopped"

    def _judge(self, now: float, in_mission: bool, dock_distance_m: float | None) -> tuple[bool | None, str | None]:
        if self.report is None:
            return None, "not_supported"
        ages = self._ages(now)
        bad = self._unusable(ages)
        if bad is not None:
            return None, "expired" if bad in ("disconnected", "report_expired") else "plug_unknown"
        state = self.report["state"]
        if state in ("idle", "plug_off"):
            return False, None
        if state != "drawing":
            return None, "foreign_load"
        if in_mission:
            return None, "in_mission"
        if dock_distance_m is not None and dock_distance_m > AWAY_FROM_DOCK_M:
            return None, "away_from_dock"
        oldest = ages["oldest_age_s"]
        if oldest is None or oldest > now - self._still_since - EVIDENCE_MARGIN_S:
            return None, "await_reading"
        return True, None

    # ------------------------------------------------------------ 回報
    def battery_fields(self, now: float) -> dict:
        """duck-link `state.battery` 的充電欄位。`charging` 是最近一圈判斷的結果，和事件一致。"""
        out = {"charging": self.charging, "charging_why": self.why, "charging_source": None, "charging_age_s": None,
               "dock_power": None}
        if self.report is not None:
            ages = self._ages(now)
            echo = {k: v for k, v in self.report.items() if k != "reading_age_s"}
            out.update(charging_source="dock_plug", dock_power={**echo, "received_age_s": round(ages["received_age_s"], 1)},
                       charging_age_s=None if ages["age_s"] is None else round(ages["age_s"], 1))
        return out

    def report_view(self, now: float) -> dict | None:
        """本機 `drive-status.dock_power`，給導航的回充確認窗：原始報告加上算好的年齡與能不能用。任務中也照實放。"""
        if self.report is None:
            return None
        ages = self._ages(now)
        bad = self._unusable(ages)
        return {**self.report, **{k: None if v is None else round(v, 2) for k, v in ages.items()},
                "usable": bad is None, "usable_why": bad}
