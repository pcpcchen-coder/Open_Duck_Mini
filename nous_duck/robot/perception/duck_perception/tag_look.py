"""停車抬頭看：導航的請求與期限、送出的觀測。找標籤（ADR-0037）與看門口（`door_view`，ADR-0035 §6.1）共用。

導航 → 這裡（`tag_look`，UDP `127.0.0.1:8797`）：放開看路的同一拍開始，每 0.5 s 一包，看完送 `active: false`。

    {"type":"tag_look","v":1,"mission_id":"m-12","req":3,"active":true,"ttl_s":1.0,"tags":[{"id":3,"size_m":0.15}]}
    {"type":"door_look","v":1,"mission_id":"m-12","req":4,"active":true,"ttl_s":1.0,"door":{"x":0.6,"y":0.0,"yaw":3.14,"width_m":0.8}}

兩種請求共用同一串 `req`，同一時間只做一種。沒打開的那一種（`--tags`、`--door-view`）收到請求也不算數，不開鏡頭。

什麼時候算數（`TagLookRequests.active`，全部成立）：

- 還沒過期（`ttl_s` 最多 1 s，所以導航當掉 1 s 後就結束）。
- duckd `status` 的導航任務心跳（`voice_mission.heartbeat`）沒過期、是導航送的、任務編號相同。**光送請求開不了鏡頭**，
  鏡頭照舊只在導航任務期間開（使用者 2026-12-20）。
- duckd 偶爾沒回答時，沿用上次核對的結果最多 1 秒；有回答但沒有任務就立刻結束。
- 同一個 `req` 從第一包起不超過 `MAX_LOOK_S`（20 s）。過期不能續，要換 `req`。

這裡**不開鏡頭**：`camera_service` 讓前方障礙那個鏡頭繼續開著，隱私設定、眼睛心跳、青色環、借用鎖都照舊先檢查。

這裡 → 導航（`tag_observations`，UDP `127.0.0.1:8798`）：請求有效時才送。`valid: true` 而 `tags` 是空的＝看了、沒認出標籤。
抬頭時鏡頭會拍到人：影像只在記憶體裡，不寫檔、不外傳；送出去的只有請求裡列的標籤編號與位置。

驗證層級：**單元測試（假 duckd、合成畫面 mock、假 UDP）**。沒有上 Pi、沒有拍過真的標籤。
"""

from __future__ import annotations

import ipaddress
import json
import math
import socket
import time
from dataclasses import dataclass, field
from typing import Callable

from .door_view import DoorSpec, DoorView, DoorViewer, door_view_message, parse_door
from .tag_detect import FAMILY, MAX_ID, HeadAngles, TagDetector, TagPose

VERSION = 1
REQUEST_PORT = 8797
OBS_PORT = 8798
MAX_TTL_S = 1.0
MAX_LOOK_S = 20.0
#: duckd 偶爾一次沒回答時，沿用上次核對的任務編號多久（不然鏡頭會關掉重開）
STATUS_GAP_S = 1.0
MAX_TAGS = 64
SIZE_RANGE_M = (0.03, 0.5)
REASONS = ("ok", "head_moving", "head_pose", "too_dark", "no_calibration", "privacy", "eyes_down", "ring_not_shown", "camera_off")


def _num(x) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)


def _int(x) -> bool:
    return isinstance(x, int) and not isinstance(x, bool)


@dataclass(frozen=True)
class TagLook:
    mission_id: str
    req: int
    active: bool
    ttl_s: float
    sizes: dict[int, float]
    #: 看門口的請求才有；None＝找標籤
    door: DoorSpec | None = None


def parse_request(m) -> TagLook | None:
    """不合格就是 None（不猜、不補預設值）。"""
    if not isinstance(m, dict) or m.get("type") not in ("tag_look", "door_look") or m.get("v") != VERSION:
        return None
    mid, req, active, ttl, tags = (m.get(k) for k in ("mission_id", "req", "active", "ttl_s", "tags"))
    if not (isinstance(mid, str) and 0 < len(mid) <= 64 and _int(req) and req >= 0 and isinstance(active, bool)):
        return None
    if not active:
        return TagLook(mid, req, False, 0.0, {})
    if not _num(ttl) or ttl <= 0:
        return None
    if m["type"] == "door_look":
        door = parse_door(m.get("door"))
        return None if door is None else TagLook(mid, req, True, min(float(ttl), MAX_TTL_S), {}, door)
    if not isinstance(tags, list) or not 1 <= len(tags) <= MAX_TAGS:
        return None
    sizes: dict[int, float] = {}
    for t in tags:
        if not isinstance(t, dict) or not _int(t.get("id")) or not 0 <= t["id"] <= MAX_ID or t["id"] in sizes:
            return None
        if not _num(t.get("size_m")) or not SIZE_RANGE_M[0] <= t["size_m"] <= SIZE_RANGE_M[1]:
            return None
        sizes[t["id"]] = float(t["size_m"])
    return TagLook(mid, req, True, min(float(ttl), MAX_TTL_S), sizes)


