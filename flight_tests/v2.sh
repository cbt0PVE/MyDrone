#!/usr/bin/env bash
# v2: 1.5m hover 10s, base 0.23, kp 0.04, ki 0.01
set -euo pipefail
DIR="$(cd "$(dirname "$0")" && pwd)"
exec "$DIR/common.sh" 1.5 10 0.23 0.04
