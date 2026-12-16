"""用上游的 STS3215 模型（Feetech 零件 wj-wk00-0122/0123/0124 與 drive_palonier）核對舵機座、接頭、鏈輪。

上游模型是唯讀取用；這裡只檢查「照模型的話裝得進去」，實物還要量（見 README）。
"""

import numpy as np
import pytest
import trimesh

from tracks_cad import params as P
from tracks_cad.build import DUCK_REAL_KG, DUCK_REAL_KG_PREV
from tracks_cad.duck import default_repo_root
from tracks_cad.geom import box, from_trimesh
from tracks_cad.parts import assembly_solids, cap_rib_press, plug_keepout, sprocket_screw_xy

SERVO_MESHES = ("wj-wk00-0122topcabinetcase_95", "wj-wk00-0123middlecase_56", "wj-wk00-0124bottomcase_45")
#: 上游模型的舵機座標：出軸在 x −25.505、z 0，出軸那面（外殼頂面）在 y 7.5，沿長邊往前是 +x。
SHAFT_X, TOP_Y = -25.505, 7.5


def _load(name: str) -> trimesh.Trimesh:
    m = trimesh.load(default_repo_root() / "mini_bdx/robots/open_duck_mini_v2" / f"{name}.stl")
    m.apply_scale(1000.0)
    return m


def _to_cart(m: trimesh.Trimesh, side: int) -> trimesh.Trimesh:
    v = np.asarray(m.vertices)
    v = np.c_[v[:, 0] - SHAFT_X + P.X_DRIVE, v[:, 1] - TOP_Y + P.SERVO_TOP_Y, v[:, 2] + P.WHEEL_Z]
    f = np.asarray(m.faces)
    if side < 0:
        v[:, 1] *= -1
        f = f[:, ::-1]
    return trimesh.Trimesh(v, f, process=False)


@pytest.fixture(scope="module")
def servo_model():
    return {n: _load(n) for n in (*SERVO_MESHES, "drive_palonier")}


@pytest.mark.parametrize("kit", ["sit", "legless"])
def test_upstream_servo_model_fits(parts, servo_model, kit):
    """把上游的舵機外殼＋舵盤放到驅動輪的位置：不和任何零件重疊。"""
    placed = assembly_solids(list(parts.values()), kit=kit)
    for side in (1, -1):
        servo = [from_trimesh(_to_cart(m, side)) for m in servo_model.values()]
        for key, ms in placed.items():
            for i, part in enumerate(ms):
                if key == "servo_cap":
                    # 蓋子底面的壓條故意比舵機頂面多壓 CAP_RIB_PRELOAD（0.1 mm；2026-12-16 斜插版：一條沿 x 的壓條），量的時候先拿掉壓條
                    part = part - cap_rib_press(i)
                for s in servo:
                    v = (part ^ s).volume()
                    assert v < 0.05, f"{key}[{i}] 和上游舵機模型重疊 {v:.2f} mm³（side {side}）"


def test_servo_dimensions_match_upstream_model(servo_model):
    case = trimesh.util.concatenate([servo_model[n] for n in SERVO_MESHES])
    lo, hi = case.bounds
    assert hi[0] - lo[0] == pytest.approx(P.SERVO_L, abs=0.05)
    assert hi[1] - lo[1] == pytest.approx(P.SERVO_T, abs=0.05)
    assert hi[2] - lo[2] == pytest.approx(P.SERVO_H, abs=0.05)
    assert SHAFT_X - lo[0] == pytest.approx(P.SERVO_SHAFT_TO_REAR, abs=0.05)
    horn = servo_model["drive_palonier"]
    assert horn.bounds[1][1] - TOP_Y == pytest.approx(P.HORN_PROUD, abs=0.05)
    assert horn.extents[0] == pytest.approx(P.HORN_D, abs=0.1)
    assert (horn.bounds[0][0] + horn.bounds[1][0]) / 2 == pytest.approx(SHAFT_X, abs=0.02)


def test_plug_opening_is_where_we_assume(servo_model):
    """上游模型的底面在 SERVO_PLUG_X 範圍裡有穿透的開口（插座），範圍外是實心的底面。"""
    case = trimesh.util.concatenate([servo_model[n] for n in SERVO_MESHES])
    bottom = TOP_Y - P.SERVO_BOTTOM_FLAT

    def first_hit_y(dx: float, z: float) -> float:
        loc, _, _ = case.ray.intersects_location([[SHAFT_X + dx, -60.0, z]], [[0, 1, 0]])
        return loc[:, 1].min() if len(loc) else np.inf

    opening = [first_hit_y(dx, z) for dx in (13.0, 14.0, 15.0) for z in (-6, -2, 2, 6)]
    assert min(opening) > bottom + 5, "插座開口應該在這裡（射線穿過底面）"
    solid = [first_hit_y(dx, z) for dx in (P.SERVO_PLUG_X[0] - 3, P.SERVO_PLUG_X[1] + 3) for z in (-6, 0, 6)]
    assert max(solid) < bottom + 3, "插座範圍外應該是底面"
    # 底面平面的位置
    assert first_hit_y(P.SERVO_PLUG_X[1] + 5, 11.5) == pytest.approx(bottom, abs=0.05)