def heartbeat_mission(status: dict | None) -> str | None:
    """duckd `status` 裡正在跑的導航任務編號；沒有、過期或不是導航送的回 None。"""
    vm = status.get("voice_mission") if isinstance(status, dict) and status.get("ok") else None
    hb = vm.get("heartbeat") if isinstance(vm, dict) else None
    if not isinstance(hb, dict) or hb.get("by") != "nav" or not _num(hb.get("expires_in_s")) or hb["expires_in_s"] <= 0:
        return None
    return hb.get("id") if isinstance(hb.get("id"), str) else None


class TagLookRequests:
    """收請求、管期限。`recv()` 回傳這個週期收到的所有封包（bytes）。"""

    def __init__(self, recv: Callable[[], list[bytes]], tags: bool = True, door: bool = True) -> None:
        self.recv, self.allow_tags, self.allow_door = recv, tags, door
        self.bad = 0
        self._look: TagLook | None = None
        self._until = -math.inf
        self._key: tuple[str, int] | None = None
        self._first = 0.0
        self._confirmed: tuple[str, float] | None = None  # 上次核對的（任務編號, 時間）

    def poll(self, now: float) -> None:
        for data in self.recv():
            try:
                r = parse_request(json.loads(data.decode("utf-8")))
            except (UnicodeDecodeError, ValueError, RecursionError):
                r = None
            if r is None:
                self.bad += 1
                continue
            if r.active and not (self.allow_tags if r.door is None else self.allow_door):
                continue
            key = (r.mission_id, r.req)
            if self._key is not None and self._key[0] == r.mission_id and r.req < self._key[1]:
                continue  # 比較舊的請求晚到
            if not r.active:
                if key == self._key:
                    self._look = None
                continue
            if key != self._key:
                self._key, self._first = key, now
            self._look, self._until = r, now + r.ttl_s

    def active(self, status: dict | None, now: float) -> TagLook | None:
        if self._look is None or now >= self._until or now - self._first > MAX_LOOK_S:
            return None
        if isinstance(status, dict) and status.get("ok"):
            mission = heartbeat_mission(status)
            self._confirmed = None if mission is None else (mission, now)
        elif self._confirmed is not None and now - self._confirmed[1] > STATUS_GAP_S:
            self._confirmed = None
        return self._look if self._confirmed is not None and self._confirmed[0] == self._look.mission_id else None


@dataclass(frozen=True)
class TagLookConfig:
    head_max_age_s: float = 0.3  # 頭的讀回和拍攝時間最多差多少（和前方障礙一樣，未校準）
    max_head_speed_deg_s: float = 5.0  # 讀回角度變得比這快＝還在動（未校準）
    settle_s: float = 0.3  # 停下來後再等多久（未校準）
    roll_tol_deg: float = 2.0
    idle_every_s: float = 0.2  # 沒有畫面可看時多久送一次原因


