"""duck-status-display：鴨子身上的狀態小螢幕（ADR-0025）。

    python -m duck_status_display --bus 3                 # 服務（systemd 用這個）
    python -m duck_status_display --render-dir out/       # 離線：把 fixture 的各頁畫成 PNG，不碰硬體
    python -m duck_status_display --bus 3 --test-pattern  # 實機：畫外框 10 秒（晶片選對時四邊都看得到）
    python -m duck_status_display --bus 3 --off           # 實機：關顯示（systemd 的 ExecStopPost）

服務每秒醒一次：讀資料（duckd 本機狀態、Pi 的 /sys 與 /proc）→ 決定畫面 → 畫面變了才送（最多每 2 秒一張）。
走路中只送一筆「關顯示」，之後一筆都不送。螢幕沒接時安靜地退避重試。
"""
from __future__ import annotations

import argparse
import logging
import signal
import sys
import time
from pathlib import Path

from . import __version__, model
from . import texts as T
from .render import Screen, render, shift_at
from .scheduler import DEFAULTS, Scheduler
from .sources import Sources, socket_candidates

log = logging.getLogger("duck_status_display")

TICK_S = 1.0
#: 兩張畫面之間至少隔多久（ADR-0025 §2.3）。插播與熄屏不受限
MIN_FRAME_S = 2.0


def _make_oled(args):
    from .output import Oled

    return Oled(args.bus, args.address, args.driver, args.rotate)


def test_pattern(args) -> int:
    oled = _make_oled(args)
    if not oled.show(render(Screen(T.TEST_TITLE, T.TEST_LINES, border=True)), 128):
        print(f"螢幕沒有回應：{oled.problem}", file=sys.stderr)
        return 1
    print(f"已畫外框（{args.driver}、I2C {args.bus}、0x{args.address:02X}）。四邊都看得到＝晶片選對；"
          "左邊或右邊少一條、整個偏 2 px＝換另一個 --driver。10 秒後關掉。")
    time.sleep(10)
    oled.off()
    oled.close()
    return 0


def turn_off(args) -> int:
    """只送一筆「關顯示」，不初始化（初始化會送一整張全黑）。螢幕沒接就安靜結束。"""
    ok = _make_oled(args).raw_off()
    if not ok:
        log.info("關顯示：螢幕沒有回應（沒接或已斷電），略過")
    return 0


class Service:
    """一圈：讀設定 → 讀資料 → 決定畫面 → 畫面變了才送 → 回報給設定頁。時間與硬體都由外面給，測試才換得掉。"""

    def __init__(self, settings, sources, sched: Scheduler, oled, clock=time.monotonic):
        self.settings, self.sources, self.sched, self.oled, self.clock = settings, sources, sched, oled, clock
        self.last_frame = -1e9
        self.last_why: str | None = None
        self.shown_why: str | None = None

    def step(self) -> None:
        t0 = self.clock()
        if self.settings.poll():
            self.sched.poke()
        snap = self.sources.poll()
        d = self.sched.decide(snap, self.settings.values)
        if d.why != self.last_why:
            log.info("畫面：%s", d.why)
            self.last_why = d.why
        if d.screen is None:
            self.oled.off()  # 熄屏只送一筆；螢幕沒接時什麼都不送（不探測）
            self.shown_why = None
        elif d.why != self.shown_why or t0 - self.last_frame >= MIN_FRAME_S:
            # 換了種類（例如插播出現）馬上畫；同一種類最多每 MIN_FRAME_S 秒一張，畫面沒變 show() 也不送
            if self.oled.show(render(d.screen, shift_at(snap.wall)), d.contrast):
                self.last_frame, self.shown_why = t0, d.why
        problem = self.oled.problem
        self.settings.report(inactive={k: "螢幕沒有回應" for k in DEFAULTS} if problem else None,
                             alerts=[f"狀態螢幕沒有回應：{problem}"] if problem else None)

    def finish(self) -> None:
        if not model.moving(self.sources.snap):
            self.oled.off()
        self.oled.close()


def serve(args) -> int:
    from .output import Oled
    from .settings_in import SettingsIn

    settings = SettingsIn(args.settings_dir)
    svc = Service(settings, Sources(socket_candidates(args.duckd_socket)), Scheduler(),
                  Oled(args.bus, args.address, args.driver, args.rotate))
    stop = {"now": False}

    def _stop(*_):
        stop["now"] = True

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    log.info("duck-status-display %s：I2C %d、0x%02X、%s、轉 %d°；%s", __version__, args.bus, args.address, args.driver,
             args.rotate, settings.note or "讀鴨子設定")
    while not stop["now"]:
        t0 = time.monotonic()
        svc.step()
        time.sleep(max(0.05, TICK_S - (time.monotonic() - t0)))
    svc.finish()
    log.info("結束")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="duck_status_display", description="鴨子身上的狀態小螢幕（ADR-0025）")
    ap.add_argument("--bus", type=int, default=1, help="I2C 匯流排編號（/dev/i2c-N）。和 IMU 共用是 1；另開一條建議 3")
    ap.add_argument("--address", type=lambda x: int(x, 0), default=0x3C, help="螢幕的 I2C 位址（預設 0x3C）")
    ap.add_argument("--driver", choices=("sh1106", "ssd1306"), default="sh1106",
                    help="驅動晶片。1.3 吋多半是 sh1106；用 --test-pattern 確認")
    ap.add_argument("--rotate", type=int, choices=(0, 180), default=0, help="畫面轉 180°（螢幕倒著裝）")
    ap.add_argument("--settings-dir", type=Path, default=None, help="鴨子設定的資料夾（預設 ~/duck/settings）")
    ap.add_argument("--duckd-socket", type=Path, default=None, help="duckd 本機控制介面（預設 /run/duckd/duckd.sock）")
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--render-dir", type=Path, help="離線：把 fixture 的畫面畫成 PNG 到這個資料夾，不碰硬體")
    mode.add_argument("--sheet", type=Path, help="離線：把 fixture 的畫面拼成一張 PNG（README 用）")
    mode.add_argument("--test-pattern", action="store_true", help="實機：畫外框 10 秒")
    mode.add_argument("--off", action="store_true", help="實機：關顯示後結束")
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO, format="%(levelname)s %(message)s")
    if args.render_dir or args.sheet:
        from . import offline

        if args.render_dir:
            for p in offline.render_fixtures(args.render_dir):
                print(p)
        else:
            args.sheet.parent.mkdir(parents=True, exist_ok=True)
            offline.contact_sheet().save(args.sheet, optimize=True)
            print(args.sheet)
        return 0
    if args.test_pattern:
        return test_pattern(args)
    if args.off:
        return turn_off(args)
    return serve(args)


if __name__ == "__main__":
    sys.exit(main())
