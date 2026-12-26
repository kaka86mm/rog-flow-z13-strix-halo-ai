#!/usr/bin/env bash
# Modular installer for rog-flow-z13-strix-halo-ai
# Usage:
#   ./scripts/install.sh --system      # Install Z13 kernel/modprobe/udev/sysctl/memlock/sleep hooks (requires sudo)
#   ./scripts/install.sh --services    # Install router, service scripts, CLI tools & systemd --user units
#   ./scripts/install.sh --dashboard   # Install Strix Halo Command Center tray app
#   ./scripts/install.sh --all         # Install everything above
set -euo pipefail

REPO_ROOT=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
CC_VERSION=$(tr -d '[:space:]' < "$REPO_ROOT/dashboard/VERSION" 2>/dev/null || echo "8.8.5")
OPS_DIR="${OPS_DIR:-$HOME/gufo-ops}"
CC_DIR="${CC_DIR:-$HOME/command-center}"
LOCAL_BIN="${LOCAL_BIN:-$HOME/.local/bin}"
USER_SYSTEMD="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"

DO_SYSTEM=0
DO_SERVICES=0
DO_DASHBOARD=0
DRY_RUN=0
FORCE=0

usage() {
  cat <<EOF
Usage: ./scripts/install.sh [--system] [--services] [--dashboard] [--all] [--dry-run] [--force]

Options:
  --system      Install amdgpu modprobe options, sysctl memory tuning, memlock limits
                (for systemd --user NPU/ROCm), udev wakeup rules, sleep/hibernate hooks,
                and system sleep guard units (uses sudo).
  --services    Install z13-router, AI launch scripts, pwrcfg, z13-refresh-switcher,
                and systemd --user units (flm-decision, osmos-muse-glimmer, z13-router, z13-refresh).
  --dashboard   Install Strix Halo Command Center v${CC_VERSION} to \$CC_DIR & desktop autostart.
  --all         Run --system, --services, and --dashboard.
  --dry-run     Print planned actions without modifying any files or calling sudo.
  --force       Override hardware DMI checks and install sleep.conf even without resume= in cmdline.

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
    --dry-run)   DRY_RUN=1 ;;
    --force)     FORCE=1 ;;
    -h|--help)   usage; exit 0 ;;
    *)           echo "Unknown option: $arg" >&2; usage; exit 1 ;;
  esac
done

# Fail fast before making partial changes if invoked with the wrong user context
if [[ ${EUID:-$(id -u)} -eq 0 ]]; then
  if [[ "$DO_SERVICES" -eq 1 || "$DO_DASHBOARD" -eq 1 ]]; then
    echo "ERROR: Run --services / --dashboard / --all as your regular desktop user (the script invokes sudo only for --system)." >&2
    exit 1
  fi
  if [[ "$DO_SYSTEM" -eq 1 && ( -z "${SUDO_USER:-}" || "${SUDO_USER}" == "root" ) ]]; then
    echo "ERROR: Run --system as your regular desktop user (the script invokes sudo internally), not from a bare root shell." >&2
    exit 1
  fi
fi

run_cmd() {
  if [[ "$DRY_RUN" -eq 1 ]]; then
    printf '  [dry-run]'
    printf ' %q' "$@"
    printf '\n'
  else
    "$@"
  fi
}

