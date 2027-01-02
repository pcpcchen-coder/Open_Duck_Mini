"""啟動舵機控制台。

在 Pi 上（部署腳本會裝成 systemd 服務 duck-console）：
    ~/duck/runtime-venv/bin/python -m servo_console --html duck_console.html --joints console_joints.json

在電腦上用模擬匯流排（不碰硬體）：
    python -m servo_console --mock --html ../../assembly_viewer/dist/duck_console.html \
        --joints ../../assembly_viewer/dist/console_joints.json

拆腿版（機體設定 legless，`~/duck/body_profile.json` 或 `--body-profile legless`）：頁面改用 `--html-legless`
（duck_console_tracks.html，3D 有履帶底盤），預設分頁是「操控」：經 duckd 一起控制履帶、頭頸、表情（`--tracks-via-duckd`，
部署預設）。調校模式只做維修。

在電腦上預覽「操控」頁（**假的 duckd，mock**：沒有鴨子、沒有眼睛、沒有聲音，fake_duckd.py）：
    python -m servo_console --mock --fake-duckd --body-profile legless \
        --html ../../assembly_viewer/dist/duck_console.html \
        --html-legless ../../assembly_viewer/dist/duck_console_tracks.html \
        --joints ../../assembly_viewer/dist/console_joints.json
加 `--fake-duckd-old` 模擬 A2a 之前的 duckd（沒有航向回饋、表情清單、imu-status、頭部狀態），看頁面怎麼說明不能用的原因。
加 `--fake-mission` 讓假 duckd 模擬「導航在開車」（mock，source mission），看「導航任務進行中」橫幅與搶車。
加 `--fake-light` 讓假 duckd 啟用鴨子燈（mock），看「操控」頁的開燈、關燈。
加 `--fake-nav-look` 讓假 duckd 模擬導航程式送看路請求（mock）：導航在開車時頭低下看路，結束後抬回對話姿勢。
"""
from __future__ import annotations

import argparse
import logging
import math
import os
import secrets
import signal
from pathlib import Path

from .body_profile import DEFAULT_PATH as BODY_PROFILE_PATH
from .body_profile import PROFILES, filter_joints, load_body_profile
from .bus import FeetechBus, MockBus
from .controller import Controller, scan_port_users
from .joints import STANCE, load_joints
from .server import ConsoleApp, read_html, serve
from .system import Sensors, SoundPlayer

HOME = Path.home()


def load_token(path: Path) -> str:
    """讀 token；沒有就產生一個（權限 600）。"""
    if path.exists():
        token = path.read_text().strip()
        if len(token) >= 16:
            return token
    path.parent.mkdir(parents=True, exist_ok=True)
    token = secrets.token_urlsafe(18)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(token + "\n")
    return token


