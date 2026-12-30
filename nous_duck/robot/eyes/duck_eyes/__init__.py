"""鴨子眼睛（GC9A01 1.28 吋圓形螢幕 ×2）的渲染程式。

負責「畫出每一幀」；兩片螢幕的 SPI 驅動在 `duck_eyes.gc9a01`（只在 Pi 上用到，要 spidev 與 gpiod）。設計見
`nous_duck/docs/eye_expressions.md` 與 `nous_duck/hardware/expression_mods/gc9a01_eyes.md`。
"""

from .animator import EyeAnimator, Frame
from .expressions import EXPRESSIONS, FESTIVE, SOUND_CUES, Inputs
from .festive import festival_on, icon_of
from .policy import NOUS_ALLOWED, SPEECH_EMOTIONS, nous_can_request, resting_expression, speech_emotion_ok
from .render import EyeRenderer, compose, render_expression_layer
from .status import DEFAULT_STYLE, PALETTES, DeviceState, RingStyle, ring_spec

__all__ = [
    "EXPRESSIONS",
    "FESTIVE",
    "festival_on",
    "icon_of",
    "SOUND_CUES",
    "DeviceState",
    "EyeAnimator",
    "Frame",
    "Inputs",
    "EyeRenderer",
    "compose",
    "render_expression_layer",
    "ring_spec",
    "RingStyle",
    "PALETTES",
    "render_frame",
    "NOUS_ALLOWED",
    "nous_can_request",
    "SPEECH_EMOTIONS",
    "speech_emotion_ok",
    "resting_expression",
]


_RENDERER = EyeRenderer(cache_size=8)
_POOL = None  # 第二隻眼睛用的執行緒（numpy 運算時會放開 GIL，兩眼可以同時畫）


def _pool():
    global _POOL
    if _POOL is None:
        from concurrent.futures import ThreadPoolExecutor

        _POOL = ThreadPoolExecutor(max_workers=1, thread_name_prefix="duck-eyes")
    return _POOL


def render_frame(frame: Frame, device: DeviceState, t: float, renderer: EyeRenderer | None = None, parallel: bool = True,
                 brightness: float = 1.0, ring_style=None):
    """把一幀畫成兩張 240×240 uint8 影像（畫面左眼、畫面右眼）。

    同樣的參數畫出同樣的畫面；`renderer` 記住最近畫過的表情層，參數沒變就直接沿用（不影響結果）。
    parallel=True 時右眼在另一個執行緒畫（結果相同，只是比較快）。
    `brightness`（0～1，設定頁的畫面亮度）調暗表情層與狀態環；「鏡頭開著」的青色環有最低亮度（`status.CAMERA_MIN_LEVEL`）。
    `ring_style`：設定頁挑的外環外觀（`status.RingStyle`；None＝預設）。
    """
    r = renderer or _RENDERER
    brightness = min(1.0, max(0.0, float(brightness)))
    ring = ring_spec(device, t, brightness, ring_style or DEFAULT_STYLE)
    ov_l = [o for i, o in frame.overlays if i == 0]
    ov_r = [o for i, o in frame.overlays if i == 1]
    if parallel:
        fut = _pool().submit(r.render, frame.right, ov_r, 1.0, ring, device.night, brightness)
        left = r.render(frame.left, ov_l, -1.0, ring, night=device.night, dim=brightness)
        return left, fut.result()
    left = r.render(frame.left, ov_l, -1.0, ring, night=device.night, dim=brightness)
    return left, r.render(frame.right, ov_r, 1.0, ring, night=device.night, dim=brightness)
