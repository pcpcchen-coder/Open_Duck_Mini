"""週末用的工具（tools/）的判斷邏輯：全部是合成資料（mock），**不是實機驗證**。"""
import math
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import gyro_direction_check as gyro  # noqa: E402
import servo_voltage_limits as volt  # noqa: E402
import stance_vs_model as stance  # noqa: E402

G = 9.81


def motion(axis, sign, peak_deg=30.0, seconds=4.0, hz=50, unit=1.0, acc=None):
    """合成一個「轉過去、停一下、轉回來」的動作：gyro 在 axis 軸，積分峰值 sign × peak_deg。"""
    n = int(seconds * hz)
    out, total = [], math.radians(peak_deg)
    for k in range(n):
        t = k / hz
        u = t / seconds
        w = sign * total * 2 * math.pi / seconds * math.sin(2 * math.pi * u) * 0.5  # 轉過去再轉回來
        g = [0.0, 0.0, 0.0]
        g["xyz".index(axis)] = w * unit
        ang = sign * total * (1 - math.cos(2 * math.pi * u)) / 2
        a = [0.0, 0.0, G]
        if acc:
            i, s = acc
            a[i] = s * G * math.sin(abs(ang))
        out.append((t, tuple(a), tuple(g)))
    return out


def test_still_passes_and_big_bias_fails():
    still = [(k / 50, (0, 0, G), (0.002, -0.001, 0.0)) for k in range(100)]
    assert gyro.analyze("still", still)["ok"]
    deg_s = [(k / 50, (0, 0, G), (0.3, 0.0, 0.0)) for k in range(100)]
    assert not gyro.analyze("still", deg_s)["ok"]


def test_correct_directions_pass():
    assert gyro.analyze("pitch_forward", motion("y", +1, acc=(0, -1)))["ok"]
    assert gyro.analyze("roll_left", motion("x", -1, acc=(1, -1)))["ok"]
    assert gyro.analyze("yaw_left", motion("z", +1, peak_deg=90))["ok"]


def test_wrong_sign_wrong_axis_and_units_are_caught():
    r = gyro.analyze("pitch_forward", motion("y", -1, acc=(0, -1)))
    assert not r["ok"] and "方向相反" in r["why"]
    r = gyro.analyze("pitch_forward", motion("x", +1, acc=(0, -1)))
    assert not r["ok"] and "軸向" in r["why"]
    r = gyro.analyze("yaw_left", motion("z", +1, peak_deg=90, unit=180 / math.pi))  # 讀值是 °/s
    assert not r["ok"] and "單位" in r["why"]
    r = gyro.analyze("pitch_forward", motion("y", +1, acc=None))  # 加速度計沒變：動作沒做到
    assert not r["ok"] and "加速度計" in r["why"]


def test_stance_compare_flags_offsets_and_asymmetry():
    from servo_console.joints import STANCE
    model = dict(STANCE)
    assert stance.compare(dict(model), model)["ok"]
    bent = dict(model, left_knee=model["left_knee"] + math.radians(4))
    r = stance.compare(bent, model)
    assert not r["ok"] and any("left_knee" in w for w in r["warnings"]) and any("knee" in w and "不對稱" in w for w in r["warnings"])
    both = dict(model, left_hip_pitch=model["left_hip_pitch"] + math.radians(1.5), right_hip_pitch=model["right_hip_pitch"] - math.radians(1.5))
    assert stance.compare(both, model)["ok"]  # 兩邊一起偏 1.5°（鏡像）：對稱、也在 2° 內


def test_feetech_read_packet_and_reply():
    pkt = volt.build_read(23, 13, 8)
    assert pkt[:2] == b"\xff\xff" and pkt[2] == 23 and pkt[4] == volt.READ and pkt[-1] == volt.checksum(list(pkt[2:-1]))
    data = bytes([70, 80, 40, 0xE8, 0x03, 0, 0x2C, 0x2F])
    body = [23, len(data) + 2, 0x01, *data]
    reply = b"\x00" + bytes([0xFF, 0xFF, *body, volt.checksum(body)])
    err, got = volt.parse_reply(reply, 23, 8)
    assert err == 0x01 and got == data
    with pytest.raises(volt.ProtocolError):
        volt.parse_reply(reply[:-1] + b"\x00", 23, 8)  # 檢查碼錯
    with pytest.raises(volt.ProtocolError):
        volt.parse_reply(reply, 24, 8)
    with pytest.raises(ValueError):
        volt.build_read(23, 13, 0)


def test_only_read_instruction_exists():
    src = (Path(volt.__file__)).read_text(encoding="utf-8")
    assert "0x03" not in src and "WRITE" not in src  # 沒有寫入指令


def test_decode_and_judge():
    r = volt.decode_block(bytes([70, 80, 40, 0, 0, 0, 0x2C, 0x2F]), bytes([81, 31, 0, 0x01]))
    assert r["max_input_v"] == 8.0 and r["min_input_v"] == 4.0 and r["present_v"] == 8.1 and r["status"] == ["電壓"]
    j = volt.judge({10: r, 11: dict(r, max_input_v=14.0)}, {10: 8.1, 11: 8.1})
    assert j["address_verified"] and "1 顆" in j["notes"][0]
    j = volt.judge({10: r}, {10: 7.2})
    assert j["address_verified"] is False and "位址" in j["notes"][0] and len(j["notes"]) == 1
