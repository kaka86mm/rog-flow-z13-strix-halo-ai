#!/bin/bash
# Optimized gufo Qwen4-35B-A3B (UD-Q4_K_XL + DFlash2 + mmproj) deployment for ROG Flow Z13 (Strix Halo 128G)
# Keeps container name "gufo-flashnext" for full compatibility with llm-sleep-guard and command-center.
# Usage:
#   gufo-qwen4.sh                  # default: Qwen4-35B-A3B UD-Q4_K_XL + DFlash2
#   SPEC=mtp gufo-qwen4.sh         # use built-in MTP self-drafting
#   SPEC=off gufo-qwen4.sh         # autoregressive only
#   SESSIONS=2 gufo-qwen4.sh       # override concurrency
set -euo pipefail

CONTAINER="${CONTAINER:-gufo-flashnext}"
IMAGE="${IMAGE:-ghcr.io/gufo-org/toolboxes/gufo-runtime:latest}"
PORT="${PORT:-8080}"
BIND_ADDR="${BIND_ADDR:-127.0.0.1}"
THINK="${THINK:-off}"
SPEC="${SPEC:-dflash2}"
SESSIONS="${SESSIONS:-3}"
CONTEXT="${CONTEXT:-262144}"
CACHE_DIR="${CACHE_DIR:-$HOME/gufo-cache-qwen4}"
RAM_CACHE_BYTES="${RAM_CACHE_BYTES:-21474836480}"
RAM_RESERVE_BYTES="${RAM_RESERVE_BYTES:-17179869184}"
DISK_CACHE_BYTES="${DISK_CACHE_BYTES:-68719476736}"
MODELS_DIR="${MODELS_DIR:-$HOME/models/gufo-models}"
MODEL_SUBDIR="${MODEL_SUBDIR:-qwen4-35b-a3b-q4}"
MODEL_FILE="${MODEL_FILE:-}"
if [ -z "$MODEL_FILE" ]; then
  if [ -f "$MODELS_DIR/$MODEL_SUBDIR/UD-Q4_K_XL/Qwen4-35B-A3B-UD-Q4_K_XL-00001-of-00002.gguf" ]; then
    MODEL_FILE="UD-Q4_K_XL/Qwen4-35B-A3B-UD-Q4_K_XL-00001-of-00002.gguf"
  elif [ -f "$MODELS_DIR/$MODEL_SUBDIR/Qwen4-35B-A3B-UD-Q4_K_XL-00001-of-00002.gguf" ]; then
    MODEL_FILE="Qwen4-35B-A3B-UD-Q4_K_XL-00001-of-00002.gguf"
  else
    MODEL_FILE="UD-Q4_K_XL/Qwen4-35B-A3B-UD-Q4_K_XL-00001-of-00002.gguf"
  fi
fi
MMPROJ_FILE="${MMPROJ_FILE:-mmproj-BF16.gguf}"
DFLASH_FILE="${DFLASH_FILE:-Qwen4-35B-A3B-DFlash2-Q4_K_M.gguf}"
SERVED_MODEL="${SERVED_MODEL:-qwen4-35b-a3b}"

if [ ! -f "$MODELS_DIR/$MODEL_SUBDIR/$MODEL_FILE" ]; then
  echo "ERROR: Model file not found: $MODELS_DIR/$MODEL_SUBDIR/$MODEL_FILE" >&2
  echo "       Override MODELS_DIR / MODEL_SUBDIR / MODEL_FILE if your GGUF lives elsewhere." >&2
  exit 1
fi
MMPROJ_ARGS=()
if [ -n "$MMPROJ_FILE" ] && [ -f "$MODELS_DIR/$MODEL_SUBDIR/$MMPROJ_FILE" ]; then
  MMPROJ_ARGS=(--mmproj "/models/$MODEL_SUBDIR/$MMPROJ_FILE")
elif [ -n "$MMPROJ_FILE" ]; then
  echo "WARNING: Vision projector not found ($MODELS_DIR/$MODEL_SUBDIR/$MMPROJ_FILE); starting text-only." >&2
