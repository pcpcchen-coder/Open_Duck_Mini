"""表情音效的試聽（ADR-0024 §2.5）：瀏覽器試聽拿得到 wav、「用鴨子喇叭播」照實轉達 duck-voice 的回覆。

duck-voice 用一個假的 UDP 回覆端代替（不會出聲）。
"""
import base64
import json
import socket
import threading
import wave
from io import BytesIO
from pathlib import Path

from duck_settings import schema
from duck_settings.sound_preview import SoundLibrary, preview_on_duck

SOUNDS = Path(__file__).resolve().parents[2] / "audio" / "sounds"


def test_library_serves_real_wav_with_level_gain():
    lib = SoundLibrary([SOUNDS])
    r = lib.get("quack_happy")
    assert r["zh"] == "開心兩聲鴨叫" and r["level"] == "medium" and r["level_gain_db"] == -6.0
    with wave.open(BytesIO(base64.b64decode(r["wav_b64"]))) as w:
        assert (w.getnchannels(), w.getframerate(), w.getsampwidth()) == (1, 24000, 2)
    for bad in ("../manifest", "nope", "", None, "x" * 50):
        try:
            lib.get(bad)
        except LookupError:
            continue
        raise AssertionError(bad)


def test_library_without_sound_files_says_so(tmp_path):
    try:
        SoundLibrary([tmp_path]).get("quack_happy")
    except LookupError as exc:
        assert "deploy_voice.sh" in str(exc)
    else:
        raise AssertionError


def fake_voice(reply):
    """回覆一次的假 duck-voice；回傳（位址, 收到的訊息清單）。reply=None 表示不回覆。"""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind(("127.0.0.1", 0))
    got = []

    def run():
        data, addr = s.recvfrom(4096)
        got.append(json.loads(data))
        if reply is not None:
            s.sendto(b"not json", addr)
            s.sendto(json.dumps({"v": 1, "kind": "sound_result", "sound": "other", "status": "played"}).encode(), addr)
            s.sendto(json.dumps({"v": 1, "kind": "sound_result", "sound": got[0]["sound"], **reply}).encode(), addr)
        s.close()

    threading.Thread(target=run, daemon=True).start()
    return s.getsockname(), got


def test_preview_on_duck_relays_reply():
    addr, got = fake_voice({"status": "played", "duration_s": 0.25, "gain": 0.3})
    r = preview_on_duck("quack_happy", addr, timeout=3)
    assert r == {"status": "played", "duration_s": 0.25, "gain": 0.3}
    assert got == [{"v": 1, "kind": "sound_preview", "sound": "quack_happy"}]
    addr, _ = fake_voice({"status": "refused", "reason": "conversation", "reason_zh": "對話中不播"})
    assert preview_on_duck("quack_happy", addr, timeout=3)["reason"] == "conversation"


def test_preview_on_duck_without_reply_is_not_success():
    addr, _ = fake_voice(None)
    r = preview_on_duck("quack_happy", addr, timeout=0.3)
    assert r["status"] == "no_reply" and "duck-voice" in r["reason_zh"]
    assert preview_on_duck("../x")["status"] == "refused"


def test_http_endpoints(served):
    c, app = served()
    app.sounds = SoundLibrary([SOUNDS])
    status, r = c.call("/api/sound?name=wink_click")
    assert status == 200 and r["ok"] and r["name"] == "wink_click" and r["wav_b64"]
    status, r = c.call("/api/sound?name=nope")
    assert status == 404 and not r["ok"] and "沒有這個音效" in r["error"]
    calls = []
    app.sound_on_duck = lambda name: calls.append(name) or {"status": "refused", "reason": "hard_mute", "reason_zh": "本機靜音開著"}
    status, r = c.call("/api/sound_preview", {"name": "wink_click"})
    assert status == 200 and r["result"]["reason"] == "hard_mute" and calls == ["wink_click"]
    # 寫入規則照舊：沒有設定頁的標頭就拒絕
    status, _ = c.call("/api/sound_preview", {"name": "wink_click"}, headers={"X-Duck-Settings": "0"})
    assert status == 403 and calls == ["wink_click"]


def test_expression_sound_settings():
    by = schema.BY_KEY
    assert by["features.expression_sounds"].default is False  # 預設關（ADR-0024 §2.5）
    assert by["features.expression_sounds"].consumer == "duck-voice"
    assert by["audio.expression_volume"].default == 0.3 and by["audio.expression_volume"].max == 1.0
    assert by["audio.expression_night_quiet"].default is True
    for k in ("audio.night_start", "audio.night_end"):
        assert by[k].writable and by[k].consumer == "duck-voice" and "表情音效" in by[k].description
    assert not by["audio.volume_cap_night"].writable  # 夜間上限還沒接


def test_page_has_sound_buttons_and_honest_note(served):
    c, _ = served()
    _, html = c.call("/", raw=True)
    text = html.decode("utf-8")
    assert "試聽（這台裝置）" in text and "用鴨子喇叭播" in text and "/api/sound_preview" in text
    assert "對話中" in text and "還沒有人在鴨子喇叭上聽過" in text
    # 試聽不看總開關、夜間也會播，要寫在按鈕旁；狀態類音效不能讓人以為低電量時鴨子會叫
    assert "夜間時段也會播" in text and "本機靜音" in text and "隔 1 秒" in text and "夾到提示音音量上限" in text
    assert "夜間也會播，本機靜音擋得住" in text and "鴨子低電量時不會叫" in text
