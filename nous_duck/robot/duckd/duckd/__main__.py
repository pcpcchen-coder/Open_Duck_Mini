"""啟動 duckd。

在電腦上用模擬身體（不碰硬體），另一個終端機先開假 hub（`python -m duckd.mock_hub`）：
    python -m duckd --body mock --engage --eyes-panel /tmp/duck_eyes.png

在 Pi 上（部署腳本裝成 systemd 服務 duckd；**啟動時不碰硬體**，要 `python -m duckd.ctl engage` 才連匯流排）：
    python -m duckd --body head

接兩片 GC9A01 實體眼睛（Pi 要先開 SPI，duckd-venv 要有 spidev）：
    python -m duckd --body head --eyes-hw --eyes-fps 15 --eyes-panel /run/duckd/eyes.png
"""
from __future__ import annotations

import argparse
import logging
import math
import signal
import sys
import threading
import time
from pathlib import Path

from .arbiter import SafetyArbiter
from .auto_off import add_args as add_auto_off_args, from_args as auto_off_from_args
from .body import EngageError, MockBody
from .core import Duckd
from .gestures import GestureLibrary
from .light import add_args as add_light_args, from_args as light_from_args
from .projector import add_args as add_projector_args, from_args as projector_from_args
from .limits import Limits
from .link import DEFAULT_URL, LinkRunner
from .localctl import LocalControl
from .protocol import Protocol
from .settings_in import SettingsInput


def head_range_from_settings(values_deg: dict[str, float]) -> tuple[dict[str, tuple[float, float]], list[str]]:
    """設定頁的各軸上下限（°）。沒設定就用安全預設（default_head_range）；有設定就用設定值，
    但不能超出機構模型的極限（head_range_max：robot.xml 往內縮 2°）。最低 ≥ 最高的那一軸用安全預設並回報。"""
    from .limits import default_head_range, head_range_max  # noqa: PLC0415

    safe, cap = default_head_range(), head_range_max()
    out, notes = {}, []
    for j, (lo, hi) in safe.items():
        a = values_deg.get(f"head.limit.{j}.min_deg")
        b = values_deg.get(f"head.limit.{j}.max_deg")
        new_lo = max(cap[j][0], math.radians(a)) if a is not None else lo
        new_hi = min(cap[j][1], math.radians(b)) if b is not None else hi
        if new_lo >= new_hi:
            notes.append(f"{j} 最低 {a}° ≥ 最高 {b}°，這一軸用安全預設")
            new_lo, new_hi = lo, hi
        out[j] = (new_lo, new_hi)
    return out, notes

WALK_REASON = "gait host not integrated; feet switches not wired; needs attended bring-up"


def load_profile(args):
    """機體設定：命令列 → 設定檔 → 雙足。拆腿版時 --legs 不生效（腿已拆），回傳 (profile, notes)。
    設定檔壞掉：丟 BodyProfileError，duckd 不啟動（不猜是雙足還是拆腿）。"""
    from servo_console.body_profile import BodyProfile, load_body_profile  # noqa: PLC0415

    override, path = getattr(args, "body_profile", None), getattr(args, "body_profile_file", None)
    profile = load_body_profile(path, override) if (override or path) else BodyProfile()
    notes = {}
    if profile.legless and getattr(args, "legs", False):
        logging.warning("機體設定是拆腿版（%s）：--legs 不生效，duckd 不管腿", profile.source)
        args.legs = False
        notes["legs_flag_ignored"] = True
    return profile, notes


