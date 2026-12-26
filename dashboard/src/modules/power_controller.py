import json
import re
import shutil
import subprocess
import threading
from pathlib import Path

# Native z13ctl v1.4.5 + Linux 7.0 asus-armoury limits for ROG Flow Z13 (GZ302EA):
#   PL1 (sustained): 28-80W
#   PL2 (short):     32-92W
#   PL3 (fast):      45-93W
# tdp=None hands power limits back to firmware for that stock profile.
POWER_PROFILES = {
    "emergency":   {"z13ctl_profile": "quiet",       "tdp": (28, 32, 45), "force": False},
    "battery":     {"z13ctl_profile": "quiet",       "tdp": (30, 40, 45), "force": False},
    "efficient":   {"z13ctl_profile": "quiet",       "tdp": (35, 45, 50), "force": False},
    "quiet":       {"z13ctl_profile": "quiet",       "tdp": None,         "force": False},
    "balanced":    {"z13ctl_profile": "balanced",    "tdp": (45, 60, 65), "force": False},
    "performance": {"z13ctl_profile": "performance", "tdp": (60, 75, 80), "force": False},
    "gaming":      {"z13ctl_profile": "performance", "tdp": (70, 86, 86), "force": False},
    "maximum":     {"z13ctl_profile": "performance", "tdp": (80, 92, 93), "force": True},
}

_AUTO_CONFIG_FILE = Path.home() / ".config" / "strix-halo" / "auto.conf"
_PROFILE_CACHE_FILE = Path.home() / ".config" / "strix-halo" / "tray-profile.conf"
_Z13CTL_STATE_FILE = Path.home() / ".local" / "state" / "z13ctl" / "state.json"
_CUSTOM_PROFILE_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")

# Tray profile -> power-profiles-daemon profile (amd_pstate EPP control).
_PPD_TARGETS = {
    "emergency": "power-saver",
    "battery": "power-saver",
    "efficient": "power-saver",
    "quiet": "power-saver",
    "balanced": "balanced",
    "performance": "performance",
    "gaming": "performance",
    "maximum": "performance",
}

_ARMOURY_DIR = Path("/sys/class/firmware-attributes/asus-armoury/attributes")


def _read_int(path):
    try:
        return int(Path(path).read_text().strip())
    except Exception:
        return None


def _read_str(path):
    try:
        return Path(path).read_text().strip()
    except Exception:
        return None


def _find_hwmon(target_name):
    try:
        for h in sorted(Path("/sys/class/hwmon").glob("hwmon*")):
            if _read_str(h / "name") == target_name:
                return h
    except Exception:
        pass
    return None


