"""履帶台架 CLI：`python -m duck_tracks <子指令>`。

在筆電上透過 USB 舵機驅動板控制兩顆輪模式的 STS3215。不在鴨子的 Pi 上跑、不經過 duckd。
加 `--sim` 用模擬匯流排（mock），不需要硬體。驗證層級：單元測試＋模擬匯流排；實機只有架空（2026-12-19 台架 T1～T4、T4b），**沒有落地**。

左右 ID 與安裝正負號：命令列（`--left`、`--right`、`--left-sign`、`--right-sign`）優先，其次是這台車的校正檔
（`~/duck/tracks_calibration.json`，見 `calibration.py`），都沒有才用預設值（40／41、+1／−1），並明顯警告方向未校正。
"""
from __future__ import annotations

import argparse
import contextlib
import json
import math
import os
import queue
import statistics
import sys
import threading
from dataclasses import dataclass

from . import calibration as calmod
from . import sim as simmod
from .drive import DEFAULT_ACCEL, DEFAULT_DEADMAN_S, DEFAULT_DECEL, DriveConfig
from .rig import Outcome, RecordLog, RigConfig, RigError, TrackRig, run_guarded
from .safety import Limits
from .sts import PORT_GONE_ADVICE, DEFAULT_BAUD, Bus, BusError, PortError, PortGone, chip_of, list_ports, open_serial
from .wheel import (
    ADDR_ACCEL,
    ADDR_ID,
    ADDR_LOCK,
    ADDR_MODEL,
    ADDR_TORQUE,
    DEFAULT_MAX_STEPS,
    MODE_WHEEL,
    MODEL_STS3215,
    STEPS_PER_REV,
    WheelModeError,
    decode_status,
    enter_wheel_mode,
    exit_wheel_mode,
    format_snapshot,
    read_mode,
    read_snapshot,
    read_telemetry,
    snapshot_problems,
    steps_to_rpm,
)

DEFAULT_LEFT = calmod.DEFAULT_LEFT_ID
DEFAULT_RIGHT = calmod.DEFAULT_RIGHT_ID
DUCK_IDS = calmod.DUCK_IDS  # 鴨子關節用的 10–33
# 拆腿版留在身上的關節：髖 10、11、20、21（鎖在骨盆架上，一律關扭力）與頭 30–33。
# 同 servo_console/body_profile.py 的 LEGLESS_TORQUE_LOCKED_IDS 加上頭；這裡不 import，台架工具保持獨立。
LEGLESS_KEPT_IDS = frozenset({10, 11, 20, 21, 30, 31, 32, 33})
VOLT_REFUSE = 6.0  # 低於這個電壓不改設定（同 servo_bench）

EXIT_OK, EXIT_FAIL, EXIT_USAGE, EXIT_INTERRUPT = 0, 1, 2, 130


# ---------------------------------------------------------------------------
# 連線
# ---------------------------------------------------------------------------


@dataclass
class Conn:
    bus: Bus
    clock: object
    link: object
    sim: bool


@contextlib.contextmanager
def connect(args, realtime: bool = False):
    """打開匯流排。--sim 時用模擬匯流排：非互動指令用虛擬時鐘（不真的等），drive 用真實時間。"""
    if args.sim:
        clock = simmod.RealClock() if realtime else simmod.SimClock()
        if args.sim_state and os.path.exists(args.sim_state):
            link = simmod.SimLink.load(args.sim_state, clock=clock)
        else:
            ids = parse_ids(args.sim_ids) if args.sim_ids else [args.left, args.right]
            link = simmod.shared_link(ids, clock=clock)
        for spec in args.sim_fault or []:
            kind, sid, after = parse_fault(spec, args.right)
            link.inject(kind, sid, after)
        print("【模擬匯流排（mock），不是實機】")
        try:
            yield Conn(Bus(link, timeout=0.002), clock, link, True)
        finally:
            if args.sim_state:
                link.save(args.sim_state)
        return
    link = open_serial(args.port, args.baud)
    try:
        yield Conn(Bus(link, timeout=args.timeout), simmod.RealClock(), link, False)
    finally:
        try:
            link.close()
        except OSError:  # USB 已經拔掉時關序列埠也可能失敗；不要蓋掉前面的訊息
            pass


def parse_ids(text: str) -> list[int]:
    ids: list[int] = []
    for part in str(text).split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            a, b = part.split("-")
            ids += list(range(int(a), int(b) + 1))
        else:
            ids.append(int(part))
    return ids


def parse_fault(spec: str, default_sid: int) -> tuple[str, int, float]:
    """KIND[:ID][@秒]，例如 stall:41@2。"""
    after = 0.0
    if "@" in spec:
        spec, a = spec.split("@", 1)
        after = float(a)
    kind, _, sid = spec.partition(":")
    if kind not in simmod.FAULT_KINDS:
        raise SystemExit(f"--sim-fault 不認得 {kind!r}（可用：{', '.join(simmod.FAULT_KINDS)}）")
    return kind, int(sid) if sid else default_sid, after


def confirm(prompt: str, yes: bool) -> bool:
    if yes:
        return True
    try:
        return input(f"{prompt}\n輸入 yes 繼續，其他任何輸入取消> ").strip() == "yes"
    except EOFError:
        return False


# ---------------------------------------------------------------------------
# ports、scan、setid
# ---------------------------------------------------------------------------


def cmd_ports(args) -> int:
    ports = list_ports()
    if not ports:
        print("沒有序列埠。")
    for p in ports:
        vid = f"{p.vid:04x}:{p.pid:04x}" if p.vid is not None else "—"
        tag = f"  ← 可能是舵機板（{chip_of(p)}）" if chip_of(p) else ""
        print(f"{p.device}    {vid}    {p.description}{tag}")
    return EXIT_OK


def describe(bus: Bus, sid: int) -> str:
    t = read_telemetry(bus, sid)
    mode = read_mode(bus, sid)
    model = bus.read_u16(sid, ADDR_MODEL)
    mode_text = {0: "位置模式", 1: "輪模式"}.get(mode, f"模式 {mode}")
    status = "、".join(decode_status(t.status)) or "正常"
    model_text = "STS3215" if model == MODEL_STS3215 else f"型號代碼 {model}（不是 STS3215 的 777）"
    # 扭力（位址 40）另外讀：讀不到就照實說，不當成關
    try:
        torque = bus.read_u8(sid, ADDR_TORQUE)
        torque_text = {0: "扭力關", 1: "扭力開"}.get(torque, f"扭力暫存器 {torque}（不是 0／1）")
    except BusError as e:
        torque_text = f"扭力讀取失敗（{e}）"
    return (f"ID {sid}：{model_text}，{mode_text}，{torque_text}，位置 {t.position_raw}，{t.voltage_v:.1f} V，"
            f"{t.temp_c} °C，狀態 {status}")


