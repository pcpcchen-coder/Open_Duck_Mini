"""語音動作的對應表（`~/duck/settings/moves.json`）：哪幾句話 → 哪個具名動作。

格式與規則來自 `nous_adapter/docs/voice-move-mapping-proposal.md` §2.2、§3.4（使用者 2026-11-29 同意）。
這是**鴨子本機的設定，不是 duck-link 協定**；Nous 只會拿到 `id`、`label`、`phrases`（由 duckd 送）。

一筆：

    {"id": "look_up", "label": "抬頭", "phrases": ["抬頭", "頭抬起來"], "enabled": true,
     "builtin": true, "placeholder": true,
     "steps": [{"kind": "pose", "head_pitch_deg": 15, "duration_s": 0.8, "hold_s": 2.0},
               {"kind": "home", "duration_s": 0.8}]}

規則（不合格就**整批拒絕**並說明是哪一筆、哪一欄；**不偷偷夾限**，ADR-0019 §2.1）：

- `id`：小寫英數與底線，1～48 字（和動作庫同規則）。內建的 8 筆不能刪、不能改 `id`，只能改名稱、說法、步驟或停用。
  自訂的不能和動作庫的動作同名（`gesture` 的名稱空間共用，提案 §3.1）。
- `label`：1～20 字。
- `phrases`：1～8 句，每句 1～20 字（去掉前後空白後算）；同一句不能出現在兩筆裡（比對時忽略大小寫與空白）。
- `label` 與說法只能用 ASCII 英數、半形空白、漢字、假名、韓文與 ，、。！？,.!?-（`TEXT_PATTERN`，提案 §7.1；
  單一來源是 `protocol/examples/move-text.json`，測試逐一核對）：
  這些字會進到給 Nous 模型看的工具說明，設定頁又是區網開放沒有密碼。不合格就拒絕並說是哪個字。
- `steps`：1～6 步，三種：
  - `pose`：`neck_pitch_deg`／`head_pitch_deg`／`head_yaw_deg`／`head_roll_deg`（至少一軸；沒給的軸不動）、
    `duration_s`（到位時間）、`hold_s`（停留時間）。角度用**呼叫端給的頭部上限**（度）檢查，超出就拒絕。
  - `gesture`：`name` 是動作庫裡的動作。
  - `home`：回正，`duration_s`。
- 總長（pose／home 的到位＋停留加總）最多 20 秒，超過就拒絕、不截短；gesture 步驟的長度由 duckd 算（`known_duration_s`）。
- 角度方向：`head_yaw` 正＝轉向鴨子自己的左、`head_pitch` 正＝抬頭、`head_roll` 正＝頭頂往鴨子的左邊倒——2026-11-26 使用者在場目視確認
  （`docs/validation/duckd-head-hardware-2026-11-26.md` §5）；`neck_pitch` 正＝往後仰——2026-11-29 使用者在場目視確認
  （`docs/validation/duckd-look-priority-2026-11-29.md` §3）。
- 程式上限之內，**實機試過的範圍比較小**（`TESTED_RANGE_DEG`）：設定頁對超出的角度標「還沒在實機試過」，但不擋。
- 內建 8 筆的角度是**佔位值，還沒有調**（`placeholder: true`），要使用者在場調（提案 §5.2）。
  內建動作的步驟被改過之後 `placeholder` 自動變成 false（表示「使用者改過」，不表示「實機驗證過」）。

讀檔（`load_moves`）永遠不丟例外：檔案不在就用內建；壞掉的那一筆拿掉（內建的退回預設）並寫進 `problems`。
寫入只有 `MovesStore.save` 一個入口（`upsert`、`delete`、`set_enabled`、`restore_previous` 都走它），
和 `settings.json` 一樣有歷史版本（`history/moves-NNNNNN.json`，留 20 份）與變更紀錄（`changes.jsonl`）。
"""
from __future__ import annotations

import copy
import json
import re
import threading
import time
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

from .reader import atomic_write_json, default_dir
from .store import CHANGES_FILE, CHANGES_KEEP, HISTORY_DIR, HISTORY_KEEP, SOURCES, SaveError

MOVES_FILE = "moves.json"
MOVES_SCHEMA_VERSION = 1
HISTORY_PREFIX = "moves-"

