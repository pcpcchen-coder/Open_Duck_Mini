#!/usr/bin/env python3
"""「前方有東西就停」的幾何與停車距離推算（ADR-0029；只用標準函式庫）。

**全部是名目規格與估計推算，不是量測。** 鏡頭沒有雙目校正；鏡頭在車上的位置、頭的俯角與正負號
都還沒在實機上量。數字的用途是決定設計方向（頭要低多少、停止區要拉多遠、視差要搜多寬），
實際值以 ADR-0029 §10 的驗證為準。方法與輸出見 `docs/validation/front-stop-geometry-2026-12-20.md`。

輸入（來源）：
- AR0144 名目值：`tools/stereo_geometry.py`（水平視角 65°、基線 52 mm）；鴨子目前的模式是每眼
  640×360、整張視角縮小（`robot/perception/duck_perception/uvc.py` 的 `DEFAULT_MODE`、
  `MEASURED_FIT="squash"`，2026-11-29 實機量），所以 fx = fy ≈ 502 px、垂直半視角 ≈ 19.7°。
- 拆腿履帶版外形：`robot/navigation/duck_nav/data/chassis/tracks_legless.json`（由 CAD 產生）
  的車頭 x = 0.1041 m、半寬 0.1347 m；導航停止區 `stop_zone_x` (0.05, 0.30)（`duck_nav/types.py`）、
  `stop_zone_half_w` 0.16（tracks_legless 設定檔）。
- 鏡頭位置：ADR-0026「鏡頭高度和雙足一樣，約 360 mm」；`hardware/tracks/stl/parts.json` 拆腿版
  頭部質心在 x ≈ 15 mm、z ≈ 368 mm，鏡頭在頭殼前面板（頭殼深約 194 mm），所以 x 先估 0.11 m。
  **兩個都是估計，待實機量**，表裡同時列範圍。
- 減速：`robot/tracks/README.md` 減速斜坡 1.0 m/s²、控制週期 20 Hz；導航每 0.05 s 送一次（ADR-0028 §2.1）。
- 速度：導航 0.06（首跑慢速）與 0.11 m/s（`nav_v_cap`）。

用法：

    python3 -I nous_duck/tools/front_stop_geometry.py            # 輸出 Markdown 表格
    python3 -I nous_duck/tools/front_stop_geometry.py --check    # 只跑內建檢查
"""

from __future__ import annotations

import argparse
import math
from dataclasses import dataclass

# ---- 鏡頭（每眼 640×360，整張視角縮小） ----
EYE_W, EYE_H = 640, 360
HFOV_DEG = 65.0
BASELINE_M = 0.052

# ---- 鏡頭在車上（估計，待實機量） ----
CAM_H_M = 0.36
CAM_H_RANGE_M = (0.34, 0.40)
CAM_X_M = 0.11
CAM_X_RANGE_M = (0.08, 0.13)

# ---- 車與導航（tracks_legless.json、duck_nav/types.py） ----
FRONT_X_M = 0.1041
BODY_HALF_W_M = 0.1347
STOP_ZONE_X_M = (0.05, 0.30)
STOP_ZONE_HALF_W_M = 0.16

# ---- 停車 ----
DECEL_M_S2 = 1.0
SPEEDS_M_S = (0.06, 0.11)
STOP_MARGIN_M = 0.05  # 停下時離東西還要留的距離（草案）

PITCHES_DEG = (0, 20, 30, 35, 40, 45)
HEIGHTS_M = (0.02, 0.05, 0.10, 0.20)


def focal_px(width: int = EYE_W) -> float:
    return (width / 2) / math.tan(math.radians(HFOV_DEG / 2))


def half_vfov_deg(width: int = EYE_W, height: int = EYE_H) -> float:
    """fx = fy 時的垂直半視角。"""
    return math.degrees(math.atan((height / 2) / focal_px(width)))


def lowest_ray_deg(pitch_deg: float) -> float:
    """畫面下緣那條光線往下的角度（相對水平）。pitch_deg 是鏡頭往下的俯角。"""
    return pitch_deg + half_vfov_deg()


