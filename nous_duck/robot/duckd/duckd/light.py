"""鴨子燈：一支 GPIO 控制一片白光 LED 模組，只有開和關。

- 模組的 S 接 GPIO（預設 16，實體腳 36；`--light-pin` 可改），V 接 5 V 降壓板，GND 共地。燈的電流不經過 GPIO。
- duckd 啟動與結束時一律是關。被強制砍掉時由 systemd 的 `ExecStopPost`（`python -m duckd.light off …`）關：
  核心在程式結束後可能留著腳位最後的輸出，不能靠它自己回到低電位。
- **回讀的是 GPIO 腳位的電位，不是燈光**：鴨子沒有感測器知道燈真的亮了。線鬆了、模組壞了、5 V 沒來，回讀一樣是「開」。
- 沒有時段或時間限制。**這片小板沒有散熱片，還沒量過溫度**：量過之前不要在實機上長時間點亮。過熱優先用硬體解決
  （散熱片、降功率），解決不了才加限時（整合線 2026-12-27）。
- 停止、緊急停止、低電壓都不動燈；燈打不開也不影響其他功能，安全判斷不讀這裡的任何值。

驗證層級：單元測試（假的 GPIO）。零件還沒到，沒有上 Pi、沒有實機。
"""
from __future__ import annotations

import argparse
import logging
import sys
import threading

log = logging.getLogger("duckd.light")

DEFAULT_PIN = 16
#: 已經接了別的東西的腳，選到就不開：BNO055（2、3），眼睛螢幕（5、6、26 與 SPI0 的 7～11），HAT EEPROM（0、1）
PINS_IN_USE = {0: "HAT EEPROM", 1: "HAT EEPROM", 2: "BNO055", 3: "BNO055", 5: "眼睛螢幕", 6: "眼睛螢幕", 7: "眼睛螢幕",
               8: "眼睛螢幕", 9: "眼睛螢幕的 SPI0", 10: "眼睛螢幕", 11: "眼睛螢幕", 26: "眼睛螢幕"}
#: duck-link 的 reason 最多 120 字元
UNVERIFIED = "GPIO output only, no light sensor; temperature not measured, do not leave on for long; not verified on hardware"


def pin_problem(pin: int) -> str | None:
    if not 0 <= pin <= 27:
        return f"GPIO {pin} 不在 40 pin 排針上（0～27）"
    if pin in PINS_IN_USE:
        return f"GPIO {pin} 已經給{PINS_IN_USE[pin]}用"
    return None


class GpiodPin:
    """用 libgpiod 2.x 要求一支腳當輸出，一開始是低電位。"""

    mock = False

    def __init__(self, pin: int) -> None:
        import gpiod  # noqa: PLC0415
        from gpiod.line import Direction, Value  # noqa: PLC0415

        self._pin, self._Value = pin, Value
        cfg = {pin: gpiod.LineSettings(direction=Direction.OUTPUT, output_value=Value.INACTIVE)}
        self._req = gpiod.request_lines(self._chip(gpiod, pin), consumer="duck-light", config=cfg)

    @staticmethod
    def _chip(gpiod, pin: int) -> str:
        """40 pin 排針那顆 gpiochip：用線名認，不寫死編號（同 duck_eyes.gc9a01）。"""
        for i in range(16):
            path = f"/dev/gpiochip{i}"
            try:
                with gpiod.Chip(path) as c:
                    if c.line_offset_from_id(f"GPIO{pin}") == pin:
                        return path
            except (OSError, ValueError):
                continue
        raise RuntimeError("找不到 40 pin 排針的 gpiochip")

    def write(self, on: bool) -> None:
        self._req.set_value(self._pin, self._Value.ACTIVE if on else self._Value.INACTIVE)

    def read(self) -> bool:
        return self._req.get_value(self._pin) == self._Value.ACTIVE

    def close(self) -> None:
        self._req.release()


class MockPin:
    """假的輸出（mock）：沒有接任何東西。"""

    mock = True

    def __init__(self, pin: int) -> None:
        self.on = False

    def write(self, on: bool) -> None:
        self.on = on

    def read(self) -> bool:
        return self.on

    def close(self) -> None:
        pass


class LightError(Exception):
    def __init__(self, cause: str, detail: str):
        super().__init__(detail)
        self.cause, self.detail = cause, detail


