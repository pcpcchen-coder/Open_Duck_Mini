"""拆腿版 duckd 常駐持有 BNO055（ADR-0027 §2.1、§2.5，A 線 A2，2026-12-19）。

- **同一時間只有一個程式擁有 BNO055**。拆腿版平常就是 duckd：`--tracks` 時開機就打開，借出舵機匯流排
  （調校模式）時也不放開。控制台不開 I2C，讀值經本機指令 `imu-status` 拿（J2）。
- 讀法照台架工具 `duck_tracks.imu_bno055`（A 線 12-19 實驗腳本的做法）：
  `adafruit_bno055.BNO055_I2C(busio.I2C(board.SCL, board.SDA))`，開完等 0.5 s。
  不設模式（建構子設成 NDOF），只用晶片 z 軸當機身 z 軸（這台車晶片 z ≈ 機身 z，逆時針為正、rad/s）。
- **一條讀取執行緒**：`duck_tracks.heading.BackgroundGyro` 每 0.02 s 呼叫一次 `_read_rate`。
  每次先讀 gyro（三軸一起讀，z 給航向），**每 2 次**順便讀一項別的：一半是重力向量（履帶傾角保護用），
  另一半輪流是畫面用的值（euler、accel、calibration_status、temperature）。照 gyro 約 46 Hz 算，
  重力約 11 Hz、畫面用的每項約 3 Hz（算的，沒在實機量）。
  多讀一項約 1.2 ms（A 線實測一次讀取 1.24 ms），週期 20 ms 裡放得下。
- 比例係數讀 `~/duck/imu_calibration.json`（`duck_tracks.imu_calibration`），只在 `BackgroundGyro.scale` 套一次。
  檔案壞掉：係數用 1.0 開著讀（畫面看得到讀值），但 `track_core` 會因為 `imu_calibration_invalid` 拒絕開車（不猜）。
- **晶片重置後自動重新初始化**（2026-12-24）：接頭瞬斷會讓晶片斷電重置、停在設定模式，I2C 有回應但值全是空的。
  讀取執行緒讀到空值時才看操作模式：連續 `RESET_READS` 次、跨 `RESET_CONFIRM_S` 以上都不是 NDOF 才算重置
  （單次失敗、I2C 沒回應都不算），再重跑一次和開機一樣的初始化。之後連續 `SETTLE_S` 都有效才開始給航向，
  零點偏差由 `track_core` 重估，兩個都好之前履帶一律不能開；停掉的任務**不會**自動續走。
  `REINIT_WINDOW_S` 內前 `REINIT_MAX` 次立刻做；再重置就和上一次隔滿 `REINIT_COOLDOWN_S` 才做，一直重複、不放棄
  （2026-12-28；原本 3 次後停止重試，要重啟 duckd 才恢復，那是我們自訂的限制）。冷卻中沒有航向也沒有傾角，履帶照樣不能開。
- **啟動時打不開也會自動重試**（2026-12-31；原本要重啟 duckd 才會再試，也是我們自訂的限制）：由讀取執行緒重開，
  不占控制迴圈。次數與間隔和上面的重新初始化**共用同一套**（`_attempts`、`_cooldown_until`）：前 `REINIT_MAX` 次隔
  `RESET_CONFIRM_S`，之後隔 `REINIT_COOLDOWN_S`，不放棄。連上之前沒有航向也沒有傾角，履帶照樣不能開；連上之後一樣要連續
  `SETTLE_S` 都有效、零點偏差靜止估好才行。

驗證層級：單元測試＋假的 BNO055（`FakeBno055`，mock）。**這個檔沒有在實機跑過**；實機讀法只有台架工具與
A 線的實驗腳本驗過（陀螺儀 z 軸、單位、正負號）。
"""
from __future__ import annotations

import datetime
import logging
import math
import threading
import time
from typing import Callable

from ._paths import ensure_sibling_packages

ensure_sibling_packages()
from duck_tracks.heading import BackgroundGyro  # noqa: E402
from duck_tracks.imu_calibration import ImuCalibrationStatus, load_imu_calibration  # noqa: E402

log = logging.getLogger("duckd.imu")

