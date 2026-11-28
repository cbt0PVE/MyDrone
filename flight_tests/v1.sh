#!/usr/bin/env bash
# v1：1.0m 悬停 5 秒；悬停基准 0.25（实测要 25% 才勉强离地）。
# 注意：hover_test 的 MAX_THRUST=0.25，0.25 已经是上限，没有额外推力余量。
set -euo pipefail
DIR="$(cd "$(dirname "$0")" && pwd)"
exec "$DIR/common.sh" 1.0 5 0.25 0.05
