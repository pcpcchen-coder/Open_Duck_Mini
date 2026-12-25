#!/usr/bin/env python3
"""把 Nous 的充電座插座監看設定好（ADR-0033）。**由使用者自己在 Mac 上執行**，不重啟任何程式。

做三件事：
1. 用中控的權杖查設備清單，找出指定名稱的那一顆插座，確認它讀得到功率。
2. 把設備 ID 寫進 Nous 設定目錄的 `duck/dock-plug.json`（保留裡面其他設定）。
3. 在 Nous 的 `.env` 補上 `SMARTHOME_URL`、`SMARTHOME_TOKEN`、`NOUS_DUCK_DOCK_PLUG=on`（保留其他行）。

- 對中控只送一個 `GET /devices`：不開關插座、不改中控的設定。
- 不印權杖與設備 ID。家裡的設備名稱、路徑用參數給，不寫在這裡（這個 repo 是公開的）。
- 設了 `SMARTHOME_*` 之後，那個 Nous 也能用語音控制家電（使用者 2026-12-24 選的）。
- 已經有不同的值時不覆蓋，直接停下；確定要換再加 `--replace`。

用法：
    python3 nous_duck/tools/enable_dock_plug.py --name <插座名稱> --token-file <中控權杖檔> --nous-dir <Nous 的 prototype/ambient-shell>
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path


class Stop(Exception):
    """設定沒有完成的原因（給人看，不含權杖與設備 ID）。"""


def fetch_devices(hub: str, token: str) -> list[dict]:
    if urllib.parse.urlsplit(hub).hostname not in ("127.0.0.1", "localhost", "::1"):
        raise Stop("中控網址要是這台 Mac（127.0.0.1），權杖不送到別的機器")
    req = urllib.request.Request(f"{hub}/api/v1/devices", headers={"Authorization": f"Bearer {token}"})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=12) as r:
            items = json.load(r).get("items")
    except urllib.error.HTTPError as exc:
        raise Stop(f"中控回 HTTP {exc.code}（401 是權杖不對）") from None
    except (OSError, ValueError, AttributeError) as exc:
        raise Stop(f"連不上中控或看不懂回覆：{type(exc).__name__}") from None
    return items if isinstance(items, list) else []


def find_plug(devices: list[dict], name: str) -> tuple[str, float]:
    """名稱唯一、讀得到功率（W）的那一台 → (設備 ID, 現在幾 W)。"""
    hits = [d for d in devices if d.get("name") == name]
    if len(hits) != 1:
        raise Stop(f"叫這個名稱的設備有 {len(hits)} 台，要剛好 1 台")
    metrics = (hits[0].get("telemetry") or {}).get("metrics") or []
    watts = next((m.get("value") for m in metrics if m.get("key") == "power_usage" and m.get("unit") == "W"), None)
    if isinstance(watts, bool) or not isinstance(watts, (int, float)):
        raise Stop("這台設備讀不到功率，不能拿來判斷充電")
    device_id = str(hits[0].get("id") or "")
    if not re.fullmatch(r"(?!\.+$)[A-Za-z0-9_.:-]{1,128}", device_id):  # 和 Nous 的 isPlugDeviceId 相同
        raise Stop("設備 ID 的格式不對")
    return device_id, float(watts)


def merged_env(text: str, values: dict[str, str], replace: bool) -> str:
    """補上或（replace）換掉指定的幾行，其他一字不動。"""
    lines = text.splitlines()
    for key, value in values.items():
        at = [i for i, line in enumerate(lines) if re.match(rf"\s*(export\s+)?{key}\s*=", line)]
        old = {lines[i].split("=", 1)[1].strip().strip("\"'") for i in at}
        if old and old != {value}:
            if not replace:
                raise Stop(f".env 裡已經有不同的 {key}，沒有改動；確定要換再加 --replace")
        elif old:
            continue
        lines = [line for i, line in enumerate(lines) if i not in at] + [f"{key}={value}"]
    return "\n".join(lines) + "\n"


def merged_config(text: str | None, device_id: str, replace: bool) -> str:
    try:
        doc = {} if text is None else json.loads(text)
    except ValueError:
        raise Stop("dock-plug.json 不是合法的 JSON，沒有改動") from None
    if not isinstance(doc, dict):
        raise Stop("dock-plug.json 的內容不是物件，沒有改動")
    if doc.get("device_id") not in (None, "", device_id) and not replace:
        raise Stop("dock-plug.json 已經設了別的設備，沒有改動；確定要換再加 --replace")
    return json.dumps({**doc, "device_id": device_id}, ensure_ascii=False, indent=2) + "\n"


def write_private(path: Path, text: str) -> None:
    """只有自己能讀；先寫暫存檔再換上，中途失敗不會留下半個檔案。"""
    path = path.resolve()  # 是連結的話，換掉的是真的那個檔案
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")  # mkstemp 就是 0600
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp, path)
    except BaseException:
        os.unlink(tmp)
        raise


def read(path: Path) -> str | None:
    return path.read_text(encoding="utf-8") if path.exists() else None


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="設定 Nous 的充電座插座監看（不重啟、不碰插座開關）")
    p.add_argument("--name", required=True, help="插座在中控裡的名稱")
    p.add_argument("--token-file", type=Path, required=True, help="中控權杖的檔案（只讀，不印出來）")
    p.add_argument("--nous-dir", type=Path, required=True, help="要設定的 Nous：prototype/ambient-shell 資料夾")
    p.add_argument("--config-dir", type=Path, default=Path.home() / ".config" / "nous-duck-dev", help="那個 Nous 的設定目錄")
    p.add_argument("--hub", default="http://127.0.0.1:8788", help="中控網址")
    p.add_argument("--replace", action="store_true", help="已經有不同的值時換掉")
    a = p.parse_args(argv)
    try:
        if not (a.nous_dir / "package.json").exists() or not a.config_dir.is_dir():
            raise Stop("找不到 Nous 的程式資料夾或設定目錄")
        token = a.token_file.read_text(encoding="utf-8").strip()
        if not re.fullmatch(r"[A-Za-z0-9._~+/=-]+", token):
            raise Stop("權杖檔是空的，或有不能放進 .env 的字")
        hub = a.hub.rstrip("/")
        device_id, watts = find_plug(fetch_devices(hub, token), a.name)
        env, conf = a.nous_dir / ".env", a.config_dir / "duck" / "dock-plug.json"
        # 兩份都先算好再寫：有一份不能改就兩份都不動
        new_env = merged_env(read(env) or "", {"SMARTHOME_URL": hub, "SMARTHOME_TOKEN": token, "NOUS_DUCK_DOCK_PLUG": "on"}, a.replace)
        new_conf = merged_config(read(conf), device_id, a.replace)
        write_private(conf, new_conf)
        write_private(env, new_env)
    except (Stop, OSError) as exc:
        print(f"沒有完成：{exc}", file=sys.stderr)
        return 1
    print(f"設定好了：找到插座，現在 {watts:.1f} W。Nous 重新啟動之後才會生效。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
