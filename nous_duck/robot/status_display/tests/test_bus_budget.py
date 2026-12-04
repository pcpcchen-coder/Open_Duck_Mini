"""ADR-0025 裡的數字怎麼算出來的（估計；實機量過再更新）。

i2c-gpio（delay_us=2）的速度用 2026-11-28 的實測推（docs/validation/bno055-i2c-2026-11-28.md §2）：
讀 1 個位元組 0.36～0.38 ms、讀 8 個位元組 0.91～0.95 ms（Python smbus 呼叫，含系統呼叫的時間）。
一筆 I2C 的位元數：START＋每個位元組 9 位元（8 位元＋ACK）＋（重新 START）＋STOP，START／STOP 不另計。
"""
import math

import pytest

# 讀 1 個位元組＝位址寫＋暫存器＋重新開始＋位址讀＋1 位元組＝4 位元組；讀 8 個＝11 位元組
BITS_READ1 = 4 * 9
BITS_READ8 = 11 * 9
T_READ1_MS = (0.36 + 0.38) / 2
T_READ8_MS = (0.91 + 0.95) / 2

US_PER_BIT = (T_READ8_MS - T_READ1_MS) / (BITS_READ8 - BITS_READ1) * 1000
OVERHEAD_MS = T_READ1_MS - BITS_READ1 * US_PER_BIT / 1000


def write_ms(payload_bytes: int) -> float:
    """寫一筆：位址＋控制位元組＋資料。"""
    return OVERHEAD_MS + (payload_bytes + 2) * 9 * US_PER_BIT / 1000


def test_bus_speed_estimate():
    assert US_PER_BIT == pytest.approx(8.9, abs=0.1)  # 約 112 kbit/s
    assert 1000 / US_PER_BIT == pytest.approx(112, abs=2)
    assert OVERHEAD_MS == pytest.approx(0.05, abs=0.02)


def test_one_32_byte_write_is_about_2_8_ms():
    assert write_ms(32) == pytest.approx(2.8, abs=0.1)


def test_full_frames():
    sh1106 = 8 * (write_ms(3) + 4 * write_ms(32))  # 每頁：頁位址指令 3 位元組＋128 位元組分 4 筆
    ssd1306 = write_ms(6) + 32 * write_ms(32)  # 欄頁範圍指令 6 位元組＋1024 位元組分 32 筆
    one_shot = write_ms(1024)  # luma 自己管理匯流排時：整張一筆
    assert sh1106 == pytest.approx(92, abs=2)
    assert ssd1306 == pytest.approx(89, abs=2)
    assert one_shot == pytest.approx(82, abs=1)
    # 最多每 2 秒一張 → 平均每秒占匯流排
    assert sh1106 / 2 == pytest.approx(46, abs=1)
    # 一顆核心的比例（i2c-gpio 在核心裡忙等）
    assert sh1106 / 2000 * 100 == pytest.approx(4.6, abs=0.2)


def test_character_size_at_arm_length():
    """1.3 吋 128×64 OLED 的顯示區約 29.42 × 14.70 mm（常見模組規格，到貨要量）。"""
    pitch_mm = 29.42 / 128
    assert pitch_mm == pytest.approx(0.23, abs=0.005)
    char_mm = 16 * pitch_mm
    assert char_mm == pytest.approx(3.7, abs=0.05)
    arcmin = math.degrees(2 * math.atan(char_mm / 2 / 600)) * 60
    assert arcmin == pytest.approx(21, abs=0.5)


def test_pull_ups_in_parallel():
    """接法 S：Pi 板上 GPIO 2／3 的 1.8 k 和模組的 4.7 k～10 k 並聯。"""
    lo = 1 / (1 / 1.8 + 1 / 4.7)
    hi = 1 / (1 / 1.8 + 1 / 10)
    assert lo == pytest.approx(1.3, abs=0.05) and hi == pytest.approx(1.53, abs=0.05)
    assert 3.3 / lo == pytest.approx(2.5, abs=0.1)  # mA，SDA 拉低時
