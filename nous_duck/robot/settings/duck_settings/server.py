"""設定頁的 HTTP 伺服器（只用標準函式庫）。

- GET  /                      頁面（單一 HTML，資源全部內嵌）
- GET  /api/state             全部設定（schema、目前值、預設值、生效狀態）、系統狀態、變更紀錄
- GET  /api/expressions       表情預覽圖（第一次會花幾秒渲染）
- POST /api/save              {changes, base_revision, confirm_measurements}
- POST /api/reset             {keys, base_revision}
- POST /api/restore_previous  {}
- POST /api/preview_expression {name}   請 duckd 在眼睛上顯示幾秒（duckd 沒有這個能力就回報不能）
- GET  /api/sound?name=…      表情音效的 wav（JSON 包 base64），給瀏覽器在這台裝置上試聽（ADR-0024）
- POST /api/sound_preview     {name}   請 duck-voice 用鴨子喇叭播一次，轉達它的回覆（播了／被擋下的原因／沒有回應）
- POST /api/moves_save        {move, base_revision}         新增或修改一筆語音動作（`moves.json`）
- POST /api/moves_delete      {id, base_revision}           刪除一筆自訂的（內建的不能刪）
- POST /api/moves_enable      {id, enabled, base_revision}  啟用或停用
- POST /api/moves_restore_previous {}
- POST /api/voice_save        {voice: {settings, expressions}, base_revision}  語音辨識詞（`voice.json`，ADR-0021）
- POST /api/projector         {action}                      請 duckd 投測試圖（test）、關掉投影（off）或只送一次遙控器的電源鍵（ir-power）；不碰舵機
- POST /api/try_move          {id} 或 {move}                請 duckd 試播（**頭會動**；duckd 決定能不能接手）
- POST /api/try_move_stop     {}
- POST /api/rest_head         {}                            請 duckd 把頭慢慢放到休息姿勢再放鬆（**頭會動**；ADR-0014 §G）
- POST /api/eyes_reinit       {hard}                        請 duckd 重新初始化眼睛螢幕（硬＝拉 RES，兩眼黑一下；不碰舵機）
- GET  /api/try_move_status                                 duckd 回報的試播進度
- GET  /api/walk_status                                     duckd 回報的走路交接狀態（ADR-0022；`walk.py`）
- POST /api/walk_start        {suspended, confirmed}        請 duckd 開始走路交接（**腿會動**；條件由 duckd 檢查）
- POST /api/walk_hold         {dir, press}                  按住：頁面每 0.1 s 送一次，duckd 每筆只管 0.3 s；伺服器不續送
- POST /api/walk_release      {press, why}                  放開（速度 0）
- POST /api/walk_resume／walk_pause／walk_stop {}
- GET  /api/errand_status                                   「叫人起床」的預約、總開關與每一趟的回答（ADR-0035；`errand.py`）
- POST /api/errand_create      {place, date, time}          新增預約（設好就生效；規則由 duckd 檢查）
- POST /api/errand_replace     {id, place, date, time}      修改＝作廢舊的、建立新的
- POST /api/errand_cancel      {id}
- POST /api/errand_unattended  {enabled, acknowledged}      「沒人在場」總開關（能不能開由 duckd 判斷）
- POST /api/errand_trip_answer {run_id, smooth}             這一趟順利或不順利
- GET  /healthz

存取範圍（ADR-0019 §2.4）：
- 只接受**區網內**的來源位址（loopback、私有網段、link-local）；其他一律 403。
- 寫入只接受 JSON，要帶標頭 `X-Duck-Settings: 1`，而且 `Origin`（瀏覽器會帶）要是這個頁面自己：
  別的網站沒辦法叫瀏覽器跨站送出這種請求。
- `Host` 標頭要是 IP、`localhost`、`*.local` 或這台機器的名字（擋 DNS rebinding）。
- **不用密碼、不用登入**（使用者 2026-11-26 決定：「設定網頁要對區網開放，不用密碼」）。`--require-token` 是選用的，預設關。
- 不做任何對外網的穿透或轉送；頁面與 API 不回傳任何金鑰、權杖或 Wi-Fi 密碼。
"""
from __future__ import annotations

import gzip
import hmac
import ipaddress
import json
import logging
import socket
import threading
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs

from . import __version__, schema, status
from . import errand as er
from . import moves as mv
from . import voice as vc
from . import sysinfo as si
from . import walk as wk
from .console_proxy import LOGGED_ACTIONS, ConsoleProxy
from .eyes_preview import ExpressionPreviews
from .sound_preview import SoundLibrary, preview_on_duck
from .store import SaveError, Store

log = logging.getLogger("duck_settings")
MAX_BODY = 64 * 1024
WEB_DIR = Path(__file__).resolve().parent / "web"
PREVIEW_SECONDS = 5.0


def is_lan_address(text: str) -> bool:
    try:
        ip = ipaddress.ip_address(text.split("%", 1)[0])
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return ip.is_loopback or ip.is_link_local or ip.is_private