def cmd_scan(args) -> int:
    with connect(args) as c:
        ids = parse_ids(args.ids) if args.ids else range(0, 254)
        print(f"掃描 {'、'.join(map(str, ids)) if args.ids else '0–253'} …", flush=True)
        found = c.bus.scan(ids)
        if not found:
            print("沒有找到舵機。檢查舵機電源、3P 線方向、--port、鮑率（新舵機出廠 1M）。")
            return EXIT_FAIL
        for sid in found:
            try:
                print("  " + describe(c.bus, sid))
            except BusError as e:
                print(f"  ID {sid}：{e}")
        if 1 in found:
            print("提示：ID 1 是出廠值。履帶用的舵機請用 `setid` 改成 40／41（一次只接一顆）。")
        if {14, 24} & set(found) and len(found) > 1:
            print("提示：拆腿版沿用的踝舵機（14、24）可以不拔線改 ID："
                  "`setid --from 14 --to 41 --allow-others`、`setid --from 24 --to 40 --allow-others`。")
    return EXIT_OK


def _torque_on(bus: Bus, sid: int) -> bool:
    return bus.read_u8(sid, ADDR_TORQUE) != 0


def _where(bus: Bus, ids: list[int]) -> str:
    """失敗時照實印出現況：每個 ID 現在有沒有回應（只 ping，不寫）。"""
    parts = []
    for i in ids:
        try:
            parts.append(f"ID {i} {'有回應' if bus.ping(i, retries=1) else '沒回應'}")
        except BusError as e:
            parts.append(f"ID {i} 回應異常（{e}）")
    return "現況：" + "、".join(parts)


def cmd_setid(args) -> int:
    """改一顆舵機的 ID。只寫 --from 那一顆的 lock 和 ID（新 ID 再寫一次 lock），全程不開扭力、不寫目標位置或速度。

    預設匯流排上只能有一顆。加 `--allow-others`（一定要同時給 --from）時，匯流排上可以有別的舵機：
    --from 要在線、--to 不能在線，寫入只對 --from 定址，寫完確認舊 ID 不見了、其他 ID 都還在。
    """
    target = args.to_id
    others_ok = args.allow_others
    if not 0 <= target <= 253:
        print(f"ID 要在 0–253，收到 {target}")
        return EXIT_USAGE
    if target in DUCK_IDS and not args.force:
        print(f"ID {target} 在鴨子關節用的 10–33 裡。履帶請用 40／41；真的要用加 --force。")
        return EXIT_USAGE
    if others_ok:
        if args.from_id is None:
            print("--allow-others 一定要同時給 --from（要改哪一顆），工具不會自己挑。")
            return EXIT_USAGE
        if not 0 <= args.from_id <= 253:
            print(f"--from 要在 0–253，收到 {args.from_id}")
            return EXIT_USAGE
        if args.from_id == target:
            print("--from 和 --to 一樣，不用改。")
            return EXIT_USAGE
        if args.from_id in LEGLESS_KEPT_IDS:
            # 這幾顆留在拆腿版身上（髖 10、11、20、21 鎖在骨盆架上，頭 30–33）。改了它的 ID，
            # 之後 setup 可能把它當履帶改成輪模式，鎖住的髖就會被要求整圈轉。沒有旗標可以略過。
            print(f"ID {args.from_id} 是拆腿版留在身上的關節（{sorted(LEGLESS_KEPT_IDS)}），"
                  "多顆在線模式不改它。真的要改，照舊斷電、只接它一顆，用一般模式。")
            return EXIT_USAGE
    with connect(args) as c:
        bus = c.bus
        if others_ok:
            print("掃描匯流排（0–253）……", flush=True)
        else:
            print("掃描匯流排（0–253），確認只接了一顆……", flush=True)
        found = bus.scan()
        if not found:
            print("找不到舵機。")
            return EXIT_FAIL
        if others_ok:
            cur = args.from_id
            others = [i for i in found if i != cur]
            print(f"匯流排上找到 {len(found)} 個 ID：{found}")
            if cur not in found:
                print(f"--from {cur} 沒有回應，不改。先 `scan` 確認它是幾號、線有沒有接好。")
                return EXIT_FAIL
            if target in found:
                print(f"--to {target} 已經有舵機在用，改了會有兩顆同 ID，不改。")
                return EXIT_FAIL
        else:
            if len(found) > 1:
                print(f"匯流排上找到 {len(found)} 個 ID：{found}。預設一次只能接一顆：先斷電拔掉其他的，"
                      "或加 --from 原ID --allow-others（只改那一顆，其他不碰）。")
                return EXIT_FAIL
            cur = found[0]
            others = []
            if args.from_id is not None and cur != args.from_id:
                print(f"找到的是 ID {cur}，不是 --from {args.from_id}。確認接的是哪一顆。")
                return EXIT_FAIL
        try:
            print("  " + describe(bus, cur))
            volt = read_telemetry(bus, cur).voltage_v
            hot = [i for i in found if _torque_on(bus, i)]
        except BusError as e:
            print(f"讀取失敗：{e}")
            return EXIT_FAIL
        if hot:
            # 扭力開著代表可能有別的程式（duckd、控制台）正在用匯流排，或剛下過位置指令。
            # 兩個程式同時講話會撞封包；改 ID 也會讓那個程式找不到舵機。工具不替它關扭力（那也是寫入）。
            print(f"ID {hot} 的扭力是開著的。改 ID 時匯流排上的舵機都要是關扭力：先停掉 duckd／舵機控制台"
                  "（停之前頭放到休息姿勢或用手扶著），或關舵機開關再開，`scan` 後再跑。這次沒有寫入。")
            return EXIT_FAIL
        if volt < VOLT_REFUSE:
            print(f"ID {cur} 電壓只有 {volt:.1f} V（< {VOLT_REFUSE} V），先確認電源再寫 EEPROM。這次沒有寫入。")
            return EXIT_FAIL
        if cur == target:
            print(f"已經是 ID {target}，不用改。")
            return EXIT_OK
        lines = [f"要把 ID {cur} 改成 {target}（寫 EEPROM：解鎖 → 寫 ID → 上鎖 → 讀回）。"]
        if others:
            lines.append(f"匯流排上其他 ID：{others}。只會改 ID {cur} → {target}，其他不碰"
                         "（只讀不寫：寫完會 ping 一次確認還在）。不開扭力、不寫位置或速度。")
        print("\n".join(lines))  # --yes 時也印，紀錄裡看得到要改什麼
        if not confirm("確認要寫入？", args.yes):
            print("取消，沒有寫入。")
            return EXIT_FAIL
        # 順序同 servo_console/tools/servo_swap_id.py 的 change_id（12-10 實機用過：13 → 99 → …）：
        # 寫之前再確認一次新 ID 沒人用 → 舊 ID 解鎖 → 寫 ID → 新 ID 上鎖 → ping 新舊 ID。
        # 差別：寫 ID 那一筆不等回應（回應可能用新或舊 ID）、上鎖前先 ping 新 ID、另外讀回 ID 和鎖。
        step = "寫入前確認新 ID 沒人用"
        try:
            if bus.ping(target, retries=1):
                print(f"❌ 寫入前再確認：ID {target} 有回應（掃描後才出現？），不改。這次沒有寫入。")
                return EXIT_FAIL
            step = f"ID {cur} 解鎖 EEPROM"
            bus.write_u8(cur, ADDR_LOCK, 0)
            step = f"ID {cur} 寫新 ID {target}"
            bus.write_u8(cur, ADDR_ID, target, reply=False)  # 回應可能用新或舊 ID，不依賴它
            c.clock.sleep(0.05)
            if not bus.ping(target, retries=3):
                print(f"❌ 寫入 ID {target} 後 ping 不到。停在這裡，不往下做。{_where(bus, [cur, target])}。"
                      "斷電重開再 `scan` 看看它現在是幾號。")
                return EXIT_FAIL
            step = f"ID {target} 上鎖 EEPROM"
            bus.write_u8(target, ADDR_LOCK, 1)
            step = "讀回與確認"
            got_id = bus.read_u8(target, ADDR_ID)
            got_lock = bus.read_u8(target, ADDR_LOCK)
            old_still = bus.ping(cur, retries=2)
            missing = [i for i in others if not bus.ping(i, retries=2)]
        except BusError as e:
            print(f"❌ 改 ID 途中通訊失敗（在「{step}」這一步）：{e}。停在這裡，不往下做。"
                  f"{_where(bus, [cur, target])}。斷電重開再 `scan` 確認。")
            return EXIT_FAIL
        if got_id != target or got_lock != 1:
            print(f"❌ 讀回不符：ID {got_id}、lock {got_lock}。{_where(bus, [cur, target])}。")
            return EXIT_FAIL
        if old_still:
            print(f"❌ 新 ID {target} 有回應，但舊 ID {cur} 也還有回應（可能原本就有兩顆同 ID）。"
                  f"{_where(bus, [cur, target])}。不要往下做：斷電、一次只接一顆再 `scan`。")
            return EXIT_FAIL
        if missing:
            print(f"❌ ID {cur} → {target} 已改好（讀回確認、已上鎖），但寫完後 {missing} ping 不到。"
                  "工具沒有寫它們；檢查接線、電源，再 `scan`。")
            return EXIT_FAIL
        print(f"✅ ID {cur} → {target}（讀回 ID {got_id}，EEPROM 已上鎖；舊 ID {cur} 已經沒有回應）。")
        if others:
            print(f"   其他 {len(others)} 顆都還在：{others}。")
        print("   貼上標籤。")
    return EXIT_OK