ID_RE = re.compile(r"^[a-z0-9_]{1,48}$")
LABEL_MAX = 20
PHRASES_MIN, PHRASES_MAX = 1, 8
PHRASE_MAX_CHARS = 20
STEPS_MIN, STEPS_MAX = 1, 6
MOVES_MAX = 40
DURATION_RANGE_S = (0.2, 5.0)  # pose／home 的到位時間
HOLD_RANGE_S = (0.0, 10.0)  # pose 的停留時間（look 的上限也是 10 秒）
#: `label` 與說法能用的字元（提案 §7.1，2026-11-29 整合線同意）：ASCII 英數、半形空白（U+0020）、漢字（U+3400–4DBF、
#: U+4E00–9FFF）、平假名、片假名（含・ー）、諺文音節，和 ，、。！？,.!?- 這幾個標點。
#: 這些字會經 duckd 的 hello.moves 進到給 Nous 模型看的工具說明，而設定頁在區網開放、沒有密碼，
#: 所以擋掉換行、tab、控制字元、零寬字元、引號、括號、<>、{}、反斜線、冒號、全形空白等。不合格就拒絕並說是哪個字，不偷偷改掉。
#: **單一來源是 `nous_duck/protocol/examples/move-text.json`**（協定 schema、AIOS 同一份）；這裡的值要和它一樣
#: （tests/test_moves.py 核對，並跑它的 accept／reject 樣本）。部署到 Pi 時只帶 duck_settings，所以這裡留一份常數。
#: 檢查的是**原始字串**（前後的 tab、全形空白、換行也算），長度則是去掉前後空白後 1～20 字。
TEXT_PATTERN = (r"^[A-Za-z0-9 \u3400-\u4DBF\u4E00-\u9FFF\u3040-\u309F\u30A0-\u30FF\uAC00-\uD7AF"
                r"\u3001\u3002\uFF01\uFF0C\uFF1F,.!?-]+$")
_TEXT_CHAR = re.compile(TEXT_PATTERN[:-2] + "$")  # 一個字元
TEXT_RULE = "只能用中文、日文假名、韓文、英文字母、數字、半形空白和 ，、。！？,.!?- 這幾個標點"

#: 一筆的總長上限（各步到位＋停留加總，秒）。duckd 超過就整筆拒絕、不截短（A 線 2026-11-29）。
#: gesture 步驟的長度只有 duckd 知道，這裡不算；含 gesture 時以 duckd 存檔或試播時的回覆為準。
TOTAL_MAX_S = 20.0

# 動作庫（`duckd/duckd/library/*.json`）有哪些動作**由呼叫端傳入**（`gestures=`，duckd 回報的名稱），這裡不寫死：
# 具名動作的 `id` 和動作庫的名稱共用同一個名稱空間（duck-link 的 `gesture.name`），動作庫加了新動作也要擋得到。


class _AnyName:
    """讀檔時不知道動作庫有哪些：`gesture` 步驟的名稱先不檢查（播放時 duckd 會再擋）。"""

    def __contains__(self, _name: object) -> bool:
        return True

    def __iter__(self):
        return iter(())


_ANY = _AnyName()
#: pose 的欄位 → duckd 的關節名稱
POSE_AXES: dict[str, str] = {
    "neck_pitch_deg": "neck_pitch",
    "head_pitch_deg": "head_pitch",
    "head_yaw_deg": "head_yaw",
    "head_roll_deg": "head_roll",
}
AXIS_LABEL = {"neck_pitch": "脖子俯仰（正＝往後仰）", "head_pitch": "頭上下（正＝抬頭）", "head_yaw": "頭左右（正＝往鴨子的左）", "head_roll": "頭側傾（正＝頭頂往左倒）"}
STEP_KINDS = ("pose", "gesture", "home")
#: 寫入對應表的來源。duck-link（Nous／模型）不能改對應表：提案裡 Nous 只讀名稱與說法。
WRITE_SOURCES = ("web", "local_cli")

#: 實機試過、沒碰到東西的角度（度）。只用來在設定頁提示「這個角度還沒在實機試過」，**不是**上限，存檔不看它。
#: 依據：head_pitch、neck_pitch＝duckd-look-priority-2026-11-29.md §3（實機回讀）；head_yaw＝duckd-voice-follow-2026-11-29.md
#: （轉向說話的人，左右都轉到 ±45° 極限）；head_roll＝duckd-head-hardware-2026-11-26.md（look +12°、tilt 0～+11.2°，負的沒試）。
TESTED_RANGE_DEG: dict[str, tuple[float, float]] = {
    "head_pitch": (-14.6, 16.7),
    "neck_pitch": (-10.8, 9.8),
    "head_yaw": (-45.0, 45.0),
    "head_roll": (0.0, 12.0),
}
TESTED_SOURCE = "docs/validation/duckd-look-priority-2026-11-29.md、duckd-voice-follow-2026-11-29.md、duckd-head-hardware-2026-11-26.md"

