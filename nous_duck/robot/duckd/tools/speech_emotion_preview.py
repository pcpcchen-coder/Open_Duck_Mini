"""離線渲染「說話時的情緒表情」（ADR-0023）：模擬一段回話，畫出關鍵畫面（PNG）與動畫（GIF）。

    cd nous_duck/robot/duckd
    python tools/speech_emotion_preview.py --out /tmp/speech-emotion

用 duckd 的 `EyesOutput`（和實機同一份渲染程式），照 duckd 收到 duck-link 訊息時的呼叫順序餵：
`presence` → `set_base`＋`presence_changed`；`express until=speech_end` → `express(..., until, speaking)`。
時間用模擬時鐘，所以每次畫出來都一樣。**這是離線渲染，不是實體螢幕的照片**；句子與情緒是示意的
（不是真的 Nous 回話），時間點照 AIOS 頁面的估計方式（每秒約 4.5 個中文字）排的。

需要 numpy 與 Pillow（`pip install -r ../eyes/requirements-dev.txt`）。
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from duckd.eyes_out import EyesOutput  # noqa: E402
from duckd.presence import EXPRESSION  # noqa: E402

#: 示意的回話（fixture）：(開始秒, 事件, 參數, 字幕)
TIMELINE = [
    (0.0, "presence", "listening", "（使用者說話中）"),
    (1.0, "presence", "thinking", "（Nous 在想）"),
    (2.0, "presence", "speaking", ""),
    (2.0, "speech", ("sorry", 2.4), "對不起，我剛剛聽錯了。"),
    (4.6, "speech", ("happy", 2.8), "不過好消息是，明天會放晴！"),
    (7.6, "speech", ("surprised", 2.2), "哇，你竟然已經做完了？"),
    (9.8, None, None, "我幫你記下來。（沒有情緒：說話表情）"),
    (11.4, "presence", "listening", "（說完，回到在聽）"),
]
END_S = 12.6
#: 關鍵畫面的時間（過場 0.22 秒之後）
KEYFRAMES = [0.6, 1.6, 3.2, 5.8, 8.6, 10.6, 12.2]


class SimEyes(EyesOutput):
    """時間由呼叫端決定的 EyesOutput（其他行為不變）。"""

    def __init__(self):
        super().__init__(None, seed=3)
        self.now = 0.0

    def _t(self) -> float:
        return self.now


def _apply(eyes: SimEyes, state: dict, event, arg) -> None:
    if event == "presence":
        changed = arg != state["presence"]
        state["presence"] = arg
        if changed:
            eyes.presence_changed(arg)
        eyes.set_base(EXPRESSION[arg])
        eyes.set_inputs(0.6 if arg == "speaking" else None, None)
    elif event == "speech":
        name, dur = arg
        eyes.express(name, dur, until="speech_end", speaking=state["presence"] == "speaking")


def run(out: Path, fps: float = 10.0) -> list[dict]:
    from PIL import Image, ImageDraw

    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "eyes"))
    from duck_eyes.preview import FONT_CANDIDATES, _pair_image
    from PIL import ImageFont

    def _font(size: int):
        extra = ["/System/Library/Fonts/STHeiti Medium.ttc", "/System/Library/Fonts/Hiragino Sans GB.ttc"]
        for f in [*FONT_CANDIDATES, *extra]:
            if Path(f).exists():
                return ImageFont.truetype(f, size), True
        return ImageFont.load_default(), False

    out.mkdir(parents=True, exist_ok=True)
    eyes = SimEyes()
    state = {"presence": "idle"}
    font, cjk = _font(20)
    events = list(TIMELINE)
    caption = ""
    frames, keys, log = [], [], []
    keyset = list(KEYFRAMES)
    n = int(END_S * fps)
    for i in range(n + 1):
        t = i / fps
        eyes.now = t
        while events and events[0][0] <= t + 1e-9:
            _, ev, arg, cap = events.pop(0)
            _apply(eyes, state, ev, arg)
            if cap:
                caption = cap
        is_key = keyset and t >= keyset[0] - 1e-9
        if is_key:
            eyes._anim._blink_t, eyes._anim._next_blink = None, float("inf")  # 關鍵畫面不要拍到眨眼
        left, right = eyes.render_once()
        if is_key:
            eyes._anim._next_blink = t + 2.0
        img = _pair_image(left, right)
        canvas = Image.new("RGB", (img.width, img.height + 64), (24, 24, 28))
        canvas.paste(img, (0, 0))
        d = ImageDraw.Draw(canvas)
        label = f"{t:4.1f}s  presence={state['presence']}  眼睛={eyes.expression}"
        d.text((16, img.height + 6), label if cjk else label.replace("眼睛", "eyes"), fill=(230, 230, 230), font=font)
        if cjk:
            d.text((16, img.height + 34), caption, fill=(160, 200, 255), font=font)
        frames.append(canvas)
        if is_key:
            keyset.pop(0)
            keys.append(canvas)
            log.append({"t": round(t, 1), "presence": state["presence"], "expression": eyes.expression})
    gif = [f.resize((f.width // 2, f.height // 2)) for f in frames]
    gif[0].save(out / "speech-emotion.gif", save_all=True, append_images=gif[1:], duration=int(1000 / fps), loop=0)
    w, h = keys[0].width, keys[0].height
    sheet = Image.new("RGB", (w, h * len(keys)), (24, 24, 28))
    for k, img in enumerate(keys):
        sheet.paste(img, (0, h * k))
    sheet = sheet.resize((w * 2 // 3, h * len(keys) * 2 // 3))
    sheet.save(out / "speech-emotion-keyframes.png")
    return log


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()
    for row in run(args.out):
        print(row)


if __name__ == "__main__":
    main()
