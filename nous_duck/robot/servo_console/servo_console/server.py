"""HTTP 伺服器（只用標準函式庫）：提供頁面與 JSON API，背景執行控制迴圈。

- GET  /            頁面（duck_console.html，可 gzip）
- GET  /api/state   狀態
- POST /api/<動作>  指令，body 是 JSON

匯流排交接（2026-12-03）：`connect` 先請 duckd 讓出匯流排（`handoff.py`），`release` 之後還給它。
從區網打開 `/` 會導到整合後的設定頁（`--redirect-port`）；本機（設定頁的轉發）照舊拿到頁面。

機體設定（body_profile.py）：雙足（預設）時沒有任何改變。拆腿版（legless）多了 `tracks`（經 duckd 操控整隻鴨子：
tracks_duckd.py；沒加 --tracks-via-duckd 時是 tracks.py，只在調校模式讀履帶狀態、不開車）與 `drive`、`drive_stop`、
`drive_torque`、`drive_speed`、`motion_speed`、`drive_turn`、`drive_stop_mission`、`look`、`express`、`light`、`homebase` 動作；狀態多了 `body`、`tracks`、
`homebase` 欄位，沒有 `feet`。

「鴨子的家」（homebase.py，2026-12-20）：地圖內容只走 `POST /api/homebase`（body `{op: show|check|set, at: [x, y] 或 [x, y, yaw]}`）這一個端點，
`/api/state` 只回開關（`homebase.enabled`、`fixture`），沒有地圖。使用者 2026-12-20 決定不加保護（同一個 Wi-Fi 的人
看得到格局、改得到位置）；之後若要加，擋這個端點即可。
經 duckd 時 IMU 由 duckd 提供（`imu-status`），控制台不開 I2C（ADR-0027 §2.5）。

電壓歷史（voltage_log.py，2026-12-24）：每 3 分鐘一筆存在 Pi 本機，沒開網頁也在記。`POST /api/voltage_history`（body `{range: 24h|7d|30d|90d}`）
只讀；用 POST 是因為設定頁的轉發不帶網址參數。

充電（charge_log.py，2026-12-25）：`/api/state` 的 `charge` 是現在有沒有在充（duckd 的判斷），`POST /api/charge_history`（body 同上）是
每一次充電與插座送出的電。只讀 duckd，不連中控、不碰插座。

預設**不需要 token**（使用者在家裡區網使用，2026-11-25 決定）：同一個網路裡任何人都能操作。
啟動時加 --require-token 才會檢查 HTTP 標頭 X-Duck-Token；頁面網址用 #t=<token> 帶進去。
"""
from __future__ import annotations

import gzip
import hmac
import json
import logging
import math
import threading
import time
from collections import deque
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import __version__
from .charge_log import ChargeLog, charge_now
from .controller import CommandError, Controller
from .handoff import HandoffError, NoHandoff
from .motion_settings import JOYSTICK
from .rest_voltage import RestVoltage
from .system import Sensors, SoundPlayer, pi_status
from .voltage_log import RANGES, VoltageLog, charging_from_duckd, reading_from_duckd

log = logging.getLogger("servo_console")
MAX_BODY = 16 * 1024
LOOP_HZ = 50
HISTORY_S = 900  # 電力歷史：每秒一筆，保留 15 分鐘（只在記憶體，重啟就清空）


