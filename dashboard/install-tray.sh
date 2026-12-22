#!/usr/bin/env bash
set -euo pipefail

# Install a Desktop launcher and Autostart entry for the Strix Halo Command Center
# Run as a regular user for per-user installation, or with sudo for system-wide installation.

SCRIPT_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)

if [[ -f "$SCRIPT_DIR/src/command_center.py" ]]; then
  APP_DIR="$SCRIPT_DIR"
elif [[ -f "/usr/local/share/strix-halo/control-center/src/command_center.py" ]]; then
  APP_DIR="/usr/local/share/strix-halo/control-center"
elif [[ -f "/usr/local/share/strix-halo/command-center/src/command_center.py" ]]; then
  APP_DIR="/usr/local/share/strix-halo/command-center"
else
  APP_DIR="$SCRIPT_DIR"
fi

APP_PY="$APP_DIR/src/command_center.py"
if [[ -z "${PYTHON_BIN:-}" ]]; then
  for cand in /usr/bin/python3 "$(command -v python3 2>/dev/null || true)"; do
    if [[ -n "$cand" && -x "$cand" ]] && "$cand" -c "import PyQt6" >/dev/null 2>&1; then
      PYTHON_BIN="$cand"
      break
    fi
  done
  PYTHON_BIN="${PYTHON_BIN:-$(command -v python3 2>/dev/null || echo /usr/bin/python3)}"
fi

if [[ ! -f "$APP_PY" ]]; then
  echo "ERROR: Tray script not found at $APP_PY" >&2
  exit 1
fi

chmod +x "$APP_PY" 2>/dev/null || true

# Determine target user & home directory (handle sudo case safely)
TARGET_USER=""
TARGET_GROUP=""
if [[ ${EUID:-$(id -u)} -eq 0 && -n "${SUDO_USER:-}" && "${SUDO_USER}" != "root" ]]; then
  TARGET_USER="$SUDO_USER"
  TARGET_GROUP=$(id -gn "$SUDO_USER" 2>/dev/null || echo "$SUDO_USER")
  USER_HOME=$(getent passwd "$SUDO_USER" | cut -d: -f6 || true)
else
  USER_HOME="${HOME:-}"
fi

if [[ -z "$USER_HOME" || ! -d "$USER_HOME" ]]; then
  echo "ERROR: Could not resolve valid home directory for target user (${TARGET_USER:-$(id -un)})" >&2
  exit 1
fi

fix_owner() {
  if [[ -n "$TARGET_USER" ]]; then
    chown "$TARGET_USER:$TARGET_GROUP" "$@" 2>/dev/null || true
  fi
}

AUTOSTART_DIR="$USER_HOME/.config/autostart"
DESKTOP_DIR="$USER_HOME/.local/share/applications"

# Ensure user directories exist with proper ownership
for d in "$USER_HOME/.config" "$AUTOSTART_DIR" "$USER_HOME/.local" "$USER_HOME/.local/share" "$DESKTOP_DIR"; do
  if [[ ! -d "$d" ]]; then
    mkdir -p "$d"
    fix_owner "$d"
  fi
done

# Cleanup old/conflicting desktop files to prevent duplicate app-menu entries
OLD_DESKTOP_FILES=(
  "/usr/share/applications/strix-halo-control-center.desktop"
  "/usr/share/applications/strix-halo-tray.desktop"
  "$DESKTOP_DIR/strix-halo-control-center.desktop"
  "$DESKTOP_DIR/strix-halo-tray.desktop"
  "/etc/xdg/autostart/strix-halo-control-center.desktop"
  "/etc/xdg/autostart/strix-halo-tray.desktop"
  "$AUTOSTART_DIR/strix-halo-control-center.desktop"
  "$AUTOSTART_DIR/strix-halo-tray.desktop"
)

for f in "${OLD_DESKTOP_FILES[@]}"; do
  if [[ -f "$f" ]]; then
    echo "Removing old/conflicting desktop file: $f"
    if [[ -w "$(dirname "$f")" || ${EUID:-$(id -u)} -eq 0 ]]; then
      rm -f "$f" 2>/dev/null || true
    else
      echo "  (skipping root-owned $f; remove manually with sudo if needed)"
    fi
  fi
done

ICON_NAME="preferences-system-power"

