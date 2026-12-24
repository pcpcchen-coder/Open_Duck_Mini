"""感知的本機輸入：UDP `127.0.0.1:8793`，一個 datagram 一則 JSON（感知線 D 送過來）。

    {"v":1,"kind":"face"|"sound","bearing_yaw_rad":數字,"bearing_pitch_rad":數字,
     "distance_m":數字或null,"confidence":0到1,"t_ms":整數,"mock":布林}

face 的方位相對頭部鏡頭光軸（左為正、上為正）；sound 的方位相對身體正前方。
只有方位，沒有影像、聲音或身分。格式不對的 datagram 直接丟掉並計數。

`sound` 可以多帶 `"frame":"head"`：麥克風裝在頭上時方位是相對頭部，duckd 會加上當下的頭部 yaw 換成相對身體
（沒帶就是相對身體）。

另外接受「來源還活著」的訊息（2026-11-26 加的，A 線自己的兩個程式之間用）：

    {"v":1,"kind":"status","source":"sound"|"face","ok":布林,"mock":布林,"detail":"..."}

聲音來源只在偵測到語音時才送方位，安靜時 duckd 要靠這個知道麥克風還在不在。

喚醒詞（2026-11-27 加的，喚醒服務 `duck-voice` 送）：

    {"v":1,"kind":"wake_word","keyword_id":"HELLO_YAZI","doa_deg":數字或null,"t_ms":整數,"mock":布林}

只有關鍵詞代號與時間，沒有音訊。`doa_deg` 有給的話是相對身體正前方、往鴨子的左邊為正（度）；
喚醒服務目前一律送 null，方位由 duckd 用自己手上最新的聲音方位補（`core.py`）。
喚醒是一次性的事實，不是「最新值」：排進佇列，由控制迴圈每圈取走；放太久的由取用端丟掉。
"""
from __future__ import annotations

import json
import math
import re
import socket
import threading
from collections import deque
from dataclasses import dataclass

DEFAULT_ADDR = ("127.0.0.1", 8793)


@dataclass(frozen=True)
class Observation:
    kind: str
    yaw: float
    pitch: float
    distance_m: float | None
    confidence: float
    mock: bool
    received: float  # 本機單調時鐘（秒）
    frame: str = "body"  # sound 專用：方位相對 "body"（身體正前方）或 "head"（麥克風裝在頭上）


def parse(data: bytes, now: float) -> Observation | None:
    try:
        m = json.loads(data.decode("utf-8"))
        if m.get("v") != 1 or m.get("kind") not in ("face", "sound") or not isinstance(m.get("mock"), bool):
            return None
        yaw, pitch, conf = float(m["bearing_yaw_rad"]), float(m["bearing_pitch_rad"]), float(m["confidence"])
        dist = m.get("distance_m")
        dist = None if dist is None else float(dist)
        if not (math.isfinite(yaw) and math.isfinite(pitch) and 0.0 <= conf <= 1.0):
            return None
        if abs(yaw) > math.pi or abs(pitch) > math.pi / 2:
            return None
        frame = m.get("frame", "body")
        if frame not in ("body", "head"):
            return None
        return Observation(m["kind"], yaw, pitch, dist, conf, m["mock"], now, frame)
    except (ValueError, KeyError, TypeError, UnicodeDecodeError, AttributeError):
        return None


@dataclass(frozen=True)
class SourceStatus:
    source: str
    ok: bool
    mock: bool
    detail: str
    received: float


def parse_status(data: bytes, now: float) -> SourceStatus | None:
    try:
        m = json.loads(data.decode("utf-8"))
        if m.get("v") != 1 or m.get("kind") != "status" or m.get("source") not in ("face", "sound"):
            return None
        if not isinstance(m.get("ok"), bool) or not isinstance(m.get("mock"), bool):
            return None
        return SourceStatus(m["source"], m["ok"], m["mock"], str(m.get("detail", ""))[:80], now)
    except (ValueError, TypeError, UnicodeDecodeError, AttributeError):
        return None


@dataclass(frozen=True)
class WakeWord:
    keyword_id: str
    doa_deg: float | None  # 相對身體正前方、往左為正；None＝來源沒有方位
    mock: bool
    received: float


_KEYWORD_ID = re.compile(r"^[A-Za-z0-9_]{1,48}$")


