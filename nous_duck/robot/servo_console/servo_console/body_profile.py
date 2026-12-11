"""機體設定（body profile）：鴨子現在是雙足，還是拆腿版（坐在履帶車上）。

duckd、舵機控制台、步態 host 讀**同一份**設定，一份設定決定三個程式，不會有的程式以為腿還在：

- 檔案：`~/duck/body_profile.json`，內容 `{"body": "legless"}` 或 `{"body": "biped"}`。
  **沒有這個檔案就是雙足**（現在的行為）。檔案壞掉或值不認得：程式拒絕啟動，不猜。
- 命令列 `--body-profile biped|legless` 會蓋過檔案（開發、測試用）。

拆腿版（`nous_duck/hardware/tracks/README.md` §14、`cad/README.md`「拆腿版」）：
- 每邊拆掉髖 pitch、膝、踝（ID 12～14、22～24）：不 ping、不讀、不寫，也不當成缺件故障。
- 留下髖 yaw、髖 roll（ID 10、11、20、21）：骨盆架鎖在髖 roll 的舵盤上，**一律關扭力**。
  可以讀（看溫度、確認扭力真的關了），可以關扭力，**不能開扭力、不能寫目標角度**。
- 雙足步態（上游走路程式、walk-start）、蹲低起立、接手腿：一律拒絕，並回報原因。
- 頭頸（ID 30～33）照舊。
- 拆下來的舵機挑 2 顆改成 ID 40、41 當履帶驅動（輪模式）；驅動的部分不在這個檔案。

驗證層級：單元測試＋模擬匯流排。沒有在拆腿的實機上跑過。
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

BIPED = "biped"
LEGLESS = "legless"
PROFILES = (BIPED, LEGLESS)

DEFAULT_PATH = Path.home() / "duck" / "body_profile.json"

#: 拆腿版拆掉的關節（上游 `left/right_roll_to_pitch` 以下）
LEGLESS_REMOVED: frozenset[str] = frozenset({
    "right_hip_pitch", "right_knee", "right_ankle",
    "left_hip_pitch", "left_knee", "left_ankle",
})
#: 拆腿版留在身上、必須關扭力的關節（骨盆架鎖在髖 roll 舵盤上）
LEGLESS_TORQUE_LOCKED: frozenset[str] = frozenset({
    "right_hip_yaw", "right_hip_roll", "left_hip_yaw", "left_hip_roll",
})
#: 和上面對應的舵機 ID（上游 rustypot_position_hwi.py；joints.JOINT_TABLE 有同一份，測試會互相核對）
LEGLESS_REMOVED_IDS: frozenset[int] = frozenset({12, 13, 14, 22, 23, 24})
LEGLESS_TORQUE_LOCKED_IDS: frozenset[int] = frozenset({10, 11, 20, 21})


class BodyProfileError(ValueError):
    """機體設定檔讀不懂。程式應該拒絕啟動，不猜。"""


@dataclass(frozen=True)
class BodyProfile:
    name: str = BIPED
    #: 從哪裡來：「預設（沒有設定檔）」、檔案路徑，或「命令列」
    source: str = "預設（沒有設定檔）"
    removed: frozenset[str] = field(default_factory=frozenset)
    torque_locked: frozenset[str] = field(default_factory=frozenset)

    @property
    def legless(self) -> bool:
        return self.name == LEGLESS

    @property
    def biped_gait_allowed(self) -> bool:
        return self.name == BIPED

    def legs_unavailable_reason(self) -> str | None:
        """腿（接手、蹲低起立、雙足步態）不能用的原因；雙足回傳 None。"""
        if self.legless:
            return ("拆腿版（body_profile=legless）：髖 pitch、膝、踝（ID 12～14、22～24）已經拆掉，"
                    "髖 yaw、髖 roll（ID 10、11、20、21）鎖定關扭力；雙足步態、接手腿、蹲低起立都不能用")
        return None

    def snapshot(self) -> dict:
        return {
            "name": self.name,
            "source": self.source,
            "removed": sorted(self.removed),
            "torque_locked": sorted(self.torque_locked),
            "biped_gait_allowed": self.biped_gait_allowed,
        }


def make_profile(name: str, source: str) -> BodyProfile:
    if name == BIPED:
        return BodyProfile(BIPED, source)
    if name == LEGLESS:
        return BodyProfile(LEGLESS, source, LEGLESS_REMOVED, LEGLESS_TORQUE_LOCKED)
    raise BodyProfileError(f"不認得的機體設定 {name!r}（只接受 {', '.join(PROFILES)}）")


def load_body_profile(path: Path | None = None, override: str | None = None) -> BodyProfile:
    """命令列優先；其次是設定檔；都沒有就是雙足。檔案壞掉、值不認得：丟 BodyProfileError。"""
    if override is not None:
        return make_profile(override, "命令列")
    p = Path(path) if path is not None else DEFAULT_PATH
    if not p.exists():
        return BodyProfile()
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise BodyProfileError(f"機體設定檔 {p} 讀不懂：{exc}") from exc
    if not isinstance(data, dict) or "body" not in data:
        raise BodyProfileError(f"機體設定檔 {p} 要是 {{\"body\": \"biped\" 或 \"legless\"}}")
    return make_profile(str(data["body"]), str(p))


def filter_joints(joints: list, profile: BodyProfile) -> list:
    """把拆掉的關節從關節表拿掉（不 ping、不讀、不寫，也不算缺件）。`joints` 是有 `.name` 的 JointInfo。"""
    return [j for j in joints if j.name not in profile.removed]


def legs_present(bus, removed_ids=LEGLESS_REMOVED_IDS) -> list[int]:
    """拆腿版：匯流排上還回應的腿部 ID（應該是空的）。ping 只讀，不會讓舵機動。"""
    try:
        found = bus.ping(sorted(removed_ids))
    except Exception:  # noqa: BLE001 - 讀不到就當作沒有（拆掉的本來就不會回應）
        return []
    return sorted(int(i) for i in found if int(i) in removed_ids)


def legs_present_message(ids) -> str:
    return f"body_profile=legless 但匯流排上有腿部 ID {sorted(ids)}：設定與實機不符（腿裝回去了就改回 biped）"
