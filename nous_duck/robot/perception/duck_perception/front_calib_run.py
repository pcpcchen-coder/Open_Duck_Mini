"""前方障礙偵測的互動式雙目校正（ADR-0029 §7.1）：在鴨子旁邊、終端機裡跑，只存參數 JSON。

    ssh -t duck-pi4 'cd ~/duck/d-line/perception && ~/duck/perception-venv/bin/python -m duck_perception.front_calib_run --auto 8'

**誰在哪裡跑**：使用者自己的互動終端機（筆電或手機放在鴨子旁邊，`ssh -t` 一行）。A 線只負責事前讓頭出力、
事後檢查；A 線非互動的 ssh 按不了 Enter，提示也到不了蹲在鴨子前面的人。
使用者兩手拿板子、眼睛看鴨子，不一定看得到螢幕，所以：
- 每段開頭印一次說明；收姿勢時每收到一個才印**一行短提示**（「#5 下一個：你的右手邊、高一點或遠一點」）並響一聲
  終端機鈴（`\a`，ssh 會送到使用者那台的終端機；要開著聲音）。一段做完響兩聲。
- `--auto 秒數`：不用按 Enter，每段之間倒數這麼多秒自動進下一段（倒數最後 3 秒每秒響一聲）。
- 用鴨子的喇叭出聲要另外問使用者，**沒做**。
**終端機斷線**（ssh 掉了、關掉視窗）：收到 SIGHUP／SIGTERM 就當成中止——關鏡頭、送 `release`（頭抬回對話姿勢）、
不寫檔。連這個都來不及（行程被硬砍）時，看路請求 1 s 後在 duckd 自己過期、頭一樣抬回去；參數檔只在最後一步
一次寫（暫存檔＋改名），中途被砍不會留下半個檔。
**和鏡頭服務共用鏡頭**：這裡開鏡頭時會先向 `camera_service` 借（`camera_lock`），它讓出來才開，這裡結束後它自己收回，
不用先停掉它。等 5 秒還借不到就照實報錯中止、不寫檔。新的校正檔要重新啟動鏡頭服務才會讀到。

使用者要做的事（README「前方障礙偵測的雙目校正」有完整步驟）：

1. 開始前：棋盤格（`tools/front_calib_board.py` 產生，A4 印 100%，一格 25 mm）貼在平的硬板上。
2. 程式請 duckd 把頭低到看路姿勢（`head-look`，**不送角度**；角度只在 duckd 設定），用 status 的
   `head.look.at_pose` 與 `head.actual_deg` 確認到位。頭沒出力（停放、放鬆、休息、急停）時**照實停下**，
   提示要先在 A 線讓頭出力；這支程式不會自己叫醒或接手頭。
3. 遮左鏡頭檢查：用手遮住鴨子左邊的鏡頭，確認程式的左眼真的變暗（畫面沒有左右相反、兩眼沒放反）。
   左右相反的畫面拿去校正**一樣會成功**（等於校正了鏡中的世界），之後偵測的左右全反，所以一定要這一步。
4. 雙目姿勢：人拿板子在鴨子前面 0.3～1.0 m 移動，每個姿勢停約 1 秒，抓到就嗶一聲，照提示換位置，
   20～30 個姿勢、畫面各區都蓋到為止。
5. 地面：板子平放在鴨子前方地上 0.3～0.6 m，換 3 個位置。
6. 自己入鏡的區域：車前清空，看 10 秒（高出地面、或太近比對不到視差的都算）。
7. 算完、檢查數字合格才寫參數 JSON（先寫暫存檔再改名）。任何一步失敗或中斷都**不寫檔**。

紅線（ADR-0029 §7.2）：
- 每一幀只在記憶體裡找角點，**只留角點座標**；影像用完就丟，不寫檔、不進 trace、不外傳、不顯示。
- 終端機只印數字與提示。
- 鏡頭照舊經過 `UvcStereoSource`：眼睛沒在顯示就不准開（`eyes_gate`），開著時眼睛外環亮。

左右：鏡頭的原始畫面沒有鏡像，左半就是鴨子的左眼（2026-12-25 實機確認，`UvcStereoSource` 預設不翻）；送出服務（`front_service`）也用同樣的預設。**校正和偵測一定要用同一個取幀設定**。
左右眼真的放反時，`calibrate_stereo` 從兩眼相對位置（T.x）看得出來，直接報錯，不猜。

頭的角度：記 `neck_pitch + head_pitch` 的讀回和（兩個關節轉軸平行、同方向）當 `head_pitch_ref_deg`，
和偵測時用的量一樣。

驗證層級：**合成棋盤格（mock）＋假 duckd 的單元測試**。沒有在真的鏡頭、真的 duckd 上跑過；第一次要 A 線與使用者在場。
限制：鏡頭的機身 x、y 用名目值（量不到，`source` 會註明），偏航假設 0；門檻都是未校準的起點值。
"""

