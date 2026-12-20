"""鴨子的家（充電座）放在哪：貼齊牆面、推出起點與「家附近的目的地」、檢查、存成地圖旁的覆蓋檔（ADR-0028 §2.7）。

使用者要能在控制台網頁改鴨子的家（2026-12-20）。規則只放這裡一份；控制台不 import 這個模組（依賴分開），
用命令列、JSON 進出呼叫：

    python -m duck_nav.homebase show  --map M.duckmap.json
    python -m duck_nav.homebase check --map M.duckmap.json --at X,Y[,YAW]
    python -m duck_nav.homebase set   --map M.duckmap.json --at X,Y[,YAW] [--socket S | --no-duckd-check]
    python -m duck_nav.homebase serve --map M.duckmap.json   # 常駐：stdin 一行 {"at": [x, y] 或 [x, y, yaw]}，stdout 一行 check 結果

- `serve` 給拖曳時用：Pi 上每次開新行程光載入 numpy 就要一段時間（README 有量測），常駐只載入一次地圖與代價圖。
  `serve` 只做 check（不寫檔）；寫入一律用 `set`（一次一個行程，會問 duckd）。stdin 關掉就結束。

- `--at`：使用者點的位置（m，地圖座標）。有 YAW（rad，**鴨子停好時面向的方向**＝離開牆的方向）就沿反方向找牆；
  沒有就在四個軸向找最近的牆，背牆、面朝外。
- 輸出：stdout 一個 JSON 物件，`ok` true／false；`errors`、`warnings` 是 `{code, message}` 清單，`message` 是中文，頁面照顯示。
  結束碼：0 通過（set：已寫入）、1 檢查沒過（set：沒寫）、2 用法或地圖讀不了（`error`）。
- **不寫 log**：地圖幾何與位置只寫到 stdout 給呼叫的人，不印到 stderr、不記檔（真實地圖是私人資料）。

覆蓋檔：地圖旁的 `<名稱>.home.json`（`home.duckmap.json` → `home.home.json`），不改寫地圖本體，
所以 Pi 上的地圖和 Mac 上那份可以保持一模一樣。執行器（`runner.py`）載入地圖時有這個檔就套上去：
地點 `start`（起點）與 `home_spot`（家附近的目的地，回「家」用）被覆蓋檔的值取代。

幾何（充電座尺寸取自 `hardware/dock/cad/dock_cad/params.py`，同合成的家）：
- 牆點：充電座背板貼牆的那一點（中線上）。
- 充電座佔地：從牆往前 `DOCK_DEPTH_M`、左右各 `DOCK_HALF_W_M`（含扶手）。這塊要是空地、不在禁區裡。
- 起點：牆點往前 `DOCK_DEPTH_M + START_GAP_M`（充電座前約 40 cm）、面朝外（背對充電座），這裡是任務出發的位置。
- 家附近的目的地：起點可以當目的地（不在禁區保留邊界、沒擋住）就用起點；不行就在起點附近
  （`SPOT_SEARCH_M` 內）找最近、規劃得到的點，朝向同起點。
- 檢查：起點到地圖上每個地點（不含 start、home_spot 與地圖 dock 段的舊充電座地點）都要規劃得通（第一階段的規劃半徑，`tracks_legless` 設定檔）。

驗證層級：單元測試（合成地圖）。沒在真實地圖、Pi、實機上跑過。
"""

from __future__ import annotations

import argparse
import json
import math
import os
import shutil
import socket
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

from .chassis import load_chassis
from .mapfile import DuckMap, MapError, parse_map
from .planner import CostMap, PlanError, plan_path

FORMAT = "duck-home"
FORMAT_VERSION = 1