class PowerController:
    """Manages power profiles, TDP (asus-armoury), undervolt, fan curves, and live sysfs telemetry via z13ctl v1.4+."""

    def __init__(self, notifier, display_ctrl=None, rgb_ctrl=None, llm_ctrl=None, muse_ctrl=None, skydive_ctrl=None):
        self.notifier = notifier
        self.display = display_ctrl
        self.rgb = rgb_ctrl
        self.llm = llm_ctrl
        self.muse = muse_ctrl
        self.skydive = skydive_ctrl
        self._sudo_denied = False
        self.available = self.check_available()
        self.current_profile = self._read_current_profile()
        self._auto_enabled = False
        self._auto_stop_llm = False
        self._ac_profile = "performance"
        self._battery_profile = "quiet"
        self._battery_refresh = 60
        self._ac_refresh = 0
        self._last_plugged = None
        self._rgb_snapshot = None
        self._hwmon_cache = {}
        self._lock = threading.RLock()
        self._auto_switch_inflight = False
        self._load_auto_config()

    def _hwmon(self, name):
        p = self._hwmon_cache.get(name)
        if p and p.exists():
            return p
        p = _find_hwmon(name)
        if p:
            self._hwmon_cache[name] = p
        return p

    def check_available(self):
        if not shutil.which("z13ctl"):
            return False
        result = self._run_z13ctl(["z13ctl", "status"], timeout=5, allow_sudo=False)
        return bool(result and result.returncode == 0)

    def refresh_availability(self):
        self.available = self.check_available()
        if self.available:
            self.current_profile = self._read_current_profile()
        return self.available

    def _notify_unavailable(self, action):
        self.notifier.notify(
            "Hardware Control Unavailable",
            f"{action} requires z13ctl daemon running on this device.",
            "warning",
            4000,
        )
        return False

    def _run_z13ctl(self, args, timeout=10, allow_sudo=True):
        try:
            result = subprocess.run(
                args,
                capture_output=True,
                text=True,
                timeout=timeout,
            )
        except Exception:
            result = None
        if result is not None and result.returncode == 0:
            return result
        err_txt = ((result.stderr or "") + "\n" + (result.stdout or "")).lower() if result else ""
        if result is None or any(k in err_txt for k in ("permission", "not permitted", "eacces", "access denied", "must be root")):
            if not allow_sudo and self._sudo_denied:
                return result
            try:
                sudo_res = subprocess.run(
                    ["sudo", "-n"] + args,
                    capture_output=True,
                    text=True,
                    timeout=timeout,
                )
                if sudo_res.returncode == 0:
                    self._sudo_denied = False
                    return sudo_res
                self._sudo_denied = True
                if result is None:
                    return sudo_res
            except Exception:
                self._sudo_denied = True
        return result

    def _result_error(self, result):
        if result is None:
            return "Unable to execute z13ctl"
        detail = result.stderr.strip() or result.stdout.strip() or "Unknown error"
        lowered = detail.lower()
        if (
            "permission" in lowered
            or "password is required" in lowered
            or "not permitted" in lowered
        ):
            detail = (
                f"{detail}\n"
                "Check z13ctl daemon permissions: run 'sudo z13ctl setup' or check group membership."
            )
        return detail

    def _read_z13ctl_state(self):
        try:
            if _Z13CTL_STATE_FILE.exists():
                data = json.loads(_Z13CTL_STATE_FILE.read_text(encoding="utf-8"))
                return data if isinstance(data, dict) else {}
        except Exception:
            pass
        return {}

    def list_custom_profiles(self):
        """Return sorted saved/configured custom z13ctl profile names (zero-subprocess)."""
        names = set()
        state = self._read_z13ctl_state()
        cprofs = state.get("custom_profiles")
        if isinstance(cprofs, dict):
            for k in cprofs:
                if k != "custom" and _CUSTOM_PROFILE_RE.fullmatch(str(k)):
                    names.add(str(k))
        for cand in (self._ac_profile, self._battery_profile, self.current_profile):
            if cand and cand not in POWER_PROFILES and cand != "custom" and _CUSTOM_PROFILE_RE.fullmatch(cand):
                names.add(cand)
        return sorted(names)

    def _read_current_profile(self):
        # Prefer zero-subprocess z13ctl state.json + live sysfs so named custom profiles & stock firmware modes stay accurate
        pl1 = _read_int(_ARMOURY_DIR / "ppt_pl1_spl" / "current_value")
        pl2 = _read_int(_ARMOURY_DIR / "ppt_pl2_sppt" / "current_value")
        pl3 = _read_int(_ARMOURY_DIR / "ppt_pl3_fppt" / "current_value")
        state = self._read_z13ctl_state()
        zprof = state.get("profile")
        if isinstance(zprof, str) and zprof:
            if zprof in ("quiet", "balanced", "performance"):
                return zprof
            if zprof != "custom" and _CUSTOM_PROFILE_RE.fullmatch(zprof):
                return zprof
            if zprof == "custom":
                if pl1 is not None and pl2 is not None and pl3 is not None:
                    for name, spec in POWER_PROFILES.items():
                        if spec["tdp"] == (pl1, pl2, pl3):
                            return name
                if pl1 is not None:
                    for name, spec in POWER_PROFILES.items():
                        if spec["tdp"] and spec["tdp"][0] == pl1:
                            return name
                return "custom"
        if pl1 is not None:
            for name, spec in POWER_PROFILES.items():
                if spec["tdp"] and spec["tdp"][0] == pl1:
                    return name
        pp = _read_str("/sys/firmware/acpi/platform_profile")
        if pp in POWER_PROFILES:
            return pp
        try:
            if _PROFILE_CACHE_FILE.exists():
                val = _PROFILE_CACHE_FILE.read_text().strip()
                if val in POWER_PROFILES or _CUSTOM_PROFILE_RE.fullmatch(val):
                    return val
        except Exception:
            pass
        return "balanced"

    # ------------------------------------------------------------------
    # Direct zero-subprocess sysfs telemetry (<1ms, safe on UI thread)
    # ------------------------------------------------------------------
    def get_live_telemetry(self):
        data = {
            "apu_temp_c": None,
            "gpu_temp_c": None,
            "apu_power_w": None,
            "gpu_busy_pct": None,
            "gtt_used_gib": None,
            "gtt_total_gib": None,
            "fan_cpu_rpm": None,
            "fan_gpu_rpm": None,
            "pl1_w": _read_int(_ARMOURY_DIR / "ppt_pl1_spl" / "current_value"),
            "pl2_w": _read_int(_ARMOURY_DIR / "ppt_pl2_sppt" / "current_value"),
            "pl3_w": _read_int(_ARMOURY_DIR / "ppt_pl3_fppt" / "current_value"),
            "panel_overdrive": _read_int(_ARMOURY_DIR / "panel_overdrive" / "current_value"),
            "boot_sound": _read_int(_ARMOURY_DIR / "boot_sound" / "current_value"),
            "battery_limit": self.get_charge_limit(),
        }

        k10 = self._hwmon("k10temp")
        if k10:
            t = _read_int(k10 / "temp1_input")
            if t is not None:
                data["apu_temp_c"] = round(t / 1000.0)

        amdgpu = self._hwmon("amdgpu")
        if amdgpu:
            t = _read_int(amdgpu / "temp1_input")
            if t is not None:
                data["gpu_temp_c"] = round(t / 1000.0)
                if data["apu_temp_c"] is None:
                    data["apu_temp_c"] = data["gpu_temp_c"]
            p = _read_int(amdgpu / "power1_average")
            if p is None:
                p = _read_int(amdgpu / "power1_input")
            if p is not None:
                data["apu_power_w"] = p / 1_000_000.0

        asus = self._hwmon("asus")
        if asus:
            data["fan_cpu_rpm"] = _read_int(asus / "fan1_input")
            data["fan_gpu_rpm"] = _read_int(asus / "fan2_input")

        try:
            for card in sorted(Path("/sys/class/drm").glob("card*")):
                if not re.fullmatch(r"card\d+", card.name):
                    continue
                dev = card / "device"
                used = _read_int(dev / "mem_info_gtt_used")
                total = _read_int(dev / "mem_info_gtt_total")
                if used is not None and total:
                    data["gtt_used_gib"] = used / (1024 ** 3)
                    data["gtt_total_gib"] = total / (1024 ** 3)
                    data["gpu_busy_pct"] = _read_int(dev / "gpu_busy_percent")
                    break
        except Exception:
            pass

        batt = self.get_battery_info()
        data["battery_pct"] = batt.get("percent")
        data["battery_plugged"] = batt.get("plugged")
        data["battery_status"] = batt.get("status")
        data["battery_power_w"] = batt.get("power_w")
        return data

    # ------------------------------------------------------------------
    # Auto-switch configuration
    # ------------------------------------------------------------------
    def _load_auto_config(self):
        try:
            if _AUTO_CONFIG_FILE.exists():
                for line in _AUTO_CONFIG_FILE.read_text().splitlines():
                    line = line.strip()
                    if not line or line.startswith("#") or "=" not in line:
                        continue
                    k, v = line.split("=", 1)
                    k = k.strip()
                    v = v.split("#", 1)[0].strip().strip('"').strip("'")
                    if k == "AUTO_SWITCH":
                        self._auto_enabled = v.lower() in ("1", "true", "yes")
                    elif k == "AUTO_STOP_LLM":
                        self._auto_stop_llm = v.lower() in ("1", "true", "yes")
                    elif k == "AC_PROFILE":
                        vl = v.lower()
                        if vl in POWER_PROFILES or _CUSTOM_PROFILE_RE.fullmatch(vl):
                            self._ac_profile = vl
                    elif k == "BATTERY_PROFILE":
                        vl = v.lower()
                        if vl in POWER_PROFILES or _CUSTOM_PROFILE_RE.fullmatch(vl):
                            self._battery_profile = vl
                    elif k == "BATTERY_REFRESH":
                        try:
                            self._battery_refresh = int(v)
                        except ValueError:
                            pass
                    elif k == "AC_REFRESH":
                        try:
                            self._ac_refresh = int(v)
                        except ValueError:
                            pass
        except Exception:
            pass

    def _save_auto_config(self):
        try:
            _AUTO_CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True)
            lines = [
                f'AUTO_SWITCH={"1" if self._auto_enabled else "0"}',
                f'AUTO_STOP_LLM={"1" if self._auto_stop_llm else "0"}',
                f"AC_PROFILE={self._ac_profile}",
                f"BATTERY_PROFILE={self._battery_profile}",
                f"BATTERY_REFRESH={self._battery_refresh}",
                f"AC_REFRESH={self._ac_refresh}",
            ]
            _AUTO_CONFIG_FILE.write_text("\n".join(lines) + "\n")
        except Exception:
            pass

    def is_auto_enabled(self):
        return self._auto_enabled

    def set_auto(self, enabled):
        with self._lock:
            self._auto_enabled = bool(enabled)
            self._save_auto_config()
            if enabled:
                self._last_plugged = None
        if enabled:
            threading.Thread(target=self.check_auto_switch, daemon=True).start()
            self.notifier.notify(
                "Auto Switch Enabled",
                f"AC: {self._ac_profile} · Battery: {self._battery_profile}",
                "success",
                3000,
            )
        else:
            self.notifier.notify("Auto Switch Disabled", "Manual profile control active", "info", 2000)

    def is_auto_stop_llm_enabled(self):
        return self._auto_stop_llm

    def set_auto_stop_llm(self, enabled):
        with self._lock:
            self._auto_stop_llm = bool(enabled)
            self._save_auto_config()
        if enabled:
            targets = "Qwen4 + Muse + MiniSkydive" if (self.skydive is not None and self.skydive.is_installed()) else "Qwen4 + Muse"
            state = f"enabled (stops {targets} on battery)"
        else:
            state = "disabled"
        self.notifier.notify("Battery AI Guard", f"Auto-stop local AI {state}", "info", 2500)

    def check_auto_switch_async(self):
        """<1ms sysfs edge detector safe to call on the 3s UI timer; spawns a worker thread only on AC/DC transition."""
        if (not self._auto_enabled and not self._auto_stop_llm) or self._auto_switch_inflight:
            return
        try:
            plugged = self.get_battery_info().get("plugged")
            if plugged is None or plugged == self._last_plugged:
                return
            self._auto_switch_inflight = True
            def _run():
                try:
                    self.check_auto_switch()
                finally:
                    self._auto_switch_inflight = False
            threading.Thread(target=_run, daemon=True).start()
        except Exception:
            self._auto_switch_inflight = False

    def check_auto_switch(self):
        with self._lock:
            if not self._auto_enabled and not self._auto_stop_llm:
                return
            try:
                batt = self.get_battery_info()
                plugged = batt.get("plugged")
                if plugged is None or plugged == self._last_plugged:
                    return
                self._last_plugged = plugged
                if self._auto_enabled:
                    target = self._ac_profile if plugged else self._battery_profile
                    self.set_profile(target)
                    self._apply_auto_refresh(plugged)
                    self._apply_auto_rgb(plugged)
                if not plugged and self._auto_stop_llm:
                    if self.llm is not None and self.llm.available and self.llm.is_running():
                        threading.Thread(target=self.llm.stop, daemon=True).start()
                    if self.muse is not None and self.muse.is_active():
                        threading.Thread(target=lambda: self.muse.service_action("stop"), daemon=True).start()
                    if self.skydive is not None and self.skydive.is_installed() and self.skydive.is_active():
                        threading.Thread(target=lambda: self.skydive.service_action("stop"), daemon=True).start()
            except Exception:
                pass

    def _apply_auto_rgb(self, plugged):
        if self.rgb is None or not self.rgb.is_available():
            return
        if not plugged:
            if self._rgb_snapshot is None:
                self._rgb_snapshot = self.rgb.snapshot_rgb_state()
                self.rgb.apply_battery_rgb_policy()
                self.notifier.notify("Auto Power", "RGB: effects off, keyboard dimmed", "info", 2500)
        elif self._rgb_snapshot is not None:
            self.rgb.restore_rgb_state(self._rgb_snapshot)
            self._rgb_snapshot = None
            self.notifier.notify("Auto Power", "RGB restored", "info", 2000)

    def _apply_auto_refresh(self, plugged):
        if self.display is None or not self.display.available:
            return
        # Avoid competing with the dedicated z13-refresh.service daemon when active.
        try:
            r = subprocess.run(
                ["systemctl", "--user", "is-active", "--quiet", "z13-refresh.service"],
                timeout=2,
            )
            if r.returncode == 0:
                return
        except Exception:
            pass
        if plugged:
            rate = self._ac_refresh or max(self.display.get_refresh_rates() or [0])
        else:
            rate = self._battery_refresh
        if not rate or self.display.get_current_rate() == rate:
            return
        self.display.set_refresh(rate)

    # ------------------------------------------------------------------
    # Profile / TDP / Undervolt / Firmware Controls
    # ------------------------------------------------------------------
    def get_profile_details(self):
        pl1 = _read_int(_ARMOURY_DIR / "ppt_pl1_spl" / "current_value")
        pl2 = _read_int(_ARMOURY_DIR / "ppt_pl2_sppt" / "current_value")
        pl3 = _read_int(_ARMOURY_DIR / "ppt_pl3_fppt" / "current_value")
        if pl1 is not None and pl2 is not None and pl3 is not None:
            return pl1, pl2, pl3
        spec = POWER_PROFILES.get(self.current_profile, {})
        tdp = spec.get("tdp")
        if isinstance(tdp, tuple):
            return tdp
        return (45, 60, 65)

    def _infer_custom_ppd(self, profile):
        state = self._read_z13ctl_state()
        cprofs = state.get("custom_profiles")
        if isinstance(cprofs, dict) and isinstance(cprofs.get(profile), dict):
            tdp = cprofs[profile].get("tdp") or {}
            pl1 = tdp.get("pl1_spl")
            if isinstance(pl1, (int, float)) and pl1 > 0:
                if pl1 <= 35:
                    return "power-saver"
                if pl1 <= 55:
                    return "balanced"
                return "performance"
        return "power-saver" if profile == self._battery_profile else "performance"

    def _apply_platform_profile(self, profile, target=None):
        target = target or _PPD_TARGETS.get(profile)
        if not target or not shutil.which("powerprofilesctl"):
            return False
        for cmd in (
            ["powerprofilesctl", "set", target],
            ["sudo", "-n", "powerprofilesctl", "set", target],
        ):
            try:
                result = subprocess.run(cmd, capture_output=True, text=True, timeout=8)
            except Exception:
                continue
            if result.returncode == 0:
                return True
        return False

    def set_profile(self, profile):
        if not self.available:
            return self._notify_unavailable("Profile changes")
        with self._lock:
            try:
                spec = POWER_PROFILES.get(profile)
                z13_profile = spec["z13ctl_profile"] if spec else profile

                if spec is None:
                    # For custom z13ctl profiles, set PPD BEFORE `z13ctl profile --set` so asus-wmi
                    # does not reset the custom fan curve / TDP immediately afterward.
                    self._apply_platform_profile(profile, target=self._infer_custom_ppd(profile))
                    result = self._run_z13ctl(["z13ctl", "profile", "--set", z13_profile], timeout=20)
                    if not result or result.returncode != 0:
                        self.notifier.notify_error("Profile Switch", self._result_error(result))
                        return False
                    detail = result.stdout.strip()
                    cprof = (self._read_z13ctl_state().get("custom_profiles") or {}).get(profile)
                    if isinstance(cprof, dict):
                        tdp = cprof.get("tdp") or {}
                        uv = (cprof.get("undervolt") or {}).get("cpu_co")
                        if tdp.get("pl1_spl"):
                            detail = f"PL1 {tdp['pl1_spl']}W / PL2 {tdp.get('pl2_sppt', '?')}W / PL3 {tdp.get('fppt', '?')}W"
                            if isinstance(uv, int) and uv != 0:
                                detail += f" · CO {uv}"
                else:
                    result = self._run_z13ctl(["z13ctl", "profile", "--set", z13_profile], timeout=20)
                    if not result or result.returncode != 0:
                        self.notifier.notify_error("Profile Switch", self._result_error(result))
                        return False

                    # Apply PPD/platform_profile BEFORE custom TDP so firmware does not reset PPT limits/fan curves
                    self._apply_platform_profile(profile)

                    detail = result.stdout.strip()
                    if spec["tdp"] is not None:
                        pl1, pl2, pl3 = spec["tdp"]
                        tdp_cmd = [
                            "z13ctl", "tdp",
                            "--set", str(pl1),
                            "--pl2", str(pl2),
                            "--pl3", str(pl3),
                        ]
                        if spec.get("force") or pl1 > 75:
                            tdp_cmd.append("--force")
                        tdp_res = self._run_z13ctl(tdp_cmd, timeout=20)
                        if tdp_res and tdp_res.returncode == 0:
                            detail = f"PL1 {pl1}W / PL2 {pl2}W / PL3 {pl3}W"
                        else:
                            self.notifier.notify_error("TDP Limit", self._result_error(tdp_res))

                self.current_profile = profile
                try:
                    _PROFILE_CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
                    _PROFILE_CACHE_FILE.write_text(profile + "\n")
                except Exception:
                    pass
                self.notifier.notify_profile_change(profile, detail)
                return True
            except Exception as e:
                self.notifier.notify_error("Profile Switch", str(e))
                return False

    def get_undervolt(self):
        if not self.available:
            return None
        res = self._run_z13ctl(["z13ctl", "undervolt", "--get"], timeout=5)
        if res and res.returncode == 0:
            m = re.search(r"CPU:\s*(-?\d+)", res.stdout)
            if m:
                return int(m.group(1))
            if re.search(r"stock\s*\(\s*0\s*\)", res.stdout, re.I):
                return 0
        return None

    def set_undervolt(self, offset):
        if not self.available:
            return self._notify_unavailable("Undervolt")
        offset = int(offset)
        cmd = ["z13ctl", "undervolt", "--reset"] if offset == 0 else ["z13ctl", "undervolt", "--set", str(offset)]
        res = self._run_z13ctl(cmd, timeout=15)
        if res and res.returncode == 0:
            label = "Stock (0)" if offset == 0 else f"CPU CO {offset}"
            self.notifier.notify("Undervolt", label, "success", 2500)
            return True
        self.notifier.notify_error("Undervolt", self._result_error(res))
        return False

    def get_panel_overdrive(self):
        v = _read_int(_ARMOURY_DIR / "panel_overdrive" / "current_value")
        return None if v is None else bool(v)

    def set_panel_overdrive(self, enabled):
        if not self.available:
            return self._notify_unavailable("Panel Overdrive")
        val = "1" if enabled else "0"
        res = self._run_z13ctl(["z13ctl", "paneloverdrive", "--set", val], timeout=10)
        if res and res.returncode == 0:
            self.notifier.notify("Display", f"Panel Overdrive {'On' if enabled else 'Off'}", "success", 2000)
            return True
        self.notifier.notify_error("Panel Overdrive", self._result_error(res))
        return False

    def get_boot_sound(self):
        v = _read_int(_ARMOURY_DIR / "boot_sound" / "current_value")
        return None if v is None else bool(v)

    def set_boot_sound(self, enabled):
        if not self.available:
            return self._notify_unavailable("Boot Sound")
        val = "1" if enabled else "0"
        res = self._run_z13ctl(["z13ctl", "bootsound", "--set", val], timeout=10)
        if res and res.returncode == 0:
            self.notifier.notify("System", f"Boot POST Sound {'On' if enabled else 'Off'}", "success", 2000)
            return True
        self.notifier.notify_error("Boot Sound", self._result_error(res))
        return False

    def get_charge_limit(self):
        for bat in sorted(Path("/sys/class/power_supply").glob("BAT*")):
            val = _read_int(bat / "charge_control_end_threshold")
            if val is not None:
                return val
        return None

    def set_charge_limit(self, limit):
        if not self.available:
            return self._notify_unavailable("Battery limit")
        res = self._run_z13ctl(["z13ctl", "batterylimit", "--set", str(int(limit))], timeout=10)
        if res and res.returncode == 0:
            self.notifier.notify("Battery Limit", f"Charge limit set to {limit}%", "success", 2500)
            return True
        self.notifier.notify_error("Battery Limit", self._result_error(res))
        return False

    def set_fan_curve(self, curve):
        if not self.available:
            return self._notify_unavailable("Fan curve")
        res = self._run_z13ctl(["z13ctl", "fancurve", "--set", curve], timeout=15)
        if res and res.returncode == 0:
            self.notifier.notify("Fan Curve", "Custom curve applied", "success", 2500)
            return True
        self.notifier.notify_error("Fan Curve", self._result_error(res))
        return False

    def reset_fan_curve(self):
        if not self.available:
            return self._notify_unavailable("Fan curve reset")
        res = self._run_z13ctl(["z13ctl", "fancurve", "--reset"], timeout=15)
        if res and res.returncode == 0:
            self.notifier.notify("Fan Curve", "Restored firmware auto fan curve", "success", 2500)
            return True
        self.notifier.notify_error("Fan Curve Reset", self._result_error(res))
        return False

    def get_status(self):
        if not self.available:
            return self._fallback_status()
        res = self._run_z13ctl(["z13ctl", "status"], timeout=8)
        return res.stdout.strip() if res and res.returncode == 0 else self._fallback_status()

    def _fallback_status(self):
        t = self.get_live_telemetry()
        lines = []
        if t["apu_temp_c"] is not None:
            lines.append(f"APU: {t['apu_temp_c']}°C")
        if t["fan_cpu_rpm"] is not None:
            lines.append(f"Fans: {t['fan_cpu_rpm']} RPM")
        return "\n".join(lines) or "Unavailable"

    def get_battery_info(self):
        try:
            any_mains_known = False
            any_mains_online = False
            for ps in sorted(Path("/sys/class/power_supply").glob("*")):
                if ps.name.startswith("BAT") or ps.name.startswith("hid-"):
                    continue
                ptype = (_read_str(ps / "type") or "").lower()
                if ptype in ("mains", "usb", "usb_pd", "usb_c", "usb_pd_drp"):
                    on = _read_int(ps / "online")
                    if on is not None:
                        any_mains_known = True
                        if on == 1:
                            any_mains_online = True
            supplies = sorted(Path("/sys/class/power_supply").glob("BAT*"))
            supplies += [
                s
                for s in sorted(Path("/sys/class/power_supply").glob("*"))
                if not s.name.startswith("BAT") and not s.name.startswith("hid-")
            ]
            for sup in supplies:
                if (sup / "status").exists() and (sup / "capacity").exists():
                    status = (sup / "status").read_text().strip().lower()
                    pct = int((sup / "capacity").read_text().strip())
                    pwr_uw = _read_int(sup / "power_now")
                    plugged = any_mains_online or (status in ("charging", "full", "not charging") if not any_mains_known else status == "charging")
                    return {
                        "percent": pct,
                        "plugged": plugged,
                        "status": status,
                        "power_w": (pwr_uw / 1_000_000.0) if pwr_uw is not None else None,
                    }
        except Exception:
            pass
        return {"percent": None, "plugged": None, "status": "unknown", "power_w": None}
