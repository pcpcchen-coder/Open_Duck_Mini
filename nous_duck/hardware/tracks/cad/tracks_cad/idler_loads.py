"""導輪的手算（2026-12-17）：兩顆軸承各分多少力、管子夾緊時的壓應力和潛變、M4 螺栓當懸臂的彎曲應力和撓度。

**全部是手算估計，不是應力分析（沒有有限元素、沒有實物量測）**。
已知弱點是導輪的固定方式（2026-12-17 第二輪，檔案後半）：PLA 先讓，M4 螺栓懸臂是夾緊力撐不住之後的上限。使用者 2026-12-17 決定維持 M4（「採用，維持 M4」，整合線轉述）；使用者買的是不鏽鋼、全牙（等級沒說）。假設寫在常數旁邊；數字由 tests/test_idler_loads.py 核對，
cad/README.md 的「導輪軸承」那一節引用這裡算出來的值。

座標：導輪區域 z，z = 0 是導輪靠車身那面；履帶中心在 z 17.5（履帶 y 102.2～132.2）。
"""

from __future__ import annotations

import math

from . import params as P
from .parts import idler_bearings_z, mid_spacer_cone, mid_spacer_length, spacer_length

#: 履帶中心（區域 z）：履帶寬的中點。
BELT_CENTER_Z = P.BELT_Y0 + P.BELT_W / 2 - P.WHEEL_Y0

#: 導輪受的徑向力 F（N）：履帶上下兩段的張力合起來往後拉導輪，加上分到的重量（垂直，量級小，併進去）。
#: - 輕：每段預拉 10 N ×2＋原地轉的驅動張力約 10 N（README：每側 0.24 N·m ÷ 節圓半徑 22.9 mm）。
#: - 一般：每段預拉 25 N ×2＋抓地極限的驅動張力約 15 N（0.33 N·m）＋重量約 8 N。
#: - 最壞：每段預拉 30 N ×2＋頂到障礙物、舵機失速 1.91 N·m ÷ 22.9 mm ≈ 83 N。
#: 履帶的預拉力沒有量過（A4 試配時才知道），所以三種都列。
LOAD_CASES_N = {"輕": 30.0, "一般": 70.0, "最壞": 150.0}

#: 夾緊力（N）：防鬆螺帽鎖到「貼緊再轉一點」約 300 N，用力鎖約 1000 N。
#: 用 T = K·F·d 換算（K 0.2、d 4 mm）：0.25 N·m ≈ 310 N、0.8 N·m ≈ 1000 N。防鬆螺帽的尼龍圈本身就要一點扭力，扭力扳手讀數不準。
CLAMP_CASES_N = (300.0, 1000.0)

#: PLA 長時間受壓的「潛變模數」假設 1 GPa（短時間的彈性模數約 3.5 GPa；受壓一段時間後應變大約是 2～3 倍）。只用來比較新舊設計。
PLA_CREEP_E_MPA = 1000.0
STEEL_E_MPA = 200_000.0
#: M4 粗牙的牙底直徑 d3（ISO 724）。螺栓在導輪板外側面那裡是螺紋還是光桿，看買到的是全牙還是半牙（沒量）。
M4_D3 = 3.141


def bearing_shares(c1: float, c2: float, z_load: float = BELT_CENTER_Z) -> tuple[float, float]:
    """導輪當剛體、兩顆軸承當兩個支點：力 F 作用在 z_load，兩顆各分多少（F 的倍數；負的是反方向）。"""
    span = c2 - c1
    return (c2 - z_load) / span, (z_load - c1) / span


def bearing_centers() -> dict[str, tuple[float, float]]:
    """三個版本兩顆軸承的中心（區域 z）。外側那顆夾緊後比碰肩的位置往外 IDLER_MID_PLAY。"""
    (i0, i1), (o0, o1) = idler_bearings_z()
    w = P.BEARING_W
    return {
        "v2 989b9d4（放不進去的舊版）": (19.0 + w / 2, 24.0 + w / 2),
        "d93547e（第一版修正）": (14.5 + w / 2, 22.0 + P.IDLER_MID_PLAY + w / 2),
        "現在（第二版）": ((i0 + i1) / 2, o0 + P.IDLER_MID_PLAY + w / 2),
    }


def ring_area(D: float, d: float = P.SPACER_ID) -> float:
    return math.pi / 4 * (D * D - d * d)