#: 充電座：背板貼牆到扶手前緣的深度、含扶手的半寬（hardware/dock：牆→觸點 0.07 m、觸點→扶手前緣 0.136 m、扶手外側 ±0.181 m）。
DOCK_DEPTH_M = 0.206
DOCK_HALF_W_M = 0.181
#: 起點在充電座前緣再往前多遠（使用者 2026-12-20：充電座前約 40 cm、背對充電座）。
START_GAP_M = 0.40
#: 點的位置離牆最多多遠還算「貼這面牆」。
SNAP_MAX_M = 0.8
#: 起點不能當目的地時，在起點附近多遠內找家附近的目的地。
SPOT_SEARCH_M = 1.5
#: 找家附近的目的地時最多試幾個候選（每個都要規劃一次，限制耗時）。
SPOT_MAX_TRIES = 40

PLACE_START = "start"
PLACE_SPOT = "home_spot"

REASONS_ZH = {
    "on_obstacle": "點在牆或家具上：請點在空地上、靠牆的地方",
    "no_wall": "附近找不到牆：充電座要靠牆放（點的位置離牆最多 {snap:.1f} m）",
    "dock_overlaps_obstacle": "充電座會壓到家具或牆（地圖上這塊不是空地）",
    "dock_in_zone": "充電座會放進禁區或沒掃到的區域",
    "outside_map": "點在地圖外面",
    "start_blocked": "起點（充電座前約 40 cm）被擋住，鴨子停不進去",
    "start_in_zone_margin": "起點離禁區太近，不能當目的地；回家改用旁邊的「家附近的目的地」",
    "no_home_spot": "起點附近找不到可以當目的地的點",
    "unreachable": "從起點到「{place}」規劃不通（{why}）",
    "home_file_unreadable": "鴨子的家設定檔讀不了（{why}），請重新放一次鴨子的家",
    "write_verify_failed": "寫入後讀回來的內容不一致，鴨子的家可能沒有存好，請再存一次",
    "map_version_mismatch": "覆蓋檔是給另一版地圖的（{have}，現在是 {want}），請重新放一次鴨子的家",
    "mission_running": "導航任務正在跑，不能改鴨子的家（等任務結束再改）",
    "mission_lock_unreadable": "讀不到導航的任務鎖（權限不對？），不知道有沒有任務在跑，先不改",
    "duckd_unreachable": "連不上 duckd，不知道有沒有導航任務在跑，所以不寫（在沒有 duckd 的電腦上用 --no-duckd-check）",
}
PLAN_WHY_ZH = {"forbidden": "目的地在禁區的保留邊界內", "blocked": "被擋住", "door_closed": "門關著", "unknown_place": "沒有這個地點"}


def _msg(code: str, **kw) -> dict:
    return {"code": code, "message": REASONS_ZH[code].format(snap=SNAP_MAX_M, **kw), **({"detail": kw} if kw else {})}


@dataclass
class HomeResult:
    ok: bool
    dock_wall: tuple[float, float, float] | None = None  # 牆點 x, y 與鴨子面向
    start: tuple[float, float, float] | None = None
    home_spot: tuple[float, float, float] | None = None
    dock_outline: list[tuple[float, float]] = field(default_factory=list)  # 充電座佔地四角（畫圖用）
    reachable: dict[str, bool] = field(default_factory=dict)
    errors: list[dict] = field(default_factory=list)
    warnings: list[dict] = field(default_factory=list)

    def to_json(self) -> dict:
        r = lambda p: None if p is None else [round(v, 4) for v in p]  # noqa: E731
        return {
            "ok": self.ok,
            "dock_wall": r(self.dock_wall),
            "start": r(self.start),
            "home_spot": r(self.home_spot),
            "dock_outline": [r(p) for p in self.dock_outline],
            "reachable": self.reachable,
            "errors": self.errors,
            "warnings": self.warnings,
        }


def home_path(map_path: str | Path) -> Path:
    """地圖旁的覆蓋檔路徑：`x.duckmap.json` → `x.home.json`。"""
    p = Path(map_path)
    stem = p.name[: -len(".duckmap.json")] if p.name.endswith(".duckmap.json") else p.stem
    return p.with_name(f"{stem}.home.json")


