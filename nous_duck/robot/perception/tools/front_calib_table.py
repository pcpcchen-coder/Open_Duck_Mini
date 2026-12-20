"""合成棋盤格（**mock**）上的雙目校正數字表：基線、焦距、重投影、地面姿勢的誤差。

    .venv/bin/python tools/front_calib_table.py

合成畫面沒有畸變、雜訊很小、對焦完美，數字**不代表真的鏡頭**。真的校正要使用者拿棋盤格做（ADR-0029 §7.1）。
"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from duck_perception.front_calibrate import CalibSession  # noqa: E402
from duck_perception.synthetic_board import TrueStereo, calibration_poses, ground_board_pose, render_board, render_stereo_board  # noqa: E402

GROUND = [(0.55, 0.15), (0.70, 0.05), (0.60, 0.25)]


def run(truth: TrueStereo, n: int, seed: int) -> tuple[CalibSession, object]:
    s = CalibSession(truth.eye_size)
    for i, (Rb, tb) in enumerate(calibration_poses(truth, n, seed=seed)):
        s.add_stereo_view(*render_stereo_board(truth, Rb, tb, seed=i))
    return s, s.calibrate_stereo()


def main() -> None:
    print("## 雙目（真值：兩眼內收 0.5°、右眼 cy 差 2 px、焦距差 0.4%、基線 52.0 mm）")
    print("| 姿勢數 | 種子 | 用到 | 剔除 | 重投影 RMS（px） | 基線誤差（mm） | 左眼 fx 誤差（%） |")
    print("|---|---|---|---|---|---|---|")
    truth = TrueStereo.nominal()
    B = float(np.linalg.norm(truth.T))
    for n in (12, 24):
        for seed in (0, 1, 2):
            s, r = run(truth, n, seed)
            print(
                f"| {n} | {seed} | {r.used} | {len(r.rejected)} | {r.rms_px:.3f} | {(np.linalg.norm(r.raw.T) - B) * 1000:+.3f} | "
                f"{(r.raw.K1[0] / truth.K1[0, 0] - 1) * 100:+.3f} |"
            )

    print("\n## 地面（真值：離地 0.360 m、往下 35.0°、側傾 0、鏡頭 x 0.110 m；兩眼平行的真值）")
    par = TrueStereo(truth.K1, truth.K1.copy(), np.eye(3), np.array([-0.052, 0.0, 0.0]))
    s, r = run(par, 24, 5)
    for k, (fx, fy) in enumerate(GROUND):
        Rb, tb = ground_board_pose(35.0, 0.36, 0.11, fx, fy)
        s.add_ground_view(render_board(par.K1, Rb, tb, par.eye_size, seed=50 + k))
    pose, rep = s.ground_pose(r.raw, -38.0, 0.11, 0.026, known_first_corner_x_m=[g[0] for g in GROUND])
    print(f"離地 {pose.z_m:.4f} m、往下 {pose.pitch_down_deg:.3f}°、側傾 {pose.roll_deg:+.3f}°、x {pose.x_m:.4f} m；{rep}")


if __name__ == "__main__":
    main()
