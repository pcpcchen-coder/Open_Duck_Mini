"""導航任務中的本機停止句（ADR-0032 §4.1、§4.1.2；ADR-0007 §6.2）：任務心跳、回覆、停止句事件的規則。

這個模組只有規則（純邏輯，不碰麥克風、不碰網路），`voice_service.py` 接到真的收音與 UDP 上。

介面（ADR-0032 §4.1.2，A 線提案、D 線補 `degraded`、C 線決定；數值暫定）：

- duckd → duck-voice（UDP `127.0.0.1:8794`，和 presence 同一個埠）：
  `{"v":1,"kind":"mission","id":"…","active":true,"origin":"voice"|"console","ttl_s":1.0}`，每 0.5 s 一次；
  結束送 `active:false`；超過 ttl 沒收到也當結束。`ttl_s` 上限 1 s。
- duck-voice → duckd（UDP `127.0.0.1:8793`，`wake_word` 走的那個埠）：
  - 每收到一次 `active:true` 的心跳回一次
    `{"v":1,"kind":"mission_ack","id":"…","listening":true|false,"reason":"…"|null,"degraded":null|"self_playback"}`。
    沒有任務時不聽停止句、也不回。
  - 聽到停止句：`{"v":1,"kind":"stop_phrase","keyword_id":"…","t_ms":…,"mission_id":"…"}`，帶最後一次心跳的 `id`。
    只有代號和時間，**沒有音訊、沒有辨識文字**。duckd 用 (`mission_id`, `t_ms`) 去重複。

`listening` 只表示「停止句偵測有沒有真的在跑」：任務開始後，停止句引擎最近 `FRESH_AUDIO_S` 秒內有吃到麥克風的聲音才算。
duckd 停車與導航的出發前檢查都只看這個欄位。`reason`（`listening:false` 時才帶）：

| 代碼 | 什麼時候 |
|---|---|
| `disabled` | 設定關掉收音（`features.wake_word` 或 `privacy.wake_listening`）；麥克風不開 |
| `model_not_loaded` | KWS 模型或停止句清單載入失敗 |
| `no_mic` | 麥克風沒有聲音、掉線或正在重開（`mic_health`），或聲音斷了超過 `FRESH_AUDIO_S` |
| `starting` | 任務剛開始（`STARTING_GRACE_S` 內），停止句引擎還沒吃到聲音 |
| `error` | 其他錯誤（細節只寫 log） |

`degraded: "self_playback"`：偵測在跑，但鴨子正在出聲（Nous 說話中、播音效或表情音效），**可能聽不清楚**——
複誦句經 Chromium 直接播到 USB 喇叭，XVF3800 拿不到回音消除的參考（ADR-0032 §4.1.1 的硬卡點）。只記錄、顯示，
不觸發停車；這個模組**沒有解決**那個卡點，只是照實標出來。

驗證層級：單元測試（假 duckd、假麥克風、合成語音 fixture）。**沒有量過漏聽率、誤觸次數、反應時間**。
"""

from __future__ import annotations

import math
from dataclasses import dataclass

#: 心跳的 ttl 上限（秒），和 duckd 的 `head-look` 同一個樣子。
MAX_TTL_S = 1.0
#: 停止句引擎最近這麼久內有吃到聲音才算在聽（秒）。麥克風一框 20 ms、引擎每 100 ms 吃一塊。未校準。
FRESH_AUDIO_S = 0.5
#: 任務開始後這麼久內還沒吃到聲音，報 `starting`；超過就是 `no_mic`（秒）。未校準。
STARTING_GRACE_S = 2.0
#: 同一個停止句在這麼短時間內再被偵測到，不重送（秒）。duckd 另外用 (mission_id, t_ms) 去重複。
REPEAT_S = 1.0
MAX_ID_LEN = 64
#: 這幾種麥克風狀態下一定是 `no_mic`（`mic_health.MicHealth.state`）。
MIC_BAD_STATES = ("silent", "absent", "recovering")
REASONS = ("disabled", "model_not_loaded", "no_mic", "starting", "error")


@dataclass(frozen=True)
class ListenInputs:
    """回覆時要看的現況（由 `voice_service` 收集）。"""

    enabled: bool  # 設定允許開麥克風
    engine_error: str | None  # None、"model_not_loaded" 或 "error"
    mic_state: str  # mic_health 的狀態
    fed_at: float | None  # 停止句引擎最後一次吃到聲音的時間（monotonic）
    self_playback: bool  # 鴨子正在出聲


class MissionListen:
    """任務心跳的狀態：現在有沒有任務、哪一筆、什麼時候過期。"""

    def __init__(self) -> None:
        self.id: str | None = None
        self.origin: str | None = None
        self.started_at = 0.0
        self.expires_at = 0.0
        self._last_stop: tuple[str, float] | None = None
        self.acks = 0
        self.stops_sent = 0

    def active(self, now: float) -> bool:
        return self.id is not None and now < self.expires_at

    def tick(self, now: float) -> bool:
        """過期就結束；回傳「剛剛結束」。"""
        if self.id is not None and now >= self.expires_at:
            self.id = None
            return True
        return False

    def on_heartbeat(self, msg: dict, now: float) -> bool:
        """收到 `kind: mission`。格式不對就不理（不回 ack，duckd 會因為沒有 ack 而停車）。
        回傳「要不要回 ack」（只有 `active:true` 且格式對才回）。"""
        mid = msg.get("id")
        if not isinstance(mid, str) or not 0 < len(mid) <= MAX_ID_LEN:
            return False
        active = msg.get("active")
        if active is False:
            if self.id == mid:
                self.id = None
            return False
        if active is not True:
            return False
        ttl = msg.get("ttl_s", MAX_TTL_S)
        if isinstance(ttl, bool) or not isinstance(ttl, (int, float)) or not math.isfinite(ttl) or ttl <= 0:
            return False
        if not self.active(now) or self.id != mid:  # 新任務（或舊的已過期）：重新計 starting
            self.id, self.started_at, self._last_stop = mid, now, None
        origin = msg.get("origin")
        self.origin = origin if origin in ("voice", "console") else None
        self.expires_at = now + min(float(ttl), MAX_TTL_S)
        return True

    def ack(self, inp: ListenInputs, now: float) -> dict:
        listening, reason = False, None
        if not inp.enabled:
            reason = "disabled"
        elif inp.engine_error is not None:
            reason = inp.engine_error if inp.engine_error in REASONS else "error"
        elif inp.fed_at is not None and inp.fed_at >= self.started_at and now - inp.fed_at <= FRESH_AUDIO_S:
            listening = True
        elif inp.mic_state in MIC_BAD_STATES:
            reason = "no_mic"
        elif now - self.started_at < STARTING_GRACE_S:
            reason = "starting"
        else:
            reason = "no_mic"
        self.acks += 1
        return {"v": 1, "kind": "mission_ack", "id": self.id, "listening": listening, "reason": reason,
                "degraded": "self_playback" if listening and inp.self_playback else None}

    def stop_event(self, keyword_id: str, now: float) -> dict | None:
        """偵測到停止句。沒有任務（或已過期）就不送；同一句 `REPEAT_S` 內不重送。"""
        if not self.active(now):
            return None
        if self._last_stop is not None and self._last_stop[0] == keyword_id and now - self._last_stop[1] < REPEAT_S:
            return None
        self._last_stop = (keyword_id, now)
        self.stops_sent += 1
        return {"v": 1, "kind": "stop_phrase", "keyword_id": keyword_id, "t_ms": int(now * 1000), "mission_id": self.id}
