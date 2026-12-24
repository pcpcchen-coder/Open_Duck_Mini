"""「最近有沒有看到臉、在鴨子的哪一邊」（ADR-0036 階段 1b）：方位換算與防抖。純邏輯，不碰鏡頭、檔案或網路。

**`seen` 的意思只有這樣**：

- `True`：鏡頭最近看到臉。可能是電視或照片裡的臉；不知道是誰。
- `False`：鏡頭正常在看，一段時間沒看到臉。背對、側臉、太遠、太暗、在畫面外都會這樣，**不能解讀成周圍沒有人**。
- `None`：不知道，原因在 `why`。

防抖（數字是建議起點，**沒有用真人量過**）：

- 變 True：`confirm_window_s` 內有 `confirm_hits` 次偵測看到臉，而且位置差在 `match_deg` 內。
- 變 False：頭沒在轉、連續看了 `miss_s` 都沒看到。只累計真的有在看的時間；中間斷掉的時間不算。
- 變 None：超過 `stale_s` 沒有可用的偵測，或服務說現在不看（隱私、任務中等）。

方位以**鴨子身體**為準（`head_yaw` 正＝鴨子自己的左邊，0＝身體正前方，和 `app.duck.look` 相同）。鏡頭在頭上，所以要用頭的
讀回角度換算；讀不到就回 `bearing: None`，不猜。內參是名目值、未校準，只分左、中、右。側傾（`head_roll`）沒有修正。
"""

from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass

VERSION = 1
KIND = "face_state"
BEARINGS = ("left", "center", "right")
#: 鏡頭現在的狀態（給 duckd 照實回報 `capabilities.camera`；`why` 是開放字串，不能拿來推）。
CAMERA = (
    "on",  # 正開著，包括給前方障礙偵測用
    "off",  # 有鏡頭，但因為設定、休息時段、眼睛沒在顯示等原因關著
    "missing",  # 沒接、開不起來或掉線
    "busy",  # 手動工具借用中
)
#: `seen` 是 None 時的原因。協定上是開放字串：以後可以再加，接收端不認得就當「原因不明」。
WHY = (
    "privacy",  # 隱私設定不准，或讀不到隱私設定
    "eyes_down",  # 眼睛沒在顯示，不准開鏡頭
    "ring_not_shown",  # 眼睛沒畫出「鏡頭開著」的青色環，鏡頭關掉了
    "busy",  # 手動工具借用鏡頭中
    "mission",  # 導航任務中，鏡頭給前方障礙偵測用
    "resting",  # 休息時段
    "no_status",  # 讀不到 duckd 的狀態（不知道是不是休息時段）
    "no_camera",  # 鏡頭沒接、開不起來或掉線
    "no_model",  # 沒有人臉偵測的模型檔
    "starting",  # 剛開始看，還沒看夠久
    "head_moving",  # 頭在轉，暫時不判斷
    "stale",  # 太久沒有新的偵測
)


@dataclass(frozen=True)
class FaceStateConfig:
    confirm_hits: int = 3
    confirm_window_s: float = 1.0
    match_deg: float = 10.0
    miss_s: float = 10.0
    #: 相鄰兩次偵測隔超過這麼久，中間就不算「有在看」。
    max_gap_s: float = 0.5
    stale_s: float = 3.0
    center_deg: float = 15.0
    #: 換邊要多超過這麼多才切，避免在邊界來回跳。
    hysteresis_deg: float = 5.0
    #: 頭轉得比這快就不判斷（未校準；東張西望最快約 13°/s）。
    moving_deg_s: float = 5.0
    #: 頭的讀回時間和拍攝時間最多差多少（和 front_service 相同）。
    head_max_age_s: float = 0.3


@dataclass(frozen=True)
class HeadPose:
    """duckd 讀回的頭角度（度）。`pitch_deg` 是 neck_pitch + head_pitch，正＝抬頭；`yaw_deg` 正＝往鴨子的左。"""

    yaw_deg: float
    pitch_deg: float
    t: float  # 讀回時間（和拍攝時間同一個時鐘）


@dataclass(frozen=True)
class FaceState:
    seen: bool | None
    bearing: str | None
    age_ms: int | None
    why: str | None
    mock: bool

    def key(self) -> tuple:
        """有沒有變（`age_ms` 一直在變，不算）。"""
        return self.seen, self.bearing, self.why, self.mock