def cost_map(duck_map: DuckMap, chassis: str = "tracks_legless") -> CostMap:
    return CostMap(duck_map, load_chassis(chassis).nav_config().planner)


# ------------------------------------------------------------------ 幾何


def _occ(cm: CostMap, x: float, y: float) -> bool:
    r, c = cm.grid.cell(x, y)
    return (not cm.grid.inside(r, c)) or bool(cm.grid.occ[r, c])


def _wall_along(cm: CostMap, x: float, y: float, back: float) -> float | None:
    """從 (x, y) 往 `back` 方向走，碰到佔據格前的最後空位離起點多遠（m）；`SNAP_MAX_M` 內沒碰到回 None。"""
    step = cm.grid.resolution / 4
    bx, by = math.cos(back), math.sin(back)
    d = 0.0
    while d <= SNAP_MAX_M + 1e-9:
        if _occ(cm, x + bx * (d + step), y + by * (d + step)):
            return d
        d += step
    return None


def snap_to_wall(cm: CostMap, x: float, y: float, yaw: float | None = None) -> tuple[float, float, float] | None:
    """回傳 (牆點 x, 牆點 y, 鴨子面向)。給 yaw 就沿反方向找牆；沒給就在四個軸向找最近的牆。"""
    if _occ(cm, x, y):
        return None
    yaws = [yaw] if yaw is not None else [0.0, math.pi / 2, math.pi, -math.pi / 2]
    best = None
    for f in yaws:
        d = _wall_along(cm, x, y, f + math.pi)
        if d is not None and (best is None or d < best[0]):
            best = (d, f)
    if best is None:
        return None
    d, f = best
    return (x - d * math.cos(f), y - d * math.sin(f), math.atan2(math.sin(f), math.cos(f)))


def _outline(wall: tuple[float, float, float]) -> list[tuple[float, float]]:
    x, y, f = wall
    fx, fy = math.cos(f), math.sin(f)
    lx, ly = -fy, fx
    return [(x + a * fx + b * lx, y + a * fy + b * ly) for a, b in ((0, -DOCK_HALF_W_M), (DOCK_DEPTH_M, -DOCK_HALF_W_M),
                                                                    (DOCK_DEPTH_M, DOCK_HALF_W_M), (0, DOCK_HALF_W_M))]


def _footprint_problem(cm: CostMap, wall: tuple[float, float, float]) -> str | None:
    x, y, f = wall
    fx, fy = math.cos(f), math.sin(f)
    lx, ly = -fy, fx
    res = cm.grid.resolution / 2
    na, nb = int(DOCK_DEPTH_M / res) + 1, int(2 * DOCK_HALF_W_M / res) + 1
    for i in range(na + 1):
        a = min(DOCK_DEPTH_M, 0.02 + i * res)  # 離牆 2 cm 起算（牆點本身貼著牆）
        for j in range(nb + 1):
            b = -DOCK_HALF_W_M + min(2 * DOCK_HALF_W_M, j * res)
            px, py = x + a * fx + b * lx, y + a * fy + b * ly
            r, c = cm.grid.cell(px, py)
            if cm.grid.inside(r, c) and cm.zone_raw[r, c]:
                return "dock_in_zone"
            if _occ(cm, px, py):
                return "dock_overlaps_obstacle"
    return None


def _plan_ok(cm: CostMap, a, b) -> str | None:
    try:
        plan_path(cm, a, b)
        return None
    except PlanError as e:
        return e.reason


