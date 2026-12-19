"""陀螺儀比例係數（ADR-0027 §2.1）：IMU 校正檔、只在來源層套一次、CLI 校正輔助。

0.972 是 A 線 2026-12-19 的實測（正方形一圈陀螺儀報 359.7°，使用者對照地板接縫說還要往左補約 10°；
套用後原地左轉 720° 停在 719.8°，目視回到原位；A 線回報、整合線轉述）。這裡只當 fixture 用；
模擬的「晶片比例誤差」是常數（--sim-gyro-gain），不是晶片模型。
"""
import json
import math

import pytest

from duck_tracks import heading as hdg
from duck_tracks import imu_calibration as imucal
from duck_tracks.__main__ import main

D = math.pi / 180
CAL = ["--left-sign", "-1", "--right-sign", "1"]
GAIN = 1 / 0.972  # 模擬：陀螺儀多報約 2.9 %


def test_scale_from_observation_matches_a_line_numbers():
    assert imucal.scale_from_observation(1.0, 359.7 * D, 10 * D) == pytest.approx(0.972, abs=0.001)
    assert imucal.scale_from_observation(1.0, -359.7 * D, 10 * D) == pytest.approx(0.972, abs=0.001)  # 右轉
    assert imucal.scale_from_observation(1.0, 360 * D, -7.2 * D) == pytest.approx(1.02)  # 轉過頭
    assert imucal.scale_from_observation(0.972, 720 * D, 0.0) == pytest.approx(0.972)  # 已經對了：不變
    with pytest.raises(ValueError, match="至少轉一圈"):
        imucal.scale_from_observation(1.0, 45 * D, 1 * D)
    with pytest.raises(ValueError, match="不合理"):
        imucal.scale_from_observation(1.0, 360 * D, 400 * D)


def test_imu_calibration_file(tmp_path):
    p = tmp_path / "imu.json"
    st = imucal.load_imu_calibration(p)
    assert st.scale == 1.0 and st.error is None and "未校正" in st.describe()
    imucal.write_imu_calibration(imucal.ImuCalibration(0.972, "fixture"), p)
    st = imucal.load_imu_calibration(p)
    assert st.scale == 0.972 and "fixture" in st.describe()
    for bad in ({"gyro_z_scale": 0.972}, {"gyro_z_scale": 0.972, "source": "x", "typo": 1},
                {"gyro_z_scale": 1.5, "source": "x"}, {"gyro_z_scale": "0.97", "source": "x"},
                {"gyro_z_scale": 0.97, "source": " "}, [0.97]):
        p.write_text(json.dumps(bad), encoding="utf-8")
        st = imucal.load_imu_calibration(p)
        assert st.error and st.calibration is None, bad
    p.write_text("{", encoding="utf-8")
    assert imucal.load_imu_calibration(p).error


def test_scale_applied_once_in_the_source_layer():
    g = hdg.GyroIntegrator(lambda: 0.5 * GAIN + 0.01, bias=0.01, scale=0.972)
    for k in range(21):
        r = g.read(k * 0.05)
    assert r.rate == pytest.approx(0.5, rel=1e-3)  # 讀值已經是「乘過係數、扣過零偏」
    assert r.yaw == pytest.approx(0.5, rel=1e-3)
    assert g.raw_rate() == pytest.approx(0.5 * GAIN + 0.01)  # 估零偏用的是原始值


def test_background_gyro_scale():
    t = [0.0]
    g = hdg.BackgroundGyro(lambda: 1.0, scale=0.972, bias=0.0, clock=lambda: t[0])
    for _ in range(51):
        g.sample_once()
        t[0] += 0.02
    t[0] -= 0.02
    assert g.read(t[0]).yaw == pytest.approx(0.972, rel=1e-6)


def _setup():
    assert main(["setup", "--sim", "--yes"]) == 0


