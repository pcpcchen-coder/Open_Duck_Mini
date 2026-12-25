"""停車抬頭看：導航的請求與期限、送出的觀測。找標籤（ADR-0037）與看門口（`door_view`，給 ADR-0035 的導航用）共用。

導航 → 這裡（`tag_look`，UDP `127.0.0.1:8797`）：放開看路的同一拍開始，每 0.5 s 一包，看完送 `active: false`。

    {"type":"tag_look","v":1,"mission_id":"m-12","req":3,"active":true,"ttl_s":1.0,"tags":[{"id":3,"size_m":0.15}]}
    {"type":"door_look","v":1,"mission_id":"m-12","req":4,"active":true,"ttl_s":1.0,"door":{"x":0.6,"y":0.0,"yaw":3.14,"width_m":0.8}}

倒進充電座之前看椅背上的標籤，`tag_look` 另帶 `"pose": "dock_look"`（見 `POSE_PITCH_DEG`）；不帶就是抬頭看牆上（`look_up`）。

兩種請求共用同一串 `req`，同一時間只做一種。沒打開的那一種（`--tags`、`--door-view`）收到請求也不算數，不開鏡頭。

什麼時候算數（`TagLookRequests.update`，全部成立）：

- 還沒過期（`ttl_s` 最多 1 s，所以導航當掉 1 s 後就結束）。
- duckd `status` 的導航任務心跳（`voice_mission.heartbeat`）沒過期、是導航送的、任務編號相同。**光送請求開不了鏡頭**，
  鏡頭照舊只在導航任務期間開（使用者 2026-12-20）。
- duckd 偶爾沒回答時，沿用上次核對的結果最多 1 秒；有回答但沒有任務就立刻結束。
- 三個時間上限都沒到（`MAX_*`）。只算請求有效、鏡頭因此開著的時間；到了就回到原本的規則（只有看路時開），不再回覆：
  同一個 `req` 10 秒；同一次停車 30 秒；同一個任務 120 秒。**送請求的一方重設不了**：任務編號以 duckd 的心跳為準（別的編號的請求
  直接丟掉），鏈輪里程離開原地 `NEW_STOP_M` 以上才算新的一次停車。

這裡**不開鏡頭**：`camera_service` 讓前方障礙那個鏡頭繼續開著，隱私設定、眼睛心跳、青色環、借用鎖都照舊先檢查。

這裡 → 導航（`tag_observations`，UDP `127.0.0.1:8798`）：請求有效時才送。`valid: true` 而 `tags` 是空的＝頭抬到位、看了、沒認出標籤；
頭還沒抬到位時一律是 `valid: false`。`x` 往前、`y` 往左（公尺），`yaw` 是標籤面朝的方向（弧度，逆時針為正），
原點是「鴨子軀幹位置」（ADR-0029 §8.1 的 `base`，和導航位姿同一點）。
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
#: 導航一個方向最多等 8 s（`tag_look_timeout_s`）
MAX_REQ_S = 10.0
#: 導航一次停車最多看 3 個方向（3 × 8 s）
MAX_STOP_S = 30.0
#: 和導航為找標籤多給的時間一樣（`tapgo.TAG_EXTRA_S`）
MAX_MISSION_S = 120.0
#: 離開上次停的地方這麼遠（直線距離，原地轉不算）才是新的一次停車
NEW_STOP_M = 0.20
#: 記住最近幾個任務用掉的時間
KEEP_MISSIONS = 16
#: duckd 偶爾一次沒回答時，沿用上次核對的任務編號多久（不然鏡頭會關掉重開）
STATUS_GAP_S = 1.0
MAX_TAGS = 64
SIZE_RANGE_M = (0.03, 0.5)
#: 請求說頭應該在哪個姿勢 → 讀回的俯仰和（脖子＋頭，度）要在這個範圍才看。這是在防「頭還沒到位，卻回報看了、沒有標籤」。
#: - `look_up`（請求沒寫就是這個）：duckd 抬到 `duckd/core.py` 的 `LOOK_UP_POSE_DEG`，脖子 5°＋頭 17°＝22°，低於 15° 就是沒抬到位。
#: - `dock_look`：看充電座上椅背（標籤中心離地約 0.34 m），名目脖子 0°、頭 −10°。合成畫面裡 −23～+4° 看得到兩張 75 mm，兩邊各留幾度。
#:   看路姿勢（約 −38°）與抬頭看的 22° 都在範圍外。
#: 都是名目值與合成畫面的結果，沒有實機量測；和使用者設定的對話姿勢無關
POSE_PITCH_DEG = {"look_up": (15.0, math.inf), "dock_look": (-19.0, -1.0)}
REASONS = ("ok", "head_moving", "head_pose", "too_dark", "no_calibration", "privacy", "eyes_down", "ring_not_shown", "camera_off")


def _num(x) -> bool:
    if not isinstance(x, (int, float)) or isinstance(x, bool):
        return False
    try:
        return math.isfinite(x)
    except OverflowError:  # 大到轉不成浮點數的整數
        return False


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
    pose: str = "look_up"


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
    pose = m.get("pose", "look_up")
    if not isinstance(pose, str) or pose not in POSE_PITCH_DEG or (m["type"] == "door_look" and pose != "look_up"):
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
    return TagLook(mid, req, True, min(float(ttl), MAX_TTL_S), sizes, pose=pose)


def heartbeat_mission(status: dict | None) -> str | None:
    """duckd `status` 裡正在跑的導航任務編號；沒有、過期或不是導航送的回 None。"""
    vm = status.get("voice_mission") if isinstance(status, dict) and status.get("ok") else None
    hb = vm.get("heartbeat") if isinstance(vm, dict) else None
    if not isinstance(hb, dict) or hb.get("by") != "nav" or not _num(hb.get("expires_in_s")) or hb["expires_in_s"] <= 0:
        return None
    return hb.get("id") if isinstance(hb.get("id"), str) else None


def chassis_xy(status: dict | None) -> tuple[float, float] | None:
    """duckd `status` 裡的鏈輪里程位置；沒有就是 None。"""
    tracks = status.get("tracks") if isinstance(status, dict) else None
    od = tracks.get("odometry") if isinstance(tracks, dict) else None
    if not isinstance(od, dict) or not _num(od.get("x_m")) or not _num(od.get("y_m")):
        return None
    return float(od["x_m"]), float(od["y_m"])


@dataclass
class _MissionUse:
    used_s: float = 0.0
    req: int = -1  # 看過最大的編號
    req_since: float = 0.0


class TagLookRequests:
    """收請求、管期限與時間上限。`recv()` 回傳這個週期收到的所有封包（bytes）。"""

    def __init__(self, recv: Callable[[], list[bytes]], tags: bool = True, door: bool = True) -> None:
        self.recv, self.allow_tags, self.allow_door = recv, tags, door
        self.bad = 0
        #: 任務編號和 duckd 的心跳不同而丟掉的
        self.ignored = 0
        #: 因為時間上限而不看的週期數
        self.limited = 0
        self._look: TagLook | None = None
        self._until = -math.inf
        self._confirmed: tuple[str, float] | None = None  # 上次核對的（任務編號, 時間）
        self._missions: dict[str, _MissionUse] = {}
        self._stop_used = 0.0
        self._stop_xy: tuple[float, float] | None = None
        self._active_t: float | None = None  # 上一個週期有效的話，那時的時間

    def update(self, status: dict | None, now: float) -> TagLook | None:
        """每個週期呼叫一次；回傳現在有效的請求。"""
        if self._active_t is not None:  # 上個週期到現在，鏡頭是為了這個請求開著的
            spent, self._active_t = max(0.0, now - self._active_t), None
            self._stop_used += spent
            self._missions[self._look.mission_id].used_s += spent
        mission = self._mission(status, now)
        self._new_stop(status)
        self._receive(mission, now)
        look = self._look
        if look is None or now >= self._until or look.mission_id != mission:
            return None
        use = self._missions[mission]
        if now - use.req_since >= MAX_REQ_S or self._stop_used >= MAX_STOP_S or use.used_s >= MAX_MISSION_S:
            self.limited += 1
            return None
        self._active_t = now
        return look

    def _mission(self, status: dict | None, now: float) -> str | None:
        if isinstance(status, dict) and status.get("ok"):
            mission = heartbeat_mission(status)
            self._confirmed = None if mission is None else (mission, now)
        elif self._confirmed is not None and now - self._confirmed[1] > STATUS_GAP_S:
            self._confirmed = None
        if self._confirmed is None:
            return None
        mission = self._confirmed[0]
        if mission not in self._missions:  # 沒見過的任務（duckd 說的，不是請求說的）
            self._missions[mission] = _MissionUse()
            self._stop_used, self._stop_xy = 0.0, None
            while len(self._missions) > KEEP_MISSIONS:
                del self._missions[next(iter(self._missions))]
        return mission

    def _new_stop(self, status: dict | None) -> None:
        xy = chassis_xy(status)
        if xy is None:
            return  # 讀不到就不當成開走了
        if self._stop_xy is None:
            self._stop_xy = xy
        elif math.dist(xy, self._stop_xy) >= NEW_STOP_M:
            self._stop_used, self._stop_xy = 0.0, xy

    def _receive(self, mission: str | None, now: float) -> None:
        for data in self.recv():
            try:
                r = parse_request(json.loads(data.decode("utf-8")))
            except (ValueError, OverflowError, RecursionError):  # 壞掉的封包不能弄停鏡頭服務（前方障礙也在這裡）
                r = None
            if r is None:
                self.bad += 1
                continue
            if r.mission_id != mission:
                self.ignored += 1
                continue
            if r.active and not (self.allow_tags if r.door is None else self.allow_door):
                continue
            use = self._missions[mission]
            if r.req < use.req:
                continue  # 比較舊的請求晚到
            if not r.active:
                if r.req == use.req:
                    self._look = None
                continue
            if r.req > use.req:
                use.req, use.req_since = r.req, now
            self._look, self._until = r, now + r.ttl_s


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

    def problem(self, t_capture: float, pose: str | None = "look_up") -> str | None:
        """`pose` 是 None＝不管頭在什麼角度（只給靜態確認的工具用）。"""
        if self.angles is None or abs(t_capture - self.t) > self.cfg.head_max_age_s or abs(self.roll) > self.cfg.roll_tol_deg:
            return "head_pose"
        if self._still_since is None or t_capture - self._still_since < self.cfg.settle_s:
            return "head_moving"
        lo, hi = POSE_PITCH_DEG[pose] if pose is not None else (-math.inf, math.inf)
        if not lo <= self.angles.pitch <= hi:  # 停著但不在這次要的姿勢：看不到標籤，不能說「看了、沒有」
            return "head_pose"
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
        look = self.requests.update(status, now)
        if look is not None and (self.look is None or look.req != self.look.req or look.mission_id != self.look.mission_id):
            self.counters.looks += 1
            self._next_idle = 0.0
        self.look = look
        self.head.update(status)
        return look is not None and not (look.door is not None and look.door.too_far)  # 太遠的門不看，不為它開鏡頭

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
        if self.look.door is not None and self.look.door.too_far:
            closed_reason = "too_far"
        if closed_reason is not None:
            if now < self._next_idle:
                return None
            self._next_idle = now + self.cfg.idle_every_s
            return self._emit(now, closed_reason if closed_reason in REASONS or closed_reason == "too_far" else "camera_off", [], self.mock_calib)
        if frame is None:
            return None
        mock = bool(frame.mock or self.mock_calib)
        reason, tags = self.head.problem(frame.t_capture, self.look.pose), []
        if self.look.door is not None:
            return self._door(frame, reason, mock)
        if reason is None:
            try:
                gray = self.detector.prepare(frame.left)
                reason = "too_dark" if self.detector.too_dark(gray) else "ok"
                if reason == "ok":
                    how = {"sharpen": True} if self.look.pose == "dock_look" else {}  # 小標籤才多花時間
                    tags = self.detector.detect(gray, self.head.angles, self.look.sizes, **how)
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
