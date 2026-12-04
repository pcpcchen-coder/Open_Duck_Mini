#!/usr/bin/env python3
"""產生 2026-12-04 的兩份質量預算（第 3 版）：「現在的頭」與「新頭殼」。

    cd nous_duck/sim
    .venv/bin/python mass_budget/make_p3_budgets.py          # 重新產生
    .venv/bin/python mass_budget/make_p3_budgets.py --check  # 確認檔案跟產生器一致

**全部是估計，沒有任何一件秤過。** 每個元件的來源寫在 `source`。

位置的來源有兩種座標，這裡統一換成質量預算用的「起始姿勢 base 座標」（m）：

- **頭殼座標**（上游 `print/head.stl` 的列印座標，mm；`hardware/head_shell` 的 CAD 也用這個）：
  上游 `robot.xml` 的 `head_assembly` 裡，`head` 網格的 geom 是 `pos="-0.12906 0 0.06095" quat="0.707107 0 0.707107 0"`，
  網格本身就是列印座標 ÷ 1000，所以「頭殼座標 → head_assembly 座標 → 起始姿勢 base 座標」可以直接算。
- **機身背殼座標**（上游 `print/body_back.stl` 的列印座標，mm；`hardware/battery_box` 的 CAD 用這個）：
  `trunk_assembly` 裡 `body_back` 的 geom 是 `pos="-0.019 0 0.0648909"`、沒有旋轉，trunk 與 base 重合。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from walk_sim.mass import home_body_frames  # noqa: E402
from walk_sim.model import ModelOptions, build_spec  # noqa: E402

DATE = "2026-12-04"
VERSION = 3

#: `head_assembly` 裡 head 網格的 geom（上游 robot.xml）。
HEAD_GEOM_POS = np.array([-0.12906, 0.0, 0.06095])
HEAD_GEOM_QUAT = (0.707107, 0.0, 0.707107, 0.0)
#: `trunk_assembly` 裡 body_back 網格的 geom。
BACK_GEOM_POS = np.array([-0.019, 0.0, 0.0648909])


def _quat_mat(q) -> np.ndarray:
    w, x, y, z = q
    n = (w * w + x * x + y * y + z * z) ** 0.5
    w, x, y, z = w / n, x / n, y / n, z / n
    return np.array(
        [
            [1 - 2 * (y * y + z * z), 2 * (x * y - w * z), 2 * (x * z + w * y)],
            [2 * (x * y + w * z), 1 - 2 * (x * x + z * z), 2 * (y * z - w * x)],
            [2 * (x * z - w * y), 2 * (y * z + w * x), 1 - 2 * (x * x + y * y)],
        ]
    )


_FRAMES = None


def _frames():
    global _FRAMES
    if _FRAMES is None:
        _FRAMES = home_body_frames(build_spec(ModelOptions(body_hull=False)))
    return _FRAMES


def head_mm_to_base(p_mm) -> list[float]:
    """頭殼座標（mm）→ 起始姿勢 base 座標（m）。"""
    pB, RB = _frames()["head_assembly"]
    p_body = HEAD_GEOM_POS + _quat_mat(HEAD_GEOM_QUAT) @ (np.asarray(p_mm, dtype=float) / 1000.0)
    return [round(float(v), 4) for v in pB + RB @ p_body]


def head_body_to_base(p_body_m) -> list[float]:
    """head_assembly 本體座標（m，例如 robot.xml 裡 geom 的 pos）→ base 座標。"""
    pB, RB = _frames()["head_assembly"]
    return [round(float(v), 4) for v in pB + RB @ np.asarray(p_body_m, dtype=float)]


def back_mm_to_base(p_mm) -> list[float]:
    return [round(float(v), 4) for v in BACK_GEOM_POS + np.asarray(p_mm, dtype=float) / 1000.0]


def comp(id_, label, action, body, g, pos, size, kind, note, urls=None):
    lo, nom, hi = g
    c = {
        "id": id_,
        "label": label,
        "action": action,
        "body": body,
        "mass_g": {"low": lo, "nominal": nom, "high": hi},
        "pos_base_m": pos,
        "size_base_m": size,
        "source": {"kind": kind, "note": note},
    }
    if urls:
        c["source"]["urls"] = urls
    return c


# --------------------------------------------------------------------------- 兩份共用
def removed_from_upstream_head() -> list[dict]:
    """單板 Pi 4（ADR-0008）＋沒有天線：上游頭裡的 Pi Zero 2 W 與兩顆 SG90 拿掉。"""
    return [
        comp(
            "pi_zero_2w",
            "上游頭裡的 Pi Zero 2 W（拿掉）",
            "remove",
            "head_assembly",
            (10, 15, 18),
            head_body_to_base([0.03205, 0.048, 0.00595]),
            [0.065, 0.03, 0.005],
            "retailer",
            "單板 Pi 4（ADR-0008）。零售與部落格標 10～18 g；位置是 robot.xml 的 raspberrypizerow geom",
        ),
        comp(
            "sg90_x2",
            "上游頭裡的兩顆天線舵機 SG90（拿掉）",
            "remove",
            "head_assembly",
            (16, 18, 20),
            head_body_to_base([-0.00625, 0.0, 0.10281]),
            [0.023, 0.07, 0.03],
            "datasheet",
            "天線舵機沒有裝（夥伴總體設計 §2；新頭殼決定 2：不要天線）。SG90 名目約 9 g × 2；位置取兩顆 geom 的中點。"
            "天線支架與天線本身是 robot.xml 裡獨立的 body（約 4 g × 2），這個工具拿不掉，留在模型裡：模型比實際重約 8 g，偏保守",
        ),
    ]


def trunk_current() -> list[dict]:
    """機身：Pi 4 平放在背後原本的平台上（使用者 2026-11-30 量的位置）。"""
    # hardware/battery_box/cad/box_cad/params.py：PI_X_BACK = −113（往後凸出 18 mm）、PI_Z0 = −7、PI_Z1 = 28（最高零件）、
    # 左右 ±55.3（含往兩側走的線）。板子 85 × 56：連線往兩側走，所以長邊沿 y、x 方向 56 mm。
    pi_center = back_mm_to_base([-113.0 + 28.0, 0.0, -2.0])
    sink = back_mm_to_base([-113.0 + 28.0, 0.0, 12.0])
    return [
        comp(
            "pi4_board",
            "Raspberry Pi 4 Model B 2 GB（平放在機身背後的平台上）",
            "add",
            "trunk_assembly",
            (46, 50, 60),
            pi_center,
            [0.056, 0.085, 0.02],
            "retailer",
            "零售標 50～60 g（含連接器）。位置用使用者 2026-11-30 量的範圍（hardware/battery_box params.py：往後凸出 18 mm、"
            "鎖合面下緣往上 75～110 mm、左右 ±55.3）；板子方向（長邊沿 y）是推測",
        ),
        comp(
            "pi4_heatsink",
            "Pi 4 散熱片（可能有風扇）",
            "add",
            "trunk_assembly",
            (5, 10, 25),
            sink,
            [0.04, 0.04, 0.008],
            "guess",
            "型號未定（ADR-0008 §5.3）；high 含小風扇",
        ),
        comp(
            "ubec_5v",
            "5 V UBEC（給 Pi 4）",
            "add",
            "trunk_assembly",
            (10, 15, 25),
            [-0.095, 0.035, 0.03],
            [0.04, 0.02, 0.01],
            "guess",
            "上游 CAD 沒有穩壓器；手上的 UBEC 沒秤過。位置照第 2 版預算（沒有量）",
        ),
        comp(
            "wiring_trunk",
            "機身內新增線材（USB 到頭、電源、舵機驅動板）",
            "add",
            "trunk_assembly",
            (5, 15, 30),
            [-0.06, 0.0, 0.07],
            [0.1, 0.07, 0.04],
            "guess",
            "粗估；比第 2 版多 5 g：頭上的麥克風、眼睛、喇叭都有線經過脖子進機身",
        ),
    ]


# --------------------------------------------------------------------------- 現在的頭
def head_current() -> list[dict]:
    """上游原版頭殼（2026-11-29 使用者確認），外面用膠貼著麥克風、兩片眼睛、USB 喇叭。鏡頭還沒裝。"""
    return [
        comp(
            "mic_xvf3800_cased",
            "reSpeaker XVF3800 含外殼版（貼在原版頭殼頂上）",
            "add",
            "head_assembly",
            (40, 80, 150),
            head_mm_to_base([20.0, 0.0, 178.0]),
            [0.11, 0.11, 0.016],
            "guess",
            "沒有官方重量（hardware/head_shell §5 待秤）；照 head_shell/cad mass.py 的猜測 80 g（40～150）。"
            "位置：原版頭殼頂面 z 169.1 mm 之上、厚約 15 mm；前後位置沒量，取頭頂中段",
        ),
        comp(
            "gc9a01_eyes_x2",
            "GC9A01 圓形螢幕 × 2（貼在原版頭殼正面）",
            "add",
            "head_assembly",
            (16, 17, 30),
            head_mm_to_base([123.0, 0.0, 139.4]),
            [0.006, 0.12, 0.036],
            "datasheet",
            "1.28 吋 TFT 規格書 8.4 g／片（含排針與膠的上限 15 g）。位置：原版頭殼正面 x 120 mm、眼睛中心 y ±40、z 139.4（head_shell §1）",
        ),
        comp(
            "usb_speaker_head",
            "USB 喇叭（貼在原版頭殼外面）",
            "add",
            "head_assembly",
            (50, 80, 130),
            head_mm_to_base([-95.0, 0.0, 140.0]),
            [0.045, 0.068, 0.068],
            "guess",
            "照片估的 USB 喇叭（head_shell §4：猜 80 g，50～130）；直徑約 65～70、高 40～45 mm。"
            "**位置沒量**：假設貼在頭殼後面（新頭殼也把喇叭放頭後下方）",
        ),
        comp(
            "head_glue_wiring",
            "頭上的膠、膠帶、線材與 USB 頭",
            "add",
            "head_assembly",
            (5, 15, 30),
            head_mm_to_base([0.0, 0.0, 160.0]),
            [0.15, 0.15, 0.04],
            "guess",
            "粗估；麥克風、喇叭的 USB 線與眼睛的排線在頭上那一段",
        ),
    ]


# --------------------------------------------------------------------------- 新頭殼
#: hardware/head_shell/cad（python -m head_cad，2026-11-30 設計 v0）在暫存 venv 跑出的
#: 列印件估計重量（g）與質心（頭殼座標 mm）。低值取估計的 90 %、高值取全實心（parts.json 的 solid）。
NEW_SHELL_PARTS = [
    ("head_body", "新頭殼本體（PLA）", (224.0, 248.9, 248.9), (32.3, 0.0, 164.2), (0.194, 0.198, 0.082)),
    ("head_front_panel", "新頭殼前面板（PLA）", (43.8, 48.7, 52.8), (118.5, 0.0, 151.5), (0.01, 0.197, 0.082)),
    ("head_rear_hatch", "新頭殼後艙蓋（PLA）", (27.9, 31.0, 31.2), (-78.6, -0.4, 151.0), (0.011, 0.109, 0.082)),
    ("head_tpu_inserts", "TPU 插件：眼睛夾環 ×2、鏡頭壓條、麥克風墊 ×4、喇叭托", (23.0, 26.0, 27.5), (17.0, 0.0, 160.0), (0.18, 0.12, 0.08)),
]
#: 頭上的元件（g）與質心（頭殼座標 mm）：head_shell/cad 的 mocks.py＋mass.py COMPONENTS。
NEW_SHELL_COMPONENTS = [
    ("mic_xvf3800_cased", "reSpeaker XVF3800 含外殼版（頂在新頭殼頭頂）", (40, 80, 150), (55.0, 0.0, 204.7), (0.11, 0.11, 0.015), "guess", "head_shell/cad mass.py：猜 80 g（40～150），沒有官方重量"),
    ("gc9a01_eyes_x2", "GC9A01 × 2（新頭殼前面板的眼睛夾環裡）", (16, 17, 30), (114.5, 0.0, 134.1), (0.011, 0.116, 0.036), "datasheet", "規格書 8.4 g／片"),
    ("usb_speaker_head", "USB 喇叭（新頭殼後下方的喇叭托）", (50, 80, 130), (-54.2, 0.0, 153.0), (0.045, 0.068, 0.068), "guess", "head_shell/cad mass.py：照片估 80 g（50～130）"),
    ("privacy_switch_led", "隱私開關＋指示燈", (2, 4, 7), (-30.0, 20.0, 130.0), (0.01, 0.01, 0.01), "guess", "head_shell/cad mass.py：開關 3 g＋燈 0.5 g，前後兩處取中間"),
    ("head_hardware_wiring", "熱熔螺母、螺絲、頭內線材", (8, 12, 25), (20.0, 0.0, 155.0), (0.15, 0.15, 0.05), "guess", "head_shell/cad mass.py HARDWARE_G"),
]


def head_new_shell() -> list[dict]:
    out = [
        comp(
            "upstream_head_shell",
            "上游原版頭殼 head.stl（換掉）",
            "remove",
            "head_assembly",
            (200, 214, 284),
            head_mm_to_base([34.6, 0.4, 146.4]),
            [0.2, 0.197, 0.059],
            "repo_estimate",
            "head_shell/cad 用同樣的切片算法估 214 g（全實心 284 g）。質心是 print/head.stl 的實體質心。"
            "注意：上游 robot.xml 的 head_assembly 是 Onshape 給的總質量 352.6 g，裡面頭殼實際算成幾克不知道，所以「拿掉 214 g」本身也是估計",
        )
    ]
    for id_, label, g, p, size in NEW_SHELL_PARTS:
        out.append(
            comp(
                id_,
                label,
                "add",
                "head_assembly",
                g,
                head_mm_to_base(p),
                list(size),
                "repo_estimate",
                "hardware/head_shell/stl/parts.json：CAD 體積 × 密度（外殼 1.2 mm＋15 % 填充的切片估算）；質心由 head_cad 算出",
            )
        )
    for id_, label, g, p, size, kind, note in NEW_SHELL_COMPONENTS:
        out.append(comp(id_, label, "add", "head_assembly", g, head_mm_to_base(p), list(size), kind, note + "；位置是 head_shell/cad mocks.py 的元件質心"))
    # 頸部加肋件（hardware/neck_ribs/stl/parts.json：新件減上游件的估計重量）。
    out.append(
        comp(
            "neck_ribs",
            "頸部加肋件比上游原件多的料（四件合計）",
            "add",
            "head_assembly",
            (2, 3, 5),
            head_body_to_base([0.0, 0.0, 0.0]),
            [0.06, 0.08, 0.06],
            "repo_estimate",
            "neck_ribs/stl/parts.json：左側板 +0.3、右側板 +0.5、head_pitch_to_yaw +1.4、head_yaw_to_roll +0.8 g。"
            "實際分在脖子到頭的四個 body 上，量太小，全部算在 head_assembly 原點附近",
        )
    )
    return out


def budget(name: str, description: str, head: list[dict]) -> dict:
    return {
        "budget": name,
        "version": VERSION,
        "date": DATE,
        "description": description,
        "frame": "pos_base_m 是起始姿勢時的 base 座標：x 向前、y 向左、z 向上（m）。頭殼座標與機身背殼座標的換算見 make_p3_budgets.py 檔頭",
        "not_included": [
            "鏡頭 AR0144：使用者 2026-12-04 說還沒裝（裝上後頭前方 +15～27 g，驗證紀錄另有「＋鏡頭」的情境）",
            "背後充電觸點板、新電池盒（battery_box）、新肚子底殼（belly_bottom）：設計 v0、還沒裝；電池仍是上游模型的 2S 18650",
            "足底開關：還沒接；重量很小",
        ],
        "components": removed_from_upstream_head() + trunk_current() + head,
        "generated_by": "nous_duck/sim/mass_budget/make_p3_budgets.py",
    }


def build() -> dict[str, dict]:
    return {
        "p3_current_head.json": budget(
            "p3_current_head",
            "2026-12-04 的機身：單板 Pi 4 平放在機身背後；上游原版頭殼外面貼著麥克風（含外殼版）、兩片 GC9A01、USB 喇叭；"
            "沒有天線舵機、頭裡沒有 Pi Zero；鏡頭還沒裝。全部是估計，沒有一件秤過",
            head_current(),
        ),
        "p3_new_head_shell.json": budget(
            "p3_new_head_shell",
            "使用者預計 2026-12-05 週末換上的新頭殼（hardware/head_shell 設計 v0）＋頸部加肋件；機身同 p3_current_head；鏡頭還沒裝。"
            "全部是估計，沒有一件秤過",
            head_new_shell(),
        ),
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true")
    a = ap.parse_args()
    bad = 0
    for fname, doc in build().items():
        text = json.dumps(doc, ensure_ascii=False, indent=1) + "\n"
        path = HERE / fname
        if a.check:
            if not path.exists() or path.read_text(encoding="utf-8") != text:
                print(f"{fname} 跟產生器不一致", file=sys.stderr)
                bad += 1
        else:
            path.write_text(text, encoding="utf-8")
            print(f"寫入 {path}")
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