def parse_wake(data: bytes, now: float) -> WakeWord | None:
    try:
        m = json.loads(data.decode("utf-8"))
        if m.get("v") != 1 or m.get("kind") != "wake_word" or not isinstance(m.get("mock"), bool):
            return None
        keyword = m.get("keyword_id")
        if not isinstance(keyword, str) or not _KEYWORD_ID.match(keyword):
            return None
        doa = m.get("doa_deg")
        if doa is not None:
            if isinstance(doa, bool) or not isinstance(doa, (int, float)) or not math.isfinite(doa) or abs(doa) > 180.0:
                return None
            doa = float(doa)
        return WakeWord(keyword, doa, m["mock"], now)
    except (ValueError, TypeError, UnicodeDecodeError, AttributeError):
        return None


_MISSION_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_LISTEN_REASONS = ("disabled", "no_mic", "model_not_loaded", "starting", "error")


def parse_mission_msg(data: bytes) -> dict | None:
    """duck-voice 的任務回覆與停止句（ADR-0032 §4.1.2，D 線 #314）：
    `{"v":1,"kind":"mission_ack","id","listening","reason","degraded"}`、
    `{"v":1,"kind":"stop_phrase","keyword_id","t_ms","mission_id"}`。格式不對回 None。"""
    try:
        m = json.loads(data.decode("utf-8"))
        if not isinstance(m, dict) or m.get("v") != 1:
            return None
        if m.get("kind") == "mission_ack":
            mid, listening = m.get("id"), m.get("listening")
            if not isinstance(mid, str) or not _MISSION_ID.match(mid) or not isinstance(listening, bool):
                return None
            reason, degraded = m.get("reason"), m.get("degraded")
            if reason is not None and not (isinstance(reason, str) and _KEYWORD_ID.match(reason)):
                return None
            if degraded is not None and not (isinstance(degraded, str) and _KEYWORD_ID.match(degraded)):
                return None
            return {"kind": "mission_ack", "id": mid, "listening": listening, "reason": reason, "degraded": degraded}
        if m.get("kind") == "stop_phrase":
            kw, t_ms, mid = m.get("keyword_id"), m.get("t_ms"), m.get("mission_id")
            if not isinstance(kw, str) or not _KEYWORD_ID.match(kw):
                return None
            if isinstance(t_ms, bool) or not isinstance(t_ms, int):
                return None
            if mid is not None and not (isinstance(mid, str) and _MISSION_ID.match(mid)):
                return None
            return {"kind": "stop_phrase", "keyword_id": kw, "t_ms": t_ms, "mission_id": mid}
        return None
    except (ValueError, TypeError, UnicodeDecodeError, AttributeError):
        return None


_CALL_KEYS = {
    "call_ack": ("id", "n", "listening", "reason", "answer"),
    "call_say_result": ("id", "n", "status", "reason"),
    "call_ready_result": ("req", "ready", "reason", "clip_mock"),
    "mission_say_result": ("id", "n", "status", "reason"),
}


def parse_call_msg(data: bytes) -> dict | None:
    """duck-voice 叫人起床的回覆（`call_ack`、`call_say_result`、`call_ready_result`，見 `errand_call.py`），
    和任務途中說一句的結果（`mission_say_result`，見 `errand_launch.py`）。格式不對回 None。"""
    try:
        m = json.loads(data.decode("utf-8"))
        if not isinstance(m, dict) or m.get("v") != 1 or m.get("kind") not in _CALL_KEYS:
            return None
        kind = m["kind"]
        out = {"kind": kind, **{k: m.get(k) for k in _CALL_KEYS[kind]}}
        ident = out.get("req" if kind == "call_ready_result" else "id")
        ok = isinstance(ident, str) and _MISSION_ID.match(ident) and (
            out["reason"] is None or (isinstance(out["reason"], str) and _KEYWORD_ID.match(out["reason"])))
        if kind != "call_ready_result":
            ok = ok and type(out["n"]) is int and 0 <= out["n"] <= (99 if kind == "mission_say_result" else 3)
        if kind == "call_ack":
            a = out["answer"]
            ok = ok and isinstance(out["listening"], bool) and (a is None or (
                isinstance(a, dict) and isinstance(a.get("keyword_id"), str) and _KEYWORD_ID.match(a["keyword_id"])))
        elif kind == "mission_say_result":
            ok = ok and out["status"] in ("done", "failed")
        elif kind == "call_say_result":
            ok = ok and out["status"] in ("started", "done", "failed")
        else:
            ok = ok and isinstance(out["ready"], bool) and isinstance(out["clip_mock"], bool)
        return out if ok else None
    except (ValueError, TypeError, UnicodeDecodeError):
        return None


