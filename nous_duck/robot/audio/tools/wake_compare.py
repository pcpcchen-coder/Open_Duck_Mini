#!/usr/bin/env python3
"""現場比較幾種喚醒設定：同一段麥克風聲音同時給每一種設定聽，人只要說一輪。

**會開麥克風**，在鴨子上跑之前要使用者當場同意。音訊只在記憶體裡經過引擎：不寫檔、不印、不送出；
輸出只有「哪一種設定、第幾秒、哪一句」、次數，以及每次有人聲時的音量（dB）。不出聲、不碰舵機、不送喚醒事件，所以不會開始對話。

麥克風預設開共用裝置 `duck_mic`（dsnoop，和 duck-voice、Chromium 同時讀），ALSA 設定檔沒指定就用這個資料夾的
`alsa/duck-audio.conf`。開始時會印出實際開的裝置。在鴨子上放在自己的資料夾，不動 duck-voice 的程式；
安裝與執行的完整指令在 `docs/validation/wake-word-diagnosis-2026-12-26.md` §4。

duck-voice 同時在聽的話，說喚醒詞會真的把鴨子叫醒；比較前先在設定頁「功能開關」關掉「喚醒詞」，
結束後開回來。不要關隱私區的「常駐喚醒聆聽」：那個在設定頁只能關、不能開。

    python tools/wake_compare.py --label "1 m Hey" --seconds 45 --said 10
    python tools/wake_compare.py --label "只聊天" --seconds 300 --said 0

怎麼看原因（`voices` 是聽到幾段人聲）：

- `voices` 比說的次數少很多：聲音沒進來或太小聲，看 `level_db`、`above_noise_db`。
- 有人聲、`loose` 有中而 `now` 沒中：是引擎設定太窄。
- 有人聲、連 `loose` 都沒中（`voices_missed_by_all`）：念法對不上，或聲音品質不好；`raw`（ch1）有中就是 ch0 的處理有問題。
  反過來不成立：ch1 沒有回音消除、安靜時比 ch0 小約 20 dB，`raw` 沒中可能只是太小聲。
- 這裡的 `now` 有中、duck-voice 同一時間沒反應：duck-voice 正在不偵測的時段，或沒用到設定頁的值。

設定在 `config/wake_trial.json`。引擎、安靜判斷、每塊長度和 duck-voice 一樣。
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from duck_audio.kws import WakeConfig, WakeEngine, build_spotter  # noqa: E402

CHUNK_FRAMES = 5  # 5 × 20 ms，和 duck-voice 一樣
#: 同一種設定在這麼短的時間內重複回報，算同一次
SAME_CALL_S = 1.5
#: 落後麥克風超過這麼久就可能漏掉聲音，結果不可信。arecord 與管線合計約能存 1 秒，留一半餘裕。
#: 不看單一塊的時間：引擎是一陣一陣算的，偶爾一塊超過 100 ms 不會漏音。
LATE_LIMIT_MS = 500.0
RATE = 16000
#: 人聲中間停頓不超過這麼久算同一段；短於 VOICE_MIN_S 的不算（敲擊聲、椅子聲）
VOICE_GAP_S, VOICE_MIN_S = 0.5, 0.3
#: 引擎通常在說完後 1 秒內回報
REPORT_WAIT_S = 1.2
FRAME_S = 0.02


def load_variants(trial: Path, base: Path, preset: str, now_scale: float | None = None) -> list[tuple[dict, WakeConfig]]:
    d = json.loads(trial.read_text(encoding="utf-8"))
    raw = json.loads(base.read_text(encoding="utf-8"))
    wanted = set(raw.get("presets", {}).get(preset, [preset]))
    out = []
    for v in d["variants"]:
        if v["id"] == "now" and now_scale is not None:
            v = {**v, "threshold_scale": now_scale}
        cfg = WakeConfig.load(base, only_group=preset, threshold_scale=v["threshold_scale"])
        threshold = round(cfg.keywords_threshold * v["threshold_scale"], 4)
        more = tuple({**e, "threshold": threshold} for e in d["extra_entries"] if e["group"] in wanted) if v["extra"] else ()
        keep = v.get("only_entries")
        entries = tuple(e for e in cfg.entries if keep is None or e["id"] in keep) + more
        out.append((v, dataclasses.replace(cfg, entries=entries, max_active_paths=int(v["max_active_paths"]),
                                            keywords_score=float(v.get("keywords_score", cfg.keywords_score)))))
    if not out or len({v["id"] for v, _ in out}) != len(out):
        raise ValueError("沒有設定可以比較，或 id 重複")
    return out


def db(rms: float) -> float:
    return round(20 * float(np.log10(max(rms, 1e-6))), 1)


class Voices:
    """把連續的人聲框併成一段一段。每段只留起訖時間與音量，不留音訊。"""

    def __init__(self) -> None:
        self.t = 0.0
        self.done: list[dict] = []
        self._now: dict | None = None

    def frame(self, rms: float, floor: float, speech: bool) -> None:
        self.t += FRAME_S
        if speech:
            if self._now is None:
                self._now = {"start": self.t, "end": self.t, "peak": 0.0, "floor": floor}
            self._now["end"] = self.t
            self._now["peak"] = max(self._now["peak"], rms)
        elif self._now is not None and self.t - self._now["end"] > VOICE_GAP_S:
            self.close()

    def close(self) -> None:
        v, self._now = self._now, None
        if v is not None and v["end"] - v["start"] >= VOICE_MIN_S:
            self.done.append(v)


def shared_mic_env(env) -> None:
    """手動用 ssh 跑時沒有 duck-voice 服務單元的環境變數，補上共用麥克風的 ALSA 設定。"""
    env.setdefault("ALSA_CONFIG_PATH", f"/usr/share/alsa/alsa.conf:{ROOT / 'alsa' / 'duck-audio.conf'}")


class Compare:
    """把同一段聲音餵給每一種設定並計次。只留時間與次數，不留音訊。"""

    def __init__(self, engines: dict[str, WakeEngine], pool=None, channels: dict[str, int] | None = None, clock=time.monotonic) -> None:
        self.engines, self.pool, self.voices, self.clock = engines, pool, Voices(), clock
        self.channels = [(channels or {}).get(k, 0) for k in engines]
        self.hits: dict[str, list[tuple[float, str]]] = {k: [] for k in engines}
        self.chunks = self.samples = 0
        self.max_ms = self.busy_ms = self.late_ms = 0.0
        self._offset: float | None = None

    def feed(self, chunk: np.ndarray, quiet: bool) -> list[tuple[str, float, str]]:
        t0 = self.clock()
        # 收到的時刻減掉聲音的長度：固定不變就是跟得上，變大就是落後（漏掉的聲音也會讓它變大，而且不會再變小）
        self.samples += len(chunk)
        offset = t0 - self.samples / RATE
        self._offset = offset if self._offset is None else min(self._offset, offset)
        self.late_ms = max(self.late_ms, (offset - self._offset) * 1000)
        run = self.pool.map if self.pool is not None else map
        found = list(run(lambda e, ch: e.accept(chunk[:, ch], quiet=quiet), self.engines.values(), self.channels))
        ms = (self.clock() - t0) * 1000
        self.chunks += 1
        self.busy_ms += ms
        self.max_ms = max(self.max_ms, ms)
        new = []
        for (k, engine), events in zip(self.engines.items(), found):
            for ev in events:
                if self.hits[k] and ev.t_stream_s - self.hits[k][-1][0] < SAME_CALL_S:
                    continue
                hit = (round(ev.t_stream_s, 1), engine.group_of(ev.keyword_id))
                self.hits[k].append(hit)
                new.append((k, *hit))
        return new

    def heard(self) -> dict:
        self.voices.close()
        vs = self.voices.done
        times = [t for v in self.hits.values() for t, _ in v]
        missed = [v for v in vs if not any(v["start"] <= t <= v["end"] + REPORT_WAIT_S for t in times)]
        mid = lambda xs: round(float(np.median(xs)), 1) if xs else None  # noqa: E731
        return {"voices": len(vs), "voices_missed_by_all": len(missed), "level_db": mid([db(v["peak"]) for v in vs]),
                "above_noise_db": mid([db(v["peak"]) - db(v["floor"]) for v in vs])}

    def summary(self, label: str, said: int, seconds: float) -> dict:
        return {"label": label, "said": said, "seconds": round(seconds, 1), "hits": {k: len(v) for k, v in self.hits.items()},
                "groups": {k: {g: sum(x == g for _, x in v) for g in sorted({x for _, x in v})} for k, v in self.hits.items()},
                "max_chunk_ms": round(self.max_ms, 1), "mean_chunk_ms": round(self.busy_ms / max(self.chunks, 1), 1),
                "late_ms": round(self.late_ms), "chunks": self.chunks,
                **self.heard(),
                "reliable": self.chunks > 0 and self.late_ms <= LATE_LIMIT_MS}


def main() -> int:
    ap = argparse.ArgumentParser(description="現場比較幾種喚醒設定（會開麥克風；不存音訊、不出聲）")
    ap.add_argument("--label", required=True, help="這一段在測什麼，例如「1 m Hey」；不要寫人名")
    ap.add_argument("--seconds", type=float, default=45)
    ap.add_argument("--said", type=int, default=0, help="這一段預計說幾次；0＝不說喚醒詞，數誤觸發")
    ap.add_argument("--now-scale", type=float, default=None, help="設定頁現在的喚醒門檻倍數；給了才是真的「現在的設定」")
    ap.add_argument("--device", default=os.environ.get("DUCK_MIC_DEVICE", "duck_mic"), help="ALSA 收音裝置；預設是共用的 duck_mic")
    ap.add_argument("--only", nargs="*", default=None, help="只比這幾種（例如 now before more）；跟不上即時的時候用")
    ap.add_argument("--preset", default="YAZI_EN")
    ap.add_argument("--trial", type=Path, default=ROOT / "config" / "wake_trial.json")
    ap.add_argument("--config", type=Path, default=ROOT / "config" / "wake_keywords.json")
    ap.add_argument("--models-dir", type=Path, default=None)
    a = ap.parse_args()
    from duck_audio.capture import ArecordSource  # noqa: PLC0415
    from duck_audio.voice_service import EnergyVad  # noqa: PLC0415

    variants = [x for x in load_variants(a.trial, a.config, a.preset, a.now_scale) if not a.only or x[0]["id"] in a.only]
    if not variants:
        ap.error("--only 沒有對到任何一種設定")
    engines = {v["id"]: WakeEngine(cfg, build_spotter(cfg, a.models_dir)) for v, cfg in variants}
    for v, _ in variants:
        print(f"  {v['id']}：{v['label']}，倍數 {v['threshold_scale']}", flush=True)
    vad = EnergyVad()
    with ThreadPoolExecutor(len(engines)) as pool:
        cmp = Compare(engines, pool, {v["id"]: v.get("channel", 0) for v, _ in variants})
        shared_mic_env(os.environ)
        src = ArecordSource(a.device)
        print(f"麥克風：{a.device}（ALSA 設定 {os.environ['ALSA_CONFIG_PATH']}）", flush=True)
        print(f"開始「{a.label}」，{a.seconds:g} 秒", flush=True)
        t0, block, speech = time.monotonic(), [], False
        try:
            while time.monotonic() - t0 < a.seconds:
                frame = src.read()
                ch0 = frame[:, 0]
                speech = vad.update(ch0)
                cmp.voices.frame(float(np.sqrt(np.mean(ch0 * ch0))), vad.floor, speech)
                block.append(frame)
                if len(block) == CHUNK_FRAMES:
                    for k, t, g in cmp.feed(np.concatenate(block), quiet=not speech):
                        print(f"  {t:6.1f} s  {k:<5} {g}", flush=True)
                    block.clear()
        except KeyboardInterrupt:
            pass
        finally:
            src.close()
    print(json.dumps(cmp.summary(a.label, a.said, time.monotonic() - t0), ensure_ascii=False), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
