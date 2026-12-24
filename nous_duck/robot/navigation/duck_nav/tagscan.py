"""停車、抬頭、找標籤、修正位置、再低頭走（ADR-0037）。預設關（`NavConfig.tag_localization`）。

只有純里程模式（履帶第一階段）用。流程沿用現有規則：移動時低頭看路、停下才抬頭；找不到就照原樣繼續用里程走，
直到不確定度超過「未定位」門檻，停車、任務失敗（`lost`／`dead_reckoning_limit`）。

1. 位置不確定度超過 `tag_soft_sigma_m`，而且照地圖算，原地轉一個方向、抬頭就看得到某張標籤 → 停車。看不到任何標籤就不停。
2. 原地轉到正對那張標籤（頭低著）→ 停穩 → 抬頭（執行器放開看路，duckd 抬到對話姿勢）→ 收觀測。
3. 同一張標籤要收到 `tag_min_obs` 筆、彼此一致，取中位數**融合一次**。同一個位置的連續幾張影像錯得一樣，
   一張一張融合會讓濾波器過度自信。另外加上「標籤貼的位置量得不準」的誤差（`tag_map_sigma_*`）。
4. 還不夠準就看下一張（最多 `tag_max_views` 個方向），然後低頭、重新規劃、繼續走。
5. 觀測和估計的位置差太多（馬氏距離超過閘門）就不採用。整輪看到的標籤**全部**對不上：不知道是標籤錯還是位置錯，
   停車、任務失敗（`lost`，`data.cause = "tag_mismatch"`），不猜。
6. 一個方向**真的看了**（收到 `tag_min_obs` 張以上有效影像）卻一張標籤都沒有：原本要在那個方向看的標籤當成不在，這趟不再為它們停車
   （`gone`）；其他標籤照樣找。每找一次要原地轉，航向誤差變大，一直為不在的標籤停車會比不找還差。頭被擋下、在動、姿勢不對、太暗、
   沒有回覆都是「沒看成」，不算。不做「一次沒看到就整趟不找」：模擬裡後面的站看得到時會差很多（ADR-0037）。
"""

from __future__ import annotations

import math
from statistics import median

from .geometry import Pose2D, wrap
from .tagview import HEAD_UP_DEG, HeadCam, facing, map_boxes, tag_sight
from .types import TagObservation

#: 差不到這個角度的標籤算同一個方向，在同一個畫面裡一起看（rad）
SAME_VIEW = math.radians(20)


def plan_views(duck_map, pose: Pose2D, cam: HeadCam, max_range_m: float, margin_px: float = 40.0) -> list[tuple[int, float]]:
    """在 `pose` 原地轉、抬頭，看得到哪些標籤：[(標籤 id, 要轉到的航向)]，近的、正的優先。"""
    boxes = map_boxes(duck_map)
    out = []
    for tag in duck_map.tags.values():
        yaw = facing(pose, tag)
        s = tag_sight(tag, Pose2D(pose.x, pose.y, yaw), HEAD_UP_DEG, cam, boxes, margin_px)
        if s.ok and s.range_m <= max_range_m:
            out.append((s.range_m / max(math.cos(math.radians(s.view_deg)), 0.2), tag.id, yaw))
    return [(tid, yaw) for _, tid, yaw in sorted(out)]


def combine(obs: list[TagObservation], min_obs: int, spread_m: float, map_sigma_m: float, map_sigma_yaw: float,
            range_frac: float) -> TagObservation | None:
    """同一張標籤的多筆觀測 → 一筆（中位數）。筆數不夠、或一半以上離中位數超過 `spread_m`，回 None。"""
    if len(obs) < min_obs:
        return None
    x, y = median(o.x for o in obs), median(o.y for o in obs)
    near = [o for o in obs if math.hypot(o.x - x, o.y - y) <= spread_m]
    if len(near) < min_obs or 2 * len(near) <= len(obs):
        return None
    ref = near[0].yaw
    yaw = wrap(ref + median(wrap(o.yaw - ref) for o in near))
    sxy = math.sqrt(median(o.sigma_xy for o in near) ** 2 + map_sigma_m**2 + (range_frac * math.hypot(x, y)) ** 2)
    syaw = math.hypot(median(o.sigma_yaw for o in near), map_sigma_yaw)
    return TagObservation(near[0].tag_id, x, y, yaw, sxy, syaw, any(o.mock for o in near))