# ---------------------------------------------------------------------------
# setup、restore（改運轉模式，寫 EEPROM）
# ---------------------------------------------------------------------------


def sides(args) -> list[tuple[str, int]]:
    return [("左", args.left), ("右", args.right)]


def check_ids(args) -> int | None:
    if args.left == args.right:
        print("--left 和 --right 不能是同一個 ID。")
        return EXIT_USAGE
    duck = [i for i in (args.left, args.right) if i in DUCK_IDS]
    if duck and not args.allow_duck_ids:
        # 鴨子坐車時履帶舵機和腿接在同一條匯流排上：把腿的舵機改成輪模式會讓腿整圈轉
        print(f"ID {duck} 是鴨子關節用的 10–33，不能當履帶。真的要用加 --allow-duck-ids。")
        return EXIT_USAGE
    return None


def cmd_setup(args) -> int:
    if (rc := check_ids(args)) is not None:
        return rc
    with connect(args) as c:
        bus = c.bus
        print("── 目前狀態 ──")
        modes = {}
        snaps = {}
        refuse_all: list[str] = []
        for side, sid in sides(args):
            try:
                if not bus.ping(sid, retries=2):
                    print(f"{side}履帶 ID {sid} 沒有回應。先 `scan` 確認 ID。")
                    return EXIT_FAIL
                t = read_telemetry(bus, sid)
                modes[sid] = read_mode(bus, sid)
                accel = bus.read_u8(sid, ADDR_ACCEL)
                snap = read_snapshot(bus, sid)
                print(f"{side}履帶  " + describe(bus, sid) + f"，加速度暫存器（41）{accel}")
            except BusError as e:
                print(f"{side}履帶 ID {sid} 讀取失敗：{e}")
                return EXIT_FAIL
            snaps[sid] = snap
            # 拆下來的關節舵機帶著當關節時的設定，不能當成出廠值：全部印出來，請照抄或用 --save-eeprom 存檔
            print(f"  設定快照（原始值，未在實機核對位址）：\n    {format_snapshot(snap)}")
            refuse, warn = snapshot_problems(snap, t.voltage_v)
            for w in warn:
                print(f"  ⚠ {side}履帶 ID {sid}：{w}")
            refuse_all += [f"{side}履帶 ID {sid}：{r}" for r in refuse]
            if t.voltage_v < VOLT_REFUSE:
                print(f"{side}履帶 ID {sid} 電壓只有 {t.voltage_v:.1f} V（< {VOLT_REFUSE} V），先確認電源再設定。")
                return EXIT_FAIL
        if args.save_eeprom:
            with open(args.save_eeprom, "w", encoding="utf-8") as f:
                json.dump({"mock": c.sim, "note": "duck_tracks setup 寫入前讀到的設定快照（原始值）",
                           "servos": {str(k): v for k, v in snaps.items()}}, f, ensure_ascii=False, indent=1)
            print(f"設定快照存到 {args.save_eeprom}")
        if refuse_all:
            for r in refuse_all:
                print(f"❌ {r}")
            print("這次沒有寫入。")
            return EXIT_FAIL
        if all(m == MODE_WHEEL for m in modes.values()):
            print("兩顆都已經是輪模式，不用寫入。")
            return EXIT_OK
        if not confirm(
            "要把這兩顆改成輪模式（模式 1）：速度 0 → 扭力關 → 解鎖 EEPROM → 寫模式 1 → 上鎖 → 讀回。\n"
            "改了之後它們不能當關節用；要裝回鴨子前一定要跑 `restore`。原本的模式會印在下面，請記下。",
            args.yes,
        ):
            print("取消，沒有寫入。")
            return EXIT_FAIL
        failed = False
        for side, sid in sides(args):
            try:
                ch = enter_wheel_mode(bus, sid)
                print(f"✅ {side}履帶 ID {sid}：模式 {ch.previous_mode} → {ch.new_mode}（讀回確認，EEPROM 已上鎖，扭力關）")
            except WheelModeError as e:
                print(f"❌ {side}履帶 ID {sid}：{e}")
                failed = True
        if failed:
            print("有舵機沒有成功切換。不要開始跑；確認接線、電源後再試，或 `restore` 回位置模式。")
            return EXIT_FAIL
        print("下一步：履帶架空，跑 `calibrate` 核對速度單位與方向。")
    return EXIT_OK