def visible_from_cam_m(target_h_m: float, pitch_deg: float, cam_h_m: float = CAM_H_M) -> float:
    """高 target_h_m 的東西，頂端要離鏡頭（水平）多遠才在畫面裡；0 表示貼著鏡頭也看得到。"""
    drop = cam_h_m - target_h_m
    if drop <= 0:
        return 0.0
    return drop / math.tan(math.radians(lowest_ray_deg(pitch_deg)))


def visible_from_front_m(target_h_m: float, pitch_deg: float, cam_h_m: float = CAM_H_M, cam_x_m: float = CAM_X_M) -> float:
    """同上，但從車頭量（負值＝車頭前就看得到）。"""
    return visible_from_cam_m(target_h_m, pitch_deg, cam_h_m) + cam_x_m - FRONT_X_M


def far_ground_from_cam_m(pitch_deg: float, cam_h_m: float = CAM_H_M) -> float | None:
    """畫面上緣碰到地面的距離；上緣在水平以上就是 None（看得到遠處）。"""
    top = pitch_deg - half_vfov_deg()
    if top <= 0:
        return None
    return cam_h_m / math.tan(math.radians(top))


def optical_z_m(dist_m: float, point_h_m: float, pitch_deg: float, cam_h_m: float = CAM_H_M) -> float:
    """點（離鏡頭水平 dist_m、離地 point_h_m）沿光軸的深度。"""
    p = math.radians(pitch_deg)
    return dist_m * math.cos(p) + (cam_h_m - point_h_m) * math.sin(p)


def disparity_px(z_m: float, width: int = EYE_W) -> float:
    return focal_px(width) * BASELINE_M / z_m


def num_disparities_needed(z_m: float, width: int = EYE_W) -> int:
    """OpenCV StereoBM／SGBM 的 numDisparities 要是 16 的倍數，取能涵蓋 z_m 的最小值。"""
    return int(math.ceil(disparity_px(z_m, width) / 16.0) * 16)


def height_error_m(dist_m: float, pitch_deg: float, width: int = EYE_W, d_err_px: float = 1.0, cam_h_m: float = CAM_H_M) -> float:
    """地面點的高度誤差：視差誤差 d_err_px → 深度誤差 → 沿光線換成高度。"""
    z = optical_z_m(dist_m, 0.0, pitch_deg, cam_h_m)
    dz = z * z * d_err_px / (focal_px(width) * BASELINE_M)
    alpha = math.atan2(cam_h_m, dist_m)  # 光線往下的角度
    off = alpha - math.radians(pitch_deg)  # 光線離光軸的角度
    dr = dz / math.cos(off)
    return dr * math.sin(alpha)


def ground_half_width_m(dist_m: float, pitch_deg: float, cam_h_m: float = CAM_H_M) -> float:
    """離鏡頭 dist_m 的地面，兩眼都看得到的半寬（扣掉半個基線）。"""
    z = optical_z_m(dist_m, 0.0, pitch_deg, cam_h_m)
    return z * math.tan(math.radians(HFOV_DEG / 2)) - BASELINE_M / 2


@dataclass(frozen=True)
class Latency:
    """從東西出現在視野到 duckd 開始減速的延遲（s）。"""

    name: str
    fps: float = 20.0  # 鏡頭幀率（實機 19.9）
    sensor_s: float = 0.05  # 曝光、讀出、USB；估一幀（未量）
    buffer_s: float = 0.05  # BUFFERSIZE 2：拿到的可能是舊一幀（uvc.py）
    depth_hz: float = 10.0  # 深度多久算一次
    process_s: float = 0.08  # 校正＋視差＋取點（未量）
    confirm_frames: int = 2  # 連續幾個深度結果都看到才算（防誤停）
    udp_s: float = 0.001
    nav_period_s: float = 0.05
    duckd_period_s: float = 0.05

    def total_s(self) -> float:
        return (
            1.0 / self.fps  # 東西剛好在曝光之後出現，等下一幀
            + self.sensor_s
            + self.buffer_s
            + 1.0 / self.depth_hz  # 這一幀不一定輪到算深度
            + self.process_s
            + (self.confirm_frames - 1) / self.depth_hz
            + self.udp_s
            + self.nav_period_s
            + self.duckd_period_s
        )


