"""產生 `tag_observations` 的共用樣本（**mock**，合成畫面），給 duck-nav 的接收端測試共用（ADR-0037）。

    .venv/bin/python tools/tag_observation_samples.py   # 寫 tests/fixtures/tag_observations_samples.json

每個樣本是 `TagFinder` 跑假 duckd、合成畫面真的會送的一包，`mock: true`。只有編號、位置與原因代碼，沒有影像。數字只代表合成畫面。
"""

from __future__ import annotations

import json
import math
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

OUT = ROOT / "tests" / "fixtures" / "tag_observations_samples.json"


def build() -> list[dict]:
    from test_tag_look import TagRig  # noqa: E402  測試裡的假 duckd 與合成鏡頭

    from duck_perception.camera_service import Privacy  # noqa: E402
    from duck_perception.synthetic_tag import TagScene, WallTag  # noqa: E402
    from duck_perception.uvc import CameraBlocked  # noqa: E402

    ids = [{"id": 3, "size_m": 0.15}, {"id": 8, "size_m": 0.15}]
    out: list[dict] = []

    def take(name: str, what: str, r: TagRig, seconds: float = 6.0) -> None:
        r.look_up(seconds, tags=ids)
        out.append({"name": name, "what": what, "message": r.obs[-1]})

    take("one_tag", "正前方 1.4 m 的 3 號", TagRig())
    r = TagRig()
    r.scene = TagScene([WallTag(3, 1.6, 0.25), WallTag(8, 1.6, -0.25, yaw=math.pi - 0.5)])
    take("two_tags", "3 號正對、8 號斜的", r)
    r = TagRig()
    r.scene = TagScene([])
    take("no_tag", "看了、沒認出標籤：valid 是 true，tags 是空的", r)
    take("head_moving", "頭還在抬", TagRig(), 2.0)
    r = TagRig()
    r.fixed_head = True
    take("head_not_up", "頭停在低頭姿勢沒抬起來：head_pose，不是「看了、沒有標籤」", r, 3.0)
    r = TagRig()
    r.roll = 4.0
    take("head_pose", "頭側傾", r)
    r = TagRig()
    r.scene = TagScene([], brightness=0.05)
    take("too_dark", "太暗", r)
    r = TagRig()
    r.privacy = Privacy(False, "normal")
    take("privacy", "隱私設定不准鏡頭", r, 2.0)
    for kind in ("eyes_down", "ring_not_shown"):
        r = TagRig()
        r.front_error = CameraBlocked("假的", kind)
        take(kind, "眼睛沒在顯示" if kind == "eyes_down" else "青色環沒畫出來", r, 2.0)
    take("no_calibration", "沒有雙目校正檔", TagRig(calib=None), 2.0)
    r = TagRig()
    r.borrowed = True
    take("camera_off", "手動工具借用中", r, 2.0)
    return out


def main() -> None:
    from test_tag_look import request  # noqa: E402

    doc = {"note": "mock：合成畫面、假 duckd，不是真的鏡頭；數字不代表實機", "request": request(), "samples": build()}
    OUT.write_text(json.dumps(doc, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(OUT, len(doc["samples"]))


if __name__ == "__main__":
    main()