def apply_nav(core, args) -> None:
    """導航的兩個開關各自獨立：`--nav-places`（只列地點 ID）、`--voice-go-to`（用說的出發，會開車）。

    只給地圖不會打開任何一個。少了地圖或 python 由 main() 在啟動時擋下。"""
    places, go_to = getattr(args, "nav_places", False), getattr(args, "voice_go_to", False)
    if not (places or go_to):
        if getattr(args, "nav_map", None):
            logging.warning("給了 --nav-map，但沒有 --nav-places 或 --voice-go-to：地點清單與用說的出發都沒打開")
        return
    from .voice_mission import NavConfig  # noqa: PLC0415

    cfg = NavConfig(python=str(Path(args.nav_python).expanduser()), map_path=args.nav_map.expanduser(),
                    nav_dir=args.nav_dir.expanduser() if args.nav_dir else None,
                    state_dir=args.nav_state_dir.expanduser() if args.nav_state_dir else None,
                    odom_cal=args.nav_odom_cal.expanduser() if args.nav_odom_cal else None,
                    settings_dir=getattr(args, "settings_dir", None), front_camera=args.nav_front_camera,
                    dock_installed=args.dock_installed)
    if places:
        core.places.cfg = cfg
        logging.info("地點清單（只有 ID）：打開")
    if go_to:
        core.missions.cfg = cfg
        logging.warning("用說的出發：打開（%s；只有單元測試驗證過，沒上實機）",
                        "充電座已裝" if args.dock_installed else "沒加 --dock-installed：return_home 一律拒絕（dock_not_installed），車不動")


def launch_config(core, args):
    """委託單的出發流程（預設 None＝沒有）。"""
    if not args.errand_launch:
        return None
    from .errand_launch import LaunchConfig  # noqa: PLC0415

    return LaunchConfig(core.places.cfg, return_home=args.errand_return_home, find_tags=args.errand_find_tags,
                        door_look=args.errand_door_look, dock_align=args.errand_dock_align)


def errand_caller(core, args):
    """叫人的程式（預設 None＝沒有，不出發）。"""
    if not args.errand_call:
        return None
    from .errand_call import LocalCaller  # noqa: PLC0415

    return LocalCaller(core)


def check_errand_args(p, args) -> None:
    if args.errands and not args.nav_places:
        p.error("--errands 要和 --nav-places 一起給（單子只能選地圖上有的地點）")
    if args.errand_launch and not (args.errands and args.nav_front_camera):
        p.error("--errand-launch 要和 --errands、--nav-front-camera 一起給（沒有前方鏡頭不出發）")
    if (args.errand_return_home or args.errand_find_tags or args.errand_door_look) and not args.errand_launch:
        p.error("--errand-return-home、--errand-find-tags、--errand-door-look 要和 --errand-launch 一起給")
    if args.errand_call and not (args.errand_launch and args.voice_port and not args.no_percept):
        p.error("--errand-call 要和 --errand-launch 一起給，而且 --voice-port 不能是 0、不能有 --no-percept（要和 duck-voice 講話）")
    if args.errand_dock_align and not args.errand_return_home:
        p.error("--errand-dock-align 要和 --errand-return-home 一起給（只有回程才對位）")
    if args.errand_return_home and not args.dock_installed:
        p.error("--errand-return-home 要和 --dock-installed 一起給")


