"""語音辨識詞（`~/duck/settings/voice.json`）：哪幾句話 → 改哪一項設定、往哪個方向；哪幾句話 → 哪個眼睛表情。

規則見 ADR-0021（用說的改設定）。這裡是**唯一**定義「哪一項能用語音改、能往哪個方向」的地方；
duckd 收到 Nous 的 `settings_change` 時用 `plan_change` 算出新值，再用來源 `duck_link` 呼叫 `Store.apply`
（隱私只能收緊、量測值不能改等規則在儲存層還會再擋一次）。

## 方向（ADR-0021 §2）

| 類別 | 語音能做的 |
|---|---|
| 隱私設定（`privacy.*`）、記憶（`memory.*`） | 只能收緊（關掉） |
| 安全門檻與上限（音量上限、頭部角速度、活動範圍、小動作幅度） | 只能調小 |
| 會讓舵機動、或會用到麥克風／鏡頭的功能 | 只能關，不能開 |
| 其他偏好（喇叭音量、眼睛亮度、提示音…） | 可以調大、調小、開、關；超出範圍就拒絕，不夾限 |
| 機體量測值、規劃中／硬體未到、各軸上下限、選項類、調校用參數 | 不能用語音改（`not_voice_reason` 說為什麼） |

數字一次調 `step`（寫在 `RULES`），或由 Nous 給 `value`（要和方向一致、在範圍內）。

## 檔案格式

    {"schema_version": 1, "revision": 3, "updated_at": …, "updated_by": "web",
     "settings": {"audio.speaker_volume": {"down": ["小聲一點", "太大聲了"], "up": ["大聲一點"]}},
     "expressions": {"love": ["眼睛給我愛心"]}}

- 檔案裡有的項目整個取代內建預設（空清單＝使用者把說法清掉了）；沒有的項目用內建預設。
- 說法的字元規則、長度和語音動作一樣（`moves.TEXT_PATTERN`，單一來源 `protocol/examples/move-text.json`），每個方向最多 8 句。
- 同一句不能同時對到兩個項目、兩個方向、兩個表情，也不能和語音動作（moves.json）的說法重複（比對時忽略大小寫與空白）。
- 不合格就**整批拒絕**並說明是哪一項；讀檔（`load_voice`）永遠不丟例外，壞的那一項退回內建預設並寫進 `problems`。
"""
from __future__ import annotations

import json
import math
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import schema
from .moves import PHRASE_MAX_CHARS, PHRASES_MAX, TEXT_RULE, bad_char, phrase_key
from .reader import atomic_write_json, default_dir
from .store import CHANGES_FILE, CHANGES_KEEP, HISTORY_DIR, HISTORY_KEEP, SaveError

VOICE_FILE = "voice.json"
VOICE_SCHEMA_VERSION = 1
HISTORY_PREFIX = "voice-"
WRITE_SOURCES = frozenset({"web", "local_cli"})  # 說法只能由人改；Nous 不能改自己的說法表

DIRECTIONS = ("down", "up", "off", "on")
DIRECTION_LABEL = {"down": "調小", "up": "調大", "off": "關掉", "on": "打開"}
#: 表情：Nous 叫了之後顯示多久（秒），之後回到對話狀態的表情。只是建議值，Nous 送 express 時自己帶 duration_s。
EXPRESSION_SECONDS = 5.0


@dataclass(frozen=True)
class VoiceRule:
    key: str
    #: 給 Nous 看的短名稱（會進到模型的工具說明，所以也要符合 TEXT_PATTERN）
    label: str
    directions: tuple[str, ...]
    #: 數字一次調多少（和設定的單位一樣）
    step: float | None = None
    #: 為什麼只有這些方向（頁面與 Nous 都看得到）
    why: str = ""
    defaults: dict[str, tuple[str, ...]] = field(default_factory=dict)


_MOVES = "會讓舵機動，語音只能關，要打開請到設定頁"
_MIC = "會用到麥克風，語音只能關，要打開請到設定頁；關掉之後叫不醒鴨子"
_PRIVACY = "隱私設定，語音只能收緊（ADR-0006）"
_CAP = "安全上限，語音只能調小"


