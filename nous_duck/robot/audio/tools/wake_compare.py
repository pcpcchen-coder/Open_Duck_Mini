#!/usr/bin/env python3
"""現場比較幾種喚醒設定：同一段麥克風聲音同時給每一種設定聽，人只要說一輪。

**會開麥克風**，在鴨子上跑之前要使用者當場同意。音訊只在記憶體裡經過引擎：不寫檔、不印、不送出；
輸出只有「哪一種設定、第幾秒、哪一句」與次數。不出聲、不碰舵機、不送喚醒事件，所以不會開始對話。

duck-voice 同時在聽的話，說喚醒詞會真的把鴨子叫醒；比較前先在設定頁關掉「常駐喚醒聆聽」，結束後開回來。

    python tools/wake_compare.py --label "1 m Hey" --seconds 45 --said 10
    python tools/wake_compare.py --label "只聊天" --seconds 300 --said 0

設定在 `config/wake_trial.json`。引擎、安靜判斷、每塊長度和 duck-voice 一樣。
"""

from __future__ import annotations

import argparse
import dataclasses
import json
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
#: 一塊（100 ms）處理超過這麼久就跟不上即時，結果不可信
SLOW_MS = 90.0


def load_variants(trial: Path, base: Path, preset: str) -> list[tuple[dict, WakeConfig]]:
    d = json.loads(trial.read_text(encoding="utf-8"))
    raw = json.loads(base.read_text(encoding="utf-8"))
    wanted = set(raw.get("presets", {}).get(preset, [preset]))
    out = []
    for v in d["variants"]:
        cfg = WakeConfig.load(base, only_group=preset, threshold_scale=v["threshold_scale"])
        threshold = round(cfg.keywords_threshold * v["threshold_scale"], 4)
        more = tuple({**e, "threshold": threshold} for e in d["extra_entries"] if e["group"] in wanted) if v["extra"] else ()
        out.append((v, dataclasses.replace(cfg, entries=cfg.entries + more, max_active_paths=int(v["max_active_paths"]))))
    if not out or len({v["id"] for v, _ in out}) != len(out):
        raise ValueError("沒有設定可以比較，或 id 重複")
    return out


class Compare:
    """把同一段聲音餵給每一種設定並計次。只留時間與次數，不留音訊。"""

    def __init__(self, engines: dict[str, WakeEngine], pool=None) -> None:
        self.engines, self.pool = engines, pool
        self.hits: dict[str, list[tuple[float, str]]] = {k: [] for k in engines}
        self.slow = self.chunks = 0
        self.max_ms = 0.0

    def feed(self, chunk: np.ndarray, quiet: bool) -> list[tuple[str, float, str]]:
        t0 = time.perf_counter()
        run = self.pool.map if self.pool is not None else map
        found = list(run(lambda e: e.accept(chunk, quiet=quiet), self.engines.values()))
        ms = (time.perf_counter() - t0) * 1000
        self.chunks += 1
        self.slow += ms > SLOW_MS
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

    def summary(self, label: str, said: int, seconds: float) -> dict:
        return {"label": label, "said": said, "seconds": round(seconds, 1), "hits": {k: len(v) for k, v in self.hits.items()},
                "groups": {k: {g: sum(x == g for _, x in v) for g in sorted({x for _, x in v})} for k, v in self.hits.items()},
                "max_chunk_ms": round(self.max_ms, 1), "slow_chunks": self.slow, "chunks": self.chunks,
                "reliable": self.chunks > 0 and self.slow <= self.chunks * 0.01}


def main() -> int:
    ap = argparse.ArgumentParser(description="現場比較幾種喚醒設定（會開麥克風；不存音訊、不出聲）")
    ap.add_argument("--label", required=True, help="這一段在測什麼，例如「1 m Hey」；不要寫人名")
    ap.add_argument("--seconds", type=float, default=45)
    ap.add_argument("--said", type=int, default=0, help="這一段預計說幾次；0＝不說喚醒詞，數誤觸發")
    ap.add_argument("--preset", default="YAZI_EN")
    ap.add_argument("--trial", type=Path, default=ROOT / "config" / "wake_trial.json")
    ap.add_argument("--config", type=Path, default=ROOT / "config" / "wake_keywords.json")
    ap.add_argument("--models-dir", type=Path, default=None)
    a = ap.parse_args()
    from duck_audio.capture import ArecordSource  # noqa: PLC0415
    from duck_audio.voice_service import EnergyVad  # noqa: PLC0415

    variants = load_variants(a.trial, a.config, a.preset)
    engines = {v["id"]: WakeEngine(cfg, build_spotter(cfg, a.models_dir)) for v, cfg in variants}
    for v, _ in variants:
        print(f"  {v['id']}：{v['label']}", flush=True)
    vad = EnergyVad()
    with ThreadPoolExecutor(len(engines)) as pool:
        cmp = Compare(engines, pool)
        src = ArecordSource()
        print(f"開始「{a.label}」，{a.seconds:g} 秒", flush=True)
        t0, block, speech = time.monotonic(), [], False
        try:
            while time.monotonic() - t0 < a.seconds:
                frame = src.read()[:, 0]
                speech = vad.update(frame)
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
