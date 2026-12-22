#!/bin/bash
# Meta Muse Glimmer 1.5 (30B Native Meta INT4 Safetensors / GGUF W4A8 FQ4 + Prompt Lookup + 15-Node Branching Tree DFlash-2 + ViT-G/14 Vision, full 1M context)
# Powered by libosmos v0.33.0 (native C + gfx1151 HIP kernels, zero Python runtime).
# Runs on port 8081 without touching gufo-flashnext on port 8080.
set -euo pipefail

SCRIPT_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
OSMOS_DIR="${OSMOS_DIR:-$SCRIPT_DIR/libosmos/osmos-0.33.0}"
# Auto-prefer native Meta INT4 safetensors pack when present; falls back to GGUF pack (override via CONFIG= in osmos-muse.env).
if [ -z "${CONFIG:-}" ]; then
  if [ -f "$HOME/models/muse-glimmer-1.5-int4/osmos.json" ]; then
    CONFIG="$HOME/models/muse-glimmer-1.5-int4/osmos.json"
  else
    CONFIG="$HOME/models/muse-glimmer-1.5-osmos/osmos.json"
  fi
fi
HOST="${HOST:-127.0.0.1}"
PORT="${PORT:-8081}"
CTX="${CTX:-1m}"

export GPU_MAX_HW_QUEUES="${GPU_MAX_HW_QUEUES:-1}"
export OSMOS_MG_FAST_PREFILL="${OSMOS_MG_FAST_PREFILL:-1}"
export OSMOS_SAMPLE_DESC_CDF="${OSMOS_SAMPLE_DESC_CDF:-1}"

exec "$OSMOS_DIR/bin/osmos-api" \
  --config "$CONFIG" \
  --engine "$OSMOS_DIR/bin/osmos-serve" \
  --host "$HOST" \
  --port "$PORT" \
  --ctx "$CTX"