HeadLimits = dict[str, tuple[float, float]]  # 關節 → (下限°, 上限°)


def _pose(**axes: float) -> list[dict]:
    return [{"kind": "pose", **axes, "duration_s": 0.8, "hold_s": 2.0}, {"kind": "home", "duration_s": 0.8}]


#: 內建 8 筆（提案 §2.2 的表）。**角度是佔位值，未調，等使用者在場調**（提案 §5.2）。
_BUILTINS: tuple[dict, ...] = (
    {"id": "look_up", "label": "抬頭", "phrases": ["抬頭", "頭抬起來"], "steps": _pose(head_pitch_deg=15.0)},
    {"id": "look_down", "label": "低頭", "phrases": ["低頭", "看下面"], "steps": _pose(head_pitch_deg=-20.0)},
    {"id": "look_left", "label": "看左邊", "phrases": ["看左邊", "往左看"], "steps": _pose(head_yaw_deg=40.0)},
    {"id": "look_right", "label": "看右邊", "phrases": ["看右邊", "往右看"], "steps": _pose(head_yaw_deg=-40.0)},
    {"id": "look_front", "label": "看前面", "phrases": ["看前面", "看我", "回正"], "steps": [{"kind": "home", "duration_s": 0.8}]},
    {"id": "nod", "label": "點頭", "phrases": ["點頭", "點點頭"], "steps": [{"kind": "gesture", "name": "nod"}]},
    {"id": "shake", "label": "搖頭", "phrases": ["搖頭"], "steps": [{"kind": "gesture", "name": "shake"}]},
    {"id": "tilt", "label": "歪頭", "phrases": ["歪頭"], "steps": [{"kind": "gesture", "name": "tilt"}]},
)
BUILTIN_IDS: tuple[str, ...] = tuple(m["id"] for m in _BUILTINS)


def builtin_moves() -> list[dict]:
    """內建 8 筆的預設（新的複本）。"""
    return [{**copy.deepcopy(m), "enabled": True, "builtin": True, "placeholder": True} for m in _BUILTINS]


_BUILTIN_BY_ID = {m["id"]: m for m in builtin_moves()}


def head_limits_from_rad(head_range: dict[str, tuple[float, float]]) -> HeadLimits:
    """duckd 的 `Limits.head_range`（rad）→ 這裡用的度。給 duckd 與設定頁共用，免得兩邊各自換算。"""
    import math  # noqa: PLC0415

    return {j: (round(math.degrees(lo), 1), round(math.degrees(hi), 1)) for j, (lo, hi) in head_range.items()}


# ---------------------------------------------------------------- 驗證
class MoveError(SaveError):
    """對應表不合格。`errors`：{"<id 或 #序號>.<欄位>": 原因}；什麼都沒有寫進去。"""


def bad_char(text: str) -> str | None:
    """第一個不能用的字元的說明（例如「第 3 個字 '"'（U+0022）」）；全部合格回 None。看得見的字照印，看不見的只印代碼。"""
    for i, c in enumerate(text):
        if _TEXT_CHAR.match(c):
            continue
        shown = f"「{c}」" if c.isprintable() and not c.isspace() and unicodedata.category(c) != "Cf" else "（看不見的字元）"
        return f"第 {i + 1} 個字{shown}（U+{ord(c):04X}）不能用"
    return None


def phrase_key(text: str) -> str:
    """比對重複說法用：NFKC、去掉所有空白、轉小寫。"""
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", text)).lower()


def _num(v: Any) -> float | None:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or v != v or v in (float("inf"), float("-inf")):
        return None
    return float(v)


def _check_range(errors: dict, where: str, name: str, v: Any, lo: float, hi: float, unit: str) -> float | None:
    x = _num(v)
    if x is None:
        errors[where] = f"{name}要是數字，不是 {v!r}"
        return None
    if not lo <= x <= hi:
        errors[where] = f"{name} {x:g}{unit} 超出範圍（{lo:g}～{hi:g}{unit}）"
        return None
    return x