LATENCIES = (
    Latency("目標（10 Hz、80 ms、連 2 次）"),
    Latency("偏慢（5 Hz、150 ms、連 2 次）", depth_hz=5.0, process_s=0.15),
    Latency("不確認（10 Hz、80 ms、1 次）", confirm_frames=1),
)


def brake_m(v: float, decel: float = DECEL_M_S2) -> float:
    return v * v / (2 * decel)


def stop_distance_m(v: float, lat: Latency) -> float:
    """看到之後還會往前走的距離：延遲 × 速度 ＋ 減速斜坡。"""
    return v * lat.total_s() + brake_m(v)


def min_detect_m(v: float, lat: Latency, margin: float = STOP_MARGIN_M) -> float:
    """最少要在車頭前多遠看到，停下時才離東西還有 margin。"""
    return stop_distance_m(v, lat) + margin


def sad_ops(width: int, rows: int, ndisp: int, per: float = 4.0) -> float:
    """區塊比對（盒狀濾波累加）的大約運算量：每個像素、每個視差約 per 次加減。"""
    return width * rows * ndisp * per


def far_from_front_m(pitch_deg: float, cam_h_m: float = CAM_H_M, cam_x_m: float = CAM_X_M) -> float | None:
    """畫面上緣碰地的地方，從車頭量。上緣以外（更遠）什麼都看不到，不管東西多高。"""
    far = far_ground_from_cam_m(pitch_deg, cam_h_m)
    return None if far is None else far + cam_x_m - FRONT_X_M


def stop_zone_front_m() -> float:
    """導航停止區的前緣（機身 x 0.30）換成車頭前的距離。"""
    return STOP_ZONE_X_M[1] - FRONT_X_M


def lead_time_s(pitch_deg: float, v: float) -> float | None:
    """靜止的東西從畫面上緣出現，到進入導航停止區前緣，車子要走多久。平視（看得到遠處）回傳 None。"""
    far = far_from_front_m(pitch_deg)
    if far is None:
        return None
    return (far - stop_zone_front_m()) / v


def side_entry_lead_s(pitch_deg: float, front_dist_m: float, speed_m_s: float = 1.0) -> float:
    """在車頭前 front_dist_m 的地方，東西從側面以 speed_m_s 橫著進來：從畫面邊緣到走廊邊（半寬 0.16）要多久。"""
    d_cam = front_dist_m + FRONT_X_M - CAM_X_M
    return max(0.0, (ground_half_width_m(d_cam, pitch_deg) - STOP_ZONE_HALF_W_M) / speed_m_s)


def _f(x: float | None, nd: int = 2) -> str:
    return "—" if x is None else f"{x:.{nd}f}"