def _r(key, label, directions, step=None, why="", **defaults) -> VoiceRule:
    return VoiceRule(key, label, tuple(directions), step, why, {d: tuple(v) for d, v in defaults.items()})


#: 可以用語音改的項目。改這張表要同步改 ADR-0021 的表與測試（tests/test_voice.py 核對方向規則）。
RULES: tuple[VoiceRule, ...] = (
    # 其他偏好：兩個方向都可以
    _r("audio.speaker_volume", "喇叭音量", ("down", "up"), 10,
       down=("小聲一點", "太大聲了", "音量調小"), up=("大聲一點", "音量調大")),
    _r("audio.volume", "提示音音量", ("down", "up"), 0.05, down=("提示音小聲一點",), up=("提示音大聲一點",)),
    _r("audio.mute", "提示音靜音", ("on", "off"), on=("提示音靜音",), off=("取消靜音",)),
    _r("features.sound_effects", "對話提示音", ("off", "on"), off=("不要提示音",), on=("打開提示音",)),
    _r("eyes.brightness", "眼睛亮度", ("down", "up"), 0.1, down=("眼睛暗一點", "眼睛太亮了"), up=("眼睛亮一點",)),
    _r("eyes.ring.level", "眼睛外環亮度", ("down", "up"), 0.1, down=("外環暗一點",), up=("外環亮一點",)),
    # 安全上限：只能調小
    _r("audio.volume_cap_day", "提示音音量上限", ("down",), 0.05, _CAP),
    _r("head.speed_deg_s", "頭部轉動速度上限", ("down",), 5, _CAP + "；改了要重啟 duckd 才生效", down=("頭轉慢一點",)),
    _r("head.window_deg", "頭部活動範圍", ("down",), 5, _CAP + "；改了要重啟 duckd 才生效"),
    _r("head.presence_amplitude", "對話小動作幅度", ("down",), 0.2, "動作幅度，語音只能調小", down=("動作小一點",)),
    # 會讓舵機動、會用到麥克風：只能關
    _r("features.head_auto_engage", "對話時頭出力", ("off",), why=_MOVES, off=("對話時頭不要出力",)),
    _r("features.track_sound", "聽聲轉頭", ("off",), why=_MOVES, off=("不要轉頭", "別再轉頭了")),
    _r("features.gestures", "具名動作", ("off",), why=_MOVES, off=("不要做動作",)),
    _r("features.presence_head_motion", "對話時的頭部小動作", ("off",), why=_MOVES, off=("頭不要亂動",)),
    _r("features.speaking_bob", "說話時點頭", ("off",), why=_MOVES, off=("說話時不要點頭",)),
    _r("features.wake_word", "喚醒詞", ("off",), why=_MIC),
    # 隱私：只能收緊
    _r("privacy.sound_direction", "讀取聲源方向", ("off",), why=_PRIVACY),
    _r("privacy.wake_listening", "常駐喚醒聆聽", ("off",), why=_PRIVACY + "；關掉之後叫不醒鴨子"),
    _r("memory.use", "使用記憶", ("off",), why=_PRIVACY),
    _r("memory.write", "用說的記住", ("off",), why=_PRIVACY),
)
BY_KEY: dict[str, VoiceRule] = {r.key: r for r in RULES}

#: 表情的內建說法（只能是 Nous 可以叫的社交表情，`schema.SOCIAL_EXPRESSIONS`）
EXPRESSION_DEFAULTS: dict[str, tuple[str, ...]] = {
    "love": ("眼睛給我愛心", "愛心眼"),
    "happy": ("笑一個",),
    "wink": ("眨個眼",),
    "surprised": ("嚇一跳",),
    "sad": ("裝難過",),
}
EXPRESSION_LABEL = {
    "neutral": "平常", "happy": "開心", "joy": "很開心", "love": "愛心", "sad": "難過", "sorry": "抱歉", "grumpy": "生氣",
    "surprised": "驚訝", "curious": "好奇", "confused": "困惑", "thinking": "思考", "proud": "得意", "greeting": "打招呼",
    "wink": "眨眼", "sleepy": "想睡",
}


