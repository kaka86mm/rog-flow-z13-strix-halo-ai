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
if [ -z "${FLM_BIN:-}" ]; then
  FLM_BIN=$(command -v flm 2>/dev/null || true)
  if [ -z "$FLM_BIN" ] && [ -x "$HOME/.local/bin/flm" ]; then
    FLM_BIN="$HOME/.local/bin/flm"
  elif [ -z "$FLM_BIN" ]; then
    FLM_BIN="/usr/bin/flm"
  fi
fi
if [ ! -x "$FLM_BIN" ]; then
  echo "ERROR: FastFlowLM binary not found at $FLM_BIN (install FastFlowLM or set FLM_BIN=)." >&2
  exit 1
fi
exec "$FLM_BIN" serve --decision "$MODEL" --host "$HOST" --port "$PORT" --pmode "$PMODE"
