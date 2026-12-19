"""溫度、電壓停車的濾波：每顆最近 3 筆新讀值裡有 2 筆過門檻才停（單元測試＋模擬匯流排，沒有實機）。

觸發這個改動的現象是實機觀察（2026-12-19 T3），濾波本身沒有在實機上跑過。
"""
import pytest

from duck_tracks.drive import DriveConfig
from duck_tracks.rig import RigConfig, TrackRig
from duck_tracks.safety import Limits, SafetyMonitor
from duck_tracks.sim import SimClock, SimLink, SimServo
from duck_tracks.sts import Bus
from duck_tracks.wheel import MODE_WHEEL, STATUS_OVERHEAT, Telemetry


def tel(sid=40, temp=30, volt=7.7, status=0, current_ma=40.0):
    return Telemetry(sid=sid, position_raw=0, speed_steps=0, load_pct=0, voltage_v=volt, temp_c=temp,
                     status=status, moving=0, current_ma=current_ma)


def feed(m, volts=None, temps=None, sid=40, dt=0.05):
    """依序餵讀值，回傳第一次判定停車是第幾筆（1 起算；沒停回 None）。"""
    n = len(volts or temps)
    volts = volts or [7.7] * n
    temps = temps or [30] * n
    for k, (v, t) in enumerate(zip(volts, temps)):
        if m.check({sid: tel(sid, temp=t, volt=v)}, k * dt).stop:
            return k + 1
    return None


# 單筆不停、兩筆停 ---------------------------------------------------------------


def test_single_low_voltage_reading_warns_but_does_not_stop():
    m = SafetyMonitor()
    assert feed(m, volts=[7.7, 7.7, 6.0, 7.7, 7.7, 7.7]) is None
    assert m.outlier_counts[40]["電壓"] == 1


def test_single_hot_reading_does_not_stop():
    assert feed(SafetyMonitor(), temps=[30, 30, 80, 30, 30]) is None


def test_two_consecutive_low_readings_stop_on_the_second():
    m = SafetyMonitor()
    assert feed(m, volts=[7.7, 7.7, 6.5, 6.5]) == 4
    assert "最近 3 筆有 2 筆 < 6.6 V" in m.reasons[0]


def test_two_of_three_with_a_good_reading_between_still_stop():
    """真的掉壓時中間夾一筆看起來正常的雜訊，照樣停（「連續 N 筆」做法會重新計數）。"""
    assert feed(SafetyMonitor(), volts=[7.7, 6.4, 7.7, 6.4]) == 4


def test_sustained_overheat_stops_on_second_reading():
    assert feed(SafetyMonitor(), temps=[60, 65, 66]) == 3


def test_thresholds_unchanged():
    lim = Limits()
    assert (lim.volt_stop_v, lim.temp_stop_c, lim.temp_warn_c) == (6.6, 65, 60)
    m = SafetyMonitor()
    assert feed(m, volts=[6.6, 6.6, 6.6]) is None  # 6.6 不算低於 6.6
    assert feed(SafetyMonitor(), temps=[64, 64, 64]) is None


@pytest.mark.parametrize("window,needed,expect", [(3, 2, 3), (3, 3, 4), (1, 1, 2)])
def test_confirm_settings(window, needed, expect):
    """2／3（預設）、3／3（連續 3 筆）、1／1（舊行為：一讀到就停）。"""
    m = SafetyMonitor(Limits(confirm_window=window, confirm_needed=needed))
    assert feed(m, volts=[7.7, 6.0, 6.0, 6.0, 6.0]) == expect


def test_bad_confirm_settings_rejected():
    with pytest.raises(ValueError):
        Limits(confirm_window=3, confirm_needed=4)


# 沒濾波的照舊立即停 -------------------------------------------------------------


def test_status_bits_and_bus_failures_still_immediate():
    m = SafetyMonitor()
    assert m.check({40: tel(status=STATUS_OVERHEAT)}, 0.0).stop
    m = SafetyMonitor()
    for k in range(2):
        assert not m.check({40: None}, k * 0.05).stop
    assert m.check({40: None}, 0.1).stop  # 連續 3 次讀取失敗，和以前一樣


# 新讀值才計數（控制台／duckd 每 0.5 s 才讀一次溫度、電壓）--------------------------


def test_held_values_are_not_counted_twice():
    m = SafetyMonitor()
    m.check({40: tel(volt=7.7)}, 0.0, fresh={40})
    m.check({40: tel(volt=6.0)}, 0.5, fresh={40})  # 新讀到一筆低值
    for k in range(1, 10):  # 沿用同一筆舊值 9 拍：不能當成 9 筆
        assert not m.check({40: tel(volt=6.0)}, 0.5 + k * 0.05, fresh=set()).stop
    assert not m.check({40: tel(volt=7.7)}, 1.0, fresh={40}).stop


def test_worst_delay():
    lim = Limits()
    assert lim.worst_delay_s(0.05) == pytest.approx(0.10)  # 台架 CLI 20 Hz
    assert lim.worst_delay_s(0.5) == pytest.approx(1.0)  # 控制台／duckd 的慢速讀值


# 台架迴圈：從電壓掉下去到判定停車的週期數 -------------------------------------------


