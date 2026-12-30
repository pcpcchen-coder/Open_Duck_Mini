"""節慶圖示：節日表、範圍、畫面。驗證層級：單元測試（沒有上鴨子）。

農曆日期在這裡用天文公式從頭推算一次，和 `festive.LUNAR_DATES` 逐日比對：
- 朔（新月）：Meeus《Astronomical Algorithms》第 49 章的全部週期項與行星修正項，誤差在一分鐘以內。
- 太陽視黃經：同書第 25 章低精度公式，誤差約 0.01 度（約 15 分鐘）。
- 曆法規則：日期用東經 120 度；冬至所在的月是十一月；兩個冬至之間有 13 個月時，第一個沒有中氣的月是閏月。
"""

import math
from datetime import date, datetime, timedelta

import numpy as np
import pytest

from duck_eyes import FESTIVE, NOUS_ALLOWED, DeviceState, EyeAnimator, RingStyle, render_expression_layer, render_frame
from duck_eyes import festive as F
from duck_eyes.expressions import EXPRESSIONS
from duck_eyes.render import expression_mask, ring_mask
from test_render import _reserved_pixels

J2000 = datetime(2000, 1, 1, 12)
sin, rad = math.sin, math.radians


#: 行星修正項 (係數 1e-6 日, 起始角, 每個朔望月的變化)；第一項另有 T² 項，寫在公式裡
PLANETS = (
    (165, 251.88, 0.016321), (164, 251.83, 26.651886), (126, 349.42, 36.412478), (110, 84.66, 18.206239),
    (62, 141.74, 53.303771), (60, 207.14, 2.453732), (56, 154.84, 7.306860), (47, 34.52, 27.261239), (42, 207.19, 0.121824),
    (40, 291.34, 1.844379), (37, 161.72, 24.198154), (35, 239.56, 25.513099), (23, 331.55, 3.592518),
)


def new_moon(k: int) -> float:
    """第 k 個朔（k=0 是 2000-01-06 前後）的 J2000 起算日數（力學時）。"""
    T = k / 1236.85
    E = 1 - 0.002516 * T
    M = rad(2.5534 + 29.10535670 * k)
    Mp = rad(201.5643 + 385.81693528 * k + 0.0107582 * T * T)
    f = rad(160.7108 + 390.67050284 * k - 0.0016118 * T * T)
    om = rad(124.7746 - 1.56375588 * k)
    d = 5.09766 + 29.530588861 * k + 0.00015437 * T * T
    return d + (
        -0.40720 * sin(Mp) + 0.17241 * E * sin(M) + 0.01608 * sin(2 * Mp) + 0.01039 * sin(2 * f)
        + 0.00739 * E * sin(Mp - M) - 0.00514 * E * sin(Mp + M) + 0.00208 * E * E * sin(2 * M)
        - 0.00111 * sin(Mp - 2 * f) - 0.00057 * sin(Mp + 2 * f) + 0.00056 * E * sin(2 * Mp + M)
        - 0.00042 * sin(3 * Mp) + 0.00042 * E * sin(M + 2 * f) + 0.00038 * E * sin(M - 2 * f)
        - 0.00024 * E * sin(2 * Mp - M) - 0.00017 * sin(om) - 0.00007 * sin(Mp + 2 * M)
        + 0.00004 * sin(2 * Mp - 2 * f) + 0.00004 * sin(3 * M) + 0.00003 * sin(Mp + M - 2 * f)
        + 0.00003 * sin(2 * Mp + 2 * f) - 0.00003 * sin(Mp + M + 2 * f) + 0.00003 * sin(Mp - M + 2 * f)
        - 0.00002 * sin(Mp - M - 2 * f) - 0.00002 * sin(3 * Mp + M) + 0.00002 * sin(4 * Mp)
        + sum(c * 1e-6 * sin(rad(a + b * k)) for c, a, b in PLANETS) + 325e-6 * sin(rad(299.77 + 0.107408 * k - 0.009173 * T * T))
    )