def not_voice_reason(s: schema.Setting) -> str:
    """這一項為什麼不能用語音改（有規則的回空字串）。"""
    if s.key in BY_KEY:
        return ""
    if not s.writable:
        return f"{schema.STATUS_LABEL[s.status]}，還不能設定"
    if s.kind == "measurement":
        return "機體量測值，只能在設定頁改"
    if s.key.startswith(("head.limit.", "legs.limit.")):
        return "各軸的上下限要在設定頁一軸一軸調"
    if s.key.startswith("privacy."):
        return "隱私設定還沒開放語音收緊這一項"
    if s.key in schema.PAGE_ONLY:
        return f"{schema.PAGE_ONLY[s.key]}只能在設定頁改"
    if s.type == "enum":
        return "選項類的設定還不能用語音改"
    if s.key.startswith("hearing.") or s.advanced:
        return "調校用的參數，不開放語音改"
    return "還沒開放語音改"


# ---------------------------------------------------------------- 說法檢查
class VoiceError(SaveError):
    """說法表不合格。`errors`：{"<key>.<direction>" 或 "expr.<name>" 或 "_": 原因}。"""


def _check_list(raw: Any, where: str, what: str, errors: dict, owners: dict, reserved: dict | None) -> list[str]:
    if not isinstance(raw, list):
        errors[where] = f"{what}：說法要是一個清單"
        return []
    if len(raw) > PHRASES_MAX:
        errors[where] = f"{what}：最多 {PHRASES_MAX} 句"
        return []
    out = []
    for i, p in enumerate(raw):
        if not isinstance(p, str):
            errors[where] = f"{what}：第 {i + 1} 句要是文字"
            continue
        text = p.strip()
        if not text or len(text) > PHRASE_MAX_CHARS:
            errors[where] = f"{what}：第 {i + 1} 句要 1～{PHRASE_MAX_CHARS} 字"
            continue
        why = bad_char(p)
        if why:
            errors[where] = f"{what}：第 {i + 1} 句「{text if not bad_char(text) else '…'}」的{why}；{TEXT_RULE}"
            continue
        k = phrase_key(text)
        if k in owners:
            errors[where] = f"{what}：「{text}」已經是{owners[k]}的說法，同一句不能對應兩件事"
            continue
        if reserved and k in reserved:
            errors[where] = f"{what}：「{text}」已經是{reserved[k]}的說法，同一句不能對應兩件事"
            continue
        owners[k] = what
        out.append(text)
    return out


def setting_what(key: str, direction: str) -> str:
    rule = BY_KEY.get(key)
    return f"「{rule.label if rule else key}」{DIRECTION_LABEL.get(direction, direction)}"


def expression_what(name: str) -> str:
    return f"表情「{EXPRESSION_LABEL.get(name, name)}」"