from __future__ import annotations

import argparse
import json
import math
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

import numpy as np

from .front_calib import save_calib
from .front_calibrate import COVER_GRID, CalibSession, build_calib, cover_cells, find_corners, self_mask_from_bumps

#: 頭沒出力：這支程式不能處理，要在 A 線讓頭出力
HEAD_UNPOWERED = ("parked", "relaxed", "rest", "estop")
NOMINAL_BASELINE_M = 0.052
#: 名目的鏡頭在機身座標的位置（量不到；ADR-0029 §2.4 的估計值）
NOMINAL_CAM_X_M = 0.11
NOMINAL_CAM_Y_M = 0.026  # 左眼在中線左邊半個基線


class CalibAbort(RuntimeError):
    """校正中止（照實說原因）；不寫任何檔。"""


@dataclass(frozen=True)
class RunConfig:
    stereo_min_views: int = 20
    stereo_max_views: int = 30
    ground_views: int = 3
    hold_s: float = 0.6  # 板子停多久算「停好了」
    still_px: float = 1.5  # 停好：角點和上一幀差不到這麼多像素
    distinct_px: float = 25.0  # 和已收的姿勢平均差這麼多像素才算新姿勢
    ground_distinct_px: float = 40.0
    mask_seconds: float = 10.0
    head_wait_s: float = 20.0  # 等頭到位最多多久
    phase_timeout_s: float = 600.0  # 每一段最多多久
    max_rms_px: float = 0.5  # 合格：雙目重投影誤差（未校準）
    max_baseline_err_m: float = 0.004  # 合格：基線和名目 52 mm 差多少以內（未校準）
    max_head_spread_deg: float = 1.0  # 地面那一段頭的讀回最多晃多少
    max_plane_rms_m: float = 0.004  # 地面平面擬合的殘差（未校準）


class HeadLook:
    """每 0.5 s 送一次 `head-look`（ttl 1 s）。結束時送 `release`（頭回對話姿勢）。不送角度。"""

    def __init__(self, request: Callable[[dict], dict | None], period_s: float = 0.5):
        self.request, self.period_s = request, period_s
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.last_reply: dict | None = None

    def send_once(self) -> dict | None:
        self.last_reply = self.request({"cmd": "head-look", "source": "mission", "ttl_s": 1.0})
        return self.last_reply

    def start(self) -> None:
        self.send_once()
        self._thread = threading.Thread(target=self._loop, name="head-look", daemon=True)
        self._thread.start()

    def _loop(self) -> None:
        while not self._stop.wait(self.period_s):
            self.send_once()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2.0)
        self.request({"cmd": "head-look", "source": "mission", "release": True})


@dataclass
class HeadCheck:
    ok: bool
    why: str = ""
    hard: bool = False  # True＝頭沒出力，要中止
    pitch_sum_deg: float | None = None


def check_head(status: dict | None) -> HeadCheck:
    if not isinstance(status, dict) or not status.get("ok", False):
        return HeadCheck(False, "duckd 連不到", hard=True)
    head = status.get("head") if isinstance(status.get("head"), dict) else {}
    look = head.get("look") if isinstance(head.get("look"), dict) else {}
    blocked = look.get("blocked")
    if blocked in HEAD_UNPOWERED:
        return HeadCheck(False, f"頭沒出力（{blocked}），請先在 A 線讓頭出力再跑", hard=True)
    if blocked:
        return HeadCheck(False, f"頭被借走（{blocked}），等它回來")
    if look.get("requested") is not True:
        return HeadCheck(False, "duckd 還沒收到看路請求")
    actual = head.get("actual_deg")
    if not isinstance(actual, dict) or not all(isinstance(actual.get(n), (int, float)) for n in ("neck_pitch", "head_pitch")):
        return HeadCheck(False, "沒有頭的讀回角度")
    pitch = float(actual["neck_pitch"]) + float(actual["head_pitch"])
    if look.get("at_pose") is not True:
        return HeadCheck(False, "頭還沒到看路姿勢", pitch_sum_deg=pitch)
    return HeadCheck(True, "", pitch_sum_deg=pitch)