def _turn_out(capsys, *extra):
    _setup()
    capsys.readouterr()
    rc = main(["turn", "--sim", "--deg", "360", "--sim-slip", "0.37", "--sim-gyro-gain", str(GAIN), *CAL, *extra])
    return rc, capsys.readouterr().out


def test_turn_uncalibrated_overreporting_gyro_falls_short(capsys):
    rc, out = _turn_out(capsys)
    assert rc == 0 and "未校正" in out
    assert "真實轉角 +350" in out or "真實轉角 +349" in out or "真實轉角 +351" in out, out


def test_turn_with_scale_reaches_true_angle(capsys):
    rc, out = _turn_out(capsys, "--gyro-scale", "0.972")
    assert rc == 0 and "陀螺儀比例係數 0.972（命令列" in out
    assert "真實轉角 +359" in out or "真實轉角 +360" in out, out


def test_turn_reads_scale_from_imu_calibration_file(capsys, tmp_path):
    p = tmp_path / "imu.json"
    imucal.write_imu_calibration(imucal.ImuCalibration(0.972, "fixture：A 線 12-19"), p)
    rc, out = _turn_out(capsys, "--imu-calibration", str(p))
    assert rc == 0 and "fixture：A 線 12-19" in out
    assert "真實轉角 +359" in out or "真實轉角 +360" in out, out


def test_turn_refuses_broken_imu_calibration_before_touching_bus(capsys, tmp_path):
    p = tmp_path / "imu.json"
    p.write_text('{"gyro_z_scale": 0.972}', encoding="utf-8")
    _setup()
    capsys.readouterr()
    rc = main(["turn", "--sim", "--deg", "90", "--imu-calibration", str(p), *CAL])
    out = capsys.readouterr().out
    assert rc == 1 and "IMU 校正檔讀不懂" in out and "模擬匯流排" not in out


def test_gyro_scale_cli_offline_computes_without_writing(capsys, tmp_path):
    p = tmp_path / "imu.json"
    rc = main(["gyro-scale", "--measured-deg", "359.7", "--short-deg", "10", "--imu-calibration", str(p), *CAL])
    out = capsys.readouterr().out
    assert rc == 0 and "0.972" in out and "沒有寫檔" in out
    assert not p.exists()


def test_gyro_scale_cli_sim_run_asks_and_writes_after_yes(capsys, tmp_path, monkeypatch):
    p = tmp_path / "imu.json"
    _setup()
    capsys.readouterr()
    answers = iter(["10.2", "yes"])  # 模擬「人目視」：真實轉角少了約 2.8 %（720° 時約 20°，一圈時約 10°）
    monkeypatch.setattr("builtins.input", lambda prompt="": next(answers))
    rc = main(["gyro-scale", "--sim", "--turns", "1", "--sim-slip", "0.37", "--sim-gyro-gain", str(GAIN),
               "--imu-calibration", str(p), "--write", "--source", "fixture 模擬", *CAL])
    out = capsys.readouterr().out
    assert rc == 0, out
    st = imucal.load_imu_calibration(p)
    assert st.scale == pytest.approx(0.972, abs=0.002) and st.calibration.source == "fixture 模擬"


def test_gyro_scale_cli_write_cancelled(capsys, tmp_path, monkeypatch):
    p = tmp_path / "imu.json"
    monkeypatch.setattr("builtins.input", lambda prompt="": "no")
    rc = main(["gyro-scale", "--measured-deg", "359.7", "--short-deg", "10", "--imu-calibration", str(p),
               "--write", "--source", "x", *CAL])
    assert rc == 1 and not p.exists() and "已取消" in capsys.readouterr().out


def test_gyro_scale_cli_write_needs_source(capsys, tmp_path):
    rc = main(["gyro-scale", "--measured-deg", "359.7", "--short-deg", "10", "--imu-calibration",
               str(tmp_path / "imu.json"), "--write", *CAL])
    assert rc != 0 and "--source" in capsys.readouterr().out
