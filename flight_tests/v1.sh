#!/usr/bin/env bash
# v1: 1.0m hover 5s, base thrust 0.28
set -euo pipefail
DIR="$(cd "$(dirname "$0")" && pwd)"
exec "$DIR/common.sh" 1.0 5 0.28 0.05
