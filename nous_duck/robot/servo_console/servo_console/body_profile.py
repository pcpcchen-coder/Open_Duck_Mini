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

髖舵機的狀態（同一個檔案的 `"hips"`，可以不寫；2026-12-27 使用者決定先只拔線）：
- `"wired"`（**預設**，沒寫就是這個）：接在匯流排上，鎖定關扭力，行為和上面一樣。
- `"unwired"`：四顆還在身上當骨架，但沒有接線：`{"body": "legless", "hips": "unwired"}`。
- `"removed"`：四顆已經拆掉，換上假髖塊。程式的行為和 `unwired` 一樣，只有文字不同。
後兩種不讀、不寫這四個 ID，也不當成缺件；它們要是又在匯流排上回應，就當成設定與實機不符：duckd 不接手、
履帶不出力、控制台不進調校模式。`"body"` 一律維持 `"legless"`：部署腳本靠這個字串決定要不要開履帶。
設定檔只在程式啟動時讀一次。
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

HIPS_WIRED = "wired"
HIPS_UNWIRED = "unwired"
HIPS_REMOVED = "removed"
HIPS_STATES = (HIPS_WIRED, HIPS_UNWIRED, HIPS_REMOVED)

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
    #: 髖 yaw、髖 roll 四顆的狀態（HIPS_STATES）；雙足一律是 wired
    hips: str = HIPS_WIRED
    #: 還在身上、但沒有接線的關節
    unwired: frozenset[str] = field(default_factory=frozenset)

    @property
    def legless(self) -> bool:
        return self.name == LEGLESS

    @property
    def absent(self) -> frozenset[str]:
        """不該在匯流排上的關節：拆掉的，加上沒接線的。"""
        return self.removed | self.unwired

    @property
    def torque_locked_ids(self) -> frozenset[int]:
        return LEGLESS_TORQUE_LOCKED_IDS if self.torque_locked else frozenset()

    @property
    def absent_hip_ids(self) -> frozenset[int]:
        """設定說不在匯流排上的髖舵機 ID（wired 與雙足是空的）。"""
        return LEGLESS_TORQUE_LOCKED_IDS if self.legless and self.hips != HIPS_WIRED else frozenset()

    @property
    def unwired_ids(self) -> frozenset[int]:
        return LEGLESS_TORQUE_LOCKED_IDS if self.unwired else frozenset()

    @property
    def absent_ids(self) -> frozenset[int]:
        """不該在匯流排上的 ID；還有回應就是設定與實機不符。"""
        return LEGLESS_REMOVED_IDS | self.absent_hip_ids if self.legless else frozenset()

    @property
    def hips_zh(self) -> str:
        return {HIPS_WIRED: "ID 10、11、20、21 鎖定關扭力",
                HIPS_UNWIRED: "ID 10、11、20、21 留在身上、沒有接線",
                HIPS_REMOVED: "ID 10、11、20、21 已經拆掉"}[self.hips]

    @property
    def biped_gait_allowed(self) -> bool:
        return self.name == BIPED

    def legs_unavailable_reason(self) -> str | None:
        """腿（接手、蹲低起立、雙足步態）不能用的原因；雙足回傳 None。"""
        if self.legless:
            return ("拆腿版（body_profile=legless）：髖 pitch、膝、踝（ID 12～14、22～24）已經拆掉，"
                    f"髖 yaw、髖 roll 的 {self.hips_zh}；雙足步態、接手腿、蹲低起立都不能用")
        return None

    def snapshot(self) -> dict:
        return {
            "name": self.name,
            "source": self.source,
            "removed": sorted(self.removed),
            "torque_locked": sorted(self.torque_locked),
            "hips": self.hips if self.legless else None,
            "unwired": sorted(self.unwired),
            "biped_gait_allowed": self.biped_gait_allowed,
        }


def make_profile(name: str, source: str, hips: str = HIPS_WIRED) -> BodyProfile:
    if hips not in HIPS_STATES:
        raise BodyProfileError(f"不認得的髖舵機狀態 {hips!r}（只接受 {', '.join(HIPS_STATES)}）")
    if name == BIPED:
        if hips != HIPS_WIRED:
            raise BodyProfileError(f"雙足（biped）要用髖舵機，不能設成 hips={hips}")
        return BodyProfile(BIPED, source)
    if name == LEGLESS:
        if hips == HIPS_UNWIRED:
            return BodyProfile(LEGLESS, source, LEGLESS_REMOVED, hips=hips, unwired=LEGLESS_TORQUE_LOCKED)
        if hips == HIPS_REMOVED:
            return BodyProfile(LEGLESS, source, LEGLESS_REMOVED | LEGLESS_TORQUE_LOCKED, hips=hips)
        return BodyProfile(LEGLESS, source, LEGLESS_REMOVED, LEGLESS_TORQUE_LOCKED)
    raise BodyProfileError(f"不認得的機體設定 {name!r}（只接受 {', '.join(PROFILES)}）")


def load_body_profile(path: Path | None = None, override: str | None = None) -> BodyProfile:
    """命令列優先（髖當成 wired，不讀檔案）；其次是設定檔；都沒有就是雙足。檔案壞掉、值不認得：丟 BodyProfileError。"""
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
    return make_profile(str(data["body"]), str(p), str(data.get("hips", HIPS_WIRED)))


def filter_joints(joints: list, profile: BodyProfile) -> list:
    """把拆掉的、沒接線的關節從關節表拿掉（不 ping、不讀、不寫，也不算缺件）。`joints` 是有 `.name` 的 JointInfo。"""
    return [j for j in joints if j.name not in profile.absent]


def legs_present(bus, removed_ids=LEGLESS_REMOVED_IDS) -> list[int]:
    """拆腿版：匯流排上還回應的腿部 ID（應該是空的）。ping 只讀，不會讓舵機動。"""
    try:
        found = bus.ping(sorted(removed_ids))
    except Exception:  # noqa: BLE001 - 讀不到就當作沒有（拆掉的本來就不會回應）
        return []
    return sorted(int(i) for i in found if int(i) in removed_ids)


def legs_present_message(ids) -> str:
    hips = sorted(set(ids) & LEGLESS_TORQUE_LOCKED_IDS)
    legs = sorted(set(ids) - LEGLESS_TORQUE_LOCKED_IDS)
    out = []
    if legs:
        out.append(f"body_profile=legless 但匯流排上有腿部 ID {legs}：設定與實機不符（腿裝回去了就改回 biped）")
    if hips:
        out.append(f"機體設定說髖舵機沒有接線，但匯流排上有 ID {hips}：設定與實機不符"
                   "（線還接著就先關電拔線，或把 body_profile.json 的 hips 改回 wired）")
    return "；".join(out)