def sun_longitude(d: float) -> float:
    T = d / 36525
    M = rad(357.52911 + 35999.05029 * T)
    c = (1.914602 - 0.004817 * T) * sin(M) + (0.019993 - 0.000101 * T) * sin(2 * M) + 0.000289 * sin(3 * M)
    return (280.46646 + 36000.76983 * T + c - 0.00569 - 0.00478 * sin(rad(125.04 - 1934.136 * T))) % 360


def local(d: float) -> datetime:
    """力學時日數 → 東八區時間（ΔT 取 70 秒）。"""
    return J2000 + timedelta(days=d - 70 / 86400, hours=8)


def term_day(year: int, lon: int) -> date:
    """`year` 年太陽到黃經 `lon` 的日期（二分法）。"""
    guess = (datetime(year, 3, 20) - J2000).days + ((lon + 80) % 360 - 80) / 360 * 365.2422
    lo, hi = guess - 5, guess + 5
    for _ in range(40):
        mid = (lo + hi) / 2
        if (sun_longitude(mid) - lon + 180) % 360 < 180:
            lo = mid
        else:
            hi = mid
    return local(lo).date()


def lunar_months(year: int) -> dict[int, date]:
    """`year` 年正月到八月（不含閏月）的初一。"""
    ws0, ws1 = term_day(year - 1, 270), term_day(year, 270)
    k0 = int((year - 2000) * 12.3685) - 4
    moons = [local(new_moon(k)).date() for k in range(k0, k0 + 20)]
    i0 = max(i for i, m in enumerate(moons) if m <= ws0)
    i1 = max(i for i, m in enumerate(moons) if m <= ws1)
    terms = [term_day(year, lon) for lon in range(0, 360, 30)] + [term_day(year - 1, lon) for lon in (270, 300, 330)]
    terms += [term_day(year, 300), term_day(year, 330)]
    leap = i1 - i0 == 13
    out, num = {}, 11
    for i in range(i0, i1):
        if i > i0:
            if leap and not any(moons[i] <= t < moons[i + 1] for t in terms):
                leap = False
                continue
            num = num % 12 + 1
        if num <= 10:
            out[num] = moons[i]
    return out


@pytest.mark.parametrize("year", sorted(F.LUNAR_DATES))
def test_lunar_table_matches_astronomy(year):
    m = lunar_months(year)
    want = {"spring": m[1], "lantern": m[1] + timedelta(days=14), "dragon_boat": m[5] + timedelta(days=4), "mid_autumn": m[8] + timedelta(days=14)}
    assert {n: F.festival_date(n, year) for n in want} == want


# ------------------------------------------------------------ 節日表與範圍
#: 香港天文台「公曆與農曆日期對照表」T2026e～T2031e（2026-12-30 讀的網頁；當天的紀錄見 docs/validation/festive-eyes-2026-12-30.md）
HKO = {
    2026: ((2, 17), (3, 3), (6, 19), (9, 25)),
    2027: ((2, 6), (2, 20), (6, 9), (9, 15)),
    2028: ((1, 26), (2, 9), (5, 28), (10, 3)),
    2029: ((2, 13), (2, 27), (6, 16), (9, 22)),
    2030: ((2, 3), (2, 17), (6, 5), (9, 12)),
    2031: ((1, 23), (2, 6), (6, 24), (10, 1)),
}


def test_lunar_table_matches_the_published_one():
    names = ("spring", "lantern", "dragon_boat", "mid_autumn")
    assert {y: tuple(F.LUNAR_DATES[y][n] for n in names) for y in HKO} == HKO
    assert set(range(2026, 2036)) == set(F.LUNAR_DATES)