def tables() -> str:
    out: list[str] = []
    hv = half_vfov_deg()
    out.append(f"每眼 {EYE_W}×{EYE_H}：fx ≈ {focal_px():.0f} px、垂直半視角 {hv:.1f}°、f·B = {focal_px() * BASELINE_M:.1f} px·m")
    out.append(f"鏡頭（估計）：離地 {CAM_H_M} m、機身 x {CAM_X_M} m；車頭 x {FRONT_X_M} m；停止區 x {STOP_ZONE_X_M}、半寬 {STOP_ZONE_HALF_W_M}")
    out.append("")
    out.append("## 1. 低頭多少、從車頭量多遠開始看得到（m）")
    out.append("")
    out.append("| 俯角 | " + " | ".join(f"高 {h:.2f}" for h in (0.0,) + HEIGHTS_M) + " | 畫面上緣碰地（離鏡頭） |")
    out.append("|---:|" + "---:|" * (len(HEIGHTS_M) + 2))
    for p in PITCHES_DEG:
        cells = [_f(max(visible_from_front_m(h, p), 0.0)) for h in (0.0,) + HEIGHTS_M]
        out.append(f"| {p}° | " + " | ".join(cells) + f" | {_f(far_ground_from_cam_m(p))} |")
    out.append("")
    out.append("鏡頭高度與前後位置的範圍（地面，俯角 40°）：")
    for ch in CAM_H_RANGE_M:
        for cx in CAM_X_RANGE_M:
            out.append(f"- 離地 {ch} m、x {cx} m：車頭前 {_f(visible_from_front_m(0.0, 40, ch, cx))} m")
    out.append("")
    out.append("## 2. 停車距離")
    out.append("")
    out.append("| 延遲情境 | 總延遲 s | " + " | ".join(f"{v} m/s 再走 m" for v in SPEEDS_M_S) + " | " + " | ".join(f"{v} m/s 最少要在車頭前 m" for v in SPEEDS_M_S) + " |")
    out.append("|---|---:|" + "---:|" * (2 * len(SPEEDS_M_S)))
    for lat in LATENCIES:
        out.append(
            f"| {lat.name} | {lat.total_s():.3f} | "
            + " | ".join(_f(stop_distance_m(v, lat), 3) for v in SPEEDS_M_S)
            + " | "
            + " | ".join(_f(min_detect_m(v, lat), 3) for v in SPEEDS_M_S)
            + " |"
        )
    out.append("")
    out.append(f"減速斜坡本身：" + "、".join(f"{v} m/s {brake_m(v) * 1000:.1f} mm" for v in SPEEDS_M_S) + f"（停下前留 {STOP_MARGIN_M} m）")
    out.append("")
    out.append("## 3. 視差搜尋範圍與精度（俯角 40°）")
    out.append("")
    out.append("| 每眼寬 | 地面看得到的最近點 Z（光軸） | 需要的 numDisparities | 0.35 m 處 1 px 高度誤差 | 0.25 px | 0.35 m 處可用半寬 |")
    out.append("|---:|---:|---:|---:|---:|---:|")
    d_near = visible_from_cam_m(0.0, 40)
    z_near = optical_z_m(d_near, 0.0, 40)
    for w in (640, 320):
        out.append(
            f"| {w} | {z_near:.3f} | {num_disparities_needed(z_near, w)} | {height_error_m(0.35, 40, w, 1.0) * 1000:.0f} mm"
            f" | {height_error_m(0.35, 40, w, 0.25) * 1000:.0f} mm | {ground_half_width_m(0.35, 40):.2f} |"
        )
    out.append("")
    out.append("## 4. 遠端：從畫面上緣看到到進入停止區前緣（車頭前 %.3f m）" % stop_zone_front_m())
    out.append("")
    out.append("| 俯角 | 上緣碰地（從車頭） | " + " | ".join(f"{v} m/s 時間 s" for v in SPEEDS_M_S) + " | 0.11 m/s 時比「偏慢」延遲多幾倍 |")
    out.append("|---:|---:|" + "---:|" * (len(SPEEDS_M_S) + 1))
    for p in (30, 35, 40, 45):
        lt = [lead_time_s(p, v) for v in SPEEDS_M_S]
        out.append(f"| {p}° | {_f(far_from_front_m(p))} | " + " | ".join(_f(x, 1) for x in lt) + f" | {lt[-1] / LATENCIES[1].total_s():.0f} |")
    out.append("")
    out.append("## 5. 從側面進來（人走過、門打開，橫向 1 m/s）：從畫面邊緣到走廊邊要多久（s）")
    out.append("")
    out.append("| 俯角 | " + " | ".join(f"車頭前 {d} m" for d in (0.3, 0.5, 0.8)) + " |")
    out.append("|---:|---:|---:|---:|")
    for p in (35, 40, 45):
        cells = []
        for d in (0.3, 0.5, 0.8):
            far = far_from_front_m(p)
            vis = visible_from_front_m(0.0, p)
            cells.append(_f(side_entry_lead_s(p, d)) if far is not None and vis <= d <= far else "看不到")
        out.append(f"| {p}° | " + " | ".join(cells) + " |")
    out.append("")
    out.append("## 6. 運算量（只算區塊比對；實際 CPU 要在 Pi 上量）")
    out.append("")
    for w, rows, nd in ((640, 360, 80), (640, 180, 80), (320, 90, 48)):
        out.append(f"- {w}×{rows}、numDisparities {nd}：約 {sad_ops(w, rows, nd) / 1e6:.0f} M 次加減／幀")
    out.append("")
    return "\n".join(out)


