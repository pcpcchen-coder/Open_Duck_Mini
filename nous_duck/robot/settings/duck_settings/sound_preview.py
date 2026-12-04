"""表情音效的試聽（ADR-0024 §2.5）。

- 「在這台裝置試聽」：把 `robot/audio/sounds/` 的 wav 交給瀏覽器（JSON 包 base64），在手機或電腦上播；**不經過鴨子**。
- 「用鴨子喇叭播」：送 UDP 給 `duck-voice`（127.0.0.1:8794，`kind: "sound_preview"`），等它播完回覆（最多 4 秒）。
  播不播由 `duck-voice` 的規則決定（本機靜音、對話中、喇叭正在播就不播），這裡只轉達它的回覆；沒有回覆就照實說。

音效檔的位置：repo 裡是 `robot/audio/sounds/`；Pi 上是 `deploy_voice.sh` 放的 `~/duck/voice/sounds/`。都找不到就照實回報。
"""
from __future__ import annotations

import base64
import json
import re
import socket
import threading
import time
from pathlib import Path

VOICE_CONTROL = ("127.0.0.1", 8794)
REPLY_TIMEOUT_S = 4.0  # 最長的音效 0.95 秒＋開喇叭；超過就當作沒有回應
NAME_RE = re.compile(r"[a-z_]{1,40}")


def _candidates() -> list[Path]:
    here = Path(__file__).resolve()
    return [here.parents[2] / "audio" / "sounds", Path.home() / "duck" / "voice" / "sounds"]


class SoundLibrary:
    def __init__(self, dirs: list[Path] | None = None) -> None:
        self.dirs = dirs if dirs is not None else _candidates()
        self._lock = threading.Lock()
        self._manifest: tuple[Path, dict] | None = None

    def _load(self) -> tuple[Path, dict] | None:
        with self._lock:
            if self._manifest is None:
                for d in self.dirs:
                    f = d / "manifest.json"
                    if f.is_file():
                        try:
                            self._manifest = (d, json.loads(f.read_text(encoding="utf-8")))
                            break
                        except (OSError, ValueError):
                            continue
            return self._manifest

    def get(self, name: object) -> dict:
        """一個音效給瀏覽器播：名稱、中文、等級增益、wav（base64）。找不到丟 LookupError（訊息給人看）。"""
        found = self._load()
        if found is None:
            raise LookupError("設定頁找不到音效檔（robot/audio/sounds 或 ~/duck/voice/sounds）；要先部署語音服務（deploy_voice.sh）")
        d, m = found
        entry = next((e for e in m.get("sounds", []) if e.get("name") == name), None)
        if entry is None or not isinstance(name, str) or not NAME_RE.fullmatch(name):
            raise LookupError(f"沒有這個音效：{name}")
        data = (d / entry["file"]).read_bytes()
        return {
            "name": name, "zh": entry.get("zh", ""), "level": entry.get("level", ""),
            "level_gain_db": float(m.get("level_gain_db", {}).get(entry.get("level"), 0.0)),
            "duration_s": entry.get("duration_s"), "listened": bool(m.get("listened", False)),
            "wav_b64": base64.b64encode(data).decode("ascii"),
        }


def preview_on_duck(name: object, addr: tuple[str, int] = VOICE_CONTROL, timeout: float = REPLY_TIMEOUT_S) -> dict:
    """請 `duck-voice` 用鴨子喇叭播一次。回傳 {status, reason, reason_zh, duration_s?}；`status` 是 duck-voice 的回覆
    （`played`／`refused`／`error`），或 `no_reply`（沒回應：duck-voice 沒在跑、還是舊版，或還在播）。"""
    if not isinstance(name, str) or not NAME_RE.fullmatch(name):
        return {"status": "refused", "reason": "unknown_sound", "reason_zh": f"沒有這個音效：{name}"}
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.bind(("127.0.0.1", 0))
        sock.sendto(json.dumps({"v": 1, "kind": "sound_preview", "sound": name}).encode(), addr)
        end = time.monotonic() + timeout
        while True:
            left = end - time.monotonic()
            if left <= 0:
                break
            sock.settimeout(left)
            try:
                data, _ = sock.recvfrom(4096)
            except socket.timeout:
                break
            except ConnectionRefusedError:  # 有些系統會把 ICMP 埠不通回報成這個
                break
            try:
                m = json.loads(data)
            except ValueError:
                continue
            if isinstance(m, dict) and m.get("kind") == "sound_result" and m.get("sound") == name:
                keep = ("status", "reason", "reason_zh", "duration_s", "gain")
                return {k: m[k] for k in keep if k in m}
    except OSError as exc:
        return {"status": "no_reply", "reason": "send_failed", "reason_zh": f"送不出去：{exc}"}
    finally:
        sock.close()
    return {"status": "no_reply", "reason": "timeout",
            "reason_zh": f"{timeout:.0f} 秒內語音服務（duck-voice）沒有回覆：可能沒在跑，或還是沒有表情音效的舊版"}
