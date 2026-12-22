import threading

try:
    import gi

    gi.require_version("Gio", "2.0")
    gi.require_version("GLib", "2.0")
    from gi.repository import Gio, GLib
    _GI_AVAILABLE = True
except (ImportError, ValueError):
    Gio = None
    GLib = None
    _GI_AVAILABLE = False

_DBUS_NAME = "org.gnome.Mutter.DisplayConfig"
_DBUS_PATH = "/org/gnome/Mutter/DisplayConfig"


class DisplayController:
    """Controls internal panel refresh rate via GNOME Mutter DisplayConfig (preserves external displays)."""

    def __init__(self, notifier):
        self.notifier = notifier
        self._lock = threading.RLock()
        self._proxy = None
        self._serial = 0
        self._props_by_conn = {}
        self.available = self.check_available()

    def _get_proxy(self):
        if not _GI_AVAILABLE:
            raise RuntimeError("PyGObject (gi) is not installed")
        with self._lock:
            if self._proxy is None:
                bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
                self._proxy = Gio.DBusProxy.new_sync(
                    bus,
                    Gio.DBusProxyFlags.NONE,
                    None,
                    _DBUS_NAME,
                    _DBUS_PATH,
                    _DBUS_NAME,
                    None,
                )
            return self._proxy

    def check_available(self):
        if not _GI_AVAILABLE:
            return False
        try:
            with self._lock:
                proxy = self._get_proxy()
                result = proxy.call_sync("GetCurrentState", None, Gio.DBusCallFlags.NONE, 3000, None)
                return result is not None
        except Exception:
            return False

    def refresh_availability(self):
        self.available = self.check_available()
        return self.available

    def get_state(self):
        with self._lock:
            proxy = self._get_proxy()
            result = proxy.call_sync("GetCurrentState", None, Gio.DBusCallFlags.NONE, 3000, None)
            serial, monitors, logical, props = result.unpack()
            self._serial = serial
            if hasattr(props, "unpack"):
                props = props.unpack()
            self._layout_mode = None
            if isinstance(props, dict) and "layout-mode" in props:
                try:
                    self._layout_mode = int(props["layout-mode"])
                except (TypeError, ValueError):
                    self._layout_mode = None

            panel = None
            modes = []
            current_modes_by_conn = {}
            props_by_conn = {}
            for monitor in monitors:
                info, monitor_modes, mp = monitor
                connector = info[0]
                if hasattr(mp, "unpack"):
                    mp = mp.unpack()
                opts = {}
                if isinstance(mp, dict):
                    if "color-mode" in mp:
                        try:
                            opts["color-mode"] = GLib.Variant("u", int(mp["color-mode"]))
                        except (TypeError, ValueError):
                            pass
                    if "rgb-range" in mp:
                        try:
                            opts["rgb-range"] = GLib.Variant("u", int(mp["rgb-range"]))
                        except (TypeError, ValueError):
                            pass
                props_by_conn[connector] = opts
                for m in monitor_modes:
                    mode_id, w, h, rate, _pref_scale, _scales, flags = m
                    if hasattr(flags, "unpack"):
                        flags = flags.unpack()
                    is_current = bool(flags.get("is-current", False))
                    if is_current:
                        current_modes_by_conn[connector] = mode_id
                    if connector.startswith("eDP"):
                        panel = connector
                        modes.append({
                            "id": mode_id,
                            "w": w,
                            "h": h,
                            "rate": round(float(rate)),
                            "is_current": is_current,
                            "is_preferred": bool(flags.get("is-preferred", False)),
                            "vrr": "+vrr" in mode_id,
                        })
            self._props_by_conn = props_by_conn
            return panel, modes, logical, serial, current_modes_by_conn

    def get_refresh_rates(self):
        try:
            panel, modes, _logical, _serial, _cm = self.get_state()
            if panel is None:
                return []
            current = next((m for m in modes if m["is_current"]), None)
            if current is None:
                return []
            return sorted(
                {m["rate"] for m in modes if (m["w"], m["h"]) == (current["w"], current["h"])},
                reverse=True,
            )
        except Exception:
            return []

    def get_current_rate(self):
        try:
            _panel, modes, _logical, _serial, _cm = self.get_state()
            current = next((m for m in modes if m["is_current"]), None)
            return current["rate"] if current else None
        except Exception:
            return None

    def set_refresh(self, rate):
        """Switch eDP panel to `rate` Hz silently (method=1) while keeping all external monitors intact."""
        try:
            with self._lock:
                panel, modes, logical, serial, cur_by_conn = self.get_state()
                if panel is None or not logical:
                    return False
                current = next((m for m in modes if m["is_current"]), None)
                if current is None:
                    return False
                candidates = [
                    m for m in modes
                    if (m["w"], m["h"]) == (current["w"], current["h"]) and m["rate"] == int(rate)
                ]
                if not candidates:
                    self.notifier.notify("Display", f"{rate} Hz not available on this panel", "warning", 3000)
                    return False
                target = next((m for m in candidates if m["vrr"]), candidates[0])
                if current["rate"] == int(rate) and current["vrr"] == target["vrr"]:
                    return True

                props_by_conn = dict(getattr(self, "_props_by_conn", {}))
                new_logical = []
                for lm in logical:
                    x, y, scale, transform, primary, mon_specs = lm[0], lm[1], lm[2], lm[3], lm[4], lm[5]
                    specs = []
                    for sp in mon_specs:
                        sp_conn = sp[0]
                        mon_opts = props_by_conn.get(sp_conn, {})
                        if sp_conn == panel:
                            specs.append((panel, target["id"], mon_opts))
                        elif sp_conn in cur_by_conn:
                            specs.append((sp_conn, cur_by_conn[sp_conn], mon_opts))
                    if specs:
                        new_logical.append((x, y, scale, transform, primary, specs))

                apply_props = {}
                if getattr(self, "_layout_mode", None) is not None:
                    apply_props["layout-mode"] = GLib.Variant("u", self._layout_mode)
                args = GLib.Variant("(uua(iiduba(ssa{sv}))a{sv})", (serial, 1, new_logical, apply_props))
                proxy = self._get_proxy()
                proxy.call_sync("ApplyMonitorsConfig", args, Gio.DBusCallFlags.NONE, 5000, None)
            self.notifier.notify("Display", f"Panel {current['rate']} → {rate} Hz", "success", 2500)
            return True
        except Exception as e:
            self.notifier.notify_error("Display Refresh", str(e))
            return False