fi

if [ ! -e /dev/kfd ]; then
  echo "ERROR: /dev/kfd not found — ROCm KFD driver is not loaded on this host." >&2
  exit 1
fi
RENDER_GID=$(stat -c %g /dev/kfd)
VIDEO_GID=$(stat -c %g /dev/dri/card0 2>/dev/null || stat -c %g /dev/dri/card1 2>/dev/null || getent group video | cut -d: -f3 || stat -c %g /dev/dri/renderD128 2>/dev/null || true)

mkdir -p "$CACHE_DIR"
chown "$(id -u):$(id -g)" "$CACHE_DIR" 2>/dev/null || true

EXTRA_DEVICES=()
if [ -e /dev/accel/accel0 ]; then
  EXTRA_DEVICES+=(--device /dev/accel/accel0)
fi

SPEC_ARGS=()
EFFECTIVE_SPEC="$SPEC"
case "$SPEC" in
  dflash2)
    if [ -f "$MODELS_DIR/$MODEL_SUBDIR/$DFLASH_FILE" ]; then
      SPEC_ARGS=(--speculative dflash2 --dflash-model "/models/$MODEL_SUBDIR/$DFLASH_FILE")
    else
      echo "WARNING: DFlash2 drafter not found ($MODELS_DIR/$MODEL_SUBDIR/$DFLASH_FILE); falling back to SPEC=off." >&2
      EFFECTIVE_SPEC="off"
      SPEC_ARGS=(--speculative off)
    fi
    ;;
  mtp)
    SPEC_ARGS=(--speculative mtp)
    ;;
  off)
    SPEC_ARGS=(--speculative off)
    ;;
  *)
    echo "ERROR: Invalid SPEC='$SPEC' (expected: dflash2, mtp, or off)." >&2
    exit 1
    ;;
esac

if docker inspect "$CONTAINER" >/dev/null 2>&1; then
  docker stop -t 60 "$CONTAINER" >/dev/null 2>&1 || true
  docker rm "$CONTAINER" >/dev/null 2>&1 || true
fi

EXTRA_GROUPS=(--group-add "$RENDER_GID")
if [ -n "$VIDEO_GID" ]; then
  EXTRA_GROUPS+=(--group-add "$VIDEO_GID")
fi

docker run -d --name "$CONTAINER" \
  --restart unless-stopped \
  --ipc host \
  --user "$(id -u):$(id -g)" \
  -e HOME=/tmp \
  -e XDG_CACHE_HOME=/cache/.xdg-cache \
  -e GPU_MAX_HW_QUEUES=1 \
  -e GUFO_MODELS_DIR=/models \
  --device /dev/kfd --device /dev/dri "${EXTRA_DEVICES[@]}" \
  "${EXTRA_GROUPS[@]}" \
  --ulimit memlock=-1 \
  -p "${BIND_ADDR}:${PORT}:8080" \
  -v "${MODELS_DIR}:/models:ro" \
  -v "${CACHE_DIR}:/cache" \
  "$IMAGE" \
  gufo serve --host 0.0.0.0 --port 8080 --max-request-bytes 67108864 llm \
  --model "/models/$MODEL_SUBDIR/$MODEL_FILE" \
  "${MMPROJ_ARGS[@]}" \
  --think "$THINK" \
  "${SPEC_ARGS[@]}" \
  --sessions "$SESSIONS" --context "$CONTEXT" \
  --served-model-name "$SERVED_MODEL" \
  --stall-timeout-ms 120000 \
  --cache-ram-bytes "$RAM_CACHE_BYTES" \
  --cache-ram-reserve-bytes "$RAM_RESERVE_BYTES" \
  --cache-disk /cache --cache-disk-bytes "$DISK_CACHE_BYTES" --cache-disk-max-age 14d

echo "Started $CONTAINER ($SERVED_MODEL, spec=$EFFECTIVE_SPEC, port=$PORT)"
