#!/usr/bin/env bash
# v1: 0.8m hover 5s, base thrust 0.28
set -euo pipefail
DIR="$(cd "$(dirname "$0")" && pwd)"
exec "$DIR/common.sh" 0.8 5 0.28 0.05