@pytest.mark.parametrize("festival,first,last", [
    ("new_year", date(2026, 12, 30), date(2027, 1, 1)),  # 跨年
    ("new_year", date(2035, 12, 30), date(2036, 1, 1)),  # 表用完了，國曆節日照常
    ("spring", date(2027, 2, 4), date(2027, 2, 6)),
    ("lantern", date(2027, 2, 18), date(2027, 2, 20)),
    ("lantern", date(2026, 3, 1), date(2026, 3, 3)),  # 跨月
    ("dragon_boat", date(2027, 6, 7), date(2027, 6, 9)),
    ("mid_autumn", date(2028, 10, 1), date(2028, 10, 3)),
    ("halloween", date(2027, 10, 29), date(2027, 10, 31)),
    ("christmas", date(2027, 12, 23), date(2027, 12, 25)),
])
def test_window_is_two_days_before_to_the_day(festival, first, last):
    day = timedelta(days=1)
    assert [F.festival_on(first + i * day) for i in range(3)] == [festival] * 3 and first + 2 * day == last
    assert F.festival_on(first - day) is None and F.festival_on(last + day) is None


def test_windows_never_overlap_and_lunar_festivals_stop_after_the_table():
    days = [date(2026, 1, 1) + timedelta(days=i) for i in range((date(2040, 1, 1) - date(2026, 1, 1)).days)]
    hits = [(d, F.festival_on(d)) for d in days]
    for year in range(2027, 2036):
        assert sum(1 for d, f in hits if d.year == year and f) == 21, year  # 7 個節日各 3 天，沒有重疊
    late = {f for d, f in hits if d.year >= 2036}
    assert late == {None, "new_year", "halloween", "christmas"}


# ------------------------------------------------------------ 圖示
TIMES = [k * 0.2 for k in range(26)]  # 5 fps 播 5 秒


def test_every_festival_has_an_icon_that_nous_cannot_request():
    assert set(FESTIVE) == {F.icon_of(f) for f in F.FESTIVALS}
    assert not set(FESTIVE) & (set(EXPRESSIONS) | set(NOUS_ALLOWED))
    assert all(e.sound is None and e.blink is None for e in FESTIVE.values())


@pytest.mark.parametrize("icon", sorted(FESTIVE))
def test_icon_stays_inside_visible_and_not_cyan_at_every_frame(icon):
    anim = EyeAnimator(icon, seed=1)
    for t in TIMES:
        fr = anim.frame(t)
        assert fr.left == fr.right and not fr.overlays
        layer = render_expression_layer(fr.left, (), -1.0)
        assert layer[~expression_mask()].max() == 0
        assert _reserved_pixels(layer[::3, ::3]) == 0, t
        assert (layer.max(axis=2) > 0.3).sum() > 4000, t  # 任何一幀都看得到圖，不會剛好拍到空畫面


@pytest.mark.parametrize("icon", sorted(FESTIVE))
def test_camera_ring_is_never_covered(icon):
    fr = EyeAnimator(icon, seed=1).frame(1.0)
    for width in (7, 15):
        m, style = ring_mask(width), RingStyle.make(width_px=width)
        ref, _ = render_frame(EyeAnimator("neutral", seed=1).frame(1.0), DeviceState(True), 0.4, ring_style=style)
        for img in render_frame(fr, DeviceState(True), 0.4, ring_style=style):
            assert np.array_equal(img[m], ref[m])


def test_icons_look_different_from_each_other():
    imgs = [render_expression_layer(EyeAnimator(i, seed=1).frame(1.0).left) for i in FESTIVE]
    assert min(np.abs(a - b).mean() for i, a in enumerate(imgs) for b in imgs[:i]) > 0.02


@pytest.mark.parametrize("fps", [2, 5, 15])
def test_icon_comes_and_goes_within_a_frame_or_two(fps):
    anim = EyeAnimator("neutral", seed=1)
    anim.frame(0.0)
    anim.set_expression("festive_christmas", 1.0)
    shapes = [anim.frame(1.0 + k / fps).left for k in range(5 * fps)]
    bright = [p for p in shapes if p.shape == "festive_christmas" and p.brightness == 1.0]
    assert len(bright) >= 5 * fps - max(1, round(0.3 * fps))
    anim.set_expression("neutral", 6.0)
    assert anim.frame(6.5).left.shape == "iris"