def stack_segments() -> dict[str, list[tuple[float, float]]]:
    """夾緊路徑裡塑膠管的每一段：(長度 mm, 截面積 mm²)。中間管的 45° 斜面切成 20 小段近似。"""
    b = P.RING_BOSS_L
    a_boss = ring_area(P.RING_BOSS_D)
    new = [(spacer_length() - b, ring_area(P.SPACER_BODY_D)), (b, a_boss)]
    c, n = mid_spacer_cone(), 20
    cone = [(c / n, ring_area(P.RING_BOSS_D + (P.MID_BODY_D - P.RING_BOSS_D) * (k + 0.5) / n)) for k in range(n)]
    body = mid_spacer_length() - 2 * (b + c)
    new += [(b, a_boss), *cone, (body, ring_area(P.MID_BODY_D)), *cone, (b, a_boss)]
    a6 = ring_area(6.0)
    return {
        "v2 989b9d4": [(21.7, a6)],
        "d93547e": [(17.2, a6), (2.6, a6)],
        "現在（第二版）": new,
    }


def stack_creep_mm(segments: list[tuple[float, float]], clamp_n: float) -> float:
    """塑膠管被夾緊力壓、潛變後總共縮短多少（mm）：Σ F·L / (A·E潛變)。"""
    return sum(clamp_n * L / (A * PLA_CREEP_E_MPA) for L, A in segments)


def bolt_stretch_mm(clamp_n: float) -> float:
    """M4 × 45 被夾緊力拉長多少（mm）：用牙底截面、全長，偏保守地算長一點。"""
    return clamp_n * P.IDLER_BOLT_L / (math.pi / 4 * M4_D3**2 * STEEL_E_MPA)


def bolt_lever_mm() -> float:
    """螺栓根部（導輪板外側面）到履帶中心的距離。和軸承放哪裡無關。"""
    return (P.WHEEL_Y0 - P.IDLER_PLATE_Y1) + BELT_CENTER_Z


def bolt_bending(F: float, d: float = M4_D3) -> tuple[float, float, float]:
    """螺栓當懸臂（根部在導輪板外側面固定、只靠螺栓自己）：(根部彎曲應力 MPa, 履帶中心處撓度 mm, 傾角 °)。
    偏保守：夾緊的管子、導輪板的夾持都沒算進去，實際會小一些。"""
    L = bolt_lever_mm()
    I = math.pi * d**4 / 64
    W = math.pi * d**3 / 32
    return F * L / W, F * L**3 / (3 * STEEL_E_MPA * I), math.degrees(F * L**2 / (2 * STEEL_E_MPA * I))


# ---------------------------------------------------------------------------
# 2026-12-17：使用者買的 M4 × 45 是「不鏽鋼 螺紋是整根都有」（整合線轉述；等級、頭型沒說）。
# 對照建議（不是必要、不改 CAD）：碳鋼 12.9 或 8.8 級、半牙的內六角圓柱頭 M4 × 45（DIN 912／ISO 4762）。
# ---------------------------------------------------------------------------
#: 最小降伏強度 Rp0.2（MPa）：不鏽鋼 ISO 3506-1，碳鋼 ISO 898-1（規格值，不是量的）。
YIELD_MPA = {"A2-50": 210.0, "A2-70": 450.0, "8.8": 640.0, "12.9": 1080.0}
#: ISO 4762 M4：螺紋長度 b 20、頭徑 7、頭高 4（DIN EN ISO 4762 表）。
ISO4762_M4_B = 20.0
#: l = 45 的光桿：l_g = l − b = 25，l_s = l_g − 5P = 21.5（照標準的算法推的，沒查到這一列；以實物為準）。
#: 光桿到 l_s 為止，l_s～l_g 是螺紋收尾，l_g 以後是完整螺紋。
HALF_THREAD_LS = P.IDLER_BOLT_L - ISO4762_M4_B - 5 * 0.7
HALF_THREAD_LG = P.IDLER_BOLT_L - ISO4762_M4_B


def from_head_to_local_z(d: float) -> float:
    """離螺栓頭（導輪板內側面 y 89）d mm 的地方，換成導輪區域 z。"""
    return P.IDLER_PLATE_Y0 + d - P.WHEEL_Y0


