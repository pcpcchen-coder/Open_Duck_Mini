"""停車抬頭看的收送：向感知端（`duck_perception.tag_look`，D 線）要標籤觀測或門口上方通不通，把回覆檢查過再給導航。

預設關（`tapgo run --find-tags`、`--door-look`）。兩個方向都只走本機 loopback，只有編號與數字，沒有影像。

- 請求（UDP `127.0.0.1:8797`）：`tag_look`／`door_look`。導航要抬頭的那一拍送第一包，之後每 0.5 s 一包，看完送 `active: false`。
  感知端只認和 duckd 任務心跳相同的 `mission_id`，所以**先送過心跳才送請求**（`NavRunner` 負責順序）。
- `req`：每看一次加一，兩種請求共用一串。起點取現在的時間（秒）：同一個任務編號重跑一次行程時，編號仍比上次大，不會被當成舊的。
- 回覆（UDP `127.0.0.1:8798`）：`tag_observations`／`door_view`。格式不對、不是這次的 `req`、拍攝時間不在這次看的期間、
  比上一包舊的都丟掉。`valid: false` 當成沒有觀測。
- **真實地圖不收 mock**：`mock: true`（合成畫面或假的校正檔）只有合成地圖收。是不是真實地圖**只看地圖檔的 `synthetic` 欄位**；
  真的家的地圖若誤寫成 `synthetic: true`，這道檢查就擋不住。
- 時間上限和感知端一樣（同一次停車 30 s、同一個任務 120 s，兩種合計）：不夠再看一次就不開始（`allowed`）。
  單次 10 s 的上限由導航的 `tag_look_timeout_s`、`door_look_timeout_s`（8 s）守住。

驗證層級：**單元測試（假訊息、感知端的共用樣本、假 duckd）**。沒有真的鏡頭、沒有上 Pi、沒有實機。
"""

from __future__ import annotations

import json
import math
import socket
from dataclasses import dataclass

from .types import TagObservation

VERSION = 1
HOST = "127.0.0.1"
REQUEST_PORT = 8797
OBS_PORT = 8798
SEND_EVERY_S = 0.5
TTL_S = 1.0
#: 感知端的上限（`tag_look.MAX_STOP_S`、`MAX_MISSION_S`、`NEW_STOP_M`）與看一次最久的時間
MAX_STOP_S = 30.0
MAX_MISSION_S = 120.0
NEW_STOP_M = 0.20
LOOK_S = 8.0
#: 感知端收的範圍：標籤張數、編號、邊長；門中心距離（超過 1.0 m 會回 too_far）、門寬
MAX_TAGS, MAX_TAG_ID, TAG_SIZE_M = 64, 586, (0.03, 0.5)
DOOR_DIST_M, DOOR_WIDTH_M = (0.2, 1.0), (0.4, 1.5)
TAG_FAMILY = "tag36h11"
#: 觀測的合理範圍：標籤距離與它的誤差（m）、角度與它的誤差（rad）、門口的高度（m）。超過的整包不要（當成沒有觀測）
MAX_TAG_M, MAX_ANGLE, MAX_HEIGHT_M = 20.0, 2 * math.pi, 5.0
#: 感知端會回的原因；不認得的一律記成 `other`，不把收到的字串原樣放進結果
REASONS = frozenset(("ok", "low_texture", "distance_mismatch", "too_far", "out_of_view", "head_moving", "head_pose", "too_dark",
                     "no_calibration", "privacy", "eyes_down", "ring_not_shown", "camera_off"))


def _num(v) -> bool:
    try:
        return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)
    except OverflowError:
        return False


