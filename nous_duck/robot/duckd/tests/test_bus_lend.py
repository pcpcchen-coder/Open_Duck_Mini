"""匯流排借給舵機控制台（調校模式，ADR-0019 補充 2026-12-03）：lend_bus／reclaim_bus。

全部是 MockBody（mock），**不是實機驗證**。
"""
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

from conftest import PROTOCOL

from duckd.arbiter import SafetyArbiter
from duckd.core import Duckd
from duckd.gestures import GestureLibrary
from duckd.limits import Limits
from duckd.link import LinkRunner
from duckd.localctl import LocalControl, request
from duckd.body import MockBody


def _rig():
    tmp = Path(tempfile.mkdtemp(prefix="dl", dir="/tmp"))  # UNIX socket 路徑有長度上限
    body = MockBody()
    core = Duckd(PROTOCOL, body, SafetyArbiter(Limits()), GestureLibrary(Limits()))
    link = LinkRunner(core, "ws://127.0.0.1:9/duck-link")
    link.start_control()
    ctl = LocalControl(core, link, tmp / "duckd.sock")
    ctl.start()

    def stop():
        ctl.stop()
        link.stop()
        shutil.rmtree(tmp, ignore_errors=True)

    return core, body, tmp / "duckd.sock", stop


def test_lend_rests_head_releases_bus_and_blocks_engage():
    core, body, path, stop = _rig()
    try:
        assert request("engage", path)["ok"] and body.engaged
        r = request("lend_bus", path, holder="舵機控制台", pid=os.getpid())
        assert r["ok"] and r["released"] and r["was_engaged"] and not body.engaged
        st = request("status", path)
        assert st["bus_lent"]["holder"] == "舵機控制台" and st["bus_lent"]["pid"] == os.getpid()
        e = request("engage", path)
        assert e["ok"] is False and "借給舵機控制台" in e["error"]
        # 已經借給別人：第二個借用者被拒絕
        assert request("lend_bus", path, holder="別的程式", pid=1)["ok"] is False
        # 收回：借出前頭有出力 → 重新接手
        r = request("reclaim_bus", path, pid=os.getpid())
        assert r == {"ok": True, "lent": True, "reengaged": True} and body.engaged
        assert request("status", path)["bus_lent"] is None
    finally:
        stop()


def test_lend_when_head_was_off_does_not_engage_on_reclaim():
    core, body, path, stop = _rig()
    try:
        r = request("lend_bus", path, holder="舵機控制台", pid=os.getpid())
        assert r["ok"] and r["was_engaged"] is False and not body.engaged
        assert request("reclaim_bus", path)["reengaged"] is False and not body.engaged
        assert request("reclaim_bus", path) == {"ok": True, "lent": False, "reengaged": False}
    finally:
        stop()


def test_auto_engage_does_not_grab_lent_bus():
    core, body, path, stop = _rig()
    try:
        core.features["head_auto_engage"] = True
        assert request("lend_bus", path, holder="舵機控制台", pid=os.getpid())["ok"]
        core.presence.state = "listening"
        import time
        time.sleep(0.3)
        assert not body.engaged
        assert core.auto_engage["state"] == "blocked" and "借給舵機控制台" in core.auto_engage["reason"]
        assert core.auto_engage["failures"] == 0  # 不是「接手失敗」，是借出中刻意不接手
    finally:
        stop()


def test_dead_lender_is_reclaimed_without_engaging():
    core, body, path, stop = _rig()
    try:
        assert request("engage", path)["ok"]
        p = subprocess.Popen(["sleep", "30"])
        assert request("lend_bus", path, holder="舵機控制台", pid=p.pid)["ok"] and not body.engaged
        p.kill()
        p.wait()
        import time
        end = time.monotonic() + 3
        while core.bus_lent is not None and time.monotonic() < end:
            time.sleep(0.05)
        assert core.bus_lent is None and not body.engaged  # 收回，但沒人看著時不重新出力
    finally:
        stop()
