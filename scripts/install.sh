#!/usr/bin/env bash
# Modular installer for rog-flow-z13-strix-halo-ai
# Usage:
#   ./scripts/install.sh --system      # Install Z13 kernel/modprobe/udev/sysctl/memlock/sleep hooks (requires sudo)
#   ./scripts/install.sh --services    # Install router, service scripts, CLI tools & systemd --user units
#   ./scripts/install.sh --dashboard   # Install Strix Halo Command Center tray app
#   ./scripts/install.sh --all         # Install everything above
set -euo pipefail

REPO_ROOT=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
CC_VERSION=$(tr -d '[:space:]' < "$REPO_ROOT/dashboard/VERSION" 2>/dev/null || echo "8.8.3")
OPS_DIR="${OPS_DIR:-$HOME/gufo-ops}"
CC_DIR="${CC_DIR:-$HOME/command-center}"
LOCAL_BIN="${LOCAL_BIN:-$HOME/.local/bin}"
USER_SYSTEMD="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"

DO_SYSTEM=0
DO_SERVICES=0
DO_DASHBOARD=0

usage() {
  cat <<EOF
Usage: ./scripts/install.sh [--system] [--services] [--dashboard] [--all]

Options:
  --system      Install amdgpu modprobe options, sysctl memory tuning, memlock limits
                (for systemd --user NPU/ROCm), udev wakeup rules, sleep/hibernate hooks,
                and system sleep guard units (uses sudo).
  --services    Install z13-router, AI launch scripts, pwrcfg, z13-refresh-switcher,
                and systemd --user units (flm-decision, osmos-muse-glimmer, z13-router, z13-refresh).
  --dashboard   Install Strix Halo Command Center v${CC_VERSION} to \$CC_DIR & desktop autostart.
  --all         Run --system, --services, and --dashboard.

Environment overrides:
  OPS_DIR=$OPS_DIR
  CC_DIR=$CC_DIR
  LOCAL_BIN=$LOCAL_BIN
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
  if [[ ${EUID:-$(id -u)} -eq 0 && -z "${SUDO_USER:-}" ]]; then
    echo "ERROR: Run --system as your regular desktop user (the script invokes sudo internally), not from a bare root shell." >&2
    exit 1
  fi

  local dmi_prod=""
  if [[ -r /sys/class/dmi/id/product_name ]]; then
    dmi_prod=$(tr -d '\0\r\n' < /sys/class/dmi/id/product_name 2>/dev/null || true)
  fi
  if [[ -n "$dmi_prod" && "$dmi_prod" != *GZ302* && "$dmi_prod" != *"Flow Z13"* ]]; then
    echo "WARNING: Detected DMI product '${dmi_prod}' (expected ROG Flow Z13 / GZ302EA)." >&2
    echo "         PCI/udev wakeup rules and gz302-reset are tuned for GZ302EA; review before rebooting." >&2
  fi

  echo "==> Installing ROG Flow Z13 system optimizations (sudo)..."

  if [[ -f /etc/modprobe.d/amdgpu.conf ]] && ! cmp -s "$REPO_ROOT/system/etc/modprobe.d/amdgpu.conf" /etc/modprobe.d/amdgpu.conf; then
    local bak="/etc/modprobe.d/amdgpu.conf.bak.$(date +%Y%m%d%H%M%S)"
    echo "    Backing up existing /etc/modprobe.d/amdgpu.conf -> $bak"
    sudo cp -a /etc/modprobe.d/amdgpu.conf "$bak"
  fi
  sudo install -Dm644 "$REPO_ROOT/system/etc/modprobe.d/amdgpu.conf" /etc/modprobe.d/amdgpu.conf
  sudo install -Dm644 "$REPO_ROOT/system/etc/sysctl.d/99-z13-memory.conf" /etc/sysctl.d/99-z13-memory.conf
  sudo install -Dm644 "$REPO_ROOT/system/etc/udev/rules.d/90-z13-wakeup.rules" /etc/udev/rules.d/90-z13-wakeup.rules
  sudo install -Dm644 "$REPO_ROOT/system/etc/systemd/sleep.conf.d/99-z13.conf" /etc/systemd/sleep.conf.d/99-z13.conf
  sudo install -Dm644 "$REPO_ROOT/system/etc/systemd/user.conf.d/99-memlock.conf" /etc/systemd/user.conf.d/99-memlock.conf
  sudo install -Dm644 "$REPO_ROOT/system/etc/security/limits.d/99-flm-memlock.conf" /etc/security/limits.d/99-flm-memlock.conf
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
  sudo udevadm trigger --subsystem-match=i2c --subsystem-match=pci --subsystem-match=usb 2>/dev/null || true
  sudo systemctl daemon-reload
  sudo systemctl enable llm-sleep-guard.service gz302-sleep-reset.service

  if command -v update-initramfs >/dev/null 2>&1; then
    echo "==> Rebuilding initramfs so /etc/modprobe.d/amdgpu.conf takes effect in early KMS..."
    sudo update-initramfs -u
  elif command -v dracut >/dev/null 2>&1; then
    echo "    Note: Rebuild initramfs with 'sudo dracut --regenerate-all --force' so amdgpu.conf applies at early KMS."
  else
    echo "    Note: Rebuild your initramfs so /etc/modprobe.d/amdgpu.conf applies during early KMS."
  fi

  if ! grep -q 'resume=' /proc/cmdline 2>/dev/null; then
    echo "    Note: /etc/systemd/sleep.conf.d/99-z13.conf enables 5-min suspend-then-hibernate."
    echo "          Ensure swapfile hibernation (resume=/resume_offset= in GRUB + Secure Boot off) is configured,"
    echo "          or remove 99-z13.conf if you only want plain s2idle."
  fi
  echo "    Note: Review system/etc/default/grub.z13.example (adjust ttm.pages_limit for 32GB/64GB models),"
  echo "          merge into /etc/default/grub, then run 'sudo update-grub' and reboot."
}

