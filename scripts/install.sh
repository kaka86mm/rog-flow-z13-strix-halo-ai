#!/usr/bin/env bash
# Modular installer for rog-flow-z13-strix-halo-ai
# Usage:
#   ./scripts/install.sh --system      # Install Z13 kernel/modprobe/udev/sysctl/sleep hooks (requires sudo)
#   ./scripts/install.sh --services    # Install router, service scripts & systemd --user units
#   ./scripts/install.sh --dashboard   # Install Strix Halo Command Center v8.8.2 tray app
#   ./scripts/install.sh --all         # Install everything above
set -euo pipefail

REPO_ROOT=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
OPS_DIR="${OPS_DIR:-$HOME/gufo-ops}"
CC_DIR="${CC_DIR:-$HOME/command-center}"
LOCAL_BIN="${LOCAL_BIN:-$HOME/.local/bin}"
USER_SYSTEMD="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"

DO_SYSTEM=0
DO_SERVICES=0
DO_DASHBOARD=0

usage() {
  cat <<'EOF'
Usage: ./scripts/install.sh [--system] [--services] [--dashboard] [--all]

Options:
  --system      Install /etc/modprobe.d/amdgpu.conf, /etc/sysctl.d/99-z13-memory.conf,
                /etc/udev/rules.d/90-z13-wakeup.rules, /etc/systemd/sleep.conf.d/99-z13.conf,
                /usr/local/sbin/{gz302-reset,llm-sleep-guard}, and sleep systemd units (sudo).
  --services    Install z13-router, AI launch scripts, pwrcfg, z13-refresh-switcher,
                and systemd --user units (flm-decision, osmos-muse-glimmer, z13-router, z13-refresh).
  --dashboard   Install Strix Halo Command Center v8.8.2 to ~/command-center & desktop autostart.
  --all         Run --system, --services, and --dashboard.
EOF
}

if [[ $# -eq 0 ]]; then
  usage
  exit 1
fi

for arg in "$@"; do
  case "$arg" in
    --system)    DO_SYSTEM=1 ;;
    --services)  DO_SERVICES=1 ;;
    --dashboard) DO_DASHBOARD=1 ;;
    --all)       DO_SYSTEM=1; DO_SERVICES=1; DO_DASHBOARD=1 ;;
    -h|--help)   usage; exit 0 ;;
    *)           echo "Unknown option: $arg" >&2; usage; exit 1 ;;
  esac
done

install_system() {
  echo "==> Installing ROG Flow Z13 system optimizations (sudo)..."
  sudo install -Dm644 "$REPO_ROOT/system/etc/modprobe.d/amdgpu.conf" /etc/modprobe.d/amdgpu.conf
  sudo install -Dm644 "$REPO_ROOT/system/etc/sysctl.d/99-z13-memory.conf" /etc/sysctl.d/99-z13-memory.conf
  sudo install -Dm644 "$REPO_ROOT/system/etc/udev/rules.d/90-z13-wakeup.rules" /etc/udev/rules.d/90-z13-wakeup.rules
  sudo install -Dm644 "$REPO_ROOT/system/etc/systemd/sleep.conf.d/99-z13.conf" /etc/systemd/sleep.conf.d/99-z13.conf
  sudo install -Dm755 "$REPO_ROOT/system/sbin/gz302-reset" /usr/local/sbin/gz302-reset
  sudo install -Dm755 "$REPO_ROOT/system/sbin/llm-sleep-guard" /usr/local/sbin/llm-sleep-guard
  sudo install -Dm644 "$REPO_ROOT/services/systemd/system/llm-sleep-guard.service" /etc/systemd/system/llm-sleep-guard.service
  sudo install -Dm644 "$REPO_ROOT/services/systemd/system/gz302-sleep-reset.service" /etc/systemd/system/gz302-sleep-reset.service

  local llm_user="${SUDO_USER:-$USER}"
  if [[ ! -f /etc/default/llm-sleep-guard ]]; then
    echo "LLM_USER=${llm_user}" | sudo tee /etc/default/llm-sleep-guard >/dev/null
  fi

  sudo sysctl --system >/dev/null
  sudo udevadm control --reload-rules
  sudo systemctl daemon-reload
  sudo systemctl enable llm-sleep-guard.service gz302-sleep-reset.service
  echo "    Note: Review system/etc/default/grub.z13.example, merge into /etc/default/grub, then run 'sudo update-grub' and reboot."
}