#: 畫面用的值輪流讀：每 `EXTRA_EVERY` 次 gyro 讀一項
EXTRA_FIELDS = ("gravity", "euler", "gravity", "acceleration", "gravity", "calibration_status", "gravity", "temperature")
EXTRA_EVERY = 2
#: 傾角（重力向量）超過這麼久沒有新的有效讀值就是「不知道」
TILT_STALE_S = 0.5
#: 重力向量的長度要在這個範圍（m/s²）才算數。晶片重置後會停在設定模式、所有輸出是 0，這裡擋得下來
GRAVITY_RANGE = (8.0, 11.5)
#: imu-status 的讀值超過這麼久沒更新就標成過期
STALE_S = 1.0
#: A 線核對過單位（rad/s）的函式庫版本（和 duck_tracks.imu_bno055 一樣）
CHECKED_VERSION = "5.4.13"


#: 晶片重置的判斷與重新初始化（全部是自訂的初始值，沒有在實機校準）
NDOF_MODE = 0x0C
RESET_READS = 3
RESET_CONFIRM_S = 0.5
SETTLE_S = 5.0
REINIT_MAX = 3
REINIT_WINDOW_S = 600.0
#: `REINIT_WINDOW_S` 內滿 `REINIT_MAX` 次之後，每次重新初始化至少隔這麼久。固定不拉長：重試只占用讀取執行緒約 0.8 s，
#: 那時本來就沒有讀值；拉長只會讓接頭好了之後等更久
REINIT_COOLDOWN_S = 30.0
#: 一直救不回來時，每幾次重新初始化記一次 WARNING（其他記 DEBUG），免得洗版
REINIT_LOG_EVERY = 20


class ImuOpenError(Exception):
    """`code`：給狀態與 log 用的代碼（例外類別，有 errno 就加上），不放例外的原文。"""

    def __init__(self, message: str, code: str = "open_failed"):
        super().__init__(message)
        self.code = code


def error_code(exc: BaseException) -> str:
    if isinstance(exc, ImuOpenError):
        return exc.code
    errno = getattr(exc, "errno", None)
    return type(exc).__name__ + (f":{errno}" if isinstance(errno, int) else "")


def chip_state(dev) -> dict:
    """操作模式、系統狀態、系統錯誤（暫存器 0x3D、0x39、0x3A）。讀不到丟例外（I2C 沒回應）。"""
    return {"mode": int(dev.mode) & 0x0F, "sys_status": int(dev._read_register(0x39)),
            "sys_error": int(dev._read_register(0x3A))}


def reinit_bno055(dev) -> None:
    """重跑函式庫建構子裡的晶片初始化（重置、量程、NDOF），用原本的 I2C，不重開。約 0.8 s，在讀取執行緒裡做。"""
    import adafruit_bno055
    adafruit_bno055.BNO055.__init__(dev)


def open_bno055():
    """打開實機 BNO055，回傳 (dev, close, 說明)。失敗丟 ImuOpenError。"""
    try:
        import adafruit_bno055
        import board
        import busio
    except ImportError as exc:
        raise ImuOpenError(f"沒有 adafruit_bno055／Blinka（{exc}）", "no_library") from exc
    i2c = None

    def close() -> None:
        try:
            i2c.deinit()
        except Exception:  # noqa: BLE001
            pass

    try:
        i2c = busio.I2C(board.SCL, board.SDA)
        dev = adafruit_bno055.BNO055_I2C(i2c)
        time.sleep(0.5)
    except Exception as exc:  # noqa: BLE001
        close()  # 會一直重試：這次開的匯流排要放掉，不能越積越多
        raise ImuOpenError(f"BNO055 打不開：{type(exc).__name__}: {exc}", error_code(exc)) from exc
    version = getattr(adafruit_bno055, "__version__", "?")
    note = f"BNO055（adafruit_bno055 {version}）"
    if version != CHECKED_VERSION:
        note += f"；⚠ 單位 rad/s 只在 {CHECKED_VERSION} 核對過"
    return dev, close, note


def _clean(v, nd: int):
    if v is None:
        return None
    if isinstance(v, (tuple, list)):
        return [None if x is None or not math.isfinite(x) else round(float(x), nd) for x in v]
    return round(float(v), nd) if math.isfinite(v) else None