def half_thread_bolt_stress(F: float) -> dict[str, float]:
    """半牙 M4 × 45：根部（導輪板外側面，離頭 8 mm）是 Ø4 光桿；螺紋從離頭 21.5 開始（保守取收尾的起點），
    那裡的彎矩小（只剩外側軸承那一份），但截面是牙底。回傳兩處的應力（MPa），取大的那個。
    兩顆軸承當集中力（內側 z 4.5、外側夾緊後 z 24.6），和 bolt_bending 的根部彎矩一樣。"""
    c1, c2 = bearing_centers()["現在（第二版）"]
    _, f2 = bearing_shares(c1, c2)
    W4, W3 = math.pi * 4.0**3 / 32, math.pi * M4_D3**3 / 32
    z_thread = from_head_to_local_z(HALF_THREAD_LS)
    root = F * bolt_lever_mm() / W4
    thread = F * f2 * (c2 - z_thread) / W3 if z_thread < c2 else 0.0
    return {"root_shank": root, "thread_start": thread, "max": max(root, thread)}


# ---------------------------------------------------------------------------
# 2026-12-17 第二輪：PLA 會不會先讓？
# 使用者（整合線轉述）：「我不覺得螺絲會彎誒...那個螺絲孔...PLA應該會先凹陷吧？」
# 上面的螺栓懸臂假設導輪板是剛體、只有螺栓扛，是上限。這裡算夾緊的接觸面、沿長槽的摩擦、翹邊。
# 全部是手算估計（線性、剛體堆疊、沒有有限元素、沒有實物）。
# ---------------------------------------------------------------------------
#: PLA 的承壓範圍（假設，文獻和廠商值差很多，沒量）：短時間壓降伏 50～60 MPa；
#: 長時間（幾週以上、室溫）10 MPa 以下潛變小，20 MPa 以上會明顯潛變。天熱或曬太陽更差。
PLA_YIELD_SHORT_MPA = (50.0, 60.0)
PLA_LONG_OK_MPA = 10.0
PLA_SHORT_E_MPA = 3500.0
#: 摩擦係數（假設）：鋼對 PLA、PLA 對 PLA，乾的，0.2～0.4。
FRICTION_MU = (0.2, 0.3, 0.4)
#: ISO 4762 M4 頭徑 7（承壓面實際略小，dw 約 6.5）。DIN 125-A M4 平墊圈 Ø9 × 0.8。
HEAD_D = 7.0
WASHER_D = 9.0
WASHER_T = 0.8
#: 履帶往後拉導輪的力 F 作用在履帶中心；對導輪板中間面的力臂 = 外側面到履帶中心 + 板厚一半。
#: 垂直方向的力（重量、撞到東西）假設：一般 8 N、最壞 40 N（車頭壓在導輪上又撞一下）。
VERTICAL_CASES_N = {"一般": 8.0, "最壞": 40.0}


def contact(D: float, slot: bool, hole: float = P.M4_CLEAR, n: int = 20000) -> tuple[float, float, float]:
    """圓環（外徑 D、內徑 hole）壓在導輪板上的接觸面：(面積 mm², 對 z 軸的慣性矩 ∫x² dA, 最遠邊 x)。
    slot=True：底下是寬 M4_CLEAR、沿 x 的長槽，|z| < 槽寬一半那條整個沒有接觸（螺栓在槽中間、槽比圓長）。"""
    R, r, s = D / 2, hole / 2, P.M4_CLEAR / 2
    A = I = 0.0
    dx = D / n
    for k in range(n):
        x = -R + (k + 0.5) * dx
        top = math.sqrt(max(R * R - x * x, 0.0))
        bottom = s if slot else math.sqrt(max(r * r - x * x, 0.0))
        L = 2 * max(top - bottom, 0.0)
        A += L * dx
        I += x * x * L * dx
    return A, I, R


def plate_moment_arm() -> float:
    """F（履帶中心）對導輪板中間面的力臂。"""
    return bolt_lever_mm() + P.IDLER_PLATE_T / 2


