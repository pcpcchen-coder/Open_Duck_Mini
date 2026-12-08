"""腿與頭的動作不會因為改裝而多撞（上游 MJCF，網格；驗證層級＝幾何）。

比較「上游底殼＋原位胸板」和「新底殼＋往前移 10 mm 的胸板」：新的只能在上游本來就會撞的姿勢撞，
或在 README §2 寫明的極端姿勢（腳往前收到肚子前面）撞。
頭：上游整個機身（上蓋、背殼、電池）本來就擋住的姿勢實機到不了，不算。
"""

import itertools

import numpy as np
import pytest

from belly_cad import kinematics as K
from belly_cad import params as P
from belly_cad.geom import union_all
from belly_cad.upstream import load

LEG_GRID = {"hip_yaw": 13, "hip_roll": 5, "hip_pitch": 5, "knee": 5}
HEAD_GRID = {"neck_pitch": 7, "head_pitch": 7, "head_yaw": 7}


def _static_upstream(dk, exclude_roots):
    """站姿下機身上其他（不動的）上游零件，用來判斷某個姿勢在上游本來就到不了。"""
    dk.set_pose()
    moving = set().union(*(dk.subtree(r) for r in exclude_roots))
    parts = [K.solid(v, f) for n, v, f in dk.meshes(set(range(dk.m.nbody)) - moving) if n not in ("body_middle_bottom", "body_front")]
    return union_all(parts)


def _overlap(gb, box) -> bool:
    lo, hi = gb
    return not ((hi < box[0]).any() or (lo > box[1]).any())


def _bbox(m, pad=0.0):
    lo, hi = np.array(m.bounding_box()).reshape(2, 3)
    return lo - pad, hi + pad


def _touches(solids, stop) -> bool:
    """這串零件有沒有任何一個和 stop 重疊超過 0.5 mm³（外框不重疊的直接跳過，結果相同）。"""
    sb = _bbox(stop)
    return any(_overlap(gb, sb) and (g ^ stop).volume() > 0.5 for _, g, gb in solids)


def _new_hits(body, bodies_of, grids, whole_trunk=False, blocked_by=None):
    """whole_trunk：上游「整個機身」（含上蓋、背殼、電池）本來就會撞到的姿勢不算（那些姿勢實機到不了）。
    blocked_by：這串零件有任何一個撞到它的姿勢不算（腿：電池盒 body_back 擋住、實機到不了的姿勢）。"""
    dk = K.duck()
    old = load("body_middle_bottom") + load("body_front")
    if whole_trunk:
        old = old + _static_upstream(dk, [r for r, _ in bodies_of.values()] + list(K.HIP.values()))
    new = body + load("body_front").translate([P.FRONT_EXTEND_MM, 0, 0])
    extra = new - old
    ebox = _bbox(extra, 1.0)
    # new ⊆ old ∪ extra，所以零件和 extra 不相交就不可能「撞 new 而不撞 old」：先用 extra 的各塊篩（外框不重疊的連布林都不用算）
    pieces = [(c, _bbox(c)) for c in extra.decompose()]
    hits = []
    try:
        for tag, (root, joints) in bodies_of.items():
            bodies = dk.subtree(root)
            ranges = [np.degrees(np.linspace(*dk.m.jnt_range[dk.m.joint(j).id], n)) for j, n in zip(joints, grids)]
            for vals in itertools.product(*ranges):
                dk.set_pose(dict(zip(joints, vals)))
                solids = dk.posed(bodies)
                # 先找這個姿勢多撞的零件（便宜：多數姿勢連新加料的外框都碰不到）；
                # 有多撞才去判斷這個姿勢實機到不到得了（貴：每個零件都要和電池盒／整個機身做布林）。
                # 結果和「先判斷到不到得了、再找多撞」完全相同，只是少算很多次。
                pose_hits = []
                for name, g, gb in solids:
                    if not _overlap(gb, ebox):
                        continue
                    if all((g ^ c).is_empty() for c, cb in pieces if _overlap(gb, cb)):
                        continue
                    if (g ^ new).volume() > 0.5 and (g ^ old).volume() < 0.5:
                        pose_hits.append((tag, name, dict(zip([j.split("_", 1)[-1] if tag != "head" else j for j in joints], [round(a, 1) for a in vals]))))
                if not pose_hits:
                    continue
                stops = [s for s in (blocked_by, old if whole_trunk else None) if s is not None]
                if any(_touches(solids, s) for s in stops):
                    continue  # blocked_by：被電池盒擋住；whole_trunk：上游本來就撞到機身。這個姿勢實機到不了
                hits.extend(pose_hits)
    finally:
        dk.set_pose()
    return hits


@pytest.fixture(scope="module")
def leg_hits(body):
    legs = {s: (h, [f"{s}_{j}" for j in LEG_GRID]) for s, h in K.HIP.items()}
    return _new_hits(body, legs, list(LEG_GRID.values()), blocked_by=load("body_back"))


def test_legs_only_extreme_folded_poses(leg_hits):
    """多撞的只有：髖部轉向 ≥ 15° 且膝蓋彎 ≥ 45°（腳往前收到肚子／胸板前面）。一般走路的角度不會撞。"""
    for side, name, q in leg_hits:
        assert abs(q["hip_yaw"]) >= 14.9 and abs(q["knee"]) >= 44.9, (side, name, q)


def test_head_no_new_collision(body):
    """頭沒有多撞；上游整個機身（上蓋、背殼、電池）本來就擋住的姿勢不算。"""
    hits = _new_hits(body, {"head": ("neck_pitch_assembly", list(HEAD_GRID))}, list(HEAD_GRID.values()), whole_trunk=True)
    assert hits == [], hits[:5]


def test_rear_corner_poses_blocked_by_battery_box():
    """後方角落不再讓腿：髖部三個關節同時到極限、會掃進後方角落的姿勢，腿已經先穿進電池盒（body_back），實機到不了。"""
    dk = K.duck()
    back = load("body_back")
    try:
        for side, q in (("left", dict(hip_yaw=25, hip_roll=-25, hip_pitch=-70, knee=0)), ("right", dict(hip_yaw=-25, hip_roll=25, hip_pitch=70, knee=0))):
            dk.set_pose({f"{side}_{j}": a for j, a in q.items()})
            inside = sum((K.solid(v, f) ^ back).volume() for _, v, f in dk.meshes(dk.subtree(K.HIP[side])))
            assert inside > 1000.0, (side, inside)
    finally:
        dk.set_pose()


def test_static_parts_clear(body):
    """站姿下，新底殼不碰軀幹上其他零件（上游網格；胸板另外檢查，因為它往前移了）。"""
    dk = K.duck()
    dk.set_pose()
    legs = set().union(*(dk.subtree(h) for h in K.HIP.values()), dk.subtree("neck_pitch_assembly"))
    extra = body - load("body_middle_bottom")
    for name, v, f in dk.meshes(set(range(dk.m.nbody)) - legs):
        if name in ("body_middle_bottom", "body_front"):
            continue
        assert (K.solid(v, f) ^ extra).volume() < 0.05, name
