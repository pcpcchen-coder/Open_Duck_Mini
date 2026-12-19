#!/bin/bash
# deploy_args.sh 的測試（不連 Pi）：bash nous_duck/robot/deploy/pi4/test_deploy_args.sh
set -u
. "$(dirname "$0")/deploy_args.sh"
fail=0
check() {  # 名稱 期望 實際
  if [ "$2" = "$3" ]; then echo "ok   $1"; else echo "FAIL $1：期望 [$2]，實際 [$3]"; fail=1; fi
}
# 雙足：行為和以前一樣（沒設變數就什麼都不加）
check "雙足 duckd 預設"   ""                    "$(unset DUCKD_EXTRA_ARGS; duckd_extra_args 0)"
check "雙足 控制台 預設"  ""                    "$(unset CONSOLE_TRACKS_VIA_DUCKD; console_tracks_arg 0)"
check "雙足 duckd 覆寫"   "--foo"               "$(DUCKD_EXTRA_ARGS=--foo duckd_extra_args 0)"
check "雙足 控制台 =1"    " --tracks-via-duckd" "$(CONSOLE_TRACKS_VIA_DUCKD=1 console_tracks_arg 0)"
# 拆腿版：預設經 duckd
check "拆腿 duckd 預設"   "--tracks"            "$(unset DUCKD_EXTRA_ARGS; duckd_extra_args 1)"
check "拆腿 控制台 預設"  " --tracks-via-duckd" "$(unset CONSOLE_TRACKS_VIA_DUCKD; console_tracks_arg 1)"
check "拆腿 duckd 設空字串＝不加" ""            "$(DUCKD_EXTRA_ARGS= duckd_extra_args 1)"
check "拆腿 duckd 覆寫"   "--tracks --x"        "$(DUCKD_EXTRA_ARGS='--tracks --x' duckd_extra_args 1)"
check "拆腿 控制台 =0"    ""                    "$(CONSOLE_TRACKS_VIA_DUCKD=0 console_tracks_arg 1)"
CONSOLE_TRACKS_VIA_DUCKD=yes console_tracks_arg 1 >/dev/null 2>&1; check "不合法的值拒絕" "1" "$?"
exit $fail
