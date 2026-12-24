"""產生 `front_obstacles` 的共用樣本（**mock**，合成雙目畫面），給 duck-nav 的接收端測試和感知的測試共用（ADR-0029 §11 PR 3）。

    .venv/bin/python tools/front_obstacle_samples.py   # 寫 tests/fixtures/front_obstacles_samples.json

每個樣本是送出服務真的會送的一包（`FrontObstacleService` 跑假 duckd、合成畫面），`mock: true`；
只有 `no_calibration`（沒有校正檔，也就沒有合成校正）照實是 `mock: false`。
只有點、看過的範圍與原因代碼，沒有影像。數字只代表合成畫面。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

OUT = ROOT / "tests" / "fixtures" / "front_obstacles_samples.json"


def build() -> list[dict]:
    from test_front_service import Harness, status  # noqa: E402  測試裡的假 duckd 與合成鏡頭

    from duck_perception.synthetic_floor import FloorScene, SceneBox  # noqa: E402
    from duck_perception.uvc import CameraBlocked, CameraError  # noqa: E402

    from duck_perception.eyes_gate import RING_NOT_SHOWN  # noqa: E402

    out: list[dict] = []

    def take(name: str, what: str, hz: Harness, steps: int = 1) -> None:
        m = None
        for _ in range(steps):
            m = hz.step() or m
        out.append({"name": name, "what": what, "message": m})

    hz = Harness()
    take("clear_floor", "淨空地板：沒有點，coverage 與 seen 到 1.35 m 左右", hz)

    hz = Harness()
    hz.scene = FloorScene(boxes=[SceneBox(0.6, 0.9, -0.15, 0.15, 0, 0.2)])
    take("textured_box_0.6", "走廊正中 0.6 m 有花紋的箱子：最近點是 bump，coverage 截在箱子前", hz)

    hz = Harness()
    hz.scene = FloorScene(boxes=[SceneBox(0.7, 1.0, -0.04, 0.04, 0, 0.1, textured=False, albedo=128)])
    take("plain_box_0.7", "走廊正中 0.7 m 素色箱子（和地板一樣亮）：點來自洞（hole）", hz)

    hz = Harness()
    hz.scene = FloorScene(boxes=[SceneBox(0.6, 0.9, 0.25, 0.35, 0, 0.2)])
    take("side_box", "走廊外（y 0.25～0.35）的箱子：有點但都在 |y| > 0.16，不截停車走廊的 coverage", hz)

    clutter = [SceneBox(x, x + 0.03, s * y - 0.015, s * y + 0.015, 0, 0.3)
               for x in (0.42, 0.5, 0.58, 0.66, 0.74, 0.82) for y in (0.2, 0.26, 0.32, 0.38) for s in (1, -1)]
    hz = Harness()
    hz.scene = FloorScene(boxes=clutter + [SceneBox(0.95, 1.25, -0.08, 0.08, 0, 0.2)])
    take("truncated_corridor_first", "走廊外雜物超過 64 點＋走廊正中 0.95 m 箱子：截斷時走廊點優先，seen 截在第一個被丟掉的點前", hz)

    hz = Harness()
    hz.status = lambda: status(blocked="conversation", owner="conversation", clock=hz.clock)
    take("head_borrowed", "頭被對話拿走：head_pose，head.blocked = conversation", hz)

    hz = Harness()
    hz.status = lambda: status(blocked="parked", owner="parked", clock=hz.clock)
    take("head_parked", "頭停放：head_pose，head.blocked = parked（導航直接失敗）", hz)

    hz = Harness()
    hz.open_error = CameraError("找不到鏡頭")
    take("camera_off", "任務中但鏡頭開不起來（沒接）：camera_off", hz)

    hz = Harness()
    hz.open_error = CameraBlocked("眼睛沒在顯示，不開鏡頭：no eyes heartbeat")
    take("eyes_down", "任務中但眼睛沒在顯示，不准開鏡頭：eyes_down", hz)

    hz = Harness()
    hz.open_error = CameraBlocked("眼睛沒畫出青色環", RING_NOT_SHOWN)
    take("ring_not_shown", "任務中但眼睛沒畫出青色環，鏡頭關掉：ring_not_shown", hz)

    hz = Harness()
    m = hz.svc.step("privacy")
    out.append({"name": "privacy", "what": "隱私設定不准開鏡頭：privacy", "message": m})

    hz = Harness(calib=None, calib_error="file not found")
    take("no_calibration", "沒有校正檔：no_calibration，不開鏡頭", hz)

    hz = Harness()
    hz.step()
    hz.sources[0].delay_s = 0.5
    take("overloaded", "處理完時離拍攝超過 0.3 s：overloaded", hz)
    return out


def main() -> int:
    samples = build()
    OUT.parent.mkdir(parents=True, exist_ok=True)
    doc = {"note": "ADR-0029 front_obstacles 共用樣本（mock，合成雙目畫面；tools/front_obstacle_samples.py 產生）", "samples": samples}
    OUT.write_text(json.dumps(doc, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(f"{len(samples)} samples → {OUT.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
