"""用說的改設定（ADR-0021）：duckd 這一端。

規則、說法表與改值都在 E 線的 `duck_settings.voice`（同一份程式）；這裡只做 duckd 的部分：

- `VoicePhrases`：讀說法表（`voice.json`，和 `moves.json` 互相檢查不重複），每秒看一次檔案有沒有變；
  給 `hello.voice_settings`／`hello.voice_expressions`。
- `change`：Nous 的 `settings_change` → `duck_settings.voice.change`，來源固定是 `duck_link`，寫進 `changes.jsonl`。
- `read`：`settings_get` → 目前的值與「有沒有生效」（照各服務自己回報的，和設定頁同一套判斷）。

`duck_settings` 匯入不了、或沒有 `--settings-dir` 時：hello 不帶這兩個欄位，兩個指令回 `unsupported`。
"""
from __future__ import annotations

import logging
from pathlib import Path

from ._paths import ensure_sibling_packages

log = logging.getLogger("duckd.voice")

ensure_sibling_packages()
try:
    from duck_settings import moves as _mv  # noqa: E402
    from duck_settings import voice as _vc  # noqa: E402
    from duck_settings.store import Store as _Store  # noqa: E402
except Exception as exc:  # noqa: BLE001  部署時沒有新版 duck_settings：照常啟動，只是不能用說的改設定
    _vc = None
    _IMPORT_ERROR = f"duck_settings.voice 匯入不了：{exc}"
else:
    _IMPORT_ERROR = None

#: Nous 改完要等多久再 settings_get 回讀（live 的設定約 1 秒內套用）
CHECK_AFTER_S = 2


class VoiceReject(Exception):
    def __init__(self, reason: str, detail: str):
        super().__init__(detail)
        self.reason, self.detail = reason, detail


class VoicePhrases:
    def __init__(self, directory: Path | None):
        self.directory = Path(directory) if directory else None
        self.view = None
        self.problems: tuple[str, ...] = ()
        self._sig = None
        self.store = None
        self.changes = 0
        if _vc is None:
            self.problems = (_IMPORT_ERROR,)
        elif self.directory is None:
            self.problems = ("duckd 沒有帶 --settings-dir：不能用說的改設定",)
        else:
            self.store = _Store(self.directory)
        self.poll(force=True)

    @property
    def available(self) -> bool:
        return self.view is not None

    @property
    def revision(self):
        return self.view.revision if self.view is not None else None

    def _stat(self):
        out = []
        for name in (_vc.VOICE_FILE, _mv.MOVES_FILE):
            try:
                st = (self.directory / name).stat()
                out.append((st.st_mtime_ns, st.st_size))
            except OSError:
                out.append(None)
        return tuple(out)

    def _reserved(self) -> dict[str, str]:
        view = _mv.load_moves(self.directory)
        return {_mv.phrase_key(p): f"語音動作「{m['label']}」" for m in view.moves for p in m["phrases"]}

    def poll(self, force: bool = False) -> bool:
        """說法表或動作表變了就重讀。有重讀回 True。"""
        if _vc is None or self.directory is None:
            return False
        sig = self._stat()
        if not force and sig == self._sig:
            return False
        self._sig = sig
        self.view = _vc.load_voice(self.directory, self._reserved())
        self.problems = tuple(self.view.problems)
        for p in self.problems:
            log.warning("語音辨識詞：%s", p)
        return True

    def public_settings(self) -> list[dict]:
        return self.view.public_settings() if self.view is not None else []

    def public_expressions(self, allowed) -> list[dict]:
        return self.view.public_expressions(allowed) if self.view is not None else []

    def change(self, params: dict) -> dict:
        if self.store is None:
            raise VoiceReject("unsupported", (self.problems[0] if self.problems else "settings unavailable")[:200])
        try:
            r = _vc.change(self.store, params.get("key"), params.get("direction"), params.get("value"))
        except _vc.VoiceReject as exc:
            raise VoiceReject(exc.reason, exc.detail) from exc
        self.changes += 1
        log.info("Nous 用語音改設定：%s %s → %s（%s）", r["key"], r["from"], r["to"], r["direction"])
        return r

    def read(self, keys=None) -> dict:
        if self.store is None:
            raise VoiceReject("unsupported", (self.problems[0] if self.problems else "settings unavailable")[:200])
        try:
            return _vc.read(self.store, self.directory, keys)
        except _vc.VoiceReject as exc:
            raise VoiceReject(exc.reason, exc.detail) from exc

    def effective(self, key: str) -> bool:
        try:
            return bool(self.read([key])["settings"][key]["effective"])
        except Exception:  # noqa: BLE001
            return False

    def status(self) -> dict:
        return {"revision": self.revision, "problems": list(self.problems), "changes": self.changes,
                "settings": len(self.public_settings())}