def _camera_errors() -> tuple[type[BaseException], ...]:
    from .uvc import CameraError

    return (CameraError,)


def _gray(img: np.ndarray) -> np.ndarray:
    import cv2

    return img if img.ndim == 2 else cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)


def _mean_dist(a: np.ndarray, b: np.ndarray) -> float:
    return float(np.mean(np.linalg.norm(a - b, axis=1)))


def where_hint(grid: list[list[int]]) -> str:
    """角點覆蓋還空著的格子 → 給拿板子的人的短提示（一眼看得完）。

    方向用**面對鴨子的人**的左右講：畫面左邊＝鴨子的左邊＝人的右手邊；畫面上方＝高一點或遠一點。
    """
    gx, gy = COVER_GRID
    empty = [(x, y) for y in range(gy) for x in range(gx) if grid[y][x] == 0]
    if not empty:
        return "換角度（斜一點）或換距離"
    x, y = empty[0]
    side = "你的右手邊" if x < gx / 2 else "你的左手邊"
    vert = "高一點或遠一點" if y == 0 else ("低一點或近一點" if y == gy - 1 else "中間高度")
    return f"{side}、{vert}"


@dataclass
class CalibRun:
    """整個互動流程。所有對外的東西（duckd、鏡頭、提示、等 Enter、時鐘）都可以換成假的。"""

    open_source: Callable[[], object]
    duckd: Callable[[dict], dict | None]
    say: Callable[[str], None]
    wait_enter: Callable[[str], None]
    cfg: RunConfig = field(default_factory=RunConfig)
    clock: Callable[[], float] = time.monotonic
    beep: Callable[[], None] = lambda: None
    sleep: Callable[[float], None] = time.sleep
    make_detector: Callable | None = None
    report: dict = field(default_factory=dict)

    def _status(self) -> dict | None:
        return self.duckd({"cmd": "status"})

    def _wait_head(self) -> HeadCheck:
        t0 = self.clock()
        last = ""
        while True:
            h = check_head(self._status())
            if h.ok:
                return h
            if h.hard:
                raise CalibAbort(h.why)
            if h.why != last:
                self.say(h.why)
                last = h.why
            if self.clock() - t0 > self.cfg.head_wait_s:
                raise CalibAbort(f"等了 {self.cfg.head_wait_s:.0f} 秒頭還沒到看路姿勢：{h.why}")
            self.sleep(0.05)

    def _pause(self, src, prompt: str) -> None:
        """等人按 Enter。鏡頭還開著，所以照樣要查眼睛、讓青色環一直亮著。"""
        from .uvc import kept_alive

        with kept_alive(src):
            self.wait_enter(prompt)

    def _frames(self, src):
        """一直取畫面；逾時就中止。"""
        t0 = self.clock()
        while True:
            if self.clock() - t0 > self.cfg.phase_timeout_s:
                raise CalibAbort("這一段太久了，中止（不寫檔）")
            f = src.read()
            if f is None or f.right is None:
                continue
            yield f

    # ---- 各段 ----

    def collect_stereo(self, src, session: CalibSession) -> None:
        self.say("第 1 段：板子拿在鴨子前面 30 公分～1 公尺，每個姿勢停 1 秒，嗶一聲就換。左右都用你自己的左右講。先擺正中間。")
        prev, still_since = None, None
        for f in self._frames(src):
            cl = find_corners(_gray(f.left), session.pattern)
            cr = find_corners(_gray(f.right), session.pattern) if cl is not None else None
            if cl is None or cr is None:
                prev, still_since = None, None
                continue
            now = f.t_capture
            if prev is not None and _mean_dist(cl, prev) < self.cfg.still_px:
                still_since = still_since if still_since is not None else now
            else:
                still_since = now
            prev = cl
            if now - still_since < self.cfg.hold_s:
                continue
            if any(_mean_dist(cl, c) < self.cfg.distinct_px for c in session.left):
                continue
            session.left.append(cl)
            session.right.append(cr)
            self.beep()
            n = len(session.left)
            grid = session.coverage()["grid"]
            full = all(all(v > 0 for v in row) for row in grid)
            if (n >= self.cfg.stereo_min_views and full) or n >= self.cfg.stereo_max_views:
                self.beep()
                self.say(f"#{n} 這一段完成。")
                return
            self.say(f"#{n} 下一個：{where_hint(grid)}")
            still_since = None

    def collect_ground(self, src, session: CalibSession) -> list[float]:
        self.say("第 2 段：把板子平放在鴨子前方地上 30～60 公分，放好後手拿開。")
        pitches: list[float] = []
        prev, still_since = None, None
        for f in self._frames(src):
            h = check_head(self._status())
            if h.hard:
                raise CalibAbort(h.why)
            if not h.ok:
                prev, still_since = None, None
                continue
            cl = find_corners(_gray(f.left), session.pattern)
            if cl is None:
                prev, still_since = None, None
                continue
            now = f.t_capture
            if prev is not None and _mean_dist(cl, prev) < self.cfg.still_px:
                still_since = still_since if still_since is not None else now
            else:
                still_since = now
            prev = cl
            if now - still_since < self.cfg.hold_s:
                continue
            if any(_mean_dist(cl, c) < self.cfg.ground_distinct_px for c in session.ground):
                continue
            session.ground.append(cl)
            pitches.append(h.pitch_sum_deg)
            self.beep()
            if len(session.ground) >= self.cfg.ground_views:
                self.beep()
                self.say("地面完成。")
                return pitches
            self.say(f"#{len(session.ground)} 換個地方（移 10 公分以上），一樣平放。")
            still_since = None
        return pitches

    def check_left_eye(self, src, frames: int = 10) -> dict:
        """遮左鏡頭檢查：確認 `Frame.left` 真的是鴨子的左眼（畫面沒有左右相反、兩眼沒放反）。

        只用每一眼的平均亮度（數字），不留畫面。整張左右相反時，兩眼會對調、各自左右相反；這種畫面拿去校正
        **一樣會成功**（等於校正了一個鏡中的世界），偵測出來的左右就全反了。所以要用遮鏡頭這種看得到實體的檢查。
        這個檢查靠人分左右，11-29 就因此得到相反的結論；結果不合時先用不靠人的 `dock_tag_scan_run.py facing` 查，不要直接改設定。
        """

        def means(n):
            ls, rs = [], []
            for f in self._frames(src):
                ls.append(float(_gray(f.left).mean()))
                rs.append(float(_gray(f.right).mean()))
                if len(ls) >= n:
                    return float(np.mean(ls)), float(np.mean(rs))

        self._pause(src, "第 0 段：鏡頭前不要擋東西，按 Enter。")
        l0, r0 = means(frames)
        self._pause(src, "站到鴨子**背後**，和牠看同一個方向，用手（或紙）整個遮住你**左手邊**那顆鏡頭。遮好按 Enter。")
        l1, r1 = means(frames)
        lr, rr = l1 / max(l0, 1e-6), r1 / max(r0, 1e-6)
        rep = {"left_ratio": round(lr, 3), "right_ratio": round(rr, 3)}
        self.report["cover_left_check"] = rep
        if rr < 0.6 and lr > 0.8:
            raise CalibAbort("遮左鏡頭時暗的是程式的右眼：可能遮錯邊，也可能是兩眼放反或畫面左右相反。先確認遮的是哪一顆；沒遮錯就跑 tools/dock_tag_scan_run.py facing 查，不能校正")
        if not (lr < 0.6 and rr > 0.8):
            raise CalibAbort(f"遮左鏡頭的檢查看不出來（左眼剩 {lr:.0%}、右眼剩 {rr:.0%} 亮度）：要整個遮住左邊那顆再試一次")
        self.say("左右眼確認過了，手拿開。")
        return rep

    def collect_self_mask(self, src, calib) -> list[list[int]]:
        from .front_obstacles import FrontObstacleDetector, HeadReading

        self._pause(src, f"第 3 段：把板子拿走、車前清空，人離開鏡頭前面。好了按 Enter，會看 {self.cfg.mask_seconds:.0f} 秒。")
        det = self.make_detector(calib) if self.make_detector else FrontObstacleDetector(calib)
        det.keep_bump_mask = True
        masks = []
        t0 = None
        for f in self._frames(src):
            h = check_head(self._status())
            if h.hard:
                raise CalibAbort(h.why)
            if not h.ok:
                continue
            t0 = f.t_capture if t0 is None else t0
            det.detect(f.left, f.right, HeadReading(h.pitch_sum_deg, at_pose=True))
            if det.last_unseen_mask is not None:
                # 自己入鏡的東西：高出地面，或太近（< 約 0.33 m）根本比對不到視差——兩種都算
                m = det.last_unseen_mask.copy()
                if det.last_bump_mask is not None:
                    m |= det.last_bump_mask
                edge = det.params.block_size // 2 + 1  # StereoBM 在最下面幾列永遠算不到：照它上面那一列
                m[-edge:] = m[-edge - 1]
                masks.append(m)
            if f.t_capture - t0 >= self.cfg.mask_seconds:
                break
        if not masks:
            raise CalibAbort("車前那 10 秒沒有一幀算得出視差（太暗？），不寫檔")
        self.report["self_mask_frames"] = len(masks)
        return self_mask_from_bumps(masks)

    # ---- 全部 ----

    def run(self, out: Path) -> Path:
        """成功回傳寫好的檔；失敗丟 `CalibAbort`，不寫檔。"""
        from .uvc import kept_alive

        look = HeadLook(self.duckd)
        src = None
        try:
            look.start()
            if not isinstance(look.last_reply, dict) or not look.last_reply.get("ok", False):
                why = (look.last_reply or {}).get("error", "duckd 連不到") if isinstance(look.last_reply, dict) else "duckd 連不到"
                raise CalibAbort(f"duckd 不接受看路請求：{why}")
            self.say("請鴨子低頭到看路姿勢……")
            h = self._wait_head()
            self.say(f"頭到位了（neck_pitch＋head_pitch 讀回 {h.pitch_sum_deg:.1f}°）。")
            try:
                src = self.open_source()
            except _camera_errors() as exc:
                raise CalibAbort(f"鏡頭開不起來：{exc}。有別的程式在用鏡頭的話先結束它再校正") from exc
            w, h_ = src.mode.eye_size if hasattr(src, "mode") else (640, 360)
            session = CalibSession((w, h_))

            self.check_left_eye(src)
            self._pause(src, "手拿開、準備好板子後按 Enter。")
            self.collect_stereo(src, session)
            with kept_alive(src):
                stereo = session.calibrate_stereo()
            T = np.array(stereo.raw.T, dtype=float)
            baseline = float(np.linalg.norm(T))
            self.report.update({"stereo_views": len(session.left), "stereo_used": stereo.used, "stereo_rejected": stereo.rejected,
                                "rms_px": round(stereo.rms_px, 4), "baseline_m": round(baseline, 5), "missed_frames": session.missed})
            self.say(f"雙目：用了 {stereo.used} 個姿勢，重投影誤差 {stereo.rms_px:.3f} px，基線 {baseline * 1000:.1f} mm。")
            if stereo.rms_px > self.cfg.max_rms_px:
                raise CalibAbort(f"重投影誤差 {stereo.rms_px:.3f} px 超過 {self.cfg.max_rms_px} px：板子不平、反光或角度不夠，重做")
            if abs(baseline - NOMINAL_BASELINE_M) > self.cfg.max_baseline_err_m:
                raise CalibAbort(f"基線 {baseline * 1000:.1f} mm 和名目 52 mm 差太多：板子一格不是 25 mm，或取幀設定不對")

            self._pause(src, "準備把板子平放到地上，好了按 Enter。")
            pitches = self.collect_ground(src, session)
            spread = max(pitches) - min(pitches)
            ref = float(np.mean(pitches))
            if spread > self.cfg.max_head_spread_deg:
                raise CalibAbort(f"量地面時頭晃了 {spread:.1f}°，重做地面這一段")
            pose, rep = session.ground_pose(stereo.raw, ref, NOMINAL_CAM_X_M, NOMINAL_CAM_Y_M)
            self.report.update({"ground": rep, "head_pitch_ref_deg": round(ref, 2), "head_spread_deg": round(spread, 2),
                                "cam_height_m": round(pose.z_m, 4), "pitch_down_deg": round(pose.pitch_down_deg, 2),
                                "roll_deg": round(pose.roll_deg, 2)})
            self.say(f"地面：鏡頭離地 {pose.z_m * 100:.1f} cm，往下 {pose.pitch_down_deg:.1f}°，側傾 {pose.roll_deg:.1f}°。")
            if rep["plane_rms_m"] > self.cfg.max_plane_rms_m:
                raise CalibAbort(f"地面平面擬合殘差 {rep['plane_rms_m'] * 1000:.1f} mm 太大：板子沒放平？重做")

            source = "checkerboard (front_calib_run)"
            mock = bool(getattr(src, "mock", False))
            calib = build_calib(session, stereo, pose, mock=mock, source=source)
            mask = self.collect_self_mask(src, calib)
            self.report["self_mask"] = mask
            calib = build_calib(session, stereo, pose, self_mask=mask, mock=mock, source=source)
        except _camera_errors() as exc:  # 眼睛沒在顯示、鏡頭掉了、被占用……照實說
            raise CalibAbort(f"鏡頭：{exc}（送出服務 front_service 在跑的話，可能是它在搶鏡頭）") from exc
        finally:
            if src is not None:
                try:
                    src.close()
                except Exception:  # noqa: BLE001
                    pass
            look.stop()
        save_calib(calib, out)
        self.say(f"完成，參數存在 {out}（只有數字，沒有影像）。")
        return out