def build(args) -> tuple[Duckd, LinkRunner]:
    profile, profile_notes = load_profile(args)
    # 頭部限制：命令列有給就用命令列；否則用鴨子設定（ADR-0019）；都沒有就是 30°/s、不設視窗（原本的預設）
    settings = SettingsInput(args.settings_dir, photo_arg=getattr(args, "photo", False),
                             drive_stop_arg=getattr(args, "drive_low_voltage_stop_v", None)) if getattr(args, "settings_dir", None) else None
    if settings is not None:
        if args.head_speed_deg is None:
            args.head_speed_deg = settings.startup["head.speed_deg_s"]
        if args.head_window_deg is None:
            args.head_window_deg = settings.startup["head.window_deg"]
        settings.startup = {"head.speed_deg_s": float(args.head_speed_deg), "head.window_deg": float(args.head_window_deg)}
    if args.head_speed_deg is None:
        args.head_speed_deg = 30.0
    head_range, limit_notes = head_range_from_settings(settings.limits_deg if settings is not None else {})
    for note in limit_notes:
        logging.warning("頭部各軸上下限：%s", note)
    limits = Limits(
        head_max_speed=math.radians(args.head_speed_deg),
        head_window=None if args.head_window_deg is None else math.radians(args.head_window_deg),
        head_range=head_range,
    )
    if settings is not None:  # 回報實際在用的上下限（設定頁顯示「已生效」）
        settings.limit_report = ({f"head.limit.{j}.{e}_deg": round(math.degrees(v), 1)
                                 for j, (lo, hi) in head_range.items() for e, v in (("min", lo), ("max", hi))})
    arbiter = SafetyArbiter(limits, walk_supported=False, walk_unsupported_reason=WALK_REASON)
    if args.body == "mock":
        if getattr(args, "legs", False):
            from .posture import load_postures

            body = MockBody(legs=True, legs_start=load_postures()["stand"])
        else:
            body = MockBody()
    else:
        from .head_real import HeadBody

        leg_values = dict(settings.watcher.view.values) if settings is not None and settings.watcher is not None else None
        want_tracks = bool(getattr(args, "tracks", False))
        if want_tracks and not profile.legless:
            raise SystemExit("--tracks 只能在拆腿版（--body-profile legless 或設定檔）用：雙足時 ID 40、41 不該在匯流排上")
        tracks_cal = None
        if want_tracks:
            from .tracks import drive_ids, load_tracks_calibration  # noqa: PLC0415

            tracks_cal = load_tracks_calibration(getattr(args, "tracks_calibration", None))
            args.tracks_cal = tracks_cal

        body = HeadBody.real(limits, args.serial, args.duck_config, legs=getattr(args, "legs", False),
                             restore_torque=args.release_torque == "restore", leg_settings=leg_values,
                             torque_locked_ids=profile.torque_locked_ids,
                             drive_ids=drive_ids(tracks_cal) if tracks_cal else frozenset(),
                             absent_ids=profile.absent_ids)
    eyes = None
    if not args.no_eyes:
        try:
            from .eyes_out import EyesOutput

            if args.eyes_hw and not args.eyes_in_process:
                # 實體螢幕：渲染與 SPI 在子行程，不和控制迴圈搶 GIL（驗證紀錄 eyes-duckd-2026-11-28 §5）
                from .eyes_proc import EyesProcess

                hw_kwargs = dict(hz=args.eyes_spi_hz, rotation=args.eyes_rotation, swap=args.eyes_swap, band=args.eyes_band)
                eyes = EyesProcess(args.eyes_panel, fps=args.eyes_fps, hw_kwargs=hw_kwargs)
            else:
                hardware, hw_error = None, None
                if args.eyes_hw:
                    try:
                        from duck_eyes.gc9a01 import open_eyes

                        hardware = open_eyes(hz=args.eyes_spi_hz, rotation=args.eyes_rotation, swap=args.eyes_swap, band=args.eyes_band)
                    except Exception as exc:  # noqa: BLE001 沒開 SPI、少套件、腳位被占：退回虛擬面板
                        logging.error("實體眼睛螢幕打不開（%s）；只用虛擬面板", exc)
                        hw_error = f"open failed: {exc}"[:150]
                eyes = EyesOutput(args.eyes_panel, fps=args.eyes_fps, hardware=hardware)
                if args.eyes_hw and hardware is None:
                    eyes.hardware_error = hw_error
            eyes.set_refresh_s(args.eyes_refresh_s)
            eyes.set_hard_refresh_s(args.eyes_hard_refresh_s)
        except ImportError as exc:
            logging.warning("眼睛渲染不能用（%s）；capabilities.eyes 會回報 unsupported", exc)
    percept = None
    if not args.no_percept:
        from .percept import PerceptInput

        percept = PerceptInput(time.monotonic, ("127.0.0.1", args.percept_port))
    voice = None
    if getattr(args, "voice_port", 0):
        from .voice_out import PresenceRelay

        voice = PresenceRelay(("127.0.0.1", args.voice_port))
    head_reason = "direct head control; full range not verified on hardware"
    if args.head_window_deg is not None:
        head_reason = f"direct head control limited to +/-{args.head_window_deg:g} deg, {args.head_speed_deg:g} deg/s"
    core = Duckd(
        Protocol(args.schema),
        body,
        arbiter,
        GestureLibrary(limits),
        eyes=eyes,
        percept=percept,
        voice=voice,
        duck_id=args.duck_id,
        hardware_profile=args.hardware_profile,
        allow_unverified_gestures=args.allow_unverified_gestures,
        head_reason=head_reason,
    )
    if getattr(args, "rest_pose", None):
        vals = [math.radians(float(x)) for x in args.rest_pose.split(",")]
        if len(vals) != 4:
            raise SystemExit("--rest-pose 要給 4 個角度：neck_pitch,head_pitch,head_yaw,head_roll（度）")
        core.rest_pose = dict(zip(("neck_pitch", "head_pitch", "head_yaw", "head_roll"), vals))
    if getattr(args, "park_idle_s", None) is not None:
        core.park_idle_s = max(30.0, float(args.park_idle_s))
    core.body_profile = profile
    if getattr(args, "nav_look_head_pitch_deg", None) is not None:
        core.set_nav_look_head_pitch(args.nav_look_head_pitch_deg)
    if getattr(args, "tracks", False):
        if args.body == "mock":
            raise SystemExit("--tracks 要 --body head（模擬身體沒有履帶）")
        from .tracks import TrackDrive, load_tracks_calibration  # noqa: PLC0415

        cal = getattr(args, "tracks_cal", None) or load_tracks_calibration(getattr(args, "tracks_calibration", None))
        # 移動一律參考 BNO055（ADR-0027 §2.5）：duckd 常駐持有，打不開也照樣 required=True（履帶回 imu_unavailable）
        from .imu import DuckdImu  # noqa: PLC0415

        core.imu = DuckdImu(calibration_path=getattr(args, "imu_calibration", None))
        core.tracks = TrackDrive(body.drive_io, calibration=cal, heading=core.imu.gyro,
                                 imu_calibration=core.imu.calibration, heading_required=True,
                                 scale_source=core.imu.scale_source,
                                 low_voltage_stop_v=args.drive_low_voltage_stop_v,
                                 tilt=core.imu.tilt, tilt_stop_deg=args.tracks_tilt_stop_deg,
                                 removed_ids=profile.absent_ids)
        if cal.reason:
            logging.warning("履帶驅動啟用，但%s：drive-start 會拒絕", cal.reason)
        else:
            logging.warning("履帶驅動啟用（%s；duckd 的履帶驅動只有單元測試＋模擬匯流排驗證過）", cal.describe())
    apply_nav(core, args)
    core.auto_off = auto_off_from_args(args)  # 要在套用設定之前
    core.light = light_from_args(args)
    core.projector = projector_from_args(args, core)  # 要在套用設定之前
    # 有設定來源時由 settings.poll 決定（沒寫才照 --photo）；`duck_settings` 匯入不了就不知道使用者有沒有關掉，當成關
    core.photos.configure(enabled=settings is None and bool(getattr(args, "photo", False)))
    core.body_profile_notes = profile_notes
    if profile.legless:
        logging.warning("機體設定：拆腿版（%s）。不碰 ID 12～14、22～24；%s；雙足步態停用",
                        profile.source, profile.hips_zh)
    core.settings_input = settings
    core.settings_status = settings.status() if settings is not None else None
    if settings is not None:
        settings.poll(core, force=True)
    if core.photos.enabled:
        logging.warning("對話裡拍照：打開（照片會交給 Nous）")
    if getattr(args, "settings_dir", None):
        from .moves import MovesSource  # noqa: PLC0415

        core.moves = MovesSource(args.settings_dir, limits.head_range, core.library.gestures)
        logging.info("語音動作對應表：第 %s 版，啟用 %d 筆", core.moves.revision, len(core.moves.enabled()))
        from .voice_in import VoicePhrases  # noqa: PLC0415

        core.voice_phrases = VoicePhrases(args.settings_dir)
        logging.info("語音辨識詞（用說的改設定）：第 %s 版，%d 項", core.voice_phrases.revision, len(core.voice_phrases.public_settings()))
    return core, LinkRunner(core, args.url)


