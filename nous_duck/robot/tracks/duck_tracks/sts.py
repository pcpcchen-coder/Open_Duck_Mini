"""最小的 Feetech STS 協定：封包、校驗碼、PING／READ／WRITE／SYNC_WRITE。

出處：封包格式、`checksum`、`build_packet`、`parse_status`、`Bus` 的送收與重試、序列埠挑選，
複製自 `nous_duck/tools/servo_bench.py`（2026-12-07 的版本）。repo 慣例是各模組各自獨立，
所以這裡複製而不 import `tools/`。新增的只有 `sync_write`（指令 0x83）與 `open_serial`。

link 介面同 servo_bench：`write`、`read`、`in_waiting`、`reset_input_buffer`（可選 `flush`）。
真的硬體用 pyserial 的 `serial.Serial`；測試與 `--sim` 用 `duck_tracks.sim.SimLink`。

驗證層級：單元測試＋模擬匯流排。servo_bench 的 PING／READ／WRITE 在實機 STS3215 上用過；
SYNC_WRITE 這段**沒有在實機上跑過**。
"""
from __future__ import annotations

import sys
import time

INST_PING = 0x01
INST_READ = 0x02
INST_WRITE = 0x03
INST_SYNC_WRITE = 0x83
BROADCAST = 0xFE

DEFAULT_BAUD = 1_000_000


class BusError(Exception):
    pass


class NoReply(BusError):
    pass


class BadReply(BusError):
    pass


class PortGone(BusError):
    """序列埠本身不見了（USB 被拔掉、轉接板斷電）：之後任何讀寫都到不了舵機。

    pyserial 這時丟的是 `SerialException`（`OSError` 的子類別），例如
    「write failed: [Errno 19] No such device」（2026-12-19 實機 T4b）。
    **程式已經沒辦法讓舵機停下**：輪模式的舵機會照最後收到的速度繼續轉，只能切舵機電源。
    """


#: 序列埠不見時給人看的話（CLI、測試共用）
PORT_GONE_ADVICE = ("匯流排已斷，程式無法讓舵機停下：舵機會照最後收到的速度繼續轉。"
                    "請立刻切斷舵機電源。插回 USB 也不會讓它停，要重新執行指令才能再控制。")


def checksum(body: bytes) -> int:
    return (~sum(body)) & 0xFF


def build_packet(sid: int, instr: int, params: bytes = b"") -> bytes:
    body = bytes([sid, len(params) + 2, instr]) + bytes(params)
    return b"\xff\xff" + body + bytes([checksum(body)])


def build_sync_write(addr: int, data: dict[int, bytes]) -> bytes:
    """SYNC_WRITE（0x83）：一個封包同時寫多顆的同一段位址，廣播 ID、不回應。

    參數：起始位址、每顆的資料長度，然後每顆依序放「ID＋資料」。
    """
    if not data:
        raise ValueError("SYNC_WRITE 至少要一顆")
    lengths = {len(d) for d in data.values()}
    if len(lengths) != 1:
        raise ValueError("SYNC_WRITE 每顆的資料長度要一樣")
    n = lengths.pop()
    params = bytearray([addr, n])
    for sid, d in data.items():
        params.append(sid)
        params += bytes(d)
    return build_packet(BROADCAST, INST_SYNC_WRITE, bytes(params))


def parse_status(buf: bytearray, want_id: int):
    """從 buf 找出 want_id 的狀態封包。回傳 (error, params, 消耗位元組數) 或 None（還不完整）。

    校驗碼錯誤或 ID 不符時丟 BadReply（常見原因：兩顆同 ID 同時回應、線路干擾）。
    """
    i = 0
    while True:
        i = buf.find(b"\xff\xff", i)
        if i < 0:
            return None
        j = i + 2
        while j < len(buf) and buf[j] == 0xFF:  # 跳過多出來的前導 0xFF
            j += 1
        if len(buf) < j + 2:
            return None
        sid, length = buf[j], buf[j + 1]
        end = j + 2 + length  # 最後一個位元組是校驗碼
        if length < 2:
            raise BadReply(f"長度欄位異常（{length}）")
        if len(buf) < end:
            return None
        body = bytes(buf[j:end - 1])
        if checksum(body) != buf[end - 1]:
            raise BadReply("校驗碼錯誤（可能有兩顆同 ID 同時回應，或線路干擾）")
        if sid != want_id:
            raise BadReply(f"回應的 ID 是 {sid}，不是 {want_id}（可能接了不只一顆）")
        error = buf[j + 2]
        params = bytes(buf[j + 3:end - 1])
        return error, params, end


