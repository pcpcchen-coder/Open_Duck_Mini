"""本機控制指令（在鴨子上執行）：

    python -m duckd.ctl status        # 連線、接手狀態、量測數字
    python -m duckd.ctl engage        # 接手硬體：開匯流排、頭部出力（先檢查沒有別的程式占用）
    python -m duckd.ctl release       # 頭回到接手時的位置、停放：扭力保持，duckd 繼續監看電壓溫度，閒置 10 分鐘後自己放鬆
    python -m duckd.ctl rest          # 頭慢慢放到休息姿勢、關扭力、放開匯流排（之後舵機控制台才能用匯流排）
    python -m duckd.ctl estop         # 緊急停止（頭部關扭力並鎖住）
    python -m duckd.ctl clear-estop   # 解除緊急停止（只有本機能做；之後要 release 再 engage）
    python -m duckd.ctl look --head-pitch 10 --hold 3   # 頭轉到指定角度（度）停 3 秒；要先接手，照樣夾限、限速
    python -m duckd.ctl eyes-reinit   # 眼睛螢幕黑掉（背光亮著）時：拉 RES、重新初始化、整幀重畫；不碰舵機
                                      # --soft：不拉 RES（不會黑一下）
    python -m duckd.ctl light-on      # 開鴨子燈（duckd 要用 --light gpio 啟動；**沒有實機驗證**）。ok 只代表 GPIO 回讀正確
    python -m duckd.ctl light-off     # 關鴨子燈
    python -m duckd.ctl light-status  # 只看狀態

腿（duckd 要用 --legs 啟動；ADR-0020 草案，**沒有實機驗證**，每次都要有人在旁邊扶著）：

    python -m duckd.ctl engage-legs           # 接手腿：沒出力的腿先寫目前位置再開扭力
    python -m duckd.ctl posture crouch        # 原地蹲低（預設 3 秒，--duration 3～10）
    python -m duckd.ctl posture stand         # 起立；收手後回站姿至少 6 秒
    python -m duckd.ctl posture-stop          # 停在目前位置（不放鬆）

走路（ADR-0022；草案，**沒有實機驗證**；照 docs/walk-test-plan.md，人在旁邊）：

    python -m duckd.ctl walk-start [--suspended]      # 頭回正 → 放開匯流排 → 啟動步態 host（暫停中）
    python -m duckd.ctl walk-resume                   # 解除暫停（原地踏步）
    python -m duckd.ctl walk-cmd --vx 0.1 --duration 2   # 一筆走路意圖（ttl 最多 3 s；夾限在步態 host）
    python -m duckd.ctl walk-pause                    # 停下、暫停
    python -m duckd.ctl walk-stop                     # 結束走路 → duckd 收回匯流排、重新接手
    python -m duckd.ctl walk-status
    python -m duckd.ctl walk-recover                  # 交接停在 failed 時（人處理過之後）：收回匯流排、重新接手

履帶（拆腿版，duckd 要 `--body-profile legless`（或設定檔）加 `--tracks`；**只有單元測試＋模擬匯流排**，人在旁邊、手邊能切舵機電源）：

    python -m duckd.ctl drive-start                       # 確認 ID 40、41 是輪模式 → 速度 0 → 開扭力（讀回）
    python -m duckd.ctl drive-cmd --vx 0.05 --duration 2  # 一筆速度（vx m/s、yaw rad/s；vy 不支援；最多 3 s）
    python -m duckd.ctl drive-stop                        # 照減速斜坡停下、關扭力
    python -m duckd.ctl drive-status                      # 狀態、停車原因、里程、航向（heading、applied、turn）
    python -m duckd.ctl drive-turn --deg 90               # 轉到角度（陀螺儀回饋；正值左轉；每 0.15 s 心跳，Ctrl-C 停）
    python -m duckd.ctl imu-status                        # BNO055 讀值（duckd 持有；euler、accel、gyro、校正、溫度）
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .localctl import request


def turn_loop(args) -> int:
    """drive-turn：每 0.15 s 送一次心跳直到轉完（結果 reached／cancelled／…）；Ctrl-C 送 drive-stop。"""
    import time  # noqa: PLC0415
    import uuid  # noqa: PLC0415

    turn_id = f"ctl-{uuid.uuid4().hex[:8]}"
    fields = {"deg": args.deg, "turn_id": turn_id, "duration": 0.5, "source": "operator"}
    if args.max_yaw is not None:
        fields["max_yaw"] = args.max_yaw
    reply = {}
    try:
        while True:
            reply = request("drive-turn", args.socket, **fields)
            turn = reply.get("turn") or {}
            if not reply.get("ok") or not turn.get("active", False):
                break
            print(f"已轉 {turn.get('turned_deg')}°／目標 {turn.get('target_deg')}°", file=sys.stderr)
            time.sleep(0.15)
    except KeyboardInterrupt:
        reply = request("drive-stop", args.socket, source="operator")
        print("中斷：已送 drive-stop", file=sys.stderr)
    except OSError as exc:
        print(f"連不到 duckd（服務有在跑嗎？）：{exc}", file=sys.stderr)
        return 2
    print(json.dumps(reply, ensure_ascii=False, indent=1))
    turn = reply.get("turn") or {}
    return 0 if reply.get("ok") and turn.get("result") == "reached" else 1


def main() -> int:
    p = argparse.ArgumentParser(description="duckd 本機控制")
    p.add_argument(
        "cmd",
        choices=["status", "engage", "release", "estop", "clear-estop", "reset-fallen", "engage-legs", "posture", "posture-stop",
                 "look", "rise", "head-look", "eyes-reinit", "rest", "light-on", "light-off", "light-status",
                 "projector-test", "projector-off", "projector-ir-power", "projector-status",
                 "walk-start", "walk-cmd", "walk-resume", "walk-pause", "walk-stop", "walk-status", "walk-hold", "walk-release", "walk-recover",
                 "drive-start", "drive-cmd", "drive-stop", "drive-status", "drive-turn", "imu-status", "expressions"],
    )
    p.add_argument("target", nargs="?", choices=["crouch", "stand"], help="posture 的目標")
    p.add_argument("--duration", type=float, default=None, help="posture 走完整條路徑的秒數（3～10）")
    for j in ("neck_pitch", "head_pitch", "head_yaw", "head_roll"):
        p.add_argument("--" + j.replace("_", "-"), type=float, default=None, help=f"look：{j}（度）")
    p.add_argument("--hold", type=float, default=3.0, help="look：到位後停留秒數（0.5～30）")
    p.add_argument("--release", action="store_true", help="head-look：立刻放開看路請求")
    pose = p.add_mutually_exclusive_group()
    pose.add_argument("--look-up", action="store_true", help="head-look --release：抬到任務中抬頭看的固定姿勢，不是對話姿勢")
    pose.add_argument("--dock-look", action="store_true", help="head-look --release：到座前對位看矮標籤的固定姿勢")
    p.add_argument("--no-rise", action="store_true", help="head-look --release：放開後不抬回對話姿勢")
    p.add_argument("--ttl", type=float, default=1.0, help="head-look：請求有效秒數（≤1）")
    p.add_argument("--auto", action="store_true", help="rise：頭沒出力時照「對話時讓頭出力」的方式自動接手")
    p.add_argument("--rise-hold", type=float, default=None, help="rise：停留期限（秒，≤60；再送一次＝續約）；不給＝沒有期限")
    p.add_argument("--soft", action="store_true", help="eyes-reinit 不拉 RES（不會黑一下；控制器真的被重置時可能不夠）")
    p.add_argument("--suspended", action="store_true", help="walk-start：鴨子架高（腳不著地），不檢查站姿")
    p.add_argument("--fake", action="store_true", help="walk-start：步態 host 用假硬體（不碰舵機），只驗證交接")
    p.add_argument("--tilt-stop-deg", type=float, default=None, help="walk-start：相對傾角停止門檻（5～15°，預設 15；頭比估計重 100 g 以上用 10）")
    for k, h in (("--vx", "walk-cmd：前後 m/s"), ("--vy", "walk-cmd：左右 m/s"), ("--yaw", "walk-cmd：轉向 rad/s")):
        p.add_argument(k, type=float, default=0.0, help=h)
    p.add_argument("--deg", type=float, default=None, help="drive-turn：轉到幾度（相對現在的航向，正值左轉，|deg| ≤ 720）")
    p.add_argument("--max-yaw", type=float, default=None, help="drive-turn：最大轉速 rad/s（不給用預設）")
    p.add_argument("--socket", type=Path, default=None)
    args = p.parse_args()
    fields, cmd = {}, args.cmd
    if args.cmd.startswith("light-"):
        cmd = "light"
        if args.cmd != "light-status":
            fields["on"] = args.cmd == "light-on"
    elif args.cmd.startswith("projector-"):
        cmd = "projector"
        if args.cmd != "projector-status":
            fields["action"] = args.cmd.removeprefix("projector-")
    elif args.cmd == "posture":
        if args.target is None:
            p.error("posture 要給 crouch 或 stand")
        fields["target"] = args.target
        if args.duration is not None:
            fields["duration_s"] = args.duration
    elif args.cmd == "look":
        fields["targets_deg"] = {j: v for j in ("neck_pitch", "head_pitch", "head_yaw", "head_roll")
                                 if (v := getattr(args, j)) is not None}
        if not fields["targets_deg"]:
            p.error("look 至少要給一個角度，例如 --head-pitch 10")
        fields["hold_s"] = args.hold
    elif args.cmd == "head-look":
        fields.update(source="mission", ttl_s=args.ttl)
        if args.release:
            fields.update(release=True, rise=not args.no_rise)
            if args.look_up:
                fields["pose"] = "look_up"
            elif args.dock_look:
                fields["pose"] = "dock_look"
    elif args.cmd == "rise":
        if args.auto:
            fields["auto"] = True
        if args.rise_hold is not None:
            fields["hold_s"] = args.rise_hold
    elif args.cmd == "walk-start":
        fields["suspended"] = args.suspended
        fields["fake"] = args.fake
        if args.tilt_stop_deg is not None:
            fields["tilt_stop_deg"] = args.tilt_stop_deg
    elif args.cmd == "walk-hold":
        fields.update(vx=args.vx, vy=args.vy, yaw=args.yaw)
    elif args.cmd == "walk-cmd":
        fields.update(vx=args.vx, vy=args.vy, yaw=args.yaw, duration_s=args.duration if args.duration is not None else 1.0)
    elif args.cmd == "drive-cmd":
        fields.update(vx=args.vx, vy=args.vy, yaw=args.yaw, duration=args.duration if args.duration is not None else 1.0)
    elif args.cmd == "drive-turn":
        if args.deg is None:
            p.error("drive-turn 要給 --deg")
        return turn_loop(args)
    elif args.cmd == "eyes-reinit":
        fields["hard"] = not args.soft
    if args.cmd != "posture" and args.target is not None:
        p.error(f"{args.cmd} 不接受 {args.target}")
    try:
        reply = request(cmd, args.socket, **fields)
    except OSError as exc:
        print(f"連不到 duckd（服務有在跑嗎？）：{exc}", file=sys.stderr)
        return 2
    print(json.dumps(reply, ensure_ascii=False, indent=1))
    return 0 if reply.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