def main() -> None:
    p = argparse.ArgumentParser(description="Nous Duck 舵機控制台")
    p.add_argument("--html", type=Path, required=True, help="duck_console.html")
    p.add_argument("--html-legless", type=Path, default=None,
                   help="拆腿版的頁面 duck_console_tracks.html（機體設定是 legless 時用；沒給就用 --html，3D 會照舊畫腿）")
    p.add_argument("--joints", type=Path, required=True, help="console_joints.json")
    p.add_argument("--bind", default="0.0.0.0")
    p.add_argument("--port", type=int, default=8080)
    p.add_argument("--serial", default="/dev/ttyACM0")
    p.add_argument("--config", type=Path, default=HOME / "duck_config.json", help="上游 duck_config.json（讀寫偏移）")
    p.add_argument("--poses", type=Path, default=None,
                   help="自訂姿勢檔（預設 ~/duck/console_poses.json；拆腿版是 ~/duck/console_poses_legless.json，和雙足分開）")
    p.add_argument("--require-token", action="store_true", help="API 要 token（預設不用：區網內任何人都能操作）")
    p.add_argument("--token-file", type=Path, default=HOME / ".config" / "nous-duck" / "console_token")
    p.add_argument("--assets", type=Path, default=HOME / "duck" / "Open_Duck_Mini_Runtime" / "mini_bdx_runtime" / "assets")
    p.add_argument("--mock", action="store_true", help="模擬匯流排與感測器（不碰硬體）")
    p.add_argument("--connect", action="store_true", help="啟動後直接連線（預設不碰硬體，等頁面按「連線」）")
    p.add_argument("--duckd-socket", type=Path, default=None,
                   help="duckd 的本機控制介面（預設 /run/duckd/duckd.sock）：連線前請 duckd 讓出匯流排、釋放後還給它（調校模式）。"
                        "--mock 時沒給就不交接")
    p.add_argument("--no-duckd-handoff", action="store_true",
                   help="duckd 沒在跑時照舊直接連線（只在鴨子本機、確定 duckd 停著時用）。預設：連不上 duckd 就不連線")
    p.add_argument("--redirect-port", type=int, default=None,
                   help="從區網打開 / 時導到這個埠的設定頁（整合後的網址）；本機照舊給頁面（設定頁轉發用）")
    p.add_argument("--settings-dir", type=Path, default=None,
                   help="鴨子設定的資料夾：讀「舵機」區的腿部上下限（只能收緊）、讀寫「移動」區的速度。預設 ~/duck/settings；"
                        "--mock 沒給就用暫存資料夾，不碰真的設定")
    p.add_argument("--body-profile", choices=PROFILES, default=None,
                   help="機體設定：biped＝雙足、legless＝拆腿版（履帶）。沒給就讀 --body-profile-file；檔案也沒有就是雙足")
    p.add_argument("--body-profile-file", type=Path, default=BODY_PROFILE_PATH,
                   help="機體設定檔（duckd、控制台、步態 host 共用），內容 {\"body\": \"legless\"}")
    p.add_argument("--tracks-calibration", type=Path, default=None,
                   help="拆腿版：履帶校正檔（左右 ID、安裝正負號；台架 CLI、duckd 共用）。預設 ~/duck/tracks_calibration.json；"
                        "沒有就是方向未校正，履帶不出力")
    p.add_argument("--tracks-via-duckd", action="store_true",
                   help="拆腿版：「操控」頁經 duckd 一起控制履帶（要有 IMU 航向回饋）、頭頸、表情（duckd 要加 --tracks），"
                        "不借匯流排；同時照常對話。部署預設會加。沒加：沒有「操控」功能，只能在調校模式讀履帶狀態（不開車）")
    p.add_argument("--fake-duckd", action="store_true",
                   help="只配 --mock：在電腦上起一個**假的 duckd**（mock，fake_duckd.py）給「操控」頁預覽；"
                        "自動加 --tracks-via-duckd、機體設定 legless")
    p.add_argument("--fake-duckd-old", action="store_true", help="配 --fake-duckd：假 duckd 只有 A2a 之前的指令")
    p.add_argument("--fake-mission", action="store_true",
                   help="配 --fake-duckd：假 duckd 模擬「導航在開車」（mock，沒有地圖與路徑規劃）：啟動 8 s 後用 source mission "
                        "慢慢繞圈 30 s，結束或被人接手後 20 s 再來一次，給預覽頁看導航任務橫幅與搶車")
    p.add_argument("--fake-nav-look", action="store_true",
                   help="配 --fake-duckd：假 duckd 模擬導航程式送看路請求 head-look（mock）：導航（source mission）在開車時"
                        "頭低下看路，結束後抬回對話姿勢。不加就是導航程式還沒送看路請求時的行為")
    p.add_argument("--fake-light", action="store_true",
                   help="配 --fake-duckd：假 duckd 啟用鴨子燈（mock，沒有燈也沒有 GPIO）；沒加就和現在的鴨子一樣是「還沒啟用」")
    p.add_argument("--nav-map", type=Path, default=None,
                   help="拆腿版「鴨子的家」：地圖檔（例如 ~/duck/nav/maps/home.duckmap.json）。要和 --nav-python 一起給才會開；"
                        "沒給就關閉（頁面寫「沒有設定地圖」，API 不回地圖內容）。--mock 沒給時用 repo 的合成地圖（fixture）暫存複本")
    p.add_argument("--nav-python", default=None,
                   help="拆腿版「鴨子的家」：nav-venv 的 python（例如 ~/duck/nav-venv/bin/python），用來跑 python -m duck_nav.homebase")
    p.add_argument("--nav-state-dir", type=Path, default=None,
                   help="拆腿版「點地圖出發」：位姿檔與任務鎖的目錄（預設 duck_nav 的 ~/duck/nav/state；--mock 時用暫存資料夾）")
    p.add_argument("--nav-dir", type=Path, default=None,
                   help="拆腿版「鴨子的家」：duck_nav 所在的資料夾（子行程的工作目錄與 PYTHONPATH，例如 ~/duck/nav）")
    p.add_argument("--voltage-log-dir", type=Path, default=None,
                   help="電池電壓歷史的資料夾（預設 ~/duck/voltage_history）。--mock 沒給時用暫存資料夾，裡面是**模擬**的歷史")
    p.add_argument("--charge-log-dir", type=Path, default=None,
                   help="充電紀錄的資料夾（預設 ~/duck/charge_history）。--mock 沒給時用暫存資料夾，裡面是**模擬**的紀錄")
    args = p.parse_args()
    fake = None
    if args.fake_duckd or args.fake_duckd_old:
        if not args.mock:
            p.error("--fake-duckd 只能和 --mock 一起用（假的 duckd 不能配真的匯流排）")
        fake = start_fake_duckd(args)

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    profile = load_body_profile(args.body_profile_file, args.body_profile)  # 壞掉就丟例外、不啟動（不猜）
    joints = load_joints(args.joints)
    if args.settings_dir is None:
        args.settings_dir = HOME / "duck" / "settings"
        if args.mock:  # 模擬的控制台也能存移動速度：不能改到真的設定
            import tempfile  # noqa: PLC0415

            args.settings_dir = Path(tempfile.mkdtemp(prefix="duck-settings-mock-"))
            logging.warning("鴨子設定：模擬用的空設定（mock），在 %s", args.settings_dir)
    joints, watcher, legs_used, legs_skipped = apply_duck_settings(joints, args.settings_dir)
    joints = filter_joints(joints, profile)
    if profile.legless:
        logging.warning("機體設定：拆腿版（%s）。不管 ID 12～14、22～24；%s", profile.source, profile.hips_zh)
    if args.poses is None:
        args.poses = HOME / "duck" / ("console_poses_legless.json" if profile.legless else "console_poses.json")
    calibration = None
    if profile.legless:
        from .track_core import load_tracks_calibration  # noqa: PLC0415  雙足不載入 duck_tracks

        if fake is not None and args.tracks_calibration is None:
            calibration = fake.calibration  # mock 的校正（假 duckd 用同一份）
        else:
            calibration = load_tracks_calibration(args.tracks_calibration)
        if calibration.reason:
            logging.warning("履帶：%s（履帶分頁不出力、不開車）", calibration.reason)
        else:
            logging.info("履帶校正：%s", calibration.describe())
    wheel_ids = [calibration.left_id, calibration.right_id] if calibration else []
    if args.mock:
        start = {j.servo_id: math.degrees(STANCE[j.name]) for j in joints}
        mock_bus = MockBus([j.servo_id for j in joints] + wheel_ids, start_deg=start)
        if wheel_ids:  # 模擬的驅動舵機已經設成輪模式（mock，不代表真的舵機）
            mock_bus._wheel_init()
            mock_bus.mode.update({i: 1 for i in wheel_ids})
        bus_factory = lambda: mock_bus  # noqa: E731
        port_users = i2c_users = lambda: []  # noqa: E731
    else:
        bus_factory = lambda: FeetechBus(args.serial)  # noqa: E731
        devices = [args.serial, "/dev/gpiochip0", "/dev/gpiochip4"]
        port_users = lambda: scan_port_users(devices)  # noqa: E731
        i2c_users = lambda: scan_port_users(["/dev/i2c-1"])  # noqa: E731

    from .handoff import DEFAULT_SOCKET, DuckdHandoff, NoHandoff  # noqa: PLC0415

    # 模擬匯流排：有給 --duckd-socket 才交接（測試用假的 duckd）；實機：一定交接，除非 --no-duckd-handoff
    if args.mock and args.duckd_socket is None:
        handoff = NoHandoff()
    else:
        handoff = DuckdHandoff(args.duckd_socket or DEFAULT_SOCKET, required=not args.no_duckd_handoff)
    controller = Controller(joints, bus_factory, args.config, args.poses, port_users=port_users, i2c_users=i2c_users, mock=args.mock,
                            torque_locked=profile.torque_locked, absent_ids=profile.absent_hip_ids,
                            builtin_poses={} if profile.legless else None)  # 拆腿版沒有站姿、零位（只有頭頸能動）
    tracks = None
    html = args.html
    if profile.legless:
        if args.tracks_via_duckd:
            from .tracks_duckd import DuckdTrackDrive  # noqa: PLC0415

            from .tracks import TrackDrive  # noqa: PLC0415

            # 調校（維修）模式裡用 local 只讀履帶狀態
            tracks = DuckdTrackDrive(controller, calibration, args.duckd_socket or DEFAULT_SOCKET,
                                     local=TrackDrive(controller, calibration, removed_ids=profile.absent_ids))
            logging.info("操控：經 duckd（%s），不借匯流排", args.duckd_socket or DEFAULT_SOCKET)
        else:
            from .tracks import TrackDrive  # noqa: PLC0415  雙足不載入 duck_tracks

            tracks = TrackDrive(controller, calibration, removed_ids=profile.absent_ids)
            logging.warning("拆腿版沒有加 --tracks-via-duckd：沒有「操控」功能，履帶只在調校模式讀狀態、不開車")
        if args.html_legless is not None:
            html = args.html_legless
        else:
            logging.warning("拆腿版沒有給 --html-legless：頁面用 %s（3D 照舊畫腿）", args.html)
    home = None
    if profile.legless:
        from .homebase import Homebase  # noqa: PLC0415

        home = Homebase.from_args(args.nav_map, args.nav_python, args.nav_dir, args.mock,
                                  duckd_socket=args.duckd_socket or DEFAULT_SOCKET)  # set 時 duck_nav 自己也問 duckd
        if home.fixture:
            logging.warning("鴨子的家：用合成地圖（fixture）的暫存複本，存檔不會動 repo 的檔案")
        elif home.enabled:
            logging.info("鴨子的家：開啟（地圖與 nav python 已設定；地圖內容只在頁面打開「家」分頁時經 API 給出）")
        else:
            logging.info("鴨子的家：關閉（沒有給 --nav-map 與 --nav-python）")
    navgo = None
    if home is not None and home.enabled:
        from .navgo import NavGo  # noqa: PLC0415

        navgo = NavGo.from_home(home, args.nav_state_dir)  # 點地圖出發：同一張地圖、同一個開關（ADR-0030）
    from .voltage_log import VoltageLog, write_mock_history  # noqa: PLC0415

    voltage_dir = args.voltage_log_dir or HOME / "duck" / "voltage_history"
    if args.mock and args.voltage_log_dir is None:
        import tempfile  # noqa: PLC0415

        voltage_dir = Path(tempfile.mkdtemp(prefix="duck-voltage-mock-"))
        write_mock_history(voltage_dir)
        logging.warning("電壓歷史：模擬資料（mock），在 %s", voltage_dir)
    from .charge_log import ChargeLog, write_mock_charges  # noqa: PLC0415

    charge_dir = args.charge_log_dir or HOME / "duck" / "charge_history"
    if args.mock and args.charge_log_dir is None:
        import tempfile  # noqa: PLC0415

        charge_dir = Path(tempfile.mkdtemp(prefix="duck-charge-mock-"))
        write_mock_charges(charge_dir)
        logging.warning("充電紀錄：模擬資料（mock），在 %s", charge_dir)
    from .handoff import duckd_request, duckd_status_now  # noqa: PLC0415
    from .rest_voltage import RestVoltage  # noqa: PLC0415

    # 只讀頭部那幾顆；只看序列埠有沒有人開著（GPIO、I2C 平常就是 duckd 在用，和這裡無關）
    rest_voltage = RestVoltage(bus_factory, [j.servo_id for j in joints if 30 <= j.servo_id <= 33],
                               lambda: duckd_status_now(args.duckd_socket or DEFAULT_SOCKET),
                               (lambda: []) if args.mock else (lambda: scan_port_users([args.serial])),
                               tell_duckd=None if args.mock else
                               (lambda v: duckd_request(args.duckd_socket or DEFAULT_SOCKET, {"cmd": "rest-voltage", "v": v}, 0.5)))
    motion = None
    if tracks is not None:
        from .motion_settings import MotionSettings  # noqa: PLC0415

        motion = MotionSettings(controller, tracks, watcher, legs_used, legs_skipped)
    app = ConsoleApp(
        controller,
        Sensors(mock=args.mock, feet=not profile.legless),
        SoundPlayer(args.assets, mock=args.mock),
        load_token(args.token_file) if args.require_token else None,
        read_html(html),
        handoff=handoff,
        redirect_port=args.redirect_port,
        profile=profile,
        tracks=tracks,
        home=home,
        navgo=navgo,
        voltage_log=VoltageLog(voltage_dir, mock=args.mock),
        charge_log=ChargeLog(charge_dir, mock=args.mock),
        rest_voltage=rest_voltage,
        motion=motion,
    )
    if args.connect:
        app.command("connect", {})  # 一樣先請 duckd 讓出
    app.start()
    httpd = serve(app, args.bind, args.port)
    auth = f"token 在 {args.token_file}" if args.require_token else "不需要 token"
    logging.info("舵機控制台 http://%s:%d/ （%s；%s）", args.bind, args.port, "模擬匯流排" if args.mock else args.serial, auth)

    def shutdown(*_):
        app.stop()
        httpd.shutdown()
        if navgo is not None:
            navgo.close()  # 任務在跑：照停止的順序停掉（ADR-0030 §4.3）
        if fake is not None:
            fake.close()
        if home is not None:
            home.close()

    signal.signal(signal.SIGTERM, lambda *_: __import__("threading").Thread(target=shutdown).start())
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        app.stop()
        # 結束時不改扭力狀態（避免懸空時摔下來），只釋放硬體，再還給 duckd
        app.release()
        if navgo is not None:
            navgo.close()
        if home is not None:
            home.close()


