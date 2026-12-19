"""兩顆 STS3215 舵機實體對調之後，把 ID 換回對應的位置（**會寫 EEPROM**）。

為什麼：2026-12-09 右轉時右膝（ID 13）在右腳單撐的固定偏差比左膝大，暫存器設定和左膝相同；
C 線建議做對調測試。使用者把 ID 13 和頭部俯仰 ID 31 兩顆實體互換（同一批 STS3215）。換完後裝在右膝的
那顆 ID 還是 31、裝在頭部的還是 13，要把兩顆的 ID 互換，上游與 duckd 才會照位置找到它們。

做法（照 Feetech STS 記憶體表：5＝ID、40＝扭力開關、55＝EEPROM 鎖）：

1. 先 PING 確認兩顆都在、暫時 ID 沒人用；任何一顆扭力開著就不做（寫 EEPROM 前要先關扭力，
   這個工具**不會**替你關，免得舵機突然放鬆）。
2. A → 暫時 ID → 確認；B → A → 確認；暫時 ID → B → 確認。每一步：解鎖（55=0）、寫 ID（5）、
   用新 ID 上鎖（55=1），再 PING 新舊 ID 確認。
3. 任何一步失敗就停下並照實印出目前哪個 ID 在哪裡，不往下做。

用法（Pi 上，匯流排要空著：duckd 要先借出，見 `--duckd-handoff`）：

    ~/duck/runtime-venv/bin/python servo_swap_id.py 13 31 --duckd-handoff          # 只檢查、印出計畫
    ~/duck/runtime-venv/bin/python servo_swap_id.py 13 31 --duckd-handoff --write  # 真的寫

封包與計畫用假匯流排做單元測試（`tests/test_servo_swap_id.py`）；**實機寫入要使用者當場同意**。
2026-12-10 實機用過一次（ID 13 ↔ 31），重掃確認兩顆的位置互換。

和其他改 ID 的工具怎麼分（都會寫 EEPROM 的 ID）：

- 這支：**兩顆都裝在鴨子上、都在同一條匯流排**時互換 ID（經暫時 ID 99），可以經 duckd 借匯流排。
- `robot/tracks` 的 `duck_tracks setid --from A --to B`：**匯流排上只接一顆**時改成任意 ID（會先掃描確認只有一顆）。
  加 `--allow-others` 時匯流排上可以有其他舵機（只改 A，B 已在線就拒絕；不經 duckd 借匯流排，要先停 duckd）。
  拆腿版把沿用的踝舵機 14、24 改成履帶驅動 ID 41、40，用這個（2026-12-19 起用 `--allow-others`）。
- `tools/servo_bench.py`：新舵機的整套初始設定（模式、加速度、PID、ID、轉到零位），一次一顆。
"""
from __future__ import annotations

import argparse
import sys
import time

PING, READ, WRITE = 0x01, 0x02, 0x03
ADDR_ID, ADDR_TORQUE, ADDR_LOCK = 5, 40, 55
TEMP_ID = 99
VOLTAGE_BIT = 0x01


class BusError(RuntimeError):
    pass


def checksum(body: list[int]) -> int:
    return (~sum(body)) & 0xFF


def packet(servo_id: int, instr: int, params: list[int] = ()) -> bytes:
    if not 0 <= servo_id <= 253:
        raise ValueError(f"ID {servo_id} 超出 0–253")
    body = [servo_id, len(params) + 2, instr, *params]
    return bytes([0xFF, 0xFF, *body, checksum(body)])


def parse_status(data: bytes, servo_id: int) -> tuple[int, bytes]:
    """回應：FF FF ID LEN ERR PARAMS… CHK。回傳（錯誤位元組, 參數）。"""
    i = data.find(b"\xff\xff")
    if i < 0 or len(data) < i + 6:
        raise BusError(f"ID {servo_id} 沒有回應（{data.hex()}）")
    ln = data[i + 3]
    pkt = data[i:i + 4 + ln]
    if len(pkt) < 4 + ln or pkt[2] != servo_id:
        raise BusError(f"ID {servo_id} 回應不完整或 ID 不對（{data.hex()}）")
    if checksum(list(pkt[2:-1])) != pkt[-1]:
        raise BusError(f"ID {servo_id} 回應檢查碼不對")
    return pkt[4], bytes(pkt[5:-1])


