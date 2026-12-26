"""和 duckd 交接舵機匯流排（調校模式，ADR-0019 補充 2026-12-03）。

平常 duckd 持有匯流排。控制台按「連線」時：

1. 經 duckd 的本機控制介面（UNIX socket）送 `lend_bus`：duckd 把頭照 ADR-0014 §G 放到休息姿勢、關扭力、
   放開匯流排，並記下「借給控制台（這個行程的 pid）」；借出期間 duckd 不會接手（包含對話時自動接手、試播）。
2. duckd 回報已放開，控制台才開匯流排（`Controller.connect` 原本的「有人占著就拒絕」仍然是最後一道防線）。

按「釋放」時：控制台照原本的規則放開匯流排（不改扭力），再送 `reclaim_bus`：借出前頭有出力的話 duckd 重新接手。

任何一步失敗都照實回報，不顯示成功：duckd 沒在跑、讓不出來，控制台就不連線。
控制台當掉時 duckd 看得到 pid 不在了，會自己收回（不重新出力）。

只用標準函式庫；控制台跑在 runtime-venv，不匯入 duckd。
"""
from __future__ import annotations

import json
import os
import socket
from pathlib import Path

DEFAULT_SOCKET = Path("/run/duckd/duckd.sock")
HOLDER = "舵機控制台"


class HandoffError(RuntimeError):
    pass


def duckd_request(path: Path | str, req: dict, timeout: float) -> dict | None:
    """送一行 JSON 給 duckd 的本機控制介面、讀一行回覆。連不上、逾時、回覆不是物件：回 None。"""
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(timeout)
            s.connect(str(path))
            s.sendall((json.dumps(req) + "\n").encode("utf-8"))
            line = s.makefile("r", encoding="utf-8").readline()
        reply = json.loads(line)
        return reply if isinstance(reply, dict) else None
    except (OSError, ValueError):
        return None


#: `duckd_status_now` 的回覆：duckd 根本沒在跑（socket 不存在或連線被拒），不是逾時或回覆壞掉
NOT_RUNNING = {"ok": False, "running": False}


def duckd_status_now(path: Path | str, timeout: float = 0.5) -> dict | None:
    """當場問一次 `status`。沒在跑回 `NOT_RUNNING`；其他問不到的情況回 None。"""
    reply = duckd_request(path, {"cmd": "status"}, timeout)
    if reply is not None:
        return reply
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(timeout)
            s.connect(str(path))
    except (FileNotFoundError, ConnectionRefusedError):
        return dict(NOT_RUNNING)
    except OSError:
        pass
    return None


class DuckdHandoff:
    """`required=False`：duckd 沒在跑時照舊直接連線（只給本機的 `--no-duckd-handoff` 與模擬用）。"""

    def __init__(self, path: Path | str = DEFAULT_SOCKET, required: bool = True, timeout: float = 20.0, pid: int | None = None):
        self.path = Path(path)
        self.required = required
        self.timeout = timeout
        self.pid = os.getpid() if pid is None else pid
        self.lent = False  # 這個控制台現在有沒有向 duckd 借著匯流排
        self.last: dict = {"step": None, "ok": None, "message": "還沒交接過"}

    def _request(self, req: dict) -> dict | None:
        return duckd_request(self.path, req, self.timeout)

    def _note(self, step: str, ok: bool, message: str) -> None:
        self.last = {"step": step, "ok": ok, "message": message}

    def lend(self) -> str:
        """請 duckd 讓出匯流排。成功回說明文字；讓不出來丟 HandoffError（控制台就不連線）。"""
        reply = self._request({"cmd": "lend_bus", "holder": HOLDER, "pid": self.pid})
        if reply is None:
            if self.required:
                msg = (f"連不上 duckd（{self.path}）：不知道它有沒有在用匯流排，所以不連線。"
                       "duckd 有在跑嗎？要在 duckd 停掉時用控制台，請在鴨子本機用 --no-duckd-handoff 啟動控制台")
                self._note("lend", False, msg)
                raise HandoffError(msg)
            msg = "duckd 沒在跑，沒有交接（--no-duckd-handoff）"
            self._note("lend", True, msg)
            return msg
        if not reply.get("ok"):
            err = str(reply.get("error") or reply)
            if "unknown cmd" in err:
                err = "執行中的 duckd 是舊版，還不會讓出匯流排；請先更新 duckd"
            msg = f"duckd 沒有讓出匯流排：{err}"
            self._note("lend", False, msg)
            raise HandoffError(msg)
        self.lent = True
        msg = "duckd 已讓出匯流排" + ("（頭已放到休息姿勢並放鬆）" if reply.get("was_engaged") else "（頭本來就沒出力）")
        self._note("lend", True, msg)
        return msg

    def reclaim(self) -> str:
        """還給 duckd。沒借過就不做事。失敗不丟例外（控制台已經放開了），照實回報。"""
        if not self.lent:
            return ""
        reply = self._request({"cmd": "reclaim_bus", "pid": self.pid})
        if reply is None:
            msg = "還給 duckd 時連不上它；它看得到控制台的行程還在，會一直等。請在鴨子本機確認 duckd 狀態"
            self._note("reclaim", False, msg)
            return msg
        self.lent = False
        if not reply.get("ok"):
            msg = f"已還給 duckd，但：{reply.get('error') or reply}"
            self._note("reclaim", False, msg)
            return msg
        msg = "已還給 duckd" + ("，頭重新出力" if reply.get("reengaged") else "（借出前頭沒出力，所以不接手）")
        self._note("reclaim", True, msg)
        return msg

    def snapshot(self) -> dict:
        return {"enabled": True, "required": self.required, "lent": self.lent, "socket": str(self.path), **{"last": dict(self.last)}}


class NoHandoff:
    """不交接（模擬匯流排，或沒給 duckd socket）。"""

    lent = False

    def lend(self) -> str:
        return ""

    def reclaim(self) -> str:
        return ""

    def snapshot(self) -> dict:
        return {"enabled": False, "lent": False}