def test_rig_stops_within_worst_delay_after_real_drop():
    clock = SimClock()
    link = SimLink([SimServo(40, mode=MODE_WHEEL), SimServo(41, mode=MODE_WHEEL)], clock=clock)
    cfg = DriveConfig()
    rig = TrackRig(Bus(link, timeout=0.001), RigConfig(40, 41), cfg, clock, out=lambda *_: None)
    rig.check_ready()
    rig.start()
    period = rig.period
    for _ in range(10):
        rig.drive.command(0.05, 0.0, clock.now())
        rig.step()
        clock.sleep(period)
    link.servo(41).supply_v = 6.2  # 電壓真的掉下去，之後一直低
    t_drop = clock.now()
    tripped = None
    for _ in range(10):
        rig.drive.command(0.05, 0.0, clock.now())
        rec = rig.step()
        if rec["estop_reason"]:
            tripped = clock.now()
            break
        clock.sleep(period)
    assert tripped is not None and "電壓" in rec["estop_reason"]
    assert tripped - t_drop <= Limits().worst_delay_s(period) + 1e-9
    # 紀錄檔：原始讀值和中位數分開
    assert rec["right_voltage_v"] < 6.6 and rec["right_voltage_med_v"] < 6.6


# 實機回放 ---------------------------------------------------------------------
# 資料來源：2026-12-19 實機 T3（架空），A 線從台架紀錄檔挑出的讀值，每 50 ms 一筆，狀態位元左右都是 0。
# 只取有寫出時間的數值；「偶爾單筆 7.8 V」沒有時間，沒放進來（7.8 比基準高，不影響停車判斷）。

T3_DT = 0.05
T3_N = 80  # 0～3.95 s


def _series(base, spikes):
    xs = [base] * T3_N
    for t, v in spikes.items():
        xs[round(t / T3_DT)] = v
    return xs


T3_LEFT_RUN = {  # 左 40 在轉、右 41 沒出力
    "right_voltage": _series(7.7, {1.2505: 7.5, 3.3506: 6.9}),
    "left_temp": _series(30, {0.95: 32, 1.30: 31, 1.35: 32, 2.25: 32}),
}
T3_RIGHT_RUN = {  # 右 41 在轉、左 40 沒出力
    "left_voltage": _series(7.7, {2.1004: 7.3}),
    "right_temp": _series(29, {0.15: 32, 0.85: 35, 2.35: 37, 2.65: 33, 2.90: 38, 3.60: 34}),
}


def _replay(volt40, temp40, volt41, temp41, limits=None):
    m = SafetyMonitor(limits)
    for k in range(T3_N):
        v = m.check({40: tel(40, temp=temp40[k], volt=volt40[k]), 41: tel(41, temp=temp41[k], volt=volt41[k])},
                    k * T3_DT)
        if v.stop:
            return m, k
    return m, None


def test_replay_t3_left_run():
    m, stop = _replay([7.7] * T3_N, T3_LEFT_RUN["left_temp"], T3_LEFT_RUN["right_voltage"], [29] * T3_N)
    assert stop is None
    assert m.outlier_counts[41]["電壓"] == 1  # 6.9 V（7.5 V 差 0.2 V，不到 0.3 V）
    assert m.outlier_counts[40]["溫度"] == 0  # 最多 +2 °C


def test_replay_t3_right_run():
    m, stop = _replay(T3_RIGHT_RUN["left_voltage"], [30] * T3_N, [7.7] * T3_N, T3_RIGHT_RUN["right_temp"])
    assert stop is None
    assert m.outlier_counts[40]["電壓"] == 1  # 7.3 V
    assert m.outlier_counts[41]["溫度"] == 6  # +3～+9 °C 的 6 筆


# 同一天 T3 兩邊 −1000 steps/s 8 s（A 線補充）：右 41 兩筆單筆怪讀值，status 0、讀取成功、電流 39 mA。
# t=6.0007 溫度 42 °C（前後 29–31）、電壓 7.6；t=6.6005 電壓 6.9 V（前後 7.6–7.7）。
# 兩邊 +1000 那段沒有單筆怪讀值，不另外回放。基準取 7.7 V、30 °C（前後範圍的中間）。
T3_BOTH_N = 160  # 8 s


def _series_n(n, base, spikes):
    xs = [base] * n
    for t, v in spikes.items():
        xs[round(t / T3_DT)] = v
    return xs


def test_replay_t3_both_reverse_1000():
    volt41 = _series_n(T3_BOTH_N, 7.7, {6.0007: 7.6, 6.6005: 6.9})
    temp41 = _series_n(T3_BOTH_N, 30, {6.0007: 42})
    m = SafetyMonitor()
    for k in range(T3_BOTH_N):
        v = m.check({40: tel(40, temp=30, volt=7.7), 41: tel(41, temp=temp41[k], volt=volt41[k], current_ma=39.0)},
                    k * T3_DT)
        assert not v.stop, (k, v.reasons)
    assert m.outlier_counts[41] == {"電壓": 1, "溫度": 1}  # 6.9 V、42 °C（7.6 V 差 0.1 V 不算）
    assert m.outlier_counts[40] == {"電壓": 0, "溫度": 0}


def test_replay_t3_pattern_near_thresholds():
    """同樣的跳動形狀搬到門檻附近（假設的情境，不是實機數字）：
    電壓基準 6.9 V、單筆往下掉 0.8 V；溫度基準 58 °C、單筆往上 +9 °C。
    舊做法（1／1）會誤停，新做法不停。"""
    shift_v = 6.9 - 7.7
    volt41 = [round(x + shift_v, 2) for x in T3_LEFT_RUN["right_voltage"]]
    temp41 = [x + (58 - 29) for x in T3_RIGHT_RUN["right_temp"]]
    _, old = _replay([7.7] * T3_N, [30] * T3_N, volt41, temp41, Limits(confirm_window=1, confirm_needed=1))
    assert old is not None
    _, new = _replay([7.7] * T3_N, [30] * T3_N, volt41, temp41)
    assert new is None
