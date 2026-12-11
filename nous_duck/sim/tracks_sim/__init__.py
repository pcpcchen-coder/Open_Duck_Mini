"""tracks_sim：拆腿版履帶底盤的運動模型，接上導航核心（`robot/navigation/duck_nav`）的閉迴路。全部是模擬。

- 參數從 `hardware/tracks/stl/parts.json`（拆腿版 `legless`）與 `robot/tracks/duck_tracks/drive.py` 讀，不另外抄常數。
- 速度上限、加減速斜坡直接用 `duck_tracks.drive.DifferentialDrive`（台架程式本身）。
- 滑移轉向的轉角效率、左右速度差、縱向打滑都是**假設**，當成可調參數掃描。
- 不用 MuJoCo：履帶車靜態穩定，平面運動學就夠回答導航的問題；翻倒只引用 parts.json 的估計。
"""

import sys
from pathlib import Path

_NOUS = Path(__file__).resolve().parents[2]
for _p in (_NOUS / "robot" / "navigation", _NOUS / "robot" / "tracks"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))
