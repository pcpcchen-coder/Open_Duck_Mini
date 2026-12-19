"""掃地機器人的房間向量圖 → `duck-map` 第 1 版（`.duckmap.json`）。

**真實的家的地圖不進 repo。** 這個工具在 Mac（或 Pi）本機把掃地機匯出的房間圖轉成導航用的地圖，
輸入與輸出都放在 repo 外（建議 Mac 的 `~/NousDuckPrivate/maps/`）。repo 裡只有合成的 fixture（`synthetic: true`）。

輸入一：掃地機的房間圖（來源檔名是 `duck_space.json`）。2026-12-19 在本機唯讀核對過真實檔案的**欄位名與形狀**（內容沒進 repo），
兩種寫法都支援：

| 欄位 | 真實檔案的寫法 | 也接受（合成 fixture 用的寫法） |
|---|---|---|
| 房間 | `rooms[]`：`id`（整數）、`outline_mm`、`floor_mm`（`[[x, y], …]`）、`outline_edge_types`（和外框點並排的類型碼字串） | `outline`、`floor`；點是 `[x, y]`、`[x, y, 類型碼]` 或 `{x, y, type}` |
| 門 | `doors[]`：`center_mm`、`width_mm`（還有 `rooms`、`codes`，**不讀**：`rooms` 不是房間 id） | 位置 `pos`／`position`／`center`／`xy`，寬 `width`／`width_est`／`opening`／`opening_mm` |
| 沒掃到的區域 | `unknown_rects[]`：`{id, group, mm: [[x, y] × 4], size_m}`，取四個角的外接長方形 | `[x0, y0, x1, y1]` 或 `{x0, y0, x1, y1}` |
| 其他 | `frame`（`unit`、`origin`、`y_axis`：真實檔案寫 Y 軸「照解碼朝上、和 App 的方向沒核對過」）、`bbox_mm`、`charger_mm`、面積統計 | **不讀** |

- 房間的類型碼目前只讀不用，門的位置以 `doors` 為準。
- 房間的 `name` 即使有也**不讀**。
- `unknown_rects` 預設當**禁區**（`no_go`）。

房間的名稱即使來源裡有，也**不會**寫進輸出：輸出的房間 ID 一律來自設定檔的 `room_ids`（代號），沒有對照的用 `room_01`、`room_02`…。

輸入二：補充設定檔（掃地機地圖沒有的東西；也放 repo 外）：

| 欄位 | 內容 |
|---|---|
| `map_version` | 輸出地圖的版本字串 |
| `synthetic` | 預設 false（真實地圖）。fixture 要寫 true |
| `transform` | `scale`（預設 0.001，公釐→公尺）、`flip_y`（預設 false；掃地機的 Y 軸方向**沒核對過**，可能上下顛倒）、`rotate_deg`、`translate_m`。順序：縮放 → 翻 Y → 旋轉 → 平移 |
| `room_ids` | 來源房間 id → 代號（`^[a-z0-9_]{1,48}$`）。哪個代號是哪個房間由使用者決定，對照只存在本機 |
| `places[]` | 目的地點（輸出座標，公尺）：`id`、`room`、`pose` `[x, y]` 或 `[x, y, yaw]` |
| `start` | 第一階段的固定起點（沒有標籤時的起始姿態）：`{"place": "start", "room": ..., "pose": [x, y, yaw]}`，輸出成一個 place |
| `no_stairs` | 使用者說活動範圍沒有樓梯或落差時寫 true；沒寫就要在 `extra_zones` 給 `stairs` 禁區，否則地圖驗證不過 |
| `unknown_as_no_go` | 預設 true |
| `extra_zones[]` | 另外的禁區（輸出座標）：`id`、`kind`、`rect` |
| `grid_resolution_m` | 預設 0.05 |
| `door_depth_m` | 門口在柵格上打通的深度（跨過牆厚），預設 0.40 |
| `door_room_max_m` | 門到房間地板多遠內算這扇門連著那個房間，預設 0.40 |

柵格：格子中心落在任何房間的地板多邊形或門口開口裡＝可走，其他（牆、地圖外、沒掃到的地方）＝占據。
房間的 `rect` 是地板多邊形的外接長方形（`duck-map` 第 1 版的房間只有長方形；L 形房間的外接長方形會和別的房間重疊，
`room_at` 回傳第一個符合的）。每個房間另外寫一個同名地點，放在房間地板裡離牆最遠的格子（避免 L 形房間的中心落在牆上）。

    python -m duck_nav.vacuum_import SRC.json CONFIG.json OUT.duckmap.json
    python -m duck_nav.vacuum_import SRC.json --describe      # 只印欄位與筆數，不印座標（回報用）
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from .mapfile import FORMAT, FORMAT_VERSION, ID_RE, MapError, parse_map

DOOR_POS_KEYS = ("center_mm", "pos", "position", "center", "xy")
DOOR_WIDTH_KEYS = ("width_mm", "width", "width_est", "opening", "opening_mm")
FLOOR_KEYS = ("floor_mm", "floor")
OUTLINE_KEYS = ("outline_mm", "outline")


class ImportError_(ValueError):
    """來源或設定檔不合格。訊息列出問題（不含座標）。"""


# ---------------------------------------------------------------- 座標轉換
@dataclass(frozen=True)
class Transform:
    scale: float = 0.001
    flip_y: bool = False
    rotate_deg: float = 0.0
    translate_m: tuple[float, float] = (0.0, 0.0)

    @classmethod
    def from_config(cls, d: dict | None) -> "Transform":
        d = d or {}
        t = d.get("translate_m", (0.0, 0.0))
        return cls(float(d.get("scale", 0.001)), bool(d.get("flip_y", False)), float(d.get("rotate_deg", 0.0)), (float(t[0]), float(t[1])))

    def apply(self, pts: np.ndarray) -> np.ndarray:
        p = np.asarray(pts, dtype=float).reshape(-1, 2) * self.scale
        if self.flip_y:
            p = p * np.array([1.0, -1.0])
        a = math.radians(self.rotate_deg)
        c, s = math.cos(a), math.sin(a)
        p = p @ np.array([[c, s], [-s, c]])
        return p + np.array(self.translate_m)

    def apply_len(self, v: float) -> float:
        return abs(float(v) * self.scale)


# ---------------------------------------------------------------- 讀來源
def _points(raw, what: str) -> np.ndarray:
    pts = []
    for p in raw or []:
        if isinstance(p, dict):
            pts.append((float(p["x"]), float(p["y"])))
        else:
            pts.append((float(p[0]), float(p[1])))
    if len(pts) < 3:
        raise ImportError_(f"{what}：多邊形少於 3 個點")
    return np.array(pts)


def _first(d: dict, keys, what: str):
    for k in keys:
        if k in d:
            return d[k]
    raise ImportError_(f"{what}：找不到 {'／'.join(keys)}（有的欄位：{sorted(d)}）")


@dataclass
class SrcRoom:
    src_id: str
    floor: np.ndarray  # 公尺，輸出座標
    outline: np.ndarray | None


def read_source(src: dict, tf: Transform) -> tuple[list[SrcRoom], list[tuple[np.ndarray, float]], list[tuple[float, float, float, float]]]:
    if not isinstance(src.get("rooms"), list) or not src["rooms"]:
        raise ImportError_(f"來源沒有 rooms（有的欄位：{sorted(src)}）")
    rooms = []
    for i, r in enumerate(src["rooms"]):
        sid = str(r.get("id", i))  # 真實檔案是整數；room_ids 的鍵用字串
        floor_raw = next((r[k] for k in FLOOR_KEYS + OUTLINE_KEYS if r.get(k)), None)
        if not floor_raw:
            raise ImportError_(f"第 {i + 1} 個房間沒有 floor_mm／floor／outline_mm／outline（有的欄位：{sorted(r)}）")
        floor = tf.apply(_points(floor_raw, f"第 {i + 1} 個房間的地板"))
        out_raw = next((r[k] for k in OUTLINE_KEYS if r.get(k)), None)
        outline = tf.apply(_points(out_raw, f"第 {i + 1} 個房間的外框")) if out_raw else None
        rooms.append(SrcRoom(sid, floor, outline))
    doors = []
    for i, d in enumerate(src.get("doors") or []):
        pos = _first(d, DOOR_POS_KEYS, f"第 {i + 1} 扇門")
        w = _first(d, DOOR_WIDTH_KEYS, f"第 {i + 1} 扇門")
        doors.append((tf.apply(np.array([[float(pos[0]), float(pos[1])]]))[0], tf.apply_len(w)))
    unknown = []
    for i, u in enumerate(src.get("unknown_rects") or []):
        if isinstance(u, dict) and "mm" in u:  # 真實檔案：四個角點
            c = tf.apply(np.array(u["mm"], dtype=float))
        else:
            if isinstance(u, dict):
                u = [u["x0"], u["y0"], u["x1"], u["y1"]]
            c = tf.apply(np.array([[u[0], u[1]], [u[2], u[1]], [u[2], u[3]], [u[0], u[3]]], dtype=float))
        unknown.append((float(c[:, 0].min()), float(c[:, 1].min()), float(c[:, 0].max()), float(c[:, 1].max())))
    return rooms, doors, unknown


def describe_source(src: dict) -> dict:
    """只有欄位與筆數（不含座標、名稱），回報用。"""
    rooms = src.get("rooms") or []
    out = {
        "top_level_keys": sorted(src),
        "rooms": len(rooms),
        "room_keys": sorted({k for r in rooms for k in r}),
        "outline_points": [len(next((r[k] for k in OUTLINE_KEYS if r.get(k)), [])) for r in rooms],
        "floor_points": [len(next((r[k] for k in FLOOR_KEYS if r.get(k)), [])) for r in rooms],
        "outline_point_shapes": sorted({(type(p).__name__ if isinstance(p, dict) else f"list[{len(p)}]") for r in rooms for p in next((r[k] for k in OUTLINE_KEYS if r.get(k)), [])}),
        "doors": len(src.get("doors") or []),
        "door_keys": sorted({k for d in (src.get("doors") or []) for k in d}),
        "unknown_rects": len(src.get("unknown_rects") or []),
    }
    codes = {str(p[2]) if not isinstance(p, dict) else str(p.get("type")) for r in rooms for p in (r.get("outline") or []) if isinstance(p, dict) or len(p) > 2}
    codes |= {str(c) for r in rooms for c in (r.get("outline_edge_types") or [])}
    out["outline_type_codes"] = sorted(codes)
    out["unknown_rect_keys"] = sorted({k for u in (src.get("unknown_rects") or []) if isinstance(u, dict) for k in u})
    return out


# ---------------------------------------------------------------- 幾何
def points_in_poly(xs: np.ndarray, ys: np.ndarray, poly: np.ndarray) -> np.ndarray:
    """奇偶規則的點在多邊形內（向量化）。xs、ys 同形狀。"""
    inside = np.zeros(xs.shape, dtype=bool)
    n = len(poly)
    for i in range(n):
        x1, y1 = poly[i]
        x2, y2 = poly[(i + 1) % n]
        cond = (y1 > ys) != (y2 > ys)
        with np.errstate(divide="ignore", invalid="ignore"):
            xin = (x2 - x1) * (ys - y1) / (y2 - y1) + x1
        inside ^= cond & (xs < xin)
    return inside


def _seg_dist(p: np.ndarray, a: np.ndarray, b: np.ndarray) -> float:
    ab = b - a
    t = float(np.clip(np.dot(p - a, ab) / max(float(np.dot(ab, ab)), 1e-12), 0.0, 1.0))
    return float(np.linalg.norm(p - (a + t * ab)))


def poly_distance(p: np.ndarray, poly: np.ndarray) -> float:
    """點到多邊形的距離（在裡面時為 0）。"""
    if points_in_poly(np.array([p[0]]), np.array([p[1]]), poly)[0]:
        return 0.0
    return min(_seg_dist(p, poly[i], poly[(i + 1) % len(poly)]) for i in range(len(poly)))


def nearest_edge_axis(p: np.ndarray, polys: list[np.ndarray]) -> str:
    """離門最近的牆邊方向：門板沿 x（牆是水平的）或 y。"""
    best, axis = math.inf, "x"
    for poly in polys:
        for i in range(len(poly)):
            a, b = poly[i], poly[(i + 1) % len(poly)]
            d = _seg_dist(p, a, b)
            if d < best:
                best = d
                axis = "x" if abs(b[0] - a[0]) >= abs(b[1] - a[1]) else "y"
    return axis


def _r(v: float, n: int = 3) -> float:
    return round(float(v), n)


# ---------------------------------------------------------------- 轉換
def convert(src: dict, cfg: dict) -> dict:
    tf = Transform.from_config(cfg.get("transform"))
    rooms, doors, unknown = read_source(src, tf)
    res = float(cfg.get("grid_resolution_m", 0.05))
    depth = float(cfg.get("door_depth_m", 0.40))
    near = float(cfg.get("door_room_max_m", 0.40))
    errs: list[str] = []

    # 房間代號。
    ids_cfg = cfg.get("room_ids") or {}
    room_ids = []
    for i, r in enumerate(rooms):
        rid = ids_cfg.get(r.src_id, f"room_{i + 1:02d}")
        if not ID_RE.match(rid):
            errs.append(f"room_ids 的代號 {rid!r} 不符合 ^[a-z0-9_]{{1,48}}$")
        room_ids.append(rid)
    if len(set(room_ids)) != len(room_ids):
        errs.append("房間代號重複")
    unused = set(ids_cfg) - {r.src_id for r in rooms}
    if unused:
        errs.append(f"room_ids 有 {len(unused)} 個來源 id 在來源裡找不到")

    # 範圍與柵格。
    allp = np.vstack([r.floor for r in rooms])
    margin = 2 * res
    x0 = math.floor((allp[:, 0].min() - margin) / res) * res
    y0 = math.floor((allp[:, 1].min() - margin) / res) * res
    x1 = math.ceil((allp[:, 0].max() + margin) / res) * res
    y1 = math.ceil((allp[:, 1].max() + margin) / res) * res
    w, h = int(round((x1 - x0) / res)), int(round((y1 - y0) / res))
    xs = x0 + (np.arange(w) + 0.5) * res
    ys = y0 + (np.arange(h) + 0.5) * res
    X, Y = np.meshgrid(xs, ys)
    room_masks = [points_in_poly(X, Y, r.floor) for r in rooms]
    free = np.zeros((h, w), dtype=bool)
    for m in room_masks:
        free |= m

    # 門：連著哪兩個房間、門板方向，柵格上打通。
    out_doors = []
    polys = [r.floor for r in rooms]
    for i, (p, width) in enumerate(doors):
        d = sorted((poly_distance(p, poly), k) for k, poly in enumerate(polys))
        close = [k for dist, k in d if dist <= near]
        if len(close) < 2:
            errs.append(f"第 {i + 1} 扇門：{near} m 內只找到 {len(close)} 個房間（門要連著兩個房間）")
            continue
        a, b = close[0], close[1]
        axis = nearest_edge_axis(p, [polys[a], polys[b]])
        out_doors.append({"id": f"door_{i + 1:02d}", "between": [room_ids[a], room_ids[b]], "center": [_r(p[0]), _r(p[1])], "width_m": _r(width), "axis": axis})
        half_w, half_d = width / 2, depth / 2
        if axis == "x":
            rx = (p[0] - half_w, p[1] - half_d, p[0] + half_w, p[1] + half_d)
        else:
            rx = (p[0] - half_d, p[1] - half_w, p[0] + half_d, p[1] + half_w)
        free |= (X >= rx[0]) & (X <= rx[2]) & (Y >= rx[1]) & (Y <= rx[3])

    # 禁區。
    zones = []
    if cfg.get("unknown_as_no_go", True):
        for i, u in enumerate(unknown):
            zones.append({"id": f"unknown_{i + 1:02d}", "kind": "no_go", "rect": [_r(v) for v in u]})
    for z in cfg.get("extra_zones") or []:
        zones.append({"id": z["id"], "kind": z["kind"], "rect": [float(v) for v in z["rect"]]})

    # 房間 rect 與每個房間的地點（地板裡離牆最遠的可走格）。
    dist = _free_distance(free, res)
    in_zone = np.zeros_like(free)
    for z in zones:
        zr = z["rect"]
        in_zone |= (X >= zr[0]) & (X <= zr[2]) & (Y >= zr[1]) & (Y <= zr[3])
    out_rooms, places = [], []
    for rid, r, m in zip(room_ids, rooms, room_masks):
        out_rooms.append({"id": rid, "rect": [_r(r.floor[:, 0].min()), _r(r.floor[:, 1].min()), _r(r.floor[:, 0].max()), _r(r.floor[:, 1].max())]})
        cand = np.where(m & free & ~in_zone, dist, -1.0)
        if cand.max() <= 0:
            errs.append(f"房間 {rid}：地板裡沒有可走、不在禁區的格子")
            continue
        row, col = np.unravel_index(int(np.argmax(cand)), cand.shape)
        places.append({"id": rid, "room": rid, "pose": [_r(xs[col]), _r(ys[row])]})
    for p in cfg.get("places") or []:
        places.append({"id": p["id"], "room": p["room"], "pose": [float(v) for v in p["pose"]]})
    st = cfg.get("start")
    if st:
        places.append({"id": st.get("place", "start"), "room": st["room"], "pose": [float(v) for v in st["pose"]]})

    if errs:
        raise ImportError_("；".join(errs))
    doc = {
        "format": FORMAT,
        "format_version": FORMAT_VERSION,
        "map_version": str(cfg.get("map_version", "imported")),
        "synthetic": bool(cfg.get("synthetic", False)),
        "description": "由掃地機的房間圖匯入（duck_nav.vacuum_import）；沒有標籤、沒有充電座" + ("；合成的 fixture" if cfg.get("synthetic") else "；真實地圖，不進 repo"),
        "bounds": [_r(x0), _r(y0), _r(x1), _r(y1)],
        "rooms": out_rooms,
        "doors": out_doors,
        "places": places,
        "zones": zones,
        "tags": [],
        "dock": None,
        "grid": {"resolution_m": res, "origin": [_r(x0), _r(y0)], "width": w, "height": h, "rows": ["".join("." if v else "#" for v in row) for row in free]},
    }
    if cfg.get("no_stairs"):
        doc["no_stairs"] = True
    try:
        parse_map(doc)
    except MapError as e:
        raise ImportError_(f"轉出來的地圖驗證不過：{e}") from e
    return doc


def _free_distance(free: np.ndarray, res: float) -> np.ndarray:
    """每個可走格到最近占據格的距離（m，城市街區距離的近似；只拿來挑地點）。"""
    INF = 10**9
    d = np.where(free, INF, 0).astype(np.int64)
    h, w = d.shape
    for i in range(h):  # 前向
        for j in range(w):
            if d[i, j]:
                up = d[i - 1, j] + 1 if i else 1
                left = d[i, j - 1] + 1 if j else 1
                d[i, j] = min(d[i, j], up, left)
    for i in range(h - 1, -1, -1):  # 後向
        for j in range(w - 1, -1, -1):
            if d[i, j]:
                dn = d[i + 1, j] + 1 if i < h - 1 else 1
                rt = d[i, j + 1] + 1 if j < w - 1 else 1
                d[i, j] = min(d[i, j], dn, rt)
    return d * res


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m duck_nav.vacuum_import", description=__doc__.splitlines()[0])
    ap.add_argument("src", type=Path, help="掃地機的房間圖（duck_space.json）")
    ap.add_argument("config", type=Path, nargs="?", help="補充設定檔")
    ap.add_argument("out", type=Path, nargs="?", help="輸出的 .duckmap.json")
    ap.add_argument("--describe", action="store_true", help="只印來源的欄位與筆數（不含座標、名稱）")
    a = ap.parse_args(argv)
    src = json.loads(a.src.read_text(encoding="utf-8"))
    if a.describe:
        print(json.dumps(describe_source(src), ensure_ascii=False, indent=1))
        return 0
    if a.config is None or a.out is None:
        ap.error("要給 config 與 out（或用 --describe）")
    cfg = json.loads(a.config.read_text(encoding="utf-8"))
    try:
        doc = convert(src, cfg)
    except ImportError_ as e:
        print(f"匯入失敗：{e}", file=sys.stderr)
        return 1
    a.out.write_text(json.dumps(doc, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(f"寫入 {a.out}：房間 {len(doc['rooms'])}、門 {len(doc['doors'])}、地點 {len(doc['places'])}、禁區 {len(doc['zones'])}、柵格 {doc['grid']['width']}×{doc['grid']['height']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