class ConsoleApp:
    """把控制核心、感測器、音效、Pi 狀態包在一起，給 HTTP handler 用。"""

    def __init__(self, controller: Controller, sensors: Sensors, sound: SoundPlayer, token: str | None, html: bytes,
                 handoff=None, redirect_port: int | None = None, profile=None, tracks=None, home=None, navgo=None,
                 voltage_log: VoltageLog | None = None, charge_log: ChargeLog | None = None,
                 rest_voltage: RestVoltage | None = None, motion=None):
        self.controller = controller
        #: 機體設定（body_profile.BodyProfile）；None＝雙足（原本的行為）
        self.profile = profile
        #: 拆腿履帶版的驅動舵機（tracks.TrackDrive）；雙足是 None
        self.tracks = tracks
        self.handoff = handoff or NoHandoff()
        #: 拆腿版「鴨子的家」（homebase.Homebase）；None 或沒設定地圖＝關閉
        self.home = home
        #: 拆腿版「點地圖出發」（navgo.NavGo，ADR-0030）；None 或沒設定地圖＝關閉
        self.navgo = navgo
        if navgo is not None:
            navgo.tracks = tracks
            navgo.log = controller.log
        #: 電池電壓的長期歷史；None＝沒有開
        self.voltage_log = voltage_log
        #: 沒有人握著匯流排時自己讀一次電壓；None＝不讀（那段歷史留白）
        self.rest_voltage = rest_voltage
        #: 充電座插座的功率與每一次充電；None＝沒有開
        self.charge_log = charge_log
        #: 三種移動速度的設定（motion_settings.MotionSettings）；None＝這個控制台沒有
        self.motion = motion
        self.redirect_port = redirect_port
        self.sensors = sensors
        self.sound = sound
        self.token = token
        self.html = html
        self.html_gz = gzip.compress(html, compresslevel=6)
        self._stop = threading.Event()
        self._pi: dict = {}
        self.history: deque = deque(maxlen=HISTORY_S)

    # ---- 背景執行緒
    def start(self) -> None:
        threading.Thread(target=self._loop, name="control", daemon=True).start()
        threading.Thread(target=self._monitor, name="monitor", daemon=True).start()

    def _monitor(self) -> None:
        """每秒讀一次 Pi 狀態、記一筆電力歷史（vcgencmd 會花幾十毫秒，不放在控制迴圈或 HTTP 請求裡）。"""
        while not self._stop.is_set():
            try:
                self.sample()
            except Exception:  # noqa: BLE001
                log.exception("監控執行緒錯誤")
            if self.motion is not None:
                try:
                    self.motion.poll()  # 設定頁改了速度：約 1 秒內跟上
                except Exception:  # noqa: BLE001
                    log.exception("讀移動速度設定時出錯")
            self._stop.wait(1.0)

    def sample(self) -> None:
        self._pi = pi_status()
        p = self.controller.power_summary()
        self.history.append(
            {
                "t": round(time.time(), 1),
                "battery_v": p.get("battery_v"),
                "v_min": p.get("servo_v_min"),
                "v_max": p.get("servo_v_max"),
                "current_a": p.get("current_a"),
                "power_w": p.get("power_w"),
                "temp_max_c": p.get("temp_max_c"),
                "cpu_temp_c": self._pi.get("cpu_temp_c"),
                "throttled": self._pi.get("throttled_value"),
            }
        )
        reading = self._voltage_reading(p) or self._rest_reading()
        if self.voltage_log is not None:
            if reading is not None:
                self.voltage_log.why = None
            self.voltage_log.add(reading, self._pi.get("throttled_value"))
        if self.charge_log is not None:
            self.charge_log.add(self._duckd_status(), (reading or {}).get("v"))

    def _duckd_status(self) -> dict | None:
        t = self.tracks
        return t.duckd_status() if getattr(t, "via", None) == "duckd" else None

    def _voltage_reading(self, power: dict) -> dict | None:
        """現在的電池電壓：調校模式用控制台自己讀的，其他時候用 duckd 的。都沒有就是 None（那段歷史留白）。"""
        status = self._duckd_status()
        if power.get("available"):
            if self.controller.fail_count:  # 匯流排讀取正在失敗：彙總裡是舊值
                return None
            return {"v": power["battery_v"], "src": "bus", "chg": charging_from_duckd(status)}
        return reading_from_duckd(status)

    def _rest_reading(self) -> dict | None:
        """這一格還沒有電壓、控制台沒連線、也沒有別人用匯流排時，自己讀一次（rest_voltage.py）。"""
        if self.rest_voltage is None or self.voltage_log is None or not self.voltage_log.missing():
            return None
        with self.controller.lock:  # 讀的時候不能同時按「取得控制」
            if self.controller.connected:
                return None
            v = self.rest_voltage.read()
        self.voltage_log.why = self.rest_voltage.why
        if v is not None and self.rest_voltage.tell_duckd is not None:
            self.rest_voltage.tell_duckd(v)  # 沒在跑、舊版不認得：回覆不用管，歷史照記
        return None if v is None else {"v": v, "src": "rest", "chg": charging_from_duckd(self._duckd_status())}

    def stop(self) -> None:
        self._stop.set()
        for history in (self.voltage_log, self.charge_log):
            if history is not None:
                history.flush()

    def _loop(self) -> None:
        period = 1.0 / LOOP_HZ
        nxt = time.monotonic()
        while not self._stop.is_set():
            try:
                self.controller.tick()
            except Exception:  # noqa: BLE001 迴圈不能停；記下來
                log.exception("控制迴圈錯誤")
            if self.tracks is not None:
                try:
                    with self.controller.lock:  # 和連線、釋放互斥
                        # 位置舵機緊急停止（使用者按的或過熱、低電壓自動的）時，履帶也照減速斜坡停下並鎖住
                        if self.controller.estop_reason and not self.tracks.drive.estop_reason:
                            self.tracks.estop(self.controller.estop_reason)
                        self.tracks.tick()
                    if self._imu_via_duckd() and self.sensors.is_open():  # duckd 接手 BNO055 了：控制台放掉 I2C
                        self.sensors.close()
                        self.controller.log("info", "IMU 改由 duckd 提供，控制台關掉自己的 I2C")
                except Exception:  # noqa: BLE001
                    log.exception("履帶迴圈錯誤")
            nxt += period
            delay = nxt - time.monotonic()
            if delay < -0.5:
                nxt = time.monotonic()
            self._stop.wait(max(delay, 0.0))

    # ---- API
    def state(self) -> dict:
        data = self.controller.snapshot()
        data["power"] = self.controller.power_summary()
        data.update(self.sensors.snapshot())
        data["pi"] = self._pi
        data["sounds"] = self.sound.names()
        data["version"] = __version__
        data["auth"] = self.token is not None
        data["handoff"] = self.handoff.snapshot()
        if self.profile is not None and self.profile.legless:  # 雙足不加欄位（API 和原本一樣）
            data["body"] = {"key": self.profile.name, "zh": "拆腿版（履帶）", "source": self.profile.source,
                            "removed_ids": sorted(self.profile.absent_ids - self.profile.unwired_ids),
                            "hips": self.profile.hips, "unwired_ids": sorted(self.profile.unwired_ids)}
            data["homebase"] = self._home().view()  # 只有開關，沒有地圖內容
            data["navgo"] = (self.navgo.view() if self.navgo is not None
                             else {"enabled": False, "running": False, "phase": None})  # 沒有座標
        if self.tracks is not None:
            data["tracks"] = self.tracks.snapshot()
            if self.motion is not None:
                data["motion"] = self.motion.view()
            if getattr(self.tracks, "via", None) == "duckd":
                data["charge"] = charge_now(self._duckd_status())
        if self._imu_via_duckd():
            data["imu"] = self.tracks.imu_snapshot()
        return data

    def _imu_via_duckd(self) -> bool:
        """duckd 持有 BNO055（A2 之後）：控制台不開 I2C，IMU 讀值改從 duckd 拿。"""
        return self.tracks is not None and getattr(self.tracks, "via", None) == "duckd" and self.tracks.imu_owned()

    def connect(self) -> dict:
        """先請 duckd 讓出匯流排，再連線；連線失敗就還給 duckd。每一步照實回報。"""
        c = self.controller
        if c.connected:
            return {}
        try:
            lent = self.handoff.lend()
        except HandoffError as exc:
            c.log("error", str(exc))
            log.warning("取得舵機控制失敗：%s", exc)
            raise CommandError(str(exc)) from exc
        if lent:
            c.log("info", lent)
        try:
            # 只判斷一次：「要不要檢查 I2C 有沒有人用」和「控制台要不要自己開 I2C」必須一致
            imu_via_duckd = self._imu_via_duckd()
            if not imu_via_duckd and self.tracks is not None:
                with c.lock:
                    self.tracks.tick(force=True)  # 上次問 duckd 可能剛好逾時（讓出匯流排要好幾秒），重問一次
                imu_via_duckd = self._imu_via_duckd()
            c.connect(check_i2c=not imu_via_duckd)
        except Exception as exc:
            c.log("error", str(exc))
            log.warning("取得舵機控制失敗：%s", exc)
            back = self.handoff.reclaim()
            if back:
                c.log("info", "連線失敗，" + back)
            raise
        if self.tracks is not None:
            with c.lock:
                try:
                    self.tracks.attach()
                except Exception as exc:  # noqa: BLE001 履帶不能用不影響頭部
                    self.tracks.reason = f"驅動舵機連不上：{exc}"
                    c.log("warn", f"履帶：{self.tracks.reason}")
        if not imu_via_duckd:
            self.sensors.open()
        return {"handoff": lent}

    def release(self) -> dict:
        """照原本的規則放開匯流排（不改扭力），再還給 duckd。拆腿履帶版：履帶先照斜坡停下、關扭力。"""
        if self.tracks is not None:
            with self.controller.lock:
                self.tracks.detach()
        self.controller.release()
        self.sensors.close()
        back = self.handoff.reclaim()
        if back:
            self.controller.log("info" if self.handoff.last.get("ok") else "warn", back)
        return {"handoff": back}

    def command(self, action: str, body: dict) -> dict:
        c = self.controller
        names = lambda: _names(c, body.get("joints"))  # noqa: E731
        if action == "motion_speed":
            if self.motion is None:
                raise KeyError(action)
            # 會寫 SD 卡，不能拿著 controller.lock 做（控制迴圈會卡住）
            return self.motion.save(str(body.get("key")), _num(body.get("cm_s")))
        if action == "drive_speed" and self.motion is not None:  # 舊的動作：一樣存進設定，不留兩個不同的值
            return self.motion.save(JOYSTICK, round(_num(body.get("mps")) * 100, 6))
        if action in ("drive", "drive_stop", "drive_torque", "drive_speed", "drive_stop_mission"):
            return self._drive(action, body)
        if action in ("drive_turn", "look", "express", "light"):
            return self._operate(action, body)
        if action in ("voltage_history", "charge_history"):
            history = self.voltage_log if action == "voltage_history" else self.charge_log
            if history is None:
                raise CommandError("這個控制台沒有開電壓歷史" if action == "voltage_history" else "這個控制台沒有開充電紀錄")
            name = body.get("range", "24h")
            if not isinstance(name, str) or name not in RANGES:
                raise CommandError(f"沒有這個範圍：{name}（可以用 {'、'.join(RANGES)}）")
            return history.view(name)
        if action == "homebase":
            return self.homebase(body)
        if action == "navgo":
            return self.navgo_call(body)
        if action == "connect":
            return self.connect()
        elif action == "release":
            return self.release()
        elif action == "estop":
            c.estop()
            if self.tracks is not None:
                self.tracks.estop("使用者按下緊急停止")
        elif action == "reset_estop":
            c.reset_estop()
            if self.tracks is not None:
                self.tracks.reset_estop()
        elif action == "torque":
            c.set_torque(names(), bool(body.get("on")))
        elif action == "targets":
            targets = body.get("targets_deg")
            if not isinstance(targets, dict):
                raise CommandError("缺少 targets_deg")
            return {"notes": c.set_targets({k: math.radians(_num(v)) for k, v in targets.items()})}
        elif action == "hold":
            c.hold()
        elif action == "speed":
            c.set_speed(_num(body.get("deg_s")))
        elif action == "kp":
            c.set_kp(names(), int(_num(body.get("kp"))))
        elif action == "offset":
            c.adjust_offset(str(body.get("joint")), _num(body.get("delta_deg")))
        elif action == "offsets_save":
            return {"backup": c.save_offsets()}
        elif action == "offsets_reload":
            c.reload_offsets()
        elif action == "pose_apply":
            return {"notes": c.apply_pose(str(body.get("key")))}
        elif action == "pose_save":
            c.save_pose(str(body.get("name", "")))
        elif action == "pose_delete":
            c.delete_pose(str(body.get("name", "")))
        elif action == "sound":
            try:
                self.sound.play(str(body.get("name")))
            except ValueError as exc:
                raise CommandError(str(exc)) from exc
        else:
            raise KeyError(action)
        return {}

    def _drive(self, action: str, body: dict) -> dict:
        """拆腿履帶版的履帶指令。雙足沒有這些動作（回 404，和原本一樣）。"""
        from .tracks import TrackError  # noqa: PLC0415

        if self.tracks is None:
            raise KeyError(action)
        t = self.tracks
        try:
            with self.controller.lock:
                if action == "drive":
                    if self.controller.estop_reason:
                        raise TrackError(f"緊急停止中（{self.controller.estop_reason}），先按「解除緊急停止」")
                    return t.command(_num(body.get("vx", 0.0)), _num(body.get("yaw", 0.0)))
                if action == "drive_stop":
                    t.stop()
                    return {}
                if action == "drive_stop_mission":
                    if getattr(t, "via", None) != "duckd":
                        raise TrackError("這個控制台沒有經 duckd 操控，沒有導航任務可以停")
                    return {"message": t.stop_mission()}
                if action == "drive_torque":
                    on = bool(body.get("on"))
                    if on and self.controller.estop_reason:
                        raise TrackError(f"緊急停止中（{self.controller.estop_reason}），先按「解除緊急停止」")
                    return {"message": t.set_torque(on)}
                t.set_speed(_num(body.get("mps")))
                return {}
        except TrackError as exc:
            raise CommandError(str(exc)) from exc

    def _operate(self, action: str, body: dict) -> dict:
        """「操控」頁經 duckd 的動作：轉到角度、頭頸、表情、鴨子燈。不碰控制台的匯流排，所以不拿 `controller.lock`
        （表情要等 duck-voice 回報，不能卡住搖桿和轉向心跳）。"""
        from .tracks import TrackError  # noqa: PLC0415

        if self.tracks is None:
            raise KeyError(action)
        t = self.tracks
        if getattr(t, "via", None) != "duckd":
            raise CommandError("這個控制台沒有經 duckd 操控（啟動時要加 --tracks-via-duckd）")
        try:
            if action == "drive_turn":
                if self.controller.estop_reason:
                    raise TrackError(f"緊急停止中（{self.controller.estop_reason}），先按「解除緊急停止」")
                return t.turn(_num(body.get("deg")), body.get("turn_id"))
            if action == "look":
                targets = body.get("targets_deg")
                if not isinstance(targets, dict):
                    raise CommandError("缺少 targets_deg")
                return t.look({str(k): _num(v) for k, v in targets.items()})
            if action == "light":  # 緊急停止、調校模式都不擋：燈不在匯流排上，也不參與安全判斷
                return t.light(body.get("on"))
            return t.express(body.get("name"))
        except TrackError as exc:
            raise CommandError(str(exc)) from exc


    def _home(self):
        from .homebase import Homebase  # noqa: PLC0415

        return self.home if self.home is not None else Homebase()

    def homebase(self, body: dict) -> dict:
        """拆腿版「鴨子的家」：唯一會給出地圖內容、會改地圖的端點（之後要加保護就擋這裡）。規則都在 duck_nav（C 線），
        這裡只擋「功能關著」「導航在開車時存檔」，其餘照 duck_nav 回的結果交給頁面。雙足沒有這個動作（404）。"""
        from .homebase import OFF, HomebaseError  # noqa: PLC0415

        if self.profile is None or not self.profile.legless:
            raise KeyError("homebase")
        home = self._home()
        if not home.enabled:
            raise CommandError(OFF)
        op = str(body.get("op") or "")
        if op == "set":
            if self.navgo is not None and self.navgo.running():
                raise CommandError("點地圖出發的任務正在跑，不能改鴨子的家：先停止，或等任務結束")
            t = self.tracks
            block = t.homebase_block() if getattr(t, "via", None) == "duckd" else \
                "這個控制台沒有經 duckd 操控，確認不了導航沒有在開車，先不存"
            if block:
                raise CommandError(block)
        try:
            result = home.call(op, body.get("at"))
        except HomebaseError as exc:
            raise CommandError(str(exc)) from exc
        if op == "set":
            self.controller.log("info", "鴨子的家：已存新的充電座位置（內容不記在紀錄裡）")
        return {"op": op, "fixture": home.fixture, "result": result}

    def navgo_call(self, body: dict) -> dict:
        """拆腿版「點地圖出發」（ADR-0030 §4.3）：座標只經這個端點。op＝check｜start｜stop｜status｜pose｜pose_home｜pose_set。
        規則在 duck_nav.tapgo（C 線）；這裡擋「功能關著」，其餘交給 navgo.NavGo。雙足沒有這個動作（404）。"""
        from .homebase import OFF, HomebaseError  # noqa: PLC0415

        if self.profile is None or not self.profile.legless:
            raise KeyError("navgo")
        g = self.navgo
        if g is None or not g.enabled:
            raise CommandError(OFF)
        op = str(body.get("op") or "")
        try:
            result = g.call(op, body)
        except HomebaseError as exc:
            raise CommandError(str(exc)) from exc
        if op in ("pose_home", "pose_set") and result.get("written"):
            self.controller.log("info", "點地圖出發：記下鴨子現在的位置（內容不記在紀錄裡）")
        return {"op": op, "fixture": self._home().fixture, "result": result}


