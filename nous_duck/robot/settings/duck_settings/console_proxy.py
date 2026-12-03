"""把舵機控制台（duck-console，本機 127.0.0.1:8080）整合進設定頁（ADR-0019 補充 2026-12-03）。

設定服務**只轉發**，自己碰不到硬體（systemd PrivateDevices=true）、不啟停服務；控制台的安全規則（限速、緊急停止、
溫度電壓、瀏覽器斷線維持出力、token）全部還在控制台伺服器端。匯流排交接也在控制台那邊（它連線前會請 duckd 讓出）。

- GET  /console/                 控制台的頁面
- GET  /console/api/state|history
- POST /console/api/<動作>        轉給控制台；要同源（Origin）、JSON、帶 X-Duck-Token 標頭（控制台頁面本來就會帶）
- POST /api/estop_all            設定頁頂端的「緊急停止」：控制台連著匯流排就叫它停，duckd 一定叫；各自的結果照實回報

只用標準函式庫。
"""
from __future__ import annotations

import http.client
import json
import logging
import urllib.error
import urllib.request

log = logging.getLogger("duck_settings.console")
DEFAULT_URL = "http://127.0.0.1:8080"
#: 會讓舵機出力、放鬆或換主人的動作：記進設定頁的變更紀錄（來源 IP），看得出是誰在什麼時候動了舵機
LOGGED_ACTIONS = {"connect", "release", "estop", "reset_estop", "torque", "targets", "pose_apply", "hold", "offset", "offsets_save"}
DOWN = "舵機控制台服務（duck-console）沒在跑或連不上；在鴨子上 systemctl status duck-console 看看"


class ConsoleProxy:
    def __init__(self, base_url: str | None = DEFAULT_URL, timeout: float = 25.0):
        self.base = (base_url or "").rstrip("/")
        self.timeout = timeout  # 「連線」要等 duckd 把頭放到休息姿勢（最多約 12 秒）

    @property
    def enabled(self) -> bool:
        return bool(self.base)

    def forward(self, method: str, path: str, body: bytes | None, headers: dict) -> tuple[int, bytes, dict]:
        """回傳（狀態碼, 內容, 要帶回去的標頭）。控制台連不上 → 502 與說明。"""
        if not self.enabled:
            return 404, json.dumps({"ok": False, "error": "這個設定頁沒有整合舵機控制台"}, ensure_ascii=False).encode(), {
                "Content-Type": "application/json; charset=utf-8"}
        req = urllib.request.Request(self.base + path, data=body, method=method)
        for k in ("X-Duck-Token", "Content-Type", "Accept-Encoding"):
            if headers.get(k) is not None:
                req.add_header(k, headers[k])
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                return r.status, r.read(), _keep(r.headers)
        except urllib.error.HTTPError as e:
            return e.code, e.read(), _keep(e.headers)
        except (OSError, ValueError, http.client.HTTPException) as exc:
            # HTTPException：控制台在回應途中被停掉（例如 IncompleteRead），不是 OSError；沒接住的話連線會斷成空回應
            return 502, json.dumps({"ok": False, "error": f"{DOWN}（{exc}）"}, ensure_ascii=False).encode(), {
                "Content-Type": "application/json; charset=utf-8"}

    def call(self, action: str, body: dict | None = None) -> dict | None:
        """設定頁自己問控制台（緊急停止用）。連不上回 None。"""
        data = None if body is None else json.dumps(body).encode()
        st, raw, _ = self.forward("POST" if body is not None else "GET", f"/api/{action}", data,
                                  {"Content-Type": "application/json", "X-Duck-Token": ""})
        if st == 502:
            return None
        try:
            return {"_status": st, **json.loads(raw)}
        except ValueError:
            return {"_status": st, "ok": False, "error": "控制台回的不是 JSON"}


def _keep(h) -> dict:
    return {k: h[k] for k in ("Content-Type", "Content-Encoding") if h.get(k)}
