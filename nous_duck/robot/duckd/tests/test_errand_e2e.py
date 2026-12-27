"""委託單整段串接：預約到點 → 出發 → 真的 `tapgo` 去程 → 叫人 → 回程 → 記結果（ADR-0035、ADR-0037）。

抓的是「各段自己的測試都過、接起來才會壞」的問題。哪些是真的程式、哪些是假的，見 `errand_world.py`。
驗證層級：**模擬＋mock**（假匯流排、平面車身、合成的家、假鏡頭與標籤辨識、假麥克風與喇叭、合成音檔）。沒有出聲、沒有 Pi、沒有實機。
"""
import socket

import pytest
from errand_world import PORT_RANGE, World, _udp, reserve_port


@pytest.fixture
def world(tmp_path, monkeypatch):
    made = []

    def build(**kw):
        made.append(World(tmp_path, monkeypatch, **kw))
        return made[-1]

    yield build
    for w in made:
        w.close()


def legs(w):
    """真的開出去的 `tapgo run`，依序是哪一段。"""
    return [r.cmd[r.cmd.index("--mission-id") + 1].rsplit("_", 1)[1] for r in w.runs]


def test_near_trip_calls_and_docks_again(world):
    w = world()
    eid = w.book("living_near")
    w.until_calling(eid)
    assert not w.on_dock() and w.moved() > 0.3
    w.answer()
    result, reason, out = w.until_ended(eid)
    assert (result, reason) == ("completed", None)
    assert (out["go"], out["call"], out["calls"], out["answer"], out["returned"]) == ("arrived", "inside", 1, "answered", "docked")
    assert w.on_dock()  # 車身真的在座上，不是只看導航自己說的
    assert legs(w) == ["go", "return"] and "--dock-align" in w.runs[1].cmd and "--dock-align" not in w.runs[0].cmd
    assert w.finder.counters.by_reason["ok"] > 0 and w.finder.requests.bad == w.finder.requests.ignored == 0
    assert len(w.voice.speakers) == 1


def test_low_talk_pose_still_docks(world):
    """對話姿勢用 duckd 的預設（−16°、0°，低於感知端「抬到位」的 15°）：看標籤用的是固定姿勢，不受影響，照樣回座。
    標籤是現在貼的那兩張（75 mm、貼在上椅背）：座前三邊都用 `dock_look`，路上仍是 `look_up`。"""
    w = world(talk=(-16, 0), low_tags=True)
    eid = w.book("living_near")
    w.until_calling(eid)
    w.answer()
    result, reason, out = w.until_ended(eid)
    assert (result, reason, out["returned"]) == ("completed", None, "docked") and w.on_dock()
    assert "look_pose" not in out  # 出發前檢查沒有說不夠高
    dock = [q for q in w.looks if {t["id"] for t in q["tags"]} & {100, 101}]
    assert dock and {round(q["head"]["pitch_deg"]) for q in dock} == {-10}
    assert w.finder.counters.detect_errors == w.finder.requests.bad == w.finder.requests.ignored == 0


def test_conversation_during_a_look_resumes_in_the_same_look(world):
    """座前抬頭看到一半有人說話：頭回對話姿勢（這裡很低，看不到標籤），說完靠重送的 `look_up` 再抬起來，同一次就看到。"""
    w = world(talk=(-16, 0))
    eid = w.book("living_near")
    w.until_calling(eid)
    w.answer()
    w.until(lambda: w.looks, 120)
    req = w.looks[0]["req"]
    w.go(1.5)
    w.h.cmd("presence", {"state": "listening"})
    w.go(0.6)
    owner = w.core.head_view(w.t)["owner"]
    w.h.cmd("presence", {"state": "idle"})
    result, reason, out = w.until_ended(eid)
    first = [q for q in w.looks if q["req"] == req]
    assert owner == "conversation"
    assert first[0]["reason"] != "ok" and [t["id"] for t in first[-1]["tags"]] == [100, 101]
    assert (result, reason, out["returned"]) == ("completed", None, "docked") and w.on_dock()


def test_waiting_for_the_plug_does_not_run_into_the_outer_limit(world):
    """回充三次都等不到插座：等待不算進導航的任務時限，duckd 也不能在它等的時候當成逾時停車。"""
    w = world(plug_sees=False, dock_align=False, find_tags=False)
    eid = w.book("living_near")
    w.until_calling(eid)
    w.answer()
    _, _, out = w.until_ended(eid)
    assert out["return_reason"] != "nav_timeout"
    assert (out["returned"], out["return_reason"]) == ("dock_unconfirmed", "dock_failed")


def test_far_return_refused_stays_in_the_room(world):
    w = world(find_tags=False, dock_align=False)
    eid = w.book("brother_far")
    w.until_calling(eid)
    there = w.xy()
    w.answer()
    result, reason, out = w.until_ended(eid)
    assert (result, reason) == ("completed", None)
    assert (out["go"], out["answer"], out["returned"], out["return_reason"]) == ("arrived", "answered", "stayed", "no_tag_to_localize")
    assert legs(w) == ["go"] and w.xy() == pytest.approx(there, abs=0.01)


def test_closed_door_calls_from_the_doorway(world):
    w = world(door_closed=True)
    eid = w.book("brother_inside")
    w.until_calling(eid)
    assert w.xy()[1] < 3.97  # 沒有進房間
    w.answer()
    result, reason, out = w.until_ended(eid)
    assert (result, reason) == ("completed", None)
    assert (out["call"], out["answer"]) == ("at_door", "answered")


def test_without_the_clip_the_duck_never_moves(world):
    w = world(clip=False)
    eid = w.book("living_near")
    result, reason, out = w.until_ended(eid)
    assert (result, reason) == ("failed", "call_clip_missing")
    assert w.runs == [] and w.moved() < 1e-6 and w.on_dock()


def test_stop_phrase_while_calling_silences_and_does_not_return(world):
    w = world()
    eid = w.book("living_near")
    w.until_calling(eid)
    w.until(lambda: w.voice.speakers and w.voice.speakers[-1].chunks, 20)
    there = w.xy()
    w.stop_phrase()
    result, reason, out = w.until_ended(eid)
    assert (result, reason) == ("failed", "local_voice")
    assert w.voice.speakers[-1].killed.is_set() and len(w.voice.speakers) == 1
    w.realtime = False
    w.go(5.0)
    assert legs(w) == ["go"] and w.xy() == pytest.approx(there, abs=0.01)


def test_reserved_ports_cannot_be_taken_before_tapgo_binds_them():
    """以前記下號碼就放掉，別的 socket 可能先拿走，tapgo 就以 front_camera_unavailable 結束。"""
    held = [reserve_port() for _ in range(30)]
    try:
        ports = [p for p, _ in held]
        assert len(set(ports)) == 30 and all(PORT_RANGE[0] <= p < PORT_RANGE[1] for p in ports)
        auto = [_udp() for _ in range(200)]  # 自動配號的不會落在這個範圍
        assert not {s.getsockname()[1] for s in auto} & set(range(*PORT_RANGE))
        for s in auto:
            s.close()
        for p in ports:
            _udp(p).close()  # 保留中的埠，tapgo 還是綁得到
        with pytest.raises(OSError):  # 同時跑的另一個測試會看到有人用
            socket.socket(socket.AF_INET, socket.SOCK_STREAM).bind(("127.0.0.1", ports[0]))
    finally:
        for _, h in held:
            h.close()