def validate_voice(doc: Any, reserved: dict[str, str] | None = None) -> dict:
    """檢查整份說法表（只看 `settings` 與 `expressions`），回傳正規化的 `{"settings": …, "expressions": …}`。
    不合格丟 `VoiceError`（全部原因）。`reserved`：語音動作用掉的說法（`phrase_key` → 誰）。"""
    if not isinstance(doc, dict):
        raise VoiceError({"_": "說法表的格式不對"})
    settings, exprs = doc.get("settings", {}), doc.get("expressions", {})
    if not isinstance(settings, dict) or not isinstance(exprs, dict):
        raise VoiceError({"_": "settings 與 expressions 要是物件"})
    extra = sorted(set(doc) - {"settings", "expressions", "schema_version", "revision", "updated_at", "updated_by"})
    errors: dict[str, str] = {}
    if extra:
        errors["_"] = f"不認得的欄位：{', '.join(extra)}"
    owners: dict[str, str] = {}
    out_s: dict[str, dict[str, list[str]]] = {}
    for key, dirs in settings.items():
        rule = BY_KEY.get(key)
        if rule is None:
            s = schema.BY_KEY.get(key)
            errors[str(key)[:80]] = (f"「{s.label}」不能用語音改：{not_voice_reason(s)}" if s else "沒有這個設定")
            continue
        if not isinstance(dirs, dict):
            errors[key] = f"「{rule.label}」：要是 {{方向: [說法]}}"
            continue
        out_s[key] = {}
        for d, phrases in dirs.items():
            if d not in rule.directions:
                allowed = "、".join(DIRECTION_LABEL[x] for x in rule.directions)
                errors[f"{key}.{d}"[:80]] = f"「{rule.label}」用語音只能{allowed}（{rule.why or '規則'}），不能{DIRECTION_LABEL.get(d, d)}"
                continue
            out_s[key][d] = _check_list(phrases, f"{key}.{d}", setting_what(key, d), errors, owners, reserved)
    out_e: dict[str, list[str]] = {}
    for name, phrases in exprs.items():
        if name not in schema.SOCIAL_EXPRESSIONS:
            errors[f"expr.{name}"[:80]] = f"表情 {name!r} 不能讓 Nous 叫（不存在，或代表鴨子的實際狀態）"
            continue
        out_e[name] = _check_list(phrases, f"expr.{name}", expression_what(name), errors, owners, reserved)
    if errors:
        raise VoiceError(errors)
    return {"settings": out_s, "expressions": out_e}


# ---------------------------------------------------------------- 讀
@dataclass(frozen=True)
class VoiceView:
    settings: dict[str, dict[str, list[str]]]  # 每一條規則、每個方向（含內建預設）
    expressions: dict[str, list[str]]  # 每個社交表情（沒有說法的是空清單）
    revision: int
    problems: tuple[str, ...] = ()
    from_file: bool = False

    def owners(self) -> dict[str, str]:
        """所有說法 → 誰在用（給語音動作存檔時檢查重複）。"""
        out = {}
        for key, dirs in self.settings.items():
            for d, phrases in dirs.items():
                out.update({phrase_key(p): setting_what(key, d) for p in phrases})
        for name, phrases in self.expressions.items():
            out.update({phrase_key(p): expression_what(name) for p in phrases})
        return out

    def public_settings(self, writable=lambda key: True) -> list[dict]:
        """給 Nous 的樣子（duckd 放進 hello.voice_settings）：沒有目前的值（要值用 settings_get）。"""
        out = []
        for rule in RULES:
            s = schema.BY_KEY[rule.key]
            if not s.writable or not writable(rule.key):
                continue
            item: dict[str, Any] = {"key": rule.key, "label": rule.label, "type": "bool" if s.type == "bool" else "number"}
            if s.type != "bool":
                item.update(min=s.min, max=s.max, step=rule.step)
                if s.unit.strip():
                    item["unit"] = s.unit.strip()
            item["directions"] = [{"direction": d, "phrases": list(self.settings[rule.key].get(d, []))} for d in rule.directions]
            out.append(item)
        return out

    def public_expressions(self, allowed=lambda name: True) -> list[dict]:
        """給 Nous 的樣子（hello.voice_expressions）：有說法、而且鴨子現在叫得出來的表情。"""
        return [{"name": n, "label": EXPRESSION_LABEL[n], "phrases": list(p)} for n, p in self.expressions.items() if p and allowed(n)]


def defaults_doc() -> dict:
    return {"settings": {r.key: {d: list(r.defaults.get(d, ())) for d in r.directions} for r in RULES},
            "expressions": {n: list(EXPRESSION_DEFAULTS.get(n, ())) for n in schema.SOCIAL_EXPRESSIONS}}


def _merge(stored: dict) -> dict:
    out = defaults_doc()
    for key, dirs in stored.get("settings", {}).items():
        out["settings"][key].update(dirs)
    out["expressions"].update(stored.get("expressions", {}))
    return out