def cmd_restore(args) -> int:
    if (rc := check_ids(args)) is not None:
        return rc
    with connect(args) as c:
        if not confirm("要把這兩顆改回位置模式（模式 0）：速度 0 → 扭力關 → 解鎖 → 寫模式 0 → 上鎖 → 讀回，"
                       "並把目標位置設成目前位置。", args.yes):
            print("取消，沒有寫入。")
            return EXIT_FAIL
        failed = False
        for side, sid in sides(args):
            try:
                ch = exit_wheel_mode(c.bus, sid)
                print(f"✅ {side}履帶 ID {sid}：模式 {ch.previous_mode} → {ch.new_mode}（讀回確認，扭力關）")
            except WheelModeError as e:
                print(f"❌ {side}履帶 ID {sid}：{e}")
                failed = True
        if failed:
            return EXIT_FAIL
        print("裝回鴨子當關節前，記得用 servo_bench 把 ID 改回關節用的編號並對零位。")
    return EXIT_OK


# ---------------------------------------------------------------------------
# 會讓舵機轉的指令
# ---------------------------------------------------------------------------


def drive_config(args, signs: tuple[int, int] | None = None, deadman: float | None = None) -> DriveConfig:
    ls, rs = signs if signs else (args.left_sign, args.right_sign)
    return DriveConfig(left_sign=ls, right_sign=rs, max_steps=args.max_steps, accel=args.accel,
                       decel=args.decel, deadman_s=deadman if deadman is not None else args.deadman)


@contextlib.contextmanager
def open_rig(args, c: Conn, cfg: DriveConfig):
    log = RecordLog(args.log) if args.log else None
    rig = TrackRig(c.bus, RigConfig(args.left, args.right, args.rate, args.sync_write), cfg, c.clock, log=log)
    try:
        yield rig
    finally:
        if log:
            log.close()
            print(f"紀錄：{os.path.abspath(args.log)}（{log.count} 筆）")
            events = list(rig.safety.outlier_events)
            if events:  # 每次離群一行（哪顆、值、前後值、同一拍別顆的讀值），之後判斷是不是某顆的硬體問題
                path = os.path.abspath(args.log) + ".outliers.jsonl"
                with open(path, "w", encoding="utf-8") as f:
                    for ev in events:
                        f.write(json.dumps(ev.to_json(), ensure_ascii=False) + "\n")
                print(f"離群事件：{path}（{len(events)} 筆）")


def announce(args, cfg: DriveConfig, what: list[str], fixed_signs: bool = False) -> None:
    vmax = cfg.max_track_speed
    print("── 要做的事 ──")
    for line in what:
        print(line)
    src = "這個指令固定用 +1，不套安裝正負號" if fixed_signs else getattr(args, "sign_source", "命令列")
    print(f"左 ID {args.left}（正負號 {cfg.left_sign:+d}）、右 ID {args.right}（{cfg.right_sign:+d}）；來源：{src}")
    if not fixed_signs and getattr(args, "sign_uncalibrated", False):
        print("⚠ 方向未校正：用的是預設 +1／−1，可能相反（「前進」可能變後退）。履帶要架空。"
              "先用 calibrate 看方向，再用 calibration --write 寫入校正檔。")
    print(f"速度上限 {cfg.max_steps:.0f} steps/s ≈ {steps_to_rpm(cfg.max_steps):.1f} rpm ≈ {vmax:.3f} m/s")
    print(f"加速 {cfg.accel} m/s²、減速 {cfg.decel} m/s²、指令期限 {cfg.deadman_s} s、控制 {args.rate:g} Hz")
    if cfg.decel > DEFAULT_DECEL:
        print(f"⚠ 減速度 {cfg.decel} m/s² 高於建議的 {DEFAULT_DECEL}。評估推算 3.9–4.9 m/s² 可能往前翻。")
    print("Ctrl-C：照減速斜坡停下並關扭力（斜坡途中再按一次：直接關扭力，履帶會滑行）")
    lim = Limits()
    print(f"停車條件：溫度 ≥ 65 °C、電壓 < 6.6 V（每顆最近 {lim.confirm_window} 筆有 {lim.confirm_needed} 筆才停，"
          f"{args.rate:g} Hz 時最久 {lim.worst_delay_s(1.0 / args.rate) * 1000:.0f} ms）、"
          "舵機回報過熱／過載／電流（立即）、電流 > 1.5 A 持續 1 s、匯流排連續 3 次失敗（初始值）", flush=True)