def _find_spot(cm: CostMap, start: tuple[float, float, float]) -> tuple[float, float, float] | None:
    g = cm.grid
    sx, sy, f = start
    n = int(SPOT_SEARCH_M / g.resolution)
    r0, c0 = g.cell(sx, sy)
    cands = []
    for dr in range(-n, n + 1):
        for dc in range(-n, n + 1):
            r, c = r0 + dr, c0 + dc
            if dr * dr + dc * dc > n * n or not g.inside(r, c) or cm.blocked(r, c):
                continue
            x, y = g.center(r, c)
            cands.append((math.hypot(x - sx, y - sy), x, y))
    cands.sort()
    for _, x, y in cands[:SPOT_MAX_TRIES]:
        if _plan_ok(cm, (sx, sy), (x, y)) is None:
            return (x, y, f)
    return None


def evaluate(duck_map: DuckMap, x: float, y: float, yaw: float | None = None, cm: CostMap | None = None) -> HomeResult:
    """`check` 的本體：貼牆、算起點與家附近的目的地、檢查。不寫任何東西。"""
    cm = cm or cost_map(duck_map)
    res = HomeResult(ok=False)
    b = duck_map.bounds
    if not (b[0] <= x <= b[2] and b[1] <= y <= b[3]):
        res.errors.append(_msg("outside_map"))
        return res
    if _occ(cm, x, y):
        res.errors.append(_msg("on_obstacle"))
        return res
    wall = snap_to_wall(cm, x, y, yaw)
    if wall is None:
        res.errors.append(_msg("no_wall"))
        return res
    res.dock_wall = wall
    res.dock_outline = _outline(wall)
    prob = _footprint_problem(cm, wall)
    if prob:
        res.errors.append(_msg(prob))
    k = DOCK_DEPTH_M + START_GAP_M
    start = (wall[0] + k * math.cos(wall[2]), wall[1] + k * math.sin(wall[2]), wall[2])
    res.start = start
    r, c = cm.grid.cell(start[0], start[1])
    if (not cm.grid.inside(r, c)) or cm.static[r, c]:
        res.errors.append(_msg("start_blocked"))
        return res
    if cm.forbidden_xy(start[0], start[1]):
        res.warnings.append(_msg("start_in_zone_margin"))
        spot = _find_spot(cm, start)
    else:
        spot = start
    if spot is None:
        res.errors.append(_msg("no_home_spot"))
    res.home_spot = spot
    # 不列：起點、家附近的目的地（覆蓋檔自己的點），以及地圖 dock 段指到的舊充電座地點（家搬走後使用者看不懂；J 線建議）
    skip = {PLACE_START, PLACE_SPOT} | ({duck_map.dock.place} if duck_map.dock is not None else set())
    for pid, p in duck_map.places.items():
        if pid in skip:
            continue
        why = _plan_ok(cm, start[:2], (p.x, p.y))
        res.reachable[pid] = why is None
        if why is not None:
            res.errors.append(_msg("unreachable", place=pid, why=PLAN_WHY_ZH.get(why, why)))
    res.ok = not res.errors
    return res


# ------------------------------------------------------------------ 覆蓋檔


def read_home(path: str | Path) -> dict | None:
    """讀覆蓋檔；沒有檔案回 None。檔案是空的、JSON 壞了、格式或欄位不對：丟 ValueError（MapError 也是）。
    執行器遇到這種情況拒絕啟動（不悄悄退回地圖本體的 start）；show／check／set／serve 不因為它失敗。"""
    p = Path(path)
    if not p.exists():
        return None
    d = json.loads(p.read_text(encoding="utf-8"))
    if not isinstance(d, dict):
        raise MapError(f"{p.name} 不是 JSON 物件")
    if d.get("format") != FORMAT or d.get("format_version") != FORMAT_VERSION:
        raise MapError(f"{p.name} 不是 {FORMAT} v{FORMAT_VERSION}")
    for k in ("map_version", "dock_wall", "start", "home_spot"):
        if k not in d:
            raise MapError(f"{p.name} 缺欄位 {k}")
    if not isinstance(d["map_version"], str):
        raise MapError(f"{p.name} 的 map_version 要是字串")
    for k in ("dock_wall", "start", "home_spot"):
        v = d[k]
        if not (isinstance(v, list) and len(v) == 3 and all(isinstance(t, (int, float)) and not isinstance(t, bool)
                                                            and math.isfinite(t) for t in v)):
            raise MapError(f"{p.name} 的 {k} 要是 [x, y, yaw]")
    return d