def _read_doc(path: Path) -> tuple[dict | None, list[str]]:
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None, []
    except OSError as exc:
        return None, [f"{path.name} 讀不到：{exc}；先用內建的說法"]
    try:
        doc = json.loads(text)
    except ValueError as exc:
        return None, [f"{path.name} 不是合法的 JSON（{exc}）；先用內建的說法"]
    if not isinstance(doc, dict):
        return None, [f"{path.name} 的格式不對；先用內建的說法"]
    return doc, []


def load_voice(directory: Path | None = None, reserved: dict[str, str] | None = None) -> VoiceView:
    """讀說法表。永遠不丟例外：不合格的項目退回內建預設，寫進 `problems`。"""
    directory = Path(directory) if directory else default_dir()
    doc, problems = _read_doc(directory / VOICE_FILE)
    rev = doc.get("revision", 0) if doc else 0
    rev = rev if isinstance(rev, int) and not isinstance(rev, bool) else 0
    if doc is None:
        merged = defaults_doc()
        return VoiceView(merged["settings"], merged["expressions"], rev, tuple(problems), False)
    stored: dict = {"settings": {}, "expressions": {}}
    taken = dict(reserved or {})
    for part in ("settings", "expressions"):
        items = doc.get(part, {})
        if not isinstance(items, dict):
            problems.append(f"{VOICE_FILE} 的 {part} 格式不對；這部分先用內建的說法")
            continue
        for name, value in items.items():  # 一項一項檢查：壞的那一項退回內建預設，其他照用
            try:
                one = validate_voice({part: {name: value}}, taken)
            except VoiceError as exc:
                problems.append(f"{VOICE_FILE} 的 {name} 不合格：{'；'.join(exc.errors.values())}；先用內建的說法")
                continue
            stored[part][name] = one[part][name]
            taken.update(_owners(one))
    merged = _merge(stored)
    try:  # 檔案裡的和內建預設合在一起還是可能撞（例如檔案用了某個內建預設的說法）：照實寫進 problems，不偷偷改
        validate_voice(merged, reserved)
    except VoiceError as exc:
        problems.append(f"{VOICE_FILE} 和內建說法合在一起有重複：{'；'.join(exc.errors.values())}")
    return VoiceView(merged["settings"], merged["expressions"], rev, tuple(problems), True)


def _owners(doc: dict) -> dict[str, str]:
    return VoiceView(doc.get("settings", {}), doc.get("expressions", {}), 0).owners()