install_services() {
  if [[ ${EUID:-$(id -u)} -eq 0 ]]; then
    echo "ERROR: Run --services as your regular desktop user, not root/sudo." >&2
    exit 1
  fi
  echo "==> Installing Z13 router, AI launch scripts, CLI tools, and systemd --user units..."
  mkdir -p "$OPS_DIR" "$LOCAL_BIN" "$USER_SYSTEMD" "$HOME/logs"
  install -Dm755 "$REPO_ROOT/router/z13-router.py" "$OPS_DIR/z13-router.py"
  install -Dm755 "$REPO_ROOT/router/z13-router.sh" "$OPS_DIR/z13-router.sh"
  if [[ ! -f "$OPS_DIR/z13-router.env" ]]; then
    install -Dm644 "$REPO_ROOT/router/z13-router.env.example" "$OPS_DIR/z13-router.env"
  fi

  for s in gufo-qwen4.sh osmos-muse-glimmer-1.5.sh flm-decision.sh; do
    install -Dm755 "$REPO_ROOT/services/scripts/$s" "$OPS_DIR/$s"
  done
  install -Dm644 "$REPO_ROOT/services/scripts/osmos.json.example" "$OPS_DIR/osmos.json.example"
  install -Dm755 "$REPO_ROOT/system/bin/pwrcfg" "$LOCAL_BIN/pwrcfg"
  install -Dm755 "$REPO_ROOT/system/bin/z13-refresh-switcher.py" "$LOCAL_BIN/z13-refresh-switcher.py"

  local esc_ops esc_bin
  esc_ops=$(printf '%s\n' "$OPS_DIR" | sed -e 's/%/%%/g' -e 's/[&|\\]/\\&/g')
  esc_bin=$(printf '%s\n' "$LOCAL_BIN" | sed -e 's/%/%%/g' -e 's/[&|\\]/\\&/g')
  for u in flm-decision.service osmos-muse-glimmer.service z13-router.service z13-refresh.service; do
    sed -e "s|%h/gufo-ops|${esc_ops}|g" -e "s|%h/.local/bin|${esc_bin}|g" \
      "$REPO_ROOT/services/systemd/user/$u" > "$USER_SYSTEMD/$u"
    chmod 644 "$USER_SYSTEMD/$u"
  done
  systemctl --user daemon-reload
  echo "    Installed user units to $USER_SYSTEMD."
  echo "    Note: Copy $OPS_DIR/osmos.json.example to your Muse model dir as osmos.json"
  echo "          (keeps \"ignore_fields\": [\"*\"] and \"ram_gb\": 12 for 0-swap dual residency)."
  echo "    Ensure Python httpx is installed for the router (sudo apt install python3-httpx or pip install -r router/requirements.txt)."
  echo "    Enable the units you have models ready for, e.g.:"
  echo "      systemctl --user enable --now flm-decision.service osmos-muse-glimmer.service z13-router.service z13-refresh.service"
}

install_dashboard() {
  if [[ ${EUID:-$(id -u)} -eq 0 ]]; then
    echo "ERROR: Run --dashboard as your regular desktop user, not root/sudo." >&2
    exit 1
  fi
  echo "==> Installing Strix Halo Command Center v8.8.2 to $CC_DIR..."
  mkdir -p "$CC_DIR"
  cp "$REPO_ROOT/dashboard/VERSION" "$REPO_ROOT/dashboard/requirements.txt" "$REPO_ROOT/dashboard/install-tray.sh" "$CC_DIR/"
  cp -r "$REPO_ROOT/dashboard/assets" "$CC_DIR/"
  rm -rf "$CC_DIR/src"
  cp -a "$REPO_ROOT/dashboard/src" "$CC_DIR/src"
  find "$CC_DIR/src" -type d -name '__pycache__' -exec rm -rf {} + 2>/dev/null || true
  chmod +x "$CC_DIR/install-tray.sh" "$CC_DIR/src/command_center.py"
  "$CC_DIR/install-tray.sh"
  echo "    Ensure Python dependencies are installed: sudo apt install python3-pyqt6 python3-psutil python3-dbus python3-gi (or pip install -r $CC_DIR/requirements.txt)"
}

[[ "$DO_SYSTEM" -eq 1 ]] && install_system
[[ "$DO_SERVICES" -eq 1 ]] && install_services
[[ "$DO_DASHBOARD" -eq 1 ]] && install_dashboard

echo "==> Done."
