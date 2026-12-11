"""步態 host 程序的進入點（ADR-0022）：載入上游 RLWalk，指令來源換成仲裁器，和 duckd 用本機通道交接。

    ~/duck/runtime-venv/bin/python -m duckd.gait_host_main --run-dir /run/duckd \\
        --runtime-dir ~/duck/Open_Duck_Mini_Runtime --onnx ~/duck/BEST_WALK_ONNX_2.onnx

**由 duckd 的 `walk-start` 啟動，不要自己手動跑**：duckd 要先放開匯流排。
驗證層級：`GaitBridge` 是單元測試（假通道、假時鐘）。**整支程式還沒有端到端跑過**：開發機沒有上游 runtime 的執行環境；
週末在 Pi 上第一次跑（先 `--fake` 不碰舵機，再架高）。沒有連過真的舵機。

結束：
- duckd 送 `finish` → 仲裁器停下並暫停 → 這裡丟 `StopGait`（`KeyboardInterrupt` 的子類別）→ 上游主迴圈結束。
  上游結束時**不會關扭力**（376de65 的 `run()` 只停足底開關的執行緒），所以鴨子保持站著，等 duckd 收回。
- duckd 0.5 s 沒送 `lease`：仲裁器的租約失效 → 速度歸零、暫停；主迴圈繼續跑（暫停時讀電壓），等 duckd 回來。
"""
from __future__ import annotations

import argparse
import faulthandler
import json
import logging
import math
import os
import signal
import sys
import threading
import time
from pathlib import Path
from typing import Callable

from . import gait_link
from .arbiter import SafetyArbiter
from .fall import BASE_SKIP, BASE_WAIT, REL_HOLD_S, FallDetector
from .limits import Limits

log = logging.getLogger("duckd.gait_host")
FINISH_TIMEOUT_S = 3.0  # 收到 finish 之後最多等這麼久停下；到時間不論如何都結束主迴圈（扭力保持）
FEET_DEBOUNCE_S = 0.04  # 足底開關要連續這麼久才算改變（C 線：模擬落地會彈，40 ms 去彈跳後的數字才對得上）


class FeetCounter:
    """每圈（50 Hz）數落地次數與雙腳同時離地的時間。duckd 的 status 是 10 Hz，數不到一次 0.16 s 的抬腳。"""

    def __init__(self):
        self.state: list[bool] | None = None
        self._cand: list[bool | None] = [None, None]
        self._cand_since: list[float | None] = [None, None]
        self.touchdowns = [0, 0]
        self.both_off_since: float | None = None
        self.both_off_max = 0.0

    def update(self, now: float, feet) -> None:
        if feet is None:
            return
        if self.state is None:
            self.state = [bool(feet[0]), bool(feet[1])]
            return
        for i in (0, 1):
            v = bool(feet[i])
            if v == self.state[i]:
                self._cand[i] = self._cand_since[i] = None
                continue
            if self._cand[i] != v:
                self._cand[i], self._cand_since[i] = v, now
            elif now - self._cand_since[i] >= FEET_DEBOUNCE_S - 1e-9:
                self.state[i] = v
                self._cand[i] = self._cand_since[i] = None
                if v:
                    self.touchdowns[i] += 1
        if not self.state[0] and not self.state[1]:
            if self.both_off_since is None:
                self.both_off_since = now
            self.both_off_max = max(self.both_off_max, now - self.both_off_since)
        else:
            self.both_off_since = None


class StopGait(KeyboardInterrupt):
    """讓上游的 `while True` 主迴圈結束（它只接 KeyboardInterrupt）。"""


#: 腿部目標偏離站姿超過這個值（rad）＝觀測可能組錯了，立刻緊急停止（C 線模擬：正常走路最多 15.4°，架高 12.5°）
LEG_TARGET_MAX_DEV = 0.3
#: 上游 HWI 的關節順序裡，腿是 0～4 與 9～13（5～8 是頭頸）
HANG_DUMP_S = 0.3  # 比 duckd 判斷卡住的 0.5 s 早；上游暫停時每 0.1 s 一圈，走路時 0.02 s
LEG_INDEX = (0, 1, 2, 3, 4, 9, 10, 11, 12, 13)


