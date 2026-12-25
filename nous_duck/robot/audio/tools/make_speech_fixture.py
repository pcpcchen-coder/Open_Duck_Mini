#!/usr/bin/env python3
"""產生**合成語音 fixture**（不是真人錄音）：變聲試聽（D6）與喚醒詞運算量測（D7）用。

語音由 MeloTTS zh_en（MIT，經 sherpa-onnx 執行）在開發機上合成，只有一個合成聲音。
句子不含任何人名、房間名或家裡的資訊。產生的 wav 進版控，檔名與 `fixtures/manifest.json` 都標明是合成的。

因為只有一個合成聲音、沒有麥克風、沒有房間聲學，這些檔案**不能**用來宣稱喚醒率或誤喚醒率。

    python tools/fetch_models.py tts-melo
    python tools/make_speech_fixture.py
    python tools/make_speech_fixture.py --only stop   # 只產生停止句的（ADR-0032 §4.1），其他檔案與 manifest 項目不動
    python tools/make_speech_fixture.py --only call   # 只產生叫人起床的（ADR-0035）：佔位的「起床了」、回答與對照句
"""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from duck_audio.wavio import resample, write_wav  # noqa: E402

MELO = ROOT / "models" / "vits-melo-tts-zh_en"
OUT = ROOT / "fixtures"

#: 變聲試聽用的句子（24 kHz：與即時語音模型常見的輸出取樣率相同）
VOICE = {"speech_zh": "你好，我是鴨子。今天天氣很好，我們一起去客廳看看吧。"}

#: 喚醒詞候選（**使用者還沒決定喚醒詞**；這些只是拿來量運算量的例子）
KEYWORDS = {
    "hei_yazi": "嘿鴨子",
    "hey_duck": "Hey Duck",
    "xiaoya_xiaoya": "小鴨小鴨",
}
#: 不含喚醒詞的句子（含幾句發音接近的，用來看會不會亂觸發；樣本太少，不能算誤喚醒率）
NEGATIVES = {
    "neg_weather": "今天天氣很好，我們去散步吧。",
    "neg_black_shoes": "黑色的鞋子放在架子上。",
    "neg_duck_pond": "鴨子在池塘裡游泳。",
    "neg_hey_doug": "Hey Doug, the dock is over there.",
    "neg_time": "現在幾點了？",
}
SPEEDS = (0.9, 1.0, 1.15)
#: 停止句（ADR-0032 §4.1，`config/stop_phrases.json`）：一律以「鴨子」開頭
STOP_PHRASES = {
    "stop_yazi_ting": "鴨子，停。",
    "stop_yazi_tingxialai": "鴨子，停下來。",
}
#: 停止句的對照：有「鴨子」或「停」但不是停止句（樣本太少，不能算誤觸率）
STOP_NEGATIVES = {
    "negstop_yazi_tinghua": "鴨子很聽話。",
    "negstop_tingche": "停車場在前面。",
}
#: 本機「起床了」的**佔位檔**（ADR-0035 §7）：合成聲音，不是 Nous 的聲音，不是正式音檔
CALL_CLIP = {"call_qichuangle": "起床了。"}
#: 叫人起床的回答（`config/call_answers.json`）
CALL_ANSWERS = {
    "answer_qilaile": "起來了。",
    "answer_zhidaole": "知道了。",
}
#: 回答的對照：鴨子自己說的那句、發音或意思接近但不算回答的（樣本太少，不能算誤觸率）
CALL_NEGATIVES = {
    "neganswer_qichuangle": "起床了。",
    "neganswer_buzhidao": "我不知道。",
    "neganswer_zaiwufenzhong": "再五分鐘。",
    "neganswer_chifanle": "吃飯了。",
}
#: 任務途中的短句「我繼續走了」：佔位檔，和 16 kHz 的停止句對照（鴨子自己說的不能觸發停止句）
SAY_CLIP = {"mission_resume": "我繼續走了。"}
ONLY = {"say": ("say_clip", "say_negative"), "stop": ("stop_phrase", "stop_negative"), "call": ("call_clip", "call_answer", "call_negative")}


def trim(x: np.ndarray, rate: int, pad_s: float = 0.05) -> np.ndarray:
    """去掉頭尾的靜音（留 pad_s），讓「關鍵詞結束時間」＝檔案結尾前 pad_s。"""
    thr = 0.02 * float(np.max(np.abs(x)))
    idx = np.nonzero(np.abs(x) > thr)[0]
    pad = int(pad_s * rate)
    return x[max(0, idx[0] - pad) : idx[-1] + pad]


