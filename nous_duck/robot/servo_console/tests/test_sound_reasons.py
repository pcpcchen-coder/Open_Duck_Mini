"""「操控」頁的音效原因對照表（operate_panel.ts 的 SOUND_REASON）要涵蓋實際會回的代碼。

頁面讀不到 Python，只能手抄對照表；這個測試直接讀原始碼，核對兩邊一致，避免 duck-voice 或 duckd 加了新代碼、頁面還在顯示英文。
代碼來源（2026-12-19，A2b #248 之後）：
- duck-voice：`robot/audio/duck_audio/expression_sound.py` 的 REASON_ZH，以及 `voice_service.py` 播放出錯時的 reason。
- duckd：`localctl.py` 的 local_expression_sound、`voice_out.py` 的 expression_sound_wait（`send_failed: …` 是前綴）。
只讀原始碼（ast／正規式），不 import 那些套件。
"""
from __future__ import annotations

import ast
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]  # nous_duck/
PANEL = ROOT / "assembly_viewer/web/src/console/operate_panel.ts"
EXPR_SOUND = ROOT / "robot/audio/duck_audio/expression_sound.py"
VOICE_SERVICE = ROOT / "robot/audio/duck_audio/voice_service.py"
LOCALCTL = ROOT / "robot/duckd/duckd/localctl.py"
VOICE_OUT = ROOT / "robot/duckd/duckd/voice_out.py"


def panel_keys() -> set[str]:
    src = PANEL.read_text(encoding="utf-8")
    m = re.search(r"export const SOUND_REASON: Record<string, string> = \{(.*?)\n\};", src, re.S)
    assert m, "operate_panel.ts 找不到 SOUND_REASON"
    return set(re.findall(r"^\s*([a-z_]+):", m.group(1), re.M))


def reason_zh_keys() -> set[str]:
    tree = ast.parse(EXPR_SOUND.read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "REASON_ZH" for t in node.targets):
            return {k.value for k in node.value.keys}  # type: ignore[union-attr]
    raise AssertionError("expression_sound.py 找不到 REASON_ZH")


def function_source(path: Path, name: str) -> str:
    src = path.read_text(encoding="utf-8")
    for node in ast.walk(ast.parse(src)):
        if isinstance(node, ast.FunctionDef) and node.name == name:
            return ast.get_source_segment(src, node) or ""
    raise AssertionError(f"{path.name} 找不到 {name}()")


def literal_reasons(path: Path, func: str | None = None) -> set[str]:
    """`"reason": "xxx"`、`"reason": f"xxx: …"`、`reason="xxx"` 這幾種寫法的代碼（取冒號前的英文代碼）。
    給 func 時只看那個函式（同一個檔案裡別的指令也有 reason，例如 drive-turn 的 estop）。"""
    src = function_source(path, func) if func else path.read_text(encoding="utf-8")
    found = set(re.findall(r'"reason":\s*f?"([a-z_]+)', src))
    found |= set(re.findall(r'\breason="([a-z_]+)"', src))
    return found


def test_panel_covers_duck_voice_reason_zh():
    missing = reason_zh_keys() - panel_keys()
    assert not missing, f"REASON_ZH 有、頁面沒有：{sorted(missing)}"


def test_panel_covers_duck_voice_playback_errors():
    codes = literal_reasons(VOICE_SERVICE, "_play_expression") & {"speaker_not_found", "playback_error"}
    assert codes == {"speaker_not_found", "playback_error"}, "voice_service.py 播放出錯的代碼改名了，頁面要跟著改"
    assert codes <= panel_keys()


def test_panel_covers_duckd_codes():
    codes = literal_reasons(LOCALCTL, "local_expression_sound") | literal_reasons(VOICE_OUT, "expression_sound_wait")
    assert {"no_sound", "voice_relay_off", "no_reply", "send_failed"} <= codes, f"duckd 的代碼變了：{sorted(codes)}"
    missing = codes - panel_keys()
    assert not missing, f"duckd 有、頁面沒有：{sorted(missing)}"


def test_panel_keeps_console_only_codes():
    # 控制台自己的代碼：duckd 沒回 sound 欄位（舊版）、假 duckd
    assert {"duckd_no_sound", "mock"} <= panel_keys()


def test_send_failed_prefix_is_handled():
    src = PANEL.read_text(encoding="utf-8")
    assert "export function soundReasonText" in src and "send_failed" in src