class Light:
    """自己有鎖：本機指令不用等 core.lock。讀寫腳位只是一次 ioctl，送狀態給 Nous 時會在 core.lock 裡讀一次。"""

    def __init__(self, pin: int = DEFAULT_PIN, backend=GpiodPin) -> None:
        self.pin, self.backend = pin, backend
        self.mock = bool(getattr(backend, "mock", False))
        self.problem: str | None = None
        self._io = None
        self._closed = False
        self._lock = threading.Lock()

    def open(self) -> bool:
        """要到腳位（輸出低電位）。失敗只記下原因，不丟例外；之後每次開關會再試一次。"""
        with self._lock:
            try:
                self._open()
            except LightError as exc:
                log.warning("鴨子燈不能用（其他功能照常）：%s", exc.detail)
                return False
            log.warning("鴨子燈：GPIO %d%s，現在是關（實機還沒驗證）", self.pin, "（模擬）" if self.mock else "")
            return True

    def _open(self) -> None:
        if self._closed:
            raise LightError("light_closed", "duckd 正在結束")
        if self._io is not None:
            return
        problem = pin_problem(self.pin)
        if problem is None:
            try:
                self._io = self.backend(self.pin)
            except Exception as exc:  # noqa: BLE001 沒裝 gpiod、權限、腳位被占用都一樣：燈不能用
                problem = f"GPIO {self.pin} 打不開：{exc!r}"[:200]
        self.problem = problem
        if problem is not None:
            raise LightError("light_open_failed", problem)

    def set(self, on: bool) -> bool:
        """開或關，回傳寫完之後回讀到的狀態。寫不進去或回讀不同就丟 LightError。"""
        with self._lock:
            self._open()
            try:
                self._io.write(on)
                actual = self._io.read()
            except Exception as exc:  # noqa: BLE001
                self.problem = f"GPIO {self.pin} 讀寫失敗：{exc!r}"[:200]
                self._drop()  # 下次重新要一次腳位
                raise LightError("light_write_failed", self.problem) from exc
            if actual != on:
                self.problem = f"GPIO {self.pin} 要{'開' if on else '關'}，回讀是{'開' if actual else '關'}"
                raise LightError("light_readback_mismatch", self.problem)
            self.problem = None
            log.info("鴨子燈：%s", "開" if on else "關")
            return actual

    def view(self) -> dict:
        """現在的狀態。`on` 是當場讀的腳位電位，讀不到是 None。"""
        with self._lock:
            on = None
            if self._io is not None:
                try:
                    on = self._io.read()
                except Exception as exc:  # noqa: BLE001
                    self.problem = f"GPIO {self.pin} 讀取失敗：{exc!r}"[:200]
            status = "unsupported" if on is None else "mock" if self.mock else "degraded"
            reason = (self.problem or "GPIO not open") if on is None else "simulated output" if self.mock else UNVERIFIED
            return {"pin": self.pin, "on": on, "mock": self.mock, "status": status, "reason": reason, "problem": self.problem}

    def _drop(self) -> None:
        io, self._io = self._io, None
        if io is None:
            return
        try:
            io.write(False)
        except Exception as exc:  # noqa: BLE001
            log.error("鴨子燈關不掉：%r", exc)
        try:
            io.close()
        except Exception as exc:  # noqa: BLE001
            log.warning("鴨子燈的 GPIO 放不開：%r", exc)

    def close(self) -> None:
        """duckd 結束：關燈、放開腳位，之後不再接受開關。"""
        with self._lock:
            self._closed = True
            self._drop()


def add_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--light", choices=["off", "gpio", "mock"], default="off",
                   help="鴨子燈：gpio＝實體 GPIO、mock＝模擬輸出；預設 off（沒有這個功能）。實機還沒驗證")
    p.add_argument("--light-pin", type=int, default=DEFAULT_PIN,
                   help=f"鴨子燈的 GPIO 編號（BCM，不是實體腳位；預設 {DEFAULT_PIN}＝實體腳 36）")


def from_args(args) -> Light | None:
    kind = getattr(args, "light", "off")
    if kind == "off":
        return None
    return Light(getattr(args, "light_pin", DEFAULT_PIN), MockPin if kind == "mock" else GpiodPin)


def main(argv: list[str] | None = None, backend=GpiodPin) -> int:
    """`python -m duckd.light off --light gpio --light-pin 16`：把腳位拉低。duckd 的服務結束後由 systemd 跑。

    後面直接接 duckd 的全部參數，不認得的忽略；沒有 `--light gpio` 就什麼都不碰。"""
    p = argparse.ArgumentParser(description="關掉鴨子燈（duckd 結束後用）", allow_abbrev=False)
    p.add_argument("action", choices=["off"])
    add_args(p)
    args, _ = p.parse_known_args(argv)
    if args.light != "gpio":
        return 0
    light = Light(args.light_pin, backend)
    try:
        light.set(False)
    except LightError as exc:
        print(f"鴨子燈關不掉：{exc.detail}", file=sys.stderr)
        return 1
    finally:
        light.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
