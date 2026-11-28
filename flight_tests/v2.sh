#!/usr/bin/env bash
# v2: 1.5m hover 10s, base thrust 0.25
set -euo pipefail
DIR="$(cd "$(dirname "$0")" && pwd)"
exec "$DIR/common.sh" 1.5 10 0.25 0.04
