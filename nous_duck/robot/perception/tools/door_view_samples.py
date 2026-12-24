"""產生 `door_view` 的共用樣本（**mock**，合成雙目畫面），給 duck-nav 的接收端測試共用（給 ADR-0035 的導航用）。

    .venv/bin/python tools/door_view_samples.py   # 寫 tests/fixtures/door_view_samples.json

每個樣本是鏡頭服務跑假 duckd、合成畫面真的會送的一包，`mock: true`。只有數字與原因代碼，沒有影像。不代表實機。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

OUT = ROOT / "tests" / "fixtures" / "door_view_samples.json"


def build() -> list[dict]:
    from test_door_view import DOOR, DoorRig, box  # noqa: E402  測試裡的假 duckd 與合成鏡頭

    from duck_perception.camera_service import Privacy  # noqa: E402

    out: list[dict] = []

    def take(name: str, what: str, r: DoorRig, seconds: float = 5.0) -> None:
        r.look_door(seconds)
        out.append({"name": name, "what": what, "message": r.obs[-1]})

    take("plain_low_box", "0.6 m 高的素色箱子：open_above_m 低於 0.8，不是關著的門；top_m 量不到", DoorRig([box(0.6, textured=False)]))
    take("textured_low_box", "0.7 m 高、有花紋的箱子：兩項都有", DoorRig([box(0.7)]))
    take("nothing_there", "門口沒有東西：open_above_m 是畫面下緣", DoorRig())
    take("textured_door", "有花紋的門板：只有 top_m（畫面上緣），沒有 open_above_m", DoorRig([box(2.0, deep=0.04)]))
    take("plain_door", "素色門板：low_texture，不猜", DoorRig([box(2.0, textured=False)]))
    take("door_farther_than_asked", "門其實在 1.2 m（請求 0.6）：distance_mismatch，不說成通的", DoorRig([box(2.0, 1.2, y0=-1.2, y1=1.2)]))
    r = DoorRig()
    r.look_door(2.0, door={**DOOR, "x": 1.5})
    out.append({"name": "too_far", "what": "門在 1.5 m：太遠，不看也不開鏡頭", "message": r.obs[-1]})
    take("head_moving", "頭還在抬", DoorRig([box(2.0)]), 2.0)
    r = DoorRig()
    r.privacy = Privacy(False, "normal")
    take("privacy", "隱私設定不准鏡頭", r, 2.0)
    take("no_calibration", "沒有雙目校正檔", DoorRig(calib=None), 2.0)
    return out


def main() -> None:
    from test_door_view import door_request  # noqa: E402

    doc = {"note": "mock：合成畫面、假 duckd，不是真的門；數字不代表實機", "request": door_request(), "samples": build()}
    OUT.write_text(json.dumps(doc, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(OUT, len(doc["samples"]))


if __name__ == "__main__":
    main()
