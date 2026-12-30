"""變形的數學與畫面。中文字型不在時，要畫字的測試略過。"""
import base64

import pytest
from duck_projector.content import ContentError, parse
from duck_projector.floor_sim import Floor, tuned_settings
from duck_projector.icons import ICONS
from duck_projector.preview import sample_jpeg
from duck_projector.render import THEMES, can_check, check_text, compose, draw_card, find_font, flat, font_problem, wrap
from duck_projector.settings import CHOICES, RANGES, Settings
from duck_projector.warp import apply, canvas_size, inverse, keystone, mul, placement

needs_font = pytest.mark.skipif(find_font() is None, reason="這台電腦沒有中文字型")
CORNERS = ((0, 0), (1, 0), (1, 1), (0, 1))
PANEL = (640, 480)
IMAGE = parse({"kind": "image", "jpeg_b64": base64.b64encode(sample_jpeg()).decode()})


def close(a, b, tol=1e-9):
    return all(abs(x - y) < tol for x, y in zip(a, b))


def test_no_keystone_is_identity():
    m = placement(Settings())
    assert all(close(apply(m, *p), p) for p in (*CORNERS, (0.3, 0.7)))


@pytest.mark.parametrize("v,h,want", [
    (50, 0, ((0.25, 0), (0.75, 0), (1, 1), (0, 1))),  # 正值縮上緣
    (-50, 0, ((0, 0), (1, 0), (0.75, 1), (0.25, 1))),
    (0, 50, ((0, 0), (1, 0.25), (1, 0.75), (0, 1))),  # 正值縮右緣
    (0, -50, ((0, 0.25), (1, 0), (1, 1), (0, 0.75))),
])
def test_keystone_corners(v, h, want):
    assert all(close(apply(keystone(v, h), *p), w) for p, w in zip(CORNERS, want))


@pytest.mark.parametrize("v", (-80, -30, 0, 80))
@pytest.mark.parametrize("h", (-80, 0, 45, 80))
def test_any_keystone_stays_convex_and_inside(v, h):
    q = [apply(keystone(v, h), *p) for p in CORNERS]
    assert all(-1e-9 <= c <= 1 + 1e-9 for p in q for c in p)
    turns = [(q[(i + 1) % 4][0] - q[i][0]) * (q[(i + 2) % 4][1] - q[(i + 1) % 4][1]) - (q[(i + 1) % 4][1] - q[i][1]) * (q[(i + 2) % 4][0] - q[(i + 1) % 4][0]) for i in range(4)]
    assert min(turns) > 0


def test_inverse():
    m = placement(Settings(keystone_v=40, keystone_h=-25, scale=60, shift_x=10))
    i = mul(m, inverse(m))
    assert all(close(apply(i, *p), p) for p in CORNERS)


def test_tuned_settings_make_a_true_rectangle_on_the_floor():
    """模擬的地面上：角是直角、比例和畫布一樣，而且縮放、位移之後還是。"""
    panel = (1280, 960)
    s = tuned_settings(panel, scale=60, shift_x=-15, shift_y=10)
    m = mul(Floor().matrix(), placement(s))
    a, b, c, d = (apply(m, *p) for p in CORNERS)
    ab, ad, dc = ((q[0] - p[0], q[1] - p[1]) for p, q in ((a, b), (a, d), (d, c)))
    assert close(ab, dc, 1e-3) and abs(ab[0] * ad[0] + ab[1] * ad[1]) < 1e-5  # 梯形只到 0.1%
    cw, ch = canvas_size(panel, s.aspect)
    ratio = (ad[0] ** 2 + ad[1] ** 2) ** 0.5 / (ab[0] ** 2 + ab[1] ** 2) ** 0.5
    assert abs(ratio / (ch / cw) - 1) < 0.01


def test_floor_model_matches_the_pod_readme():
    m = Floor().matrix()
    near, far = [apply(m, x, 1)[0] - apply(m, x, 0)[0] for x in (0, 1)]
    assert abs(near - 0.118) < 0.001 and abs(far - 0.365) < 0.002
    assert abs(apply(m, 1, 0.5)[1] - apply(m, 0, 0.5)[1] - 0.561) < 0.003


@pytest.mark.parametrize("panel,aspect,want", [((1280, 720), 1, (1280, 720)), ((1280, 720), 0.5, (1280, 360)), ((1280, 720), 4, (569, 1280))])
def test_canvas_size(panel, aspect, want):
    assert canvas_size(panel, aspect) == want


