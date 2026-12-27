"""對話裡拍一張的 duckd 端（duck-link `photo`，ADR-0039；協定見 protocol/README 與 proposals/d-photo.md §6）。

「打開鏡頭」「你看到什麼？」：Nous 送 `photo {want}`，duckd 把請求放進本機 `status` 的 `photo`，鏡頭服務（感知端
`camera_service --photo`）看到就拍，用 `photo-result` 交回來，duckd 轉成一則 `photo` 訊息給 Nous。**duckd 自己不開鏡頭。**

- 開關是設定頁的 `camera.photo`（預設關），約 1 秒內生效；設定檔沒寫才看啟動參數 `--photo`（`settings_in`）。關著時不宣告
  `hello.photo`，指令一律拒絕，`status` 沒有 `photo`。拍到一半被關掉回 `cancelled`，已經收到但還沒送出的照片也丟掉。
- 只在鴨子喚醒詞開始、Nous 已接手、還在進行的對話裡接受（結束後 30 秒的尾巴不算）。是不是使用者這一輪開口要求，由 Nous 判斷。
- 頭停穩才把請求放出去，最多等 `HEAD_WAIT_S`，超過就照拍（可能會糊）；放出去到有結果之前，頭不跟著對話動。
- 正在移動、導航或委託單進行中不拍；拍到一半開始移動就放棄。
- 一次一個請求；一段對話最多 `camera.photo_per_talk` 張（預設 `PHOTO_LIMIT`）。**預設的 20 是 A 線訂的，不是使用者的決定。**
- 每個受理的 `open`／`photo` 在 `RESULT_S` 內恰好回一則 `photo`；斷線就丟掉，不補送。

**照片不留下**：不寫檔、不進 log、不進 `status`；驗證失敗只說欄位名稱與規則（`protocol.Protocol.errors`）。當機報告與
記憶體置換檔不在這裡能保證的範圍。

執行緒：`request`、`step`、`view` 在 `core.lock` 裡；`result`、`ready` 由本機插座的執行緒呼叫，**只拿自己的小鎖**——接手頭部時
主鎖會被佔用（2026-12-26 實機看到控制迴圈單圈最長 623 ms），鏡頭服務不用跟著等。

驗證層級：2026-12-26 在鴨子上用 `--photo` 拍過三次，都成功（docs/validation/photo-on-duck-2026-12-26.md）。從設定頁開關、改張數只有
單元測試（假的鏡頭服務、合成資料、MockBody）。
"""
from __future__ import annotations

import logging
import math
import secrets
import threading
import time

from .arbiter import Decision
from .presence import CONVERSATION_STATES

log = logging.getLogger("duckd.voice_photo")

#: 一段對話最多幾張（只算真的拍到的）的預設值；設定頁可以改。A 線訂的，不是使用者的決定
PHOTO_LIMIT = 20
PHOTO_LIMIT_RANGE = (1, 100)
#: 頭多久沒動算停穩、動多少以內算沒動（rad）、最多等多久
STILL_S = 0.3
STILL_RAD = 0.01
HEAD_WAIT_S = 3.0
#: 從受理到有結果最多多久（等頭 3 s＋鏡頭服務 8 s＋1 s；Nous 等 15 s）
RESULT_S = 12.0
#: 鏡頭服務每 2 s 報一次「可以拍照」；超過這麼久沒收到就當成服務不在
READY_FRESH_S = 5.0
#: `status.photo.expires_in_s`：每次讀都重新給，所以是固定值
VALID_S = 2.0

ACTIVE = (*CONVERSATION_STATES, "working")
READY_REASONS = ("privacy", "busy", "no_camera")
REASONS = ("privacy", "busy", "mission", "eyes_down", "ring_not_shown", "no_camera", "timeout", "too_large", "cancelled",
           "moving", "internal")
_WHY_INACTIVE = {
    "no_camera": "鏡頭服務沒有在跑、它那邊的拍照沒開，或沒有接鏡頭：現在拍不了",
    "privacy": "鏡頭服務說不准開鏡頭（鏡頭總開關或隱私設定）：現在拍不了",
    "busy": "鏡頭正被別的程式用：現在拍不了",
}
_PICTURE = ("jpeg_b64", "width", "height", "age_s", "luma", "chroma")


