#!/bin/bash
# Z13 System-1 (NPU Jev :52625) x System-2 (Qwen4 :8080 + Muse Glimmer 1.5 :8081) Router Gateway
set -euo pipefail

SCRIPT_DIR=$(cd -- "$(dirname -- "$(readlink -f -- "$0")")" && pwd)
XDG_CFG="${XDG_CONFIG_HOME:-$HOME/.config}/z13-router/router.env"
if [ -n "${Z13_ENV_FILE:-}" ]; then
  ENV_FILE="$Z13_ENV_FILE"
elif [ -f "$SCRIPT_DIR/z13-router.env" ]; then
  ENV_FILE="$SCRIPT_DIR/z13-router.env"
elif [ -f "$XDG_CFG" ]; then
  ENV_FILE="$XDG_CFG"
else
  ENV_FILE="$HOME/gufo-ops/z13-router.env"
fi

if [ -f "$ENV_FILE" ]; then
  # Parse KEY=VAL safely without executing shell syntax; caller env overrides file, later file lines override earlier ones.
  declare -A _CALLER_SET=()
  while IFS= read -r _ek; do
    [[ "$_ek" =~ ^[A-Za-z_][A-Za-z0-9_]*$ ]] || continue
    [ -n "${!_ek:-}" ] && _CALLER_SET["$_ek"]=1
  done < <(compgen -e)
  while IFS= read -r raw_line || [ -n "$raw_line" ]; do
    line="${raw_line#"${raw_line%%[![:space:]]*}"}"
    [ -z "$line" ] && continue
    case "$line" in \#*) continue ;; esac
    case "$line" in
      export\ *|export$'\t'*)
        line="${line#export}"
        line="${line#"${line%%[![:space:]]*}"}"
        ;;
    esac
    case "$line" in
      *=*)
        k="${line%%=*}"
        v="${line#*=}"
        k="${k%"${k##*[![:space:]]}"}"
        [[ "$k" =~ ^[A-Za-z_][A-Za-z0-9_]*$ ]] || continue
        v="${v#"${v%%[![:space:]]*}"}"
        v="${v%"${v##*[![:space:]]}"}"
        if [[ "$v" == \"* ]]; then
          v="${v#\"}"
          v="${v%%\"*}"
        elif [[ "$v" == \'* ]]; then
          v="${v#\'}"
          v="${v%%\'*}"
        else
          # Strip unquoted inline comments (e.g. Z13_PORT=8082 # comment)
          v="${v%%[[:space:]]#*}"
          v="${v%"${v##*[![:space:]]}"}"
        fi
        if [ -z "${_CALLER_SET[$k]:-}" ]; then
          export "$k=$v"
        fi
        ;;
    esac
  done < "$ENV_FILE"
  unset _CALLER_SET _ek _ev
fi

export Z13_ENV_FILE="$ENV_FILE"
export Z13_HOST="${Z13_HOST:-127.0.0.1}"
export Z13_PORT="${Z13_PORT:-8082}"
export Z13_JEV_URL="${Z13_JEV_URL:-http://127.0.0.1:52625/v1/systemone}"
export Z13_QWEN4_URL="${Z13_QWEN4_URL:-http://127.0.0.1:8080}"
export Z13_MUSE_URL="${Z13_MUSE_URL:-http://127.0.0.1:8081}"
export Z13_SHADOW_WARMUP="${Z13_SHADOW_WARMUP:-1}"
export Z13_BLOCK_DESTRUCTIVE="${Z13_BLOCK_DESTRUCTIVE:-0}"
export Z13_WARMUP_MIN_CHARS="${Z13_WARMUP_MIN_CHARS:-1200}"
export Z13_WARMUP_MAX_CHARS="${Z13_WARMUP_MAX_CHARS:-32000}"
export Z13_WARMUP_DELAY_S="${Z13_WARMUP_DELAY_S:-1.0}"
export Z13_WARMUP_EFFORT="${Z13_WARMUP_EFFORT:-medium}"
export Z13_AFFINITY_MIN_CHARS="${Z13_AFFINITY_MIN_CHARS:-3000}"
export Z13_MUSE_CONF_THRESHOLD="${Z13_MUSE_CONF_THRESHOLD:-0.50}"
export Z13_ROUTE_NSFW_TO_MUSE="${Z13_ROUTE_NSFW_TO_MUSE:-0}"
export Z13_NSFW_THRESHOLD="${Z13_NSFW_THRESHOLD:-0.65}"

PYTHON_BIN="${PYTHON_BIN:-python3}"
exec "$PYTHON_BIN" -u "$SCRIPT_DIR/z13-router.py"