class Bus:
    """包住 pyserial（或測試用的假物件）：write(bytes)、read(n)、reset_input_buffer()。"""

    def __init__(self, port):
        self.port = port

    def _xfer(self, sid: int, instr: int, params: list[int], reply_len: int) -> tuple[int, bytes]:
        self.port.reset_input_buffer()
        self.port.write(packet(sid, instr, params))
        return parse_status(self.port.read(6 + reply_len + 8), sid)

    def ping(self, sid: int) -> bool:
        try:
            self._xfer(sid, PING, [], 0)
            return True
        except BusError:
            return False

    def read_byte(self, sid: int, addr: int) -> int:
        _, data = self._xfer(sid, READ, [addr, 1], 1)
        if len(data) != 1:
            raise BusError(f"ID {sid} 位址 {addr} 讀到 {len(data)} 個位元組")
        return data[0]

    def write_byte(self, sid: int, addr: int, value: int) -> None:
        err, _ = self._xfer(sid, WRITE, [addr, value], 0)
        # 0x01 是「輸入電壓」狀態位元：電池充飽（8.1–8.4 V）高於 EEPROM 上限 8.0 V 時一直亮著（2026-12-10 實機），
        # 不代表這次寫入失敗；其他位元（角度感測器、溫度、電流、過載…）照樣當錯誤
        if err & ~VOLTAGE_BIT:
            raise BusError(f"ID {sid} 寫位址 {addr} 回報錯誤 0x{err:02x}")


def check(bus: Bus, a: int, b: int, temp: int = TEMP_ID) -> list[str]:
    """寫之前的檢查；回傳問題清單（空的才可以寫）。"""
    problems = []
    if len({a, b, temp}) != 3:
        problems.append("兩個 ID 和暫時 ID 要三個都不同")
    for sid in (a, b):
        if not bus.ping(sid):
            problems.append(f"ID {sid} 沒有回應")
        else:
            try:
                if bus.read_byte(sid, ADDR_TORQUE):
                    problems.append(f"ID {sid} 扭力開著：先放鬆再改 ID")
            except BusError as exc:
                problems.append(str(exc))
    if bus.ping(temp):
        problems.append(f"暫時 ID {temp} 已經有舵機在用")
    return problems


def change_id(bus: Bus, old: int, new: int) -> None:
    if bus.ping(new):
        raise BusError(f"ID {new} 已經有舵機，不把 {old} 改成 {new}")
    bus.write_byte(old, ADDR_LOCK, 0)
    bus.write_byte(old, ADDR_ID, new)
    time.sleep(0.05)
    bus.write_byte(new, ADDR_LOCK, 1)
    if not bus.ping(new) or bus.ping(old):
        raise BusError(f"改完後確認失敗：ID {new} 回應={bus.ping(new)}、ID {old} 回應={bus.ping(old)}")


def swap(bus: Bus, a: int, b: int, temp: int = TEMP_ID, log=print) -> None:
    for old, new in ((a, temp), (b, a), (temp, b)):
        log(f"ID {old} → {new}")
        change_id(bus, old, new)
    log(f"完成：ID {a} 和 {b} 已互換")


def main() -> int:  # pragma: no cover - 只在鴨子上跑
    p = argparse.ArgumentParser(description="互換兩顆舵機的 ID（會寫 EEPROM）")
    p.add_argument("a", type=int)
    p.add_argument("b", type=int)
    p.add_argument("--temp-id", type=int, default=TEMP_ID)
    p.add_argument("--port", default="/dev/ttyACM0")
    p.add_argument("--write", action="store_true", help="真的寫；沒加只檢查")
    p.add_argument("--duckd-handoff", action="store_true", help="先向 duckd 借匯流排，結束後交還")
    p.add_argument("--console-dir", default="/home/duck/duck/console")
    args = p.parse_args()
    import serial

    h = None
    if args.duckd_handoff:
        sys.path.insert(0, args.console_dir)
        from servo_console.handoff import DuckdHandoff
        h = DuckdHandoff()
        print("借匯流排：", h.lend())
    try:
        with serial.Serial(args.port, 1000000, timeout=0.05) as s:
            bus = Bus(s)
            problems = check(bus, args.a, args.b, args.temp_id)
            if problems:
                print("不寫：", "；".join(problems))
                return 2
            print(f"檢查通過：ID {args.a}、{args.b} 都在、扭力關著，暫時 ID {args.temp_id} 沒人用")
            if not args.write:
                print("沒加 --write，只檢查")
                return 0
            try:
                swap(bus, args.a, args.b, args.temp_id)
            except BusError as exc:
                found = [sid for sid in (args.a, args.b, args.temp_id) if bus.ping(sid)]
                print(f"中途失敗：{exc}；目前回應的 ID：{found}")
                return 3
    finally:
        if h is not None:
            print("交還匯流排：", h.reclaim())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