class HeadWatch:
    """讀回的頭角度，加上停穩了沒。"""

    def __init__(self, cfg: TagLookConfig) -> None:
        self.cfg = cfg
        self.angles: HeadAngles | None = None
        self.t: float | None = None
        self.roll = 0.0
        self._still_since: float | None = None

    def update(self, status: dict | None) -> None:
        head = status.get("head") if isinstance(status, dict) and status.get("ok") else None
        a = head.get("actual_deg") if isinstance(head, dict) else None
        vals = [a.get(k) for k in ("neck_pitch", "head_pitch", "head_yaw", "head_roll")] if isinstance(a, dict) else [None]
        t = head.get("actual_t") if isinstance(head, dict) else None
        if not _num(t) or not all(_num(v) for v in vals):
            self.angles = self.t = self._still_since = None
            return
        if self.t is not None and t <= self.t:
            return  # 同一次讀回
        new = HeadAngles(float(vals[0]), float(vals[1]), float(vals[2]))
        if self.t is None:
            self._still_since = None
        else:
            old = self.angles
            speed = max(abs(new.pitch - old.pitch), abs(new.head_yaw - old.head_yaw), abs(vals[3] - self.roll)) / (t - self.t)
            if speed > self.cfg.max_head_speed_deg_s:
                self._still_since = None
            elif self._still_since is None:
                self._still_since = float(t)
        self.angles, self.t, self.roll = new, float(t), float(vals[3])

    def problem(self, t_capture: float) -> str | None:
        if self.angles is None or abs(t_capture - self.t) > self.cfg.head_max_age_s or abs(self.roll) > self.cfg.roll_tol_deg:
            return "head_pose"
        if self._still_since is None or t_capture - self._still_since < self.cfg.settle_s:
            return "head_moving"
        return None


def observations_message(look: TagLook, seq: int, t_capture: float, reason: str, head: HeadAngles | None, tags: list[TagPose], mock: bool) -> dict:
    return {
        "type": "tag_observations", "v": VERSION, "seq": seq, "mission_id": look.mission_id, "req": look.req,
        "t_capture": round(t_capture, 3), "frame": "base", "valid": reason == "ok", "reason": reason,
        "head": None if head is None else {"pitch_deg": round(head.pitch, 2), "yaw_deg": round(head.head_yaw, 2)},
        "tags": [{"id": t.id, "family": FAMILY, "x": round(t.x, 4), "y": round(t.y, 4), "yaw": round(t.yaw, 4),
                  "sigma_xy": round(t.sigma_xy, 4), "sigma_yaw": round(t.sigma_yaw, 4)} for t in tags] if reason == "ok" else [],
        "mock": bool(mock),
    }


_KEYS = {"type", "v", "seq", "mission_id", "req", "t_capture", "frame", "valid", "reason", "head", "tags", "mock"}
_TAG_KEYS = {"id", "family", "x", "y", "yaw", "sigma_xy", "sigma_yaw"}


def check_message(m) -> str | None:
    """格式不合時回傳原因；合格回 None。給兩端的測試用。"""
    if not isinstance(m, dict) or set(m) != _KEYS:
        return "keys"
    if m["type"] != "tag_observations" or m["v"] != VERSION or m["frame"] != "base":
        return "type, v or frame"
    if not (_int(m["seq"]) and _int(m["req"]) and isinstance(m["mission_id"], str) and _num(m["t_capture"])):
        return "seq, req, mission_id or t_capture"
    if m["reason"] not in REASONS or m["valid"] is not (m["reason"] == "ok") or not isinstance(m["mock"], bool):
        return "valid, reason or mock"
    h = m["head"]
    if h is not None and not (isinstance(h, dict) and set(h) == {"pitch_deg", "yaw_deg"} and all(_num(v) for v in h.values())):
        return "head"
    if not isinstance(m["tags"], list) or (m["tags"] and not m["valid"]) or (m["valid"] and h is None):
        return "tags or head for this reason"
    for t in m["tags"]:
        if not isinstance(t, dict) or set(t) != _TAG_KEYS or not _int(t["id"]) or t["family"] != FAMILY:
            return "tag"
        if not all(_num(t[k]) for k in _TAG_KEYS - {"id", "family"}) or t["sigma_xy"] <= 0 or t["sigma_yaw"] <= 0:
            return "tag numbers"
    return None


@dataclass
class _Counters:
    looks: int = 0
    sent: int = 0
    by_reason: dict = field(default_factory=dict)
    detect_errors: int = 0
    last_error: str | None = None