def head_pose_from_status(status: dict | None) -> HeadPose | None:
    """duckd `status` → 頭角度；少任何一個角度或沒有讀回時間就是 None（不當成 0）。"""
    head = status.get("head") if isinstance(status, dict) and status.get("ok") else None
    if not isinstance(head, dict) or not isinstance(head.get("actual_deg"), dict):
        return None
    a = head["actual_deg"]
    vals = [a.get("neck_pitch"), a.get("head_pitch"), a.get("head_yaw"), head.get("actual_t")]
    if not all(isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) for v in vals):
        return None
    return HeadPose(yaw_deg=float(vals[2]), pitch_deg=float(vals[0]) + float(vals[1]), t=float(vals[3]))


def body_yaw(cam_yaw: float, cam_pitch: float, head: HeadPose) -> float:
    """鏡頭座標的方位（rad，左正、上正）→ 相對身體正前方的水平方位（rad，左正）。

    頭的關節順序是先俯仰、再左右轉（`robot.xml`），所以轉頭的軸跟著俯仰一起傾斜：先在轉頭的平面上加角度，再轉回身體。
    """
    a = cam_yaw + math.radians(head.yaw_deg)
    p = math.radians(head.pitch_deg)
    x, y, z = math.cos(cam_pitch) * math.cos(a), math.cos(cam_pitch) * math.sin(a), math.sin(cam_pitch)
    return math.atan2(y, math.cos(p) * x - math.sin(p) * z)


def classify(yaw_rad: float, current: str | None, cfg: FaceStateConfig) -> str:
    d = math.degrees(yaw_rad)
    left = right = cfg.center_deg
    if current == "center":
        left = right = cfg.center_deg + cfg.hysteresis_deg
    elif current == "left":
        left = cfg.center_deg - cfg.hysteresis_deg
    elif current == "right":
        right = cfg.center_deg - cfg.hysteresis_deg
    return "left" if d > left else "right" if d < -right else "center"


@dataclass(frozen=True)
class _Face:
    yaw: float  # 鏡頭座標
    pitch: float
    width_px: float
    body: float | None

    def near(self, other: "_Face", tol: float) -> bool:
        if self.body is not None and other.body is not None:
            return abs(math.remainder(self.body - other.body, math.tau)) <= tol
        return math.hypot(self.yaw - other.yaw, self.pitch - other.pitch) <= tol


class FaceStateTracker:
    """一次偵測呼叫一次 `update()`；要送的時候呼叫 `state(now)`。"""

    def __init__(self, cfg: FaceStateConfig | None = None) -> None:
        self.cfg = cfg or FaceStateConfig()
        self.reset(None)

    def reset(self, now: float | None) -> None:
        """重新開始看（鏡頭剛開、或中間不准看過）：之前的結果全部不算。"""
        self._seen: bool | None = None
        self._bearing: str | None = None
        self._frames: deque[tuple[float, tuple[_Face, ...]]] = deque()
        self._watched_s = 0.0  # 連續沒看到臉、而且真的有在看的時間
        self._last_ok: float | None = None
        self._prev_head: HeadPose | None = None
        self._moving = False
        self._started = now
        self._mock = False

    def _head_moving(self, head: HeadPose | None) -> bool:
        """用相鄰兩次讀回算頭轉多快。讀不到角度時沒辦法判斷，當成沒在轉（方位會是 None）。"""
        prev = self._prev_head
        if head is None:
            self._prev_head = None
            return False
        if prev is None:
            self._prev_head = head
            return False
        dt = head.t - prev.t
        if dt <= 0:  # 同一筆讀回：沿用上一次的判斷
            return self._moving
        self._prev_head = head
        return max(abs(head.yaw_deg - prev.yaw_deg), abs(head.pitch_deg - prev.pitch_deg)) / dt > self.cfg.moving_deg_s

    def update(self, t: float, faces: list[tuple[float, float, float]], head: HeadPose | None, mock: bool = False) -> None:
        """`t`＝拍攝時間；`faces`＝每張臉的（鏡頭方位 yaw、pitch（rad）、寬度 px）。"""
        cfg = self.cfg
        self._mock = mock
        if head is not None and abs(t - head.t) > cfg.head_max_age_s:
            head = None
        self._moving = self._head_moving(head)
        if self._moving:
            self._frames.clear()  # 轉動前後的位置不能混在一起比
            return
        gap = None if self._last_ok is None else t - self._last_ok
        self._last_ok = t
        found = tuple(_Face(y, p, w, None if head is None else body_yaw(y, p, head)) for y, p, w in faces)
        self._frames.append((t, found))
        while self._frames and t - self._frames[0][0] >= cfg.confirm_window_s:
            self._frames.popleft()
        if not found:
            if gap is not None and 0 < gap <= cfg.max_gap_s:
                self._watched_s += gap
            if self._watched_s >= cfg.miss_s - 1e-6:
                self._seen, self._bearing = False, None
            return
        self._watched_s = 0.0
        tol = math.radians(cfg.match_deg)
        sure = [f for f in found if sum(any(f.near(g, tol) for g in fs) for _, fs in self._frames) >= cfg.confirm_hits]
        if not sure:
            return
        best = max(sure, key=lambda f: f.width_px)  # 有好幾張臉時用最大（多半最近）的那張
        self._seen = True
        self._bearing = None if best.body is None else classify(best.body, self._bearing, cfg)

    def state(self, now: float) -> FaceState:
        cfg = self.cfg
        since = self._last_ok if self._last_ok is not None else self._started
        age = None if self._last_ok is None else max(0, int(round((now - self._last_ok) * 1000)))
        if since is None or now - since > cfg.stale_s:
            self._seen = self._bearing = None  # 恢復之後要重新確認
            self._watched_s = 0.0
            self._frames.clear()
            return FaceState(None, None, age, "head_moving" if self._moving else "stale", self._mock)
        if self._seen is None:
            return FaceState(None, None, age, "head_moving" if self._moving else "starting", self._mock)
        return FaceState(self._seen, self._bearing if self._seen else None, age, None, self._mock)