def gait_limits() -> Limits:
    """步態 host 用的仲裁器設定（ADR-0022 §2.3、§2.4）：
    - 租約 0.5 s。
    - 速度上限：前進 ±0.15、側移 0（第一次不側移）、轉向 ±0.6。C 線 2026-12-04 模擬：現在的頭前進門檻 0.12，
      室內上限 0.10 會讓鴨子起不了步；轉向 1.0 是新頭殼不穩的主因（walk-weekend-sim-2026-12-04.md §1、§6）。"""
    # 前進 0.15 高於 ADR-0009 §2.7 的室內上限 0.10：使用者 2026-12-04 同意（整合線問「前進速度上限要不要從 0.10 調到 0.15 m/s？」，使用者答「調到 0.15」）。
    # 同意的只是這個上限；轉向 0.6、側移 0 不變。週末每一步會動腿的操作仍要使用者當下同意（docs/walk-test-plan.md）。
    return Limits(lease_s=gait_link.LEASE_S, vel_indoor=(0.15, 0.0, 0.6))


class GaitBridge:
    """步態 host 端：每圈被 `ArbiterCommandSource` 呼叫三次（before／sense／after）。"""

    def __init__(self, arbiter: SafetyArbiter, endpoint, fall: FallDetector | None = None,
                 clock: Callable[[], float] = time.monotonic, imu_log=None):
        self.arbiter, self.endpoint, self.clock = arbiter, endpoint, clock
        self.fall = fall or FallDetector()
        self.finishing_since: float | None = None
        self.finish_reason = ""
        self.last_status_at = -math.inf
        self.duckd_seen: float | None = None
        self.rejected = 0
        self.last_reject = ""
        self.polls = 0
        self.imu_seen = False
        self.feet: tuple[bool, bool] | None = None
        self.last_accel = None
        self._last_imu_obj = None
        self._fallback_logged = False
        self._fresh_seen = False  # 這個行程裡策略有沒有跑過（跑過才會在暫停時留下舊讀值）
        self.imu_log = imu_log  # 50 Hz 原始 IMU 紀錄（每筆新讀值一行 JSON）；None＝不記
        self._rl = None  # 上游的 RLWalk：記錄時讀 motor_targets
        self.last_dof_pos = None  # 上游 get_obs 最近一次讀回的 14 個關節角度（rad）；watch_positions 之後才有
        self.last_cmd = None  # 上一圈送給策略的 [vx, vy, yaw]
        self._prev_poll: float | None = None
        self.loop_dt: float | None = None
        self.leg_target_fault: str | None = None
        self.feet_count = FeetCounter()
        self.last_poll_wall: float | None = None

    # ---------------------------------------------------------- 每圈
    def before(self, now: float) -> None:
        self.polls += 1
        self.loop_dt = None if self._prev_poll is None else now - self._prev_poll
        self._prev_poll = now
        self.last_poll_wall = time.monotonic()  # 給 HangWatchdog 看（常駐執行緒只比對時間戳，迴圈裡不做別的事）
        a = self.arbiter
        for m in self.endpoint.recv_all():
            kind = m["kind"]
            self.duckd_seen = now
            a.heartbeat(now)  # duckd 的任何訊息都算租約
            if kind == "walk":
                d = a.request_walk({"vx": m["vx"], "vy": m["vy"], "yaw_rate": m["yaw"], "duration_s": m["ttl_ms"] / 1000.0},
                                   m["ttl_ms"], now)
                if not d.accepted:
                    self.rejected += 1
                    self.last_reject = f"{d.reason}: {d.detail or ''}"[:120]
            elif kind == "stop":
                a.stop(now)
            elif kind == "resume":
                # 每次從站好開始走：基準取接下來靜止的幾筆平均。只有策略跑過、又暫停過，佇列裡才有暫停前的舊讀值要丟；
                # 這個行程第一次 resume 前面的讀值是乾淨的（2026-12-05 晚實機：丟掉的正是靜止的那幾筆，基準只好走退路）
                self.fall.begin_baseline(skip=BASE_SKIP if self._fresh_seen else 0)
                d = a.resume(now)
                if not d.accepted:
                    self.rejected += 1
                    self.last_reject = f"resume {d.reason}: {d.detail or ''}"[:120]
            elif kind == "estop":
                a.estop(m.get("reason") or "duckd", now)
            elif kind == "finish" and self.finishing_since is None:
                self.finishing_since, self.finish_reason = now, m.get("reason") or "finish"
                a.stop(now)

    def watch_positions(self, rl) -> None:
        """包住上游的 `hwi.get_present_positions`，把每次讀回的角度留一份給 IMU 紀錄（C 線：對照目標與實際角度）。
        不多讀匯流排：上游本來每圈就會讀一次。"""
        hwi = getattr(rl, "hwi", None)
        orig = getattr(hwi, "get_present_positions", None)
        if orig is None:
            return

        def wrapped(*args, **kwargs):
            pos = orig(*args, **kwargs)
            self.last_dof_pos = pos
            return pos

        hwi.get_present_positions = wrapped

    def sense(self, now: float, imu_data: dict | None, feet, rl=None) -> None:
        self.feet = feet
        if rl is not None:
            self._rl = rl
        self.feet_count.update(now, feet)
        a = self.arbiter
        if rl is not None and self.leg_target_fault is None:
            self._check_leg_targets(now, rl)
        if imu_data is None:
            return
        self.imu_seen = True
        # 上游只在主迴圈跑策略時（get_obs → get_data）換新的 dict；暫停時是同一個物件，不重複餵進濾波
        fresh = imu_data is not self._last_imu_obj
        self._last_imu_obj = imu_data
        if fresh and self.arbiter is not None and not self.arbiter.paused:
            self._fresh_seen = True
        self.last_accel = imu_data.get("accelero")
        was = self.fall.state.rel_over
        s = self.fall.update(now, self.last_accel, imu_data.get("gyro"), fresh=fresh)
        if s.baseline_fallback and not self._fallback_logged:
            self._fallback_logged = True
            log.warning("相對傾角的基準湊不到靜止的讀值（%d 筆內）：改用濾波當下的重力方向", BASE_WAIT)
        elif not s.baseline_fallback:
            self._fallback_logged = False
        if fresh and self.imu_log is not None:
            self._log_imu(now, imu_data, s)
        if s.rel_over and not was and not a.paused:
            log.warning("相對站立的傾角 %.1f° 超過 %.0f° 持續 %.1f s：停下（只用加速度計的舊算法 %s°）",
                        s.rel_tilt_deg or 0, self.fall.rel_stop_deg, REL_HOLD_S, s.rel_tilt_raw_deg)
            a.stop(now)

    def _log_imu(self, now: float, imu_data: dict, s) -> None:
        def r(v):
            try:
                return [round(float(c), 4) for c in v]
            except (TypeError, ValueError):
                return None
        rec = {"t": round(now, 4), "a": r(imu_data.get("accelero")), "w": r(imu_data.get("gyro")),
               "feet": list(self.feet) if self.feet is not None else None,
               "rel": s.rel_tilt_deg, "raw": s.rel_tilt_raw_deg, "paused": bool(self.arbiter.paused),
               # 腿 10 顆（LEG_JOINTS 順序：左 yaw、roll、pitch、膝、踝，右同），rad。C 線 straight_prep 讀這兩個欄位：
               # tgt＝上游最近送出的 motor_targets；pos＝上游 get_obs 讀回的 dof_pos（扣 init_pos 之前）
               "tgt": self._legs(getattr(self._rl, "motor_targets", None)), "pos": self._legs(self.last_dof_pos),
               # 不讀匯流排的附帶資料：上一圈送給策略的 [vx, vy, yaw]、這一圈的時間（s）
               "cmd": self.last_cmd, "loop_dt": None if self.loop_dt is None else round(self.loop_dt, 4)}
        try:
            self.imu_log.write(json.dumps(rec) + "\n")
        except (OSError, ValueError):
            self.imu_log = None  # 寫不進去就停止記錄，不影響走路

    @staticmethod
    def _legs(v):
        try:
            return [round(float(v[i]), 4) for i in LEG_INDEX]
        except (TypeError, ValueError, IndexError):
            return None

    def _check_leg_targets(self, now: float, rl) -> None:
        """上游送出去的腿部目標偏離站姿太多＝觀測組錯了（C 線建議）：緊急停止（凍結、扭力保持）。"""
        try:
            targets, init = rl.motor_targets, rl.init_pos
            devs = [abs(float(targets[i]) - float(init[i])) for i in LEG_INDEX]
        except (AttributeError, IndexError, TypeError, ValueError):
            return
        worst = max(devs)
        if worst > LEG_TARGET_MAX_DEV:
            self.leg_target_fault = f"腿部目標偏離站姿 {worst:.2f} rad（> {LEG_TARGET_MAX_DEV}）：觀測可能組錯了"
            log.error(self.leg_target_fault)
            self.arbiter.estop(self.leg_target_fault, now)

    def after(self, now: float, out) -> None:
        a = self.arbiter
        self.last_cmd = [round(float(x), 4) for x in out.velocity]
        if now - self.last_status_at >= gait_link.PERIOD_S:
            self.last_status_at = now
            self.endpoint.send(self.status(out))
        if self.finishing_since is not None and (out.want_pause or now - self.finishing_since >= FINISH_TIMEOUT_S):
            settled = bool(out.want_pause)
            self.endpoint.send({"kind": "bye", "reason": self.finish_reason, "settled": settled})
            log.info("結束走路（%s；%s）", self.finish_reason, "已停穩" if settled else "等不到停穩，逾時結束")
            raise StopGait()

    def status(self, out) -> dict:
        a, f = self.arbiter, self.fall.state
        return {
            "kind": "status", "paused": bool(a.paused), "want_pause": bool(out.want_pause),
            "velocity": [round(v, 3) for v in out.velocity], "lease_ok": bool(a.lease_ok),
            "fallen": bool(a.fallen or f.fallen), "falling": bool(f.falling), "fall_direction": f.direction,
            "estop": a.estop_reason or None, "tilt_deg": f.tilt_deg, "gyro_rate": f.rate,
            "feet": list(self.feet) if self.feet is not None else None, "imu": self.imu_seen,
            "polls": self.polls, "rejected": self.rejected, "last_reject": self.last_reject or None,
            "finishing": self.finishing_since is not None,
            "rel_tilt_deg": f.rel_tilt_deg, "rel_tilt_raw_deg": f.rel_tilt_raw_deg, "tilt_baseline": "fallback" if f.baseline_fallback else ("ready" if f.baseline_ready else "pending"), "tilt_stop": bool(f.rel_over), "tilt_stop_deg": self.fall.rel_stop_deg, "leg_target_fault": self.leg_target_fault,
            "touchdowns": list(self.feet_count.touchdowns), "both_off_max_s": round(self.feet_count.both_off_max, 3),
        }