def countdown(seconds: float, beep: Callable[[], None], sleep: Callable[[float], None]) -> None:
    """`--auto` 用：等 `seconds` 秒，最後 3 秒每秒響一聲。"""
    whole = int(seconds)
    sleep(seconds - whole)
    for left in range(whole, 0, -1):
        if left <= 3:
            beep()
        sleep(1.0)


def main(argv: list[str] | None = None) -> int:  # pragma: no cover - 要真的鏡頭與 duckd
    p = argparse.ArgumentParser(description="ADR-0029 前方障礙偵測的互動式雙目校正：只存參數 JSON")
    p.add_argument("--out", type=Path, default=Path.home() / "duck" / "d-line" / "front_stereo_calib.json")
    p.add_argument("--report", action="store_true", help="結束時把數字報告印成 JSON（沒有影像）")
    p.add_argument("--auto", type=float, default=0.0, metavar="秒",
                   help="不用按 Enter：每段之間倒數這麼多秒自動進下一段（0＝按 Enter）")
    args = p.parse_args(argv)

    import signal

    class Hangup(BaseException):
        """終端機斷線或被要求結束：照中止處理（finally 關鏡頭、送 release），不寫檔。"""

    def on_signal(signum, _frame):
        raise Hangup(signal.Signals(signum).name)

    signal.signal(signal.SIGHUP, on_signal)
    signal.signal(signal.SIGTERM, on_signal)

    from .eyes_gate import request_duckd
    from .uvc import UvcStereoSource

    def say(text: str) -> None:
        try:
            print(text, flush=True)
        except OSError:  # 終端機斷了：繼續走到收尾
            pass

    def beep() -> None:
        try:
            sys.stdout.write("\a")
            sys.stdout.flush()
        except OSError:
            pass

    def wait_enter(text: str) -> None:
        if args.auto > 0:
            say(text.replace("按 Enter", f"{args.auto:.0f} 秒後自動開始"))
            countdown(args.auto, beep, time.sleep)
        else:
            input(text + " ")

    run = CalibRun(open_source=lambda: UvcStereoSource(), duckd=lambda payload: request_duckd(payload, timeout_s=2.0),
                   say=say, wait_enter=wait_enter, beep=beep)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    try:
        run.run(args.out)
        code = 0
    except CalibAbort as exc:
        say(f"校正中止：{exc}（沒有寫任何檔）")
        code = 1
    except (KeyboardInterrupt, EOFError, Hangup):
        say("中斷（沒有寫任何檔；頭已放開）")
        code = 1
    except ValueError as exc:  # calibrate_stereo 的錯（姿勢不夠、左右放反……）
        say(f"校正失敗：{exc}（沒有寫任何檔）")
        code = 1
    if args.report:
        print(json.dumps(run.report, ensure_ascii=False))
    return code


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