def start_fake_duckd(args):
    """--fake-duckd：在暫存資料夾起一個假的 duckd（mock）UNIX socket，並把控制台接上去。"""
    import tempfile  # noqa: PLC0415

    from .fake_duckd import ALL_CMDS, PRE_A2_CMDS, FakeDuckd  # noqa: PLC0415

    fake = FakeDuckd(cmds=PRE_A2_CMDS if args.fake_duckd_old else ALL_CMDS)
    sock = Path(tempfile.mkdtemp(prefix="fdk")) / "d.sock"  # macOS 的 UNIX socket 路徑最長 104 字
    fake.serve_unix(sock)
    fake.start()
    if getattr(args, "fake_mission", False) and not args.fake_duckd_old:
        r = fake.handle({"cmd": "fake-mission", "action": "start", "seconds": 30.0, "repeat_s": 20.0, "delay_s": 8.0})
        logging.warning("假 duckd 的模擬導航（mock）：%s", r)
    if getattr(args, "fake_nav_look", False) and not args.fake_duckd_old:
        fake.handle({"cmd": "fake-head", "sim_nav_look": True})
        logging.warning("假 duckd 模擬導航程式送看路請求（mock）")
    if getattr(args, "fake_light", False) and not args.fake_duckd_old:
        fake.handle({"cmd": "fake-light", "enabled": True})
        logging.warning("假 duckd 的鴨子燈（mock）：啟用了，沒有真的燈")
    args.duckd_socket = sock
    args.tracks_via_duckd = True
    args.body_profile = args.body_profile or "legless"
    logging.warning("假的 duckd（mock，%s）：%s。沒有鴨子、沒有眼睛、沒有聲音；航向是模擬的",
                    "A2a 之前的指令" if args.fake_duckd_old else "A2a＋A2b 的指令", sock)
    if fake.expr_error:
        logging.warning("假 duckd：%s", fake.expr_error)
    return fake