# Respect APP_NAME setting from tray.conf if present
APP_NAME_DEFAULT="Strix Halo Command Center"
APP_NAME="$APP_NAME_DEFAULT"
for conf_f in /etc/strix-halo/tray.conf "$USER_HOME/.config/strix-halo/tray.conf"; do
  if [[ -f "$conf_f" ]]; then
    while IFS='=' read -r k v || [[ -n "$k" ]]; do
      k=$(echo "$k" | sed -e 's/#.*//' | tr -d ' "'\''')
      v=$(echo "$v" | sed -e 's/^ *//g' -e 's/ *$//g' -e 's/^["'\'']//' -e 's/["'\'']$//')
      if [[ "$k" == "APP_NAME" && -n "$v" ]]; then
        APP_NAME="$v"
      fi
    done < "$conf_f"
  fi
done

APP_MENU_DESKTOP_CONTENT="[Desktop Entry]
Type=Application
Name=$APP_NAME
Comment=Adaptive PyQt6 hardware & AI ops Command Center for AMD Strix Halo
Exec=\"$PYTHON_BIN\" \"$APP_PY\" --show
Icon=$ICON_NAME
Terminal=false
Categories=Utility;System;Settings;HardwareSettings;
Keywords=power;battery;profile;asus;rog;strix-halo;ai;
StartupNotify=false
"

AUTOSTART_DESKTOP_CONTENT="[Desktop Entry]
Type=Application
Name=$APP_NAME
Comment=Adaptive PyQt6 hardware & AI ops Command Center for AMD Strix Halo
Exec=\"$PYTHON_BIN\" \"$APP_PY\"
Icon=$ICON_NAME
Terminal=false
Categories=Utility;System;Settings;HardwareSettings;
Keywords=power;battery;profile;asus;rog;strix-halo;ai;
StartupNotify=false
X-GNOME-Autostart-enabled=true
"

# Install either system-wide (only when app lives outside a private $HOME) OR per-user — never both!
if [[ ${EUID:-$(id -u)} -eq 0 && "$APP_DIR" != "$USER_HOME" && "$APP_DIR" != "$USER_HOME"/* ]]; then
  SYSTEM_DESKTOP_DIR="/usr/share/applications"
  SYSTEM_AUTOSTART_DIR="/etc/xdg/autostart"
  mkdir -p "$SYSTEM_DESKTOP_DIR" "$SYSTEM_AUTOSTART_DIR"
  printf "%s" "$APP_MENU_DESKTOP_CONTENT" > "$SYSTEM_DESKTOP_DIR/strix-halo-tray.desktop"
  printf "%s" "$AUTOSTART_DESKTOP_CONTENT" > "$SYSTEM_AUTOSTART_DIR/strix-halo-tray.desktop"
  chmod 644 "$SYSTEM_DESKTOP_DIR/strix-halo-tray.desktop" "$SYSTEM_AUTOSTART_DIR/strix-halo-tray.desktop"
  echo "Installed system-wide desktop launcher: $SYSTEM_DESKTOP_DIR/strix-halo-tray.desktop"
  echo "Enabled system-wide autostart entry:    $SYSTEM_AUTOSTART_DIR/strix-halo-tray.desktop"
  command -v update-desktop-database >/dev/null 2>&1 && update-desktop-database "$SYSTEM_DESKTOP_DIR" 2>/dev/null || true
else
  DESKTOP_FILE="$DESKTOP_DIR/strix-halo-tray.desktop"
  AUTOSTART_FILE="$AUTOSTART_DIR/strix-halo-tray.desktop"
  printf "%s" "$APP_MENU_DESKTOP_CONTENT" > "$DESKTOP_FILE"
  printf "%s" "$AUTOSTART_DESKTOP_CONTENT" > "$AUTOSTART_FILE"
  chmod 644 "$DESKTOP_FILE" "$AUTOSTART_FILE"
  fix_owner "$DESKTOP_FILE" "$AUTOSTART_FILE"
  echo "Installed desktop launcher: $DESKTOP_FILE"
  echo "Enabled autostart entry:    $AUTOSTART_FILE"
  command -v update-desktop-database >/dev/null 2>&1 && update-desktop-database "$DESKTOP_DIR" 2>/dev/null || true
fi

echo ""

if [[ ${EUID:-$(id -u)} -eq 0 && "$APP_DIR" != "$USER_HOME" && "$APP_DIR" != "$USER_HOME"/* ]]; then
  CONF_DIR="/etc/strix-halo"
else
  CONF_DIR="$USER_HOME/.config/strix-halo"
fi
mkdir -p "$CONF_DIR"
if [[ "$CONF_DIR" == "$USER_HOME" || "$CONF_DIR" == "$USER_HOME"/* ]]; then
  fix_owner "$CONF_DIR"
fi
if [[ ! -f "$CONF_DIR/tray.conf" ]] || ! grep -qE '^[[:space:]]*APP_NAME=' "$CONF_DIR/tray.conf" 2>/dev/null; then
  if [[ -s "$CONF_DIR/tray.conf" && -n "$(tail -c 1 "$CONF_DIR/tray.conf" 2>/dev/null || true)" ]]; then
    printf "\n" >> "$CONF_DIR/tray.conf"
  fi
  printf 'APP_NAME="%s"\n' "$APP_NAME" >> "$CONF_DIR/tray.conf"
  chmod 644 "$CONF_DIR/tray.conf"
  if [[ "$CONF_DIR" == "$USER_HOME" || "$CONF_DIR" == "$USER_HOME"/* ]]; then
    fix_owner "$CONF_DIR/tray.conf"
  fi
fi

if ! command -v z13ctl >/dev/null 2>&1; then
  echo ""
  echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
  echo "Optional z13ctl Backend Missing"
  echo "The dashboard will still launch, but ASUS RGB and power control"
  echo "features require z13ctl on supported devices:"
  echo "  https://github.com/dahui/z13ctl"
  echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
  echo ""
fi

# Safely notify ONLY actual Python command_center.py processes owned by target user
NOTIFY_USER="${TARGET_USER:-$(id -un)}"
pids=()
while read -r pid; do
  [[ -n "$pid" && "$pid" != "$$" ]] || continue
  comm=$(cat "/proc/$pid/comm" 2>/dev/null || true)
  case "$comm" in
    python*) pids+=("$pid") ;;
  esac
done < <(pgrep -u "$NOTIFY_USER" -f "src/command_center\.py([[:space:]]|$)" 2>/dev/null || true)

if [[ ${#pids[@]} -gt 0 ]]; then
  for pid in "${pids[@]}"; do
    if kill -0 "$pid" 2>/dev/null; then
      kill -USR1 "$pid" 2>/dev/null || true
      echo "Sent SIGUSR1 to tray process: $pid"
    fi
  done
  echo "Tray processes notified to reload tray.conf (restart the tray app after code upgrades)."
else
  echo "No running tray process detected. Start it via the app menu or run: $PYTHON_BIN \"$APP_PY\" --show"
fi

echo ""
echo "NOTE: On GNOME, install the 'AppIndicator and KStatusNotifierItem Support' extension for the tray icon,"
echo "      or launch with '--show' to open the Command Center window directly."