class Bus:
    """Feetech STS 匯流排。link 需要 write / read / in_waiting / reset_input_buffer。

    `last_error[sid]` 存最近一次狀態封包的錯誤位元組（Feetech 放的是和位址 65 相同的狀態位元；
    只當參考，安全判斷讀位址 65）。
    """

    def __init__(self, link, timeout: float = 0.03):
        self.link = link
        self.timeout = timeout
        self.last_error: dict[int, int] = {}
        self.gone: str | None = None  # 序列埠不見時的原因；之後每次讀寫都直接丟 PortGone

    def _io(self, what: str, fn, *args):
        """呼叫 link 的讀寫；序列埠消失（OSError，含 pyserial 的 SerialException）一律變成 PortGone。"""
        if self.gone is not None:
            raise PortGone(self.gone)
        try:
            return fn(*args)
        except OSError as e:
            self.gone = f"序列埠不見了（{what}：{e}）"
            raise PortGone(self.gone) from e

    def _send(self, sid: int, instr: int, params: bytes = b"", reply: bool = True, retries: int = 2):
        """送出並等回應；沒回應或封包壞掉時重送（讀取和同值寫入重送無副作用）。

        servo_bench 的實機紀錄（Mac＋CH343）偶爾會掉一個回應包，所以讀寫預設重試 2 次；ping 不重試。
        """
        for attempt in range(retries + 1):
            try:
                return self._send_once(sid, instr, params, reply)
            except PortGone:
                raise  # 重送沒有用
            except BusError:
                if attempt == retries:
                    raise
                time.sleep(0.002)

    def _send_raw(self, pkt: bytes) -> None:
        if self.gone is not None:
            raise PortGone(self.gone)
        try:
            self.link.reset_input_buffer()
        except Exception:  # noqa: BLE001 有些 link 沒有這個功能（序列埠真的不見了，下面的 write 會發現）
            pass
        self._io("寫入", self.link.write, pkt)
        if hasattr(self.link, "flush"):
            self._io("寫入", self.link.flush)

    def _send_once(self, sid: int, instr: int, params: bytes, reply: bool):
        pkt = build_packet(sid, instr, params)
        self._send_raw(pkt)
        if not reply or sid == BROADCAST:
            return None
        buf = bytearray()
        echo_checked = False
        deadline = time.monotonic() + self.timeout
        while True:
            n = self._io("讀取", lambda: getattr(self.link, "in_waiting", 0)) or 1
            chunk = self._io("讀取", self.link.read, n)
            if chunk:
                buf += chunk
            # 半雙工板子若會回送自己發出的封包，先丟掉（回送與回應可能同時到）
            if not echo_checked:
                if len(buf) >= len(pkt):
                    if bytes(buf[:len(pkt)]) == pkt:
                        del buf[:len(pkt)]
                    echo_checked = True
                elif pkt.startswith(bytes(buf)) and time.monotonic() < deadline:
                    continue
                else:
                    echo_checked = True
            res = parse_status(buf, sid)
            if res is not None:
                err, params_out, _ = res
                self.last_error[sid] = err
                return err, params_out
            if time.monotonic() >= deadline:
                if buf:
                    raise BadReply(f"回應不完整：{bytes(buf).hex(' ')}")
                raise NoReply(f"ID {sid} 沒有回應")

    def ping(self, sid: int, retries: int = 0) -> bool:
        try:
            self._send(sid, INST_PING, retries=retries)
            return True
        except NoReply:
            return False

    def read(self, sid: int, addr: int, n: int) -> bytes:
        _, data = self._send(sid, INST_READ, bytes([addr, n]))
        if len(data) != n:
            raise BadReply(f"ID {sid} 讀 {addr} 期望 {n} 位元組，收到 {len(data)}")
        return data

    def read_u8(self, sid: int, addr: int) -> int:
        return self.read(sid, addr, 1)[0]

    def read_u16(self, sid: int, addr: int) -> int:
        d = self.read(sid, addr, 2)
        return d[0] | (d[1] << 8)  # STS 為小端序

    def write(self, sid: int, addr: int, data: bytes, reply: bool = True):
        self._send(sid, INST_WRITE, bytes([addr]) + bytes(data), reply=reply)

    def write_u8(self, sid: int, addr: int, value: int, reply: bool = True):
        self.write(sid, addr, bytes([value & 0xFF]), reply=reply)

    def write_u16(self, sid: int, addr: int, value: int, reply: bool = True):
        self.write(sid, addr, bytes([value & 0xFF, (value >> 8) & 0xFF]), reply=reply)

    def sync_write(self, addr: int, data: dict[int, bytes]) -> None:
        """同時寫多顆（廣播、沒有回應，所以**沒有確認**；要確認就回讀）。"""
        self._send_raw(build_sync_write(addr, data))

    def scan(self, ids=range(0, 254), progress=None) -> list[int]:
        found = []
        for sid in ids:
            if progress:
                progress(sid)
            try:
                if self.ping(sid):
                    found.append(sid)
            except BadReply:
                found.append(sid)  # 有東西在回應，只是封包壞了
        return found