@pytest.mark.parametrize("kit", ["sit", "legless"])
def test_plug_keepout_clear(parts, kit):
    """插好線的插頭往內伸 SERVO_PLUG_DEPTH，不碰到舵機座、擱板、底盤後梁或其他零件。"""
    x0, x1, y0, y1, z0, z1 = plug_keepout()
    keep = [box(x0, x1, y0, y1, z0, z1), box(x0, x1, -y1, -y0, z0, z1)]
    placed = assembly_solids(list(parts.values()), kit=kit)
    for key, ms in placed.items():
        for i, part in enumerate(ms):
            for k in keep:
                v = (part ^ k).volume()
                assert v < 0.01, f"{key}[{i}] 擋到插頭 {v:.2f} mm³"


def test_plug_slot_open_from_top(parts):
    """接頭槽從插頭一路開到舵機座頂：插好線的舵機要能從上面放進去。"""
    pod = assembly_solids(list(parts.values()))["servo_pod_left"][0]
    x0, x1, y0, y1, z0, _ = plug_keepout()
    zt = pod.bounding_box()[5]
    assert (pod ^ box(x0, x1, y0, y1, z0, zt + 1)).volume() < 0.01


def test_sprocket_screw_holes_like_upstream_plates(parts):
    """驅動鏈輪：Ø3.2 通孔＋Ø6.5 沉頭（和上游夾板一樣），沉頭底到舵盤面 ≥ 上游髖夾板的 1.55 mm。"""
    upstream_clamp = 5.0 - P.HIP_POCKET_DEPTH - P.HIP_CBORE_DEPTH
    assert upstream_clamp == pytest.approx(1.55)
    assert P.SPROCKET_CLAMP_T >= upstream_clamp
    assert P.SPROCKET_SCREW_D == P.HIP_HOLE_D and P.SPROCKET_CBORE_D == P.HIP_CBORE_D
    sp = parts["drive_sprocket"].solid
    for x, y in sprocket_screw_xy():
        assert np.hypot(x, y) == pytest.approx(P.HORN_HOLE_PCD / 2)
        # 通孔段：Ø3.2 裡沒有材料，Ø3.2 外一圈有材料
        hole = box(x - 1.0, x + 1.0, y - 1.0, y + 1.0, 0.1, P.SPROCKET_CLAMP_T - 0.1)
        assert (sp ^ hole).volume() < 1e-3
        ring = box(x + 1.75, x + 2.4, y - 0.3, y + 0.3, 0.1, P.SPROCKET_CLAMP_T - 0.1)
        assert (sp ^ ring).volume() > 0.05
        # 沉頭段：Ø6.5 裡沒有材料（螺絲頭放得進去）
        head = box(x - 2.2, x + 2.2, y - 2.2, y + 2.2, P.SPROCKET_CLAMP_T + 0.1, P.DRIVE_BOSS_T + P.DRIVE_WEB_T + 1)
        assert (sp ^ head).volume() < 1e-3
        # 沉頭座下面整圈都有材料（凸台包住）
        seat = box(x - 3.0, x + 3.0, y - 3.0, y + 3.0, 0.1, P.SPROCKET_CLAMP_T - 0.1)
        assert (sp ^ seat).volume() > 0.9 * (36 - np.pi * 1.6**2) * (P.SPROCKET_CLAMP_T - 0.2)


def test_legless_mass_scenarios(result):
    sc = result.summary["legless"]["mass_scenarios"]
    assert DUCK_REAL_KG == pytest.approx(2.715) and DUCK_REAL_KG_PREV == pytest.approx(2.56)
    main = result.summary["legless"]["stability_estimate"]
    assert sc["legs_as_model"]["tip_front_deg"] == main["tip_front_deg"]
    # 頭比較重的情況質心最高、往前的翻倒角最小，但都還在測試門檻內
    worst = min(sc[k]["tip_front_deg"] for k in ("legs_as_model", "legs_scaled", "prev_scale", "extra_in_head"))
    assert worst == sc["extra_in_head"]["tip_front_deg"]
    for k in ("legs_as_model", "legs_scaled", "prev_scale", "extra_in_head"):
        s = sc[k]
        assert s["tip_front_deg"] >= 25 and s["tip_rear_deg"] >= 25 and s["tip_side_deg_track_center"] >= 30, k
        assert s["decel_to_tip_forward_m_s2"] >= 4.0, k