install_system() {
  local dmi_prod=""
  if [[ -r /sys/class/dmi/id/product_name ]]; then
    dmi_prod=$(tr -d '\0\r\n' < /sys/class/dmi/id/product_name 2>/dev/null || true)
  fi
  if [[ -n "$dmi_prod" && "$dmi_prod" != *GZ302* && "$dmi_prod" != *"Flow Z13"* ]]; then
    echo "WARNING: Detected DMI product '${dmi_prod}' (expected ROG Flow Z13 / GZ302EA)." >&2
    echo "         PCI/udev wakeup rules and gz302-reset are tuned for GZ302EA." >&2
    if [[ "$DRY_RUN" -eq 0 && "$FORCE" -eq 0 ]]; then
      if [[ -t 0 ]]; then
        local ans=""
        read -r -p "Continue installing Z13 system hooks on '${dmi_prod}'? [y/N] " ans
        case "$ans" in
          y|Y|yes|YES) ;;
          *) echo "Aborted. Re-run with --force to override." >&2; exit 1 ;;
        esac
      else
        echo "ERROR: Non-interactive session on non-Z13 hardware; pass --force to override." >&2
        exit 1
      fi
    fi
  fi

  echo "==> Installing ROG Flow Z13 system optimizations (sudo)..."

  if [[ -f /etc/modprobe.d/amdgpu.conf ]] && ! cmp -s "$REPO_ROOT/system/etc/modprobe.d/amdgpu.conf" /etc/modprobe.d/amdgpu.conf; then
    local bak
    bak="/etc/modprobe.d/amdgpu.conf.bak.$(date +%Y%m%d%H%M%S)"
    echo "    Backing up existing /etc/modprobe.d/amdgpu.conf -> $bak"
    run_cmd sudo cp -a /etc/modprobe.d/amdgpu.conf "$bak"
  fi
  run_cmd sudo install -Dm644 "$REPO_ROOT/system/etc/modprobe.d/amdgpu.conf" /etc/modprobe.d/amdgpu.conf
  run_cmd sudo install -Dm644 "$REPO_ROOT/system/etc/sysctl.d/99-z13-memory.conf" /etc/sysctl.d/99-z13-memory.conf
  run_cmd sudo install -Dm644 "$REPO_ROOT/system/etc/udev/rules.d/90-z13-wakeup.rules" /etc/udev/rules.d/90-z13-wakeup.rules
  if grep -q 'resume=' /proc/cmdline 2>/dev/null || [[ "$FORCE" -eq 1 ]]; then
    run_cmd sudo install -Dm644 "$REPO_ROOT/system/etc/systemd/sleep.conf.d/99-z13.conf" /etc/systemd/sleep.conf.d/99-z13.conf
    echo "    Note: 99-z13.conf uses HibernateOnACPower=yes (supported on systemd >= 257; ignored on older releases)."
  else
    echo "    Skipping /etc/systemd/sleep.conf.d/99-z13.conf (no resume= found in /proc/cmdline)."
    echo "    Configure swapfile hibernation first, then re-run with --force (or copy system/etc/systemd/sleep.conf.d/99-z13.conf manually)."
  fi
  run_cmd sudo install -Dm644 "$REPO_ROOT/system/etc/systemd/user.conf.d/99-memlock.conf" /etc/systemd/user.conf.d/99-memlock.conf
  run_cmd sudo install -Dm644 "$REPO_ROOT/system/etc/security/limits.d/99-flm-memlock.conf" /etc/security/limits.d/99-flm-memlock.conf
  run_cmd sudo install -Dm755 "$REPO_ROOT/system/sbin/gz302-reset" /usr/local/sbin/gz302-reset
  run_cmd sudo install -Dm755 "$REPO_ROOT/system/sbin/llm-sleep-guard" /usr/local/sbin/llm-sleep-guard
  run_cmd sudo install -Dm644 "$REPO_ROOT/services/systemd/system/llm-sleep-guard.service" /etc/systemd/system/llm-sleep-guard.service
  run_cmd sudo install -Dm644 "$REPO_ROOT/services/systemd/system/gz302-sleep-reset.service" /etc/systemd/system/gz302-sleep-reset.service

  local llm_user="${SUDO_USER:-$(id -un)}"
  if [[ ! -f /etc/default/llm-sleep-guard ]]; then
    if [[ "$DRY_RUN" -eq 1 ]]; then
      echo "  [dry-run] write LLM_USER=${llm_user} to /etc/default/llm-sleep-guard"
    else
      echo "LLM_USER=${llm_user}" | sudo tee /etc/default/llm-sleep-guard >/dev/null
    fi
  fi

  if [[ "$DRY_RUN" -eq 1 ]]; then
    echo "  [dry-run] sudo sysctl --system"
  else
    sudo sysctl --system >/dev/null
  fi
  run_cmd sudo udevadm control --reload-rules
  run_cmd sudo udevadm trigger --subsystem-match=i2c --subsystem-match=serio 2>/dev/null || true
  run_cmd sudo udevadm trigger --subsystem-match=usb --attr-match=idVendor=0b05 --attr-match=idProduct=18c6 2>/dev/null || true
  run_cmd sudo systemctl daemon-reload
  run_cmd sudo systemctl enable llm-sleep-guard.service gz302-sleep-reset.service

  if command -v update-initramfs >/dev/null 2>&1; then
    echo "==> Rebuilding initramfs so /etc/modprobe.d/amdgpu.conf takes effect in early KMS..."
    run_cmd sudo update-initramfs -u
  elif command -v dracut >/dev/null 2>&1; then
    echo "    Note: Rebuild initramfs with 'sudo dracut --regenerate-all --force' so amdgpu.conf applies at early KMS."
  else
    echo "    Note: Rebuild your initramfs so /etc/modprobe.d/amdgpu.conf applies during early KMS."
  fi

  echo "    Note: Review system/etc/default/grub.z13.example (adjust ttm.pages_limit for 32GB/64GB models),"
  echo "          merge into /etc/default/grub, then run 'sudo update-grub' and reboot."
}