def summarize(rig: TrackRig, outcome: Outcome, show_odom: bool = True) -> int:
    p = rig.odom.pose
    print("── 結果 ──")
    print(f"{outcome.result}；停下{'已確認' if outcome.stopped_confirmed else '未確認'}；"
          f"扭力關{'已確認' if outcome.torque_off_confirmed else '未確認'}")
    for r in outcome.reasons:
        print(f"  停車原因：{r}")
    counts = {sid: c for sid, c in rig.safety.outlier_counts.items() if any(c.values())}
    if counts:
        text = "；".join(f"ID {sid} " + "、".join(f"{k} {n} 筆" for k, n in c.items() if n) for sid, c in counts.items())
        print(f"離群讀值（和最近 3 筆中位數差 ≥ 0.3 V 或 ≥ 3 °C，只標記、不停車；原始值在紀錄檔）：{text}")
        events = list(rig.safety.outlier_events)
        for ev in events[:20]:
            print(f"  {ev.describe()}")
        if len(events) > 20:
            print(f"  …另外 {len(events) - 20} 筆（有 --log 時全部寫在 .outliers.jsonl）")
    if show_odom:
        print(f"里程（鏈輪回讀，打滑不算）：路徑 {p.distance:.3f} m，x {p.x:+.3f} m，y {p.y:+.3f} m，"
              f"轉角 {math.degrees(p.turned):+.1f}°（由左右差估計，滑移轉向會打滑，不準）")
    if outcome.result == "Ctrl-C 中斷":
        return EXIT_INTERRUPT
    return EXIT_OK if outcome.ok else EXIT_FAIL


def with_rig(args, what: list[str], body_factory, signs=None, deadman=None, realtime=False) -> int:
    """共同流程：連線 → 檢查輪模式 → 說明 → 跑 → 停 → 關扭力 → 摘要。"""
    if (rc := check_ids(args)) is not None:
        return rc
    cfg = drive_config(args, signs, deadman)
    with connect(args, realtime=realtime) as c, open_rig(args, c, cfg) as rig:
        try:
            rig.check_ready()
        except RigError as e:
            print(f"❌ {e}")
            return EXIT_FAIL
        announce(args, cfg, what, fixed_signs=signs is not None)
        body, after = body_factory(rig, cfg)
        outcome = run_guarded(rig, body)
        rc = summarize(rig, outcome, show_odom=signs is None)
        if after:
            after()
        return rc


def cmd_run(args) -> int:
    what = [f"兩條履帶以 vx={args.vx:+.3f} m/s、yaw={args.yaw:+.3f} rad/s 跑 {args.seconds:g} s，然後照減速斜坡停下、關扭力。"]

    def factory(rig, cfg):
        def body():
            rig.loop(args.seconds, command=lambda now: rig.drive.command(args.vx, args.yaw, now), phase="run")
        return body, None

    return with_rig(args, what, factory)


KEY_HELP = "w／s：加減速　a／d：左轉／右轉　空白或直接 Enter：停　q：結束（每行按 Enter 送出）"


def apply_keys(line: str, vx: float, yaw: float, step_vx: float, step_yaw: float,
               vmax: float, yawmax: float) -> tuple[float, float, str]:
    """一行鍵盤輸入 → 新的 (vx, yaw, 動作)。動作："set"、"stop"、"quit"、"none"。"""
    keys = line.strip().lower()
    if keys == "":
        return 0.0, 0.0, "stop"
    action = "none"
    for ch in keys:
        if ch == "q":
            return 0.0, 0.0, "quit"
        if ch in " x":
            vx, yaw, action = 0.0, 0.0, "stop"
        elif ch == "w":
            vx, action = vx + step_vx, "set"
        elif ch == "s":
            vx, action = vx - step_vx, "set"
        elif ch == "a":
            yaw, action = yaw + step_yaw, "set"
        elif ch == "d":
            yaw, action = yaw - step_yaw, "set"
    vx = max(-vmax, min(vmax, round(vx, 4)))
    yaw = max(-yawmax, min(yawmax, round(yaw, 4)))
    return vx, yaw, action


class _Quit(Exception):
    pass


def cmd_drive(args) -> int:
    what = [
        "鍵盤遙控。" + KEY_HELP,
        f"每次按鍵後的指令維持 {args.hold:g} s；這段時間沒有新按鍵就自動照減速斜坡停下（deadman）。",
    ]

    def factory(rig, cfg):
        lines: queue.Queue = queue.Queue()

        def reader():
            for line in sys.stdin:
                lines.put(line)
            lines.put(None)

        threading.Thread(target=reader, daemon=True).start()
        state = {"vx": 0.0, "yaw": 0.0}
        vmax = cfg.max_track_speed
        yawmax = 2 * vmax / cfg.track_width_m

        def command(now):
            if now - (rig.drive.last_cmd_t or now) > cfg.deadman_s:
                state["vx"] = state["yaw"] = 0.0  # 過期：下次按鍵從 0 開始
            while True:
                try:
                    line = lines.get_nowait()
                except queue.Empty:
                    return
                if line is None:
                    raise _Quit()
                vx, yaw, action = apply_keys(line, state["vx"], state["yaw"], args.step_vx, args.step_yaw,
                                             vmax, yawmax)
                if action == "quit":
                    raise _Quit()
                if action == "none":
                    print(KEY_HELP)
                    continue
                state["vx"], state["yaw"] = vx, yaw
                if action == "stop":
                    rig.drive.stop()
                else:
                    rig.drive.command(vx, yaw, now)
                print(f"vx {vx:+.3f} m/s　yaw {yaw:+.3f} rad/s", flush=True)

        def body():
            print(KEY_HELP, flush=True)
            try:
                rig.loop(float("inf"), command=command, phase="drive")
            except _Quit:
                pass

        return body, None

    return with_rig(args, what, factory, deadman=args.hold, realtime=True)


def _mean(xs):
    xs = [x for x in xs if x is not None]
    return statistics.fmean(xs) if xs else float("nan")


