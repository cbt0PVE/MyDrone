#!/usr/bin/env bash
# v1: 0.8m hover 5s, base 0.25, kp 0.05, ki 0.01
set -euo pipefail
DIR="$(cd "$(dirname "$0")" && pwd)"
exec "$DIR/common.sh" 0.8 5 0.25 0.05
