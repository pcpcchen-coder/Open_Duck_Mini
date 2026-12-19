"""這台車的履帶校正檔（duck_tracks.calibration）與台架 CLI 的讀法。單元測試＋模擬匯流排。

測試裡的 T3 數值（左 40 −1、右 41 +1）來自 2026-12-19 實機 T3（使用者目視），這裡只當測試資料。
"""
import json

import pytest

from duck_tracks import calibration as cal
from duck_tracks.__main__ import main

T3 = {"left_id": 40, "right_id": 41, "left_sign": -1, "right_sign": 1, "source": "2026-12-19 實機 T3，使用者目視"}


def write(tmp_path, data, name="cal.json"):
    f = tmp_path / name
    f.write_text(json.dumps(data, ensure_ascii=False) if not isinstance(data, str) else data, encoding="utf-8")
    return f


# 讀檔 ------------------------------------------------------------------------


def test_load_t3_values(tmp_path):
    st = cal.load_calibration(write(tmp_path, T3))
    assert st.calibrated and st.reason is None
    assert (st.left_id, st.right_id, st.signs) == (40, 41, (-1, 1))
    assert "使用者目視" in st.describe() and "−1" not in st.describe()  # 用 ASCII 的 +1／-1 印
    assert st.snapshot()["source"] == T3["source"]


def test_missing_file_is_uncalibrated_with_defaults(tmp_path):
    st = cal.load_calibration(tmp_path / "nope.json")
    assert not st.calibrated and st.error is None
    assert "方向未校正" in st.reason and "nope.json" in st.reason
    assert (st.left_id, st.right_id, st.signs) == (40, 41, (1, -1))
    assert st.snapshot()["left_sign"] is None  # 未校正時頁面不顯示假的正負號


@pytest.mark.parametrize("data,needle", [
    ("{not json", "讀不懂"),
    ([1, 2], "JSON 物件"),
    ({k: v for k, v in T3.items() if k != "source"}, "少了欄位 source"),
    ({**T3, "left_sgin": 1}, "不認得的欄位 left_sgin"),
    ({**T3, "left_sign": 0}, "left_sign 只能是 1 或 -1"),
    ({**T3, "right_sign": "+1"}, "right_sign 要是整數"),
    ({**T3, "left_sign": True}, "left_sign 要是整數"),
    ({**T3, "right_id": 40}, "不能相同"),
    ({**T3, "left_id": 24}, "10–33"),
    ({**T3, "left_id": 300}, "0–253"),
    ({**T3, "source": "  "}, "source"),
])
def test_bad_files_are_uncalibrated_and_say_why(tmp_path, data, needle):
    st = cal.load_calibration(write(tmp_path, data))
    assert not st.calibrated
    assert needle in st.reason and st.reason.startswith("方向未校正")


def test_write_roundtrip(tmp_path):
    c = cal.TrackCalibration(**T3)
    p = cal.write_calibration(c, tmp_path / "sub" / "cal.json")
    assert cal.load_calibration(p).calibration == c
    assert not (tmp_path / "sub" / "cal.json.tmp").exists()


def test_swapped_ids_are_expressible(tmp_path):
    st = cal.load_calibration(write(tmp_path, {**T3, "left_id": 41, "right_id": 40}))
    assert (st.left_id, st.right_id) == (41, 40)


# 台架 CLI ---------------------------------------------------------------------


def run_out(capsys, argv):
    rc = main(argv)
    return rc, capsys.readouterr().out


def test_cli_uses_calibration_file(tmp_path, capsys):
    f = write(tmp_path, T3)
    assert main(["setup", "--sim", "--yes", "--calibration", str(f)]) == 0
    rc, out = run_out(capsys, ["run", "--sim", "--calibration", str(f), "--vx", "0.05", "--seconds", "0.5"])
    assert rc == 0
    assert "左 ID 40（正負號 -1）、右 ID 41（+1）；來源：校正檔" in out and "使用者目視" in out
    assert "方向未校正" not in out


def test_cli_without_file_warns_uncalibrated(tmp_path, capsys):
    assert main(["setup", "--sim", "--yes"]) == 0
    rc, out = run_out(capsys, ["run", "--sim", "--vx", "0.05", "--seconds", "0.5"])
    assert rc == 0
    assert "（正負號 +1）、右 ID 41（-1）；來源：預設值（方向未校正）" in out
    assert "⚠ 方向未校正" in out


def test_cli_flags_override_file(tmp_path, capsys):
    f = write(tmp_path, T3)
    main(["setup", "--sim", "--yes", "--calibration", str(f)])
    rc, out = run_out(capsys, ["run", "--sim", "--calibration", str(f), "--left-sign", "1", "--right-sign", "-1",
                               "--vx", "0.05", "--seconds", "0.5"])
    assert rc == 0 and "（正負號 +1）、右 ID 41（-1）；來源：命令列" in out


def test_cli_bad_file_refuses_motion_but_scan_still_works(tmp_path, capsys):
    f = write(tmp_path, {**T3, "left_sign": 3})
    rc, out = run_out(capsys, ["run", "--sim", "--calibration", str(f), "--vx", "0.05"])
    assert rc == 2 and "方向未校正" in out and "left_sign" in out
    assert main(["scan", "--sim", "--calibration", str(f), "--ids", "40,41"]) == 0


def test_cli_calibrate_ignores_signs(tmp_path, capsys):
    f = write(tmp_path, T3)
    main(["setup", "--sim", "--yes", "--calibration", str(f)])
    rc, out = run_out(capsys, ["calibrate", "--sim", "--calibration", str(f), "--steps", "500", "--seconds", "1"])
    assert rc == 0 and "這個指令固定用 +1，不套安裝正負號" in out


def test_cli_calibration_write_and_show(tmp_path, capsys):
    f = tmp_path / "cal.json"
    rc, out = run_out(capsys, ["calibration", "--calibration", str(f)])
    assert rc == 0 and "方向未校正" in out
    rc, out = run_out(capsys, ["calibration", "--calibration", str(f), "--write", "--left-sign", "-1",
                               "--right-sign", "1", "--source", T3["source"], "--yes"])
    assert rc == 0 and "已寫入並讀回" in out
    assert json.loads(f.read_text(encoding="utf-8")) == T3
    # 只改 ID（左右裝反時）：正負號、來源也要重給，避免沿用舊來源
    rc, out = run_out(capsys, ["calibration", "--calibration", str(f), "--write", "--left", "41", "--right", "40",
                               "--yes"])
    assert rc == 2 and "--left-sign" in out


def test_cli_calibration_write_rejects_bad_values(tmp_path, capsys):
    f = tmp_path / "cal.json"
    rc, out = run_out(capsys, ["calibration", "--calibration", str(f), "--write", "--left", "21", "--left-sign", "1",
                               "--right-sign", "1", "--source", "x", "--yes"])
    assert rc == 2 and "10–33" in out and not f.exists()