def apply_home(doc: dict, home: dict) -> dict:
    """把覆蓋檔套到地圖 dict（還沒 parse）：地點 start、home_spot 換成覆蓋檔的值。map_version 不同就丟 MapError。"""
    if home["map_version"] != doc.get("map_version"):
        raise MapError(REASONS_ZH["map_version_mismatch"].format(have=home["map_version"], want=doc.get("map_version")))
    m = parse_map(doc)
    out = dict(doc)
    places = [p for p in doc["places"] if p.get("id") not in (PLACE_START, PLACE_SPOT)]
    for pid in (PLACE_START, PLACE_SPOT):
        x, y, yaw = home[pid]
        room = m.room_at(x, y)
        if room is None:
            raise MapError(f"覆蓋檔的 {pid} 不在任何房間裡")
        places.append({"id": pid, "room": room, "pose": [x, y, yaw]})
    out["places"] = places
    return out


def load_map_with_home(map_path: str | Path, home: str | Path | None = None) -> tuple[DuckMap, Path | None]:
    """載入地圖；旁邊有覆蓋檔（或指定 `home`）就套上去。回傳 (地圖, 用到的覆蓋檔或 None)。"""
    doc = json.loads(Path(map_path).read_text(encoding="utf-8"))
    hp = Path(home) if home else home_path(map_path)
    h = read_home(hp)
    if h is None:
        if home:
            raise MapError(f"找不到覆蓋檔 {hp}")
        return parse_map(doc), None
    return parse_map(apply_home(doc, h)), hp


def _atomic_write(path: Path, text: str) -> None:
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise
    _fsync_dir(path.parent)


