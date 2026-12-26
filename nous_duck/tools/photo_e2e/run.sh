#!/usr/bin/env bash
# 用法：AIOS=<AIOS checkout>/prototype/ambient-shell PY_DUCKD=<python> PY_CAM=<python> ./run.sh
# 四組同時跑，約半分鐘。結果與兩端的 log 放在 $SCR（預設是新的暫存資料夾）。
set -u
here="$(cd "$(dirname "$0")" && pwd)"
: "${AIOS:?要給 AIOS 的 prototype/ambient-shell}" "${PY_DUCKD:?}" "${PY_CAM:?}"
export AIOS PY_DUCKD PY_CAM ROBOT="$here/../../robot" SCR="${SCR:-$(mktemp -d)}"
pids=()
for g in a b c d; do GROUP=$g "$AIOS/node_modules/.bin/tsx" "$here/e2e.ts" > "$SCR/out-$g.txt" 2>&1 & pids+=($!); done
bad=0
for p in "${pids[@]}"; do wait "$p" || bad=1; done
cat "$SCR"/out-?.txt
echo "紀錄：$SCR"
exit $bad