install_services() {
  if [[ ${EUID:-$(id -u)} -eq 0 ]]; then
    echo "ERROR: Run --services as your regular desktop user, not root/sudo." >&2
    exit 1
  fi
  echo "==> Installing Z13 router, AI launch scripts, CLI tools, and systemd --user units..."
  mkdir -p "$OPS_DIR" "$LOCAL_BIN" "$USER_SYSTEMD"
  install -Dm755 "$REPO_ROOT/router/z13-router.py" "$OPS_DIR/z13-router.py"
  install -Dm755 "$REPO_ROOT/router/z13-router.sh" "$OPS_DIR/z13-router.sh"
  if [[ ! -f "$OPS_DIR/z13-router.env" ]]; then
    install -Dm644 "$REPO_ROOT/router/z13-router.env.example" "$OPS_DIR/z13-router.env"
  fi

  for s in gufo-qwen4.sh osmos-muse-glimmer-1.5.sh flm-decision.sh; do
    install -Dm755 "$REPO_ROOT/services/scripts/$s" "$OPS_DIR/$s"
  done
  install -Dm644 "$REPO_ROOT/services/scripts/osmos.json.example" "$OPS_DIR/osmos.json.example"
  install -Dm644 "$REPO_ROOT/services/scripts/osmos-meta-int4.json.example" "$OPS_DIR/osmos-meta-int4.json.example"
  install -Dm755 "$REPO_ROOT/system/bin/pwrcfg" "$LOCAL_BIN/pwrcfg"
  install -Dm755 "$REPO_ROOT/system/bin/z13-refresh-switcher.py" "$LOCAL_BIN/z13-refresh-switcher.py"

  local esc_ops esc_bin
  esc_ops=$(printf '%s\n' "$OPS_DIR" | sed -e 's/%/%%/g' -e 's/[&|\\]/\\&/g')
  esc_bin=$(printf '%s\n' "$LOCAL_BIN" | sed -e 's/%/%%/g' -e 's/[&|\\]/\\&/g')
  for u in flm-decision.service osmos-muse-glimmer.service z13-router.service z13-refresh.service; do
    if [[ "$OPS_DIR" == *" "* || "$LOCAL_BIN" == *" "* ]]; then
      python3 - "$REPO_ROOT/services/systemd/user/$u" "$USER_SYSTEMD/$u" "$OPS_DIR" "$LOCAL_BIN" <<'PY'
import sys
src, dst, ops, lbin = sys.argv[1:]
txt = open(src, encoding="utf-8").read()
out = []
for line in txt.splitlines(True):
    if line.startswith(("ExecStart=", "EnvironmentFile=")):
        key, val = line.split("=", 1)
        val_s = val.strip()
        prefix = "-" if val_s.startswith("-") else ""
        if prefix:
            val_s = val_s[1:]
        val_s = val_s.replace("%h/gufo-ops", ops).replace("%h/.local/bin", lbin)
        if key == "ExecStart" and (" " in ops or " " in lbin):
            parts = val_s.split(" ", 1)
            if len(parts) == 2 and parts[0].startswith("/usr/bin/python3"):
                val_s = f'{parts[0]} "{parts[1]}"'
            else:
                val_s = f'"{val_s}"'
        out.append(f"{key}={prefix}{val_s}\n")
    else:
        out.append(line.replace("%h/gufo-ops", ops).replace("%h/.local/bin", lbin))
open(dst, "w", encoding="utf-8").write("".join(out))
PY
    else
      sed -e "s|%h/gufo-ops|${esc_ops}|g" -e "s|%h/.local/bin|${esc_bin}|g" \
        "$REPO_ROOT/services/systemd/user/$u" > "$USER_SYSTEMD/$u"
    fi
    chmod 644 "$USER_SYSTEMD/$u"
  done

  if systemctl --user daemon-reload 2>/dev/null; then
    echo "    Installed and reloaded systemd --user units in $USER_SYSTEMD."
  else
    echo "    Installed user units to $USER_SYSTEMD (skipped daemon-reload: no active user systemd D-Bus session)."
  fi

  # Pre-flight checks (non-fatal warnings for external runtimes & permissions)
  echo ""
  echo "==> Pre-flight checks:"
  local missing=()
  command -v docker >/dev/null 2>&1 || missing+=("docker (for gufo Qwen4-35B-A3B)")
  command -v flm    >/dev/null 2>&1 || missing+=("flm / FastFlowLM (for XDNA2 NPU Jev)")
  command -v z13ctl >/dev/null 2>&1 || missing+=("z13ctl (optional, for pwrcfg & ASUS hardware control)")
  [[ -x "$OPS_DIR/libosmos/osmos-0.33.0/bin/osmos-api" ]] || missing+=("libosmos binaries at $OPS_DIR/libosmos/osmos-0.33.0/bin/")
  if [[ ${#missing[@]} -gt 0 ]]; then
    echo "    Optional/external runtimes not yet detected:"
    for m in "${missing[@]}"; do echo "      - $m"; done
  fi
  for grp in render video docker; do
    if getent group "$grp" >/dev/null 2>&1 && ! id -nG "$USER" | grep -qw "$grp"; then
      echo "    Tip: Add your user to '$grp' group for GPU/Docker access: sudo usermod -aG $grp $USER"
    fi
  done
  case ":$PATH:" in
    *":$LOCAL_BIN:"*) ;;
    *) echo "    Tip: Add $LOCAL_BIN to your PATH (e.g. export PATH=\"\$HOME/.local/bin:\$PATH\") to run 'pwrcfg'." ;;
  esac
  if [[ "${XDG_CURRENT_DESKTOP:-}" != *GNOME* ]]; then
    echo "    Note: z13-refresh.service targets GNOME Mutter DisplayConfig; skip enabling it on non-GNOME desktops."
  fi

  echo ""
  echo "    Python deps for --services: sudo apt install -y python3-httpx python3-gi"
  echo "      (On Ubuntu 24.04 LTS, apt python3-httpx is 0.26; if needed, install httpx>=0.27 via a venv or pipx.)"
  echo "    Next steps once models & runtimes are ready:"
  echo "      1. Configure Muse pack (auto-prefers native Meta INT4 when present, else GGUF):"
  echo "         - Native Meta INT4: cp $OPS_DIR/osmos-meta-int4.json.example ~/models/muse-glimmer-1.5-int4/osmos.json"
  echo "         - GGUF pack:        cp $OPS_DIR/osmos.json.example ~/models/muse-glimmer-1.5-osmos/osmos.json"
  echo "         (Edit the copied osmos.json with your real model paths.)"
  echo "      2. Pull Jev NPU model:  flm pull d1-omni:2b"
  echo "      3. Start Qwen4 container: $OPS_DIR/gufo-qwen4.sh"
  echo "      4. Enable user services:  systemctl --user enable --now flm-decision.service osmos-muse-glimmer.service z13-router.service"
  echo "         (GNOME only: also enable z13-refresh.service)"
}

install_dashboard() {
  if [[ ${EUID:-$(id -u)} -eq 0 ]]; then
    echo "ERROR: Run --dashboard as your regular desktop user, not root/sudo." >&2
    exit 1
  fi
  echo "==> Installing Strix Halo Command Center v${CC_VERSION} to $CC_DIR..."
  mkdir -p "$CC_DIR"
  cp "$REPO_ROOT/dashboard/VERSION" "$REPO_ROOT/dashboard/requirements.txt" "$REPO_ROOT/dashboard/install-tray.sh" "$CC_DIR/"
  cp -r "$REPO_ROOT/dashboard/assets" "$CC_DIR/"
  rm -rf "$CC_DIR/src"
  cp -a "$REPO_ROOT/dashboard/src" "$CC_DIR/src"
  find "$CC_DIR/src" -type d -name '__pycache__' -exec rm -rf {} + 2>/dev/null || true
  chmod +x "$CC_DIR/install-tray.sh" "$CC_DIR/src/command_center.py"
  "$CC_DIR/install-tray.sh"
  echo "    Ensure Python dependencies are installed:"
  echo "      sudo apt install -y python3-pyqt6 python3-pyqt6.qtsvg python3-dbus python3-gi"
}

[[ "$DO_SYSTEM" -eq 1 ]] && install_system
[[ "$DO_SERVICES" -eq 1 ]] && install_services
[[ "$DO_DASHBOARD" -eq 1 ]] && install_dashboard

echo "==> Done."