def main() -> int:
    import sherpa_onnx

    only = sys.argv[2] if len(sys.argv) == 3 and sys.argv[1] == "--only" and sys.argv[2] in ONLY else None
    if sys.argv[1:] and only is None:
        print(f"用法：make_speech_fixture.py [--only {'|'.join(ONLY)}]", file=sys.stderr)
        return 2

    if not (MELO / "model.onnx").exists():
        print("找不到 MeloTTS；先執行 tools/fetch_models.py tts-melo", file=sys.stderr)
        return 1
    cfg = sherpa_onnx.OfflineTtsConfig(
        model=sherpa_onnx.OfflineTtsModelConfig(
            vits=sherpa_onnx.OfflineTtsVitsModelConfig(model=str(MELO / "model.onnx"), lexicon=str(MELO / "lexicon.txt"), tokens=str(MELO / "tokens.txt")),
            num_threads=4,
        ),
        rule_fsts=f"{MELO / 'date.fst'},{MELO / 'number.fst'}",
    )
    tts = sherpa_onnx.OfflineTts(cfg)
    OUT.mkdir(exist_ok=True)
    (OUT / "kws").mkdir(exist_ok=True)
    entries = []

    def synth(text: str, speed: float, rate_out: int, path: Path, role: str, key: str) -> None:
        a = tts.generate(text, sid=0, speed=speed)
        x = trim(np.asarray(a.samples, dtype=np.float32), a.sample_rate)
        x = resample(x, a.sample_rate, rate_out)
        x = 0.5 * x / float(np.max(np.abs(x)))
        write_wav(path, x, rate_out)
        entries.append(
            {
                "file": str(path.relative_to(OUT)),
                "role": role,
                "key": key,
                "text": text,
                "speed": speed,
                "rate_hz": rate_out,
                "duration_s": round(len(x) / rate_out, 3),
                "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            }
        )

    if only:  # 保留舊的項目，只換這一類
        old = json.loads((OUT / "manifest.json").read_text(encoding="utf-8"))["files"]
        entries.extend(e for e in old if e["role"] not in ONLY[only])
    else:
        for key, text in VOICE.items():
            synth(text, 1.0, 24000, OUT / f"{key}_synthetic_fixture.wav", "voice", key)
        for key, text in KEYWORDS.items():
            for sp in SPEEDS:
                synth(text, sp, 16000, OUT / "kws" / f"{key}_x{sp:.2f}_synthetic.wav", "keyword", key)
        for key, text in NEGATIVES.items():
            synth(text, 1.0, 16000, OUT / "kws" / f"{key}_synthetic.wav", "negative", key)
    if only in (None, "stop"):
        for key, text in STOP_PHRASES.items():
            for sp in SPEEDS:
                synth(text, sp, 16000, OUT / "kws" / f"{key}_x{sp:.2f}_synthetic.wav", "stop_phrase", key)
        for key, text in STOP_NEGATIVES.items():
            synth(text, 1.0, 16000, OUT / "kws" / f"{key}_synthetic.wav", "stop_negative", key)
    if only in (None, "call"):
        for key, text in CALL_CLIP.items():
            synth(text, 1.0, 24000, OUT / f"{key}_synthetic_fixture.wav", "call_clip", key)
        for key, text in CALL_ANSWERS.items():
            for sp in SPEEDS:
                synth(text, sp, 16000, OUT / "kws" / f"{key}_x{sp:.2f}_synthetic.wav", "call_answer", key)
        for key, text in CALL_NEGATIVES.items():
            synth(text, 1.0, 16000, OUT / "kws" / f"{key}_synthetic.wav", "call_negative", key)
    if only in (None, "say"):
        for key, text in SAY_CLIP.items():
            synth(text, 1.0, 24000, OUT / f"{key}_synthetic_fixture.wav", "say_clip", key)
            for sp in SPEEDS:
                synth(text, sp, 16000, OUT / "kws" / f"negsay_{key}_x{sp:.2f}_synthetic.wav", "say_negative", key)
    manifest = {
        "comment": "合成語音 fixture（MeloTTS zh_en，MIT；經 sherpa-onnx 合成）。不是真人錄音，不含任何人名或家裡的資訊。只有一個合成聲音：不能用來宣稱喚醒率。",
        "synthetic": True,
        "generator": "python tools/make_speech_fixture.py",
        "tts_model": "vits-melo-tts-zh_en（sherpa-onnx tts-models；MeloTTS，MIT）",
        "files": entries,
    }
    (OUT / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    mocks = {
        "comment": "合成佔位檔的內容雜湊（tools/make_speech_fixture.py 產生，不要手改）。改了檔名也認得出來；重新編碼過就認不出來。",
        "sha256": sorted(e["sha256"] for e in entries if e["role"] in ("call_clip", "say_clip")),
    }
    (OUT.parent / "config" / "mock_clips.json").write_text(json.dumps(mocks, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    total = sum((OUT / e["file"]).stat().st_size for e in entries)
    print(f"產生 {len(entries)} 個檔案，共 {total / 1024:.0f} KB → {OUT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
