#!/usr/bin/env python3
"""Z13 panel refresh auto-switcher: 60Hz on battery, 180Hz on AC, via Mutter DisplayConfig.

Uses method=1 (temporary/silent apply) so GNOME 50 never pops up a confirmation dialog,
preserves the panel's current resolution, and stays idle when already at the target rate.
"""
import os
import sys

import gi

gi.require_version("Gio", "2.0")
gi.require_version("GLib", "2.0")
from gi.repository import Gio, GLib

DC = "org.gnome.Mutter.DisplayConfig"
DC_PATH = "/org/gnome/Mutter/DisplayConfig"


def _float_env(name, default):
    try:
        v = float(os.environ.get(name, str(default)))
        return v if v > 0 else default
    except (TypeError, ValueError):
        return default


HZ_AC = _float_env("Z13_HZ_AC", 180.0)
HZ_BATT = _float_env("Z13_HZ_BATT", 60.0)
METHOD_TEMPORARY = 1

_session_bus = None
_system_bus = None
pending = None


def get_session_bus():
    global _session_bus
    if _session_bus is None:
        _session_bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
    return _session_bus


def get_system_bus():
    global _system_bus
    if _system_bus is None:
        _system_bus = Gio.bus_get_sync(Gio.BusType.SYSTEM, None)
    return _system_bus


def log(msg):
    print(msg, file=sys.stderr, flush=True)


def get_state():
    res = get_session_bus().call_sync(DC, DC_PATH, DC, "GetCurrentState", None, None, 0, 5000, None)
    u = res.unpack()
    return u[0], u[1], u[2], u[3]


def _monitor_options(m_props):
    if hasattr(m_props, "unpack"):
        m_props = m_props.unpack()
    opts = {}
    if isinstance(m_props, dict):
        if "color-mode" in m_props:
            try:
                opts["color-mode"] = GLib.Variant("u", int(m_props["color-mode"]))
            except (TypeError, ValueError):
                pass
        if "rgb-range" in m_props:
            try:
                opts["rgb-range"] = GLib.Variant("u", int(m_props["rgb-range"]))
            except (TypeError, ValueError):
                pass
    return opts


def set_refresh(target_hz):
    try:
        serial, monitors, logical, props = get_state()
    except Exception as e:
        log(f"GetCurrentState failed: {e}")
        return False

    conn = None
    cur_w = cur_h = cur_hz = None
    cur_vrr = False
    modes = []
    props_by_conn = {}
    for m in monitors:
        c = m[0][0]
        props_by_conn[c] = _monitor_options(m[2] if len(m) > 2 else {})
        if not c.startswith("eDP"):
            continue
        conn = c
        for mode in m[1]:
            m_id, w, h, rr = mode[0], mode[1], mode[2], mode[3]
            flags = mode[6] if len(mode) > 6 else {}
            if hasattr(flags, "unpack"):
                flags = flags.unpack()
            is_vrr = "+vrr" in m_id or "vrr" in m_id
            is_cur = bool(flags.get("is-current"))
            if is_cur:
                cur_w, cur_h, cur_hz, cur_vrr = w, h, rr, is_vrr
            modes.append((m_id, w, h, rr, is_vrr))

    if not conn or cur_w is None:
        log("no active eDP panel found")
        return False

    # Keep current resolution first; prefer VRR mode when available.
    cands = [m for m in modes if m[1] == cur_w and m[2] == cur_h and abs(m[3] - target_hz) < 1.0]
    if not cands:
        cands = [m for m in modes if m[1] == 2560 and m[2] == 1600 and abs(m[3] - target_hz) < 1.0]
    if not cands:
        log(f"no {target_hz:.0f}Hz mode at {cur_w}x{cur_h}")
        return False
    target = next((m for m in cands if m[4]), cands[0])
    mid = target[0]

    if cur_hz is not None and abs(cur_hz - target_hz) < 1.0 and cur_vrr == target[4]:
        log(f"already at {mid} ({cur_w}x{cur_h})")
        return True

    # Rebuild full logical monitor list so external displays and color-mode/rgb-range aren't dropped.
    new_logical = []
    for lm in logical:
        x, y, scale, transform, primary, mon_specs = lm[0], lm[1], lm[2], lm[3], lm[4], lm[5]
        specs = []
        for sp in mon_specs:
            sp_conn = sp[0]
            mon_opts = props_by_conn.get(sp_conn, {})
            if sp_conn == conn:
                specs.append((conn, mid, mon_opts))
            else:
                # Find current mode for other connector
                other_mid = None
                for om in monitors:
                    if om[0][0] == sp_conn:
                        for omode in om[1]:
                            of = omode[6] if len(omode) > 6 else {}
                            if hasattr(of, "unpack"):
                                of = of.unpack()
                            if of.get("is-current"):
                                other_mid = omode[0]
                                break
                if other_mid:
                    specs.append((sp_conn, other_mid, mon_opts))
        if specs:
            new_logical.append((x, y, scale, transform, primary, specs))

    apply_props = {}
    if hasattr(props, "unpack"):
        props = props.unpack()
    if isinstance(props, dict) and "layout-mode" in props:
        try:
            apply_props["layout-mode"] = GLib.Variant("u", int(props["layout-mode"]))
        except (TypeError, ValueError):
            pass
    args = GLib.Variant("(uua(iiduba(ssa{sv}))a{sv})", (serial, METHOD_TEMPORARY, new_logical, apply_props))
    try:
        get_session_bus().call_sync(DC, DC_PATH, DC, "ApplyMonitorsConfig", args, None, 0, 5000, None)
        log(f"set {conn} -> {mid} (was {cur_hz:.1f}Hz)")
        return True
    except Exception as e:
        log(f"ApplyMonitorsConfig failed: {e}")
        return False


