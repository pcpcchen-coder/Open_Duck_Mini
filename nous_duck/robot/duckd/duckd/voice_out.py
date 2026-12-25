"""把目前的 presence 告訴喚醒服務（`duck-voice`，`robot/audio`）：UDP `127.0.0.1:8794`。

    {"v":1,"kind":"presence","state":"listening"}
    {"v":1,"kind":"expression_sound","sound":"quack_happy","expression":"happy","cause":"nous_express"}   # ADR-0024

第二種是表情音效的提示：duckd 只說「這次換表情該有聲音」，播不播（總開關、靜音、對話中、夜間、節流）由 `duck-voice` 決定。

本機操控頁的手動表情（cause `local_express`，A2，2026-12-19 使用者決定要有音效）要知道「這次有沒有出聲」：
`expression_sound_wait` 另開一個暫時的 socket，提示多帶 `id`，最多等 `RESULT_WAIT_S` 收 duck-voice 的回覆

    {"v":1,"kind":"expression_sound_result","id":"…","played":true|false,"reason":"…"}

- `played: true`：duck-voice 已經把音檔交給播放裝置、開始寫進去了。**不代表喇叭真的有聲音**（沒有麥克風回讀）。
- `played: false`：沒播，`reason` 是 duck-voice 的原因代碼（disabled、hard_mute、conversation、night_quiet、throttled、
  cooldown、busy、volume_zero、speaker_not_found、playback_error…）。
- 等不到回覆：`played: null`、`reason: no_reply`（duck-voice 沒在跑、舊版不回、或太慢）。不推定有播，也不推定沒播。
只在本機控制介面的執行緒裡等（不拿 core.lock、不卡控制迴圈）；Nous 的 express 照舊只送不等。

喚醒服務在 presence 不是 `idle` 時不偵測喚醒詞（對話中不重複喚醒）；它 30 秒沒收到更新就當作對話結束，
所以這裡除了狀態改變時送，也固定每幾秒重送一次。只送狀態名稱，沒有音訊、沒有對話內容。

UDP 送到沒有人在聽的 loopback 埠不會出錯：喚醒服務沒在跑時這裡等於沒做事，不影響 duckd。
"""
from __future__ import annotations

import json
import socket
import uuid

DEFAULT_ADDR = ("127.0.0.1", 8794)
RESEND_S = 5.0  # 喚醒服務的逾時是 30 秒；掉幾個封包也還在範圍內
MISSION_RESEND_S = 0.5  # 任務心跳（ADR-0032 §4.1.2）：duck-voice 1 s 沒收到就停止聽停止句
MISSION_TTL_S = 1.0
#: 本機手動表情等 duck-voice 回覆「有沒有開始播」的上限（秒）
RESULT_WAIT_S = 0.3