def test_settings_from_page_values():
    s = Settings.from_values({"projector.enabled": True, "projector.rotation": 90, "eyes.fps": 3, "projector.unknown": 1})
    assert s.enabled and s.rotation == 90 and s.hold_s == 60
    for name, (lo, hi) in RANGES.items():
        Settings(**{name: lo}), Settings(**{name: hi})
        for bad in (lo - 1, hi + 1, True, float("nan"), "1"):
            with pytest.raises(ValueError):
                Settings(**{name: bad})
    for name in CHOICES:
        with pytest.raises(ValueError):
            Settings(**{name: 45})
    with pytest.raises(ValueError):
        Settings(enabled=1)


def test_defaults_off_and_no_limit():
    s = Settings()
    assert not s.enabled and s.max_on_s == 0


def test_output_is_black_outside_the_picture():
    img = compose(IMAGE, Settings(scale=50, theme="light"), PANEL)
    assert img.size == PANEL and img.mode == "RGB"
    assert img.getpixel((5, 5)) == (0, 0, 0) and img.getpixel((630, 470)) == (0, 0, 0)
    assert img.getpixel((320, 240)) != (0, 0, 0)


def test_rotation_is_clockwise():
    """示範圖的綠地在下方：順時針轉 90 度後在左邊。"""
    def green(img, x, y):
        r, g, b = img.getpixel((x, y))
        return g > r + 20 and g > b + 20

    square = (480, 480)
    spots = {0: (240, 400), 90: (80, 240), 180: (240, 80), 270: (400, 240)}
    for rot, at in spots.items():
        assert green(flat(IMAGE, Settings(rotation=rot), square), *at), rot


@needs_font
def test_cards_stay_inside_and_use_the_theme():
    long = {"kind": "card", "title": "字" * 16, "lines": ["長" * 24] * 4, "icon": "info"}
    for size in ((640, 480), (1280, 270), (270, 1280)):
        for theme, (back, ink, _) in THEMES.items():
            img = draw_card(parse(long), size, theme)
            edge = [img.getpixel((x, y)) for x in range(size[0]) for y in (0, size[1] - 1)] + [img.getpixel((x, y)) for y in range(size[1]) for x in (0, size[0] - 1)]
            assert set(edge) == {back}
            assert ink in {c for _, c in img.getcolors(1 << 24)}


@needs_font
@pytest.mark.parametrize("icon", sorted(ICONS))
def test_every_icon_draws(icon):
    c = parse({"kind": "card", "title": "好", "icon": icon})
    plain = parse({"kind": "card", "title": "好"})
    assert draw_card(c, (320, 240), "dark").tobytes() != draw_card(plain, (320, 240), "dark").tobytes()


@needs_font
def test_missing_glyphs_are_found_not_guessed():
    """先確認這台的字型比對得出缺字；比對不出來是失敗，不是略過。"""
    assert can_check(find_font()) and font_problem() is None
    check_text(parse({"kind": "card", "title": "晚餐吃什麼？", "lines": ["18～22℃，記得帶傘。", "Meeting at 3 pm!", "　全形空白"]}))
    for where, card in (("title", {"title": "好\U0001f600"}), ("lines", {"title": "好", "lines": ["可以", "讚\U0001f44d"]})):
        with pytest.raises(ContentError) as e:
            check_text(parse({"kind": "card", **card}))
        assert (e.value.cause, e.value.where) == ("unsupported_char", where)


def test_missing_pillow_has_its_own_reason(monkeypatch):
    monkeypatch.setitem(__import__("sys").modules, "PIL.ImageFont", None)
    assert font_problem() == "renderer_missing"


@needs_font
def test_a_font_that_cannot_show_missing_glyphs_is_not_used(monkeypatch):
    monkeypatch.setattr("duck_projector.render._picture", lambda path, ch: ((1, 1), (0, 0), 1.0, ch.encode("utf-8", "surrogatepass")))
    assert font_problem() == "font_missing"


@needs_font
def test_wrap_keeps_words_and_loses_nothing():
    from duck_projector.render import _font

    f = _font(40)
    text = "下雨 18～22 度 Supercalifragilistic 記得帶傘"
    rows = wrap(text, f, 200)
    assert "".join(rows).replace(" ", "") == text.replace(" ", "")
    assert all(f.getlength(r) <= 200 for r in rows)
    assert wrap("Meeting at 3", f, f.getlength("Meeting a"))[0] == "Meeting"
