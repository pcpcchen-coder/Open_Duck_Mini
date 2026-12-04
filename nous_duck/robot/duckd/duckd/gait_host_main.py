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
import logging
import math
import os
import time
from pathlib import Path
from typing import Callable

from . import gait_link
from .arbiter import SafetyArbiter
from .fall import FallDetector
from .limits import Limits

log = logging.getLogger("duckd.gait_host")
FINISH_TIMEOUT_S = 3.0  # 收到 finish 之後最多等這麼久停下；到時間不論如何都結束主迴圈（扭力保持）


class StopGait(KeyboardInterrupt):
    """讓上游的 `while True` 主迴圈結束（它只接 KeyboardInterrupt）。"""


def gait_limits() -> Limits:
    """步態 host 用的仲裁器設定：租約 0.5 s（ADR-0022 §2.3）。"""
    return Limits(lease_s=gait_link.LEASE_S)


class GaitBridge:
    """步態 host 端：每圈被 `ArbiterCommandSource` 呼叫三次（before／sense／after）。"""

    def __init__(self, arbiter: SafetyArbiter, endpoint, fall: FallDetector | None = None,
                 clock: Callable[[], float] = time.monotonic):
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

    # ---------------------------------------------------------- 每圈
    def before(self, now: float) -> None:
        self.polls += 1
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
                d = a.resume(now)
                if not d.accepted:
                    self.rejected += 1
                    self.last_reject = f"resume {d.reason}: {d.detail or ''}"[:120]
            elif kind == "estop":
                a.estop(m.get("reason") or "duckd", now)
            elif kind == "finish" and self.finishing_since is None:
                self.finishing_since, self.finish_reason = now, m.get("reason") or "finish"
                a.stop(now)

    def sense(self, now: float, imu_data: dict | None, feet) -> None:
        self.feet = feet
        if imu_data is None:
            return
        self.imu_seen = True
        self.fall.update(now, imu_data.get("accelero"), imu_data.get("gyro"))

    def after(self, now: float, out) -> None:
        a = self.arbiter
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
        }


def main() -> int:  # pragma: no cover - 只在鴨子上跑（要上游 runtime 與真的硬體，或 --fake）
    p = argparse.ArgumentParser(description="步態 host（由 duckd walk-start 啟動）")
    p.add_argument("--run-dir", type=Path, default=Path("/run/duckd"))
    p.add_argument("--runtime-dir", type=Path, default=Path.home() / "duck" / "Open_Duck_Mini_Runtime")
    p.add_argument("--onnx", type=Path, default=Path.home() / "duck" / "BEST_WALK_ONNX_2.onnx")
    p.add_argument("--duck-config", type=Path, default=Path.home() / "duck_config.json")
    p.add_argument("--command-source", choices=["duckd"], default="duckd",
                   help="指令來源：duckd（walk-cmd、之後的操作頁按鈕）。手把：規劃中（ADR-0022 §2.4）")
    p.add_argument("--fake", action="store_true", help="假硬體（gait_fakes；不碰舵機），給開發機測試用")
    args = p.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")

    from .gait_host import build_rl_walk  # noqa: PLC0415

    arbiter = SafetyArbiter(gait_limits(), walk_supported=True)
    endpoint = gait_link.host_endpoint(args.run_dir)
    bridge = GaitBridge(arbiter, endpoint)
    overrides = None
    if args.fake:
        from .gait_fakes import FAKE_OVERRIDES  # noqa: PLC0415

        overrides = dict(FAKE_OVERRIDES)
    pidfile = args.run_dir / gait_link.PIDFILE
    pidfile.write_text(str(os.getpid()))
    try:
        rl_walk, source, _ = build_rl_walk(args.runtime_dir, args.onnx, arbiter, overrides=overrides,
                                           duck_config=args.duck_config, check_commit=not args.fake)
        source.bridge = bridge
        log.info("步態 host 開始（暫停中，等 duckd 的 resume／walk）")
        rl_walk.run()  # StopGait 會被上游的 except KeyboardInterrupt 接住；上游不關扭力
    finally:
        endpoint.close()
        try:
            pidfile.unlink()
        except OSError:
            pass
    log.info("步態 host 結束")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
