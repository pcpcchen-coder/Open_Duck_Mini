"""設定的 schema：每一項的型別、預設值、範圍、誰讀它、怎麼生效、目前做到哪。

這個檔案是**唯一**定義設定項目的地方（ADR-0019 §2.1）。只用標準函式庫，鴨子上每個服務都能匯入。

- `status`：`implemented`＝有執行中的程式會讀這一項；`planned`＝還沒有程式讀（頁面顯示但停用）；
  `hardware_missing`＝硬體還沒到（頁面顯示但停用）。後兩種**任何來源都不能寫**，避免做出假開關。
- `apply`：`live`＝服務約 1 秒內自己重新讀取；`restart`＝要重啟 `consumer` 那個服務才生效；
  `next`＝下一次移動或出發才用，正在走的那一次不變。
- `kind`：`preference`＝使用者偏好（存 `settings.json`）；`measurement`＝機體量測值（存 `calibration.json`，
  「回復預設」不會動它）。
- `tighten`：只有隱私設定有。由寬到嚴的值的順序；模型（用說的）只能往後（更嚴）改，設定頁兩個方向都可以（ADR-0006 §3 補記）。

不在這裡、也不能加進來的東西見 `FORBIDDEN_KEY_PARTS`（ADR-0019 §2.6）。
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import Any

SCHEMA_VERSION = 1

STATUSES = ("implemented", "planned", "hardware_missing")
STATUS_LABEL = {"implemented": "已實作", "planned": "規劃中", "hardware_missing": "硬體未到"}

#: 設定的 key 不能含這些字（安全保護、安全上限、腿、扭力、緊急停止不上設定頁）。`tests/test_schema.py` 會檢查。
#: 例外：`legs.limit.*`（腿的上下限，只能收緊；ADR-0019 補充 2026-12-01）可以有 "leg"；
#: `VOLT_KEYS` 這五項可以有 "volt"、`MOVE_LIMIT_KEYS` 這三項可以有 "limit_"（使用者 2027-01-01 決定；ADR-0019 補充）。其他項目照擋。
FORBIDDEN_KEY_PARTS = (
    "safety", "estop", "torque", "leg", "kp", "offset", "temp", "volt", "lease", "fall", "limit_", "hard_cap", "walk", "gait",
)

#: 可以調的電壓門檻，只有這五項（最後一項 2027-01-02 加）。過熱、傾斜、Pi 欠壓等保護仍然不上設定頁。
VOLT_KEYS = ("power.voice_start_volt", "power.nav_start_volt", "power.drive_stop_volt", "power.refuse_volt", "power.auto_off_volt")
#: 用說的移動，每次最多走多遠、轉多少。只有這三項；搖桿、導航、速度的硬上限不在這裡。
MOVE_LIMIT_KEYS = ("motion.voice_forward_limit_cm", "motion.voice_backward_limit_cm", "motion.voice_turn_limit_deg")
#: 只能在設定頁改、用說的與模型都不能改的項目 → 顯示的名稱
PAGE_ONLY = {**{k: "電壓門檻" for k in VOLT_KEYS}, "power.auto_off": "電量過低時自動關機", **{k: "用說的移動上限" for k in MOVE_LIMIT_KEYS}}

#: 眼睛表情代號（`duck_eyes.EXPRESSIONS`）。duck_eyes 需要 numpy，這裡不匯入；測試會核對兩邊一致。
EXPRESSIONS = (
    "neutral", "happy", "joy", "love", "sad", "sorry", "grumpy", "surprised", "scared", "sleepy", "sleeping", "waking",
    "curious", "confused", "thinking", "listening", "speaking", "focused", "dizzy", "proud", "worried", "low_battery",
    "charging", "greeting", "wink",
)
#: Nous 可以叫的表情（`duck_eyes.policy.NOUS_ALLOWED`）：社交回應，不代表鴨子的實際狀態。
SOCIAL_EXPRESSIONS = (
    "neutral", "happy", "joy", "love", "sad", "sorry", "grumpy", "surprised", "curious", "confused", "thinking", "proud",
    "greeting", "wink", "sleepy",
)
#: 外環（`duck_eyes.status`）。duck_eyes 需要 numpy，這裡不匯入；測試會核對兩邊一致。
RING_WIDTH_MIN, RING_WIDTH_MAX, RING_WIDTH_DEFAULT = 7, 15, 7
RING_LEVEL_MIN = 0.3
RING_PALETTES = (("standard", "標準（綠／暖白／紅／黃）"), ("soft", "柔和（同色系、比較淡）"), ("warm", "暖色（橘／琥珀／紅／黃）"))
#: presence 狀態 → 預設表情（`duckd.presence.EXPRESSION`）；測試會核對兩邊一致。
PRESENCE_DEFAULT_EXPRESSION = {
    "idle": "neutral", "wake": "surprised", "listening": "listening", "thinking": "thinking", "speaking": "speaking",
    "working": "focused", "error": "confused", "sleeping": "sleeping",
}
PRESENCE_LABEL = {
    "idle": "待機", "wake": "被叫醒", "listening": "聽你說話", "thinking": "思考中", "speaking": "說話中", "working": "處理中",
    "error": "出錯", "sleeping": "睡覺",
}

SECTIONS = (
    ("features", "功能開關", "打開或關掉鴨子的各項行為。"),
    ("audio", "語音與聲音", "喇叭音量（對話也會跟著變）、提示音、表情音效、喚醒詞、喚醒後等你開口的時間。夜間時段目前只用在表情音效；變聲還不能設定。"),
    ("hearing", "聽聲轉頭門檻", "多大聲才算有人說話、轉頭前要等多久、多久沒聲音就回正。"),
    ("servos", "舵機", "所有舵機的設定都在這裡：每一軸最多轉到哪裡、頭轉多快、接手後能離開多遠、休息姿勢。"
                       "各軸的上下限只能在程式的安全上限內調小（ADR-0009 §2.5、ADR-0019）；要放大得改程式。"),
    ("head", "頭部動作", "對話時頭部小動作的幅度。"),
    ("motion", "移動", "鴨子走多快，以及用說的一次最多走多遠。速度分成搖桿、用說的、導航三種，只管前進與後退，不改原地轉的速度（搖桿的轉向上限例外，會跟著變）。傾斜、前方有東西時的停車寫在程式裡，"
                       "不能從這裡關掉或調整；低電壓停車的門檻在「電壓門檻」。控制台的「操控」頁也能改，改的是同一個值。"),
    ("power", "電壓門檻", "舵機電池低到多少時，鴨子不出發、停車、把頭放下。由高到低通常是：出發前 → 行駛中停車 → 安全門檻 → 自動關機。"
                       "出力時電壓會往下掉（實機約 0.3 V），所以出發前的電壓最好比行駛中停車高 0.3 V 以上，不然剛出發就會停。"
                       "出發前與行駛中停車設得比安全門檻低就不會起作用，會標出來。「快沒電預警電壓」在「眼睛」，只是提醒、不擋動作。"
                       "每一項的可調範圍都是我們自訂的。不能調的：低於 6.0 V 舵機自動關掉出力（舵機型號頁寫 6～7.4 V）、"
                       "Pi 供電不足停車、過熱、傾斜。電池保護板在幾伏會切斷電源，賣家沒寫，我們不知道。"),
    ("eyes", "眼睛", "兩片 GC9A01 圓形螢幕：各個對話狀態用哪個表情、外環的樣子、畫面亮度、每秒畫幾幀。"
                     "「鏡頭開著」的青色外環不能從這裡關掉或調到看不見（ADR-0006 §2.1、§4.2）。"),
    ("camera", "鏡頭", "鏡頭可以用在哪些事。總開關在「隱私」分區的「鏡頭」，關掉它，這裡的功能全部停。"
                       "鏡頭開著時眼睛一定有青色外環，沒有開關。"),
    ("projector", "投影", "鴨子用接在 HDMI 的投影機，把畫面投在地面上。第一次用：打開總開關、存檔，在這一區最下面投測試圖，"
                          "再把方向、梯形、比例調到圖是正的、圓是圓的。測試圖投著時，每次存檔畫面會跟著變。還沒接過真的投影機。"),
    ("memory", "記憶", "在鴨子旁邊請它記住的事。資料存在 Mac 上的 Nous，不存在鴨子上。"
                       "開著時，對話用到的記憶內容會送到雲端的語音模型，鴨子念出來時旁邊的人也聽得到。"
                       "這一頁沒有密碼，家裡 Wi-Fi 上的人都能開關；用說的只能關。這裡看不到、也不能刪除記住的內容。"),
    ("privacy", "隱私", "這一頁沒有密碼，家裡 Wi-Fi 上的人都能開關這些項目（使用者 2026-12-27 決定）。用說的只能關，不能打開。"),
    ("calibration", "機體量測值", "跟這隻鴨子的組裝有關的量測結果，不是偏好。「回復預設」不會動到這一區。"),
)


class SettingError(ValueError):
    """一個值不合格。訊息是給使用者看的中文。"""


@dataclass(frozen=True)
class Setting:
    key: str
    section: str
    label: str
    type: str  # bool | number | int | enum | time
    default: Any
    description: str
    status: str = "implemented"
    #: 哪個服務讀它（systemd 單元名稱；導航是 `NAV`，不是服務）。`planned`／`hardware_missing` 的是 None。
    consumer: str | None = None
    apply: str = "live"  # live | restart | next
    kind: str = "preference"  # preference | measurement
    min: float | None = None
    max: float | None = None
    step: float | None = None
    unit: str = ""
    choices: tuple[tuple[str, str], ...] = ()  # (值, 顯示名稱)
    #: 除了 `consumer` 還有哪些服務要讀它。每一個都回報了才算「已生效」。
    also: tuple[str, ...] = ()
    #: 過渡期：設定檔**沒寫**時，服務照自己的啟動參數（`reader.View.pick`）。頁面顯示服務回報的實際值，不顯示預設。
    args_fallback: bool = False
    #: 為什麼還不能用（`planned`／`hardware_missing` 必填）。
    blocked_by: str = ""
    #: 隱私設定：由寬到嚴的值。空的＝不是隱私設定。
    tighten: tuple[Any, ...] = ()
    advanced: bool = False
    #: 預設值、範圍的依據（驗證紀錄或 ADR）。
    basis: str = ""
    extra: dict = field(default_factory=dict)

    @property
    def readers(self) -> tuple[str, ...]:
        """要讀這一項的所有服務。"""
        return ((self.consumer,) if self.consumer else ()) + self.also

    @property
    def writable(self) -> bool:
        return self.status == "implemented"

    def validate(self, value: Any) -> Any:
        """檢查並回傳正規化後的值；不合格丟 SettingError。**不夾限**：超出範圍就是錯，不偷偷改掉。"""
        t = self.type
        if t == "bool":
            if not isinstance(value, bool):
                raise SettingError(f"{self.label}：要是開或關")
            return value
        if t in ("number", "int"):
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
                raise SettingError(f"{self.label}：要是數字")
            if t == "int":
                if float(value) != int(value):
                    raise SettingError(f"{self.label}：要是整數")
                value = int(value)
            else:
                value = float(value)
            if (self.min is not None and value < self.min) or (self.max is not None and value > self.max):
                raise SettingError(f"{self.label}：{value:g} 超出範圍 {self.min:g}～{self.max:g}{self.unit}")
            return value
        if t == "enum":
            allowed = [c[0] for c in self.choices]
            if value not in allowed:
                raise SettingError(f"{self.label}：{value!r} 不在可選的值裡（{'、'.join(map(str, allowed))}）")
            return value
        if t == "time":
            if not isinstance(value, str) or not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", value):
                raise SettingError(f"{self.label}：時間格式要是 HH:MM")
            return value
        raise SettingError(f"{self.label}：不認得的型別 {t}")

    def clamp(self, value: Any) -> Any:
        """把數字夾進範圍（只給服務端「檔案裡的值不合格時退回安全值」用；儲存時不用它）。"""
        if self.type in ("number", "int") and isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value):
            lo = self.min if self.min is not None else value
            hi = self.max if self.max is not None else value
            v = min(max(value, lo), hi)
            return int(v) if self.type == "int" else float(v)
        return self.default

    def is_looser(self, old: Any, new: Any) -> bool:
        """隱私設定：new 比 old 寬鬆嗎？（不是隱私設定一律 False）"""
        if not self.tighten or old not in self.tighten or new not in self.tighten:
            return False
        return self.tighten.index(new) < self.tighten.index(old)

    def public(self) -> dict:
        d = {
            "key": self.key, "section": self.section, "label": self.label, "type": self.type, "default": self.default,
            "description": self.description, "status": self.status, "status_label": STATUS_LABEL[self.status],
            "consumer": self.consumer, "apply": self.apply, "kind": self.kind, "unit": self.unit, "writable": self.writable,
            "blocked_by": self.blocked_by, "privacy": bool(self.tighten), "args_fallback": self.args_fallback, "advanced": self.advanced, "basis": self.basis,
        }
        if self.type in ("number", "int"):
            d.update(min=self.min, max=self.max, step=self.step)
        if self.choices:
            d["choices"] = [{"value": v, "label": lab} for v, lab in self.choices]
        if self.tighten:
            d["tighten"] = list(self.tighten)
        if self.extra:
            d["extra"] = self.extra
        return d


DUCKD, DOA, VOICE, CONSOLE = "duckd", "duck-doa", "duck-voice", "duck-console"
#: 鏡頭服務（`duck_perception.camera_service`）。每秒讀設定檔，回報在 `applied/duck-camera.json`。
CAMERA = "duck-camera"
#: 導航（`duck_nav`）不是常駐服務：每趟出發前自己讀設定檔，不會回報「已生效」（`status.effects`）。
NAV = "duck-nav"
_VOICE_TEST = "2026-11-26 語音服務實機紀錄（docs/validation/voice-duck-side-2026-11-26.md）"
_HW_TEST = "2026-11-26 實機頭部與聽聲轉頭測試（docs/validation/duckd-head-hardware-2026-11-26.md）"


def _expr_choices(state: str) -> tuple[tuple[str, str], ...]:
    """這個 presence 狀態可以選的表情：社交表情＋它自己的預設。

    代表鴨子實際狀態的表情（沒電、充電、聽、說…）不能指給別的狀態，否則會顯示沒發生的事（誠實規則）。
    """
    names = list(SOCIAL_EXPRESSIONS)
    default = PRESENCE_DEFAULT_EXPRESSION[state]
    if default not in names:
        names.insert(0, default)
    return tuple((n, n) for n in names)


def _build() -> tuple[Setting, ...]:
    s: list[Setting] = []
    add = s.append

    # ------------------------------------------------------------ 功能開關
    add(Setting("features.awake_head_up", "features", "醒著時段頭抬著", "bool", True,
                "開著：醒著時段（頭部動作的「醒著時段開始／結束」）沒事時頭在對話姿勢、偶爾東張西望（不是平視）；"
                "沒人叫也自己出力、整天抬著，在不在充電座上都一樣，直到電池偏低（「快沒電警示」的電壓）、過熱或其他頭部保護才放下。抬了多久不影響。"
                "沒人看著時頭頸也會一直出力。"
                "頭自己出力還要「對話時讓頭出力」也開著。關著：和以前一樣，沒事時平視、對話後照時間放下。",
                consumer=DUCKD, basis="ADR-0031（草案）；使用者 2026-12-21「可以，直接做」「抬到電壓偏低才放下」（整合線轉述）；只有單元測試，沒有實機"))
    add(Setting("features.head_auto_engage", "features", "對話時讓頭出力", "bool", False,
                "開著：對話開始（被叫醒、在聽、在想、在說）時 duckd 接手頭頸 4 顆舵機，頭才會跟著對話動；"
                "對話結束 2 分鐘後放開：頭回到接手時的位置，扭力保持、duckd 繼續看電壓與溫度；再 10 分鐘沒有對話（或低電壓、過熱）就慢慢放到「休息姿勢」（機體量測值）再放鬆。只碰頭部，腿不動。"
                "舵機控制台連著匯流排、緊急停止、低電壓或過熱時不會接手（30 秒後再試）。關著：頭不會自己出力。",
                consumer=DUCKD, basis="ADR-0014 補充 §A（2026-11-28）；只在 mock 上測過，實機還沒驗證"))
    add(Setting("features.track_sound", "features", "聽聲轉頭", "bool", True,
                "有人說話時把頭轉向聲音。只在對話中（被叫醒、在聽、在想、在說）才轉，對話外頭停在原地。"
                "關掉後 Nous 要求聽聲轉頭會被拒絕，正在進行的也會停。",
                consumer=DUCKD, basis=_HW_TEST))
    add(Setting("features.ignore_behind_docked", "features", "充電時忽略背後的聲音", "bool", True,
                "鴨子在家充電時，對話中不轉向頭轉不到的方向（背後與側後方）傳來的聲音，例如電視的聲音；被叫醒時也一樣。"
                "代價：這時站在鴨子背後說話，頭不會轉過去。喚醒詞照樣聽得到。離開充電座、或不知道有沒有在充電時，照舊跟著聲音轉。"
                "有沒有在充電看充電座的智慧插座（由 Nous 送來）。",
                consumer=DUCKD, basis="使用者 2026-12-24「當鴨子在家充電時，忽略背後聲音！」；只有單元測試（mock），沒有實機"))
    add(Setting("features.gestures", "features", "具名動作（點頭、搖頭、歪頭、張望）", "bool", True,
                "Nous 可以要求鴨子做動作庫裡的動作。關掉後一律拒絕。", consumer=DUCKD))
    add(Setting("features.presence_head_motion", "features", "對話時的頭部小動作", "bool", True,
                "被叫醒抬頭、聽的時候歪頭、思考時慢慢左右擺、出錯時搖一下、睡覺時低頭。關掉後這些狀態下頭回正不動，眼睛表情照常。",
                consumer=DUCKD))
    add(Setting("features.speaking_bob", "features", "說話時跟著音量點頭", "bool", True,
                "鴨子說話時頭隨著實際播出的音量小幅點動。關掉後說話時頭不動。", consumer=DUCKD))
    add(Setting("features.voice_move", "features", "用說的短距離移動", "bool", True,
                "開著：用喚醒詞叫醒鴨子後，可以說「往前 10 公分」「右轉 90 度」，履帶會馬上動。每次前進最多 0.5 公尺、後退 0.2 公尺、"
                "原地轉 180 度，慢速；說「停」會停。鴨子放在桌上時請先關掉：沒有防撞，不會避開桌邊，後退時看不到後面。"
                "在地上、旁邊有人時才用。行駛噪音下說「停」會漏聽多少還沒量過。行駛中關掉會停車。關著：一律拒絕，頭的動作不受影響。",
                consumer=DUCKD, basis="ADR-0034；使用者 2026-12-24 決定預設開（整合線轉述）；只有單元測試（mock），沒有實機"))
    add(Setting("features.track_face", "features", "看著說話的人", "bool", True,
                "用鏡頭找到人臉，頭跟著轉。", status="planned",
                blocked_by="鏡頭裝好了，但鏡頭服務目前只會送「有沒有看到臉、大概在哪一邊」，沒有送轉頭要用的角度；也沒有程式讀這個開關。"
                           "頭跟著臉轉只用合成資料測過，沒有在鴨子上試過"))
    add(Setting("features.wake_word", "features", "喚醒詞", "bool", True,
                "聽到喚醒詞才開始對話。關掉後語音服務不開麥克風，叫不醒鴨子。", consumer=VOICE, basis=_VOICE_TEST))
    add(Setting("features.sound_effects", "features", "對話提示音", "bool", True,
                "被叫醒時的「開始聽」、沒聽到人說話的「聽完了」、連不上 Nous 的提示音。表情換了時的音效另外由下面的「表情音效」管。",
                consumer=VOICE, basis=_VOICE_TEST))
    add(Setting("features.low_battery_alert", "features", "快沒電時眼睛警示", "bool", True,
                "舵機電池到了「眼睛」分區的快沒電預警電壓，眼睛每 60 秒插播 5 秒「沒電了」；到「電壓門檻」的安全門檻真的低電壓時改成每 20 秒。"
                "不打斷喚醒、聆聽與說話（預警時整段對話都不插）。第一次預警、進入低電壓時會提示「沒電了」的音效，"
                "播不播照「表情音效」的規則（那個開關、本機靜音、對話中、夜間、這個音效 5 分鐘冷卻）。"
                "只看舵機電池（Pi 的電源沒有電量偵測）；頭放鬆休息時由舵機控制台每 3 分鐘讀一次，沒有在充電而且連續兩次低於預警電壓就觸發"
                "（休息時段只有眼睛和通知，不出聲）。調校模式時讀不到，不會新觸發。已經觸發的會保留到再讀到電壓恢復為止。",
                consumer=DUCKD, basis="ADR-0012 補充（2026-12-05）；單元測試，沒有在實機上觸發過"))
    add(Setting("features.expression_sounds", "features", "表情音效", "bool", False,
                "眼睛換到有音效的表情時（例如開心→「呱呱！」），從鴨子的喇叭播一個短音效。只有 Nous 刻意叫的表情才會播；"
                "說話時跟著那句話換的表情不播。對話中一律不播（不蓋住說話、不被當成你在說話），夜間時段也不播（可以在「語音與聲音」改）。"
                "預設關：這些音效還沒有人在鴨子喇叭上聽過，請先在「眼睛」分區最下面的表情卡片試聽。",
                consumer=VOICE, basis="ADR-0024；單元測試，沒有在鴨子喇叭上播過"))

    # ------------------------------------------------------------ 語音與聲音（duck-voice 服務）
    add(Setting("audio.speaker_volume", "audio", "喇叭音量（對話與提示音）", "int", 100,
                "鴨子喇叭的硬體音量：和 Nous 對話的聲音、本機提示音都會跟著變。100＝喇叭本身的最大音量；0＝喇叭沒有聲音"
                "（連安全提示也聽不到）。百分比照聽感換算，50 大約是聽起來一半大聲。改了之後幾秒內生效，不用重啟。",
                consumer=VOICE, min=0, max=100, step=5, unit="%",
                basis="喇叭（CD002-AUDIO）的硬體音量 PCM，由語音服務用 amixer 設定並回讀；2026-11-28 部署前機上是 100%。"
                      "沒有量過聲壓"))
    add(Setting("audio.volume", "audio", "提示音音量", "number", 0.2,
                "鴨子本機提示音（被叫醒的「嘟嘟」等）的音量（線性增益），不會超過下面的上限。對話的聲音不受這一項影響，"
                "請用上面的「喇叭音量」。", consumer=VOICE, min=0.0, max=1.0, step=0.05,
                basis="保守初值；沒有量過聲壓。" + _VOICE_TEST))
    add(Setting("audio.volume_cap_day", "audio", "提示音音量上限", "number", 0.5,
                "鴨子本機提示音的線性增益上限。", consumer=VOICE,
                min=0.0, max=0.5, step=0.05, basis="ADR-0010 §7；duck_audio.playback.GateConfig 的初始值，未校準"))
    add(Setting("audio.expression_volume", "audio", "表情音效音量", "number", 0.3,
                "表情音效的音量（線性增益），一樣不會超過「提示音音量上限」；每個音效還有自己的大小等級（小、中）。"
                "對話的聲音不受影響。", consumer=VOICE, min=0.0, max=1.0, step=0.05,
                basis="ADR-0024 §2.4；保守初值，沒有量過聲壓"))
    add(Setting("audio.expression_night_quiet", "audio", "夜間時段不播表情音效", "bool", True,
                "在下面的夜間時段內不播表情音效（設定頁的試聽照樣可以播）。", consumer=VOICE, basis="ADR-0024 §2.4、ADR-0006 §5"))
    add(Setting("audio.volume_cap_night", "audio", "夜間音量上限", "number", 0.15,
                "夜間時段的音量上限。", status="planned", blocked_by="夜間模式的排程還沒做（ADR-0006 待決第 4 項），目前一律用白天上限",
                min=0.0, max=0.15, step=0.05, basis="ADR-0010 §7；初始值，未校準"))
    _night = ("用鴨子（Pi）的本地時間。目前只有「表情音效」照這個時段停播；夜間音量上限、提示音與其他夜間行為還沒接"
              "（ADR-0006 待決第 4 項）。開始和結束設成一樣＝沒有夜間時段。")
    add(Setting("audio.night_start", "audio", "夜間開始", "time", "22:00", "夜間時段開始的時間。" + _night, consumer=VOICE,
                basis="ADR-0006 §5 的預設時段；ADR-0024"))
    add(Setting("audio.night_end", "audio", "夜間結束", "time", "07:00", "夜間時段結束的時間（可以跨午夜）。" + _night, consumer=VOICE,
                basis="ADR-0006 §5 的預設時段；ADR-0024"))
    add(Setting("audio.mute", "audio", "本機靜音", "bool", False, "擋下鴨子本機的提示音與表情音效（包括試聽）。擋不到對話的聲音（Chromium 直接播的）；要讓對話小聲，調「喇叭音量」。", consumer=VOICE))
    why_voice = "路線 2 不適用：對話的聲音由 Pi 上的 Chromium 直接播出，不經過鴨子的變聲（使用者 2026-11-26 決定走路線 2）"
    add(Setting("audio.voice_changer", "audio", "變聲方式", "enum", "phase_vocoder",
                "把 Nous 的聲音變成鴨子的聲音的演算法。", status="planned", blocked_by=why_voice,
                choices=(("delay_line", "延遲線（省運算，延遲 20 ms）"), ("phase_vocoder", "相位聲碼器（可控共振峰，延遲 53 ms）"))))
    add(Setting("audio.voice_semitones", "audio", "音高平移", "number", 5.0, "聲音升高幾個半音。候選是 +3、+5、+7。",
                status="planned", blocked_by=why_voice, min=0.0, max=7.0, step=1.0, unit=" 半音", basis="ADR-0010 §4 的候選值"))
    add(Setting("audio.voice_formant_ratio", "audio", "共振峰比例", "number", 1.0, "1.0＝保留原本的共振峰；大於 1 聽起來身體比較小。",
                status="planned", blocked_by=why_voice, min=1.0, max=1.2, step=0.01, basis="audio-2026-11-25 驗證紀錄的候選值"))
    add(Setting("audio.wake_keyword", "audio", "喚醒詞", "enum", "YAZI_EN", "用哪一句叫醒鴨子。改了之後幾秒內生效。",
                consumer=VOICE, basis="使用者 2026-11-26 決定先用「Hello 鴨子」與「Hey 鴨子」，之後可能換。清單在 robot/audio/config/wake_keywords.json；" + _VOICE_TEST,
                choices=(("YAZI_EN", "Hello 鴨子／Hey 鴨子（兩句都可以）"), ("HELLO_YAZI", "只有 Hello 鴨子"), ("HEY_YAZI", "只有 Hey 鴨子"),
                         ("HEY_DUCK", "Hey Duck"), ("HELLO_DUCK", "Hello Duck"),
                         ("HEY_NOUS", "Hey Nous（和 Nous 其他終端相同）"), ("HELLO_NOUS", "Hello Nous（和 Nous 其他終端相同）"))))
    add(Setting("audio.wake_sensitivity", "audio", "喚醒門檻倍數", "number", 1.0,
                "把喚醒詞的門檻乘上這個倍數。調高比較不會誤喚醒、但比較難叫醒；調低比較好叫醒、但比較容易誤喚醒。改了之後幾秒內生效。",
                consumer=VOICE, min=0.5, max=3.0, step=0.1,
                basis="使用者 2026-12-26 看過現場實測後決定改用台灣口音寫法＋16 條搜尋路徑，倍數以實測用的 1.0 為預設。"
                      "同一批 40 次聽到 24 次，改之前是 12 次；開電視 5 分鐘 0 次誤觸發（docs/validation/wake-word-live-2026-12-26.md）"))
    add(Setting("audio.wake_holdoff_s", "audio", "叫醒後多久內不再聽喚醒詞", "number", 8.0,
                "叫醒一次之後，這段時間內不再偵測喚醒詞（對話由語音終端接手）。有對話狀態回報時，對話期間本來就不偵測。",
                consumer=VOICE, min=2.0, max=60.0, step=1.0, unit=" 秒", advanced=True))
    add(Setting("audio.wake_silence_s", "audio", "喚醒後等你開口的時間", "int", 10,
                "鴨子說完「我在」、開始聽之後，這麼久沒聽到人開口就結束這次通話。"
                "時間越長，被誤喚醒時麥克風的聲音送到 Nous 的時間也越長（隱私上的代價）。"
                "計時的是 Nous：duckd 改值後約 1 秒內重送 hello 告訴 Nous，Nous 從下一次喚醒開始用，正在進行的通話不變；"
                "Nous 在自己的 hello 回報它在用的秒數才算「已生效」，舊版 Nous 不認得這一項，照它自己的預設（10 秒）。",
                consumer=DUCKD, min=10, max=60, step=1, unit=" 秒",
                basis="使用者 2026-12-04 要求放到設定頁、可調 10～60 秒；原本 Nous 寫死 5 秒，叫醒抬頭約 4 秒會把時間吃掉"))
    add(Setting("features.voice_terminal", "features", "語音終端（鴨子上的 Nous 頁面）", "bool", True,
                "讓鴨子自己的麥克風與喇叭和 Nous 對話。", status="planned",
                blocked_by="Pi 上無螢幕的 Chromium 已確認拿得到麥克風，但還沒有真的連 Nous、出聲測過（要你在場）；啟動它的服務也還沒做"))

    # ------------------------------------------------------------ 聽聲轉頭門檻
    add(Setting("hearing.min_speech_energy", "hearing", "語音能量門檻", "number", 200000.0,
                "麥克風陣列回報的語音能量要超過這個值才算有人說話。調高可以濾掉遠處或小聲的聲音；0＝晶片認為有語音就算。",
                consumer=DOA, min=0.0, max=5000000.0, step=10000.0, basis=_HW_TEST + "：依一場錄到的資料選 2e5，這個值本身還沒有在實機上驗證過"))
    add(Setting("hearing.settle_s", "hearing", "頭停穩後等多久才再聽", "number", 1.0,
                "頭在動、或剛停下不到這個時間，收到的方位全部丟掉（舵機的聲音會被麥克風當成有人說話）。太短頭會來回擺。"
                "一定要比下面的「方位視窗」長 0.1 秒以上。",
                consumer=DUCKD, min=0.6, max=5.0, step=0.1, unit=" 秒", basis=_HW_TEST + "：0.5 秒會來回擺，改成 1.0"))
    add(Setting("hearing.recenter_s", "hearing", "多久沒聲音就回正", "number", 8.0,
                "這麼久沒有聽到聲音，頭轉回正前方。", consumer=DUCKD, min=2.0, max=60.0, step=1.0, unit=" 秒"))
    add(Setting("hearing.deadzone_deg", "hearing", "不動的範圍（死區）", "number", 8.0,
                "新的聲音方向和目前的頭部方向差不到這個角度就不動，避免說話的人稍微晃動頭就跟著抖。",
                consumer=DUCKD, min=2.0, max=30.0, step=1.0, unit="°"))
    add(Setting("hearing.min_confidence", "hearing", "方位信心下限", "number", 0.3,
                "方位的信心（主要方向占語音樣本的比例）低於這個值就不採用。", consumer=DUCKD, min=0.0, max=1.0, step=0.05, advanced=True))
    add(Setting("hearing.window_s", "hearing", "方位視窗", "number", 0.5,
                "聲源方位服務用最近這段時間的語音樣本估方向。", consumer=DOA, min=0.2, max=2.0, step=0.1, unit=" 秒", advanced=True))
    add(Setting("hearing.min_speech_samples", "hearing", "視窗內最少語音樣本數", "int", 4,
                "視窗內有語音的樣本少於這個數就不送方位（每秒取樣 20 次）。", consumer=DOA, min=1, max=20, step=1, advanced=True))
    add(Setting("hearing.cluster_tolerance_deg", "hearing", "方向分群的容許角度", "number", 25.0,
                "角度差在這個範圍內的樣本算同一個方向。", consumer=DOA, min=5.0, max=60.0, step=1.0, unit="°", advanced=True))
    add(Setting("hearing.speech_source", "hearing", "怎麼判斷有語音", "enum", "energy",
                "energy＝看語音能量（即時）。flag＝看晶片的語音旗標（聲音停了還會停留 2–3 秒，頭會被自己的舵機聲帶著跑，只留作對照）。",
                consumer=DOA, choices=(("energy", "語音能量（建議）"), ("flag", "語音旗標（對照用）")), advanced=True, basis=_HW_TEST))

    # ------------------------------------------------------------ 頭部動作
    add(Setting("head.speed_deg_s", "servos", "頭部最高角速度", "number", 30.0,
                "頭每秒最多轉幾度。duckd 內建的硬上限是 90°/s，這裡最多只能設到 60。",
                consumer=DUCKD, apply="restart", min=5.0, max=60.0, step=5.0, unit="°/s",
                basis="30°/s 是 2026-11-25 無人看顧時的規定（duckd/limits.py）；模擬量測還沒做"))
    add(Setting("head.window_deg", "servos", "頭部活動範圍（接手位置 ±）", "number", 15.0,
                "每一軸只能在 duckd 接手時的位置 ± 這個角度內活動。各軸能轉到哪裡另外由下面的上下限決定；"
                "要讓頭左右轉超過 ±45°，這一項也要放大。",
                consumer=DUCKD, apply="restart", min=5.0, max=180.0, step=1.0, unit="°",
                basis="預設 ±15° 是 2026-11-25 無人看顧時的規定；可調到 180°（2026-12-01 使用者要求放大上限）"))
    # 各軸的上下限（2026-12-01 使用者要求可以放大）：可調範圍＝機構模型的極限（上游 robot.xml 往內縮 2°，
    # duckd/limits.head_range_max）；預設＝原本的安全值（limits.default_head_range：ADR-0009 §2.5 與 robot.xml 的交集，
    # 頭左右 ±45°）。不改就和以前一樣。duckd 的 tests/test_settings_in.py 核對兩邊一致。
    _LIM_BASIS = ("預設是原本的安全值（duckd/limits.py，ADR-0009 §2.5；頭左右 ±45° 是 2026-11-29 使用者要求）；"
                  "可以放大到上游 robot.xml 的關節範圍往內縮 2°（2026-12-01 使用者要求）")
    for joint, lo, hi, d_lo, d_hi, lo_label, hi_label, desc in (
        ("neck_pitch", -18.0, 63.0, -18.0, 63.0, "脖子：最低（往前伸）", "脖子：最高（往後仰）",
         "脖子俯仰。負＝往前伸、正＝往後仰（2026-11-29 實機確認）。休息姿勢不受這個限制。"),
        ("head_pitch", -43.0, 43.0, -43.0, 17.2, "頭上下：最低（低頭）", "頭上下：最高（抬頭）",
         "頭上下。負＝低頭、正＝抬頭（2026-11-26 實機確認）。抬頭超過 +17.2° 還沒在實機試過。"),
        ("head_yaw", -158.0, 158.0, -45.0, 45.0, "頭左右：最右", "頭左右：最左",
         "頭左右。負＝往鴨子自己的右、正＝往左（2026-11-26 實機確認）。超過 ±45° 還沒在實機試過：轉太多可能拉到眼睛螢幕的線"
         "（線被拉到時螢幕會黑掉），放大前先看線的餘長；也要把「頭部活動範圍（接手位置 ±）」放大，才轉得到。"),
        ("head_roll", -28.0, 28.0, -28.0, 28.0, "頭側傾：往右倒", "頭側傾：往左倒",
         "頭側傾。負＝頭頂往鴨子的右邊倒、正＝往左邊倒（2026-11-26 實機確認）。"),
    ):
        for end, label, default in (("min", lo_label, d_lo), ("max", hi_label, d_hi)):
            add(Setting(f"head.limit.{joint}.{end}_deg", "servos", label, "number", default,
                        desc + "duckd 讓頭動的所有來源（Nous 的指令、語音動作、試播、對話小動作、聽聲轉頭）都照這個夾限；"
                        "舵機控制台用它自己的頭部範圍，不受這裡影響。範圍的兩端是機構模型的極限，不能再大。"
                        "最低要比最高小，不然這一軸用預設值。改了要重啟 duckd。",
                        consumer=DUCKD, apply="restart", min=lo, max=hi, step=0.1, unit="°", basis=_LIM_BASIS))
    # 腿 10 顆：上游 robot.xml 的範圍往內縮 2°（和舵機控制台、duckd 的 --legs 一樣；duckd/limits.py ROBOT_XML_LEG_RANGE）。
    # 只能收緊。舵機控制台與 duckd 的蹲低／起立照這個夾限；上游的走路程式（runtime）不讀這裡。
    _LEG_BASIS = "程式的安全上限：上游 robot.xml 的關節範圍往內縮 2°（舵機控制台 joints.py、duckd/limits.py）"
    for joint, zh, lo, hi in (
        ("left_hip_yaw", "左髖・左右轉", -28.0, 28.0), ("left_hip_roll", "左髖・側擺", -23.0, 23.0),
        ("left_hip_pitch", "左髖・前後擺", -68.0, 28.0), ("left_knee", "左膝", -88.0, 88.0), ("left_ankle", "左踝", -88.0, 88.0),
        ("right_hip_yaw", "右髖・左右轉", -28.0, 28.0), ("right_hip_roll", "右髖・側擺", -23.0, 23.0),
        ("right_hip_pitch", "右髖・前後擺", -28.0, 68.0), ("right_knee", "右膝", -88.0, 88.0), ("right_ankle", "右踝", -88.0, 88.0),
    ):
        for end, word, default in (("min", "最小（負的那一邊）", lo), ("max", "最大（正的那一邊）", hi)):
            add(Setting(f"legs.limit.{joint}.{end}_deg", "servos", f"{zh}：{word}", "number", default,
                        f"{zh}（{joint}）能轉到的範圍。舵機控制台與 duckd 的蹲低／起立都照這個夾限；上游的走路程式不讀這裡。"
                        "範圍一定要包含站姿，不然舵機控制台不採用這一軸（設定頁會說明）。最小要比最大小。改了要重啟舵機控制台（duck-console）。",
                        consumer=CONSOLE, apply="restart", min=lo, max=hi, step=0.1, unit="°", basis=_LEG_BASIS))
    _awake_basis = "ADR-0031（草案）；使用者 2026-12-21「可以，直接做」「抬到電壓偏低才放下」（整合線轉述）；只有單元測試，沒有實機"
    add(Setting("head.awake_start", "head", "醒著時段開始", "time", "06:00",
                "醒著時段：頭自己抬著、在對話姿勢偶爾東張西望，直到電池偏低、過熱或其他頭部保護才放下。其餘時間是休息時段，"
                "照「沒有對話多久後頭放到休息姿勢」放下，被叫醒時照樣抬頭回應。用鴨子（Pi）的本地時間；"
                "Pi 沒對時（不知道幾點）時一律當成休息時段。開始和結束設成一樣＝沒有醒著時段。"
                "鴨子自己走回家時，到了抬不抬頭也照這個時段（醒著抬頭、休息不抬）；改了之後，下一趟出發才生效。",
                consumer=DUCKD, basis=_awake_basis))
    add(Setting("head.awake_end", "head", "醒著時段結束", "time", "23:00",
                "醒著時段結束的時間（可以跨午夜）。使用者原話「1100-0600」休息，整合線讀成 23:00～06:00。"
                "鴨子自己走回家時，到了抬不抬頭也照這個時段；改了之後，下一趟出發才生效。",
                consumer=DUCKD, basis=_awake_basis))
    add(Setting("head.look_hold_s", "head", "叫它轉頭後停留多久", "number", 10.0,
                "對話中叫鴨子轉頭（例如「向右看」）之後，頭停在那裡多久才回到對話姿勢。停留中不跟著說話的人轉；"
                "新的轉頭或動作指令會直接蓋掉。",
                consumer=DUCKD, min=3.0, max=60.0, step=1.0, unit=" 秒",
                basis="使用者 2026-12-24「停 10 秒，期間不跟著說話的人轉」（整合線轉述）；原本固定 3 秒；只有單元測試，沒有實機"))
    add(Setting("head.glance_yaw_deg", "head", "東張西望：左右幅度", "number", 10.0,
                "醒著閒置時頭左右看的最大角度（每 20～40 秒隨機換一個方向，慢慢轉過去）。先保守：12-19 頭往左轉時眼睛螢幕花過，"
                "實機看過再放大。設 0＝不左右看。",
                consumer=DUCKD, min=0.0, max=30.0, step=1.0, unit="°", basis=_awake_basis))
    add(Setting("head.glance_pitch_deg", "head", "東張西望：上下幅度", "number", 5.0,
                "醒著閒置時頭在對話姿勢上下看的最大角度。設 0＝不上下看。",
                consumer=DUCKD, min=0.0, max=10.0, step=1.0, unit="°", basis=_awake_basis))
    add(Setting("head.rest_after_min", "head", "沒有對話多久後頭放到休息姿勢", "number", 12.0,
                "最後一次對話結束後，過這麼久頭就慢慢放到休息姿勢、關掉頭部扭力。前 2 分鐘頭還出力、等你接著講；"
                "之後頭停在對話姿勢（扭力保持，duckd 監看電壓與溫度），時間到才放下。設 1～2 分鐘時，時間一到就直接放下。"
                "時間越長，頭部舵機出力越久，比較耗電也比較熱。低電壓、過熱時照樣提早放下，不受這一項影響。"
                "只有「對話時讓頭出力」打開時才會在對話後出力。",
                consumer=DUCKD, min=1.0, max=60.0, step=1.0, unit=" 分鐘",
                basis="使用者 2026-12-04：「給一個總時間 給我 1-60 分鐘」；預設 12 分鐘＝原本寫死的 120 秒＋600 秒"))
    add(Setting("head.talk_neck_pitch_deg", "head", "對話時脖子的角度", "number", -16.0,
                "頭出力時（對話中）脖子的角度。從休息姿勢被叫醒時，脖子和頭會一起慢慢（每秒 15°）抬到這裡和"
                "「講話時抬頭的角度」；抬不到（新頭殼太重、電壓掉）就放回休息姿勢、關扭力，2 分鐘內不再自動出力。預設 −16° 是「坐下3」的脖子；負的往前低、正的往後仰。"
                "對話結束後停在這個姿勢，閒置 10 分鐘才放到休息姿勢。實際範圍受「舵機」區的脖子上下限限制。",
                consumer=DUCKD, min=-18.0, max=40.0, step=1.0, unit="°",
                basis="使用者 2026-12-04：休息時喊 hey 鴨子，頭有抬但脖子垂著，要恢復到設定的角度（參考坐下3：脖子 −16°）"))
    add(Setting("head.talk_pitch_deg", "head", "講話時抬頭的角度", "number", 0.0,
                "對話中（被叫醒、在聽、在想、在說）頭（脖子上面那一節）往上抬多少。鴨子在地上、人站著跟它講話時，抬一點才看得到人。"
                "「坐下3」的頭是 +21°。對話結束就回到原本的姿勢。實際能抬多高還受「舵機」區的頭上下上限限制（預設 +17.2°）。"
                "走路時頭固定朝正前方（ADR-0022），不受這一項影響。",
                consumer=DUCKD, min=0.0, max=30.0, step=1.0, unit="°",
                basis="使用者 2026-12-04 要求：鴨子在地上走，講話時頭要抬高一點、角度要能在設定頁調"))
    add(Setting("head.presence_amplitude", "head", "對話小動作的幅度", "number", 1.0,
                "對話時頭部小動作（歪頭、擺動、點頭）的幅度倍率。1＝設計值，只能調小。",
                consumer=DUCKD, min=0.0, max=1.0, step=0.1, unit=" 倍"))

    # ------------------------------------------------------------ 移動速度（使用者 2026-12-27：控制頁面上能設定，分搖桿、語音、導航）
    # 上限：各自的程式還會再夾一次，不靠這裡的範圍。
    _speed_basis = ("使用者 2026-12-27 要求可以分開設定。預設 6 是原本寫死的速度；下限 3：更慢沒有試過；"
                    "上限 11 是使用者 2026-12-19 決定的最高速（ADR-0027 §1），履帶本機的硬上限約 11.95")
    _speed_far = "越快，停下來之前走得越遠；電量低時設太快，可能走沒幾步就因為電壓低而停。"
    add(Setting("motion.joystick_speed_cm_s", "motion", "搖桿速度上限", "int", 6,
                "在控制台用搖桿或方向鍵開車時，前進、後退推到底每秒走幾公分。改了馬上生效，正在開也一樣。"
                "用搖桿轉向的上限會照比例跟著變；「轉到角度」的轉速不變。搖桿開車沒有防撞。" + _speed_far,
                consumer=CONSOLE, min=3, max=11, step=1, unit=" 公分／秒", basis=_speed_basis))
    add(Setting("motion.voice_speed_cm_s", "motion", "用說的移動速度", "int", 6,
                "對鴨子說「往前走」「後退」時每秒走幾公分。只管前進、後退，原地轉不變。下一次移動才生效，正在走的那一次不變。"
                "這種移動沒有防撞，往後走時也看不到後面。" + _speed_far +
                "從開口喊停到停下，每秒 6 公分約再走 6 公分，11 公分約再走 12 公分（計算值，假設開口後 1 秒才開始停，沒有量過）。"
                "比 6 快的速度還沒有在用說的移動上實機試過。",
                consumer=DUCKD, apply="next",
                min=3, max=11, step=1, unit=" 公分／秒", basis=_speed_basis))
    # 一次最多走多遠（使用者 2027-01-01：「移動距離前進後退等等上限，也讓我在設定頁面中可以設定」）。duckd 的 voice_move 再夾一次
    _cap = ("超過時鴨子不動，並說出上限，不會自己改成走短一點。約 1 秒內生效，正在走的那一次不變。"
            "用說的移動不會避開東西，鴨子也不知道自己是不是在充電座上，要有人在旁邊。")
    _cap_basis = "使用者 2027-01-01 要求能在設定頁調。預設是使用者 2026-12-24 決定的值。可調範圍是自訂的；下限是沒說數字時走的量（10 公分、45 度）"
    add(Setting("motion.voice_forward_limit_cm", "motion", "用說的前進：一次最多", "int", 50,
                "對鴨子說「往前走」時，一次最多走幾公分。" + _cap +
                "範圍是自訂的：上限 180，因為每秒 6 公分要走 30 秒，再久 Nous 會等不到結果、先說不知道有沒有走完；"
                "速度調慢又走很遠時也會這樣，但鴨子會照走。距離照鏈輪計算，打滑時不準，走越遠差越多。"
                "用說的實機只走過 30 公分左右。",
                consumer=DUCKD, min=10, max=180, step=5, unit=" 公分", basis=_cap_basis))
    add(Setting("motion.voice_backward_limit_cm", "motion", "用說的後退：一次最多", "int", 20,
                "對鴨子說「後退」時，一次最多退幾公分。後退時看不到後面。" + _cap +
                "範圍是自訂的：上限 100，比前進短，因為後面完全沒有鏡頭或感測器。用說的實機只退過 20 公分。",
                consumer=DUCKD, min=10, max=100, step=5, unit=" 公分", basis=_cap_basis))
    add(Setting("motion.voice_turn_limit_deg", "motion", "用說的轉向：一次最多", "int", 180,
                "對鴨子說「左轉」「右轉」時，一次最多轉幾度，左右相同。" + _cap +
                "範圍是自訂的：上限 360 是一整圈，也是鴨子和 Nous 約定的格式最多能寫的角度。用說的實機轉過約 90 度。",
                consumer=DUCKD, min=45, max=360, step=5, unit=" 度", basis=_cap_basis))
    add(Setting("motion.nav_speed_cm_s", "motion", "導航速度", "int", 6,
                "鴨子自己走去某個地方時，每秒走幾公分。套用到所有導航任務：點地圖出發、用說的出發、回充電座、叫人起床與預約。"
                "只管前進、後退，原地轉不變。下一趟出發才生效，走到一半不變。離開充電座、最後 30 公分、對準與進座維持慢速，"
                "最快每秒 6 公分。只有開著前方鏡頭，前面有東西時才會自己停；沒開的話，任何速度都不會自動停。" + _speed_far +
                "導航實機只跑過每秒 6 公分，其他速度只有推算與模擬。",
                consumer=NAV, apply="next",
                min=4, max=10, step=1, unit=" 公分／秒",
                basis="使用者 2026-12-27 要求可以設定、而且套用到所有導航任務。預設 6 是原本寫死的速度。上限 10：履帶極限約 12，"
                      "要留轉彎修正的餘裕；下限 4：導航的「履帶卡住」檢查要每秒 3 公分以上才有作用（C 線推算與模擬）"))

    # ------------------------------------------------------------ 電壓門檻（使用者 2027-01-01；ADR-0019 補充）
    _volt_user = "使用者 2027-01-01 要求能在設定頁調。"
    _volt_why = ("範圍是自訂的：上限 8.0，因為充飽、頭出力時約讀到 8.0～8.1 V，設得更高就永遠不能出發；下限 6.8，和快沒電預警的下限相同。")
    add(Setting("power.voice_start_volt", "power", "用說的移動：出發前最低電壓", "number", 7.2,
                "對鴨子說「往前走」「右轉」時，電壓低於這個值就不動，鴨子會說電壓過低。看的是最近 10 秒的中位數。"
                "約 1 秒內生效。這種移動沒有防撞，電壓低時也一樣。" + _volt_why,
                consumer=DUCKD, min=6.8, max=8.0, step=0.1, unit=" V",
                basis=_volt_user + "預設 7.2 是使用者 2026-12-25 決定的值"))
    add(Setting("power.nav_start_volt", "power", "導航與叫人起床：出發前最低電壓", "number", 7.8,
                "鴨子自己走去某個地方之前，電壓低於這個值就不出發。點地圖出發、用說的出發、叫人起床與預約都用這個值。"
                "這些路程比較長，設得太低可能走到一半沒電、回不了充電座。看的是最近 10 秒的中位數，約 1 秒內生效。" + _volt_why,
                consumer=DUCKD, min=6.8, max=8.0, step=0.1, unit=" V",
                basis=_volt_user + "預設 7.8 是原本寫死的值（ADR-0030 §7）。走完一趟要用掉多少電沒有量過"))
    add(Setting("power.drive_stop_volt", "power", "行駛中低電壓停車", "number", 7.3,
                "履帶在動時，任一顆履帶舵機連續兩次讀到低於這個值就停車，10 秒內不能再出發。搖桿、用說的、導航都適用。"
                "調低可以少停幾次，但電池會用得更低。馬上生效，正在開也一樣。"
                "範圍是自訂的：下限 6.8，比履帶舵機自己會鎖住的 6.6 V（不能調）高一點；上限 7.8。",
                consumer=DUCKD, min=6.8, max=7.8, step=0.1, unit=" V",
                basis=_volt_user + "預設 7.3 是 2026-12-20 定的早期停車值。2027-01-01 實機：靜止約 7.5 V，原地轉時掉到 7.2 V，10 次移動停了 2 次"))
    add(Setting("power.refuse_volt", "power", "安全門檻：停下動作、放下頭", "number", 6.6,
                "頭部舵機的電壓持續低於這個值，鴨子就不接新動作、把頭放下，也不能移動。"
                "調高會更早被擋下；存檔時電壓已經比新的值低，頭會馬上放下。調低電池會放得更深。"
                "範圍是自訂的：下限 6.4，比 6.0 V 自動關掉出力高 0.4 V，才來得及把頭慢慢放下，而不是突然掉下來；上限 7.2，再高的話平常用到一半頭就會放下。",
                consumer=DUCKD, min=6.4, max=7.2, step=0.1, unit=" V",
                basis=_volt_user + "預設 6.6＝每顆電芯 3.3 V，暫定值。下限的 0.4 V＝出力時約掉 0.3 V（2027-01-01 實機）加讀值一格 0.1 V"))
    _off_user = "使用者 2027-01-02 同意做。起因：前一晚休息時充電中斷，電池從 7.4 V 放到 4.4 V。"
    add(Setting("power.auto_off", "power", "電量過低時自動關機", "bool", True,
                "頭放鬆休息、沒有在充電，而且電壓連續兩次（約 3～6 分鐘）低於下面的關機線時，鴨子先告訴 Nous，1 分鐘後讓 Pi 關機。"
                "白天、晚上都一樣；正在對話會等對話結束，最多多等 5 分鐘。充電座的插座說正在供電就不關；插座的狀態不知道時只看電壓。"
                "關機後不會自己開機，放回充電座也不會，要重新上電。關機後仍有少量耗電，還是要儘快充電。"
                "關掉這個開關，電池可能一路放到沒電。",
                consumer=DUCKD, basis=_off_user + "預設開是整合線提的"))
    add(Setting("power.auto_off_volt", "power", "自動關機的電壓", "number", 6.2,
                "頭放鬆時量到的舵機電池電壓低於這個值，就準備關機。調高會早點關、電池留得比較多；調低會撐久一點、電池放得更深。"
                "範圍是自訂的：上限 6.4，是安全門檻能調到的最低值，所以一定是頭先放下，之後才會關機；下限 6.0，和舵機自動關掉出力的電壓相同。",
                consumer=DUCKD, min=6.0, max=6.4, step=0.1, unit=" V",
                basis=_off_user + "預設 6.2＝每顆電芯 3.1 V，整合線提的，沒有實測。那一晚從 6.6 V 掉到 6.0 V 花了 51 分鐘，之後 18 分鐘就掉到 5.0 V"))

    # ------------------------------------------------------------ 眼睛表情
    for state, default in PRESENCE_DEFAULT_EXPRESSION.items():
        add(Setting(f"eyes.presence.{state}", "eyes", f"{PRESENCE_LABEL[state]}（{state}）", "enum", default,
                    f"Nous 的語音工作階段在「{PRESENCE_LABEL[state]}」時，眼睛顯示哪個表情。"
                    + ("鏡頭開著時不會顯示閉眼睡著（ADR-0013）。" if state == "sleeping" else ""),
                    consumer=DUCKD, choices=_expr_choices(state), extra={"presence": state}))
    add(Setting("eyes.brightness", "eyes", "畫面亮度", "number", 1.0,
                "把眼睛畫面的顏色調暗。背光腳（BLK，GPIO 6）沒有硬體 PWM，背光本身一直全亮，所以調暗不會省電，"
                "暗的地方也會稍微透光；顏色會少幾階。",
                consumer=DUCKD, min=0.1, max=1.0, step=0.05, unit=" 倍",
                basis="2026-11-28 接上兩片螢幕（docs/validation/eyes-duckd-2026-11-28.md）；BLK 接線見眼睛設計 §3.2"))
    add(Setting("eyes.low_battery_warn_v", "eyes", "快沒電預警電壓（舵機電池）", "number", 7.2,
                "過濾後的舵機電池電壓（10 秒中位數）連續 30 秒低於這個值，眼睛開始定時顯示「沒電了」；"
                "回到這個值＋0.15 V 以上連續 30 秒才解除。頭放鬆休息時改成每 3 分鐘讀一次、連續兩次低於這個值，回到這個值＋0.45 V 以上才解除。這只是預警，不擋動作。要比「電壓門檻」的安全門檻（預設 6.6 V）高才有提醒的作用；"
                "最低 6.8 V（自訂）。設定頁頂端的舵機電壓也照這條線顯示警告，正在投影的話也會關掉。",
                consumer=DUCKD, min=6.8, max=7.8, step=0.1, unit=" V",
                basis="2S 18650 三元鋰電（ADR-0004、ADR-0012 §3.5.1 的代表值表）：7.2 V 約剩 20%（開路電壓），"
                      "出力時讀值比開路電壓低，實際剩的比表上多。2026-12-04 實測：對話中 7.9 V、幾小時後 7.0 V（18650）。2026-12-05 換上 2S 三元鋰 INR 21700 P50B（8.1 V），同類曲線，預設不改"))
    _fps_power = ("使用者 2026-12-24 說前兩天觀察到眼睛幀率對耗電影響很大；我們沒有量測數字，調多少省多少不知道。")
    _fps_floor = ("最低 2 fps：感知服務要眼睛最後一次送出畫面不超過 1 秒才讓鏡頭開著（鏡頭開著一定要看得到青色外環），"
                  "1 fps 正好卡在線上，鏡頭會時開時關。")
    add(Setting("eyes.fps", "eyes", "平時每秒畫幾幀", "int", 15,
                "醒著、對話中、做事時眼睛動畫的目標幀率。調低可以讓出 CPU 給控制迴圈與其他服務；實際幀率受 SPI 頻寬限制，"
                "對話中（狀態環在動）大約 10 fps 就到頂了。" + _fps_power + _fps_floor,
                consumer=DUCKD, min=2, max=20, step=1, unit=" fps",
                basis="2026-11-28 實測：idle 約 15 fps、對話中約 10～11 fps（SPI 20 MHz；docs/validation/eyes-duckd-2026-11-28.md）"))
    add(Setting("eyes.fps_rest", "eyes", "休息時每秒畫幾幀", "int", 5,
                "休息時段（「頭部動作」的醒著時段以外）而且沒有在對話、也沒有任務（用說的出發、履帶、走路、看路）時，"
                "眼睛改用這個幀率；半夜被喚醒對話時用平時的值，對話結束回到這個值。快沒電警示、失敗表情、預覽這類插播的表情"
                "照平時的幀率播，播完再回來。8 幀以下時眨眼會變成停一整幀的閉眼（5 幀是 0.2 秒、2 幀是 0.5 秒；平常約 0.16 秒），外環呼吸會一格一格跳。"
                "螢幕自動重新初始化照設定的間隔做，只是要等下一幀才重畫，最多晚 1/幀率 秒。" + _fps_power + _fps_floor,
                consumer=DUCKD, min=2, max=20, step=1, unit=" fps",
                basis="2026-12-24 使用者要求可以分開設平時與休息時的幀率；預設 5 是暫定值，使用者自己會調"))
    # ------------------------------------------------------------ 眼睛外環（duck_eyes.status.RingStyle；測試核對兩邊一致）
    _cam = "「鏡頭開著」一律是青色實心環，不受這一項影響（ADR-0006 §4.2）。"
    add(Setting("eyes.ring.width", "eyes", "外環粗細", "int", RING_WIDTH_DEFAULT,
                f"眼睛最外圈那一環的寬度。外緣固定，調粗時往內長。最細 {RING_WIDTH_MIN} px、最粗 {RING_WIDTH_MAX} px；"
                "超過 10 px 會蓋住表情最外圈幾 px（外環在最上層）。",
                consumer=DUCKD, min=RING_WIDTH_MIN, max=RING_WIDTH_MAX, step=1, unit=" px",
                basis="眼睛設計 §2：外環外緣半徑 119 px；2026-12-02 使用者要求範圍 7～15 px（原本 4～7）、預設維持 7"))
    add(Setting("eyes.ring.level", "eyes", "外環亮度（鏡頭沒開時）", "number", 1.0,
                "對話、待機、隱私開關、需要幫忙這幾種外環的亮度。" + _cam + "鏡頭開著的青色環另有最低亮度。",
                consumer=DUCKD, min=RING_LEVEL_MIN, max=1.0, step=0.05, unit=" 倍"))
    add(Setting("eyes.ring.palette", "eyes", "外環配色", "enum", "standard",
                "鏡頭沒開時四種狀態（對話／待機／隱私開關／需要幫忙）的一組顏色。每一組都避開青色，"
                "所以看到青色就一定是鏡頭開著。" + _cam,
                consumer=DUCKD, choices=RING_PALETTES))
    add(Setting("eyes.ring.conversation", "eyes", "對話時外環", "enum", "breathe",
                "鏡頭沒開、正在跟 Nous 對話時，外環慢慢呼吸還是常亮。" + _cam,
                consumer=DUCKD, choices=(("breathe", "慢呼吸"), ("solid", "實心常亮"))))
    add(Setting("eyes.ring.standby", "eyes", "待機外環", "enum", "warm_white",
                "鏡頭沒開、待機時外環的樣子。" + _cam + "鏡頭常開時（ADR-0013）待機也是青色，這一項很少用到。",
                consumer=DUCKD, choices=(("warm_white", "低亮度（暖白或配色裡的待機色）"), ("off", "不顯示"))))
    # ------------------------------------------------------------ 眼睛螢幕自動恢復（duckd.eyes_out；面板沒有回讀）
    _why_refresh = ("螢幕沒有回讀，控制器被重置（接線被拉扯、3.3 V 瞬斷）時 duckd 看不出來，只能定期重新初始化。"
                    "設 0＝不做；1～4 秒會被當成 5 秒。")
    add(Setting("eyes.panel.refresh_s", "eyes", "螢幕軟重新初始化間隔", "int", 30,
                "每隔幾秒重送螢幕的初始化指令並整幀重畫。不拉重置腳、背光不關，看不出來；"
                "但 2026-11-29 實機有一次救不回來，所以另外有下面的硬重新初始化。" + _why_refresh,
                consumer=DUCKD, min=0, max=600, step=5, unit=" 秒", advanced=True,
                basis="2026-11-29 實機：每次約 0.14 秒、使用者「完全看不出來」（docs/validation/eyes-panel-reinit-2026-11-29.md）"))
    add(Setting("eyes.panel.hard_refresh_s", "eyes", "螢幕硬重新初始化間隔", "int", 60,
                "每隔幾秒拉一次螢幕的重置腳（RES）再初始化。兩眼會一起黑一下（約 0.3 秒）；黑屏最久就是這麼久。"
                "調長比較少閃，但黑掉時要等比較久才會自己回來。" + _why_refresh,
                consumer=DUCKD, min=0, max=600, step=5, unit=" 秒", advanced=True,
                basis="2026-11-29 實機：右眼黑了約 9 分鐘，軟的救不回來、硬的一次就回來；使用者選每 1 分鐘（同上驗證紀錄 §7）"))
    add(Setting("eyes.auto_blink", "eyes", "自動眨眼", "bool", True, "每隔幾秒自動眨一次眼，間隔照每個表情自己的設定（例如平常約 2.5～6 秒）。"
                "關掉後不再自動眨，正在眨的那一下會眨完；再打開時重新算下一次。"
                "關掉後這些還是會動：「眨單眼」表情、想睡與剛醒時眼皮慢慢開合、換表情時的過場，以及睡著、大笑這種本來就閉眼的表情。"
                "每秒畫 8 幀以下時（休息時預設 5），眨眼會畫成停一整幀的閉眼，看起來比較慢：5 幀是 0.2 秒、2 幀是 0.5 秒。不會為了眨眼多畫幀。",
                consumer=DUCKD,
                basis="間隔與時間：duck_eyes/expressions.py、animator.py；8 幀是照程式計算的，沒有在鴨子上看過"))
    add(Setting("eyes.festive", "eyes", "節慶圖示", "bool", True, "節日前兩天到節日當天，鴨子醒著待機時，眼睛會不定時換成節慶圖示幾秒，例如聖誕節是聖誕樹。"
                "有元旦、春節、元宵、端午、中秋、萬聖節、聖誕節。大約隔 1～3 分鐘出現一次，每次約 5 秒；不會出聲，也不會動。"
                "對話、做事、快沒電或有其他警示時不會出現，正在顯示的會馬上收起來。休息時段也不顯示；充電中照樣顯示。鏡頭開著的青色外環照常看得到。"
                "農曆節日的日期存到 2035 年，之後要更新程式才會有。",
                consumer=DUCKD,
                basis="使用者 2026-12-30 要求節日前兩天開始、待機時顯示；節日清單、間隔、長度與休息時段不顯示是我們自己訂的。"
                      "只有單元測試和預覽圖，沒有在鴨子上看過"))

    # ------------------------------------------------------------ 記憶（ADR-0011；使用者 2027-01-01 要求放上設定頁、預設打開）
    _MEM = ("使用者 2027-01-01 要求記憶的設定放上設定頁、預設打開（整合線轉述）；"
            "2027-01-01 晚上第一次在鴨子旁邊記住。2027-01-02 為止，這兩個開關和真的 Nous 接起來還沒有實機紀錄")
    add(Setting("memory.use", "memory", "在鴨子旁邊使用記憶", "bool", True,
                "開著：鴨子旁邊的對話會用到之前請它記住的事。關掉：不再用，也不能記新的；正在進行的對話也會停用。已經記住的不會刪掉，再打開就能用。"
                "打開之後，從下一次叫醒鴨子開始。執行的是 Nous，它回報套用了才會顯示「已生效」。",
                consumer=DUCKD, tighten=(True, False), basis=_MEM))
    add(Setting("memory.write", "memory", "可以用說的記住", "bool", True,
                "開著：對鴨子說「記住…」，它念一次要記的內容，你說「確認記住」才會存。關掉：不能記新的，也不能更正；已經記住的照樣會用，說「忘記…」也還可以。"
                "執行的是 Nous，它回報套用了才會顯示「已生效」。",
                consumer=DUCKD, tighten=(True, False), basis=_MEM))

    # ------------------------------------------------------------ 隱私（ADR-0006）
    add(Setting("privacy.sound_direction", "privacy", "讀取聲源方向", "bool", True,
                "讓聲源方位服務向麥克風陣列讀「聲音從哪個方向來」。只讀方向，不讀也不存任何聲音。"
                "關掉後服務不再碰麥克風，聽聲轉頭也就不能用。",
                consumer=DOA, tighten=(True, False), basis="ADR-0006 §4：規則在資料產生處執行"))
    add(Setting("privacy.mode", "privacy", "隱私模式", "enum", "normal", "一鍵切換的組合（ADR-0006 §2.3）。", status="planned",
                blocked_by="隱私設定文件與兩端同步還沒做（protocol 的 privacy_policy 規劃中）",
                choices=(("normal", "一般"), ("guest", "訪客"), ("night", "夜間"), ("full", "完全隱私")),
                tighten=("normal", "guest", "night", "full")))
    add(Setting("privacy.camera", "privacy", "鏡頭", "bool", True,
                "開著：准許鏡頭服務在需要時開鏡頭，例如對話裡叫它拍照、導航時看前面。關著：約 1 秒內關掉鏡頭，之後也不再開，導航途中也一樣。"
                "關掉之後：叫它拍照會拿不到照片。有用前方鏡頭的導航還是會出發，但看不到前面就不往前走，累計 10 秒任務就失敗；原地轉和後退照常。"
                "叫人起床一定要用前方鏡頭，所以會走不到。找牆上的標籤、進充電座前看標籤對準也不能用。"
                "沒有用前方鏡頭的導航照走，和現在一樣不會自己避開東西。聽和說不受影響。"
                "登入鴨子手動執行的鏡頭測試與校正工具，有些不看這個開關。",
                consumer=CAMERA, tighten=(True, False),
                basis="鏡頭服務 camera_service.py 每秒讀一次、第一優先檢查；導航 navigator.py 的 front_blind_fail_s（10 秒）。"
                      "只有單元測試（合成畫面、假的服務）；沒有在鴨子上用這個開關關過鏡頭"))
    add(Setting("privacy.wake_listening", "privacy", "常駐喚醒聆聽（麥克風）", "bool", True,
                "關掉後語音服務不開麥克風，叫不醒鴨子。喚醒前的聲音只在記憶體裡經過喚醒引擎，不存檔、不外傳。",
                consumer=VOICE, tighten=(True, False), basis="ADR-0003 §6、ADR-0006 §4：規則在資料產生處執行"))
    add(Setting("privacy.face_recognition", "privacy", "臉部辨識", "bool", True, "關掉後找人只靠聲音方向與聲紋。", status="planned",
                blocked_by="在 Nous 端執行（ADR-0006 §4），鴨子上沒有這個開關可以接", tighten=(True, False)))

    # ------------------------------------------------------------ 鏡頭（2026-12-27 D 線盤點）
    # 拍照的四項接好了（2026-12-28，鏡頭服務與 duckd）；其他還是「規劃中」。接好的那一個 PR 才把 `status`、`blocked_by`
    # 換成 `consumer=CAMERA`。
    # 開關類都有 `args_fallback`：設定檔沒寫時照啟動參數，更新後不會無聲打開或關掉。
    _FACE_WAIT = "鏡頭服務還不會讀這一項；就算看到臉，duckd 也還不會收這個結果，打開沒有作用"
    _NAV_WAIT = "導航、duckd 和鏡頭服務還沒有照這一項做；鏡頭的校正檔也還沒量，沒有它就不會開鏡頭。現在打開沒有作用"
    add(Setting("camera.photo", "camera", "對話裡拍一張", "bool", False,
                "開著：你在對話裡叫鴨子看東西時，它拍一張，經過 Mac 送到對話用的雲端模型。鴨子和 Mac 都不留副本，雲端那邊可能會保留或拿去訓練。"
                "關著：說「看一下」時會照實回答拍不了。Mac 上的 Nous 另外有自己的開關，兩邊都開才拍得到。",
                consumer=CAMERA, also=(DUCKD,), args_fallback=True, tighten=(True, False),
                basis="ADR-0039；使用者 2026-12-26 決定照片可以送雲端；2026-12-26 在鴨子上拍過 3 次，都成功。從這一頁開關只有單元測試"))
    add(Setting("camera.photo_idle_s", "camera", "拍完多久關鏡頭", "int", 30,
                "拍完後鏡頭先開著，等你再問下一句；超過這個時間就關。短一點鏡頭關得快，下一句要重開，多等約 1 秒。對話結束一律馬上關，不受這一項影響。",
                min=10, max=120, step=5, unit=" 秒", consumer=CAMERA,
                basis="30 秒是我們自己訂的預設（ADR-0039 §4.1），不是你的決定；在鴨子上看過 30 秒會自己關"))
    add(Setting("camera.photo_open_max_s", "camera", "拍照時最多連續開多久", "int", 120,
                "一直追問時，鏡頭連續開到這個時間就先關一次；再開口會重開。",
                min=30, max=600, step=30, unit=" 秒", consumer=CAMERA,
                basis="120 秒是我們自己訂的預設，不是你的決定；只有單元測試"))
    add(Setting("camera.photo_per_talk", "camera", "一段對話最多拍幾張", "int", 20,
                "到了這個張數，同一段對話裡再叫它看就會拒絕；下一段對話重新算。對話中途調低，已經拍的也算在內。",
                min=1, max=100, step=1, unit=" 張", consumer=DUCKD,
                basis="20 張是我們自己訂的預設，不是你的決定；只有單元測試"))
    add(Setting("camera.tags", "camera", "導航時找牆上的標籤", "bool", False,
                "開著：導航停下來時抬頭找牆上和充電座上的標籤，用來修正自己在哪裡。關著：不靠標籤修正。",
                status="planned", args_fallback=True, blocked_by=_NAV_WAIT, basis="ADR-0037；只用合成畫面測過"))
    add(Setting("camera.door_view", "camera", "在門口抬頭看門", "bool", False,
                "開著：叫人起床走到門口被擋住時，抬頭看是不是門關著。關著：不檢查。",
                status="planned", args_fallback=True, blocked_by=_NAV_WAIT, basis="ADR-0035；只用合成畫面測過"))
    add(Setting("camera.face", "camera", "待機時看有沒有人", "bool", False,
                "開著：醒著的時段鏡頭會一直開，青色外環一直亮，只判斷有沒有臉、大概在哪一邊，不認是誰。關著：待機時不開鏡頭。"
                "現在預設關是因為還沒接好；你決定過鏡頭平常可以開著，接好並在鴨子上看過之後，預設要不要改再問你。",
                status="planned", args_fallback=True, tighten=(True, False), blocked_by=_FACE_WAIT,
                basis="ADR-0013、ADR-0036；整個功能只有單元測試，偵測耗時在鴨子上量過"))
    add(Setting("camera.face_resting", "camera", "休息時段也看有沒有人", "bool", False,
                "開著：休息時段（預設 23:00～06:00）鏡頭也開著。只管看臉，拍照不受這一項限制。",
                status="planned", args_fallback=True, tighten=(True, False), blocked_by=_FACE_WAIT,
                basis="使用者 2026-12-24 決定先關；只有單元測試"))
    add(Setting("camera.face_hz", "camera", "每秒看幾次臉", "int", 5,
                "次數多反應快，但比較吃處理器。", min=4, max=10, step=1, unit=" 次", status="planned", advanced=True, blocked_by=_FACE_WAIT,
                basis="低於 4 次可能湊不滿「1 秒內看到 3 次」；每秒 5 次約用掉一顆核心的 25%（鴨子上量的）"))
    add(Setting("camera.face_width", "camera", "看臉用的畫面寬度", "enum", "320",
                "寬一點，遠的臉可能比較看得到，但更吃處理器。", choices=(("320", "320（最省）"), ("480", "480"), ("640", "640")),
                status="planned", advanced=True, blocked_by=_FACE_WAIT,
                basis="每秒 5 次時一顆核心約 25%、48%、80%（鴨子上量的）；遠處看得到多少還沒量清楚"))
    add(Setting("camera.face_score", "camera", "多像才算是臉", "number", 0.6,
                "低：容易把別的東西當成臉。高：容易漏看。", min=0.3, max=0.9, step=0.05, status="planned", advanced=True, blocked_by=_FACE_WAIT,
                basis="沿用範例附近的值，沒有校準"))
    add(Setting("camera.face_miss_s", "camera", "多久沒看到臉算沒有人", "int", 10,
                "短：人轉個頭就可能說沒有人。長：人走了還會說看到。", min=3, max=60, step=1, unit=" 秒",
                status="planned", advanced=True, blocked_by=_FACE_WAIT, basis="只有單元測試"))
    add(Setting("camera.face_center_deg", "camera", "左、中、右怎麼分", "int", 15,
                "臉在正前方左右各多少度以內算「中間」。", min=10, max=30, step=1, unit="°",
                status="planned", advanced=True, blocked_by=_FACE_WAIT, basis="下限 10 度是為了大於程式的換邊緩衝 5 度；只有單元測試，視角沒校準"))

    # ------------------------------------------------------------ 投影（ADR-0040；範圍與預設和 duck_projector.settings 相同，測試會核對）
    _PROJ = "預設與範圍是我們自己訂的起始值，沒有用真的投影機量過（ADR-0040 §7）"
    add(Setting("projector.enabled", "projector", "投影總開關", "bool", False,
                "開著：你在對話裡要求時，鴨子可以把字卡或圖片投在地面上。關著：不投，正在投的馬上關掉。"
                "電池電壓偏低時鴨子會自己關掉，恢復之前不能投；看的是「眼睛」分區的快沒電預警電壓。"
                "Nous 那一端還沒做，所以現在用說的還不能投，只能投測試圖。",
                consumer=DUCKD, basis="ADR-0040；只有單元測試和模擬"))
    add(Setting("projector.rotation", "projector", "畫面方向", "enum", "0", "畫面順時針轉幾度，讓站在你平常位置的人看是正的。",
                choices=(("0", "不轉"), ("90", "90°"), ("180", "180°"), ("270", "270°")), consumer=DUCKD, basis=_PROJ))
    add(Setting("projector.keystone_v", "projector", "上下梯形修正", "number", 0.0,
                "投影機斜著照，地上的圖會一頭寬一頭窄。正的把畫面上緣縮窄，負的把下緣縮窄，調到兩邊平行。",
                min=-80, max=80, step=1, unit=" %", consumer=DUCKD, basis=_PROJ))
    add(Setting("projector.keystone_h", "projector", "左右梯形修正", "number", 0.0,
                "左右兩邊不一樣高時用。正的把右緣縮短，負的把左緣縮短。",
                min=-80, max=80, step=1, unit=" %", consumer=DUCKD, basis=_PROJ))
    add(Setting("projector.aspect", "projector", "長寬比例", "number", 1.0,
                "調到測試圖裡的圓在地上看起來是圓的。",
                min=0.2, max=6.0, step=0.05, unit=" 倍", consumer=DUCKD, basis=_PROJ))
    add(Setting("projector.scale", "projector", "畫面大小", "number", 100.0, "占投影機能照到的範圍多少。",
                min=20, max=100, step=1, unit=" %", consumer=DUCKD, basis=_PROJ))
    add(Setting("projector.shift_x", "projector", "左右位置", "number", 0.0, "正的往投影機畫面的右邊移。", min=-50, max=50, step=1, unit=" %",
                consumer=DUCKD, basis=_PROJ))
    add(Setting("projector.shift_y", "projector", "上下位置", "number", 0.0, "正的往投影機畫面的下面移。", min=-50, max=50, step=1, unit=" %",
                consumer=DUCKD, basis=_PROJ))
    add(Setting("projector.theme", "projector", "底色", "enum", "dark", "暗底亮字，或亮底暗字。亮底比較亮，也會照亮周圍的地板。",
                choices=(("dark", "暗底亮字"), ("light", "亮底暗字")), consumer=DUCKD, basis=_PROJ))
    add(Setting("projector.warmup_s", "projector", "暖機要等幾秒", "int", 10,
                "投影機開機到有畫面要多久。鴨子等完才送畫面、才開始算停留時間。",
                min=0, max=120, step=1, unit=" 秒", consumer=DUCKD, basis=_PROJ))
    add(Setting("projector.hold_s", "projector", "畫面停留多久", "int", 60, "到時間自己關掉。0＝不自動關，要你叫它關。測試圖也照這一項。",
                min=0, max=3600, step=10, unit=" 秒", consumer=DUCKD, basis=_PROJ))
    add(Setting("projector.max_on_s", "projector", "最多連續開多久", "int", 0,
                "一直換畫面時，連續開到這個時間就關掉。0＝不限。投影機會熱的話再設。",
                min=0, max=14400, step=60, unit=" 秒", consumer=DUCKD, advanced=True, basis="我們自己訂的保護，不是投影機的規格；預設不限"))
    _IR = "網路上別人的 YG300 查到的，沒有用你的投影機試過（ADR-0040 §5）；沒有接過紅外線發射器"
    add(Setting("projector.power", "projector", "怎麼開關投影機", "enum", "none",
                "「紅外線遙控」要在鴨子上接紅外線發射器。遙控器的開和關是同一個鍵，鴨子也讀不到投影機有沒有開，"
                "所以漏收一次就會反過來；那時按這一區最下面的「送一次電源鍵」，或用原本的遙控器按一次。",
                choices=(("none", "你自己開關"), ("ir", "紅外線遙控")), consumer=DUCKD, basis=_IR))
    add(Setting("projector.ir_code", "projector", "遙控碼", "enum", "a8",
                "YG300 有兩種遙控碼。先用 A，按「送一次電源鍵」投影機沒反應，再換 B。只在「紅外線遙控」時有用。",
                choices=(("a8", "A（電源鍵 0xA8）"), ("1d", "B（電源鍵 0x1D）")), consumer=DUCKD, basis=_IR))
    add(Setting("projector.ir_off_presses", "projector", "關機要按幾次電源鍵", "int", 1,
                "有的 YG300 按一次就關，有的第一次會問你要不要關，要按第二次。只在「紅外線遙控」時有用。",
                min=1, max=2, step=1, unit=" 次", consumer=DUCKD, basis=_IR))
    add(Setting("projector.ir_hdmi_keys", "projector", "開機後切到 HDMI", "bool", False,
                "投影機開機後不會自己切到 HDMI 才打開：會多送「訊號源、上、OK」三個鍵，約多等 11 秒。會自己切的打開反而會切走。",
                consumer=DUCKD, basis=_IR))
    add(Setting("projector.ir_boot_s", "projector", "開關機後多久才收得到鍵", "int", 8,
                "開或關之後等這麼久，才送下一個鍵。太短會漏收。", min=2, max=15, step=1, unit=" 秒", consumer=DUCKD, advanced=True, basis=_IR))

    # ------------------------------------------------------------ 機體量測值
    _REST = ("2026-11-29 晚上使用者在實機找的：頭部扭力關掉、用手放到頭靠在機構上、不拉到眼睛線束的位置；"
             "放到這裡再放鬆，頭只動了 0.7°（docs/validation/duckd-hold-watch-2026-11-29.md）")
    add(Setting("head.rest.neck_pitch_deg", "servos", "休息姿勢：脖子", "number", -66.2,
                "頭部要放鬆時（閒置 10 分鐘、低電壓、過熱、停止 duckd、關機），先慢慢把脖子放到這個角度再關扭力。"
                "負＝往前伸。要選頭靠在機構上、放手不會再往下掉、不拉到眼睛線的位置；選錯了，放鬆時頭會往下掉一段。"
                "這個位置比一般的脖子範圍（−18°）低，只有「放到休息姿勢」會用到。下一次放鬆時就用新的值。",
                consumer=DUCKD, kind="measurement", min=-68.0, max=0.0, step=0.1, unit="°", basis=_REST))
    add(Setting("head.rest.head_pitch_deg", "servos", "休息姿勢：頭", "number", -33.0,
                "和上一項一起用：放鬆前頭（上下）放到這個角度。負＝低頭。建議用頭沒出力時自然停的角度，"
                "放鬆時才不會往前點下去（實機量了三次：−35.9°、−33.5°、−32.7°）。",
                consumer=DUCKD, kind="measurement", min=-43.0, max=17.2, step=0.1, unit="°", basis=_REST))
    add(Setting("calibration.mic.mount", "calibration", "麥克風裝在哪", "enum", "head",
                "head＝裝在頭上、跟著頭轉（方位要加上當下的頭部角度）；body＝裝在身體上；desk＝放在桌上、不在鴨子身上。",
                consumer=DOA, kind="measurement",
                choices=(("head", "頭上（跟著頭轉）"), ("body", "身體上"), ("desk", "桌上（不在鴨子身上）")), basis=_HW_TEST))
    add(Setting("calibration.mic.front_angle_deg", "calibration", "正前方校正值", "number", 0.0,
                "麥克風回報的哪個角度對應鴨子的正前方。用 `python -m duck_audio.doa --calibrate 5 --write-config` 量"
                "（人站在鴨子正前方說話），不建議用猜的。",
                consumer=DOA, kind="measurement", min=0.0, max=359.9, step=0.1, unit="°"))
    add(Setting("calibration.mic.counterclockwise", "calibration", "角度往鴨子左邊增加", "bool", False,
                "麥克風角度增加的方向。麥克風平放在頭頂、USB 接頭朝後時是「關」。換安裝方向要重新確認（站到鴨子左邊說話，頭應該往左轉）。",
                consumer=DOA, kind="measurement", basis=_HW_TEST + "：人眼確認"))
    add(Setting("calibration.mic.calibrated", "calibration", "正前方已校正", "bool", False,
                "校正過正前方才打開。沒打開時，服務的存活訊息會帶「front angle not calibrated」。", consumer=DOA, kind="measurement"))
    return tuple(s)


SETTINGS: tuple[Setting, ...] = _build()
BY_KEY: dict[str, Setting] = {s.key: s for s in SETTINGS}


def defaults(kind: str | None = None) -> dict[str, Any]:
    return {s.key: s.default for s in SETTINGS if kind is None or s.kind == kind}


def check_cross_rules(values: dict[str, Any]) -> list[str]:
    """跨項目的規則。回傳錯誤訊息清單（空的＝通過）。"""
    errors = []
    if values["hearing.settle_s"] < values["hearing.window_s"] + 0.1 - 1e-9:
        errors.append(
            f"「頭停穩後等多久才再聽」（{values['hearing.settle_s']:g} 秒）要比「方位視窗」（{values['hearing.window_s']:g} 秒）長 0.1 秒以上，"
            "否則頭停下後還會收到轉動時的方位，頭會來回擺"
        )
    return errors
