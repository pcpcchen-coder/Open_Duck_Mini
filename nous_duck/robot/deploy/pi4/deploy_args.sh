#!/bin/bash
# deploy_duckd.sh／deploy_console.sh 共用：依機體設定決定履帶相關參數（2026-12-19）。
# 只決定字串、不連 Pi，方便 test_deploy_args.sh 用假的輸入測（雙足行為不能變）。
#
# 規則：
# - duckd：有設 DUCKD_EXTRA_ARGS（即使是空字串）就照它；沒設時，拆腿版加 --tracks，雙足不加。
# - 控制台：CONSOLE_TRACKS_VIA_DUCKD=1 加 --tracks-via-duckd、=0 不加；沒設時，拆腿版加，雙足不加。
#
# 注意：經 duckd 開車在 J1（track_core 航向回饋）與 duckd 持有 BNO055 那批合併前**沒有航向回饋**；
# 使用者 12-19 的決定是移動一律參考 BNO055，所以那之前不建議用它開車（只是預設路徑先切過去）。

# $1 = legless（1／0）。輸出 duckd 的額外參數。
duckd_extra_args() {
  if [ -n "${DUCKD_EXTRA_ARGS+set}" ]; then
    printf '%s' "$DUCKD_EXTRA_ARGS"
  elif [ "$1" = 1 ]; then
    printf '%s' "--tracks"
  fi
}

# $1 = legless（1／0）。輸出控制台的履帶參數（前面帶空白，直接接在 ExecStart 後面）。
console_tracks_arg() {
  case "${CONSOLE_TRACKS_VIA_DUCKD:-}" in
    1) printf '%s' " --tracks-via-duckd" ;;
    0) ;;
    "") [ "$1" = 1 ] && printf '%s' " --tracks-via-duckd" ;;
    *) echo "CONSOLE_TRACKS_VIA_DUCKD 只能是 0 或 1（現在是 ${CONSOLE_TRACKS_VIA_DUCKD}）" >&2; return 1 ;;
  esac
  return 0
}

# Pi 上的機體設定是不是拆腿版（$1 = host）。讀不到檔案＝雙足（和 duckd、控制台的預設一樣）。
pi_is_legless() {
  if ssh "$1" 'grep -qs "\"legless\"" ~/duck/body_profile.json'; then echo 1; else echo 0; fi
}

# 拆腿版：檢查 IMU 校正檔（陀螺儀比例係數），只提醒、不寫檔（$1 = host）。
check_imu_calibration() {
  if ssh "$1" 'test -f ~/duck/imu_calibration.json'; then
    echo "IMU 校正檔：~/duck/imu_calibration.json 已存在（沒有動它）"
  else
    echo "⚠ Pi 上沒有 ~/duck/imu_calibration.json：陀螺儀比例係數用 1.0（未校正），轉角可能差幾 %（12-19 實測約 0.972）。"
    echo "  這支腳本不會自己寫。要寫：在地上跑台架工具 gyro-scale（加 --write --source …，輸入 yes 才寫；見 nous_duck/robot/tracks/README.md）。"
  fi
}
