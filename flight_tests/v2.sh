#!/usr/bin/env bash
# v2: 1.5m hover 10s, base 0.21, kp 0.04, ki 0.01, 2.5s ramp
set -euo pipefail
DIR="$(cd "$(dirname "$0")" && pwd)"
exec "$DIR/common.sh" 1.5 10 0.21 0.04