install_services() {
  echo "==> Installing Z13 router, AI launch scripts, CLI tools, and systemd --user units..."
  run_cmd mkdir -p "$OPS_DIR" "$LOCAL_BIN" "$USER_SYSTEMD"
  run_cmd install -Dm755 "$REPO_ROOT/router/z13-router.py" "$OPS_DIR/z13-router.py"
  run_cmd install -Dm755 "$REPO_ROOT/router/z13-router.sh" "$OPS_DIR/z13-router.sh"
  if [[ ! -f "$OPS_DIR/z13-router.env" ]]; then
    run_cmd install -Dm600 "$REPO_ROOT/router/z13-router.env.example" "$OPS_DIR/z13-router.env"
  fi

  for s in gufo-qwen4.sh osmos-muse-glimmer-1.5.sh flm-decision.sh; do
    run_cmd install -Dm755 "$REPO_ROOT/services/scripts/$s" "$OPS_DIR/$s"
  done
  run_cmd install -Dm644 "$REPO_ROOT/services/scripts/osmos.json.example" "$OPS_DIR/osmos.json.example"
  run_cmd install -Dm644 "$REPO_ROOT/services/scripts/osmos-meta-int4.json.example" "$OPS_DIR/osmos-meta-int4.json.example"
  run_cmd install -Dm755 "$REPO_ROOT/system/bin/pwrcfg" "$LOCAL_BIN/pwrcfg"
  run_cmd install -Dm755 "$REPO_ROOT/system/bin/z13-refresh-switcher.py" "$LOCAL_BIN/z13-refresh-switcher.py"

  local esc_ops esc_bin
  esc_ops=$(printf '%s\n' "$OPS_DIR" | sed -e 's/%/%%/g' -e 's/[&|\\]/\\&/g')
  esc_bin=$(printf '%s\n' "$LOCAL_BIN" | sed -e 's/%/%%/g' -e 's/[&|\\]/\\&/g')
  for u in flm-decision.service osmos-muse-glimmer.service z13-router.service z13-refresh.service; do
    if [[ "$DRY_RUN" -eq 1 ]]; then
      echo "  [dry-run] render $REPO_ROOT/services/systemd/user/$u -> $USER_SYSTEMD/$u"
      continue
    fi
    if [[ "$OPS_DIR" == *" "* || "$LOCAL_BIN" == *" "* || "$OPS_DIR" == *"%"* || "$LOCAL_BIN" == *"%"* ]]; then
      python3 - "$REPO_ROOT/services/systemd/user/$u" "$USER_SYSTEMD/$u" "$OPS_DIR" "$LOCAL_BIN" <<'PY'
import sys
src, dst, ops, lbin = sys.argv[1:]
ops_esc = ops.replace("%", "%%")
lbin_esc = lbin.replace("%", "%%")
txt = open(src, encoding="utf-8").read()
out = []
for line in txt.splitlines(True):
    if line.startswith(("ExecStart=", "EnvironmentFile=", "Environment=")):
        key, val = line.split("=", 1)
        val_s = val.strip()
        prefix = "-" if (key == "EnvironmentFile" and val_s.startswith("-")) else ""
        if prefix:
            val_s = val_s[1:]
        val_s = val_s.replace("%h/gufo-ops", ops_esc).replace("%h/.local/bin", lbin_esc)
        if key == "ExecStart" and (" " in ops or " " in lbin):
            parts = val_s.split(" ", 1)
            if len(parts) == 2 and parts[0].startswith("/usr/bin/python3"):
                val_s = f'{parts[0]} "{parts[1]}"'
            else:
                val_s = f'"{val_s}"'
        elif key == "EnvironmentFile" and " " in val_s and not (val_s.startswith('"') and val_s.endswith('"')):
            val_s = f'"{val_s}"'
        elif key == "Environment" and " " in val_s and not (val_s.startswith('"') and val_s.endswith('"')):
            val_s = f'"{val_s}"'
        out.append(f"{key}={prefix}{val_s}\n")
    else:
        out.append(line.replace("%h/gufo-ops", ops_esc).replace("%h/.local/bin", lbin_esc))
open(dst, "w", encoding="utf-8").write("".join(out))
PY
    else
      sed -e "s|%h/gufo-ops|${esc_ops}|g" -e "s|%h/.local/bin|${esc_bin}|g" \
        "$REPO_ROOT/services/systemd/user/$u" > "$USER_SYSTEMD/$u"
    fi
    chmod 644 "$USER_SYSTEMD/$u"
  done

  if [[ "$DRY_RUN" -eq 1 ]]; then
    echo "  [dry-run] systemctl --user daemon-reload"
  elif systemctl --user daemon-reload 2>/dev/null; then
    echo "    Installed and reloaded systemd --user units in $USER_SYSTEMD."
  else
    echo "    Installed user units to $USER_SYSTEMD (skipped daemon-reload: no active user systemd D-Bus session)."
  fi

  # Pre-flight checks (non-fatal warnings for external runtimes & permissions)
  echo ""
  echo "==> Pre-flight checks:"
  local cur_user missing=()
  cur_user="$(id -un)"
  command -v docker >/dev/null 2>&1 || missing+=("docker (for gufo Qwen4-35B-A3B)")
  command -v flm    >/dev/null 2>&1 || missing+=("flm / FastFlowLM (for XDNA2 NPU Jev)")
  command -v z13ctl >/dev/null 2>&1 || missing+=("z13ctl (optional, for pwrcfg & ASUS hardware control)")
  if [[ ! -x "$OPS_DIR/libosmos/osmos-0.37.1/bin/osmos-api" || ! -x "$OPS_DIR/libosmos/osmos-0.37.1/bin/osmos-serve" ]]; then
    missing+=("libosmos binaries (osmos-api & osmos-serve) at $OPS_DIR/libosmos/osmos-0.37.1/bin/")
  fi
  if [[ ${#missing[@]} -gt 0 ]]; then
    echo "    Optional/external runtimes not yet detected:"
    for m in "${missing[@]}"; do echo "      - $m"; done
  fi
  local memlock_lim
  memlock_lim=$(ulimit -l 2>/dev/null || echo "")
  if [[ "$memlock_lim" != "unlimited" ]]; then
    echo "    Tip: Current shell memlock limit is '${memlock_lim:-unknown}' (NPU/ROCm need unlimited; run --system and re-login)."
  fi
  for grp in render video docker; do
    if getent group "$grp" >/dev/null 2>&1 && ! id -nG "$cur_user" | grep -qw "$grp"; then
      echo "    Tip: Add your user to '$grp' group for GPU/Docker access: sudo usermod -aG $grp $cur_user"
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
  echo "         - Native Meta INT4: mkdir -p ~/models/muse-glimmer-1.5-int4 && cp $OPS_DIR/osmos-meta-int4.json.example ~/models/muse-glimmer-1.5-int4/osmos.json"
  echo "         - GGUF pack:        mkdir -p ~/models/muse-glimmer-1.5-osmos && cp $OPS_DIR/osmos.json.example ~/models/muse-glimmer-1.5-osmos/osmos.json"
  echo "      2. Pull Jev NPU model:  flm pull d1-omni:2b"
  echo "      3. Start Qwen4 container: $OPS_DIR/gufo-qwen4.sh"
  echo "      4. Enable user services:  systemctl --user enable --now flm-decision.service osmos-muse-glimmer.service z13-router.service"
  echo "         (GNOME only: also enable z13-refresh.service)"
  echo "      5. Optional OpenAI client template (e.g. Pi Agent): see examples/pi-models.json.example"
}

install_dashboard() {
  echo "==> Installing Strix Halo Command Center v${CC_VERSION} to $CC_DIR..."
  local src_real dst_real
  src_real=$(realpath -m "$REPO_ROOT/dashboard")
  dst_real=$(realpath -m "$CC_DIR")
  if [[ "$src_real" != "$dst_real" ]]; then
    run_cmd mkdir -p "$CC_DIR"
    run_cmd cp "$REPO_ROOT/dashboard/VERSION" "$REPO_ROOT/dashboard/requirements.txt" "$REPO_ROOT/dashboard/install-tray.sh" "$CC_DIR/"
    run_cmd rm -rf "$CC_DIR/assets" "$CC_DIR/src"
    run_cmd cp -a "$REPO_ROOT/dashboard/assets" "$CC_DIR/assets"
    run_cmd cp -a "$REPO_ROOT/dashboard/src" "$CC_DIR/src"
    if [[ "$DRY_RUN" -eq 0 ]]; then
      find "$CC_DIR/src" -type d -name '__pycache__' -exec rm -rf {} + 2>/dev/null || true
    fi
  else
    echo "    CC_DIR points to repository dashboard/ directly; skipping file copy."
  fi
  run_cmd chmod +x "$CC_DIR/install-tray.sh" "$CC_DIR/src/command_center.py"
  run_cmd "$CC_DIR/install-tray.sh"
  local unit_src="$REPO_ROOT/services/systemd/user/strix-halo-dashboard.service"
  local unit_dst="$USER_SYSTEMD/strix-halo-dashboard.service"
  if [[ -f "$unit_src" ]]; then
    run_cmd mkdir -p "$USER_SYSTEMD"
    if [[ "$DRY_RUN" -eq 1 ]]; then
      echo "  [dry-run] render $unit_src -> $unit_dst"
    else
      local py_bin="${PYTHON_BIN:-/usr/bin/python3}"
      local esc_cc esc_py
      esc_cc=$(printf '%s\n' "$CC_DIR" | sed -e 's/%/%%/g' -e 's/[&|\\]/\\&/g')
      esc_py=$(printf '%s\n' "$py_bin" | sed -e 's/%/%%/g' -e 's/[&|\\]/\\&/g')
      sed -e "s|/usr/bin/python3|$esc_py|g" -e "s|%h/command-center|$esc_cc|g" "$unit_src" > "$unit_dst"
      chmod 644 "$unit_dst"
      systemctl --user daemon-reload 2>/dev/null || true
    fi
  fi
  echo "    Ensure Python dependencies are installed:"
  echo "      sudo apt install -y python3-pyqt6 python3-pyqt6.qtsvg python3-dbus python3-gi"
  echo "    Optional systemd supervision: systemctl --user enable --now strix-halo-dashboard.service"
}

[[ "$DO_SYSTEM" -eq 1 ]] && install_system
[[ "$DO_SERVICES" -eq 1 ]] && install_services
[[ "$DO_DASHBOARD" -eq 1 ]] && install_dashboard

echo "==> Done."
