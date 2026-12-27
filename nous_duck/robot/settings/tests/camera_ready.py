"""把鏡頭分區的項目換成「已經有程式在讀」的樣子（**mock**：真的程式還沒接，見 schema 的鏡頭那一段）。

只給測試與無頭瀏覽器用。`python -m tests.camera_ready <資料夾> <埠>` 會開一個設定頁，
並用自己的行程編號當成鏡頭服務與 duckd 的回報（由外面寫 `applied/*.json`）。
"""
from __future__ import annotations

import json
import os
import sys
from dataclasses import replace
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from duck_settings import schema  # noqa: E402

READERS = {
    "camera.photo": dict(consumer=schema.CAMERA, also=(schema.DUCKD,)),
    "camera.photo_idle_s": dict(consumer=schema.CAMERA),
    "camera.photo_open_max_s": dict(consumer=schema.CAMERA),
    "camera.photo_per_talk": dict(consumer=schema.DUCKD),
}


def ready_settings() -> tuple:
    return tuple(replace(s, status="implemented", blocked_by="", **READERS[s.key]) if s.key in READERS else s for s in schema.SETTINGS)


def report(directory: Path, service: str, values: dict, **extra) -> None:
    path = Path(directory) / "applied" / f"{service}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"service": service, "pid": os.getpid(), "values": values, **extra}), encoding="utf-8")
    os.replace(tmp, path)


def main() -> None:
    from duck_settings.server import SettingsApp, serve
    from duck_settings.store import Store

    schema.SETTINGS = ready_settings()
    schema.BY_KEY = {s.key: s for s in schema.SETTINGS}
    directory = Path(sys.argv[1])
    app = SettingsApp(Store(directory), service_runner=lambda unit: "active", duckd_sockets=(), display_name="duck-sim（模擬，不是真的鴨子）")
    app.camera_live_path = directory / "camera-live.json"
    httpd = serve(app, "127.0.0.1", int(sys.argv[2]))
    print(os.getpid(), flush=True)
    httpd.serve_forever()


if __name__ == "__main__":
    main()
