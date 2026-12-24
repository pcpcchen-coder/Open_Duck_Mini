"""傾角停車（A 線 #345）：導航認得 `tilt`、`tilt_unknown`。假 duckd（mock），欄位形狀照 #345；沒有上 Pi、沒有實機。"""
import pytest

from duck_nav import tapgo as T
from duck_nav.runner import tilt_stop
from test_head_look import LookRig
from test_tapgo_run import LIVING, _place


def _tilt(deg=0.0, latched=False, last_trip=None):
    return {"deg": deg, "monitored": deg is not None, "stop_deg": 15.0, "clear_deg": 10.0, "latched": latched,
            "last_trip": last_trip, "unmonitored_s": 0.0}


def _trip(kind):
    return _tilt(20.0, True) if kind == "tilt" else _tilt(None)


def _wrap(rig, status=None, reject=None, after=-1, **fields):
    """第 after 拍 drive-cmd 之後，drive-status 換成 fields＋tilt，drive-start／drive-cmd 以 reject 拒絕。之前是平的。"""
    base, n = rig.request, {"k": 0}

    def request(req):
        cmd = req.get("cmd")
        if cmd == "drive-cmd":
            n["k"] += 1
        on = n["k"] > after
        if on and reject and cmd in ("drive-start", "drive-cmd"):
            rig.sent.append(req)
            return {"ok": False, "reason": reject, "error": "mock", "tilt": status}
        r = base(req)
        if cmd == "drive-status" and r and r.get("ok"):
            r = {**r, "tilt": status, **fields} if on else {**r, "tilt": _tilt()}
        return r

    return request


def _run(home, tmp_path, rig, req):
    p, out = home.places["hallway"], []
    code = T.run_mission(home, p.x, p.y, None, tmp_path, req, None, emit=out.append, clock=rig.clock, sleep=rig._advance)
    return code, out


@pytest.mark.parametrize("kind", ["tilt", "tilt_unknown"])
@pytest.mark.parametrize("seen_in", ["status", "reply"])
def test_mid_run_stop_says_why_and_keeps_head_down(home, tmp_path, kind, seen_in):
    rig = LookRig(home, start=LIVING)
    _place(rig, tmp_path)
    fields = {"state": "stopping", "owner": None, "fault": [f"{kind}：mock"]} if seen_in == "status" else {}
    code, out = _run(home, tmp_path, rig, _wrap(rig, _trip(kind), reject=kind, after=250, **fields))
    assert code == 1 and out[-1]["cause"] == kind and out[-1]["message"] == T.RESULT_ZH[kind]
    assert {"cmd": "drive-stop", "source": "mission"} not in rig.sent  # duckd 已經停了
    assert [r["rise"] for r in rig.releases()] == [False]


@pytest.mark.parametrize("kind", ["tilt", "tilt_unknown"])
def test_rejected_start_ends_without_retry(home, tmp_path, kind):
    """出發檢查時還是平的，drive-start 才被拒：直接結束，不每秒重試。"""
    rig = LookRig(home, start=LIVING)
    _place(rig, tmp_path)
    code, out = _run(home, tmp_path, rig, _wrap(rig, _tilt(), reject=kind))
    assert code == 1 and out[-1]["cause"] == kind
    assert [r["cmd"] for r in rig.sent if r["cmd"] in ("drive-start", "drive-cmd")] == ["drive-start"]


@pytest.mark.parametrize("tilt,code", [
    (_tilt(3.0, latched=True), "tilt"),      # 已經扶正、還沒解除
    (_tilt(15.0), "tilt"),
    (_tilt(None, latched=True), "tilt"),
    (_tilt(None), "tilt_unknown"),
    (_tilt(14.9), None),
    (None, None),                            # 舊版 duckd 沒有這個欄位
])
def test_check_before_start(home, tmp_path, tilt, code):
    rig = LookRig(home, start=LIVING)
    _place(rig, tmp_path)
    req = _wrap(rig, tilt)
    p = home.places["hallway"]
    st, why, _, op = T.current_pose(home, tmp_path, req, None)
    c = T.Checker(home).check(st, p.x, p.y, None, pose_why=why, operator=op)
    assert c["code"] == code and c["ok"] is (code is None)
    if code is not None:
        rc, out = _run(home, tmp_path, rig, req)
        assert rc == 1 and out[-1]["code"] == code
        assert not any(r["cmd"] in ("drive-start", "drive-cmd") for r in rig.sent)


def test_latched_or_old_trip_is_not_the_cause(home, tmp_path):
    """別的原因先停、車之後才歪：原因照舊是 stopped_externally，但頭不抬。"""
    assert tilt_stop({"fault": [], "tilt": _tilt(20.0, True, {"kind": "tilt"})}) is None
    assert tilt_stop({"fault": ["tilt_unknown：mock"]}) == "tilt_unknown"
    rig = LookRig(home, start=LIVING)
    _place(rig, tmp_path)
    req = _wrap(rig, _tilt(20.0, True), after=250, state="stopping", owner=None, fault=[])
    code, out = _run(home, tmp_path, rig, req)
    assert code == 1 and out[-1]["cause"] == "stopped_externally"
    assert [r["rise"] for r in rig.releases()] == [False]