def check() -> None:
    hv = half_vfov_deg()
    assert 19.5 < hv < 20.0, hv
    assert abs(focal_px() - 502.3) < 0.5
    # 平視時地面要到鏡頭前約 1 m 才看得到（和 stereo_geometry.py 的 0.37 m、1.03 m 同一個算法）
    assert 0.95 < visible_from_cam_m(0.0, 0) < 1.05
    # 停止區（車頭前到 x 0.30）在平視與低頭 35° 時，地面都看不到
    for p in (0, 20, 30, 35):
        assert visible_from_cam_m(0.0, p) + CAM_X_M > STOP_ZONE_X_M[1], p
    # 低頭 45° 時地面從 x 0.30 以內開始看得到
    assert visible_from_cam_m(0.0, 45) + CAM_X_M < STOP_ZONE_X_M[1]
    # 越低頭看得越近、越高的東西越早看得到
    assert visible_from_cam_m(0.0, 40) < visible_from_cam_m(0.0, 30)
    assert visible_from_cam_m(0.2, 40) < visible_from_cam_m(0.0, 40)
    # 停車距離：0.11 m/s 目標情境約 6.5 cm、0.06 m/s 約 3 cm；斜坡只佔幾公釐
    tgt = LATENCIES[0]
    assert abs(tgt.total_s() - 0.531) < 1e-3, tgt.total_s()
    assert 0.060 < stop_distance_m(0.11, tgt) < 0.070
    assert 0.025 < stop_distance_m(0.06, tgt) < 0.035
    assert abs(brake_m(0.11) - 0.00605) < 1e-9
    # 最慢情境也在 0.15 m 以內：低頭 40° 時，地面看得到的地方（車頭前約 0.22 m）以外決定停車就來得及
    slow = LATENCIES[1]
    assert min_detect_m(0.11, slow) < 0.15
    assert min_detect_m(0.11, slow) < visible_from_front_m(0.0, 40) + 0.10
    # 視差：640 寬、俯角 40°，最近地面要 80 個視差；320 寬要 48
    z = optical_z_m(visible_from_cam_m(0.0, 40), 0.0, 40)
    assert num_disparities_needed(z, 640) == 80
    assert num_disparities_needed(z, 320) == 48
    # 可用寬度蓋過停止區半寬
    assert ground_half_width_m(visible_from_cam_m(0.0, 40), 40) > STOP_ZONE_HALF_W_M
    # 遠端：0.11 m/s、低頭 45° 時，靜止的東西從看到到進停止區也有 5 s 以上，是偏慢延遲的 6 倍以上
    assert lead_time_s(45, 0.11) > 5.0
    assert lead_time_s(45, 0.11) > 6 * LATENCIES[1].total_s()
    assert lead_time_s(0, 0.11) is None
    # 側面：低頭 40° 時車頭前 0.5 m 的畫面邊緣在走廊外，以 1 m/s 橫著進來，進走廊前只有約 0.1 s，比延遲短
    assert 0.05 < side_entry_lead_s(40, 0.5) < LATENCIES[0].total_s()
    # 高度誤差：640 寬、1 px 在公分級，0.25 px 在 1 cm 以下
    assert height_error_m(0.35, 40, 640, 1.0) < 0.03
    assert height_error_m(0.35, 40, 640, 0.25) < 0.01


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true", help="只跑內建檢查")
    args = parser.parse_args()
    check()
    if args.check:
        print("front_stop_geometry: checks passed")
        return
    print(tables())


if __name__ == "__main__":
    main()
