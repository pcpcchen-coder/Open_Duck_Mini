"""前方鏡頭的障礙資料：接收、過期判斷、近車圖層（ADR-0029 §2.5、§8）。

- 感知（D 線）每個深度結果用 UDP 送一包 `front_obstacles` JSON 到 `127.0.0.1:8796`（§8.1、§8.2）。
- 導航只在任務期間收（執行器打開 `--front-camera` 才綁埠）；沒打開就完全不用這個模組，行為和第一階段一樣。
- 這裡只做「拿到最新、沒過期的一包」與「記住看過的點」，停不停、繞不繞由 navigator 決定。

不 import 感知套件（它要 numpy／OpenCV，導航的 venv 沒有）：欄位檢查在這裡照 §8.2 再寫一份最小的，
測試裡拿 D 線的 `check_message` 對同一份樣本交叉比對。
"""

from __future__ import annotations

import json
import math
import socket
from dataclasses import dataclass, field

from .geometry import Pose2D, to_body, to_map

PORT = 8796
MESSAGE_TYPE = "front_obstacles"
MESSAGE_VERSION = 1
#: 收到時 `now − t_capture` 超過這個，或這麼久沒收到新的，就當成看不清楚（§8.3）
MAX_AGE_S = 0.3
#: 感知沒在送時的原因代號（導航自己的；感知的 `reason` 原樣帶出）
STALE = "stale"


@dataclass(frozen=True)
class FrontObs:
    """一包已檢查過的前方障礙資料（機身座標，m）。"""

    seq: int
    t_capture: float
    valid: bool
    reason: str
    points: tuple[tuple[float, float], ...] = ()
    #: 和 points 一一對應：bump／hole；沒給時全部當成 bump（§8.2）
    src: tuple[str, ...] = ()
    #: 停車走廊裡真的看過的範圍 {x_min, x_max, half_w}；invalid 時 None
    coverage: dict | None = None
    #: 給繞路用的看過範圍 [[x, y_right, y_left], ...]；沒給或 invalid 時 None
    seen: tuple[tuple[float, float, float], ...] | None = None
    head: dict | None = None
    mock: bool = False