class HangWatchdog:
    """主迴圈卡住 `limit_s` 以上，就把所有執行緒的 traceback 寫到 stderr（journal），每次卡住只寫一次。

    2026-12-05 晚實機兩次快倒時卡住，duckd 0.5 s 後才結束它：在那之前先留下卡在哪裡。
    用一條常駐執行緒比對 `bridge.last_poll_wall`；不在 20 ms 的控制迴圈裡每圈重設 faulthandler 的計時器
    （那樣每圈會建立、結束一條執行緒；整合線審 PR #167）。"""

    def __init__(self, bridge, limit_s: float = 0.3, period_s: float = 0.05, dump=None, clock=time.monotonic):
        self.bridge, self.limit_s, self.period_s, self.clock = bridge, limit_s, period_s, clock
        self.dump = dump or (lambda: faulthandler.dump_traceback(all_threads=True))
        self.dumps = 0
        self._stalled_at: float | None = None  # 這次卡住已經寫過了（同一個 last_poll_wall）
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def check(self) -> bool:
        last = self.bridge.last_poll_wall
        if last is None or self.clock() - last < self.limit_s or self._stalled_at == last:
            return False
        self._stalled_at = last
        self.dumps += 1
        sys.stderr.write(f"步態 host 主迴圈 {self.clock() - last:.2f} s 沒回來，所有執行緒：\n")
        self.dump()
        return True

    def start(self) -> None:
        def run():
            while not self._stop.wait(self.period_s):
                self.check()
        self._thread = threading.Thread(target=run, name="hang-watchdog", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()


def legless_refusal(path: Path | None) -> str | None:
    """拆腿版（或機體設定檔壞掉）就不啟動雙足步態：上游會對 14 顆下指令，腿已經拆了。回傳拒絕原因；雙足回 None。"""
    from ._paths import ensure_sibling_packages  # noqa: PLC0415

    ensure_sibling_packages()
    from servo_console.body_profile import BodyProfileError, load_body_profile  # noqa: PLC0415

    try:
        profile = load_body_profile(path)
    except BodyProfileError as exc:
        return f"機體設定檔讀不懂，不啟動雙足步態：{exc}"
    return profile.legs_unavailable_reason()


def main() -> int:  # pragma: no cover - 只在鴨子上跑（要上游 runtime 與真的硬體，或 --fake）
    p = argparse.ArgumentParser(description="步態 host（由 duckd walk-start 啟動）")
    p.add_argument("--run-dir", type=Path, default=Path("/run/duckd"))
    p.add_argument("--runtime-dir", type=Path, default=Path.home() / "duck" / "Open_Duck_Mini_Runtime")
    p.add_argument("--onnx", type=Path, default=Path.home() / "duck" / "BEST_WALK_ONNX_2.onnx")
    p.add_argument("--duck-config", type=Path, default=Path.home() / "duck_config.json")
    p.add_argument("--tilt-stop-deg", type=float, default=None,
                   help="相對站好時的傾角超過這麼多（°）持續 0.2 s 就停下；預設 15，只能收緊到 5～15（頭比估計重時用 10）")
    p.add_argument("--command-source", choices=["duckd"], default="duckd",
                   help="指令來源：duckd（walk-cmd、之後的操作頁按鈕）。手把：規劃中（ADR-0022 §2.4）")
    p.add_argument("--fake", action="store_true", help="假硬體（gait_fakes；不碰舵機），給開發機測試用")
    p.add_argument("--imu-log-dir", type=Path, default=Path.home() / "duck" / "walk-logs",
                   help="每筆新的 IMU 讀值（約 50 Hz）記一行 JSON：imu-<時間>.jsonl；給 C 線對照新舊傾角")
    p.add_argument("--no-imu-log", action="store_true", help="不記 IMU")
    p.add_argument("--body-profile-file", type=Path, default=Path.home() / "duck" / "body_profile.json",
                   help="機體設定檔（和 duckd、控制台共用）；拆腿版就拒絕啟動")
    args = p.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    # 2026-12-05 晚實機：直走時步態 host 兩次卡住、被 duckd 用 SIGTERM 結束，看不到卡在哪裡。
    # 上游用 print 報舵機 CRC 錯誤，stdout 接 journal 時是整塊緩衝，被結束就丟了：改成一行一寫；
    # 收到 SIGTERM 先把所有執行緒的 traceback 寫到 stderr（journal），再照原本的處理結束（chain）
    sys.stdout.reconfigure(line_buffering=True)
    faulthandler.register(signal.SIGTERM, all_threads=True, chain=True)
    why = legless_refusal(args.body_profile_file)
    if why:
        logging.error("步態 host 不啟動：%s", why)
        return 3

    from .gait_host import build_rl_walk  # noqa: PLC0415

    arbiter = SafetyArbiter(gait_limits(), walk_supported=True)
    endpoint = gait_link.host_endpoint(args.run_dir)
    from .fall import REL_STOP_DEG  # noqa: PLC0415

    imu_log = None
    if not args.no_imu_log:
        try:
            args.imu_log_dir.mkdir(parents=True, exist_ok=True)
            path = args.imu_log_dir / time.strftime("imu-%Y%m%d-%H%M%S.jsonl")
            # 一行一寫（line buffering，約 50 次／秒，很便宜）：步態 host 卡住被 duckd 用 SIGTERM 結束時，緩衝區來不及寫出。
            # 2026-12-05 晚實機：直走那段被結束，64 KB 緩衝整份沒寫進檔案
            imu_log = open(path, "w", buffering=1)  # noqa: SIM115 - 走完才關
            log.info("IMU 紀錄：%s", path)
        except OSError as e:
            log.warning("IMU 紀錄開不了（%s）：不記，照常走", e)
    bridge = GaitBridge(arbiter, endpoint, fall=FallDetector(rel_stop_deg=args.tilt_stop_deg or REL_STOP_DEG),
                        imu_log=imu_log)
    log.info("相對傾角停止門檻 %.1f°（互補濾波）", bridge.fall.rel_stop_deg)
    overrides = None
    if args.fake:
        from .gait_fakes import FAKE_OVERRIDES  # noqa: PLC0415

        overrides = dict(FAKE_OVERRIDES)
    pidfile = args.run_dir / gait_link.PIDFILE
    pidfile.write_text(str(os.getpid()))
    watchdog = None
    try:
        rl_walk, source, _ = build_rl_walk(args.runtime_dir, args.onnx, arbiter, overrides=overrides,
                                           duck_config=args.duck_config, check_commit=not args.fake)
        source.bridge = bridge
        bridge.watch_positions(rl_walk)
        watchdog = HangWatchdog(bridge, HANG_DUMP_S)
        watchdog.start()
        log.info("步態 host 開始（暫停中，等 duckd 的 resume／walk）")
        rl_walk.run()  # StopGait 會被上游的 except KeyboardInterrupt 接住；上游不關扭力
    finally:
        if watchdog is not None:
            watchdog.stop()  # 正常結束時不要被當成卡住
        endpoint.close()
        if bridge.imu_log is not None:
            try:
                bridge.imu_log.close()
            except OSError:
                pass
        try:
            pidfile.unlink()
        except OSError:
            pass
    log.info("步態 host 結束")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
