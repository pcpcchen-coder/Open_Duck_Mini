"""倒退進充電座之前的精準對位（ADR-0035 批 5 的後續）。預設關（`NavConfig.dock_align`）。**只有模擬，沒有實機。**

在座前遠、近兩個距離各停一次、抬頭看充電座上的標籤（一張或兩張並排），一起解出車相對充電座的左右偏差與航向。
這裡只有計算與「看一次」的小狀態機；什麼時候看、對不準怎麼辦在 `navigator.py`。

未知數有 5 個：最後一次停車的位置與航向、鏡頭左右歪多少、量距離的比例誤差。後兩個每次任務都不知道，所以一起解：
只看一張標籤時，「車偏左」和「鏡頭歪右」幾乎分不開；兩張並排時，兩邊的距離差直接給出左右偏差。
倒退時鏡頭看不到後面，這段完全靠陀螺儀與里程，所以要不要倒由 `Fix.end_95_m`（推算倒到底時的左右誤差）決定。
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np

from .geometry import Pose2D, compose, inverse, to_body, wrap
from .tagscan import combine
from .types import TagObservation


LOOK_UP, DOCK_LOOK = "look_up", "dock_look"  # duckd 的頭部姿勢名稱


@dataclass(frozen=True)
class AlignConfig:
    """數值都是**假設或模擬挑的**，沒有實機量測。"""

    #: 標籤算「在充電座上」的範圍（充電座座標，m）與朝向差
    tag_max_x_m: float = 0.30
    tag_max_y_m: float = 0.50
    tag_max_yaw: float = math.radians(20.0)
    #: 一次停車裡，同一張標籤的影像錯得一樣，所以不因為張數多就當成比較準
    range_sigma_m: float = 0.005
    bearing_sigma: float = 0.003
    tag_yaw_sigma: float = math.radians(3.0)
    #: 上面的距離與朝向誤差是這個大小（黑框邊長）的標籤；更小的照比例放大，更大的不縮小
    sigma_size_m: float = 0.15
    #: 充電座標籤的中心都不高於這個高度時，座前改用 `dock_look`（接近平視）；抬頭的 `look_up` 看不到
    low_tag_z_m: float = 0.50
    #: 標籤貼的位置量得多準
    map_sigma_m: float = 0.003
    cam_yaw_sigma: float = math.radians(1.5)
    range_frac_sigma: float = 0.02
    #: 看之前的估計至少當成這麼不準（里程會過度自信）
    prior_xy_m: float = 0.08
    prior_yaw: float = math.radians(4.0)
    #: 兩次停車之間的里程誤差（比例）
    odom_frac: float = 0.03
    #: 轉 180° 的角度誤差（只用在推算倒退後的誤差）
    turn_sigma: float = math.radians(0.5)
    #: 近點：車中心離觸點平面多遠時停下來看第二次
    near_m: float = 0.72
    #: 判斷：左右偏差、推算誤差（95%）、殘差
    #: （推算誤差的上限＝扶手每邊的餘裕；左右偏差是已知的，倒退時會邊退邊修，所以可以比較寬）
    max_lateral_m: float = 0.025
    max_end_95_m: float = 0.030
    #: 倒退時修左右偏差的增益與航向上限（對過位才用；沒對位時照設定檔）
    back_k_y: float = 5.0
    back_heading: float = 0.07
    max_resid: float = 4.0
    #: 對不準重來幾次（整個任務合計）
    max_realigns: int = 2
    #: 一次任務裡抬頭找標籤的時間合計上限（D 線的契約：每次 10 s、每次停車 30 s、每個任務 120 s）
    look_budget_s: float = 120.0


@dataclass
class Look:
    odom: Pose2D  # 停下時里程的位姿（同一輪的兩次共用一個里程座標）
    tags: dict[int, TagObservation]


@dataclass
class Fix:
    """對位的結果，充電座座標（x 往房間、y 往充電座左邊）。"""

    pose: Pose2D
    cov: np.ndarray  # x, y, yaw
    resid: float  # 最大的標準化殘差：兩次看到的、標籤位置、里程彼此合不合

    def end_95_m(self, back_m: float, turn_sigma: float) -> float:
        """照這個結果轉身、倒退 `back_m` 之後，左右誤差的 95% 範圍（沒算倒退時的打滑）。"""
        j = np.array([0.0, 1.0, -back_m])  # 轉身後往後退，等於沿著原本面向充電座的方向繼續走
        return 1.96 * math.sqrt(float(j @ self.cov @ j) + (back_m * turn_sigma) ** 2)


def dock_tags(duck_map, cfg: AlignConfig) -> dict[int, Pose2D]:
    """貼在充電座上、面向房間的標籤：id → 充電座座標的位置與朝向。"""
    if duck_map.dock is None:
        return {}
    d, out = duck_map.dock.pose, {}
    for t in duck_map.tags.values():
        x, y = to_body(d, t.x, t.y)
        if abs(x) <= cfg.tag_max_x_m and abs(y) <= cfg.tag_max_y_m and abs(wrap(t.yaw - d.yaw)) <= cfg.tag_max_yaw:
            out[t.id] = Pose2D(x, y, wrap(t.yaw - d.yaw))
    return out


def dock_look_pose(duck_map, cfg: AlignConfig) -> str:
    """座前要請 duckd 擺哪個姿勢（只有名稱，角度在 duckd 定）。"""
    ids = dock_tags(duck_map, cfg)
    return DOCK_LOOK if ids and all(duck_map.tags[i].z <= cfg.low_tag_z_m for i in ids) else LOOK_UP


def dock_tags_mixed(duck_map, cfg: AlignConfig) -> bool:
    """充電座上的標籤有高有低：座前只用一個姿勢，會照高的抬頭，低的永遠看不到。出發前就要擋下來。"""
    return len({duck_map.tags[i].z <= cfg.low_tag_z_m for i in dock_tags(duck_map, cfg)}) > 1


def _polar(x: float, y: float, cam_x: float) -> tuple[float, float]:
    return math.hypot(x - cam_x, y), math.atan2(y, x - cam_x)


def solve(looks: list[Look], tags: dict[int, Pose2D], prior: Pose2D, prior_sigma: tuple[float, float], cam_x: float,
          cfg: AlignConfig, sizes: dict[int, float] | None = None) -> Fix | None:
    """`prior`：第一次停車時的估計（充電座座標）。沒有任何一次看到充電座的標籤就回 None。
    `sizes`：標籤黑框邊長（m），小標籤的距離與朝向誤差照比例放大；沒給就當成 `sigma_size_m`。"""
    if not looks or not any(tid in tags for lk in looks for tid in lk.tags):
        return None
    last = looks[-1].odom
    rel = [compose(inverse(last), lk.odom) for lk in looks]
    s_xy, s_yaw = max(prior_sigma[0], cfg.prior_xy_m), max(prior_sigma[1], cfg.prior_yaw)

    grow = {tid: max(1.0, cfg.sigma_size_m / (sizes or {}).get(tid, cfg.sigma_size_m)) for tid in tags}

    def residuals(p):
        end = Pose2D(p[0], p[1], p[2])
        r = [p[3] / cfg.cam_yaw_sigma, p[4] / cfg.range_frac_sigma]
        first = compose(end, rel[0])
        r += [(first.x - prior.x) / s_xy, (first.y - prior.y) / s_xy, wrap(first.yaw - prior.yaw) / s_yaw]
        for lk, d in zip(looks, rel):
            at, slip = compose(end, d), cfg.odom_frac * math.hypot(d.x, d.y)
            for tid, o in lk.tags.items():
                if tid not in tags:
                    continue
                rng, brg = _polar(o.x, o.y, cam_x)
                pr, pb = _polar(*to_body(at, tags[tid].x, tags[tid].y), cam_x)
                s_map = math.hypot(cfg.map_sigma_m, slip)
                r.append((pr * (1.0 + p[4]) - rng) / math.hypot(cfg.range_sigma_m * grow[tid], s_map))
                r.append(wrap(pb - p[3] - brg) / math.hypot(cfg.bearing_sigma, s_map / max(pr, 0.2)))
                r.append(wrap(tags[tid].yaw - at.yaw - o.yaw) / (cfg.tag_yaw_sigma * grow[tid]))
        return np.array(r)

    guess = compose(prior, compose(inverse(looks[0].odom), last))
    p = np.array([guess.x, guess.y, guess.yaw, 0.0, 0.0])
    for _ in range(8):
        r0 = residuals(p)
        J = np.array([(residuals(p + h) - r0) / 1e-6 for h in np.eye(5) * 1e-6]).T
        step = np.linalg.lstsq(J, r0, rcond=None)[0]
        p = p - step
        if float(np.max(np.abs(step))) < 1e-6:
            break
    cov = np.linalg.inv(J.T @ J)[:3, :3]
    return Fix(Pose2D(float(p[0]), float(p[1]), wrap(float(p[2]))), cov, float(np.max(np.abs(residuals(p)))))


@dataclass
class DockLook:
    """停穩 → 抬頭收觀測 → 低頭。`step` 每拍呼叫，回傳結束了沒；觀測在 `tags`（一張都沒看到就是空的）。"""

    ids: set
    t0: float
    stage: str = "settle"
    obs: dict = field(default_factory=dict)
    first_obs_t: float | None = None
    tags: dict = field(default_factory=dict)

    @property
    def head_up(self) -> bool:
        return self.stage == "look"

    def step(self, nav, frame) -> bool:
        cfg, t = nav.cfg, nav.t
        el, still = t - self.t0, frame.stepping is not True
        if self.stage == "settle":
            if (still and el > 0.5) or el > 2.0:
                self.stage, self.t0 = "look", t
        elif self.stage == "look":
            if still:  # 車還在動的影像不用
                for o in frame.tags:
                    if o.tag_id in self.ids:
                        self.obs.setdefault(o.tag_id, []).append(o)
                        self.first_obs_t = t if self.first_obs_t is None else self.first_obs_t
            if (self.first_obs_t is not None and t - self.first_obs_t >= cfg.tag_hold_s) or el > cfg.tag_look_timeout_s:
                for tid, obs in self.obs.items():
                    o = combine(obs, cfg.tag_min_obs, cfg.tag_spread_m, 0.0, 0.0, 0.0)
                    if o is not None:
                        self.tags[tid] = o
                self.stage, self.t0 = "lower", t
        # 轉身或前進之前先低頭；頭不能用或讀不到時最多等 `tag_lower_s`
        elif frame.head_down is True or el > cfg.tag_lower_s:
            return True
        return False