class TagFinder:
    """請求有效時，拿前方障礙鏡頭這個週期的畫面找標籤或看門口，送一包。不碰鏡頭的開關。"""

    def __init__(self, requests: TagLookRequests, detector: TagDetector | None, send: Callable[[dict], None], mock_calib: bool = False,
                 clock: Callable[[], float] = time.monotonic, cfg: TagLookConfig | None = None, door_viewer: DoorViewer | None = None) -> None:
        self.requests, self.detector, self.send, self.mock_calib, self.clock = requests, detector, send, mock_calib, clock
        self.cfg = cfg or TagLookConfig()
        self.door_viewer = door_viewer
        self.head = HeadWatch(self.cfg)
        self.look: TagLook | None = None
        self.seq = 0
        self.counters = _Counters()
        self._next_idle = 0.0

    def update(self, status: dict | None) -> bool:
        """每個週期先呼叫：現在要不要讓鏡頭繼續開著找標籤。"""
        now = self.clock()
        self.requests.poll(now)
        look = self.requests.active(status, now)
        if look is not None and (self.look is None or look.req != self.look.req or look.mission_id != self.look.mission_id):
            self.counters.looks += 1
            self._next_idle = 0.0
        self.look = look
        self.head.update(status)
        return look is not None

    def step(self, frame, closed_reason: str | None, ring_confirmed: bool) -> dict | None:
        """`frame`：前方障礙這個週期抓到的畫面；`closed_reason`：鏡頭沒開的原因（開著是 None）。"""
        if self.look is None:
            return None
        now = self.clock()
        worker = self.detector if self.look.door is None else self.door_viewer
        if worker is None and closed_reason is None:  # 校正檔讀得到但內容不一致
            closed_reason = "no_calibration"
        if closed_reason is None and not ring_confirmed:  # 還沒有看得見的提示：不看
            closed_reason = "ring_not_shown"
        if closed_reason is not None:
            if now < self._next_idle:
                return None
            self._next_idle = now + self.cfg.idle_every_s
            return self._emit(now, closed_reason if closed_reason in REASONS else "camera_off", [], self.mock_calib)
        if frame is None:
            return None
        mock = bool(frame.mock or self.mock_calib)
        reason, tags = self.head.problem(frame.t_capture), []
        if self.look.door is not None:
            return self._door(frame, reason, mock)
        if reason is None:
            try:
                gray = self.detector.prepare(frame.left)
                reason = "too_dark" if self.detector.too_dark(gray) else "ok"
                if reason == "ok":
                    tags = self.detector.detect(gray, self.head.angles, self.look.sizes)
            except Exception as exc:  # noqa: BLE001 偵測出錯：不送，不能說成「看了、沒有標籤」
                self.counters.detect_errors += 1
                self.counters.last_error = f"{type(exc).__name__}: {exc}"[:120]
                return None
        return self._emit(frame.t_capture, reason, tags, mock)

    def _door(self, frame, reason: str | None, mock: bool) -> dict | None:
        if reason is not None:
            return self._emit(frame.t_capture, reason, [], mock)
        if frame.right is None:
            return None
        try:
            view = self.door_viewer.look(frame.left, frame.right, self.head.angles, self.look.door)
        except Exception as exc:  # noqa: BLE001 出錯：不送
            self.counters.detect_errors += 1
            self.counters.last_error = f"{type(exc).__name__}: {exc}"[:120]
            return None
        return self._emit(frame.t_capture, view.reason, [], mock, view)

    def _emit(self, t_capture: float, reason: str, tags: list[TagPose], mock: bool, view: DoorView | None = None) -> dict:
        self.seq += 1
        if self.look.door is not None:
            m = door_view_message(self.look.mission_id, self.look.req, self.seq, t_capture, view or DoorView(reason), self.head.angles, mock)
        else:
            m = observations_message(self.look, self.seq, t_capture, reason, self.head.angles, tags, mock)
        self.send(m)
        self.counters.sent += 1
        self.counters.by_reason[reason] = self.counters.by_reason.get(reason, 0) + 1
        return m


def udp_receiver(host: str = "127.0.0.1", port: int = REQUEST_PORT, max_packets: int = 50) -> Callable[[], list[bytes]]:
    """只准聽 loopback。每次讀完目前收到的封包（有上限，不會被塞住）。"""
    if not ipaddress.ip_address(host).is_loopback:
        raise ValueError(f"只能聽 loopback，不能聽 {host}")
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setblocking(False)
    sock.bind((host, port))

    def recv() -> list[bytes]:
        out = []
        while len(out) < max_packets:
            try:
                out.append(sock.recv(65536))
            except OSError:  # 讀完了，或暫時收不到
                break
        return out

    recv.close = sock.close  # type: ignore[attr-defined]
    recv.port = sock.getsockname()[1]  # type: ignore[attr-defined]
    return recv