def _step(raw: Any, where: str, errors: dict, head_limits: HeadLimits | None, gestures) -> dict | None:
    if not isinstance(raw, dict):
        errors[where] = "每一步要是一個物件"
        return None
    kind = raw.get("kind")
    if kind not in STEP_KINDS:
        errors[f"{where}.kind"] = f"不認得的步驟種類 {kind!r}（只有 pose、gesture、home）"
        return None
    allowed = {"kind"} | ({"duration_s", "hold_s", *POSE_AXES} if kind == "pose" else {"name"} if kind == "gesture" else {"duration_s"})
    extra = sorted(set(raw) - allowed)
    if extra:
        errors[f"{where}.{extra[0]}"] = f"{kind} 步驟沒有 {extra[0]} 這一欄"
        return None
    out: dict[str, Any] = {"kind": kind}
    n_err = len(errors)
    if kind == "gesture":
        name = raw.get("name")
        if gestures is None:
            errors[f"{where}.name"] = "不知道動作庫有哪些動作（duckd 沒有回報），不能存有 gesture 步驟的動作；先讓 duckd 跑起來"
        elif not isinstance(name, str) or name not in gestures:
            errors[f"{where}.name"] = f"動作庫裡沒有 {name!r}（有：{'、'.join(gestures) or '—'}）"
        else:
            out["name"] = name
    else:
        out["duration_s"] = _check_range(errors, f"{where}.duration_s", "到位時間", raw.get("duration_s", 0.8), *DURATION_RANGE_S, " 秒")
    if kind == "pose":
        out["hold_s"] = _check_range(errors, f"{where}.hold_s", "停留時間", raw.get("hold_s", 0.0), *HOLD_RANGE_S, " 秒")
        axes = [a for a in POSE_AXES if a in raw]
        if not axes:
            errors[where] = "pose 至少要給一軸角度（neck_pitch_deg、head_pitch_deg、head_yaw_deg、head_roll_deg）"
        elif head_limits is None:
            errors[where] = "不知道頭部的上限（duckd 沒有回報），不能存有角度的動作；先讓 duckd 跑起來"
        for a in axes:
            joint = POSE_AXES[a]
            if head_limits is None:
                break
            if joint not in head_limits:
                errors[f"{where}.{a}"] = f"duckd 沒有回報 {AXIS_LABEL[joint]} 的上限，不能存"
                continue
            lo, hi = head_limits[joint]
            x = _check_range(errors, f"{where}.{a}", AXIS_LABEL[joint], raw[a], lo, hi, "°")
            if x is not None:
                out[a] = x
    return out if len(errors) == n_err else None


def _names(gestures):
    return gestures if gestures is None or gestures is _ANY else tuple(sorted(set(gestures)))


