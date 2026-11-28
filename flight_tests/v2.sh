#!/usr/bin/env bash
# v2：1.5m 悬停 10 秒；v1 通过后再试。
# 0.25 已到 hover_test 的 MAX_THRUST；如果 1.5m 爬不上去，先不要飞 v2。
set -euo pipefail
DIR="$(cd "$(dirname "$0")" && pwd)"
exec "$DIR/common.sh" 1.5 10 0.25 0.04