def _num(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def parse_message(m) -> FrontObs | None:
    """檢查一包 `front_obstacles`，合格回 FrontObs，不合格回 None（整包丟掉；寧可當成沒收到而停，也不猜）。"""
    if not isinstance(m, dict) or m.get("type") != MESSAGE_TYPE or m.get("v") != MESSAGE_VERSION or m.get("frame") != "base":
        return None
    seq, t, valid, reason = m.get("seq"), m.get("t_capture"), m.get("valid"), m.get("reason")
    if not (isinstance(seq, int) and not isinstance(seq, bool)) or not _num(t) or not isinstance(valid, bool) or not isinstance(reason, str):
        return None
    pts = m.get("points")
    if not isinstance(pts, list) or not all(isinstance(p, list) and len(p) == 2 and all(_num(v) for v in p) for p in pts):
        return None
    src = m.get("point_src")
    if src is None:
        src = ["bump"] * len(pts)
    elif not (isinstance(src, list) and len(src) == len(pts) and all(s in ("bump", "hole") for s in src)):
        return None
    head = m.get("head")
    if head is not None and not isinstance(head, dict):
        return None
    if not valid:
        # 看不清楚：不能拿任何點或範圍來用（§8.2：points 空、coverage／seen null）
        return FrontObs(seq, float(t), False, reason, head=head, mock=bool(m.get("mock")))
    cov = m.get("coverage")
    if cov is not None:
        if not (isinstance(cov, dict) and all(_num(cov.get(k)) for k in ("x_min", "x_max", "half_w"))):
            return None
        cov = {k: float(cov[k]) for k in ("x_min", "x_max", "half_w")}
    seen = m.get("seen")
    if seen is not None:
        if not (isinstance(seen, list) and all(isinstance(s, list) and len(s) == 3 and all(_num(v) for v in s)
                                               and s[1] <= 0.0 <= s[2] for s in seen)):
            return None
        xs = [s[0] for s in seen]
        if xs != sorted(xs):
            return None
        seen = tuple((float(a), float(b), float(c)) for a, b, c in seen)
    return FrontObs(seq, float(t), True, reason, tuple((float(x), float(y)) for x, y in pts), tuple(src), cov, seen, head,
                    bool(m.get("mock")))


class FrontLatest:
    """留最新的一包，判斷過期（§8.1、§8.3）。

    「最新」先比拍攝時間 `t_capture`，一樣再比 `seq`：`seq` 倒退、拍攝時間也沒有比較新的丟掉；
    `seq` 倒退但拍攝時間較新（感知重啟，`seq` 從頭算）照收，不然重啟後會一直當成過期。
    """

    def __init__(self, max_age_s: float = MAX_AGE_S):
        self.max_age_s = max_age_s
        self.latest: FrontObs | None = None
        self.rx_t: float | None = None
        self.received = 0
        self.rejected = 0

    def offer(self, obs: FrontObs | None, now: float) -> None:
        if obs is None:
            self.rejected += 1
            return
        cur = self.latest
        if cur is not None and (obs.t_capture, obs.seq) <= (cur.t_capture, cur.seq):
            self.rejected += 1
            return
        self.latest, self.rx_t = obs, now
        self.received += 1

    def current(self, now: float) -> FrontObs | None:
        """沒過期的最新一包；過期、還沒收到都回 None。沒過期前每一拍都沿用同一包（鏡頭比導航慢）。"""
        o = self.latest
        if o is None or self.rx_t is None:
            return None
        if now - o.t_capture > self.max_age_s or now - self.rx_t > self.max_age_s:
            return None
        return o


class FrontReceiver(FrontLatest):
    """綁 `127.0.0.1:8796` 的非阻塞 UDP。每拍 `poll(now)` 讀完所有封包。"""

    def __init__(self, host: str = "127.0.0.1", port: int = PORT, max_age_s: float = MAX_AGE_S):
        super().__init__(max_age_s)
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.setblocking(False)
        self.sock.bind((host, port))

    def poll(self, now: float) -> FrontObs | None:
        while True:
            try:
                data = self.sock.recv(65536)
            except (BlockingIOError, InterruptedError):
                break
            except OSError:
                break
            try:
                obs = parse_message(json.loads(data.decode("utf-8")))
            except (UnicodeDecodeError, ValueError):
                obs = None
            self.offer(obs, now)
        return self.current(now)

    def close(self) -> None:
        self.sock.close()


@dataclass
class NearPoint:
    x: float  # 任務（地圖）座標，m
    y: float
    t: float  # 最後一次看到的時間
    src: str = "bump"


@dataclass
class SeenLayer:
    """繞路用的「看過是地面」記憶（§8.2 的 `seen`；ADR-0029 §8.7；數值暫定）。

    記在規劃柵格的格子（地圖座標），和近車圖層一樣用當下的估計位姿換算、記 90 s、離車 2 m 就丟。
    同一包裡有障礙點落在的格子不算地面。`seen` 是 null（舊版感知）時什麼都不記。
    """

    ttl_s: float = 90.0
    drop_m: float = 2.0
    free: dict[tuple[int, int], tuple[float, float, float]] = field(default_factory=dict)  # cell → (t, x, y)

    def observe(self, obs: FrontObs, pose: Pose2D, now: float, grid) -> set[tuple[int, int]]:
        """記下這一包看到是地面的格子，回傳新加的格子。"""
        if obs.seen is None:
            return set()
        new: set[tuple[int, int]] = set()
        step = grid.resolution / 2
        for x, yr, yl in obs.seen:
            n = max(1, int(math.ceil((yl - yr) / step)))
            for bx in (x + 0.0125, x + 0.0375):
                for i in range(n + 1):
                    mx, my = to_map(pose, bx, yr + (yl - yr) * i / n)
                    k = grid.cell(mx, my)
                    if not grid.inside(*k):
                        continue
                    if k not in self.free:
                        new.add(k)
                    self.free[k] = (now, mx, my)
        for bx, by in obs.points:
            k = grid.cell(*to_map(pose, bx, by))
            self.free.pop(k, None)
            new.discard(k)
        return new

    def prune(self, now: float, pose: Pose2D) -> None:
        dead = [k for k, (t, x, y) in self.free.items() if now - t > self.ttl_s or math.hypot(x - pose.x, y - pose.y) > self.drop_m]
        for k in dead:
            del self.free[k]

    def clear(self) -> None:
        self.free.clear()

    def __contains__(self, k) -> bool:
        return k in self.free


@dataclass
class NearLayer:
    """近車圖層（§2.5、§8.7 第 2 點；數值暫定）。

    鏡頭來的點用當下的估計位姿轉成地圖座標記住，不受「定位夠準才放」的限制：規劃也從同一個估計位姿出發，
    點和車的相對誤差只來自這段短時間的里程。
    """

    take_m: float = 1.2  # 只收看到當下離機身原點這麼近的點
    drop_m: float = 2.0  # 離車超過就丟
    ttl_s: float = 90.0
    cell_m: float = 0.03  # 同一格只留一點
    pts: dict[tuple[int, int], NearPoint] = field(default_factory=dict)

    def _key(self, x: float, y: float) -> tuple[int, int]:
        return (math.floor(x / self.cell_m), math.floor(y / self.cell_m))

    def prune(self, now: float, pose: Pose2D) -> None:
        dead = [k for k, p in self.pts.items() if now - p.t > self.ttl_s or math.hypot(p.x - pose.x, p.y - pose.y) > self.drop_m]
        for k in dead:
            del self.pts[k]

    def observe(self, obs: FrontObs, pose: Pose2D, now: float) -> None:
        """一包 valid 的資料：先清掉這次真的看過、而且是空的地方，再記下這次看到的點。"""
        cov = obs.coverage
        if cov is not None and cov["x_max"] > cov["x_min"]:
            for k, p in list(self.pts.items()):
                bx, by = to_body(pose, p.x, p.y)
                if cov["x_min"] <= bx <= cov["x_max"] and abs(by) <= cov["half_w"]:
                    del self.pts[k]
        for (bx, by), s in zip(obs.points, obs.src):
            if math.hypot(bx, by) > self.take_m:
                continue
            x, y = to_map(pose, bx, by)
            k = self._key(x, y)
            old = self.pts.get(k)
            # bump 比 hole 確定：同一格有看過 bump 就保留 bump
            self.pts[k] = NearPoint(x, y, now, "bump" if s == "bump" or (old is not None and old.src == "bump") else "hole")

    def body_points(self, pose: Pose2D) -> list[tuple[float, float]]:
        return [to_body(pose, p.x, p.y) for p in self.pts.values()]

    def clear(self) -> None:
        self.pts.clear()

    def __len__(self) -> int:
        return len(self.pts)