def _int(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


@dataclass(frozen=True)
class DoorObs:
    """一張影像對門口的判斷。`valid: false` 的也留著（只看 `reason`），不能拿來當觀測。"""

    valid: bool
    reason: str
    open_above_m: float | None = None
    top_m: float | None = None
    mock: bool = False


def tag_specs(duck_map, pose) -> list[dict]:
    """請求裡的標籤清單：地圖上的，近的優先，最多 64 張；編號或大小超出感知端範圍的不列（一張不合格整包會被丟）。"""
    ok = [t for t in duck_map.tags.values() if 0 <= t.id <= MAX_TAG_ID and TAG_SIZE_M[0] <= t.size_m <= TAG_SIZE_M[1]
          and t.family == TAG_FAMILY]
    ok.sort(key=lambda t: (math.hypot(t.x - pose.x, t.y - pose.y), t.id))
    return [{"id": t.id, "size_m": t.size_m} for t in ok[:MAX_TAGS]]


def door_ok(x: float, y: float, width_m: float) -> bool:
    return DOOR_DIST_M[0] <= math.hypot(x, y) <= DOOR_DIST_M[1] and DOOR_WIDTH_M[0] <= width_m <= DOOR_WIDTH_M[1]


def _envelope(m) -> bool:
    return (isinstance(m, dict) and m.get("v") == VERSION and m.get("frame") == "base" and isinstance(m.get("mission_id"), str)
            and _int(m.get("req")) and _int(m.get("seq")) and _num(m.get("t_capture")) and isinstance(m.get("valid"), bool)
            and isinstance(m.get("reason"), str) and m["valid"] is (m["reason"] == "ok") and isinstance(m.get("mock"), bool))


def _reason(m: dict) -> str:
    return m["reason"] if m["reason"] in REASONS else "other"


def parse_tags(m: dict) -> list[TagObservation] | None:
    """`tag_observations` 的標籤；`valid: false` 是空的；一張不合格就整包不要（None）。"""
    tags = m.get("tags")
    if not isinstance(tags, list) or (tags and not m["valid"]):
        return None
    out, seen = [], set()
    for t in tags:
        if (not isinstance(t, dict) or not _int(t.get("id")) or t["id"] in seen or t.get("family") != TAG_FAMILY
                or not all(_num(t.get(k)) for k in ("x", "y", "yaw", "sigma_xy", "sigma_yaw"))
                or max(abs(t["x"]), abs(t["y"])) > MAX_TAG_M or abs(t["yaw"]) > MAX_ANGLE
                or not 0 < t["sigma_xy"] <= MAX_TAG_M or not 0 < t["sigma_yaw"] <= MAX_ANGLE):
            return None
        seen.add(t["id"])
        out.append(TagObservation(t["id"], float(t["x"]), float(t["y"]), float(t["yaw"]), float(t["sigma_xy"]), float(t["sigma_yaw"]),
                                  m["mock"]))
    return out


def parse_door(m: dict) -> DoorObs | None:
    nums = {k: m.get(k) for k in ("open_above_m", "top_m")}
    if any(v is not None and not (_num(v) and 0 <= v <= MAX_HEIGHT_M) for v in nums.values()):
        return None
    if m["valid"] is all(v is None for v in nums.values()):  # 有效的至少要有一個數字；無效的不能有數字
        return None
    return DoorObs(m["valid"], _reason(m), *(None if v is None else float(v) for v in nums.values()), m["mock"])


class LookLink:
    """`send(dict)`、`recv() -> list[bytes]` 由 `open_link` 接到 UDP；測試直接給函式。"""

    def __init__(self, send, recv, *, tags: bool = True, door: bool = False, accept_mock: bool = False):
        self.send, self.recv, self.want_tags, self.want_door, self.accept_mock = send, recv, tags, door, accept_mock
        self.req: int | None = None
        self._now: dict | None = None  # 正在要的那一次：{kind, mission_id, t0, sent_t, ids}
        self._last: tuple[float, int] | None = None
        self._used_mission = self._used_stop = 0.0
        self._stop_at: float | None = None
        #: 上一次 `poll` 收到幾張有效的找標籤影像（有沒有標籤都算）
        self.tag_views = 0
        self.stats = {"looks": 0, "sent": 0, "send_errors": 0, "received": 0, "dropped": {}, "invalid": {}, "mock": False}

    # ---------------------------------------------------------------- 送
    def allowed(self, travel_m: float) -> bool:
        """還夠不夠再看一次。`travel_m`：這個任務走過的距離；離上次看的地方 20 cm 以上才算新的一次停車。"""
        if self._stop_at is not None and abs(travel_m - self._stop_at) >= NEW_STOP_M:
            self._used_stop, self._stop_at = 0.0, None
        return self._used_stop + LOOK_S <= MAX_STOP_S and self._used_mission + LOOK_S <= MAX_MISSION_S

    def request(self, want: dict | None, mission_id: str | None, now: float, travel_m: float = 0.0) -> None:
        """每拍呼叫。`want`：`{"tags": [...]}`、`{"door": {...}}` 或 None（沒有要看）。"""
        kind = None if want is None else next(iter(want))
        if kind is None or mission_id is None or not want[kind] or not (self.want_tags if kind == "tags" else self.want_door):
            self.stop(now)
            return
        cur = self._now
        if cur is not None and (cur["kind"], cur["mission_id"]) != (kind, mission_id):
            self.stop(now)
            cur = None
        if cur is None:
            self.allowed(travel_m)  # 換了地方就重新算這次停車的時間
            self._stop_at = travel_m if self._stop_at is None else self._stop_at
            self.req = max(0, int(now)) if self.req is None else self.req + 1
            self._last = None
            cur = self._now = {"kind": kind, "mission_id": mission_id, "t0": now, "sent_t": -math.inf,
                               "ids": {t["id"] for t in want["tags"]} if kind == "tags" else set()}
            self.stats["looks"] += 1
        if now - cur["sent_t"] >= SEND_EVERY_S - 1e-6:
            cur["sent_t"] = now
            self._send({"type": "tag_look" if kind == "tags" else "door_look", "v": VERSION, "mission_id": mission_id, "req": self.req,
                        "active": True, "ttl_s": TTL_S, **want})

    def stop(self, now: float) -> None:
        """看完了：馬上讓感知端結束，不等 1 s 過期。沒有在看就什麼都不做。"""
        cur, self._now = self._now, None
        if cur is None:
            return
        self._used_stop += now - cur["t0"]
        self._used_mission += now - cur["t0"]
        self._send({"type": "tag_look" if cur["kind"] == "tags" else "door_look", "v": VERSION, "mission_id": cur["mission_id"],
                    "req": self.req, "active": False})

    def _send(self, m: dict) -> None:
        try:
            self.send(m)
            self.stats["sent"] += 1
        except OSError:  # 送不出去＝沒有觀測，導航照逾時處理
            self.stats["send_errors"] += 1

    # ---------------------------------------------------------------- 收
    def poll(self, now: float) -> tuple[list[TagObservation], list[DoorObs]]:
        """讀完所有封包：這一次請求的（標籤觀測, 門口判斷）。沒有在看的時候讀掉、不用。"""
        tags: list[TagObservation] = []
        doors: list[DoorObs] = []
        self.tag_views = 0
        for data in self.recv():
            try:
                m = json.loads(data.decode("utf-8"))
            except (ValueError, OverflowError, RecursionError):
                m = None
            why = self._take(m, now, tags, doors)
            if why is None:
                self.stats["received"] += 1
            else:
                self.stats["dropped"][why] = self.stats["dropped"].get(why, 0) + 1
        return tags, doors

    def _take(self, m, now: float, tags: list, doors: list) -> str | None:
        """合格就放進清單、回 None；不合格回丟掉的原因。"""
        cur = self._now
        if not _envelope(m):
            return "bad"
        if cur is None or m["req"] != self.req or m["mission_id"] != cur["mission_id"]:
            return "old_req"
        if m.get("type") != ("tag_observations" if cur["kind"] == "tags" else "door_view"):
            return "bad"
        t = float(m["t_capture"])
        if not cur["t0"] - 0.001 <= t <= now + 0.05:  # 送來的時間只到毫秒； 開始看之前拍的、或時鐘對不上的
            return "time"
        if self._last is not None and (t, m["seq"]) <= self._last:
            return "older"
        got = parse_tags(m) if cur["kind"] == "tags" else parse_door(m)
        if got is None:
            return "bad"
        if m["mock"]:
            self.stats["mock"] = True
            if not self.accept_mock:
                return "mock"
        self._last = (t, m["seq"])
        if not m["valid"]:
            why = _reason(m)
            self.stats["invalid"][why] = self.stats["invalid"].get(why, 0) + 1
        if cur["kind"] == "tags":
            self.tag_views += m["valid"]
            tags += [o for o in got if o.tag_id in cur["ids"]]  # 沒問的編號不用
        else:
            doors.append(got)
        return None

    def close(self) -> None:
        for f in (self.send, self.recv):
            c = getattr(f, "close", None)
            if c is not None:
                c()


def open_link(*, tags: bool, door: bool, accept_mock: bool, request_port: int = REQUEST_PORT, obs_port: int = OBS_PORT) -> LookLink:
    """綁本機 UDP。埠被佔用時丟 OSError，由呼叫端決定（`tapgo` 不出發）。"""
    rx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        rx.setblocking(False)
        rx.bind((HOST, obs_port))
        tx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    except OSError:
        rx.close()
        raise
    tx.setblocking(False)

    def send(m: dict) -> None:
        tx.sendto(json.dumps(m, separators=(",", ":")).encode(), (HOST, request_port))

    def recv(max_packets: int = 50) -> list[bytes]:
        out: list[bytes] = []
        while len(out) < max_packets:
            try:
                out.append(rx.recv(65536))
            except OSError:
                break
        return out

    send.close, recv.close = tx.close, rx.close  # type: ignore[attr-defined]
    return LookLink(send, recv, tags=tags, door=door, accept_mock=accept_mock)