# ---------------------------------------------------------------------------
# 序列埠（複製自 servo_bench.py；只認 USB 轉序列晶片的 VID:PID）
# ---------------------------------------------------------------------------

KNOWN_CHIPS = {
    (0x1A86, 0x55D3): "WCH CH343",
    (0x1A86, 0x7523): "WCH CH340",
    (0x1A86, 0x55D4): "WCH CH9102",
    (0x10C4, 0xEA60): "Silicon Labs CP210x",
    (0x0403, 0x6001): "FTDI FT232R",
    (0x0403, 0x6014): "FTDI FT232H",
    (0x0403, 0x6015): "FTDI FT231X",
}
SKIP_WORDS = ("bluetooth", "debug-console", "wlan")


class PortError(Exception):
    pass


def chip_of(p) -> str | None:
    return KNOWN_CHIPS.get((p.vid, p.pid))


def list_ports() -> list:
    try:
        from serial.tools import list_ports as lp
    except ImportError as e:
        raise PortError("需要 pyserial：pip install -r requirements.txt") from e
    ports = []
    for p in lp.comports():
        dev = p.device
        if sys.platform == "darwin" and dev.startswith("/dev/tty."):
            continue  # Mac 用 /dev/cu.*
        if any(w in dev.lower() for w in SKIP_WORDS):
            continue
        ports.append(p)
    return ports


def pick_port(explicit: str | None) -> str:
    if explicit:
        return explicit
    ports = list_ports()
    known = [p for p in ports if chip_of(p)]
    if len(known) == 1:
        return known[0].device
    cands = known or ports
    if not cands:
        raise PortError("找不到序列埠。確認舵機板的 USB 線已接上電腦（要用能傳資料的線）。")
    lines = ["有多個序列埠，請用 --port 指定舵機板："]
    for p in cands:
        vid = f"{p.vid:04x}:{p.pid:04x}" if p.vid is not None else "—"
        lines.append(f"  {p.device}    {vid}    {p.description}")
    lines.append("（拔掉舵機板 USB 再執行一次 `ports`，消失的那個就是它。）")
    raise PortError("\n".join(lines))


def open_serial(port: str | None, baud: int = DEFAULT_BAUD):
    """打開真的序列埠，回傳 pyserial 物件（當 link 用）。"""
    try:
        import serial
    except ImportError as e:
        raise PortError("需要 pyserial：pip install -r requirements.txt") from e
    dev = pick_port(port)
    try:
        return serial.Serial(dev, baud, timeout=0.002, write_timeout=0.5)
    except (serial.SerialException, OSError) as e:
        raise PortError(
            f"打不開 {dev}：{e}\n可能被其他程式占用（例如另一個終端機、servo_bench），"
            "或權限不足（Linux 需在 dialout 群組）。"
        ) from e
