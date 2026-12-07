#!/usr/bin/env bash
# v1: 0.8m hover 5s, base 0.21, kp 0.05, ki 0.01, 2.5s ramp
set -euo pipefail
DIR="$(cd "$(dirname "$0")" && pwd)"
exec "$DIR/common.sh" 0.8 5 0.21 0.05
