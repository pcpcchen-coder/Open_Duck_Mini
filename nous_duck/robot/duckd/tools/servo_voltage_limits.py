"""走路前提第 3 項：讀 14 顆舵機的電壓上限設定（**唯讀**）。

    ~/duck/runtime-venv/bin/python ~/duck/duckd/tools/servo_voltage_limits.py

為什麼：2026-11-28 剛充飽（8.1 V）時，12～13 顆同時回報「電壓」旗標；推測是 EEPROM 裡的「最高輸入電壓」
比充飽的電池低（7.4 V 版 STS3215 常見預設 8.0 V），但沒有讀過暫存器確認。

- **只送 Feetech 協定的 READ 指令（0x02）**：這個檔案沒有任何寫入的函式，不改 EEPROM、不開扭力。
- 匯流排要空著：duckd 先 `duckd-ctl rest` 或停止；舵機控制台要「釋放硬體」。有人占著就不讀。
- 暫存器位址照 Feetech STS 系列的記憶體表（13 最高溫度、14 最高輸入電壓、15 最低輸入電壓、19 保護開關、
  20 LED 警示、62 現在電壓、63 現在溫度、65 狀態）。**這份表沒有在這隻鴨子上核對過**，所以同一次也用 pypot
  讀「現在電壓」比對位址 62：一致才相信這次讀到的其他值；不一致就照實說位址可能不對。
- 封包組裝與解析用假資料做單元測試（`tests/test_walk_tools.py`）；**實機要等週末使用者在場**。
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

READ = 0x02
REG = {"max_temp_c": 13, "max_input_v": 14, "min_input_v": 15, "unload_condition": 19, "led_alarm": 20,
       "present_v": 62, "present_temp_c": 63, "status": 65}
STATUS_BITS = {1: "電壓", 2: "角度感測器", 4: "溫度", 8: "電流", 32: "過載"}  # 和舵機控制台 bus.py 同一份


class ProtocolError(RuntimeError):
    pass


def checksum(body: list[int]) -> int:
    return (~sum(body)) & 0xFF


def build_read(servo_id: int, addr: int, length: int) -> bytes:
    if not (0 <= servo_id <= 253 and 0 <= addr <= 255 and 1 <= length <= 64):
        raise ValueError("參數超出範圍")
    body = [servo_id, 4, READ, addr, length]
    return bytes([0xFF, 0xFF, *body, checksum(body)])


def parse_reply(data: bytes, servo_id: int, length: int) -> tuple[int, bytes]:
    """回傳（錯誤位元組, 資料）。格式：FF FF ID LEN ERR DATA… CHK，LEN＝資料長度＋2。"""
    i = data.find(b"\xff\xff")
    if i < 0 or len(data) < i + 6 + length:
        raise ProtocolError(f"回應太短或沒有標頭（{data.hex()}）")
    pkt = data[i:i + 6 + length]
    sid, ln, err = pkt[2], pkt[3], pkt[4]
    if sid != servo_id:
        raise ProtocolError(f"回應的 ID 是 {sid}，預期 {servo_id}")
    if ln != length + 2:
        raise ProtocolError(f"回應長度 {ln}，預期 {length + 2}")
    if checksum(list(pkt[2:-1])) != pkt[-1]:
        raise ProtocolError("檢查碼不對")
    return err, bytes(pkt[5:-1])


def decode_block(low: bytes, high: bytes) -> dict:
    """low＝位址 13～20 的 8 個位元組，high＝位址 62～65 的 4 個位元組。"""
    return {
        "max_temp_c": low[0], "max_input_v": low[1] / 10.0, "min_input_v": low[2] / 10.0,
        "unload_condition": low[6], "led_alarm": low[7],
        "present_v": high[0] / 10.0, "present_temp_c": high[1], "status": [t for b, t in STATUS_BITS.items() if high[3] & b],
    }


def judge(rows: dict[int, dict], pypot_volts: dict[int, float] | None) -> dict:
    """看位址對不對、上限是不是比充飽的電池（8.4 V）低。"""
    notes, verified = [], None
    if pypot_volts:
        diffs = [abs(rows[i]["present_v"] - v) for i, v in pypot_volts.items() if i in rows]
        verified = bool(diffs) and max(diffs) <= 0.15
        if not verified:
            notes.append("位址 62 讀到的電壓和 pypot 不一樣：記憶體表的位址可能不對，下面的上限值不要相信")
    low = sorted({r["max_input_v"] for r in rows.values()})
    if verified is not False and low and low[0] < 8.4:
        bad = [i for i, r in rows.items() if r["max_input_v"] < 8.4]
        notes.append(f"{len(bad)} 顆的最高輸入電壓 < 8.4 V（{low[0]:.1f} V）：充飽的 2S 電池會觸發電壓旗標")
    return {"address_verified": verified, "notes": notes}


def main() -> int:  # pragma: no cover - 只在鴨子上跑
    here = Path(__file__).resolve()
    sys.path.insert(0, str(here.parents[1]))
    from duckd._paths import ensure_sibling_packages

    ensure_sibling_packages()
    import serial
    from servo_console.bus import FeetechBus
    from servo_console.controller import scan_port_users
    from servo_console.joints import JOINT_TABLE

    port = "/dev/ttyACM0"
    users = scan_port_users([port])
    if users:
        print("匯流排有人占著，不讀：", users)
        return 2
    ids = [sid for _, sid, _, _ in JOINT_TABLE]
    rows: dict[int, dict] = {}
    with serial.Serial(port, 1000000, timeout=0.05) as s:
        for sid in ids:
            try:
                parts = []
                for addr, ln in ((13, 8), (62, 4)):
                    s.reset_input_buffer()
                    s.write(build_read(sid, addr, ln))
                    err, data = parse_reply(s.read(6 + ln + 8), sid, ln)
                    parts.append(data)
                rows[sid] = decode_block(*parts)
            except (ProtocolError, OSError) as exc:
                print(f"ID {sid} 讀不到：{exc}")
    pypot_volts = None
    bus = FeetechBus(port)
    try:
        bus.open()
        v = bus.read_status(list(rows))["voltage"]
        pypot_volts = dict(zip(rows, v))
    except Exception as exc:  # noqa: BLE001
        print("pypot 讀現在電壓失敗（只能看位址表的值）：", exc)
    finally:
        bus.close()
    j = judge(rows, pypot_volts)
    for sid, r in rows.items():
        print(f"ID {sid:2d} 最高 {r['max_input_v']:.1f} V 最低 {r['min_input_v']:.1f} V 最高溫 {r['max_temp_c']} °C "
              f"現在 {r['present_v']:.1f} V {r['present_temp_c']} °C 旗標 {'、'.join(r['status']) or '無'}")
    print("\n位址核對：" + {True: "一致（位址 62 和 pypot 讀到的電壓相同）", False: "不一致", None: "沒辦法核對"}[j["address_verified"]])
    for n in j["notes"]:
        print("注意：" + n)
    out = Path.home() / "duck" / f"servo_voltage_limits-{time.strftime('%Y%m%d-%H%M%S')}.json"
    out.write_text(json.dumps({"rows": rows, **j}, ensure_ascii=False, indent=1))
    print(f"結果寫在 {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