def apply_duck_settings(joints, settings_dir: Path):
    """鴨子設定頁「舵機」區的腿部上下限（ADR-0019；只能收緊）。duck_settings 匯入不了或讀不到就照原本的範圍。

    回傳（關節, Watcher 或 None, 腿部實際在用的值, 沒採用的原因）；後三個給移動速度的設定接著用。"""
    import sys  # noqa: PLC0415

    from .joints import narrow_from_settings  # noqa: PLC0415

    for cand in (Path(settings_dir) / "app", Path(__file__).resolve().parents[2] / "settings"):
        if (cand / "duck_settings").is_dir() and str(cand) not in sys.path:
            sys.path.append(str(cand))
    w, used, skipped = None, {}, {}
    try:
        from duck_settings.reader import Watcher  # noqa: PLC0415

        w = Watcher(settings_dir, "duck-console")
        joints, used, skipped = narrow_from_settings(joints, w.view.values)
        w.report(used, inactive=skipped)
        for k, why in skipped.items():
            logging.warning("鴨子設定 %s：%s", k, why)
        logging.info("鴨子設定（第 %s 版）：腿部上下限已套用 %d 項", w.view.revision, len(used))
    except Exception as exc:  # noqa: BLE001  設定壞了不能讓控制台起不來
        logging.warning("讀不到鴨子設定（%s）；腿部用原本的範圍", exc)
    return joints, w, used, skipped


if __name__ == "__main__":
    main()