def tilt_from_gravity(g) -> float | None:
    """機身 z 軸和鉛直線的夾角（度，0～180）。BNO055 的 `gravity` 是融合後的重力，已經扣掉加減速，
    直立時 z 為正（2026-11-28 傾斜測試）。只用 z 分量，所以感測器繞 z 轉了 90° 的裝法不影響。"""
    if g is None or len(g) != 3 or any(x is None or not math.isfinite(x) for x in g):
        return None
    n = math.sqrt(sum(x * x for x in g))
    if not GRAVITY_RANGE[0] <= n <= GRAVITY_RANGE[1]:
        return None
    return math.degrees(math.acos(max(-1.0, min(1.0, g[2] / n))))


class DuckdImu:
    """duckd 的 BNO055：航向來源（`gyro`，給 track_core）＋畫面用的讀值（`status`，給 imu-status）。"""

    def __init__(self, *, opener: Callable = open_bno055, reinit: Callable = reinit_bno055, calibration_path=None,
                 clock: Callable[[], float] = time.monotonic, start_thread: bool = True,
                 today: Callable[[], datetime.date] = datetime.date.today):
        self.clock = clock
        self._today = today
        self.calibration: ImuCalibrationStatus = load_imu_calibration(calibration_path)
        self.error: str | None = None
        self.note = ""
        self._dev = None
        self._close = None
        self._lock = threading.Lock()
        self._n = 0
        self._extra: dict[str, tuple[float, object]] = {}  # 欄位 → (時間, 值)
        self._gyro3: tuple[float, list] | None = None
        self._gyro_valid_t: float | None = None  # 最近一次讀到有效陀螺儀值的時間（空值不算）
        self._tilt: tuple[float, float] | None = None  # (角度, 時間)：最近一筆有效的
        self.extra_errors = 0
        self._opener = opener
        self._reinit = reinit
        self._bad_t0: float | None = None  # 這一串「有回應但不在 NDOF」從什麼時候開始、幾次
        self._bad_n = 0
        self._attempts: list[float] = []  # REINIT_WINDOW_S 內開啟與重新初始化的時間（兩條路共用）
        self._settling = False  # 重新初始化之後，還沒連續有效滿 SETTLE_S
        self._settle_t0: float | None = None
        self._settle_skips = 0  # 等穩定時故意不給航向的筆數（不算讀取錯誤）
        self._retry_at: float | None = None  # 冷卻到什麼時候；None＝沒有在冷卻
        self._down = False  # 重置過、還沒恢復（連續有效滿 SETTLE_S 才算恢復）
        self._resets_day: tuple[datetime.date, int] | None = None  # (日期, 那天重置幾次)
        # count＝重新初始化幾次；resets＝重置幾次（從重置到恢復算一次）。都從 duckd 啟動算起
        self.reinit = {"count": 0, "failed": 0, "last_t": None, "last_state": None, "resets": 0}
        self.opens = {"attempts": 0, "failed": 0, "last_error": None}  # 開啟（含啟動那一次）
        self._closed = False
        # 打不開也要有來源：之後連上了，履帶才拿得到航向。連上之前 `read` 一律是 None
        self.gyro = BackgroundGyro(self._read_rate, scale=self.calibration.scale, clock=clock,
                                   name="陀螺儀 z 軸積分（duckd 背景讀取，BNO055 還沒連上）")
        if self._try_open():
            self._settling = False  # 啟動就開好：照舊不用等，也不占重試次數
            self._attempts.clear()
        log.warning("IMU：%s", self.calibration.describe())
        if start_thread:
            self.gyro.start()

    def _cooldown_until(self, now: float) -> float | None:
        """開啟與重新初始化共用的節流：`REINIT_WINDOW_S` 內滿 `REINIT_MAX` 次就要和上一次隔滿 `REINIT_COOLDOWN_S`。
        回傳冷卻到什麼時候；None＝現在就可以做。"""
        self._attempts = [t for t in self._attempts if now - t < REINIT_WINDOW_S]
        if len(self._attempts) >= REINIT_MAX and now - self._attempts[-1] < REINIT_COOLDOWN_S:
            return self._attempts[-1] + REINIT_COOLDOWN_S
        return None

    def _try_open(self) -> bool:
        """開 BNO055：啟動時一次，失敗後由讀取執行緒照節流再試。回傳這次有沒有開成功。"""
        now = self.clock()
        if self._retry_at is not None and now < self._retry_at:
            return False
        self._attempts.append(now)
        with self._lock:
            self.opens["attempts"] += 1
            n = self.opens["attempts"]
        try:
            dev, close, note = self._opener()
        except Exception as exc:  # noqa: BLE001 開啟的錯誤種類很多，一律記代碼、之後再試
            code, now = error_code(exc), self.clock()
            with self._lock:
                self.opens["failed"] += 1
                self.opens["last_error"] = code
            self.error = f"BNO055 打不開（{code}）"
            self._retry_at = self._cooldown_until(now) or now + RESET_CONFIRM_S
            log.log(logging.WARNING if n <= REINIT_MAX or n % REINIT_LOG_EVERY == 0 else logging.DEBUG,
                    "IMU：打不開（%s），第 %d 次，%.1f s 後再試；連上之前履帶不能開", code, n, self._retry_at - now)
            return False
        self._close = close
        if self._closed:  # 開到一半 duckd 要停了
            close()
            return False
        self.note, self.error, self._retry_at = note, None, None
        self.gyro.name = f"陀螺儀 z 軸積分（duckd 背景讀取，{note}）"
        self._settling, self._settle_t0 = True, None
        self._dev = dev
        log.warning("IMU：%s 連上了（第 %d 次）", note, n)
        return True

    @property
    def scale_source(self) -> str:
        if self.calibration.error:
            return "invalid"
        return "file" if self.calibration.calibration else "default"

    def _read_rate(self) -> float | None:
        """讀取執行緒每個週期呼叫：讀 gyro（z 給航向），再輪流讀一項畫面用的值。丟例外＝這一筆讀不到。"""
        if self._dev is None:  # 還沒連上：不算讀取錯誤，狀態看 `open`
            self._settle_skips += 1
            self._try_open()
            return None
        try:
            g = self._dev.gyro
            valid = g is not None and all(x is not None and math.isfinite(x) for x in g)
            if not valid and self._check_reset():
                return None
        except Exception:  # I2C 沒回應：只算斷線，不算重置；等穩定的時間重算
            self._bad_t0, self._bad_n, self._settle_t0 = None, 0, None
            raise
        now = self.clock()
        with self._lock:
            self._gyro3 = (now, list(g) if g is not None else None)
            if valid:
                self._gyro_valid_t = now
            self._n += 1
            k = self._n
        if k % EXTRA_EVERY == 0:
            name = EXTRA_FIELDS[(k // EXTRA_EVERY) % len(EXTRA_FIELDS)]
            try:
                val = getattr(self._dev, name)
            except Exception as exc:  # noqa: BLE001 畫面用的值讀不到不影響航向
                self.extra_errors += 1
                log.debug("IMU %s 讀不到：%s", name, exc)
            else:
                with self._lock:
                    self._extra[name] = (self.clock(), val)
                    if name == "gravity" and (deg := tilt_from_gravity(val)) is not None:
                        self._tilt = (deg, self.clock())
        if not valid:
            self._settle_t0 = None
            return None
        self._bad_t0, self._bad_n = None, 0
        if self._settling:
            if self._settle_t0 is None:
                self._settle_t0 = now
            if now - self._settle_t0 < SETTLE_S:
                self._settle_skips += 1
                return None
            self._settling = self._down = False
            self._retry_at = None
            log.warning("IMU：連上或重新初始化後連續 %g s 有效，恢復給航向（零點偏差要靜止重估才能開車）", SETTLE_S)
        return float(g[2])

    def _check_reset(self) -> bool:
        """讀到空值時呼叫（讀取執行緒）：是不是晶片重置了；是就重新初始化。回傳這一筆是不是拿去做初始化了。"""
        if self._retry_at is not None and self.clock() < self._retry_at:
            return False
        state = chip_state(self._dev)
        now = self.clock()
        if state["mode"] == NDOF_MODE:
            self._bad_t0, self._bad_n = None, 0
            return False
        if self._bad_t0 is None:
            self._bad_t0 = now
        self._bad_n += 1
        if self._bad_n < RESET_READS or now - self._bad_t0 < RESET_CONFIRM_S:
            return False
        self._bad_t0, self._bad_n = None, 0
        regs = "操作模式 0x{mode:02X}、系統狀態 0x{sys_status:02X}、系統錯誤 0x{sys_error:02X}".format(**state)
        cooldown = self._cooldown_until(now)
        fresh = not self._down  # 這是新的一次重置，不是上一次還沒救回來
        with self._lock:
            self.reinit["last_state"] = state
            if fresh:
                self._down = True
                self.reinit["resets"] += 1
                day = self._today()
                self._resets_day = (day, 1 + (self._resets_day[1] if self._resets_day and self._resets_day[0] == day else 0))
        if cooldown is not None:
            # 冷卻中也算「還沒恢復」：萬一晶片自己回來，照樣要連續有效滿 SETTLE_S、零點偏差重估
            self._settling, self._settle_t0 = True, None
            self._retry_at = cooldown
            self.gyro.new_epoch()
            log.log(logging.WARNING if fresh or len(self._attempts) == REINIT_MAX else logging.DEBUG,
                    "IMU：晶片又重置（%s），%g 分鐘內已經開啟或重新初始化 %d 次，冷卻 %.0f s 後再試；這段時間履帶不能開",
                    regs, REINIT_WINDOW_S / 60, len(self._attempts), self._retry_at - now)
            return False
        self._retry_at = None
        self._attempts.append(now)
        with self._lock:
            self.reinit["count"] += 1
            self.reinit["last_t"] = now
        loud = fresh or len(self._attempts) <= REINIT_MAX or self.reinit["count"] % REINIT_LOG_EVERY == 0
        level = logging.WARNING if loud else logging.DEBUG
        log.log(level, "IMU：晶片重置過（%s），重新初始化第 %d 次；接頭或供電可能不穩", regs, self.reinit["count"])
        self._settling, self._settle_t0 = True, None
        self.gyro.new_epoch()
        try:
            self._reinit(self._dev)
        except Exception as exc:  # noqa: BLE001 失敗就等下一輪判斷，次數照算
            with self._lock:
                self.reinit["failed"] += 1
            log.log(level, "IMU：重新初始化失敗：%s: %s", type(exc).__name__, exc)
        return True

    def tilt(self) -> tuple[float, float] | None:
        """(傾角度數, 讀到的時間)；沒有新的有效讀值回 None（不知道）。只看快取，不碰 I2C。"""
        with self._lock:
            got = self._tilt
        return None if got is None or self.clock() - got[1] > TILT_STALE_S else got

    def reinit_view(self, now: float | None = None) -> dict:
        """重置與重新初始化的現況（`imu-status` 的 `reinit`、`status` 的 `imu`）。

        `state`：`normal`＝沒有在處理重置（不代表有讀值，讀值看 `ok`）；`settling`＝剛重新初始化，等連續有效；
        `not_open`＝啟動後還沒連上（看 `open_view`）；`cooldown`＝等 `retry_in_s` 秒後再試。
        `resets_today` 是今天、而且這次 duckd 啟動以來的次數。"""
        now = self.clock() if now is None else now
        with self._lock:
            out = dict(self.reinit)
            day = self._resets_day
        last_t, retry_at, settling = out.pop("last_t"), self._retry_at, self._settling
        # 冷卻時間到了、還在確認是不是重置（約 0.5 s）：照樣是 cooldown、0 秒
        out.update(state="not_open" if self._dev is None else "cooldown" if retry_at is not None
                   else "settling" if settling else "normal",
                   retry_in_s=None if retry_at is None else round(max(0.0, retry_at - now), 1),
                   resets_today=day[1] if day is not None and day[0] == self._today() else 0,
                   settling=settling and retry_at is None,
                   last_age_s=None if last_t is None else round(now - last_t, 1))
        return out

    def open_view(self, now: float | None = None) -> dict:
        """啟動時開 BNO055 的現況（`imu-status` 的 `open`、`status` 的 `imu.open`）。`opened` 只表示開成功過，
        現在有沒有讀值看 `ok`；`retries` 不含啟動那一次；`last_error` 是上次失敗的代碼，連上後留著。"""
        now = self.clock() if now is None else now
        with self._lock:
            o = dict(self.opens)
        opened, retry_at = self._dev is not None, self._retry_at
        return {"opened": opened, "retries": max(0, o["attempts"] - 1), "failed": o["failed"], "last_error": o["last_error"],
                "retry_in_s": None if opened or retry_at is None else round(max(0.0, retry_at - now), 1)}

    def summary(self, now: float | None = None) -> dict:
        """給 `duckd-ctl status` 的簡短版：有沒有讀值、重置處理到哪裡。"""
        now = self.clock() if now is None else now
        with self._lock:
            valid_t = self._gyro_valid_t
        return {"ok": valid_t is not None and now - valid_t <= STALE_S and not self._settling,
                "error": self.error, "open": self.open_view(now), "reinit": self.reinit_view(now)}

    def status(self, now: float | None = None, heading: dict | None = None) -> dict:
        """imu-status：J 線計畫 §3 的欄位。`heading` 是 track_core 的 heading_snapshot（有的話補 bias_ready）。"""
        now = self.clock() if now is None else now
        base = {"scale": self.calibration.scale, "scale_source": self.scale_source,
                "calibration_file": self.calibration.describe(), "owner": "duckd",
                "bias_ready": None if heading is None else heading.get("bias_ready"),
                "verification": "unit tests + fake BNO055 only (duckd); gyro z read method verified on hardware "
                                "by the bench tools / A-line experiments"}
        with self._lock:
            g3 = self._gyro3
            valid_t = self._gyro_valid_t
            extra = dict(self._extra)
        reinit, opens = self.reinit_view(now), self.open_view(now)

        def field(name, nd):
            got = extra.get(name)
            if got is None:
                return None, None
            return _clean(got[1], nd), now - got[0]

        euler, a_e = field("euler", 1)
        accel, a_a = field("acceleration", 2)
        cal, a_c = field("calibration_status", 0)
        temp, a_t = field("temperature", 0)
        ages = [a for a in (a_e, a_a, a_c, a_t) if a is not None]
        # 用「最近一次有效值」算：晶片斷電重置後停在設定模式時 I2C 讀得到、值全是 None，不能算正常（2026-12-24 實機）
        age_g = None if valid_t is None else now - valid_t
        fresh = age_g is not None and age_g <= STALE_S and not self._settling
        out = {
            "ok": fresh,
            "age_s": None if age_g is None else round(age_g, 3),
            "extra_age_s": round(max(ages), 3) if ages else None,
            "euler_deg": euler,
            "accel": accel,
            "tilt_deg": None if (tilt := self.tilt()) is None else round(tilt[0], 1),
            "gyro": None if g3 is None else _clean(g3[1], 3),
            "calibration": None if cal is None else [int(x) for x in cal if x is not None],
            "temperature_c": None if temp is None else int(temp),
            "samples": self.gyro.samples,
            "read_errors": self.gyro.errors - self._settle_skips,
            "open": opens,
            "reinit": reinit,
            "last_error": self.gyro.last_error or None,
            "extra_errors": self.extra_errors,
            "source": self.gyro.describe(),
            **base,
        }
        if not fresh:
            if not opens["opened"]:
                out["error"] = f"{self.error or 'BNO055 還沒連上'}，已重試 {opens['retries']} 次，{opens['retry_in_s'] or 0:.0f} 秒後再試"
            elif reinit["state"] == "cooldown":
                out["error"] = f"IMU 一直重置（累計 {reinit['resets']} 次），冷卻中，{reinit['retry_in_s']:.0f} 秒後再試"
            elif reinit["settling"] and not reinit["resets"]:
                out["error"] = f"BNO055 剛連上，等連續 {SETTLE_S:g} s 有效"
            elif reinit["settling"]:
                out["error"] = f"IMU 重置過（累計 {reinit['resets']} 次），重新初始化後等連續 {SETTLE_S:g} s 有效"
            elif g3 is not None and now - g3[0] <= STALE_S:
                out["error"] = "IMU 有回應但沒有有效的值（可能斷電重置過）"
            else:
                out["error"] = "IMU 讀值過期（讀取執行緒卡住或 I2C 一直失敗）" if g3 else "IMU 還沒有讀到值"
        return out

    def close(self) -> None:
        self._closed = True
        self.gyro.close()
        if self._close is not None:
            self._close()