def on_battery():
    res = get_system_bus().call_sync(
        "org.freedesktop.UPower", "/org/freedesktop/UPower", "org.freedesktop.DBus.Properties",
        "Get", GLib.Variant("(ss)", ("org.freedesktop.UPower", "OnBattery")), None, 0, 5000, None,
    )
    return res.unpack()[0]


def apply_for_power():
    try:
        batt = on_battery()
    except Exception as e:
        log(f"UPower OnBattery query failed: {e}")
        return False
    ok = bool(set_refresh(HZ_BATT if batt else HZ_AC))
    log(f"power={'battery' if batt else 'ac'} applied={ok}")
    return ok


def on_upower_changed(_conn, _sender, _path, _iface, _signal, params):
    global pending
    iface_name, changed, _ = params.unpack()
    if iface_name != "org.freedesktop.UPower" or "OnBattery" not in changed:
        return
    if pending:
        GLib.source_remove(pending)
    pending = GLib.timeout_add_seconds(3, _fire)


def _fire():
    global pending
    pending = None
    apply_for_power()
    return False


def main():
    get_system_bus().signal_subscribe(
        "org.freedesktop.UPower", "org.freedesktop.DBus.Properties", "PropertiesChanged",
        "/org/freedesktop/UPower", None, Gio.DBusSignalFlags.NONE, on_upower_changed,
    )
    retries = {"n": 0}
    def _initial_apply():
        if apply_for_power() or retries["n"] >= 10:
            return False
        retries["n"] += 1
        return True
    if not apply_for_power():
        GLib.timeout_add_seconds(2, _initial_apply)
    GLib.MainLoop().run()


if __name__ == "__main__":
    if len(sys.argv) == 2 and sys.argv[1] in ("-h", "--help"):
        print("Usage: z13-refresh-switcher.py [--hz RATE]")
        print(f"Daemon mode switches eDP panel between Z13_HZ_AC={HZ_AC:g}Hz (AC) and Z13_HZ_BATT={HZ_BATT:g}Hz (battery).")
        sys.exit(0)
    elif len(sys.argv) == 3 and sys.argv[1] == "--hz":
        try:
            rate = float(sys.argv[2])
        except ValueError:
            log(f"invalid refresh rate: {sys.argv[2]}")
            sys.exit(2)
        sys.exit(0 if set_refresh(rate) else 1)
    elif len(sys.argv) > 1:
        log(f"unknown arguments: {' '.join(sys.argv[1:])} (try --help)")
        sys.exit(2)
    else:
        main()
