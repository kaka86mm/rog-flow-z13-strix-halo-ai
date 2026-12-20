import os
import shutil
import socket
import subprocess
import threading
import queue
from pathlib import Path
from PyQt6.QtCore import QObject, pyqtSignal

# Speed mapping: internal numeric → z13ctl speed names
_SPEED_MAP = {1: "slow", 2: "normal", 3: "fast"}
_ZONE_LABELS = {"keyboard": "Keyboard", "lightbar": "Backlight"}


class _NotifyRelay(QObject):
    """Marshals background RGB worker notifications safely onto the Qt main thread."""
    notify = pyqtSignal(str, str, str, int)
    notify_error = pyqtSignal(str, str)

# z13ctl socket path
def get_z13ctl_socket():
    uid = os.getuid()
    runtime_dir = os.environ.get('XDG_RUNTIME_DIR', f'/run/user/{uid}')
    return Path(runtime_dir) / "z13ctl" / "z13ctl.sock"

_Z13CTL_SOCKET = get_z13ctl_socket()


class RGBController:
    """Manages Keyboard and Lightbar RGB control via z13ctl."""

    def __init__(self, notifier):
        self.notifier = notifier
        self._relay = _NotifyRelay()
        self._relay.notify.connect(self.notifier.notify)
        self._relay.notify_error.connect(self.notifier.notify_error)
        self.window_animation_thread = None
        self.window_animation_stop = None
        # Best-effort lighting state (z13ctl has no query API); updated by
        # every setter so power-linkage can snapshot and restore.
        self._kb_color = None
        self._kb_brightness = 2
        self._kb_animation = None
        self._lb_color = None
        self._lb_brightness = 2
        self._lb_animation = None
        self._lb_on = True
        # Command queue for thread-safe serialization
        self._lock = threading.Lock()
        self._cmd_queue = queue.Queue()
        self._queue_worker_started = False
        self._check_installation()

    def _check_installation(self):
        self.keyboard_available = self.check_available()
        # z13ctl handles both keyboard and lightbar
        self.window_available = self.keyboard_available

    def is_available(self):
        return self.keyboard_available or self.window_available

    def refresh_availability(self):
        self._check_installation()
        return self.is_available()

    def check_available(self):
        """Check if z13ctl binary exists AND daemon is actively listening."""
        try:
            z13_bin = shutil.which("z13ctl") or next(
                (p for p in ("/usr/local/bin/z13ctl", "/usr/bin/z13ctl") if Path(p).exists()),
                None,
            )
            self._z13ctl_bin = z13_bin or "z13ctl"
            if not z13_bin:
                return False
            if Path(_Z13CTL_SOCKET).exists():
                try:
                    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
                        s.settimeout(0.5)
                        s.connect(str(_Z13CTL_SOCKET))
                        return True
                except OSError:
                    pass
            result = subprocess.run([z13_bin, "status"], capture_output=True, timeout=2)
            if result.returncode == 0:
                return True
            err_txt = (result.stderr or b"").decode("utf-8", "ignore").lower()
            if "permission" in err_txt:
                sudo_result = subprocess.run(["sudo", "-n", z13_bin, "status"], capture_output=True, timeout=2)
                return sudo_result.returncode == 0
            return False
        except Exception:
            return False

    def _ensure_queue_worker(self):
        """Start the queue worker thread if not already running (lock-protected)."""
        with self._lock:
            if not self._queue_worker_started:
                self._queue_worker_started = True
                threading.Thread(target=self._process_queue, daemon=True).start()

    def _z13_bin(self):
        return getattr(self, "_z13ctl_bin", None) or shutil.which("z13ctl") or "z13ctl"

    def _device_command(self, device, *args):
        cmd = [self._z13_bin()]
        if device:
            cmd.extend(["--device", device])
        cmd.extend(args)
        return cmd

    def _zone_label(self, device):
        return _ZONE_LABELS.get(device, "RGB")

    def _device_available(self, device):
        if device == "lightbar":
            return self.window_available
        return self.keyboard_available

    def _normalize_hex_color(self, hex_color):
        return hex_color.strip().lstrip("#").upper()

    def _execute_command(self, cmd, success_msg, error_msg, timeout):
        """Execute a single RGB command and notify result."""
        try:
            res = subprocess.run(
                cmd, capture_output=True, text=True, timeout=timeout
            )
            
            # Fallback to sudo -n if permission denied
            if res.returncode != 0 and "permission" in (res.stderr.strip() or res.stdout.strip()).lower():
                sudo_cmd = ["sudo", "-n"] + cmd
                res = subprocess.run(
                    sudo_cmd, capture_output=True, text=True, timeout=timeout
                )

            if res.returncode == 0:
                self._relay.notify.emit("RGB", success_msg, "success", 2000)
            else:
                err_detail = (
                    res.stderr.strip() or res.stdout.strip() or "Unknown error"
                )
                if "permission" in err_detail.lower():
                    hint = "Check z13ctl setup: sudo z13ctl setup"
                    msg = f"{error_msg}\n{hint}"
                    self._relay.notify_error.emit("RGB Error", msg)
                else:
                    msg = f"{error_msg}: {err_detail[:100]}"
                    self._relay.notify_error.emit("RGB Error", msg)
        except subprocess.TimeoutExpired:
            msg = f"{error_msg}: Command timed out"
            self._relay.notify_error.emit("RGB Error", msg)
        except FileNotFoundError:
            self._relay.notify_error.emit(
                "RGB Error", "z13ctl not found. Install z13ctl and run: sudo z13ctl setup"
            )
            self.keyboard_available = False
            self.window_available = False
        except Exception as e:
            msg = str(e)[:100]
            self._relay.notify_error.emit("RGB Error", msg)

    def _process_queue(self):
        """Process RGB commands from queue sequentially."""
        while True:
            try:
                cmd, success_msg, error_msg, timeout = self._cmd_queue.get()
                self._execute_command(cmd, success_msg, error_msg, timeout)
                self._cmd_queue.task_done()
            except Exception:
                continue

    def set_keyboard_color(self, hex_color):
        self.set_static_color("keyboard", hex_color)

    def set_lightbar_color(self, hex_color):
        self.set_static_color("lightbar", hex_color)

    def set_static_color(self, device, hex_color):
        if not self._device_available(device):
            self.notifier.notify_error(
                self._zone_label(device), "z13ctl not installed. Install z13ctl and run: sudo z13ctl setup"
            )
            return

        clean_color = self._normalize_hex_color(hex_color)
        with self._lock:
            if device == "keyboard":
                self._kb_color, self._kb_animation = clean_color, None
                br_name = {0: "off", 1: "low", 2: "medium", 3: "high"}.get(self._kb_brightness, "medium")
            else:
                self._lb_color, self._lb_animation, self._lb_on = clean_color, None, True
                br_name = None
        args = ["apply", "--mode", "static", "--color", clean_color]
        if br_name and br_name != "off":
            args += ["--brightness", br_name]
        self._run_bg_command(
            self._device_command(device, *args),
            success_msg=f"{self._zone_label(device)} color set to #{clean_color}",
            error_msg=f"Failed to set {self._zone_label(device).lower()} color",
        )

    def set_keyboard_animation(self, anim_type, c1=None, c2=None, speed=2):
        if not self.keyboard_available:
            self.notifier.notify_error("RGB", "z13ctl not installed")
            return
        speed_name = _SPEED_MAP.get(speed, "normal")
        self._kb_animation = anim_type
        cmd = self._device_command("keyboard", "apply")
        desc = ""
        if anim_type == "breathing":
            cmd += [
                "--mode", "breathe", "--color", c1 or "FFFFFF", "--speed", speed_name,
            ]
            desc = "Breathing"
        elif anim_type == "colorcycle":
            cmd += ["--mode", "cycle", "--speed", speed_name]
            desc = "Color Cycle"
        elif anim_type == "rainbow":
            cmd += ["--mode", "rainbow", "--speed", speed_name]
            desc = "Rainbow"
        else:
            self.notifier.notify_error("RGB", f"Unknown animation: {anim_type}")
            return
        self._run_bg_command(
            cmd,
            success_msg=f"{desc} activated",
            error_msg="Failed to set animation",
        )

    def set_keyboard_brightness(self, level):
        if not (0 <= level <= 3):
            return
        if not self.keyboard_available:
            self.notifier.notify_error("RGB", "z13ctl not installed")
            return
        level_name = {0: "off", 1: "low", 2: "medium", 3: "high"}.get(level, "medium")
        self._kb_brightness = level
        self._run_bg_command(
            self._device_command("keyboard", "brightness", level_name),
            success_msg=f"Keyboard brightness set to {level_name}",
            error_msg="Failed to set keyboard brightness",
            timeout=5,
        )

    def turn_off(self):
        if not self.keyboard_available:
            return
        with self._lock:
            self._kb_brightness, self._kb_animation = 0, None
            self._lb_on, self._lb_animation = False, None
        self._run_bg_command(
            [self._z13_bin(), "off"],
            success_msg="Lighting turned off",
            error_msg="Failed to turn off lighting",
        )

    def turn_off_keyboard(self):
        if not self.keyboard_available:
            return
        self._kb_brightness, self._kb_animation = 0, None
        self._run_bg_command(
            self._device_command("keyboard", "off"),
            success_msg="Keyboard lighting turned off",
            error_msg="Failed to turn off keyboard lighting",
        )

    def turn_off_lightbar(self):
        if not self.window_available:
            return
        self._lb_on, self._lb_animation = False, None
        self.stop_window_animation()
        self._run_bg_command(
            self._device_command("lightbar", "off"),
            success_msg="Backlight turned off",
            error_msg="Failed to turn off backlight",
        )

    def _run_bg_command(self, cmd, success_msg, error_msg, timeout=60):
        """Enqueue RGB command for sequential processing (thread-safe)."""
        self._ensure_queue_worker()
        self._cmd_queue.put((cmd, success_msg, error_msg, timeout))

    # --- Window / Lightbar ---
    # z13ctl handles lightbar natively; these methods provide tray-level
    # animation that calls z13ctl apply per frame for advanced effects
    # not yet supported by z13ctl's built-in modes.

    def set_window_backlight(self, level):
        if not self.window_available:
            self.notifier.notify_error("Lightbar", "z13ctl not installed")
            return
        if level == 0:
            self.turn_off_lightbar()
        else:
            self._lb_on, self._lb_brightness = True, level
            level_name = {1: "low", 2: "medium", 3: "high"}.get(level, "medium")
            self._run_bg_command(
                self._device_command("lightbar", "brightness", level_name),
                success_msg=f"Backlight brightness set to {level_name}",
                error_msg="Failed to set backlight brightness",
            )

    def set_window_color(self, r, g, b):
        self.stop_window_animation()
        if not self.window_available:
            self.notifier.notify_error("Lightbar", "z13ctl not installed")
            return
        hex_color = f"{r:02x}{g:02x}{b:02x}"
        self.set_lightbar_color(hex_color)

    def stop_window_animation(self):
        if self.window_animation_stop:
            self.window_animation_stop.set()
        if self.window_animation_thread:
            self.window_animation_thread.join(timeout=1)
        self.window_animation_stop = None
        self.window_animation_thread = None

    def start_window_animation(self, anim_type, c1=None, c2=None, speed=2):
        self.stop_window_animation()
        self._lb_animation, self._lb_on = anim_type, True
        speed_name = _SPEED_MAP.get(speed, "normal")
        # Use z13ctl's built-in animation modes when available
        if anim_type == "rainbow":
            self._run_bg_command(
                [
                    self._z13_bin(), "--device", "lightbar", "apply",
                    "--mode", "rainbow", "--speed", speed_name,
                ],
                success_msg="Backlight rainbow activated",
                error_msg="Failed to set backlight animation",
            )
            return
        if anim_type == "breathing":
            color = f"{c1[0]:02x}{c1[1]:02x}{c1[2]:02x}" if c1 else "FFFFFF"
            self._run_bg_command(
                [
                    self._z13_bin(), "--device", "lightbar", "apply",
                    "--mode", "breathe", "--color", color, "--speed", speed_name,
                ],
                success_msg="Backlight breathing activated",
                error_msg="Failed to set backlight animation",
            )
            return
        self.notifier.notify(
            "Backlight", f"Animation: {anim_type.title()}", "success", 2000
        )

    # --- Power linkage: snapshot / battery policy / restore ---

    def snapshot_rgb_state(self):
        return {
            "kb_color": self._kb_color,
            "kb_brightness": self._kb_brightness,
            "kb_animation": self._kb_animation,
            "lb_color": self._lb_color,
            "lb_brightness": self._lb_brightness,
            "lb_animation": self._lb_animation,
            "lb_on": self._lb_on,
        }

    def apply_battery_rgb_policy(self):
        """Battery mode: kill animations, lightbar off, keyboard static low."""
        if not self.is_available():
            return
        if self._lb_on or self._lb_animation:
            self.turn_off_lightbar()
        if self._kb_animation:
            self.set_static_color("keyboard", self._kb_color or "FFFFFF")
            self._kb_animation = None
        if self._kb_brightness > 1:
            self.set_keyboard_brightness(1)

    def restore_rgb_state(self, snap):
        """Re-apply a snapshot taken before battery policy was applied."""
        if not self.is_available():
            return
        if snap["kb_animation"]:
            self.set_keyboard_animation(snap["kb_animation"], c1=snap.get("kb_color"))
        elif snap["kb_color"]:
            self.set_static_color("keyboard", snap["kb_color"])
        if snap["kb_brightness"]:
            self.set_keyboard_brightness(snap["kb_brightness"])
        else:
            self.turn_off_keyboard()
        if snap["lb_on"]:
            if snap["lb_animation"]:
                self.start_window_animation(snap["lb_animation"])
            elif snap["lb_color"]:
                self.set_static_color("lightbar", snap["lb_color"])
            self.set_window_backlight(snap["lb_brightness"] or 2)
        else:
            self.turn_off_lightbar()