# ---------------------------------------------------------------- 寫
class VoiceStore:
    """說法表的唯一寫入口。和 `Store` 共用資料夾、`history/` 與 `changes.jsonl`。"""

    def __init__(self, directory: Path | None = None, clock=time.time):
        self.directory = Path(directory) if directory else default_dir()
        self.clock = clock
        self._lock = threading.Lock()
        #: 回傳語音動作用掉的說法（`phrase_key` → 誰）；設定頁接上 moves.json
        self.reserved_phrases = None

    def load(self) -> VoiceView:
        return load_voice(self.directory, self.reserved_phrases() if self.reserved_phrases else None)

    def save(self, doc: Any, source: str, *, base_revision: int | None = None, client: str = "") -> dict:
        """整份換掉（`settings`／`expressions` 裡沒給的項目用內建預設）。不合格整批不寫。回傳 `{"revision", "changed"}`。"""
        if source not in WRITE_SOURCES:
            raise VoiceError({"_": "語音辨識詞只能在設定頁或鴨子本機改"})
        reserved = self.reserved_phrases() if self.reserved_phrases else None
        clean = validate_voice(doc, reserved)
        validate_voice(_merge(clean), reserved)  # 和內建預設合在一起也不能重複
        with self._lock:
            cur = self.load()
            if base_revision is not None and base_revision != cur.revision:
                raise VoiceError({"_": "語音辨識詞在你打開頁面之後被別人改過了。重新載入再改一次"}, code="conflict")
            new = _merge(clean)
            changed = {}
            for key, dirs in new["settings"].items():
                for d, phrases in dirs.items():
                    if cur.settings.get(key, {}).get(d, []) != phrases:
                        changed[f"voice.{key}.{d}"] = {"from": cur.settings.get(key, {}).get(d, []), "to": phrases}
            for name, phrases in new["expressions"].items():
                if cur.expressions.get(name, []) != phrases:
                    changed[f"voice.expr.{name}"] = {"from": cur.expressions.get(name, []), "to": phrases}
            if not changed:
                return {"revision": cur.revision, "changed": {}}
            now = self.clock()
            path = self.directory / VOICE_FILE
            try:
                self._keep_history(path, cur.revision)
                rev = cur.revision + 1
                atomic_write_json(path, {"schema_version": VOICE_SCHEMA_VERSION, "revision": rev, "updated_at": round(now, 3),
                                         "updated_by": source, **clean})
                _log(self.directory, {"at": round(now, 3), "source": source, "from": client[:64], "note": "voice phrases",
                                      "file": VOICE_FILE, "revision": {"voice": rev}, "changes": changed})
            except OSError as exc:
                raise VoiceError({"_": f"寫不進 {VOICE_FILE}：{exc}"}, code="io") from exc
            return {"revision": rev, "changed": changed}

    def _keep_history(self, path: Path, revision: int) -> None:
        hist = self.directory / HISTORY_DIR
        hist.mkdir(parents=True, exist_ok=True)
        keep = hist / f"{HISTORY_PREFIX}{revision:06d}.json"
        if path.exists():
            keep.write_bytes(path.read_bytes())
        else:
            atomic_write_json(keep, {"schema_version": VOICE_SCHEMA_VERSION, "revision": revision, "settings": {}, "expressions": {}})
        for old in sorted(hist.glob(f"{HISTORY_PREFIX}*.json"))[:-HISTORY_KEEP]:
            old.unlink(missing_ok=True)


def _log(directory: Path, entry: dict) -> None:
    path = directory / CHANGES_FILE
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        lines = []
    lines.append(json.dumps(entry, ensure_ascii=False, sort_keys=True))
    path.write_text("\n".join(lines[-CHANGES_KEEP:]) + "\n", encoding="utf-8")


# ---------------------------------------------------------------- 用說的改設定（duckd 收到 settings_change 時用）
class VoiceReject(Exception):
    """語音改設定被規則擋下。`reason` 用 duck-link 的 ack reason。"""

    def __init__(self, reason: str, detail: str):
        super().__init__(detail)
        self.reason = reason  # unknown_name | not_allowed | privacy | out_of_range | invalid | unsupported
        self.detail = detail


def _fmt(s: schema.Setting, v: Any) -> str:
    if isinstance(v, bool):
        return "開" if v else "關"
    if isinstance(v, (int, float)):
        return f"{v:g}{s.unit}"
    return str(v)


def plan_change(values: dict[str, Any], key: Any, direction: Any, value: Any = None) -> tuple[Any, Any]:
    """算出新值，回傳 `(舊值, 新值)`。不合規則丟 `VoiceReject`（**不夾限**：超出範圍就拒絕）。"""
    s = schema.BY_KEY.get(key) if isinstance(key, str) else None
    if s is None:
        raise VoiceReject("unknown_name", f"no setting {str(key)[:64]!r}")
    rule = BY_KEY.get(key)
    if rule is None:
        raise VoiceReject("not_allowed", f"{key}: not changeable by voice ({not_voice_reason(s)})")
    if not s.writable:
        raise VoiceReject("unsupported", f"{key}: {s.status} ({s.blocked_by})"[:200])
    if direction not in rule.directions:
        allowed = ", ".join(rule.directions)
        reason = "privacy" if s.tighten else "not_allowed"
        raise VoiceReject(reason, f"{key}: voice may only {allowed} ({rule.why or 'rule'}); asked {direction}"[:200])
    old = values[key]
    if s.type == "bool":
        if value is not None:
            raise VoiceReject("invalid", f"{key}: on/off settings take no value")
        return old, direction == "on"
    if value is None:
        step = rule.step
        new = old + step if direction == "up" else old - step
        new = round(new, 6)
    else:
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            raise VoiceReject("invalid", f"{key}: value must be a number")
        new = value
        if (direction == "up" and new < old) or (direction == "down" and new > old):
            raise VoiceReject("not_allowed" if len(rule.directions) == 1 else "invalid",
                              f"{key}: {direction} but value {new:g} is not {'above' if direction == 'up' else 'below'} {old:g}")
    if s.type == "int":
        if float(new) != int(new):
            raise VoiceReject("invalid", f"{key}: must be a whole number")
        new = int(new)
    else:
        new = float(new)
    if (s.min is not None and new < s.min) or (s.max is not None and new > s.max):
        raise VoiceReject("out_of_range", f"{key}: now {_fmt(s, old)}; {_fmt(s, new)} is outside {s.min:g}..{s.max:g}{s.unit}"[:200])
    return old, new


