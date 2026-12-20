#!/bin/bash
# FastFlowLM XDNA2 NPU System One decision server for ROG Flow Z13 (395)
# Usage:
#   flm-decision.sh                      # default: d1-omni:2b on 127.0.0.1:52625
#   HOST=0.0.0.0 flm-decision.sh         # opt-in LAN listen
#   MODEL=d3:flash flm-decision.sh       # switch to d3:flash (9B)
set -euo pipefail
export FLM_DISABLE_UPDATE_CHECK=1
MODEL="${MODEL:-d1-omni:2b}"
HOST="${HOST:-127.0.0.1}"
PORT="${PORT:-52625}"
PMODE="${PMODE:-performance}"
FLM_BIN="${FLM_BIN:-$(command -v flm 2>/dev/null || echo /usr/bin/flm)}"
exec "$FLM_BIN" serve --decision "$MODEL" --host "$HOST" --port "$PORT" --pmode "$PMODE"