def unknown(why: str) -> FaceState:
    """現在不看：`seen` 一律 None，不能送 False。"""
    if why not in WHY:
        raise ValueError(f"不認得的原因 {why!r}")
    return FaceState(None, None, None, why, False)


def face_state_message(s: FaceState, t_ms: int, camera: str) -> dict:
    """給 duckd 的訊息。`distance` 在雙目校正前固定 None。只有結果，沒有影像、特徵或身分。"""
    return {"v": VERSION, "kind": KIND, "seen": s.seen, "bearing": s.bearing, "distance": None,
            "age_ms": s.age_ms, "why": s.why, "camera": camera, "t_ms": int(t_ms), "mock": s.mock}


def check_message(m: object) -> str | None:
    """格式檢查（測試與接收端共用）；合格回 None，不合格回原因。

    不認得的多餘欄位不算錯（接收端忽略它），這樣以後加欄位時，先更新的一邊不會被另一邊整則拒收。
    """
    keys = {"v", "kind", "seen", "bearing", "distance", "age_ms", "why", "camera", "t_ms", "mock"}
    if not isinstance(m, dict) or not keys <= set(m):
        return "少了欄位"
    if m["v"] != VERSION or m["kind"] != KIND:
        return "版本或種類不符"
    if not (m["seen"] is None or isinstance(m["seen"], bool)):
        return "seen 只能是 true、false、null"
    if m["bearing"] is not None and (m["seen"] is not True or m["bearing"] not in BEARINGS):
        return "bearing 只有看到臉時才有，而且只能是 left／center／right"
    if m["distance"] is not None:
        return "distance 現在只能是 null"
    if (m["seen"] is None) != isinstance(m["why"], str):
        return "seen 是 null 時一定要有 why，其他時候不能有"
    if m["age_ms"] is not None and (isinstance(m["age_ms"], bool) or not isinstance(m["age_ms"], int) or m["age_ms"] < 0):
        return "age_ms 要是 0 以上的整數或 null"
    if m["seen"] is not None and m["age_ms"] is None:
        return "有結果時一定要有 age_ms"
    if m["camera"] not in CAMERA:
        return "camera 只能是 on／off／missing／busy"
    if m["seen"] is not None and m["camera"] != "on":
        return "鏡頭沒開就不能有結果"
    if isinstance(m["t_ms"], bool) or not isinstance(m["t_ms"], int) or not isinstance(m["mock"], bool):
        return "t_ms 或 mock 型別不對"
    return None
