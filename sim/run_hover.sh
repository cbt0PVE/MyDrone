#!/usr/bin/env bash
# 在 WSL 里起 PX4 SITL，跑新的纯代码起飞/定高/降落基线。
# 用法：bash sim/run_hover.sh [--alt 0.8] [--hold 5]
set -uo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PX4_DIR="${PX4_DIR:-$HOME/src/PX4-Autopilot}"
WORLD="${PX4_GZ_WORLD:-default}"
LOG="${SITL_LOG:-/tmp/sitl_hover.log}"
READY_TIMEOUT="${READY_TIMEOUT:-90}"
SITL_PGID=""

cleanup() {
  if [ -n "$SITL_PGID" ]; then
    kill -TERM -"$SITL_PGID" 2>/dev/null
    for _ in $(seq 10); do
      kill -0 -"$SITL_PGID" 2>/dev/null || break
      sleep 0.5
    done
    kill -KILL -"$SITL_PGID" 2>/dev/null
  fi
  sleep 1
}
trap cleanup EXIT

if [ ! -d "$PX4_DIR" ]; then
  echo "[sim] 找不到 PX4：$PX4_DIR"
  exit 1
fi

: > "$LOG"
cd "$PX4_DIR" || exit 1
export PX4_GZ_WORLD="$WORLD"
export HEADLESS=1
setsid make px4_sitl gz_x500 </dev/null >>"$LOG" 2>&1 &
SITL_PGID=$!
echo "[sim] SITL 启动中（world=$WORLD，日志 $LOG）"

ready=0
for i in $(seq "$READY_TIMEOUT"); do
  if gz service -i --service "/world/$WORLD/scene/info" 2>&1 | grep -q "Service providers"; then
    echo "[sim] 世界就绪（${i}s）"
    ready=1
    break
  fi
  sleep 1
done
if [ "$ready" != 1 ]; then
  echo "[sim] 世界未就绪，日志尾部："
  tr -d '\r' < "$LOG" | grep -av '^pxh>' | tail -20
  exit 1
fi
sleep 3

cd "$REPO" || exit 1
python3 takeoff_hover_land.py --port udp://:14540 --alt "${ALT:-0.8}" --hold "${HOLD:-5}"