class TagScan:
    """一輪找標籤的狀態機。`step` 每拍呼叫，回傳 (轉速指令, 結束了沒)。"""

    def __init__(self, views: list[tuple[int, float]], t: float, sigma0: float):
        self.views, self.stage, self.t0 = views, "settle", t
        self.sigma0 = sigma0
        self.looked = 0
        self.head: float | None = None  # 現在這個方向（航向）
        self.obs: dict[int, list[TagObservation]] = {}
        self.first_obs_t: float | None = None
        self.used: list[int] = []
        self.rejected: list[int] = []
        self.valid_views = 0  # 這個方向收到幾張有效影像
        self.planned = list(views)
        self.gone: list[int] = []  # 真的看了、確定不在的標籤

    @property
    def head_up(self) -> bool:
        return self.stage == "look"

    def _go(self, stage: str, t: float) -> None:
        self.stage, self.t0 = stage, t

    def _next_view(self, loc, cfg, t: float, look_ok: bool | None = None) -> bool:
        """挑下一個方向：跳過已經看過的方向附近（同一個抬頭畫面裡的標籤已經一起收了）。"""
        if look_ok is False:  # 感知端的時間上限快到了：再看也不會有回覆
            return False
        if self.looked >= cfg.tag_max_views or (self.used and loc.pos_sigma <= cfg.tag_target_sigma_m):
            return False
        while self.views:
            _, yaw = self.views.pop(0)
            if self.head is None or abs(wrap(yaw - self.head)) > SAME_VIEW:
                self.head = yaw
                self.looked += 1
                self._go("turn", t)
                return True
        return False

    def step(self, nav, frame) -> tuple[float, bool]:
        cfg, loc, t = nav.cfg, nav.loc, nav.t
        el = t - self.t0
        still = frame.stepping is not True
        if self.stage == "settle":
            if (still and el > 0.5) or el > 2.0:
                if not self._next_view(loc, cfg, t, frame.look_ok):
                    return 0.0, True
        elif self.stage == "turn":
            e = wrap(self.head - loc.pose.yaw)
            if abs(e) <= cfg.tag_turn_tol or el > 25.0:
                self._go("turn_settle", t)
            else:
                return math.copysign(nav.gait.TURN_CMD if abs(e) > 0.6 else nav.gait.TURN_CMD_FINE, e), False
        elif self.stage == "turn_settle":
            if (still and el > 0.5) or el > 2.0:
                self.obs, self.first_obs_t, self.valid_views = {}, None, 0
                self._go("look", t)
        elif self.stage == "look":
            if still:  # 車還在動的影像不用
                self.valid_views += frame.tag_views or 0
                for o in frame.tags:
                    if o.tag_id in nav.map.tags:
                        self.obs.setdefault(o.tag_id, []).append(o)
                        self.first_obs_t = t if self.first_obs_t is None else self.first_obs_t
            if (self.first_obs_t is not None and t - self.first_obs_t >= cfg.tag_hold_s) or el > cfg.tag_look_timeout_s:
                if not self.obs and self.valid_views >= cfg.tag_min_obs:
                    self.gone += [i for i, yaw in self.planned if abs(wrap(yaw - self.head)) <= SAME_VIEW and i not in self.gone]
                self._fuse(loc, cfg)
                self._go("lower", t)
        elif self.stage == "lower":
            # 移動（含原地轉）前先低頭；頭不能用或讀不到時最多等 tag_lower_s，之後照現有規則走
            if frame.head_down is True or el > cfg.tag_lower_s:
                if not self._next_view(loc, cfg, t, frame.look_ok):
                    return 0.0, True
        return 0.0, False

    def _fuse(self, loc, cfg) -> None:
        for tid, obs in sorted(self.obs.items()):
            o = combine(obs, cfg.tag_min_obs, cfg.tag_spread_m, cfg.tag_map_sigma_m, cfg.tag_map_sigma_yaw, cfg.tag_range_frac)
            if o is None:
                continue
            (self.used if loc.fuse(o) else self.rejected).append(tid)