def cmd_sweep(args) -> int:
    levels = [abs(int(x)) for x in args.steps.split(",") if x.strip()]
    kind = "原地轉（左右反向）" if args.spin else "直行"
    what = [f"{kind}速度階梯（steps/s）：{levels}，每階 {args.hold:g} s"
            + ("，反方向" if args.reverse else "") + "。記錄回讀速度、電流、負載、溫度。",
            "直行會一直往前走：架空履帶，或確定前方有足夠空間。"]
    rows: list[dict] = []

    def factory(rig, cfg):
        spm = cfg.steps_per_meter

        def body():
            for level in levels:
                v = level / spm * (-1 if args.reverse else 1)
                vl, vr = (-v, v) if args.spin else (v, v)
                recs: list[dict] = []
                rig.loop(args.hold, command=lambda now: rig.drive.command_tracks(vl, vr, now),
                         phase=f"sweep {level}", on_step=recs.append)
                tail = recs[len(recs) // 2:]
                rows.append({
                    "level": level,
                    "left_speed": _mean(abs(r["left_speed_steps"]) if r["left_speed_steps"] is not None else None for r in tail),
                    "right_speed": _mean(abs(r["right_speed_steps"]) if r["right_speed_steps"] is not None else None for r in tail),
                    "left_ma": _mean(abs(r["left_current_ma"]) if r["left_current_ma"] is not None else None for r in tail),
                    "right_ma": _mean(abs(r["right_current_ma"]) if r["right_current_ma"] is not None else None for r in tail),
                    "left_load": _mean(abs(r["left_load_pct"]) if r["left_load_pct"] is not None else None for r in tail),
                    "right_load": _mean(abs(r["right_load_pct"]) if r["right_load_pct"] is not None else None for r in tail),
                    "temp": max((max(r["left_temp_c"] or 0, r["right_temp_c"] or 0) for r in recs), default=0),
                })
                if rig.drive.estop_reason:
                    return

        def after():
            print("── 階梯（每階後半段平均；速度單位依假設換算，未核對）──")
            print("指令 steps/s   左回讀   右回讀   左 mA   右 mA   左負載%  右負載%  最高 °C")
            for r in rows:
                print(f"{r['level']:>12}  {r['left_speed']:>7.0f}  {r['right_speed']:>7.0f}  {r['left_ma']:>6.0f}  "
                      f"{r['right_ma']:>6.0f}  {r['left_load']:>7.1f}  {r['right_load']:>7.1f}  {r['temp']:>6}")

        return body, after

    return with_rig(args, what, factory)


def cmd_heat(args) -> int:
    kind = "原地轉（左右反向）" if args.spin else "直行"
    what = [f"{kind}定速 {args.steps} steps/s 跑 {args.minutes:g} 分鐘，每 {args.every:g} s 印一次溫度與電流。",
            "直行會一直往前走：一定要把履帶架空，或改用 --spin。溫度 ≥ 65 °C 會自動停。"]
    peaks = {"left": 0, "right": 0}
    first: dict = {}

    def factory(rig, cfg):
        v = args.steps / cfg.steps_per_meter
        vl, vr = (-v, v) if args.spin else (v, v)
        next_print = [0.0]

        def on_step(r):
            if not first and r["left_temp_c"] is not None and r["right_temp_c"] is not None:
                first.update(left=r["left_temp_c"], right=r["right_temp_c"])
            for side in ("left", "right"):
                if r[f"{side}_temp_c"] is not None:
                    peaks[side] = max(peaks[side], r[f"{side}_temp_c"])
            if r["t"] >= next_print[0]:
                next_print[0] += args.every
                print(f"{r['t']:>7.0f} s  左 {r['left_temp_c']} °C {r['left_current_ma']} mA  "
                      f"右 {r['right_temp_c']} °C {r['right_current_ma']} mA", flush=True)

        def body():
            rig.loop(args.minutes * 60, command=lambda now: rig.drive.command_tracks(vl, vr, now),
                     phase="heat", on_step=on_step)

        def after():
            if first:
                print(f"溫度：左 {first['left']} → 最高 {peaks['left']} °C；右 {first['right']} → 最高 {peaks['right']} °C")

        return body, after

    return with_rig(args, what, factory)


def cmd_calibrate(args) -> int:
    targets = {"left": (args.steps, 0), "right": (0, args.steps), "both": (args.steps, args.steps)}[args.side]
    what = [
        f"核對速度單位與方向：直接對舵機下 {args.steps:+d} steps/s（左右都用 +1，不套安裝正負號），"
        f"側 {args.side}，等速段量 {args.seconds:g} s。",
        "履帶一定要架空（左右同號時，鏡像安裝的兩條履帶會往相反方向轉，放地上會原地打轉）。",
        "跑的時候看履帶：正速度時往前還是往後？往前的那邊正負號是 +1、往後的是 −1；"
        "之後用 python -m duck_tracks calibration --write 寫進這台車的校正檔（控制台、duckd 讀同一份）。",
    ]
    result: dict = {}

    def factory(rig, cfg):
        spm = cfg.steps_per_meter
        vl, vr = targets[0] / spm, targets[1] / spm

        def body():
            cmd = lambda now: rig.drive.command_tracks(vl, vr, now)  # noqa: E731
            # 照加速斜坡到目標，再多等 0.5 s 讓舵機實際速度跟上，之後才開始量
            rig.loop(max(abs(vl), abs(vr)) / cfg.accel + rig.period, command=cmd, phase="ramp")
            rig.loop(0.5, command=cmd, phase="settle")
            recs: list[dict] = []
            rig.loop(args.seconds, command=cmd, phase="measure", on_step=recs.append)
            result["recs"] = recs

        def after():
            recs = [r for r in result.get("recs", []) if r["left_read_ok"] and r["right_read_ok"]]
            if len(recs) < 2:
                print("❌ 等速段的有效回讀不夠，無法計算。")
                return
            a, b = recs[0], recs[-1]
            dt = b["t"] - a["t"]
            print("── 核對結果（等速段）──")
            print("側    下指令 steps/s  假設 rpm   位置算出 steps/s  實際 rpm   比值   速度暫存器平均   位置方向")
            for side, cmd_steps in (("left", targets[0]), ("right", targets[1])):
                if cmd_steps == 0:
                    continue
                meas = (b[f"{side}_pos_unwrapped"] - a[f"{side}_pos_unwrapped"]) / dt
                reg = _mean(r[f"{side}_speed_steps"] for r in recs)
                ratio = meas / cmd_steps
                direction = "增加" if meas > 0 else "減少" if meas < 0 else "沒動"
                print(f"{side:<5} {cmd_steps:>14}  {steps_to_rpm(cmd_steps):>8.2f}  {meas:>16.0f}  "
                      f"{steps_to_rpm(meas):>8.2f}  {ratio:>5.2f}  {reg:>14.0f}   {direction}")
            if any(r["unwrap_ambiguous"] for r in recs):
                print("⚠ 有讀取間隔太長、位置展開可能出錯的週期；提高 --rate 再量一次。")
            print("判讀：比值約 1.00 → 單位是 steps/s（和假設相同）；比值約 −1.00 → 單位相同但正速度時位置減少，"
                  "要把 wheel.py 的 POS_DIR_PER_SPEED_SIGN 改成 −1；其他值 → 單位不同，改 SPEED_UNIT_STEPS_PER_S。"
                  f"一圈 = {STEPS_PER_REV} steps。有負載時實際速度會比指令慢，請在架空時量。")

        return body, after

    return with_rig(args, what, factory, signs=(1, 1))


# ---------------------------------------------------------------------------
# argparse
# ---------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    conn = argparse.ArgumentParser(add_help=False)
    g = conn.add_argument_group("連線")
    g.add_argument("--port", help="舵機板序列埠，例如 /dev/cu.usbmodem1234；省略時自動找")
    g.add_argument("--baud", type=int, default=DEFAULT_BAUD)
    g.add_argument("--timeout", type=float, default=0.03, help="每次通訊等待秒數（預設 0.03）")
    g.add_argument("--left", type=int, default=None, help=f"左履帶舵機 ID（沒給就讀校正檔；都沒有是 {DEFAULT_LEFT}）")
    g.add_argument("--right", type=int, default=None, help=f"右履帶舵機 ID（沒給就讀校正檔；都沒有是 {DEFAULT_RIGHT}）")
    g.add_argument("--calibration", default=None, help=f"履帶校正檔（預設 {calmod.DEFAULT_PATH}）")
    g.add_argument("--allow-duck-ids", action="store_true", help="允許 --left／--right 用鴨子關節的 10–33（預設拒絕）")
    g.add_argument("--sim", action="store_true", help="用模擬匯流排（mock），不需要硬體")
    g.add_argument("--sim-state", help="模擬舵機的狀態檔，讓不同次執行共用（例如先 setup 再 run）")
    g.add_argument("--sim-ids", help="模擬哪些 ID（預設左右兩顆），例如 1")
    g.add_argument("--sim-fault", action="append",
                   help="注入故障 KIND[:ID][@秒]，KIND＝noreply／stall／overheat／voltblip／unplug（拔 USB，不看 ID），例如 stall:41@2、unplug@1")

    motion = argparse.ArgumentParser(add_help=False)
    m = motion.add_argument_group("運動")
    m.add_argument("--log", help="每個週期的紀錄；.csv 寫 CSV，其他寫 JSONL")
    m.add_argument("--rate", type=float, default=20.0, help="控制週期 Hz（預設 20）")
    m.add_argument("--left-sign", type=int, choices=(1, -1), default=None,
                   help="左履帶安裝正負號（沒給就讀校正檔；都沒有是 +1，未校正）")
    m.add_argument("--right-sign", type=int, choices=(1, -1), default=None,
                   help="右履帶安裝正負號（沒給就讀校正檔；都沒有是 -1，未校正）")
    m.add_argument("--max-steps", type=float, default=DEFAULT_MAX_STEPS, help=f"速度上限 steps/s（預設 {DEFAULT_MAX_STEPS}）")
    m.add_argument("--accel", type=float, default=DEFAULT_ACCEL, help=f"加速度 m/s²（預設 {DEFAULT_ACCEL}）")
    m.add_argument("--decel", type=float, default=DEFAULT_DECEL, help=f"減速度 m/s²（預設 {DEFAULT_DECEL}；停止與緊急停止都用）")
    m.add_argument("--deadman", type=float, default=DEFAULT_DEADMAN_S, help=f"指令期限 s（預設 {DEFAULT_DEADMAN_S}）")
    m.add_argument("--sync-write", action="store_true", help="用 SYNC_WRITE 同時寫兩顆速度（沒有回應、沒有確認；未在實機測過）")

    ap = argparse.ArgumentParser(prog="python -m duck_tracks", description="履帶台架工具（STS3215 輪模式）")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("ports", help="列出序列埠")
    p = sub.add_parser("scan", parents=[conn], help="掃描匯流排上的舵機")
    p.add_argument("--ids", help="只看這些 ID，例如 40,41；省略時掃 0–253")
    p = sub.add_parser("setid", parents=[conn], help="改 ID（預設匯流排上只能有一顆；--allow-others 不用拔線）")
    p.add_argument("--from", dest="from_id", type=int, help="目前 ID（新舵機是 1）；給了會核對，--allow-others 時必填")
    p.add_argument("--to", dest="to_id", type=int, required=True, help="新 ID，例如 40")
    p.add_argument("--allow-others", action="store_true",
                   help="匯流排上有其他舵機也照改：只對 --from 定址，--to 已在線就拒絕，其他 ID 不寫")
    p.add_argument("--yes", action="store_true", help="不問直接寫入（測試用）")
    p.add_argument("--force", action="store_true", help="允許新 ID 用鴨子關節的 10–33")
    p = sub.add_parser("setup", parents=[conn], help="兩顆改成輪模式（寫 EEPROM，要輸入 yes）")
    p.add_argument("--yes", action="store_true", help="不問直接寫入（測試用）")
    p.add_argument("--save-eeprom", help="寫入前把兩顆的設定快照存成 JSON（拿拆下來的關節舵機時建議存，換回關節時對照）")
    p = sub.add_parser("restore", parents=[conn], help="兩顆改回位置模式")
    p.add_argument("--yes", action="store_true", help="不問直接寫入（測試用）")

    p = sub.add_parser("run", parents=[conn, motion], help="定速跑一段時間")
    p.add_argument("--vx", type=float, default=0.0, help="前進速度 m/s")
    p.add_argument("--yaw", type=float, default=0.0, help="轉向角速度 rad/s（逆時針為正）")
    p.add_argument("--seconds", type=float, default=2.0)
    p = sub.add_parser("drive", parents=[conn, motion], help="鍵盤遙控（w/s/a/d，空白或 Enter 停）")
    p.add_argument("--step-vx", type=float, default=0.03, help="每按一次 w／s 改變的 m/s")
    p.add_argument("--step-yaw", type=float, default=0.3, help="每按一次 a／d 改變的 rad/s")
    p.add_argument("--hold", type=float, default=3.0, help="每次按鍵的指令維持秒數（預設 3）")
    p = sub.add_parser("sweep", parents=[conn, motion], help="速度階梯，記錄回讀速度、電流、負載、溫度")
    p.add_argument("--steps", default="500,1000,1500,2000,2500,3000,3400", help="各階速度 steps/s")
    p.add_argument("--hold", type=float, default=3.0, help="每階秒數")
    p.add_argument("--spin", action="store_true", help="原地轉（左右反向）")
    p.add_argument("--reverse", action="store_true", help="反方向")
    p = sub.add_parser("heat", parents=[conn, motion], help="定速跑並記錄溫度")
    p.add_argument("--minutes", type=float, default=10.0)
    p.add_argument("--steps", type=int, default=2000, help="速度 steps/s（預設 2000）")
    p.add_argument("--every", type=float, default=30.0, help="每幾秒印一次")
    p.add_argument("--spin", action="store_true", help="原地轉（左右反向）")
    p = sub.add_parser("calibrate", parents=[conn, motion], help="下固定 steps/s，用位置回讀算實際 rpm")
    p.add_argument("--steps", type=int, default=1000, help="下指令的 steps/s（可負）")
    p.add_argument("--seconds", type=float, default=5.0, help="等速段量測秒數")
    p.add_argument("--side", choices=("left", "right", "both"), default="both")
    p = sub.add_parser("calibration", help="看或寫這台車的履帶校正檔（左右 ID、安裝正負號；不碰匯流排）")
    p.add_argument("--calibration", default=None, help=f"校正檔路徑（預設 {calmod.DEFAULT_PATH}）")
    p.add_argument("--write", action="store_true", help="寫入（沒給就只印出目前的值）")
    p.add_argument("--left", type=int, help="左履帶舵機 ID（沒給就沿用檔案裡的，再沒有是 40）")
    p.add_argument("--right", type=int, help="右履帶舵機 ID（沒給就沿用檔案裡的，再沒有是 41）")
    p.add_argument("--left-sign", type=int, choices=(1, -1), help="左履帶：正速度往前 +1、往後 -1（--write 時必填）")
    p.add_argument("--right-sign", type=int, choices=(1, -1), help="右履帶：正速度往前 +1、往後 -1（--write 時必填）")
    p.add_argument("--source", help="這組值怎麼來的，例如「2026-12-19 實機 T3，使用者目視」（--write 時必填）")
    p.add_argument("--yes", action="store_true", help="不問直接寫入（測試用）")
    return ap


def cmd_calibration(args) -> int:
    st = calmod.load_calibration(args.calibration)
    print(f"校正檔：{st.path}")
    print(f"目前：{st.describe()}")
    if not args.write:
        return EXIT_OK
    missing = [n for n, v in (("--left-sign", args.left_sign), ("--right-sign", args.right_sign),
                              ("--source", args.source)) if v is None]
    if missing:
        print(f"--write 要給 {'、'.join(missing)}。")
        return EXIT_USAGE
    try:
        new = calmod.TrackCalibration(
            left_id=args.left if args.left is not None else st.left_id,
            right_id=args.right if args.right is not None else st.right_id,
            left_sign=args.left_sign, right_sign=args.right_sign, source=args.source)
    except calmod.CalibrationError as e:
        print(f"❌ {e}")
        return EXIT_USAGE
    print("要寫入：")
    print(json.dumps(new.to_json(), ensure_ascii=False, indent=2))
    print("寫入後控制台、duckd 下次啟動（或重新連線）就照這組值開車。")
    if not confirm("確定要寫入嗎？", args.yes):
        print("已取消，沒有寫入。")
        return EXIT_FAIL
    path = calmod.write_calibration(new, args.calibration)
    back = calmod.load_calibration(path)
    if back.calibration != new:
        print(f"❌ 寫完讀回不一致：{back.describe()}")
        return EXIT_FAIL
    print(f"✅ 已寫入並讀回：{back.describe()}")
    return EXIT_OK


#: 不需要左右 ID／正負號的指令（校正檔壞掉時照樣能用）
NO_SIDES = {"ports", "scan", "setid", "calibration"}


def resolve_sides(args) -> int | None:
    """左右 ID、正負號：命令列 > 校正檔 > 預設值。記下來源給 announce 印。校正檔壞掉：不猜，拒絕。"""
    if not hasattr(args, "left"):
        return None
    st = calmod.load_calibration(args.calibration)
    args.cal_status = st
    if st.error and args.cmd not in NO_SIDES:
        print(f"❌ {st.reason}")
        print("修好檔案（python -m duck_tracks calibration --write …），或用 --calibration 指到別的檔。")
        return EXIT_USAGE
    if args.left is None:
        args.left = st.left_id
    if args.right is None:
        args.right = st.right_id
    if not hasattr(args, "left_sign"):
        return None
    given = (args.left_sign is not None, args.right_sign is not None)
    ls, rs = st.signs
    args.left_sign = args.left_sign if given[0] else ls
    args.right_sign = args.right_sign if given[1] else rs
    args.sign_uncalibrated = not st.calibrated and not all(given)
    if all(given):
        args.sign_source = "命令列"
    elif st.calibrated:
        args.sign_source = f"校正檔 {st.path}（{st.calibration.source}）" + ("；部分由命令列覆寫" if any(given) else "")
    else:
        args.sign_source = "預設值（方向未校正）" + ("；部分由命令列給" if any(given) else "")
    return None


HANDLERS = {
    "ports": cmd_ports, "scan": cmd_scan, "setid": cmd_setid, "setup": cmd_setup, "restore": cmd_restore,
    "run": cmd_run, "drive": cmd_drive, "sweep": cmd_sweep, "heat": cmd_heat, "calibrate": cmd_calibrate,
    "calibration": cmd_calibration,
}


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.cmd != "calibration" and (rc := resolve_sides(args)) is not None:
            return rc
        return HANDLERS[args.cmd](args)
    except PortError as e:
        print(str(e))
        return EXIT_USAGE
    except PortGone as e:  # 不在開車流程裡（scan、setup…）也一樣：清楚說，不印 traceback
        print(f"⛔ {e}")
        print(f"⛔ {PORT_GONE_ADVICE}")
        return EXIT_FAIL
    except (BusError, RigError) as e:
        print(f"❌ {e}")
        return EXIT_FAIL
    except ValueError as e:
        print(f"❌ 參數錯誤：{e}")
        return EXIT_USAGE
    except KeyboardInterrupt:
        print("\n已中斷。")
        return EXIT_INTERRUPT


if __name__ == "__main__":
    sys.exit(main())