def main() -> int:
    p = argparse.ArgumentParser(description="duckd：鴨子端常駐程式（duck-link v0）")
    p.add_argument("--url", default=DEFAULT_URL, help="Nous 端 hub（經 SSH 通道的本機 loopback）")
    p.add_argument("--body", choices=["mock", "head"], default="mock", help="mock＝模擬身體；head＝實機頭頸 4 顆（ID 30–33）")
    p.add_argument(
        "--legs",
        action="store_true",
        help="開發用（ADR-0020 草案，沒有實機驗證）：也管腿部 10 顆，可以用 duckd-ctl engage-legs／posture 蹲低與起立。"
        "接手頭部時不碰腿；緊急停止會讓 14 顆都放鬆",
    )
    p.add_argument("--body-profile", choices=["biped", "legless"], default=None,
                   help="機體設定：biped＝雙足、legless＝拆腿版（履帶；不碰 ID 12～14、22～24，ID 10、11、20、21 鎖定關扭力，"
                   "雙足步態與接手腿都拒絕）。髖沒接線或拆掉時不要用這個參數，改在設定檔寫 hips。沒給就讀 --body-profile-file；檔案也沒有就是雙足")
    p.add_argument("--body-profile-file", type=Path, default=Path.home() / "duck" / "body_profile.json",
                   help="機體設定檔（duckd、舵機控制台、步態 host 共用），內容 {\"body\": \"legless\"}；"
                   "髖舵機沒接線時加 \"hips\": \"unwired\"，拆掉時是 \"removed\"")
    p.add_argument("--tracks", action="store_true",
                   help="拆腿版的履帶驅動（輪模式；duckd-ctl drive-*）。只有拆腿版、--body head 才能用；"
                   "沒有實機驗證，人要在旁邊、手邊能切舵機電源")
    p.add_argument("--nav-look-head-pitch-deg", type=float, default=None,
                   help="看路姿勢的低頭角度（度，預設 -38，夾在 -45～0；ADR-0029 §2.1）。脖子、左右、側傾固定 0")
    p.add_argument("--drive-low-voltage-stop-v", type=float, default=7.3,
                   help="履帶行駛中低電壓停車門檻（V，預設 7.3，夾在 6.8～7.8）：扭力開著時兩顆驅動舵機電壓"
                   "連續兩筆有任一顆低於它就照斜坡停車，10 s 內不能再出發（使用者 2026-12-20 同意）")
    p.add_argument("--tracks-tilt-stop-deg", type=float, default=15.0,
                   help="履帶傾角停車門檻（度，預設 15，夾在 8～20，沒有在實機校準）：扭力開著時車身傾斜持續 0.2 s "
                   "超過它，任何來源都照斜坡停車、關履帶扭力；扶正放平後自動解除")
    p.add_argument("--imu-calibration", default=None,
                   help="IMU 校正檔（陀螺儀 z 軸比例係數，ADR-0027）。預設 ~/duck/imu_calibration.json；"
                   "沒有＝未校正（1.0）、壞掉＝履帶拒絕開車")
    p.add_argument("--tracks-calibration", default=None,
                   help="履帶校正檔（左右 ID、安裝正負號；台架 CLI、控制台共用）。預設 ~/duck/tracks_calibration.json；"
                   "沒有就是方向未校正，drive-start 拒絕")
    p.add_argument("--nav-places", action="store_true",
                   help="讓 duck-link places 回報地圖上的地點 ID（只有 ID）。不會打開用說的出發。要 --nav-map、--nav-python")
    p.add_argument("--voice-go-to", action="store_true",
                   help="打開用說的出發（go_to、return_home，ADR-0032）：**鴨子會自己開車**。要 --nav-map、--nav-python；"
                        "沒加時兩個指令回 unsupported")
    p.add_argument("--errands", action="store_true",
                   help="打開委託單（「去叫人起床」的預約，ADR-0035）：存單子、看時間、總開關。**沒加 --errand-launch 不會出發**。要 --nav-places")
    p.add_argument("--errand-launch", action="store_true",
                   help="委託單可以出發：**鴨子會自己開車**（ADR-0035，預設關；沒有 --errand-call 不會出發）。要 --errands、--nav-front-camera")
    p.add_argument("--errand-call", action="store_true",
                   help="委託單：接上叫人的程式（duck-voice 也要加 --call-out；預設關。正式音檔還沒有，現在加了也不會出發）。要 --errand-launch")
    p.add_argument("--errand-return-home", action="store_true",
                   help="委託單：叫完試著自己回充電座（預設關＝留在原地）。要 --errand-launch、--dock-installed")
    p.add_argument("--errand-find-tags", action="store_true", help="委託單：tapgo check、run 加 --find-tags（預設關）。開了以後，只算里程會太遠的回座，路上有標籤就會放行；實機驗證前不要開")
    p.add_argument("--errand-door-look", action="store_true", help="委託單：去程的 tapgo run 加 --door-look（預設關）")
    p.add_argument("--errand-dock-align", action="store_true",
                   help="委託單：回程的 tapgo 加 --dock-align，座前看標籤對準（預設關；旋轉中心還沒量，先不要在實機打開）。要 --errand-return-home")
    p.add_argument("--errands-dir", type=Path, default=Path.home() / "duck" / "errands", help="委託單與實機驗證紀錄的資料夾")
    p.add_argument("--nav-map", type=Path, default=None,
                   help="導航地圖檔（例如 ~/duck/nav/maps/home.duckmap.json）。只給這個不會打開任何功能，"
                        "要另外加 --nav-places 或 --voice-go-to")
    p.add_argument("--nav-python", default=None, help="導航：nav-venv 的 python（例如 ~/duck/nav-venv/bin/python）")
    p.add_argument("--nav-dir", type=Path, default=None, help="導航：duck_nav 所在的資料夾（子行程的 PYTHONPATH）")
    p.add_argument("--nav-state-dir", type=Path, default=None, help="用說的出發：位姿檔與任務鎖的目錄（預設 duck_nav 的 ~/duck/nav/state）")
    p.add_argument("--nav-odom-cal", type=Path, default=None, help="用說的出發：鏈輪里程比例的校正檔（同控制台）")
    p.add_argument("--nav-front-camera", action="store_true", help="用說的出發：tapgo run 加 --front-camera")
    add_auto_off_args(p)
    add_light_args(p)
    add_projector_args(p)
    p.add_argument("--photo", action="store_true",
                   help="對話裡叫鴨子看東西時拍一張，**照片會交給 Nous**（ADR-0039，預設關）。設定頁有寫 camera.photo 時以設定為準。duckd 不開鏡頭，還要有加了 --photo 的鏡頭服務；使用者同意之前不要開")
    p.add_argument("--dock-installed", action="store_true",
                   help="充電座已裝好、實機回充驗過（ADR-0032 §2.4）。沒加：return_home 一律拒絕（dock_not_installed），車不動")
    p.add_argument("--pi-supply", choices=("unknown", "shared_servo_battery", "separate_unmetered"), default="unknown",
                   help="Pi 的電源從哪來，由人確認後設定，只拿來回報：shared_servo_battery＝和舵機同一顆電池；"
                        "separate_unmetered＝另一顆、沒有量測；預設 unknown")
    p.add_argument("--engage", action="store_true", help="啟動後直接接手硬體（預設不碰硬體，等 `duckd.ctl engage`）")
    p.add_argument("--serial", default="/dev/ttyACM0")
    p.add_argument("--rest-pose", default=None,
                   help="休息姿勢（度）：neck_pitch,head_pitch,head_yaw,head_roll。放鬆前先慢慢放到這裡；沒給就用接手時的位置")
    p.add_argument("--park-idle-s", type=float, default=None, help="放開後保持扭力（停放）最多多久沒對話就放到休息姿勢、關扭力（預設 600；設定頁的 head.rest_after_min 套用時會蓋過）")
    p.add_argument(
        "--release-torque", choices=["hold", "restore"], default="hold",
        help="放開頭部時的扭力：hold（預設）＝保持出力停在接手位置，頭不會垂下；restore＝恢復接手前的狀態（接手前沒出力就會垂下）。"
        "緊急停止一律立刻放鬆",
    )
    p.add_argument("--duck-config", type=Path, default=Path.home() / "duck_config.json", help="上游 duck_config.json（只讀偏移）")
    p.add_argument("--head-speed-deg", type=float, default=None, help="頭部角速度上限（°/s，最高 90）。沒給：有 --settings-dir 用設定值，否則 30")
    p.add_argument("--head-window-deg", type=float, default=None, help="每軸只能在接手位置 ± 這個角度內。沒給：有 --settings-dir 用設定值，否則不限制")
    p.add_argument("--settings-dir", type=Path, default=None, help="鴨子設定的資料夾（ADR-0019）。沒給就不讀設定，全部用命令列與內建預設")
    p.add_argument("--eyes-panel", type=Path, default=None, help="虛擬面板：把兩眼畫面寫成這個 PNG")
    p.add_argument("--eyes-fps", type=float, default=5.0)
    p.add_argument("--eyes-hw", action="store_true", help="送到兩片 GC9A01 實體螢幕（SPI0：CE0＝面對鴨子的左眼、CE1＝右眼）")
    p.add_argument("--eyes-spi-hz", type=int, default=20_000_000, help="實體螢幕 SPI 時脈（桌上實測 20 MHz 不花屏）")
    p.add_argument("--eyes-rotation", type=int, default=0, choices=[0, 90, 180, 270], help="實機只看過 0")
    p.add_argument("--eyes-swap", action="store_true", help="左右眼對調（CE0 當右眼）")
    p.add_argument("--eyes-in-process", action="store_true", help="實體螢幕也在 duckd 行程裡畫（舊做法，會和控制迴圈搶 GIL）")
    p.add_argument("--eyes-band", type=int, default=16, help="局部更新：每幾列一條、條內只送有變的欄；0＝舊的 24×24 格子")
    p.add_argument("--eyes-refresh-s", type=float, default=30.0, help="實體螢幕每隔幾秒重送初始化並整幀重畫（面板沒有回讀，看不出控制器被重置）；0＝不做")
    p.add_argument("--eyes-hard-refresh-s", type=float, default=60.0, help="每隔幾秒拉一次 RES 重新初始化（兩眼會黑一下約 0.3 秒；11-29 實機只有這個救得回來）；0＝不做")
    p.add_argument("--no-eyes", action="store_true")
    p.add_argument("--percept-port", type=int, default=8793, help="感知輸入的 UDP 埠（只綁 127.0.0.1）")
    p.add_argument("--no-percept", action="store_true")
    p.add_argument("--voice-port", type=int, default=8794, help="把 presence 用 UDP 送到 127.0.0.1 的這個埠（喚醒服務 duck-voice）；0＝不送")
    p.add_argument("--allow-unverified-gestures", action="store_true", help="開發用：把還沒實機驗證的動作也列給 Nous")
    p.add_argument("--hardware-profile", default="stock_head_direct_hold")
    p.add_argument("--duck-id", default="duck1")
    p.add_argument("--schema", type=Path, default=None)
    p.add_argument("--ctl-socket", type=Path, default=None)
    p.add_argument("--log-level", default="INFO")
    args = p.parse_args()
    if (args.nav_places or args.voice_go_to) and not (args.nav_map and args.nav_python):
        p.error("--nav-places、--voice-go-to 要和 --nav-map、--nav-python 一起給")
    check_errand_args(p, args)
    logging.basicConfig(level=args.log_level, format="%(asctime)s %(levelname)s %(name)s %(message)s")

    core, link = build(args)
    if core.library.rejected:
        logging.warning("被拒絕載入的動作：%s", core.library.rejected)
    from .pi_power import PiPowerWatch  # noqa: PLC0415

    core.pi_power = PiPowerWatch()
    core.pi_supply = args.pi_supply
    core.read_throttled = core.pi_power.value
    core.pi_power.start()
    if core.light is not None:
        core.light.open()  # 一開始就是關；打不開只記原因，其他功能照常
    if core.projector is not None:
        core.projector.start()
    ctl = LocalControl(core, link, args.ctl_socket)
    ctl.start()
    if core.posture is not None and not args.body == "mock":
        # 走路時的匯流排交接（ADR-0022）：通道放在本機控制 socket 的同一個資料夾（/run/duckd）
        from .head_real import scan_port_users  # noqa: PLC0415
        from .walk_session import WalkSession  # noqa: PLC0415

        core.walk = WalkSession(core, ctl.path.parent, throttled=core.read_throttled,
                                port_free=lambda: not scan_port_users([args.serial]))
    if core.percept:
        try:
            core.percept.start()
        except OSError as exc:
            logging.warning("感知輸入埠開不了（%s），track 不能用", exc)
            core.percept = None
    if core.eyes:
        core.eyes.start()
    with core.lock:
        core.places.load()  # 先在背景讀好地點清單（沒有導航地圖就不做事）
    if args.errands:
        from .errand_service import build as build_errands  # noqa: PLC0415

        core.errands = build_errands(core, args.errands_dir.expanduser(), args.nav_map.expanduser(), launch_config(core, args),
                                   errand_caller(core, args))
        core.errands.start()
        logging.warning("委託單：打開（%s；只有單元測試驗證過）",
                        ("出發流程和叫人的程式都有接：**鴨子會自己開車**" if args.errand_call else "出發流程有接，但沒加 --errand-call，不會出發")
                        if args.errand_launch else "沒加 --errand-launch：時間到了不會出發")
    link.start_control()
    if args.engage:
        try:
            actual = core.engage(time.monotonic())
            logging.info("已接手：%s", {k: round(math.degrees(v), 2) for k, v in actual.items()})
        except EngageError as exc:
            logging.error("接手失敗，維持不碰硬體：%s", exc)

    def shutdown(*_):
        threading.Thread(target=link.link_stop.set, daemon=True).start()

    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)
    signal.signal(signal.SIGUSR1, lambda *_: threading.Thread(target=core.local_estop, args=("SIGUSR1", time.monotonic()), daemon=True).start())
    logging.info("duckd 啟動（body=%s，hub=%s，本機控制 %s）", args.body, args.url, ctl.path)

    # 連線迴圈在主執行緒跑到收到結束訊號；結束前先把頭送回原位、恢復扭力、放開匯流排
    link_thread = threading.Thread(target=link.run, name="duckd-link", daemon=True)
    link_thread.start()
    settings, next_poll = core.settings_input, 0.0
    while not link.link_stop.wait(0.2):
        if settings is not None and time.monotonic() >= next_poll:  # 每秒看一次設定檔有沒有變
            next_poll = time.monotonic() + 1.0
            if core.moves is not None:
                with core.lock:
                    if core.moves.poll():
                        logging.info("語音動作對應表變了：第 %s 版", core.moves.revision)
            if core.voice_phrases is not None:
                with core.lock:
                    if core.voice_phrases.poll():
                        logging.info("語音辨識詞變了：第 %s 版", core.voice_phrases.revision)
            if settings.poll(core):
                core.settings_status = settings.status()
                logging.info("已套用新的鴨子設定（第 %s 版）", core.settings_status.get("revision"))
    if core.light is not None:
        core.light.close()  # 先關燈：後面放頭最多要十幾秒，中途被強制結束也不會留著亮
    if core.projector is not None:
        core.projector.begin_close()  # 和放頭同時進行，最後再等它
    link_thread.join(timeout=3.0)
    if core.errands is not None:
        core.errands.stop()
    # 控制迴圈還在跑：把釋放做完再停
    # 停止服務（含 Pi 關機）：不能留著扭力沒人看管 → 頭慢慢放到休息姿勢、關扭力（ADR-0014 §G）
    if core.begin_shutdown(time.monotonic()):
        end = time.monotonic() + 12.0
        while getattr(core.body, "engaged", False) and time.monotonic() < end:
            time.sleep(0.05)
        if getattr(core.body, "engaged", False):
            logging.error("放到休息姿勢逾時；直接關頭部扭力、放開匯流排")
            core.halt_tracks("duckd stopping")
            core.body.release(relax=True)
    link.stop()
    if getattr(core.body, "engaged", False):  # 控制迴圈停了之後再看一次：不能留著扭力就結束
        logging.error("控制迴圈停止後身體還在出力；直接關頭部扭力、放開匯流排")
        core.halt_tracks("duckd stopping")
        core.body.release(relax=True)
    if core.imu is not None:
        core.imu.close()
    if core.eyes:
        core.eyes.stop()
    if core.percept:
        core.percept.stop()
    if core.voice:
        core.voice.close()
    if core.projector is not None:
        core.projector.close()
    core.pi_power.stop()
    ctl.stop()
    logging.info("duckd 結束")
    return 0


if __name__ == "__main__":
    sys.exit(main())