def clamp_retained_fraction(head_area: float) -> float:
    """PLA 長時間受壓後夾緊力剩多少（比例）。螺帽不動、總長固定，塑膠的模數從短時間 3.5 GPa 掉到潛變模數 1 GPa：
    剩下 = (螺栓柔度 + 塑膠短時間柔度) / (螺栓柔度 + 塑膠長時間柔度)。塑膠 = 兩根管子 + 導輪板（螺栓頭底下到外側法蘭，
    面積照截頭錐從頭的接觸面線性變到法蘭的接觸面）。壓凹（塑性）沒算，實際可能掉更多。"""
    segs = stack_segments()["現在（第二版）"]
    a1, a2 = head_area, contact(P.SPACER_BODY_D, slot=True)[0]
    plate = P.IDLER_PLATE_T * math.log(a2 / a1) / (a2 - a1)  # ∫dy/A(y)
    lin = sum(L / A for L, A in segs) + plate
    cb = P.IDLER_BOLT_L / (math.pi / 4 * M4_D3**2 * STEEL_E_MPA)
    return (cb + lin / PLA_SHORT_E_MPA) / (cb + lin / PLA_CREEP_E_MPA)


def friction_capacity(clamp_n: float, mu: float) -> float:
    """沿長槽（x）靠摩擦能擋多少力：螺栓頭和外側法蘭兩個面各 μN。"""
    return 2 * mu * clamp_n


def tilt(F: float, clamp_n: float, head: tuple[float, float, float]) -> dict[str, float]:
    """F 往後拉、導輪堆疊想翹（繞 z 軸）。兩個接觸面（頭、外側法蘭）當剛體轉動下的線性彈性底座、同樣的 PLA：
    彎矩照慣性矩分。回傳：
    - lift_F：外側法蘭邊緣開始翹離的 F（N）；
    - couple_F：夾緊力最多能擋的 F（兩邊都壓到邊緣：力臂 = 法蘭半徑 + 頭的接觸半徑），超過就輪到螺栓自己扛；
    - head_edge：照線性算的頭那面邊緣面壓（MPa，還沒翹的時候才準）；
    - head_edge_at_couple：壓到邊緣時，頭那面一半的接觸面扛全部夾緊力（MPa）。"""
    Ah, Ih, xh = head
    Af, If, xf = contact(P.SPACER_BODY_D, slot=True)
    M = F * plate_moment_arm()
    kth = M / (Ih + If)
    lift_M = clamp_n / Af / xf * (Ih + If)
    return {
        "lift_F": lift_M / plate_moment_arm(),
        "couple_F": clamp_n * (xf + xh) / plate_moment_arm(),
        "head_edge": clamp_n / Ah + kth * xh,
        "head_edge_at_couple": clamp_n / (Ah / 2),
    }


def slot_wall_pressure(Fz: float) -> float:
    """垂直方向的力壓在長槽上下壁（MPa）：投影面積 = 螺栓直徑 4 × 板厚。螺栓歪的時候壓在槽口邊緣，實際約 2～3 倍。"""
    return Fz / (4.0 * P.IDLER_PLATE_T)


#: M3 內六角頭徑 5.5（ISO 4762）。
M3_HEAD_D = 5.5


def tensioner_pressures(F: float, clamp_n: float = CLAMP_CASES_N[0]) -> dict[str, float]:
    """張緊滑塊（2026-12-17 第二輪試做）各接觸面的平均面壓（MPa）。保守地把 F 全部算在 M3 上（夾緊的摩擦不算）。
    - head_on_block：M4 頭壓在滑塊底板（整圈 Ø7／Ø4.4，不再跨過長槽）；
    - head_on_washer：加 M4 平墊圈 Ø9 時，墊圈壓在底板；
    - pocket_wall：履帶往後拉，M4 頭的側面頂在凹槽後壁（投影 7 × 4）；
    - nut_on_block：M3 螺帽壓在螺帽槽前壁（六角對邊 5.5 扣掉 Ø3.4 孔）；
    - screw_head_on_wall：M3 頭壓在前牆前面（Ø5.5 扣掉 Ø3.4）。"""
    hex_area = math.sqrt(3) / 2 * P.TENS_NUT_AF**2 - math.pi / 4 * P.M3_CLEAR**2
    return {
        "head_on_block": clamp_n / contact(HEAD_D, slot=False)[0],
        "head_on_washer": clamp_n / contact(WASHER_D, slot=False)[0],
        "pocket_wall": F / (HEAD_D * P.IDLER_BOLT_HEAD_H),
        "nut_on_block": F / hex_area,
        "screw_head_on_wall": F / (math.pi / 4 * (M3_HEAD_D**2 - P.M3_CLEAR**2)),
    }
