"""`tapgo places`／`tapgo where`：給 duck-link 的 `places`、`where`，輸出只有 id、代碼、布林、null（ADR-0032 §2.3）。

合成地圖（fixture）＋只回 drive-status 的假 duckd（mock）。A 線 duckd 和 Nous 端都還沒接這兩個指令。
"""

import json
import math
import re
import shutil

import pytest

from duck_nav import homebase as H
from duck_nav import tapgo as T

from conftest import MAP_PATH
from test_tapgo import Duckd, _cli

#: 合成地圖上離 hallway 直線約 1.06 m、但隔著牆（可通行距離約 3.6 m）的點
BEHIND_WALL = (2.5, 4.3)


def _set(tmp_path, duckd, x, y, extra=()):
    base = ["--map", str(MAP_PATH), "--state-dir", str(tmp_path)]
    code, _ = _cli(["pose", "set", *base, "--at", f"{x},{y},0", *extra], duckd)
    assert code == 0
    return base


def _where(base, duckd):
    code, (r,) = _cli(["where", *base], duckd)
    assert code == 0
    return r


def _only_ids(r, keys):
    """鍵集合固定；值只有字串、布林、null、字串清單；整份 JSON 掃不到數字（沒有座標、σ、距離）。"""
    assert set(r) == keys
    for v in r.values():
        assert v is None or isinstance(v, (bool, str)) or (isinstance(v, list) and all(isinstance(t, str) for t in v))
    assert not re.search(r"(?<![A-Za-z_])\d", json.dumps({k: v for k, v in r.items()}, ensure_ascii=False))


def test_places_lists_ids_only(tmp_path):
    code, (r,) = _cli(["places", "--map", str(MAP_PATH), "--state-dir", str(tmp_path)], Duckd())
    assert code == 0 and r["ok"] and r["mock"] is True
    assert r["places"] == list(T.load_map_with_home(MAP_PATH)[0].places) and "hallway" in r["places"]
    assert r["home"] is False  # 合成地圖沒有覆蓋檔：沒設充電座位置
    _only_ids(r, T.PLACES_KEYS)


def test_places_home_true_when_console_set_dock(tmp_path):
    p = tmp_path / "home.duckmap.json"
    shutil.copy(MAP_PATH, p)
    assert H.main(["set", "--map", str(p), "--at", "0.3,2.2", "--no-duckd-check"]) == 0
    code, (r,) = _cli(["places", "--map", str(p), "--state-dir", str(tmp_path)], Duckd())
    assert code == 0 and r["home"] is True
    _only_ids(r, T.PLACES_KEYS)


def test_places_does_not_need_duckd(tmp_path):
    d = Duckd()
    d.down = True
    code, (r,) = _cli(["places", "--map", str(MAP_PATH), "--state-dir", str(tmp_path)], d)
    assert code == 0 and r["places"]


def test_where_at_place(tmp_path, home):
    d = Duckd()
    p = home.places["hallway"]
    r = _where(_set(tmp_path, d, p.x + 0.05, p.y), d)
    assert r == {"ok": True, "localized": True, "at": "hallway", "near": "hallway", "why": None, "mock": True}
    _only_ids(r, T.WHERE_KEYS)


def test_where_near_but_not_at(tmp_path, home):
    d = Duckd()
    p = home.places["hallway"]
    r = _where(_set(tmp_path, d, p.x + 0.6, p.y), d)
    assert r["localized"] and r["at"] is None and r["near"] == "hallway"
    _only_ids(r, T.WHERE_KEYS)


def test_where_near_does_not_go_through_walls(tmp_path, home):
    """直線 1.06 m 但要繞 3.6 m 的 hallway 不算附近（ADR-0032：不讓 Nous 說成「我在某某旁邊」）。"""
    p = home.places["hallway"]
    assert math.hypot(p.x - BEHIND_WALL[0], p.y - BEHIND_WALL[1]) < T.NEAR_M
    d = Duckd()
    r = _where(_set(tmp_path, d, *BEHIND_WALL), d)
    assert r["localized"] and r["near"] != "hallway" and r["at"] is None
    _only_ids(r, T.WHERE_KEYS)


@pytest.mark.parametrize("case", ["no_file", "duckd_down", "moved", "too_uncertain"])
def test_where_unknown_never_guesses(tmp_path, home, case):
    d = Duckd()
    base = ["--map", str(MAP_PATH), "--state-dir", str(tmp_path)]
    p = home.places["hallway"]
    if case != "no_file":
        extra = ("--sigma-xy", "0.5") if case == "too_uncertain" else ()
        base = _set(tmp_path, d, p.x, p.y, extra)
    if case == "duckd_down":
        d.down = True
    if case == "moved":
        d.dist += 1.0  # 存檔後鏈輪又走了 1 m：有人開過或搬過
    r = _where(base, d)
    assert r["localized"] is False and r["at"] is None and r["near"] is None
    assert r["why"] == {"no_file": "no_file", "duckd_down": "duckd_unreachable", "moved": "moved",
                        "too_uncertain": "too_uncertain"}[case]
    _only_ids(r, T.WHERE_KEYS)


def test_where_and_places_take_no_lock_and_send_no_motion(tmp_path, home):
    sent = []
    d = Duckd()

    def duckd(req):
        sent.append(req)
        return d(req)

    p = home.places["hallway"]
    base = _set(tmp_path, d, p.x, p.y)
    with T.mission_lock(tmp_path):  # 有任務在跑也照樣回答（只讀）
        _where(base, duckd)
        _cli(["places", *base], duckd)
    assert sent and all(s == {"cmd": "drive-status"} for s in sent)