def change(store, key: Any, direction: Any, value: Any = None, *, client: str = "duck_link") -> dict:
    """用來源 `duck_link` 改一項。回傳 `{"key", "direction", "from", "to", "changed", "revision", "apply"}`；
    被擋下丟 `VoiceReject`。儲存層的規則（隱私只能收緊、量測值、跨項目規則）會再檢查一次。"""
    view = store.load()
    old, new = plan_change(view.values, key, direction, value)
    s = schema.BY_KEY[key]
    try:
        r = store.apply({key: new}, "duck_link", note=f"voice {direction}", client=client)
    except SaveError as exc:
        why = "；".join(exc.errors.values())
        if s.tighten and s.is_looser(old, new):
            raise VoiceReject("privacy", why[:200]) from exc
        raise VoiceReject("internal" if exc.code == "io" else "invalid", why[:200]) from exc
    return {"key": key, "direction": direction, "from": old, "to": new, "changed": key in r.changed,
            "revision": r.revision or view.revision, "apply": s.apply}


def read(store, directory: Path, keys: Any = None) -> dict:
    """`settings_get`：目前的值、有沒有生效（照各服務自己回報的，和設定頁同一套判斷）、最後是誰改的。"""
    from . import status  # noqa: PLC0415  status 會讀 /proc；只在用到時匯入

    if keys is None:
        keys = [r.key for r in RULES]
    if not isinstance(keys, list) or not all(isinstance(k, str) for k in keys):
        raise VoiceReject("invalid", "keys must be a list of setting names")
    unknown = [k for k in keys if k not in schema.BY_KEY]
    if unknown:
        raise VoiceReject("unknown_name", f"no setting {unknown[0][:64]!r}")
    view = store.load()
    eff = status.effects(view, Path(directory), {})
    last = last_changes(store.changes(200))
    out = {}
    for k in keys:
        s = schema.BY_KEY[k]
        e = eff.get(k, {})
        item = {"value": view.values[k], "status": s.status, "apply": s.apply,
                "effective": e.get("state") == "applied", "effect": e.get("state", "none")}
        if k in BY_KEY:
            item["voice_directions"] = list(BY_KEY[k].directions)
        if k in last:
            item["last_change"] = last[k]
        out[k] = item
    return {"revision": view.revision, "settings": out}


def last_changes(entries: list[dict]) -> dict[str, dict]:
    """變更紀錄（新的在前）→ 每一項最後一次是誰、什麼時候改的。"""
    out: dict[str, dict] = {}
    for e in entries:
        for k in (e.get("changes") or {}):
            if k in schema.BY_KEY and k not in out:
                out[k] = {"source": e.get("source"), "at": e.get("at")}
    return out


__all__ = [
    "BY_KEY", "DIRECTIONS", "DIRECTION_LABEL", "EXPRESSION_DEFAULTS", "EXPRESSION_LABEL", "EXPRESSION_SECONDS", "RULES", "VOICE_FILE",
    "VoiceError", "VoiceReject", "VoiceRule", "VoiceStore", "VoiceView", "change", "defaults_doc", "last_changes", "load_voice",
    "not_voice_reason", "plan_change", "read", "validate_voice",
]