def host_allowed(host_header: str, extra: tuple[str, ...] = ()) -> bool:
    host = host_header.strip().lower()
    if host.startswith("["):  # [IPv6]:port
        host = host[1:].split("]", 1)[0]
    elif host.count(":") == 1:
        host = host.rsplit(":", 1)[0]
    if not host:
        return False
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        pass
    me = socket.gethostname().lower()
    return host == "localhost" or host.endswith(".local") or host in (me, me.split(".", 1)[0]) or host in extra


def same_origin(origin: str, host_header: str) -> bool:
    """`Origin` 標頭要和這個頁面自己的位址一樣（http://<Host>）。別的網頁、`null`（沙箱或檔案）都不算。"""
    return origin.strip().lower() == "http://" + host_header.strip().lower()


class SettingsApp:
    def __init__(self, store: Store, *, token: str | None = None, html: bytes | None = None, service_runner=None,
                 duckd_sockets=None, allow_hosts: tuple[str, ...] = (), display_name: str | None = None, console: ConsoleProxy | None = None):
        self.store = store
        self.moves = mv.MovesStore(store.directory)
        self.voice = vc.VoiceStore(store.directory)
        # 同一句話不能同時對到語音動作和設定／表情：兩邊存檔時都拿對方的說法來檢查
        self.moves.reserved_phrases = lambda: self.voice.load().owners()
        self.voice.reserved_phrases = self._move_phrases
        self.token = token
        self.html = html if html is not None else (WEB_DIR / "index.html").read_bytes()
        self.html_gz = gzip.compress(self.html, compresslevel=6)
        self.previews = ExpressionPreviews()
        self.sounds = SoundLibrary()
        #: 「用鴨子喇叭播」：預設送給 duck-voice（測試換成假的）
        self.sound_on_duck = preview_on_duck
        self.service_runner = service_runner
        self.duckd_sockets = duckd_sockets
        self.allow_hosts = allow_hosts
        #: 鏡頭服務的即時狀態檔；測試換成別的路徑
        self.camera_live_path = status.CAMERA_LIVE
        self.display_name = display_name
        self.console = console if console is not None else ConsoleProxy(None)
        self._status_lock = threading.Lock()
        self._status: tuple[float, dict, dict, dict] | None = None
        self.walk = wk.WalkControl(duckd_sockets, self._log_try)
        self.errands = er.ErrandControl(duckd_sockets, self._log_try)
        # 頂端系統資訊（sysinfo.py）：Pi 本機的 /proc、/sys 讀值；測試可以換掉
        self.pi_extra = lambda: si.pi_extra(data_dir=store.directory)
        self.servo_seen = si.ServoSeen()
        self._sysinfo: list[dict] = []

    def _system(self) -> tuple[dict, dict, dict]:
        """服務狀態每秒最多查一次（systemctl 是子行程）。"""
        with self._status_lock:
            now = time.monotonic()
            if self._status is None or now - self._status[0] > 1.0:
                services, duckd, pi = (status.service_states(self.service_runner), status.duckd_summary(self.duckd_sockets),
                                       status.pi_summary())
                pi.update(self.pi_extra())
                self.servo_seen.update(duckd)
                walk_state = None
                if duckd.get("reachable") and duckd.get("servo_voltage_v") is None:  # 沒讀值時才問是不是在走路交接
                    walk_state = self.walk.status().get("state")
                try:
                    cur = self.store.load().values
                    lb, refuse = float(cur["eyes.low_battery_warn_v"]), float(cur["power.refuse_volt"])
                except Exception:  # noqa: BLE001  設定檔讀不到就用預設預警線
                    lb, refuse = si.LOW_BATTERY_WARN_DEFAULT_V, si.VOLT_WARN_V
                self._sysinfo = si.strip_view(si.view(duckd, pi, self.servo_seen, walk_state, __version__, low_battery_v=lb, refuse_v=refuse))
                self._status = (now, services, duckd, pi)
            return self._status[1], self._status[2], self._status[3]

    def state(self) -> dict:
        view = self.store.load()
        services, duckd, pi = self._system()
        reports = status.reports_of(self.store.directory)
        eff = status.effects(view, self.store.directory, services, reports)
        settings = []
        last = vc.last_changes(self.store.changes(500))
        for s in schema.SETTINGS:
            d = s.public()
            if s.key in last:
                d["last_change"] = last[s.key]
            d["value"] = status.shown_value(view, s, reports)
            d["source"] = view.source(s.key)
            d["stored"] = s.key in view.stored
            d["effect"] = eff[s.key]
            settings.append(d)
        return {
            "version": __version__, "schema_version": schema.SCHEMA_VERSION,
            "sections": [{"id": i, "label": lab, "description": desc} for i, lab, desc in schema.SECTIONS],
            "settings": settings, "revision": view.revision, "problems": list(view.problems),
            "services": services, "alerts": status.alerts(self.store.directory, services), "duckd": duckd, "pi": {**pi, "hostname": self.display_name or pi["hostname"]}, "never_here": list(status.NEVER_HERE),
            "changes": self.store.changes(20), "has_previous": self.store.previous() is not None,
            "access": {"token_required": self.token is not None, "lan_only": True},
            "directory": str(self.store.directory),
            "moves": self._moves_state(duckd),
            "voice": self._voice_state(duckd),
            "sysinfo": self._sysinfo,
            "camera_live": status.camera_live(self.camera_live_path),
        }

    # ---------------------------------------------------------------- 語音辨識詞（ADR-0021）
    def _move_phrases(self) -> dict[str, str]:
        view = self.moves.load()
        return {mv.phrase_key(p): f"語音動作「{m['label']}」" for m in view.moves for p in m["phrases"]}

    def _voice_state(self, duckd: dict) -> dict:
        view = self.voice.load()
        rules = []
        for r in vc.RULES:
            rules.append({"key": r.key, "label": r.label, "directions": list(r.directions), "step": r.step, "why": r.why,
                          "defaults": {d: list(r.defaults.get(d, ())) for d in r.directions}, "phrases": view.settings[r.key]})
        info = duckd.get("voice_phrases") if duckd.get("reachable") else None
        return {
            "revision": view.revision, "problems": list(view.problems), "from_file": view.from_file, "rules": rules,
            "not_voice": {s.key: vc.not_voice_reason(s) for s in schema.SETTINGS if s.key not in vc.BY_KEY},
            "direction_label": dict(vc.DIRECTION_LABEL),
            "expressions": [{"name": n, "label": vc.EXPRESSION_LABEL[n], "phrases": view.expressions[n],
                             "defaults": list(vc.EXPRESSION_DEFAULTS.get(n, ()))} for n in schema.SOCIAL_EXPRESSIONS],
            "expression_seconds": vc.EXPRESSION_SECONDS,
            "duckd_revision": info.get("revision") if info else None,
            "duckd_reports_voice": info is not None,
            "duckd_problems": info.get("problems", []) if info else [],
        }

    def _voice_save(self, body: dict, client: str) -> dict:
        rev = body.get("base_revision")
        if rev is not None and (not isinstance(rev, int) or isinstance(rev, bool)):
            raise vc.VoiceError({"_": "base_revision 的格式不對"})
        return self.voice.save(body.get("voice"), "web", base_revision=rev, client=client)

    # ---------------------------------------------------------------- 語音動作
    def _limits(self, duckd: dict | None = None) -> tuple[dict | None, tuple | None]:
        """duckd 回報的頭部上限（度）與動作庫名稱。duckd 沒在跑或沒回報就是 None（有角度或動作庫的動作存不進去）。"""
        if duckd is None:
            duckd = self._system()[1]
        info = duckd.get("moves") if duckd.get("reachable") else None
        if not info:
            return None, None
        return info.get("head_limits_deg"), (tuple(info["gestures"]) if info.get("gestures") is not None else None)

    def _moves_state(self, duckd: dict) -> dict:
        limits, gestures = self._limits(duckd)
        view = self.moves.load(head_limits=limits, gestures=gestures)
        info = duckd.get("moves") if duckd.get("reachable") else None
        return {
            "list": view.moves, "revision": view.revision, "problems": list(view.problems), "from_file": view.from_file,
            "has_previous": self.moves.previous() is not None,
            "head_limits_deg": {j: list(v) for j, v in limits.items()} if limits else None,
            "gestures": list(gestures) if gestures is not None else None,
            "duckd_revision": info.get("revision") if info else None,
            "duckd_problems": info.get("problems", []) if info else [],
            "duckd_reports_moves": info is not None,
            "bounds_now_deg": info.get("bounds_now_deg") if info else None,
            "axes": [{"field": f, "joint": j, "label": mv.AXIS_LABEL[j]} for f, j in mv.POSE_AXES.items()],
            "rules": {"phrases_max": mv.PHRASES_MAX, "phrase_max_chars": mv.PHRASE_MAX_CHARS, "steps_max": mv.STEPS_MAX,
                      "label_max": mv.LABEL_MAX, "total_max_s": mv.TOTAL_MAX_S, "text_pattern": mv.TEXT_PATTERN, "text_rule": mv.TEXT_RULE,
                      "tested_range_deg": {j: list(v) for j, v in mv.TESTED_RANGE_DEG.items()}, "tested_source": mv.TESTED_SOURCE, "duration_s": list(mv.DURATION_RANGE_S), "hold_s": list(mv.HOLD_RANGE_S),
                      "id_pattern": mv.ID_RE.pattern, "builtin_ids": list(mv.BUILTIN_IDS)},
            "try_move": duckd.get("try_move"),
        }

    def _moves_command(self, action: str, body: dict, client: str) -> dict:
        limits, gestures = self._limits()
        rev = body.get("base_revision")
        if rev is not None and (not isinstance(rev, int) or isinstance(rev, bool)):
            raise mv.MoveError({"_": "base_revision 的格式不對"})
        kw = {"head_limits": limits, "gestures": gestures, "client": client}
        if action == "moves_save":
            r = self.moves.upsert(body.get("move"), "web", base_revision=rev, **kw)
        elif action == "moves_delete":
            r = self.moves.delete(body.get("id"), "web", base_revision=rev, **kw)
        elif action == "moves_enable":
            if not isinstance(body.get("enabled"), bool):
                raise mv.MoveError({"_": "enabled 要是 true 或 false"})
            r = self.moves.set_enabled(body.get("id"), body["enabled"], "web", base_revision=rev, **kw)
        else:
            r = self.moves.restore_previous("web", **kw)
        return {"revision": r.revision, "added": r.added, "removed": r.removed, "changed": r.changed}

    def _try_move(self, body: dict, client: str = "") -> dict:
        """試播會讓頭出力，而這一頁在區網開放、沒有密碼：每一次（成功、被拒、失敗）都記進變更紀錄
        （時間、來源 IP、已存的 id 或草稿、結果）。草稿只記代號與步數，不記完整內容。"""
        if isinstance(body.get("move"), dict):
            mid = body["move"].get("id")
            target = {"draft": True, "id": mid if isinstance(mid, str) and mv.ID_RE.match(mid) else None,
                      "steps": len(body["move"]["steps"]) if isinstance(body["move"].get("steps"), list) else None}
        else:
            target = {"id": body["id"] if isinstance(body.get("id"), str) and mv.ID_RE.match(body["id"]) else None}
        try:
            r = self._try_move_inner(body)
        except SaveError as exc:
            self._log_try("try_move", client, target, {"try_failed": "failed", "unavailable": "unavailable"}.get(exc.code, "rejected"),
                          (exc.errors.get("_") or str(exc))[:200], duckd_code=getattr(exc, "extra", {}).get("duckd_code"))
            raise
        self._log_try("try_move", client, target, "started", play_id=r.get("play_id"),
                      engaged_temporarily=r.get("engaged_temporarily"), clamped=r.get("clamped"))
        return r

    def _log_try(self, event: str, client: str, target: dict | None, result: str, detail: str = "", **extra) -> None:
        entry = {"source": "web", "from": client[:64], "event": event, "result": result, "detail": detail,
                 **({"target": target} if target is not None else {}), **{k: v for k, v in extra.items() if v is not None}}
        try:
            self.store.log_event(entry)
        except OSError:
            log.exception("試播紀錄寫不進去")

    def _try_move_inner(self, body: dict) -> dict:
        if "move" in body:
            limits, gestures = self._limits()
            # 先在這裡檢查一次（說明比較清楚），duckd 收到後會用它自己的上限再檢查、執行時再夾一次
            mv.normalize_move(body["move"], head_limits=limits, gestures=gestures)
            req = {"cmd": "try_move", "move": body["move"]}
        elif isinstance(body.get("id"), str):
            req = {"cmd": "try_move", "id": body["id"]}
        else:
            raise SaveError({"_": "要給 id（已存的）或 move（還沒存的）"})
        reply = status.duckd_request(req, self.duckd_sockets, timeout=5.0)
        if reply is None:
            raise SaveError({"_": "duckd 沒在跑（或連不上它的本機控制介面），不能試播；頭不會動"}, code="unavailable")
        if not reply.get("ok"):
            why = str(reply.get("error") or "沒有說明原因")
            if reply.get("code") == "unknown_cmd" or "unknown cmd" in why:
                why = "執行中的 duckd 還沒有試播的功能（舊版）"
            elif reply.get("code") == "unavailable":
                why = f"duckd 讀不到語音動作對應表（{why}）。通常是 Pi 上的設定頁程式比 duckd 舊，要先部署設定頁"
            err = SaveError({**{str(k)[:80]: str(v)[:200] for k, v in (reply.get("errors") or {}).items()}, "_": f"duckd 沒有試播：{why}；頭不會動"},
                            code="try_failed")
            err.extra = {"duckd_code": str(reply.get("code") or "")}
            raise err
        with self._status_lock:
            self._status = None  # 下一次讀狀態要問到最新的試播進度
        keep = ("play_id", "source", "engaged_temporarily", "duration_s", "clamped", "clamp_detail", "slowed_steps")
        return {k: reply.get(k) for k in keep}

    def estop_all(self, client: str = "") -> dict:
        """設定頁頂端的「緊急停止」：控制台連著匯流排就叫它停（關全部扭力），duckd 一定叫。各自的結果照實回報。

        控制台沒連著匯流排時不叫它：它會自己開序列埠去關扭力，而那時匯流排是 duckd 的，兩邊同時寫會互搶。"""
        out: dict = {"console": None, "duckd": None}
        st = self.console.call("state") if self.console.enabled else None
        if not self.console.enabled:
            out["console"] = {"ok": None, "sent": False, "message": "這個設定頁沒有整合舵機控制台：沒有送到"}
        elif st is None:
            out["console"] = {"ok": None, "sent": False, "message": "控制台沒在跑：沒有送到"}
        elif not st.get("connected"):
            out["console"] = {"ok": None, "sent": False, "message": "控制台沒連著匯流排，不用停（沒有送）"}
        else:
            r = self.console.call("estop", {})
            out["console"] = {"ok": bool(r and r.get("ok")), "message": "控制台已緊急停止（全部扭力關）" if r and r.get("ok")
                              else f"控制台沒有停：{(r or {}).get('error', '連不上')}"}
        r = status.duckd_request({"cmd": "estop"}, self.duckd_sockets)
        out["duckd"] = ({"ok": None, "sent": False, "message": "duckd 沒在跑：沒有送到"} if r is None else
                        {"ok": bool(r.get("ok")), "message": "duckd 已緊急停止（頭部放鬆、鎖定，不再接手）" if r.get("ok")
                         else f"duckd 沒有停：{r.get('error', '沒有說明原因')}"})
        out["stopped_any"] = any(v and v.get("ok") for v in out.values() if isinstance(v, dict))
        out["reached_any"] = any(v and v.get("sent", True) for v in out.values() if isinstance(v, dict))
        out["failed_any"] = any(v and v.get("ok") is False for v in out.values() if isinstance(v, dict))
        out["clear_hint"] = "解除：控制台在「舵機控制台」分區按「解除緊急停止」；duckd 要在鴨子本機執行 duckd-ctl clear-estop"
        self._log_try("estop_all", client, None, "stopped" if out["stopped_any"] and not out["failed_any"] else "failed",
                      "；".join(v["message"] for v in out.values() if isinstance(v, dict) and v.get("message"))[:200])
        return out

    def try_move_status(self) -> dict:
        reply = status.duckd_request({"cmd": "status"}, self.duckd_sockets)
        if reply is None:
            return {"reachable": False, "try_move": None}
        tm = reply.get("try_move")
        return {"reachable": True, "try_move": tm if isinstance(tm, dict) else None}

    def command(self, action: str, body: dict, client: str = "") -> dict:
        if action == "save":
            r = self.store.apply(body.get("changes"), "web", base_revision=_rev(body.get("base_revision")),
                                 confirm_measurements=body.get("confirm_measurements") is True, client=client)
        elif action == "reset":
            keys = body.get("keys")
            if not isinstance(keys, list) or not keys or not all(isinstance(k, str) for k in keys):
                raise SaveError({"_": "keys 要是設定名稱的清單"})
            r = self.store.reset(keys, "web", base_revision=_rev(body.get("base_revision")), client=client)
        elif action == "restore_previous":
            r = self.store.restore_previous("web", client=client)
        elif action == "preview_expression":
            return self._preview(body.get("name"))
        elif action == "sound_preview":
            return {"result": self.sound_on_duck(body.get("name"))}
        elif action in ("moves_save", "moves_delete", "moves_enable", "moves_restore_previous"):
            return self._moves_command(action, body, client)
        elif action == "voice_save":
            return self._voice_save(body, client)
        elif action == "estop_all":
            return self.estop_all(client)
        elif action == "try_move":
            return self._try_move(body, client)
        elif action in wk.ACTIONS:
            return self.walk.command(action, body, client)
        elif action in er.ACTIONS:
            return self.errands.command(action, body, client)
        elif action == "rest_head":
            return self._rest_head(client)
        elif action == "eyes_reinit":
            return self._eyes_reinit(body.get("hard", True))
        elif action == "projector":
            return self._projector(body.get("action"))
        elif action == "try_move_stop":
            reply = status.duckd_request({"cmd": "try_move_stop"}, self.duckd_sockets)
            if reply is None:
                self._log_try("try_move_stop", client, None, "unavailable", "duckd 沒在跑")
                raise SaveError({"_": "duckd 沒在跑，沒有試播可以停"}, code="unavailable")
            if not reply.get("ok"):
                why = str(reply.get("error", "沒有說明原因"))[:200]
                self._log_try("try_move_stop", client, None, "failed", why)
                raise SaveError({"_": f"duckd 沒有停：{why}"}, code="try_failed")
            self._log_try("try_move_stop", client, None, "stopped")
            return {"stopped": True}
        else:
            raise KeyError(action)
        return {"changed": r.changed, "skipped": r.skipped, "revision": r.revision}

    def _rest_head(self, client: str) -> dict:
        """「放到休息姿勢」：頭會動，和試播一樣每一次都記進變更紀錄。duckd 會等到放鬆完才回覆（最多約 12 秒）。"""
        reply = status.duckd_request({"cmd": "rest"}, self.duckd_sockets, timeout=15.0)
        if reply is None:
            self._log_try("rest_head", client, None, "unavailable", "duckd 沒在跑")
            raise SaveError({"_": "duckd 沒在跑（或連不上它的本機控制介面），頭不會動"}, code="unavailable")
        if not reply.get("ok") and ("unknown cmd" in str(reply.get("error", ""))):
            self._log_try("rest_head", client, None, "failed", "duckd 是舊版")
            raise SaveError({"_": "執行中的 duckd 還沒有「放到休息姿勢」的功能（舊版）；頭不會動"}, code="try_failed")
        hw = reply.get("hold_watch") if isinstance(reply.get("hold_watch"), dict) else {}
        with self._status_lock:
            self._status = None
        if not reply.get("rested"):
            # duckd 沒有在控制頭（已經放鬆、或沒接手過）：什麼都沒做
            self._log_try("rest_head", client, None, "noop", "頭本來就沒有由 duckd 出力")
            return {"rested": False, "relaxed": hw.get("state") == "relaxed",
                    "message": "頭本來就沒有由 duckd 出力（已經放鬆，或沒有接手過），沒有動作。"}
        if not reply.get("ok"):
            self._log_try("rest_head", client, None, "failed", "放到休息姿勢逾時")
            raise SaveError({"_": "duckd 放到休息姿勢逾時，頭部可能還在出力；請看系統狀態，或扶著頭用舵機控制台關扭力"}, code="try_failed")
        self._log_try("rest_head", client, None, "relaxed")
        return {"rested": True, "relaxed": True, "message": "頭已經放到休息姿勢、放鬆了（扭力關、匯流排放開）。"}

    def _eyes_reinit(self, hard) -> dict:
        """眼睛螢幕黑掉（背光亮著）時用：duckd 重送初始化並整幀重畫。螢幕沒有回讀，`confirmed` 只代表送進了 SPI。"""
        if not isinstance(hard, bool):
            raise SaveError({"_": "hard 要是 true 或 false"})
        reply = status.duckd_request({"cmd": "eyes-reinit", "hard": hard}, self.duckd_sockets, timeout=6.0)
        if reply is None:
            raise SaveError({"_": "duckd 沒在跑（或連不上它的本機控制介面），螢幕沒有重新初始化"}, code="unavailable")
        err = str(reply.get("error", ""))
        if not reply.get("ok") and "unknown cmd" in err:
            raise SaveError({"_": "執行中的 duckd 還沒有重新初始化螢幕的功能（舊版）"}, code="unavailable")
        if not reply.get("ok") and "no hardware panel" in err:
            raise SaveError({"_": "duckd 沒有在用實體眼睛螢幕（只有虛擬面板），沒有東西可以重新初始化"}, code="unavailable")
        if not reply.get("ok"):
            raise SaveError({"_": f"沒有確認做完（{reply.get('status', 'unknown')}）：{err or '沒有說明原因'}"[:200]}, code="try_failed")
        log.info("眼睛螢幕重新初始化（%s）", "硬" if hard else "軟")
        with self._status_lock:
            self._status = None
        return {"hard": hard, "status": reply.get("status"),
                "message": ("已拉重置腳並重新初始化兩片眼睛（會黑一下）" if hard else "已重送兩片眼睛的初始化指令")
                + "。螢幕沒有回讀，畫面有沒有回來請看鴨子。"}

    def _projector(self, action) -> dict:
        """投測試圖或關掉。`test` 的成功只代表開始做；光有沒有照到地上，鴨子讀不到。"""
        if action not in ("test", "off", "ir-power"):
            raise SaveError({"_": "action 要是 test、off 或 ir-power"})
        reply = status.duckd_request({"cmd": "projector", "action": action}, self.duckd_sockets, timeout=15.0)
        with self._status_lock:
            self._status = None
        if reply is None:
            raise SaveError({"_": "duckd 沒在跑（或連不上它的本機控制介面），沒有動作"}, code="unavailable")
        err = str(reply.get("error", ""))
        if not reply.get("ok") and "unknown cmd" in err:
            raise SaveError({"_": "執行中的 duckd 還沒有投影的功能（舊版）"}, code="unavailable")
        if not reply.get("ok"):
            raise SaveError({"_": err[:200] or "沒有說明原因"}, code="unavailable" if reply.get("cause") == "projector_disabled" else "try_failed")
        log.info("投影：%s", {"test": "投測試圖", "off": "關掉", "ir-power": "送一次電源鍵"}[action])
        if action == "ir-power":
            return {"message": "送出一次電源鍵了。鴨子不知道投影機有沒有收到，請看投影機。"}
        if action == "off":
            if reply.get("was_on") and (reply.get("projector") or {}).get("ir"):
                return {"message": "畫面關掉了，接著用紅外線送關機鍵。鴨子不知道投影機有沒有收到，請看投影機。"}
            return {"message": "投影關掉了。" if reply.get("was_on") else "投影本來就關著。"}
        wait = reply.get("expect_s")
        return {"message": "開始投測試圖" + (f"，最多約 {wait:.0f} 秒" if isinstance(wait, (int, float)) else "") + "。鴨子不知道光有沒有照到地上，請看地面。"}

    def _preview(self, name) -> dict:
        if name not in schema.EXPRESSIONS:
            raise SaveError({"_": f"沒有這個表情：{name!r}"})
        reply = status.duckd_request({"cmd": "express", "name": name, "duration_s": PREVIEW_SECONDS}, self.duckd_sockets)
        if reply is None:
            raise SaveError({"_": "duckd 沒在跑（或連不上它的本機控制介面），不能在鴨子上預覽"}, code="unavailable")
        if not reply.get("ok"):
            raise SaveError({"_": f"duckd 拒絕：{reply.get('error', '沒有說明原因')}"}, code="unavailable")
        return {"shown": name, "seconds": PREVIEW_SECONDS, "panel": reply.get("panel", "unknown")}