def normalize_move(raw: Any, *, head_limits: HeadLimits | None, gestures: Iterable[str] | None,
                   where: str | None = None) -> dict:
    """檢查一筆並整理成存檔的樣子。不合格丟 `MoveError`（列出每一欄的原因）。

    `gestures`：duckd 回報的動作庫名稱。自訂的 `id` 不能和它們同名（內建的 nod／shake／tilt 刻意同名，允許）；
    `None`＝不知道，有 gesture 步驟就存不進去。

    `builtin`、`placeholder` 由這裡依 `id` 決定，呼叫端給的值不算。"""
    errors: dict[str, str] = {}
    if not isinstance(raw, dict):
        raise MoveError({where or "_": "每一筆要是一個物件"})
    mid = raw.get("id")
    tag = where or (f"{mid}" if isinstance(mid, str) and mid else "新的一筆")
    if not isinstance(mid, str) or not ID_RE.match(mid):
        errors[f"{tag}.id"] = f"代號 {mid!r} 不合格：只能用小寫英文、數字、底線，1～48 字"
    gestures = _names(gestures)
    builtin = mid in BUILTIN_IDS
    if not builtin and gestures is not None and gestures is not _ANY and mid in gestures:
        errors[f"{tag}.id"] = f"代號 {mid!r} 和動作庫的動作同名（動作名稱與代號共用一個名稱空間），換一個"
    label = raw.get("label")
    if not isinstance(label, str) or not 1 <= len(label.strip()) <= LABEL_MAX:
        errors[f"{tag}.label"] = f"名稱要 1～{LABEL_MAX} 字"
    elif bad_char(label):
        errors[f"{tag}.label"] = f"名稱{bad_char(label)}；{TEXT_RULE}"
    phrases = raw.get("phrases")
    clean: list[str] = []
    if not isinstance(phrases, list) or not PHRASES_MIN <= len(phrases) <= PHRASES_MAX:
        errors[f"{tag}.phrases"] = f"說法要 {PHRASES_MIN}～{PHRASES_MAX} 句"
    else:
        seen: dict[str, int] = {}
        for i, p in enumerate(phrases):
            text = p.strip() if isinstance(p, str) else None
            if not text or len(text) > PHRASE_MAX_CHARS:
                errors[f"{tag}.phrases[{i}]"] = f"第 {i + 1} 句說法要 1～{PHRASE_MAX_CHARS} 字"
                continue
            if bad_char(p):  # 檢查原本的字串：前後的換行、tab 也不能偷偷去掉
                errors[f"{tag}.phrases[{i}]"] = f"第 {i + 1} 句說法「{text if not bad_char(text) else '…'}」的{bad_char(p)}；{TEXT_RULE}"
                continue
            k = phrase_key(text)
            if k in seen:
                errors[f"{tag}.phrases[{i}]"] = f"「{text}」在這一筆裡重複了（第 {seen[k] + 1} 句）"
                continue
            seen[k] = i
            clean.append(text)
    enabled = raw.get("enabled", True)
    if not isinstance(enabled, bool):
        errors[f"{tag}.enabled"] = "啟用要是 true 或 false"
    steps = raw.get("steps")
    out_steps: list[dict] = []
    if not isinstance(steps, list) or not STEPS_MIN <= len(steps) <= STEPS_MAX:
        errors[f"{tag}.steps"] = f"步驟要 {STEPS_MIN}～{STEPS_MAX} 步"
    else:
        for i, s in enumerate(steps):
            st = _step(s, f"{tag}.steps[{i}]", errors, head_limits, gestures)
            if st is not None:
                out_steps.append(st)
    if isinstance(steps, list) and len(out_steps) == len(steps):
        total = known_duration_s(out_steps)
        if total > TOTAL_MAX_S:
            errors[f"{tag}.steps"] = (f"總長 {total:g} 秒超過上限 {TOTAL_MAX_S:g} 秒（各步的到位時間＋停留時間加總"
                                      + ("，還沒算動作庫動作的長度" if any(s["kind"] == "gesture" for s in out_steps) else "") + "）")
    extra = sorted(set(raw) - {"id", "label", "phrases", "enabled", "steps", "builtin", "placeholder"})
    if extra:
        errors[f"{tag}.{extra[0]}"] = f"沒有 {extra[0]} 這一欄"
    if errors:
        raise MoveError(errors)
    move = {"id": mid, "label": label.strip(), "phrases": clean, "enabled": enabled, "builtin": builtin, "steps": out_steps}
    move["placeholder"] = builtin and out_steps == _BUILTIN_BY_ID[mid]["steps"]
    return move


def known_duration_s(steps: list[dict]) -> float:
    """pose／home 步驟的到位＋停留加總（秒）。gesture 步驟的長度只有 duckd 知道，不算在內。"""
    return round(sum(s.get("duration_s", 0.0) + s.get("hold_s", 0.0) for s in steps if s.get("kind") in ("pose", "home")), 3)


def validate_moves(raw: Any, *, head_limits: HeadLimits | None, gestures: Iterable[str] | None,
                   reserved: dict[str, str] | None = None) -> list[dict]:
    """檢查整張表：每一筆、`id` 不重複、說法不跨筆重複、內建的都還在。不合格丟 `MoveError`（全部原因）。

    `reserved`：別的地方已經用掉的說法（`phrase_key` → 誰在用，例如設定或表情的語音辨識詞，`voice.py`），
    同一句不能同時對到動作和設定。"""
    if not isinstance(raw, list):
        raise MoveError({"_": "對應表要是一個清單"})
    if len(raw) > MOVES_MAX:
        raise MoveError({"_": f"最多 {MOVES_MAX} 筆"})
    gestures = _names(gestures)
    errors: dict[str, str] = {}
    out: list[dict] = []
    ids: dict[str, str] = {}
    owners: dict[str, tuple[str, str]] = {}  # 說法 → (id, 名稱)
    for i, item in enumerate(raw):
        try:
            move = normalize_move(item, head_limits=head_limits, gestures=gestures)
        except MoveError as exc:
            errors.update(exc.errors)
            continue
        if move["id"] in ids:
            errors[f"{move['id']}.id"] = f"代號 {move['id']!r} 重複了（「{ids[move['id']]}」已經用了）"
            continue
        ids[move["id"]] = move["label"]
        for j, p in enumerate(move["phrases"]):
            k = phrase_key(p)
            if reserved and k in reserved:
                errors[f"{move['id']}.phrases[{j}]"] = f"「{p}」已經是{reserved[k]}的語音辨識詞，同一句不能對應兩件事"
            elif k in owners:
                oid, olabel = owners[k]
                errors[f"{move['id']}.phrases[{j}]"] = f"「{p}」已經是「{olabel}」（{oid}）的說法，同一句不能對應兩個動作"
            else:
                owners[k] = (move["id"], move["label"])
        out.append(move)
    for bid in BUILTIN_IDS:
        if bid not in ids and not any(k.startswith(f"{bid}.") for k in errors):
            errors[f"{bid}.id"] = f"內建動作「{_BUILTIN_BY_ID[bid]['label']}」（{bid}）不能刪、不能改代號，只能停用"
    if errors:
        raise MoveError(errors)
    return out