class PresenceRelay:
    def __init__(self, addr: tuple[str, int] = DEFAULT_ADDR, resend_s: float = RESEND_S, sock=None):
        if addr[0] not in ("127.0.0.1", "::1", "localhost"):
            raise ValueError("presence 只送本機 loopback")
        self.addr = addr
        self.resend_s = resend_s
        self._sock = sock or socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self._sock.setblocking(False)
        self._state: str | None = None
        self._sent_at = float("-inf")
        self.sent = 0
        self.errors = 0
        self.sound_cues = 0
        self._mission_id: str | None = None
        self._mission_at = float("-inf")
        self.mission_sent = 0

    def presence(self, state: str, now: float) -> bool:
        """每圈呼叫；只有狀態改變或該重送時才真的送。回傳這次有沒有送。"""
        if state == self._state and now - self._sent_at < self.resend_s:
            return False
        self._state, self._sent_at = state, now
        try:
            self._sock.sendto(json.dumps({"v": 1, "kind": "presence", "state": state}, separators=(",", ":")).encode(), self.addr)
        except OSError:
            self.errors += 1
            return False
        self.sent += 1
        return True

    def mission(self, mid: str, active: bool, origin: str, now: float, force: bool = False) -> bool:
        """任務心跳給 duck-voice（ADR-0032 §4.1.2）：`active:true` 每 MISSION_RESEND_S 送一次；結束送一次 `active:false`。"""
        if active and not force and mid == getattr(self, "_mission_id", None) and now - self._mission_at < MISSION_RESEND_S:
            return False
        self._mission_id, self._mission_at = (mid if active else None), now
        msg = {"v": 1, "kind": "mission", "id": mid, "active": active, "origin": origin, "ttl_s": MISSION_TTL_S}
        try:
            self._sock.sendto(json.dumps(msg, separators=(",", ":")).encode(), self.addr)
        except OSError:
            self.errors += 1
            return False
        self.mission_sent = getattr(self, "mission_sent", 0) + 1
        return True

    def call(self, msg: dict) -> bool:
        """叫人起床（`errand_call.py`）：`call`、`call_say`、`call_ready`。回覆走 8793。"""
        try:
            self._sock.sendto(json.dumps({"v": 1, **msg}, separators=(",", ":")).encode(), self.addr)
        except OSError:
            self.errors += 1
            return False
        return True

    def mission_say(self, mid: str, n: int, say: str) -> bool:
        """任務途中請 duck-voice 播一句本機音檔（`say` 目前只有 `resume`＝「我繼續走了」）。只送一次，不等結果。"""
        return self.call({"kind": "mission_say", "id": mid, "n": n, "say": say})

    def expression_sound(self, sound: str, expression: str, cause: str) -> bool:
        """表情音效的提示（ADR-0024 §2.2）。只有代號與原因，沒有音訊。回傳有沒有送出去（不代表有播）。"""
        msg = {"v": 1, "kind": "expression_sound", "sound": sound, "expression": expression, "cause": cause}
        try:
            self._sock.sendto(json.dumps(msg, separators=(",", ":")).encode(), self.addr)
        except OSError:
            self.errors += 1
            return False
        self.sound_cues += 1
        return True

    def expression_sound_wait(self, sound: str, expression: str, cause: str, timeout: float = RESULT_WAIT_S,
                              sock_factory=None) -> dict:
        """送提示並等 duck-voice 回覆（見模組說明）。用自己的暫時 socket：不和控制迴圈共用，也不會收到別人的回覆。
        回傳 `{cue_sent, played, reason, waited_ms}`。**會阻塞最多 `timeout` 秒，只能在本機控制介面的執行緒呼叫。**"""
        import time  # noqa: PLC0415

        rid = uuid.uuid4().hex[:12]
        msg = {"v": 1, "kind": "expression_sound", "sound": sound, "expression": expression, "cause": cause, "id": rid}
        sock = (sock_factory or (lambda: socket.socket(socket.AF_INET, socket.SOCK_DGRAM)))()
        t0 = time.monotonic()
        try:
            sock.bind((self.addr[0], 0))
            try:
                sock.sendto(json.dumps(msg, separators=(",", ":")).encode(), self.addr)
            except OSError as exc:
                self.errors += 1
                return {"cue_sent": False, "played": False, "reason": f"send_failed: {exc}"[:120], "waited_ms": 0}
            self.sound_cues += 1
            while True:
                left = timeout - (time.monotonic() - t0)
                if left <= 0:
                    break
                sock.settimeout(left)
                try:
                    data, addr = sock.recvfrom(2048)
                except (TimeoutError, socket.timeout):
                    break
                except OSError:  # 例如 ICMP 埠不通（duck-voice 沒在跑）：一樣當作沒收到回覆
                    break
                try:
                    m = json.loads(data.decode("utf-8"))
                except (ValueError, UnicodeDecodeError):
                    continue
                if isinstance(m, dict) and m.get("kind") == "expression_sound_result" and m.get("id") == rid:
                    played = m.get("played")
                    return {"cue_sent": True, "played": played if played in (True, False) else None,
                            "reason": None if played is True else str(m.get("reason") or "")[:60] or None,
                            "waited_ms": round((time.monotonic() - t0) * 1000)}
            return {"cue_sent": True, "played": None, "reason": "no_reply",
                    "waited_ms": round((time.monotonic() - t0) * 1000)}
        finally:
            sock.close()

    def stats(self) -> dict:
        return {"addr": f"{self.addr[0]}:{self.addr[1]}", "state": self._state, "sent": self.sent, "errors": self.errors,
                "sound_cues": self.sound_cues, "mission_sent": self.mission_sent}

    def close(self) -> None:
        self._sock.close()
