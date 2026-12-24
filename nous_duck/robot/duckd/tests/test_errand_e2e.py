"""委託單整段串接：預約到點 → 出發 → 真的 `tapgo` 去程 → 叫人 → 回程 → 記結果（ADR-0035、ADR-0037）。

抓的是「各段自己的測試都過、接起來才會壞」的問題。哪些是真的程式、哪些是假的，見 `errand_world.py`。
驗證層級：**模擬＋mock**（假匯流排、平面車身、合成的家、假鏡頭與標籤辨識、假麥克風與喇叭、合成音檔）。沒有出聲、沒有 Pi、沒有實機。
"""
import pytest
from errand_world import World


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


def test_default_talk_pose_is_too_low_to_dock(world):
    """已知的接合問題（2026-12-25 發現，還沒修）：duckd 預設的對話姿勢（−16°、0°）低於感知端「抬到位」的 15°，看不到充電座的標籤。
    固定現在的結果：停在座前、說得出原因，不硬倒退。之後改成固定抬頭角度或出發前擋下時，這一條要跟著改。"""
    w = world(talk=(-16, 0))
    eid = w.book("living_near")
    w.until_calling(eid)
    w.answer()
    result, reason, out = w.until_ended(eid)
    assert (result, reason) == ("completed", None)
    assert (out["returned"], out["return_reason"]) == ("return_failed", "dock_align") and not w.on_dock()
    seen = w.finder.counters.by_reason
    assert seen["head_pose"] > 0 and "ok" not in seen


def test_far_return_refused_stays_in_the_room(world):
    w = world()
    eid = w.book("brother_far")
    w.until_calling(eid)
    there = w.xy()
    w.answer()
    result, reason, out = w.until_ended(eid)
    assert (result, reason) == ("completed", None)
    assert (out["go"], out["answer"], out["returned"], out["return_reason"]) == ("arrived", "answered", "stayed", "too_far_uncertain")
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