# ---------------------------------------------------------------- 讀
@dataclass(frozen=True)
class MovesView:
    moves: list[dict]  # 合格的（含停用的），照檔案順序；內建缺的補在後面
    revision: int
    problems: tuple[str, ...] = ()
    from_file: bool = False

    def enabled(self) -> list[dict]:
        return [m for m in self.moves if m["enabled"]]

    def by_id(self) -> dict[str, dict]:
        return {m["id"]: m for m in self.moves}

    def public(self) -> list[dict]:
        """給 Nous 的樣子（duckd 放進 hello.capabilities.moves）：只有啟用的，只有名稱與說法。"""
        return [{"name": m["id"], "label": m["label"], "phrases": list(m["phrases"])} for m in self.enabled()]


def _read_doc(path: Path) -> tuple[dict | None, list[str]]:
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None, []
    except OSError as exc:
        return None, [f"{path.name} 讀不到：{exc}；先用內建的對應"]
    try:
        doc = json.loads(text)
    except ValueError as exc:
        return None, [f"{path.name} 不是合法的 JSON（{exc}）；先用內建的對應"]
    if not isinstance(doc, dict) or not isinstance(doc.get("moves"), list):
        return None, [f"{path.name} 的格式不對；先用內建的對應"]
    probs = []
    if isinstance(doc.get("schema_version"), int) and doc["schema_version"] > MOVES_SCHEMA_VERSION:
        probs.append(f"{path.name} 是比較新的格式（schema_version {doc['schema_version']}）；看不懂的欄位會讓那一筆被拿掉")
    return doc, probs


def load_moves(directory: Path | None = None, *, head_limits: HeadLimits | None = None,
               gestures: Iterable[str] | None = None) -> MovesView:
    """讀對應表。永遠不丟例外。

    `gestures` 給了就檢查 gesture 步驟的名稱與自訂 `id` 有沒有和動作庫重名；沒給就不檢查這兩項。

    `head_limits` 給了就順便檢查角度：超出上限的那一筆**拿掉**（不夾限），內建的退回預設；沒給就不檢查角度
    （設定頁在 duckd 沒回報上限時用這個顯示清單）。"""
    directory = Path(directory) if directory else default_dir()
    gestures = _ANY if gestures is None else _names(gestures)
    doc, problems = _read_doc(directory / MOVES_FILE)
    rev = doc.get("revision", 0) if doc else 0
    rev = rev if isinstance(rev, int) and not isinstance(rev, bool) else 0
    if doc is None:
        return MovesView(builtin_moves(), rev, tuple(problems), False)
    # 讀檔時不知道上限就只檢查格式：用「無限大」的上限讓角度那一關通過
    limits = head_limits if head_limits is not None else {j: (float("-inf"), float("inf")) for j in POSE_AXES.values()}
    out: list[dict] = []
    ids: set[str] = set()
    owners: dict[str, str] = {}
    for i, item in enumerate(doc["moves"]):
        try:
            move = normalize_move(item, head_limits=limits, gestures=gestures, where=f"#{i + 1}")
        except MoveError as exc:
            mid = item.get("id") if isinstance(item, dict) else None
            problems.append(f"{MOVES_FILE} 第 {i + 1} 筆（{mid}）不合格：{'；'.join(exc.errors.values())}"
                            + ("；先用內建的預設" if mid in BUILTIN_IDS else "；這一筆先不用"))
            continue
        if move["id"] in ids:
            problems.append(f"{MOVES_FILE} 第 {i + 1} 筆：代號 {move['id']} 重複，後面這筆先不用")
            continue
        dup = [p for p in move["phrases"] if phrase_key(p) in owners]
        if dup:
            problems.append(f"{MOVES_FILE} 第 {i + 1} 筆（{move['id']}）：「{dup[0]}」已經是 {owners[phrase_key(dup[0])]} 的說法；這一筆先不用"
                            + ("（退回內建預設）" if move["builtin"] else ""))
            continue
        ids.add(move["id"])
        owners.update({phrase_key(p): move["id"] for p in move["phrases"]})
        out.append(move)
    for b in builtin_moves():
        if b["id"] in ids:
            continue
        clash = [p for p in b["phrases"] if phrase_key(p) in owners]
        if clash:  # 自訂的一筆佔了內建預設的說法：內建這筆停用，免得一句話兩個動作
            b["enabled"] = False
            b["phrases"] = [p for p in b["phrases"] if phrase_key(p) not in owners] or b["phrases"]
            problems.append(f"內建「{b['label']}」退回預設時，說法「{clash[0]}」已被別筆用了；先停用")
        out.append(b)
        ids.add(b["id"])
    return MovesView(out, rev, tuple(problems), True)