def _num(value) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise CommandError("參數不是數字")
    return float(value)


def _names(c: Controller, joints) -> list[str]:
    if joints == "all":
        return list(c.joints)
    if not isinstance(joints, list) or not joints or not all(isinstance(n, str) for n in joints):
        raise CommandError("joints 要是關節名稱的清單或 \"all\"")
    return joints


def make_handler(app: ConsoleApp):
    class Handler(BaseHTTPRequestHandler):
        server_version = f"NousDuckConsole/{__version__}"

        def log_message(self, fmt, *args):  # 不記每個請求（每秒好幾次輪詢）
            pass

        def _send(self, status: int, body: bytes, ctype: str, extra: dict | None = None) -> None:
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _json(self, status: int, data: dict) -> None:
            self._send(status, json.dumps(data, ensure_ascii=False).encode(), "application/json; charset=utf-8")

        def _authorized(self) -> bool:
            if app.token is None:  # 沒開 token 檢查
                app.controller.client_seen()
                return True
            token = self.headers.get("X-Duck-Token", "")
            if hmac.compare_digest(token.encode(), app.token.encode()):
                app.controller.client_seen()
                return True
            self._json(HTTPStatus.UNAUTHORIZED, {"ok": False, "error": "token 不對或沒有帶。用部署腳本印出的網址開啟（#t=…）"})
            return False

        def do_GET(self):  # noqa: N802
            path = self.path.split("?", 1)[0]
            if path in ("/", "/index.html"):
                if app.redirect_port and not _loopback(self.client_address[0]):
                    host = self.headers.get("Host", "duck-pi4.local").strip()
                    host = host[1:].split("]", 1)[0] if host.startswith("[") else host.rsplit(":", 1)[0] if host.count(":") == 1 else host
                    if ":" in host:
                        host = f"[{host}]"
                    self._send(HTTPStatus.FOUND, "舵機控制台已整合進鴨子設定頁\n".encode(), "text/plain; charset=utf-8",
                               {"Location": f"http://{host}:{app.redirect_port}/#sec-console"})
                    return
                if "gzip" in self.headers.get("Accept-Encoding", ""):
                    self._send(HTTPStatus.OK, app.html_gz, "text/html; charset=utf-8", {"Content-Encoding": "gzip"})
                else:
                    self._send(HTTPStatus.OK, app.html, "text/html; charset=utf-8")
            elif path == "/api/state":
                if self._authorized():
                    self._json(HTTPStatus.OK, {"ok": True, **app.state()})
            elif path == "/api/history":
                if self._authorized():
                    self._json(HTTPStatus.OK, {"ok": True, "period_s": 1, "samples": list(app.history)})
            elif path == "/healthz":
                self._send(HTTPStatus.OK, b"ok\n", "text/plain")
            else:
                self._json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "找不到"})

        def do_POST(self):  # noqa: N802
            path = self.path.split("?", 1)[0]
            if not path.startswith("/api/"):
                self._json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "找不到"})
                return
            if not self._authorized():
                return
            length = int(self.headers.get("Content-Length") or 0)
            if length > MAX_BODY:
                self._json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"ok": False, "error": "內容太大"})
                return
            try:
                body = json.loads(self.rfile.read(length) or b"{}")
                if not isinstance(body, dict):
                    raise ValueError
            except ValueError:
                self._json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "body 不是 JSON 物件"})
                return
            action = path[len("/api/") :]
            try:
                result = app.command(action, body)
            except KeyError:
                self._json(HTTPStatus.NOT_FOUND, {"ok": False, "error": f"沒有這個動作：{action}"})
                return
            except CommandError as exc:
                self._json(HTTPStatus.CONFLICT, {"ok": False, "error": str(exc)})
                return
            except Exception as exc:  # noqa: BLE001
                log.exception("指令 %s 失敗", action)
                self._json(HTTPStatus.INTERNAL_SERVER_ERROR, {"ok": False, "error": f"伺服器錯誤：{exc}"})
                return
            log.info("指令 %s 完成", action)
            self._json(HTTPStatus.OK, {"ok": True, **result})

    return Handler


def _loopback(addr: str) -> bool:
    import ipaddress  # noqa: PLC0415

    try:
        ip = ipaddress.ip_address(addr.split("%", 1)[0])
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return ip.is_loopback


def serve(app: ConsoleApp, bind: str, port: int) -> ThreadingHTTPServer:
    httpd = ThreadingHTTPServer((bind, port), make_handler(app))
    httpd.daemon_threads = True
    return httpd


def read_html(path: Path) -> bytes:
    return Path(path).read_bytes()