def _numbers(body: dict) -> str:
    """上機要看的數字（ADR-0039 §7 第 5 點）。**只有整張的統計值，沒有照片內容。**"""
    b64 = body.get("jpeg_b64")
    if b64 is None:
        return ""
    size = len(b64) * 3 // 4 - b64.count("=")
    return f"，{body['width']}×{body['height']}、{size} bytes、亮度 {body['luma']:.1f}、色差 {body['chroma']:.1f}、拍到交出 {body['age_s']:.2f} 秒"


def _head_note(p: dict, body: dict) -> str:
    """拍的時候頭有沒有停著（只在真的有照片時記）。"""
    if body.get("jpeg_b64") is None:
        return ""
    moved = p.get("moved")
    return f"、頭{'停穩才拍' if p.get('still') else '沒停穩就拍'}，拍照期間{'沒有讀數' if moved is None else f'最多動 {math.degrees(moved):.1f}°'}"


class VoicePhotos:
    def __init__(self, core, clock=time.monotonic):
        self.core = core
        self.clock = clock  # 只給插座執行緒記「可以拍照」的時間；和控制迴圈同一個時鐘
        self.enabled = False  # 現在實際在用的開關（設定頁或 `--photo`）
        self.limit = PHOTO_LIMIT
        self.lock = threading.Lock()  # 只保護 _ready、_expect、_got；拿著它的時候不做別的事
        self._ready: tuple[float, bool, bool, str | None] | None = None  # (時間, ready, mock, reason)
        self._expect: dict | None = None  # 插座執行緒可以收的那一個請求：{session, req, want, rid}
        self._got: dict | None = None  # 收到、等控制迴圈送出去的 `photo` 訊息
        self._conv: dict | None = None  # 這個 session 屬於哪一段對話（core._local_conv 那個物件）
        self.session: str | None = None
        self.req = 0
        self.taken = 0
        self.pending: dict | None = None  # {rid, want, t, req}；req 是 None＝還在等頭停穩
        self.shown: dict | None = None  # 現在放在 status 的請求（拍完也留著，鏡頭才不會馬上關）
        self._still: tuple[float, dict | None] | None = None
        self.stats = {"requested": 0, "accepted": 0, "rejected": 0, "ok": 0, "failed": {}, "unmatched": 0, "invalid": 0}

    # ------------------------------------------------------------ 設定（core.lock）
    def configure(self, enabled=None, limit=None) -> None:
        """設定頁的值；沒給或型別不對就維持原本的。調低張數時，這段對話已經拍的照算。"""
        if type(limit) is int:
            self.limit = min(max(limit, PHOTO_LIMIT_RANGE[0]), PHOTO_LIMIT_RANGE[1])
        if type(enabled) is not bool or enabled == self.enabled:
            return
        self.enabled = enabled
        log.info("對話裡拍照：%s", "打開（照片會交給 Nous）" if enabled else "關掉")
        if not enabled:
            self.cancel("cancelled", "拍照的設定關掉了")

    def inactive(self, now: float) -> str | None:
        """打開了但現在拍不了的原因（設定頁顯示用）。"""
        why = self._not_ready(now) if self.enabled else None
        return None if why is None else _WHY_INACTIVE.get(why, _WHY_INACTIVE["no_camera"])

    # ------------------------------------------------------------ 指令（core.lock）
    def request(self, params: dict, rid: str, now: float) -> Decision:
        if not self.enabled:
            return Decision(False, "unsupported", "photo: feature is off", cause="photo_off")
        want = params["want"]
        if want == "close":
            self.cancel("cancelled", "使用者說關掉")
            return Decision(True)
        self.stats["requested"] += 1
        code = self._refuse(now)
        if code is not None:
            self.stats["rejected"] += 1
            log.info("photo 拒絕：%s", code)
            if code in ("not_present", "link_degraded"):
                return Decision(False, code, cause=code)
            return Decision(False, "not_allowed", code, cause=code)
        conv = self.core._local_conv
        if conv is not self._conv:
            self._conv, self.session, self.req, self.taken, self.shown = conv, f"ph_{secrets.token_hex(4)}", 0, 0, None
        self.pending = {"rid": rid, "want": want, "t": now, "req": None}
        self._still = None
        self.stats["accepted"] += 1
        return Decision(True, applied={"want": want})

    def _refuse(self, now: float) -> str | None:
        if not self.core.arbiter.lease_ok:
            return "link_degraded"
        if not self._talking(now):
            return "not_present"
        if self.pending is not None:
            return "photo_pending"
        if self.core._local_conv is self._conv and self.taken >= self.limit:
            return "photo_limit"
        return self._moving(now)

    def _talking(self, now: float) -> bool:
        """喚醒詞開始、Nous 接手了、**還在進行**的對話。比 `local_conversation` 嚴：不含結束後的尾巴。"""
        c = self.core
        conv = c._local_conv
        return conv is not None and bool(conv.get("nous_presence_seen")) and c.presence.state in ACTIVE and c.local_conversation(now)

    def _moving(self, now: float) -> str | None:
        """`mission`：導航、用說的出發、委託單；`moving`：用說的短距離移動、控制台開車、走路。

        履帶停穩、扭力還沒關的那段時間（約 10 秒）不算在動，不然「往前走，然後看」會被拒絕。"""
        c = self.core
        if c.drive_moves.active():
            return "moving"
        hb = c.missions.hb
        if c.missions.active() or hb is not None or c._nav_requested(now):
            return "mission"
        if c.walk is not None and getattr(c.walk, "state", "idle") != "idle":
            return "moving"
        t = c.tracks
        if t is not None and t.state != "off" and any((t.drive.left, t.drive.right, t.drive.cmd_vx, t.drive.cmd_yaw)):
            return "moving"
        return None

    def cancel(self, reason: str, why: str | None = None) -> None:
        """「關掉」、喊停、對話結束、開始移動、設定關掉：有在等的請求就回原因，並拿掉 `status.photo`（鏡頭服務看到就關）。

        `why` 只給 log 用：`reason` 是協定的代碼，分不出「關掉」和對話結束。"""
        self._answer({"ok": False, "reason": reason})
        self._withdraw(why or reason)

    def drop(self) -> None:
        """斷線：什麼都不回，照片丟掉。"""
        self.pending = None
        self._withdraw("斷線")

    def _withdraw(self, why: str) -> None:
        if self.shown is not None:  # 鏡頭可能開著；鏡頭服務自己先關了（30 秒沒人問）這裡不會知道
            log.info("photo 收回，請鏡頭服務關鏡頭：%s", why)
        self.shown = None
        with self.lock:
            self._expect = self._got = None

    # ------------------------------------------------------------ 每圈（core.lock）
    def step(self, now: float) -> None:
        if self.pending is None and self.shown is None:
            return
        if not self._talking(now) or self.core._local_conv is not self._conv:
            return self.cancel("cancelled", "對話結束")
        p = self.pending
        if p is None:
            return None
        why = self._moving(now)
        if why is not None:
            return self.cancel(why)
        if p["req"] is not None:
            self._watch_head(p)
        with self.lock:
            got, self._got = self._got, None
        if got is not None:
            return self._answer(got)
        if now - p["t"] >= RESULT_S:
            return self.cancel("timeout")
        if p["req"] is None:
            why = self._not_ready(now)
            if why is not None:  # 不用等 12 秒：服務不在、鏡頭沒接、隱私設定不准
                return self.cancel(why)
            still = self._head_still(now)
            if still or now - p["t"] >= HEAD_WAIT_S:
                p["still"] = still
                self._show(p)
        return None

    def _show(self, p: dict) -> None:
        self.req += 1
        p["req"] = self.req
        head = self.core.reading.head
        p["head0"], p["moved"] = None if head is None else dict(head), 0.0
        self.shown = {"session": self.session, "req": self.req, "want": p["want"]}
        with self.lock:
            self._got, self._expect = None, {**self.shown, "rid": p["rid"]}

    def _answer(self, body: dict) -> None:
        p, self.pending = self.pending, None
        with self.lock:
            self._expect = self._got = None
        if p is None:
            return
        if body["ok"]:
            self.stats["ok"] += 1
            self.taken += p["want"] == "photo"
        else:
            self.stats["failed"][body["reason"]] = self.stats["failed"].get(body["reason"], 0) + 1
        log.info("photo %s：%s，%.1f 秒%s", p["want"], "成功" if body["ok"] else body["reason"], self.clock() - p["t"], _numbers(body) + _head_note(p, body))
        msg = body if "type" in body else self.core.protocol.make(
            "photo", request_id=p["rid"], want=p["want"], mock=self._mock(), **body)
        if self.core.connected:
            self.core._out.append(msg)

    def _watch_head(self, p: dict) -> None:
        """放出請求之後頭實際動了多少（舵機讀回），只拿來記 log。讀不到就當成不知道。"""
        head = self.core.reading.head
        if head is None or p["head0"] is None:
            p["moved"] = None
        elif p["moved"] is not None:
            p["moved"] = max(p["moved"], *(abs(head[n] - v) for n, v in p["head0"].items()))

    def _head_still(self, now: float) -> bool:
        c = self.core
        if c._rise is not None or c.player.active or (c.arbiter.head_enabled and not c.arbiter.head_settled()):
            self._still = None
            return False
        head = c.reading.head
        if self._still is None or (self._still[1] is None) != (head is None) or (
                head is not None and any(abs(head[n] - v) > STILL_RAD for n, v in self._still[1].items())):
            self._still = (now, None if head is None else dict(head))
        return now - self._still[0] >= STILL_S

    def head_frozen(self) -> bool:
        """等頭停穩與拍的時候，頭不跟著對話、聲音動（進行中的抬頭、動作、轉頭照做完）。"""
        return self.pending is not None

    # ------------------------------------------------------------ 給別人看的（core.lock）
    def view(self) -> dict | None:
        """本機 `status` 的 `photo`：鏡頭服務只從這裡讀請求。沒有就不帶。"""
        return None if self.shown is None else {**self.shown, "expires_in_s": VALID_S}

    def camera_in_use(self) -> bool:
        """鏡頭可能正為了拍照開著（這時沒有在找臉）。"""
        return self.shown is not None

    def _ready_now(self, now: float):
        with self.lock:
            r = self._ready
        return r if r is not None and now - r[0] <= READY_FRESH_S else None

    def _not_ready(self, now: float) -> str | None:
        r = self._ready_now(now)
        if r is None:
            return "no_camera"
        return None if r[1] else (r[3] or "no_camera")

    def _mock(self) -> bool:
        with self.lock:
            return bool(self._ready is not None and self._ready[2])

    def capability(self, now: float) -> tuple[str, str]:
        if not self.enabled:
            return "unsupported", "photo on request is off"
        r = self._ready_now(now)
        if r is None:
            return "unsupported", "camera service is not running"
        if not r[1]:
            return "unsupported", f"camera not ready: {r[3] or 'no_camera'}"
        if r[2]:
            return "mock", "synthetic camera"
        return "degraded", "one photo on request in a conversation; tried on hardware only a few times"

    # ------------------------------------------------------------ 本機插座的執行緒（不拿 core.lock）
    def ready(self, m: dict) -> dict:
        """`photo-ready`：鏡頭服務在、設定准、鏡頭插著。"""
        if not self.enabled:
            return {"ok": False, "code": "photo_off"}
        ok, mock, why = m.get("ready"), m.get("mock"), m.get("reason")
        if type(ok) is not bool or type(mock) is not bool or (not ok and why not in READY_REASONS):
            return {"ok": False, "code": "invalid"}
        with self.lock:
            self._ready = (self.clock(), ok, mock, None if ok else why)
        return {"ok": True}

    def result(self, m: dict) -> dict:
        """`photo-result`：對得上現在的請求才收。內容不合格照樣算這個請求的結果（`internal`），不讓 Nous 等到逾時。"""
        with self.lock:
            e = self._expect
        if e is None or type(m.get("req")) is not int or any(m.get(k) != e[k] for k in ("session", "req", "want")):
            self.stats["unmatched"] += 1
            return {"ok": False, "code": "unmatched"}
        msg = self._message(m, e)
        if msg is None:
            self.stats["invalid"] += 1
        with self.lock:
            if self._expect is not e:  # 驗證的時候取消或逾時了
                return {"ok": False, "code": "unmatched"}
            self._expect, self._got = None, msg or {"ok": False, "reason": "internal"}
        return {"ok": True} if msg is not None else {"ok": False, "code": "invalid"}

    def _message(self, m: dict, e: dict) -> dict | None:
        """組成 `photo` 訊息並驗證；不合格回 None，log 只有欄位名稱與規則。"""
        ok = m.get("ok")
        if ok is False and m.get("reason") not in REASONS:
            log.warning("photo-result 不合格：reason")
            return None
        fields = {"ok": ok, "mock": m.get("mock")}
        if "mock" not in m and not (ok is True and e["want"] == "photo"):
            fields["mock"] = self._mock()  # 鏡頭服務只在有照片時帶 mock；有照片時一定要自己說清楚
        if ok is False:
            fields["reason"] = m["reason"]
        elif e["want"] == "photo":
            fields.update({k: m.get(k) for k in _PICTURE})
        try:
            return self.core.protocol.make("photo", request_id=e["rid"], want=e["want"], **fields)
        except ValueError as exc:
            log.warning("photo-result 不合格：%s", exc)
            return None