# ---------------------------------------------------------------- 寫
@dataclass
class MovesSaveResult:
    revision: int
    added: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)
    changed: list[str] = field(default_factory=list)

    @property
    def nothing_changed(self) -> bool:
        return not (self.added or self.removed or self.changed)


class MovesStore:
    """對應表的唯一寫入口。和 `Store` 共用資料夾、`history/` 與 `changes.jsonl`。"""

    def __init__(self, directory: Path | None = None, clock=time.time):
        self.directory = Path(directory) if directory else default_dir()
        self.clock = clock
        self._lock = threading.Lock()
        #: 回傳別的地方用掉的說法（`phrase_key` → 誰在用）；設定頁接上語音辨識詞（voice.py），存檔時一起檢查
        self.reserved_phrases = None

    def load(self, head_limits: HeadLimits | None = None, gestures: Iterable[str] | None = None) -> MovesView:
        return load_moves(self.directory, head_limits=head_limits, gestures=gestures)

    def save(self, moves: Any, source: str, *, head_limits: HeadLimits | None, base_revision: int | None = None,
             gestures: Iterable[str] | None, note: str = "", client: str = "") -> MovesSaveResult:
        """整張表換掉。任何一筆不合格就**整批不寫**（`MoveError`，列出每一筆每一欄的原因）。

        `head_limits`：duckd 回報的頭部上限（度）；`None` 時有角度的動作一律存不進去。
        `base_revision`：頁面打開時的版本；檔案在那之後被改過就拒絕（`code="conflict"`）。"""
        if source not in SOURCES:
            raise MoveError({"_": f"不認得的來源 {source!r}"})
        if source not in WRITE_SOURCES:
            raise MoveError({"_": "語音動作的對應只能在設定頁或鴨子本機改"})
        reserved = self.reserved_phrases() if self.reserved_phrases else None
        new = validate_moves(moves, head_limits=head_limits, gestures=gestures, reserved=reserved)
        with self._lock:
            cur = self.load()
            if base_revision is not None and base_revision != cur.revision:
                raise MoveError({"_": "語音動作在你打開頁面之後被別人改過了。重新載入再改一次"}, code="conflict")
            old = cur.by_id()
            nid = {m["id"]: m for m in new}
            result = MovesSaveResult(cur.revision)
            result.added = [i for i in nid if i not in old]
            result.removed = [i for i in old if i not in nid]
            result.changed = [i for i in nid if i in old and old[i] != nid[i]]
            if result.nothing_changed and [m["id"] for m in cur.moves] == list(nid):
                return result
            self._write(cur, new, result, old, source, note, client)
            return result

    def upsert(self, move: Any, source: str, *, head_limits: HeadLimits | None, base_revision: int | None = None,
               gestures: Iterable[str] | None, client: str = "") -> MovesSaveResult:
        """新增或修改一筆（用 `id` 找；新的接在最後）。"""
        cur = self.load()
        mid = move.get("id") if isinstance(move, dict) else None
        moves = [m for m in cur.moves]
        idx = next((i for i, m in enumerate(moves) if m["id"] == mid), None)
        if idx is None:
            moves.append(move)
        else:
            moves[idx] = move
        return self.save(moves, source, head_limits=head_limits, base_revision=base_revision, gestures=gestures,
                         note="upsert", client=client)

    def delete(self, move_id: str, source: str, *, head_limits: HeadLimits | None, base_revision: int | None = None,
               gestures: Iterable[str] | None, client: str = "") -> MovesSaveResult:
        if move_id in BUILTIN_IDS:
            raise MoveError({f"{move_id}.id": f"內建動作「{_BUILTIN_BY_ID[move_id]['label']}」不能刪，只能停用"})
        cur = self.load()
        if move_id not in cur.by_id():
            raise MoveError({f"{str(move_id)[:48]}.id": "沒有這一筆"})
        return self.save([m for m in cur.moves if m["id"] != move_id], source, head_limits=head_limits,
                         base_revision=base_revision, gestures=gestures, note="delete", client=client)

    def set_enabled(self, move_id: str, enabled: bool, source: str, *, head_limits: HeadLimits | None,
                    base_revision: int | None = None, gestures: Iterable[str] | None, client: str = "") -> MovesSaveResult:
        cur = self.load()
        if move_id not in cur.by_id():
            raise MoveError({f"{str(move_id)[:48]}.id": "沒有這一筆"})
        moves = [{**m, "enabled": enabled} if m["id"] == move_id else m for m in cur.moves]
        return self.save(moves, source, head_limits=head_limits, base_revision=base_revision, gestures=gestures,
                         note="enable" if enabled else "disable", client=client)

    def previous(self) -> dict | None:
        for path in reversed(sorted((self.directory / HISTORY_DIR).glob(f"{HISTORY_PREFIX}*.json"))):
            doc, problems = _read_doc(path)
            if doc is not None and not problems:
                return doc
        return None

    def restore_previous(self, source: str, *, head_limits: HeadLimits | None, gestures: Iterable[str] | None,
                         client: str = "") -> MovesSaveResult:
        """還原成上一版。上一版放到現在的上限下不合格（例如上限變小了）就拒絕並說明，不夾限。"""
        prev = self.previous()
        if prev is None:
            raise MoveError({"_": "沒有上一版可以還原"})
        return self.save(prev["moves"], source, head_limits=head_limits, gestures=gestures,
                         note=f"restore moves revision {prev.get('revision')}", client=client)

    # ------------------------------------------------------------ 內部
    def _write(self, cur: MovesView, new: list[dict], result: MovesSaveResult, old: dict, source: str, note: str, client: str) -> None:
        now = self.clock()
        path = self.directory / MOVES_FILE
        try:
            self._keep_history(path, cur)
            rev = cur.revision + 1
            atomic_write_json(path, {"schema_version": MOVES_SCHEMA_VERSION, "revision": rev, "updated_at": round(now, 3),
                                     "updated_by": source, "moves": new})
            result.revision = rev
            nid = {m["id"]: m for m in new}
            changes = {i: {"from": old.get(i), "to": nid.get(i)} for i in (*result.added, *result.removed, *result.changed)}
            if changes or note:
                self._log({"at": round(now, 3), "source": source, "from": client[:64], "note": note, "file": MOVES_FILE,
                           "revision": {"moves": rev}, "changes": {f"moves.{k}": v for k, v in changes.items()}})
        except OSError as exc:
            raise MoveError({"_": f"寫不進 {MOVES_FILE}：{exc}"}, code="io") from exc

    def _keep_history(self, path: Path, cur: MovesView) -> None:
        hist = self.directory / HISTORY_DIR
        hist.mkdir(parents=True, exist_ok=True)
        keep = hist / f"{HISTORY_PREFIX}{cur.revision:06d}.json"
        if path.exists():
            keep.write_bytes(path.read_bytes())
        else:  # 第一次儲存：上一版就是內建的預設
            atomic_write_json(keep, {"schema_version": MOVES_SCHEMA_VERSION, "revision": cur.revision, "moves": builtin_moves()})
        for old in sorted(hist.glob(f"{HISTORY_PREFIX}*.json"))[:-HISTORY_KEEP]:
            old.unlink(missing_ok=True)

    def _log(self, entry: dict) -> None:
        """同 `Store._log`：只留在鴨子本機，不含任何影像或聲音。"""
        path = self.directory / CHANGES_FILE
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except OSError:
            lines = []
        lines.append(json.dumps(entry, ensure_ascii=False, sort_keys=True))
        path.write_text("\n".join(lines[-CHANGES_KEEP:]) + "\n", encoding="utf-8")


__all__ = [
    "MOVES_FILE", "BUILTIN_IDS", "POSE_AXES", "MoveError", "MovesView", "MovesStore",
    "MovesSaveResult", "TESTED_RANGE_DEG", "TEXT_PATTERN", "TOTAL_MAX_S", "bad_char", "builtin_moves", "known_duration_s", "head_limits_from_rad", "load_moves", "normalize_move", "phrase_key",
    "validate_moves",
]
