"""地圖上的地點 ID 清單（duck-link `places`）。

**只回 ID**：不帶座標、房間叫法、地圖路徑或其他地圖內容。叫法和 ID 的對照只在 Nous 本機（ADR-0011 §7.1）。

來源是導航的 `tapgo places`（子行程，用 nav 的 python）。它要啟動 python、讀整張地圖，可能要一兩秒，所以：
- 背景執行緒跑，控制迴圈不等；結果放快取，用地圖檔的修改時間與大小判斷有沒有變。
- 快取有效就馬上回；沒有就等背景讀完再送 ack（恰好一個）。
- 讀失敗照實拒絕（`cause` 說原因），不快取、下次再試。**不拿空清單代替失敗**；地圖真的沒有地點才回空清單。

驗證層級：單元測試（假的與真的 tapgo 子行程，合成地圖），沒有上 Pi。
"""
from __future__ import annotations

import logging
import os
import queue
import re

from .arbiter import Decision
from .voice_mission import check_code

log = logging.getLogger("duckd.places")

ID_RE = re.compile(r"^[a-z0-9_]{1,48}$")  # duck-link 的 name，和導航的地點 ID 同一條規則


class PlacesError(Exception):
    """讀不到清單；`cause` 是給 Nous 的細原因。訊息不帶地圖路徑。"""

    def __init__(self, cause: str, detail: str):
        super().__init__(detail)
        self.cause, self.detail = cause, detail


def parse(out: dict) -> dict:
    """tapgo places 的輸出 → ack 的 data。格式不對就丟 PlacesError，不挑著用。"""
    code = check_code(out)
    if code == "check_timeout":
        raise PlacesError("places_timeout", "reading the map timed out")
    if code == "usage":
        raise PlacesError("map_unreadable", "the map file is missing or invalid")
    if code is not None:
        raise PlacesError("places_failed", "tapgo places failed")
    ids = out.get("places")
    if not isinstance(ids, list) or not all(isinstance(i, str) and ID_RE.match(i) for i in ids) or len(set(ids)) != len(ids):
        raise PlacesError("places_failed", "tapgo places returned an invalid list")
    return {"places": [{"id": i} for i in ids], **({"mock": True} if out.get("mock") else {})}


class Places:
    """所有方法都在 core.lock 裡呼叫；背景執行緒只把結果放進佇列。"""

    def __init__(self, core):
        self.core = core
        #: 導航的位置（voice_mission.NavConfig）；None＝沒打開。和 missions.cfg（用說的出發）各自決定
        self.cfg = None
        self.cache: tuple[tuple, dict] | None = None  # (地圖檔的識別, data)
        self._loading = False
        self._waiting: list[str] = []
        self._q: queue.Queue = queue.Queue()

    @property
    def enabled(self) -> bool:
        return self.cfg is not None

    def _key(self) -> tuple | None:
        try:
            st = os.stat(self.cfg.map_path)
        except OSError:
            return None
        return str(self.cfg.map_path), st.st_mtime_ns, st.st_size

    def request(self, rid: str) -> tuple[Decision, dict] | Decision | None:
        """None＝ack 之後送。"""
        if rid in self._waiting:
            return None
        if not self.enabled:
            return Decision(False, "unsupported", "duckd started without --nav-places", cause="places_off")
        key = self._key()
        if key is None:
            return Decision(False, "internal", "the map file is missing or invalid", cause="map_unreadable")
        if self.cache is not None and self.cache[0] == key:
            return Decision(True), self.cache[1]
        self._waiting.append(rid)
        self.load(key)
        return None

    def load(self, key: tuple | None = None) -> None:
        """背景讀一次（已經在讀就不重複）。啟動時先呼叫，第一次問就不用等。"""
        ms = self.core.missions  # 借它跑子行程的方法（測試也只換一處）
        if key is None and self.enabled:
            key = self._key()
        if self._loading or key is None:
            return
        self._loading = True
        cmd, env, check, q = self.cfg.base("places"), self.cfg.env(), ms.check, self._q

        def work() -> None:
            try:
                out = check(cmd, env)
            except Exception:  # noqa: BLE001
                log.exception("讀地點清單失敗")
                out = {"ok": False, "code": "places_failed"}
            q.put((key, out))

        ms.starter(work)

    def step(self, now: float) -> None:
        try:
            key, out = self._q.get_nowait()
        except queue.Empty:
            return
        self._loading = False
        waiting, self._waiting = self._waiting, []
        try:
            data = parse(out)
        except PlacesError as exc:
            log.warning("地點清單讀不到：%s（%s）", exc.cause, exc.detail)
            for rid in waiting:
                self.core._ack(rid, Decision(False, "internal", exc.detail, cause=exc.cause))
            return
        self.cache = (key, data)
        log.info("地點清單：%d 個", len(data["places"]))
        for rid in waiting:
            self.core._ack(rid, Decision(True), data)