class PerceptInput:
    def __init__(self, clock, addr: tuple[str, int] = DEFAULT_ADDR):
        self.clock = clock
        self.addr = addr
        self.latest: dict[str, Observation] = {}
        self.status: dict[str, SourceStatus] = {}
        self.dropped = 0
        self.wakes_received = 0
        self._wakes: deque[WakeWord] = deque(maxlen=8)
        self._mission_acks: deque[dict] = deque(maxlen=16)
        self._stop_phrases: deque[dict] = deque(maxlen=8)
        self._call_msgs: deque[dict] = deque(maxlen=32)
        self._say_results: deque[dict] = deque(maxlen=8)
        self.mission_msgs_received = 0
        self._sock: socket.socket | None = None
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()

    def feed(self, data: bytes) -> None:
        now = self.clock()
        obs = parse(data, now)
        st = parse_status(data, now) if obs is None else None
        wake = parse_wake(data, now) if obs is None and st is None else None
        mm = parse_mission_msg(data) if obs is None and st is None and wake is None else None
        cm = parse_call_msg(data) if obs is None and st is None and wake is None and mm is None else None
        with self._lock:
            if obs is not None:
                self.latest[obs.kind] = obs
            elif st is not None:
                self.status[st.source] = st
            elif wake is not None:
                self.wakes_received += 1
                self._wakes.append(wake)
            elif mm is not None:
                self.mission_msgs_received += 1
                (self._mission_acks if mm["kind"] == "mission_ack" else self._stop_phrases).append(mm)
            elif cm is not None:
                (self._say_results if cm["kind"] == "mission_say_result" else self._call_msgs).append(cm)
            else:
                self.dropped += 1

    def take_wakes(self) -> list[WakeWord]:
        """取走還沒處理的喚醒（每一則只會被取走一次）。"""
        with self._lock:
            out = list(self._wakes)
            self._wakes.clear()
        return out

    def take_mission_acks(self) -> list[dict]:
        with self._lock:
            out = list(self._mission_acks)
            self._mission_acks.clear()
        return out

    def take_call_msgs(self) -> list[dict]:
        with self._lock:
            out = list(self._call_msgs)
            self._call_msgs.clear()
        return out

    def take_say_results(self) -> list[dict]:
        with self._lock:
            out = list(self._say_results)
            self._say_results.clear()
        return out

    def take_stop_phrases(self) -> list[dict]:
        """停止句一則只會被取走一次（不會因為佇列滿了而丟：最多 8 則，停車是冪等的）。"""
        with self._lock:
            out = list(self._stop_phrases)
            self._stop_phrases.clear()
        return out

    def source(self, kind: str, max_age_s: float = 3.0) -> SourceStatus | None:
        """這個來源最近有沒有報到（狀態訊息或方位都算）。"""
        with self._lock:
            st, obs = self.status.get(kind), self.latest.get(kind)
        now = self.clock()
        if st is not None and now - st.received <= max_age_s:
            return st
        if obs is not None and now - obs.received <= max_age_s:
            return SourceStatus(kind, True, obs.mock, "", obs.received)
        return None

    def get(self, kind: str, max_age_s: float) -> Observation | None:
        with self._lock:
            obs = self.latest.get(kind)
        if obs is None or self.clock() - obs.received > max_age_s:
            return None
        return obs

    def start(self) -> None:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(self.addr)  # 只綁 loopback
        sock.settimeout(0.5)
        self._sock = sock

        def loop() -> None:
            while self._sock is not None:
                try:
                    data, _ = sock.recvfrom(2048)
                except socket.timeout:
                    continue
                except OSError:
                    break
                self.feed(data)

        self._thread = threading.Thread(target=loop, name="duckd-percept", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        sock, self._sock = self._sock, None
        if sock:
            sock.close()