def _rev(value) -> dict | None:
    if value is None:
        return None
    if not isinstance(value, dict) or not all(isinstance(v, int) and not isinstance(v, bool) for v in value.values()):
        raise SaveError({"_": "base_revision 的格式不對"})
    return value


def make_handler(app: SettingsApp):
    class Handler(BaseHTTPRequestHandler):
        server_version = f"NousDuckSettings/{__version__}"

        def log_message(self, fmt, *args):  # 不記每個請求
            pass

        def _send(self, code: int, body: bytes, ctype: str, extra: dict | None = None) -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            if "X-Frame-Options" not in (extra or {}):  # 預設不給別的頁面嵌；只有控制台頁面給同源嵌
                self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "no-referrer")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _json(self, code: int, data: dict) -> None:
            self._send(code, json.dumps(data, ensure_ascii=False).encode(), "application/json; charset=utf-8")

        def _gate(self, api: bool) -> bool:
            if not is_lan_address(self.client_address[0]):
                self._json(HTTPStatus.FORBIDDEN, {"ok": False, "error": "設定頁只給家裡區網內的裝置用"})
                return False
            if not host_allowed(self.headers.get("Host", ""), app.allow_hosts):
                self._json(HTTPStatus.FORBIDDEN, {"ok": False, "error": "請用鴨子的 IP 或 duck-pi4.local 開這個頁面"})
                return False
            if api and app.token is not None:
                if not hmac.compare_digest(self.headers.get("X-Duck-Token", "").encode(), app.token.encode()):
                    self._json(HTTPStatus.UNAUTHORIZED, {"ok": False, "error": "token 不對或沒有帶。用部署腳本印出的網址開啟（#t=…）"})
                    return False
            return True

        def do_GET(self):  # noqa: N802
            path = self.path.split("?", 1)[0]
            if path == "/healthz":
                self._send(HTTPStatus.OK, b"ok\n", "text/plain")
            elif path in ("/", "/index.html"):
                if not self._gate(api=False):
                    return
                csp = {"Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; img-src data:; connect-src 'self'; frame-src 'self'; base-uri 'none'; form-action 'none'"}
                if "gzip" in self.headers.get("Accept-Encoding", ""):
                    self._send(HTTPStatus.OK, app.html_gz, "text/html; charset=utf-8", {"Content-Encoding": "gzip", **csp})
                else:
                    self._send(HTTPStatus.OK, app.html, "text/html; charset=utf-8", csp)
            elif path == "/api/state":
                if self._gate(api=True):
                    self._json(HTTPStatus.OK, {"ok": True, **app.state()})
            elif path == "/api/expressions":
                if self._gate(api=True):
                    self._json(HTTPStatus.OK, {"ok": True, **app.previews.get()})
            elif path == "/api/sound":
                if self._gate(api=True):
                    name = parse_qs(self.path.split("?", 1)[1] if "?" in self.path else "").get("name", [""])[0]
                    try:
                        self._json(HTTPStatus.OK, {"ok": True, **app.sounds.get(name)})
                    except (LookupError, OSError) as exc:
                        self._json(HTTPStatus.NOT_FOUND, {"ok": False, "error": str(exc)})
            elif path == "/console":
                self._send(HTTPStatus.MOVED_PERMANENTLY, b"", "text/plain", {"Location": "/console/"})
            elif path in ("/console/", "/console/index.html", "/console/api/state", "/console/api/history"):
                if not self._gate(api=False):  # token 由控制台自己檢查（它的 --require-token）
                    return
                self._proxy("GET", path[len("/console"):] if path != "/console/index.html" else "/", None)
            elif path == "/api/try_move_status":
                if self._gate(api=True):
                    self._json(HTTPStatus.OK, {"ok": True, **app.try_move_status()})
            elif path == "/api/walk_status":
                if self._gate(api=True):
                    self._json(HTTPStatus.OK, {"ok": True, **app.walk.status()})
            elif path == "/api/errand_status":
                if self._gate(api=True):
                    self._json(HTTPStatus.OK, {"ok": True, **app.errands.status()})
            else:
                self._json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "找不到"})

        def _proxy(self, method: str, sub: str, body: bytes | None, before_send=None) -> None:
            st, raw, hdrs = app.console.forward(method, sub, body, {
                "X-Duck-Token": self.headers.get("X-Duck-Token"), "Content-Type": self.headers.get("Content-Type"),
                "Accept-Encoding": self.headers.get("Accept-Encoding") if sub == "/" else None})
            if before_send:
                before_send(st, raw)
            ctype = hdrs.pop("Content-Type", "application/octet-stream")
            if sub == "/":
                hdrs["X-Frame-Options"] = "SAMEORIGIN"  # 設定頁用同源 iframe 嵌進來
            self._send(st, raw, ctype, hdrs)

        def _console_post(self, path: str) -> None:
            """轉給控制台的指令：區網、Host、同源；JSON；要帶 X-Duck-Token 標頭（控制台頁面本來就會帶，跨站送不出這個標頭）。"""
            if not self._gate(api=False):
                return
            origin = self.headers.get("Origin")
            if origin is not None and not same_origin(origin, self.headers.get("Host", "")):
                self._json(HTTPStatus.FORBIDDEN, {"ok": False, "error": "不接受別的網頁送來的請求"})
                return
            if self.headers.get("X-Duck-Token") is None or "application/json" not in self.headers.get("Content-Type", ""):
                self._json(HTTPStatus.FORBIDDEN, {"ok": False, "error": "只接受控制台頁面自己送出的請求"})
                return
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                length = -1
            if length < 0 or length > MAX_BODY:
                self._json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"ok": False, "error": "內容太大"})
                return
            body = self.rfile.read(length)
            action = path[len("/console/api/"):]
            def log_it(st, raw):
                if action not in LOGGED_ACTIONS:
                    return
                try:
                    why = json.loads(raw).get("error", "") if st != 200 else ""
                except ValueError:
                    why = ""
                app._log_try("console_" + action, self.client_address[0], None, "ok" if st == 200 else "failed", str(why)[:200])

            self._proxy("POST", "/api/" + action, body, log_it)

        def do_POST(self):  # noqa: N802
            path = self.path.split("?", 1)[0]
            if path.startswith("/console/api/"):
                self._console_post(path)
                return
            if not path.startswith("/api/"):
                self._json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "找不到"})
                return
            if not self._gate(api=True):
                return
            origin = self.headers.get("Origin")
            if origin is not None and not same_origin(origin, self.headers.get("Host", "")):
                self._json(HTTPStatus.FORBIDDEN, {"ok": False, "error": "不接受別的網頁送來的請求"})
                return
            if self.headers.get("X-Duck-Settings") != "1" or "application/json" not in self.headers.get("Content-Type", ""):
                self._json(HTTPStatus.FORBIDDEN, {"ok": False, "error": "只接受設定頁自己送出的請求"})
                return
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                length = -1
            if length < 0 or length > MAX_BODY:
                self._json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"ok": False, "error": "內容太大"})
                return
            try:
                body = json.loads(self.rfile.read(length) or b"{}")
                if not isinstance(body, dict):
                    raise ValueError
            except ValueError:
                self._json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "body 不是 JSON 物件"})
                return
            action = path[len("/api/"):]
            try:
                result = app.command(action, body, self.client_address[0])
            except KeyError:
                self._json(HTTPStatus.NOT_FOUND, {"ok": False, "error": f"沒有這個動作：{action}"})
                return
            except SaveError as exc:
                code = {"conflict": HTTPStatus.CONFLICT, "io": HTTPStatus.INTERNAL_SERVER_ERROR, "try_failed": HTTPStatus.CONFLICT,
                        "unavailable": HTTPStatus.SERVICE_UNAVAILABLE}.get(exc.code, HTTPStatus.BAD_REQUEST)
                self._json(code, {"ok": False, "error": exc.errors.get("_") or str(exc), "errors": exc.errors, "code": exc.code,
                                  **getattr(exc, "extra", {})})
                return
            except Exception as exc:  # noqa: BLE001
                log.exception("%s 失敗", action)
                self._json(HTTPStatus.INTERNAL_SERVER_ERROR, {"ok": False, "error": f"伺服器錯誤：{exc}"})
                return
            if action not in ("preview_expression", "sound_preview", "try_move", "try_move_stop", "eyes_reinit", "projector", "estop_all", *wk.ACTIONS, *er.ACTIONS):
                log.info("%s：改了 %s", action, sorted(result.get("changed", {})))
            self._json(HTTPStatus.OK, {"ok": True, **result})

    return Handler


def serve(app: SettingsApp, bind: str, port: int) -> ThreadingHTTPServer:
    httpd = ThreadingHTTPServer((bind, port), make_handler(app))
    httpd.daemon_threads = True
    return httpd