def _fsync_dir(d: Path) -> None:
    """改名之後對目錄 fsync，斷電時改名本身也留得住；做不到的平台（或檔案系統）忽略。"""
    try:
        fd = os.open(str(d), os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


BACKUPS_KEPT = 5


def write_home(map_path: str | Path, doc_version: str, res: HomeResult, now: float | None = None) -> Path:
    """原子寫入覆蓋檔（0600）；原本有檔就先備份成 `.bak-<時間>`，保留最新 `BACKUPS_KEPT` 份。"""
    hp = home_path(map_path)
    now = time.time() if now is None else now
    if hp.exists():
        bak = hp.with_name(f"{hp.name}.bak-{time.strftime('%Y%m%d-%H%M%S', time.localtime(now))}")
        shutil.copy2(hp, bak)
        os.chmod(bak, 0o600)
        baks = sorted(hp.parent.glob(f"{hp.name}.bak-*"))
        for old in baks[:-BACKUPS_KEPT]:
            old.unlink()
    j = res.to_json()
    body = {"format": FORMAT, "format_version": FORMAT_VERSION, "map_version": doc_version,
            "dock_wall": j["dock_wall"], "start": j["start"], "home_spot": j["home_spot"],
            "updated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(now))}
    _atomic_write(hp, json.dumps(body, ensure_ascii=False, indent=1) + "\n")
    return hp


# ------------------------------------------------------------------ 導航任務在不在跑


def mission_running(socket_path: str, timeout: float = 1.0) -> bool | None:
    """問 duckd 的 `drive-status`：`owner.source` 是 mission → True；不是 → False；連不上或讀不懂 → None。
    執行器只在啟動時讀一次覆蓋檔，所以任務中途改不會影響正在跑的任務；這裡擋下是避免「改了以為生效」的誤會。"""
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(timeout)
            s.connect(socket_path)
            s.sendall(b'{"cmd": "drive-status"}\n')
            buf = b""
            while not buf.endswith(b"\n"):
                chunk = s.recv(65536)
                if not chunk:
                    break
                buf += chunk
        rep = json.loads(buf.decode("utf-8"))
    except (OSError, ValueError):
        return None
    owner = rep.get("owner") if isinstance(rep, dict) else None
    return bool(isinstance(owner, dict) and owner.get("source") == "mission")


# ------------------------------------------------------------------ show


def geometry(duck_map: DuckMap) -> dict:
    """畫圖要的幾何。只給呼叫的人（本機控制台），不要寫進 log。"""
    g = duck_map.grid
    rows = ["".join("#" if v else "." for v in row) for row in g.occ]
    return {
        "map_version": duck_map.map_version,
        "synthetic": duck_map.synthetic,
        "bounds": list(duck_map.bounds),
        "grid": {"resolution_m": g.resolution, "origin": list(g.origin), "width": g.occ.shape[1], "height": g.occ.shape[0],
                 "encoding": "rows-bottom-up", "rows": rows},
        "rooms": [{"id": r.id, "rect": list(r.rect)} for r in duck_map.rooms.values()],
        "doors": [{"id": d.id, "center": list(d.center), "width_m": d.width_m, "axis": d.axis} for d in duck_map.doors.values()],
        "zones": [{"id": z.id, "kind": z.kind, "rect": list(z.rect)} for z in duck_map.zones.values()],
        "places": [{"id": p.id, "room": p.room, "pose": [p.x, p.y] + ([p.yaw] if p.yaw is not None else [])}
                   for p in duck_map.places.values()],
        "dock_size_m": {"depth": DOCK_DEPTH_M, "half_width": DOCK_HALF_W_M, "start_gap": START_GAP_M},
    }


# ------------------------------------------------------------------ 命令列


def _parse_at(s: str) -> tuple[float, float, float | None]:
    v = [float(t) for t in s.split(",")]
    if len(v) not in (2, 3) or not all(math.isfinite(t) for t in v):
        raise ValueError("--at 要是 X,Y 或 X,Y,YAW")
    return v[0], v[1], (v[2] if len(v) == 3 else None)


def _out(obj: dict) -> None:
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")


def _serve(base: DuckMap, stdin=None, stdout=None) -> int:
    stdin = stdin or sys.stdin
    stdout = stdout or sys.stdout
    cm = cost_map(base)
    for line in stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
            at = req["at"]
            if not isinstance(at, list) or len(at) not in (2, 3):
                raise ValueError("at 要是 [x, y] 或 [x, y, yaw]")
            x, y = float(at[0]), float(at[1])
            yaw = float(at[2]) if len(at) == 3 else None
            if not all(math.isfinite(v) for v in (x, y) + ((yaw,) if yaw is not None else ())):
                raise ValueError("at 要是有限的數字")
            out = evaluate(base, x, y, yaw, cm=cm).to_json()
            if "id" in req:
                out["id"] = req["id"]
        except (ValueError, KeyError, TypeError) as exc:
            out = {"ok": False, "error": {"code": "bad_input", "message": str(exc)}}
        stdout.write(json.dumps(out, ensure_ascii=False) + "\n")
        stdout.flush()
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m duck_nav.homebase", description="鴨子的家（充電座）放在哪：show／check／set，JSON 輸出")
    ap.add_argument("action", choices=["show", "check", "set", "serve"])
    ap.add_argument("--map", required=True, type=Path, help="本機的 .duckmap.json（覆蓋檔放在旁邊）")
    ap.add_argument("--at", help="X,Y[,YAW]：使用者點的位置（m）與鴨子停好時的面向（rad，可省略）")
    ap.add_argument("--socket", default=os.environ.get("DUCKD_SOCKET", "/run/duckd/duckd.sock"))
    ap.add_argument("--no-duckd-check", action="store_true", help="set 時不問 duckd 有沒有任務在跑（沒有 duckd 的電腦用）")
    ap.add_argument("--state-dir", type=Path, default=None,
                    help="任務鎖的目錄（預設 ~/duck/nav/state，ADR-0030 §4.4）：有任務拿著鎖就不寫")
    a = ap.parse_args(argv)
    try:
        doc = json.loads(a.map.read_text(encoding="utf-8"))
        base = parse_map(doc)
        hp = home_path(a.map)
        if a.action == "serve":
            return _serve(base)
        if a.action == "show":
            out = {"ok": True, "geometry": geometry(base), "home": None, "home_file": hp.name, "warnings": []}
            try:
                home = read_home(hp)
            except (OSError, ValueError) as exc:  # 空檔、壞 JSON、欄位不對：照樣給地圖，讓使用者重放一次
                home = None
                out["warnings"].append(_msg("home_file_unreadable", why=_why(exc)))
            if home is not None:
                if home["map_version"] != base.map_version:
                    out["warnings"].append(_msg("map_version_mismatch", have=home["map_version"], want=base.map_version))
                else:
                    out["home"] = {k: home[k] for k in ("dock_wall", "start", "home_spot", "updated_at") if k in home}
                    out["home"]["dock_outline"] = [[round(v, 4) for v in p] for p in _outline(tuple(home["dock_wall"]))]
            _out(out)
            return 0
        if not a.at:
            raise ValueError("check／set 要給 --at X,Y[,YAW]")
        x, y, yaw = _parse_at(a.at)
    except (OSError, ValueError, KeyError, MapError) as exc:
        _out({"ok": False, "error": {"code": "bad_input", "message": str(exc)}})
        return 2
    res = evaluate(base, x, y, yaw)
    out = res.to_json()
    if a.action == "check" or not res.ok:
        out["written"] = False
        _out(out)
        return 0 if res.ok else 1
    from .tapgo import DEFAULT_STATE_DIR, mission_locked  # 延後 import：tapgo 也 import 這個模組

    locked = mission_locked(a.state_dir or DEFAULT_STATE_DIR)
    if locked is not False:
        # 任務還沒送出第一筆 drive-cmd 時 owner 是空的，只問 duckd 會漏（ADR-0028 §2.7 的空窗）；鎖檔補上
        out["ok"] = False
        out["errors"].append(_msg("mission_running" if locked else "mission_lock_unreadable"))
        out["written"] = False
        _out(out)
        return 1
    if not a.no_duckd_check:
        running = mission_running(a.socket)
        if running is None or running:
            out["ok"] = False
            out["errors"].append(_msg("duckd_unreachable" if running is None else "mission_running"))
            out["written"] = False
            _out(out)
            return 1
    try:
        old = read_home(hp)
    except (OSError, ValueError):
        old = None  # 壞掉的舊檔照樣先備份再蓋掉
    path = write_home(a.map, base.map_version, res)
    # 回讀：讀回來和要寫的一樣才算寫好（AIOS 的 confirmed 語意）
    want = {k: out[k] for k in ("dock_wall", "start", "home_spot")}
    try:
        back = read_home(path)
    except (OSError, ValueError):
        back = None
    if back is None or back["map_version"] != base.map_version or any(back[k] != want[k] for k in want):
        out["ok"] = False
        out["errors"].append(_msg("write_verify_failed"))
        out["written"] = False
        _out(out)
        return 1
    out["written"] = True
    out["changed"] = old is None or old.get("map_version") != base.map_version or any(old[k] != want[k] for k in want)
    out["home_file"] = path.name
    _out(out)
    return 0


def _why(exc: Exception) -> str:
    """覆蓋檔讀不了的原因，只說種類，不帶檔案內容。"""
    if isinstance(exc, MapError):
        return str(exc)
    if isinstance(exc, json.JSONDecodeError):
        return "空檔或不是 JSON" if exc.doc.strip() == "" else "JSON 格式壞了"
    return type(exc).__name__


if __name__ == "__main__":
    sys.exit(main())
