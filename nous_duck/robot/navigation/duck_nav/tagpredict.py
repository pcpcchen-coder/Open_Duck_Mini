"""出發前檢查算進路上的標籤（ADR-0037 §6）：沿規劃的路推算不確定度，照地圖看得到標籤的地方就當成修正一次。純計算，不送指令。

只給回充電座用。只算里程就過得了的不會走到這裡；過不了時，下面三個都成立才放行（`judge`）：

1. 全程的不確定度都低於上限。
2. 路上任何一張標籤沒看到（掉了、被擋、認不出來），還是低於上限。充電座上的標籤整組算一張。
3. 上一段路真的靠標籤修正成功過（位姿檔的 `tag_seen`）：標籤、鏡頭、感知端剛才是好的。

沒算進去的（放行不等於一定回得到）：照地圖的幾何看得到就當成認得出來，沒算失焦、反光、太暗、有人擋住；沒算打滑、繞開障礙
多走的路。第 2 條只保證少一張（組）標籤還過得了。出發後估不準照樣停車。

驗證層級：單元測試＋用存檔的平面模擬重算（mock）。觀測誤差是導航設定的假設值，沒有實機量過。
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from .dockalign import AlignConfig, dock_tags
from .geometry import Pose2D, compose, inverse, wrap
from .localization import Localizer
from .tagscan import SAME_VIEW, plan_views
from .tagview import HeadCam
from .types import TagObservation

#: 每走這麼遠看一次附近有沒有標籤（m）
LOOK_EVERY_M = 0.10
#: 不放行的原因（`tag_why`）
WHY = {
    "tags_off": "這趟沒有打開找標籤",
    "none_in_time": "位置估不準之前，路上沒有看得到的標籤",
    "not_enough": "路上的標籤不夠密，中間有一段會估不準",
    "one_missing": "路上只要有一張標籤沒看到，就會估不準",
    "not_seen_yet": "來的路上沒有靠標籤修正成功過，不知道標籤看不看得到",
}


@dataclass(frozen=True)
class TagPrediction:
    ok: bool  # 全程都低於上限（位置與航向，同 `Localizer.localized`）
    worst_m: float
    end_m: float
    used: tuple[int, ...]  # 依序用到的標籤
    in_time: int  # 估不準之前用到幾次


def predict_tags(duck_map, cfg, cm, start: Pose2D, sigma_xy: float, sigma_yaw: float, path: list, speed: float, turn_rate: float,
                 goal_yaw: float | None = None, dt: float = 0.05, missing: frozenset = frozenset()) -> TagPrediction:
    """同 `tapgo.predict`，加上停車看標籤的修正（每次只算最好的那一張）。`missing`：照地圖該看到、實際上看不到的標籤，
    照樣停下來轉過去看（多花時間、多一段轉身誤差），再看下一張；之後不再為它停（同導航）。什麼時候停、看不看得到，和導航用同一套設定。"""
    loc, cam = Localizer(duck_map, cfg.localizer), HeadCam()
    loc.set_pose(start, sigma_xy, sigma_yaw)
    yaw, worst, ok, skip, in_time = start.yaw, sigma_xy, True, 0.0, 0
    # 開了座前對位：抬頭看的時間要留給座前（`Navigator._tag_maybe_start`）。每次停車當成看滿一個方向的上限
    reserve, looked_s = (cfg.tag_max_views + 2) * cfg.tag_look_timeout_s, 0.0
    used: list[int] = []
    gone: set[int] = set()

    def step(vx: float, wz: float) -> None:
        nonlocal worst, ok
        loc.predict(dt, vx, 0.0, wz, True)
        worst, ok = max(worst, loc.pos_sigma), ok and loc.localized

    def turn(to: float) -> None:
        nonlocal yaw
        d = wrap(to - yaw)
        for _ in range(int(abs(d) / turn_rate / dt)):
            step(0.0, math.copysign(turn_rate, d))
        yaw = to

    def look(x: float, y: float) -> None:
        nonlocal skip, in_time, looked_s
        if cfg.dock_align and looked_s + reserve > cfg.align.look_budget_s:
            return
        if loc.pos_sigma <= max(cfg.tag_soft_sigma_m, skip) or cm.blocked_xy(x, y):
            return
        views = [v for v in plan_views(duck_map, Pose2D(x, y, yaw), cam, cfg.tag_max_range_m) if v[0] not in gone]
        if not views:
            return
        ahead, seen, turns = yaw, None, 0
        for tid, to in views:  # 轉過去看，看完再轉回來，每一段的誤差都算
            if turns == 0 or abs(wrap(to - yaw)) > SAME_VIEW:
                if turns >= cfg.tag_max_views:  # 方向用完了：不在現在這個畫面裡的就看不到
                    continue
                turn(to)
                turns += 1
                looked_s += cfg.tag_look_timeout_s
            if tid not in missing:
                seen = tid
                break
            gone.add(tid)
        if seen is None:
            skip = loc.pos_sigma + cfg.tag_retry_growth_m
            turn(ahead)
            return
        here = Pose2D(x, y, yaw)
        tag = duck_map.tags[seen]
        o = compose(inverse(here), tag.pose)
        r = math.hypot(o.x, o.y)
        loc.update([TagObservation(tag.id, o.x, o.y, o.yaw, math.hypot(cfg.tag_map_sigma_m, cfg.tag_range_frac * r, 0.02),
                                   math.hypot(cfg.tag_map_sigma_yaw, math.radians(2.0) * (1 + r * r)), True)])
        used.append(tag.id)
        in_time += ok
        skip = loc.pos_sigma + cfg.tag_retry_growth_m
        turn(ahead)

    for a, b in zip(path, path[1:]):
        seg = math.hypot(b[0] - a[0], b[1] - a[1])
        if seg < 1e-6:
            continue
        turn(math.atan2(b[1] - a[1], b[0] - a[0]))
        since = LOOK_EVERY_M
        for i in range(int(seg / speed / dt)):
            step(speed, 0.0)
            since += speed * dt
            if since >= LOOK_EVERY_M:
                since, k = 0.0, (i + 1) * speed * dt / seg
                look(a[0] + k * (b[0] - a[0]), a[1] + k * (b[1] - a[1]))
    if goal_yaw is not None:
        turn(goal_yaw)
    return TagPrediction(ok and worst < cfg.localizer.lost_pos_sigma, worst, loc.pos_sigma, tuple(used), in_time)


def judge(duck_map, cfg, cm, start: Pose2D, sigma_xy: float, sigma_yaw: float, path: list, speed: float, turn_rate: float,
          goal_yaw: float | None, tag_seen: bool) -> dict:
    """回傳 `{ok, why, worst_m, one_missing_worst_m, end_m, tags}`；`why` 是 `WHY` 的代碼，放行時是 None。"""
    def run(drop=frozenset()):
        return predict_tags(duck_map, cfg, cm, start, sigma_xy, sigma_yaw, path, speed, turn_rate, goal_yaw, missing=drop)

    p = run()
    out = {"ok": False, "why": None, "worst_m": p.worst_m, "one_missing_worst_m": None, "end_m": p.end_m, "tags": sorted(set(p.used))}
    if not p.ok:
        return {**out, "why": "not_enough" if p.in_time else "none_in_time"}
    dock = frozenset(dock_tags(duck_map, AlignConfig()))
    # 沒用到的標籤拿掉也不影響結果，不用算
    drops = {dock if i in dock else frozenset({i}) for i in p.used}
    ones = [run(d) for d in drops]
    out["one_missing_worst_m"] = max((q.worst_m for q in ones), default=p.worst_m)
    if not all(q.ok for q in ones):
        return {**out, "why": "one_missing"}
    return {**out, "ok": tag_seen, "why": None if tag_seen else "not_seen_yet"}
