"""
Shared Dual-Theme Design System & Vector Icons for Strix Halo Command Center (v8.8.5)
Automatically follows system Light / Dark appearance (GNOME gsettings + XDG Portal + Qt StyleHints).
"""
import subprocess
import threading
from pathlib import Path
from threading import Thread

from PyQt6.QtCore import QByteArray, QObject, QRectF, QSize, Qt, pyqtSignal
from PyQt6.QtGui import QIcon, QPainter, QPixmap
from PyQt6.QtWidgets import QApplication, QPushButton

try:
    from PyQt6.QtSvg import QSvgRenderer
except ImportError:
    QSvgRenderer = None


ASSETS_DIR = Path(__file__).resolve().parent.parent.parent / "assets"

_SVG_PATHS = {
    "close": '<path d="M18 6 6 18M6 6l12 12"/>',
    "refresh": '<path d="M21 12a9 9 0 1 1-2.64-6.36"/><path d="M21 3v6h-6"/>',
    "terminal": '<polyline points="4 17 10 11 4 5"/><line x1="12" y1="19" x2="20" y2="19"/>',
    "activity": '<polyline points="22 12 18 12 15 21 9 3 6 12 2 12"/>',
    "cpu": '<rect x="4" y="4" width="16" height="16" rx="2"/><rect x="9" y="9" width="6" height="6"/><path d="M9 1v3M15 1v3M9 20v3M15 20v3M20 9h3M20 14h3M1 9h3M1 14h3"/>',
    "globe": '<circle cx="12" cy="12" r="10"/><line x1="2" y1="12" x2="22" y2="12"/><path d="M12 2a15.3 15.3 0 0 1 4 10 15.3 15.3 0 0 1-4 10 15.3 15.3 0 0 1-4-10 15.3 15.3 0 0 1 4-10z"/>',
    "link": '<path d="M10 13a5 5 0 0 0 7.54.54l3-3a5 5 0 0 0-7.07-7.07l-1.72 1.71"/><path d="M14 11a5 5 0 0 0-7.54-.54l-3 3a5 5 0 0 0 7.07 7.07l1.71-1.71"/>',
    "wrench": '<path d="M14.7 6.3a1 1 0 0 0 0 1.4l1.6 1.6a1 1 0 0 0 1.4 0l3.77-3.77a6 6 0 0 1-7.94 7.94l-6.91 6.91a2.12 2.12 0 0 1-3-3l6.91-6.91a6 6 0 0 1 7.94-7.94l-3.76 3.76z"/>',
    "zap": '<polygon points="13 2 3 14 12 14 11 22 21 10 12 10 13 2"/>',
    "download": '<path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="7 10 12 15 17 10"/><line x1="12" y1="15" x2="12" y2="3"/>',
    "play": '<polygon points="6 4 20 12 6 20 6 4"/>',
    "stop": '<rect x="5" y="5" width="14" height="14" rx="2"/>',
    "external": '<path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"/><polyline points="15 3 21 3 21 9"/><line x1="10" y1="14" x2="21" y2="3"/>',
    "broom": '<path d="M3 6h18"/><path d="M8 6V4h8v2"/><path d="M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6"/>',
    "shield": '<path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/>',
    "sliders": '<line x1="4" y1="21" x2="4" y2="14"/><line x1="4" y1="10" x2="4" y2="3"/><line x1="12" y1="21" x2="12" y2="12"/><line x1="12" y1="8" x2="12" y2="3"/><line x1="20" y1="21" x2="20" y2="16"/><line x1="20" y1="12" x2="20" y2="3"/><line x1="1" y1="14" x2="7" y2="14"/><line x1="9" y1="8" x2="15" y2="8"/><line x1="17" y1="16" x2="23" y2="16"/>',
}


DARK_PALETTE = {
    "mode": "dark",
    "bg": "#0D0F14",
    "shell_border": "#252B3B",
    "header_bg": "#121620",
    "header_border": "#1E2433",
    "stats_bg": "#0F1219",
    "stats_border": "#1B2030",
    "stat_bg": "#161B26",
    "stat_border": "#22293A",
    "stat_hover_bg": "#1C2332",
    "card_bg": "#141822",
    "card_border": "#202738",
    "footer_bg": "#0A0C11",
    "footer_border": "#1A202E",
    "nav_track_bg": "#0A0D13",
    "nav_track_border": "#1F2534",
    "nav_active_bg": "#1E2536",
    "tab_bar_bg": "#10141D",
    "tab_hover_bg": "rgba(255, 255, 255, 0.03)",
    "tab_sel_bg": "rgba(244, 63, 94, 0.06)",
    "text": "#E2E8F0",
    "text_strong": "#F8FAFC",
    "text_sub": "#94A3B8",
    "text_muted": "#64748B",
    "text_dim": "#475569",
    "sub_pill_bg": "#1A202E",
    "sub_pill_border": "#252D3F",
    "btn_bg": "#1B2130",
    "btn_border": "#2A3246",
    "btn_hover_bg": "#242C40",
    "btn_hover_border": "#3E4B68",
    "btn_text": "#CBD5E1",
    "btn_hover_text": "#FFFFFF",
    "btn_dis_bg": "#121620",
    "btn_dis_border": "#1D2332",
    "btn_dis_text": "#475569",
    "input_bg": "#0E1118",
    "input_border": "#262E40",
    "input_text": "#F1F5F9",
    "combo_popup_bg": "#141822",
    "combo_sel_bg": "#252E42",
    "combo_sel_text": "#FFFFFF",
    "console_bg": "#090B0F",
    "console_hdr_bg": "#10131B",
    "console_border": "#1E2433",
    "console_text": "#CBD5E1",
    "accent": "#F43F5E",
    "accent_bg": "rgba(244, 63, 94, 0.15)",
    "accent_border": "rgba(244, 63, 94, 0.55)",
    "accent_text": "#FDA4AF",
    "emerald_bg": "rgba(16, 185, 129, 0.14)",
    "emerald_hover_bg": "rgba(16, 185, 129, 0.25)",
    "emerald_border": "rgba(16, 185, 129, 0.42)",
    "emerald_text": "#34D399",
    "emerald_hover_text": "#D1FAE5",
    "amber_bg": "rgba(245, 158, 11, 0.14)",
    "amber_border": "rgba(245, 158, 11, 0.42)",
    "amber_text": "#FBBF24",
    "warn_banner_bg": "rgba(245, 158, 11, 0.10)",
    "warn_banner_text": "#FCD34D",
    "sky_bg": "rgba(56, 189, 248, 0.15)",
    "sky_hover_bg": "rgba(56, 189, 248, 0.26)",
    "sky_border": "rgba(56, 189, 248, 0.45)",
    "sky_text": "#38BDF8",
    "sky_hover_text": "#E0F2FE",
    "danger_bg": "rgba(244, 63, 94, 0.14)",
    "danger_hover_bg": "rgba(244, 63, 94, 0.26)",
    "danger_border": "rgba(244, 63, 94, 0.48)",
    "danger_text": "#FB7185",
    "danger_hover_text": "#FFE4E6",
    "stopped_bg": "rgba(244, 63, 94, 0.13)",
    "stopped_border": "rgba(244, 63, 94, 0.35)",
    "stopped_text": "#FB7185",
    "swatch_border": "#262E40",
    "swatch_hover": "#F8FAFC",
    "icon_muted": "#94A3B8",
    "icon_dim": "#475569",
    "icon_emerald": "#34D399",
    "icon_accent": "#FB7185",
    "icon_sky": "#38BDF8",
    "chevron": "chevron-down-dark.svg",
}

LIGHT_PALETTE = {
    "mode": "light",
    "bg": "#F3F5F9",
    "shell_border": "#CBD5E1",
    "header_bg": "#FFFFFF",
    "header_border": "#E2E8F0",
    "stats_bg": "#ECF0F6",
    "stats_border": "#E2E8F0",
    "stat_bg": "#FFFFFF",
    "stat_border": "#DCE3EE",
    "stat_hover_bg": "#F8FAFC",
    "card_bg": "#FFFFFF",
    "card_border": "#E2E8F0",
    "footer_bg": "#FAFBFD",
    "footer_border": "#E2E8F0",
    "nav_track_bg": "#EEF2F7",
    "nav_track_border": "#DCE3EE",
    "nav_active_bg": "#FFFFFF",
    "tab_bar_bg": "#F8FAFC",
    "tab_hover_bg": "rgba(15, 23, 42, 0.04)",
    "tab_sel_bg": "rgba(225, 29, 72, 0.06)",
    "text": "#1E293B",
    "text_strong": "#0F172A",
    "text_sub": "#475569",
    "text_muted": "#64748B",
    "text_dim": "#94A3B8",
    "sub_pill_bg": "#F1F5F9",
    "sub_pill_border": "#DCE3EE",
    "btn_bg": "#F4F6FA",
    "btn_border": "#D5DDE8",
    "btn_hover_bg": "#E8EEF6",
    "btn_hover_border": "#94A3B8",
    "btn_text": "#334155",
    "btn_hover_text": "#0F172A",
    "btn_dis_bg": "#F8FAFC",
    "btn_dis_border": "#E2E8F0",
    "btn_dis_text": "#94A3B8",
    "input_bg": "#FFFFFF",
    "input_border": "#CBD5E1",
    "input_text": "#0F172A",
    "combo_popup_bg": "#FFFFFF",
    "combo_sel_bg": "#E2E8F0",
    "combo_sel_text": "#0F172A",
    "console_bg": "#F8FAFC",
    "console_hdr_bg": "#EEF2F7",
    "console_border": "#DCE3EE",
    "console_text": "#1E293B",
    "accent": "#E11D48",
    "accent_bg": "rgba(225, 29, 72, 0.10)",
    "accent_border": "rgba(225, 29, 72, 0.55)",
    "accent_text": "#BE123C",
    "emerald_bg": "rgba(5, 150, 105, 0.11)",
    "emerald_hover_bg": "rgba(5, 150, 105, 0.20)",
    "emerald_border": "rgba(5, 150, 105, 0.42)",
    "emerald_text": "#047857",
    "emerald_hover_text": "#065F46",
    "amber_bg": "rgba(217, 119, 6, 0.12)",
    "amber_border": "rgba(217, 119, 6, 0.45)",
    "amber_text": "#B45309",
    "warn_banner_bg": "rgba(245, 158, 11, 0.12)",
    "warn_banner_text": "#92400E",
    "sky_bg": "rgba(2, 132, 199, 0.11)",
    "sky_hover_bg": "rgba(2, 132, 199, 0.20)",
    "sky_border": "rgba(2, 132, 199, 0.45)",
    "sky_text": "#0369A1",
    "sky_hover_text": "#0C4A6E",
    "danger_bg": "rgba(225, 29, 72, 0.10)",
    "danger_hover_bg": "rgba(225, 29, 72, 0.19)",
    "danger_border": "rgba(225, 29, 72, 0.45)",
    "danger_text": "#BE123C",
    "danger_hover_text": "#881337",
    "stopped_bg": "rgba(225, 29, 72, 0.10)",
    "stopped_border": "rgba(225, 29, 72, 0.35)",
    "stopped_text": "#BE123C",
    "swatch_border": "#CBD5E1",
    "swatch_hover": "#0F172A",
    "icon_muted": "#475569",
    "icon_dim": "#94A3B8",
    "icon_emerald": "#047857",
    "icon_accent": "#BE123C",
    "icon_sky": "#0369A1",
    "chevron": "chevron-down-light.svg",
}


def get_palette(mode="dark"):
    return LIGHT_PALETTE if mode == "light" else DARK_PALETTE


def ensure_chevron_assets():
    """Ensure light & dark chevron SVGs exist on disk for QComboBox QSS."""
    try:
        ASSETS_DIR.mkdir(parents=True, exist_ok=True)
        for fname, color in [("chevron-down-dark.svg", "#94A3B8"), ("chevron-down-light.svg", "#475569")]:
            p = ASSETS_DIR / fname
            if not p.exists():
                p.write_text(
                    f'<svg xmlns="http://www.w3.org/2000/svg" width="12" height="12" viewBox="0 0 24 24" '
                    f'fill="none" stroke="{color}" stroke-width="2.4" stroke-linecap="round" '
                    f'stroke-linejoin="round"><polyline points="6 9 12 15 18 9"/></svg>',
                    encoding="utf-8",
                )
    except Exception:
        pass


def detect_system_theme(allow_qt=True):
    """Detect active GNOME / XDG / Qt system appearance: returns 'dark' or 'light'."""
    # 1. GNOME gsettings color-scheme (authoritative on Ubuntu GNOME)
    try:
        r = subprocess.run(
            ["gsettings", "get", "org.gnome.desktop.interface", "color-scheme"],
            capture_output=True,
            text=True,
            timeout=1.5,
        )
        if r.returncode == 0:
            val = (r.stdout or "").strip().strip("'").strip('"').lower()
            if "dark" in val:
                return "dark"
            if "light" in val:
                return "light"
            # 'default' -> fall through to gtk-theme check
            r2 = subprocess.run(
                ["gsettings", "get", "org.gnome.desktop.interface", "gtk-theme"],
                capture_output=True,
                text=True,
                timeout=1.5,
            )
            if r2.returncode == 0:
                gt = (r2.stdout or "").strip().strip("'").strip('"').lower()
                if "dark" in gt:
                    return "dark"
                if gt:
                    return "light"
    except Exception:
        pass

    # 2. Fallback to Qt6 QStyleHints.colorScheme() (main GUI thread only)
    if allow_qt:
        try:
            app = QApplication.instance()
            if app is not None:
                cs = app.styleHints().colorScheme()
                if cs == Qt.ColorScheme.Dark:
                    return "dark"
                if cs == Qt.ColorScheme.Light:
                    return "light"
        except Exception:
            pass

    return "dark"


class SystemThemeWatcher(QObject):
    """Live watcher emitting changed('light'|'dark') whenever system appearance changes."""

    changed = pyqtSignal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._mode = detect_system_theme()
        self._mode_lock = threading.Lock()
        self._stop = False
        self._proc = None
        self._monitor_alive = False

        app = QApplication.instance()
        if app is not None:
            try:
                app.styleHints().colorSchemeChanged.connect(lambda _: self.refresh())
            except Exception:
                pass

        Thread(target=self._monitor_gsettings, daemon=True).start()

    @property
    def mode(self):
        return self._mode

    @property
    def monitor_alive(self):
        return self._monitor_alive

    def stop(self):
        self._stop = True
        proc = self._proc
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=1.5)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass

    def refresh(self, from_worker=False):
        new_mode = detect_system_theme(allow_qt=not from_worker)
        with self._mode_lock:
            changed = new_mode != self._mode
            if changed:
                self._mode = new_mode
        if changed:
            self.changed.emit(new_mode)
        return new_mode

    def _monitor_gsettings(self):
        proc = None
        try:
            proc = subprocess.Popen(
                ["gsettings", "monitor", "org.gnome.desktop.interface"],
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                bufsize=1,
            )
            self._proc = proc
            self._monitor_alive = True
            for line in proc.stdout:
                if self._stop:
                    break
                if "color-scheme" in line or "gtk-theme" in line:
                    self.refresh(from_worker=True)
        except Exception:
            pass
        finally:
            self._monitor_alive = False
            if proc is not None:
                try:
                    if proc.stdout:
                        proc.stdout.close()
                except Exception:
                    pass
                try:
                    if proc.poll() is None:
                        proc.terminate()
                    proc.wait(timeout=1.5)
                except Exception:
                    try:
                        proc.kill()
                        proc.wait(timeout=1.0)
                    except Exception:
                        pass


def icon_color(role, mode="dark"):
    p = get_palette(mode)
    return {
        "muted": p["icon_muted"],
        "dim": p["icon_dim"],
        "emerald": p["icon_emerald"],
        "accent": p["icon_accent"],
        "sky": p["icon_sky"],
        "text": p["text_strong"],
        "white": "#FFFFFF",
    }.get(role, p["icon_muted"])


_SVG_ICON_CACHE = {}
_SVG_ICON_CACHE_MAX = 256


def clear_svg_icon_cache():
    """Clear the bounded SVG QIcon render cache."""
    _SVG_ICON_CACHE.clear()


def svg_icon(name, color="#94A3B8", size=14):
    """Render a crisp 2x HiDPI stroke SVG QIcon on the fly with bounded caching."""
    if QSvgRenderer is None or name not in _SVG_PATHS:
        return QIcon()
    key = (name, color, size)
    cached = _SVG_ICON_CACHE.get(key)
    if cached is not None:
        return cached
    svg = (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{size}" height="{size}" '
        f'viewBox="0 0 24 24" fill="none" stroke="{color}" '
        f'stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round">'
        f"{_SVG_PATHS[name]}</svg>"
    )
    renderer = QSvgRenderer(QByteArray(svg.encode("utf-8")))
    pm = QPixmap(size * 2, size * 2)
    pm.fill(Qt.GlobalColor.transparent)
    pm.setDevicePixelRatio(2.0)
    painter = QPainter(pm)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    renderer.render(painter, QRectF(0.0, 0.0, float(size), float(size)))
    painter.end()
    icon = QIcon(pm)
    if len(_SVG_ICON_CACHE) >= _SVG_ICON_CACHE_MAX:
        _SVG_ICON_CACHE.clear()
    _SVG_ICON_CACHE[key] = icon
    return icon


def set_themed_icon(btn, icon_name, role="muted", size=12, mode="dark"):
    """Attach an icon spec to a button so retheme_icons() updates it automatically."""
    btn._icon_spec = (icon_name, role, size)
    btn.setIcon(svg_icon(icon_name, icon_color(role, mode), size))
    btn.setIconSize(QSize(size, size))


def retheme_icons(root_widget, mode="dark"):
    """Refresh all SVG icons on buttons under root_widget for the given theme mode."""
    for btn in root_widget.findChildren(QPushButton):
        spec = getattr(btn, "_icon_spec", None)
        if spec:
            name, role, size = spec
            eff_role = "dim" if not btn.isEnabled() else role
            btn.setIcon(svg_icon(name, icon_color(eff_role, mode), size))
            btn.setIconSize(QSize(size, size))
            btn._last_btn_style = None


def _set_btn_style(btn, obj_name, enabled, icon_name, active_role, icon_size, mode):
    """Apply objectName, enabled state, cursor, and themed icon in one atomic step (memoized)."""
    en = bool(enabled)
    key = (obj_name, en, icon_name, active_role, icon_size, mode)
    if (
        getattr(btn, "_last_btn_style", None) == key
        and btn.isEnabled() == en
        and btn.objectName() == obj_name
    ):
        return
    btn._last_btn_style = key
    btn.setEnabled(en)
    btn.setCursor(Qt.CursorShape.PointingHandCursor if en else Qt.CursorShape.ArrowCursor)
    if btn.objectName() != obj_name:
        btn.setObjectName(obj_name)
        btn.style().unpolish(btn)
        btn.style().polish(btn)
    btn._icon_spec = (icon_name, active_role, icon_size)
    eff_role = active_role if en else "dim"
    btn.setIcon(svg_icon(icon_name, icon_color(eff_role, mode), icon_size))
    btn.setIconSize(QSize(icon_size, icon_size))


def sync_service_buttons(start_btn, stop_btn, restart_btn, state, mode="dark", busy=False, avail=True, compact=True):
    """Synchronize Start / Stop / Restart enabled states and semantic highlights with service status.

    - Running ('serving' | 'loading' | 'warning' | 'online'):
        Start   -> disabled (dimmed gray)
        Stop    -> enabled  (rose danger highlight)
        Restart -> enabled  (sky highlight)
    - Stopped:
        Start   -> enabled  (emerald highlight)
        Stop    -> disabled (dimmed gray)
        Restart -> disabled (dimmed gray)
    - Busy / unavailable: all three disabled & dimmed.
    """
    running = state in ("serving", "loading", "warning", "online")
    can_start = avail and (not busy) and (not running)
    can_stop = avail and (not busy) and running
    can_restart = avail and (not busy) and running

    ic_sz = 11 if compact else 12
    neutral = "action_btn" if compact else "btn"
    green = "emerald_btn" if compact else "btn_green"
    danger = "danger_btn" if compact else "btn_danger"
    sky = "sky_btn" if compact else "btn_sky"

    _set_btn_style(start_btn, green if can_start else neutral, can_start, "play", "emerald", ic_sz, mode)
    _set_btn_style(stop_btn, danger if can_stop else neutral, can_stop, "stop", "accent", ic_sz, mode)
    _set_btn_style(restart_btn, sky if can_restart else neutral, can_restart, "refresh", "sky", ic_sz, mode)


def get_dashboard_qss(mode="dark"):
    p = get_palette(mode)
    return f"""
QWidget {{
    color: {p['text']};
    font-family: "Inter", "Noto Sans CJK SC", "Segoe UI", sans-serif;
    font-size: 12px;
}}
QLabel {{
    background-color: transparent;
}}
#root_frame {{
    background-color: {p['bg']};
    border: 1px solid {p['shell_border']};
    border-radius: 12px;
}}
#header {{
    background-color: {p['header_bg']};
    border-top-left-radius: 12px;
    border-top-right-radius: 12px;
    border-bottom: 1px solid {p['header_border']};
}}
#accent_bar {{
    background-color: {p['accent']};
    border-radius: 2px;
}}
#title_label {{
    font-size: 13px;
    font-weight: 700;
    color: {p['text_strong']};
    letter-spacing: 0.4px;
}}
#subtitle_label {{
    font-size: 10px;
    font-weight: 600;
    color: {p['text_muted']};
    background-color: {p['sub_pill_bg']};
    border: 1px solid {p['sub_pill_border']};
    border-radius: 4px;
    padding: 1px 6px;
}}
#nav_track {{
    background-color: {p['nav_track_bg']};
    border: 1px solid {p['nav_track_border']};
    border-radius: 7px;
}}
QPushButton#nav_tab {{
    background-color: transparent;
    border: none;
    border-radius: 5px;
    color: {p['text_muted']};
    font-size: 11px;
    font-weight: 600;
    padding: 4px 11px;
    min-width: 60px;
}}
QPushButton#nav_tab:hover {{
    color: {p['text']};
}}
QPushButton#nav_tab:checked {{
    background-color: {p['nav_active_bg']};
    color: {p['text_strong']};
}}
QPushButton#close_btn {{
    background-color: transparent;
    border: 1px solid transparent;
    border-radius: 6px;
    padding: 0;
}}
QPushButton#close_btn:hover {{
    background-color: {p['accent_bg']};
    border-color: {p['accent_border']};
}}

#stats_bar {{
    background-color: {p['stats_bg']};
    border-bottom: 1px solid {p['stats_border']};
}}
#stat_card, #stat_card_interactive {{
    background-color: {p['stat_bg']};
    border: 1px solid {p['stat_border']};
    border-radius: 8px;
}}
#stat_card_interactive:hover {{
    background-color: {p['stat_hover_bg']};
    border-color: {p['sky_text']};
}}
#stat_label {{
    font-size: 9px;
    font-weight: 600;
    color: {p['text_muted']};
    letter-spacing: 0.7px;
}}
#stat_value {{
    font-size: 12px;
    font-weight: 700;
    color: {p['text_strong']};
    font-family: "JetBrains Mono", "DejaVu Sans Mono", monospace;
}}

#page_wrap {{
    background-color: {p['bg']};
}}
#card {{
    background-color: {p['card_bg']};
    border: 1px solid {p['card_border']};
    border-radius: 9px;
}}
#section_title {{
    font-size: 9px;
    font-weight: 700;
    color: {p['text_muted']};
    letter-spacing: 1.0px;
}}
#svc_name {{
    font-size: 12px;
    font-weight: 700;
    color: {p['text_strong']};
}}
#svc_sub {{
    font-size: 11px;
    color: {p['text_sub']};
    font-family: "JetBrains Mono", "DejaVu Sans Mono", monospace;
}}
#status_pill {{
    font-size: 10px;
    font-weight: 600;
    padding: 0 9px;
    border-radius: 10px;
    background-color: {p['btn_bg']};
    color: {p['text_sub']};
    border: 1px solid {p['btn_border']};
}}
#status_pill[state="serving"] {{
    background-color: {p['emerald_bg']};
    color: {p['emerald_text']};
    border: 1px solid {p['emerald_border']};
}}
#status_pill[state="loading"] {{
    background-color: {p['sky_bg']};
    color: {p['sky_text']};
    border: 1px solid {p['sky_border']};
}}
#status_pill[state="warning"] {{
    background-color: {p['amber_bg']};
    color: {p['amber_text']};
    border: 1px solid {p['amber_border']};
}}
#status_pill[state="stopped"] {{
    background-color: {p['stopped_bg']};
    color: {p['stopped_text']};
    border: 1px solid {p['stopped_border']};
}}

QPushButton#profile_btn {{
    background-color: {p['btn_bg']};
    border: 1px solid {p['btn_border']};
    border-radius: 7px;
    color: {p['btn_text']};
    font-size: 11px;
    font-weight: 600;
    padding: 4px 6px;
}}
QPushButton#profile_btn:hover {{
    background-color: {p['btn_hover_bg']};
    border-color: {p['btn_hover_border']};
    color: {p['btn_hover_text']};
}}
QPushButton#profile_btn:checked {{
    background-color: {p['accent_bg']};
    border: 1px solid {p['accent']};
    color: {p['accent_text']};
}}

QPushButton#pill_btn {{
    background-color: {p['btn_bg']};
    border: 1px solid {p['btn_border']};
    border-radius: 6px;
    color: {p['btn_text']};
    font-size: 11px;
    font-weight: 600;
    padding: 0 9px;
}}
QPushButton#pill_btn:hover {{
    background-color: {p['btn_hover_bg']};
    border-color: {p['btn_hover_border']};
    color: {p['btn_hover_text']};
}}
QPushButton#pill_btn:checked {{
    background-color: {p['accent_bg']};
    border: 1px solid {p['accent']};
    color: {p['accent_text']};
}}
QPushButton#pill_btn:disabled {{
    color: {p['btn_dis_text']};
    background-color: {p['btn_dis_bg']};
    border-color: {p['btn_dis_border']};
}}

QPushButton#action_btn {{
    background-color: {p['btn_bg']};
    border: 1px solid {p['btn_border']};
    border-radius: 6px;
    color: {p['btn_text']};
    font-size: 11px;
    font-weight: 600;
    padding: 0 10px;
}}
QPushButton#action_btn:hover {{
    background-color: {p['btn_hover_bg']};
    border-color: {p['btn_hover_border']};
    color: {p['btn_hover_text']};
}}
QPushButton#action_btn:checked {{
    background-color: {p['sky_bg']};
    border: 1px solid {p['sky_border']};
    color: {p['sky_text']};
}}
QPushButton#action_btn:disabled {{
    background-color: {p['btn_dis_bg']};
    color: {p['btn_dis_text']};
    border-color: {p['btn_dis_border']};
}}

QPushButton#primary_btn {{
    background-color: {p['accent_bg']};
    border: 1px solid {p['accent_border']};
    border-radius: 7px;
    color: {p['accent_text']};
    font-size: 11px;
    font-weight: 600;
    padding: 0 12px;
}}
QPushButton#primary_btn:hover {{
    background-color: {p['accent']};
    border-color: {p['accent']};
    color: #FFFFFF;
}}

QPushButton#emerald_btn {{
    background-color: {p['emerald_bg']};
    border: 1px solid {p['emerald_border']};
    border-radius: 6px;
    color: {p['emerald_text']};
    font-size: 11px;
    font-weight: 600;
    padding: 0 10px;
}}
QPushButton#emerald_btn:hover {{
    background-color: {p['emerald_hover_bg']};
    border-color: {p['emerald_text']};
    color: {p['emerald_hover_text']};
}}
QPushButton#emerald_btn:disabled {{
    background-color: {p['btn_dis_bg']};
    border-color: {p['btn_dis_border']};
    color: {p['btn_dis_text']};
}}

QPushButton#danger_btn {{
    background-color: {p['danger_bg']};
    border: 1px solid {p['danger_border']};
    border-radius: 6px;
    color: {p['danger_text']};
    font-size: 11px;
    font-weight: 600;
    padding: 0 10px;
}}
QPushButton#danger_btn:hover {{
    background-color: {p['danger_hover_bg']};
    border-color: {p['danger_text']};
    color: {p['danger_hover_text']};
}}
QPushButton#danger_btn:disabled {{
    background-color: {p['btn_dis_bg']};
    border-color: {p['btn_dis_border']};
    color: {p['btn_dis_text']};
}}
QPushButton#live_active_btn {{
    background-color: #E11D48;
    border: 1px solid #FB7185;
    border-radius: 6px;
    color: #FFFFFF;
    font-size: 11px;
    font-weight: 700;
    padding: 0 10px;
}}
QPushButton#live_active_btn:hover {{
    background-color: #BE123C;
    border-color: #FECDD3;
}}
QPushButton#live_active_btn:disabled {{
    background-color: {p['btn_dis_bg']};
    border-color: {p['btn_dis_border']};
    color: {p['btn_dis_text']};
}}

QPushButton#sky_btn {{
    background-color: {p['sky_bg']};
    border: 1px solid {p['sky_border']};
    border-radius: 6px;
    color: {p['sky_text']};
    font-size: 11px;
    font-weight: 600;
    padding: 0 10px;
}}
QPushButton#sky_btn:hover {{
    background-color: {p['sky_hover_bg']};
    border-color: {p['sky_text']};
    color: {p['sky_hover_text']};
}}
QPushButton#sky_btn:disabled {{
    background-color: {p['btn_dis_bg']};
    border-color: {p['btn_dis_border']};
    color: {p['btn_dis_text']};
}}

QLineEdit#curve_input {{
    background-color: {p['input_bg']};
    border: 1px solid {p['input_border']};
    border-radius: 6px;
    color: {p['input_text']};
    padding: 4px 10px;
    font-size: 11px;
    font-family: "JetBrains Mono", "DejaVu Sans Mono", monospace;
}}
QLineEdit#curve_input:focus {{
    border-color: {p['accent']};
}}

#rgb_zone_label {{
    font-size: 10px;
    font-weight: 600;
    color: {p['text_muted']};
    letter-spacing: 0.4px;
}}

#footer {{
    background-color: {p['footer_bg']};
    border-top: 1px solid {p['footer_border']};
    border-bottom-left-radius: 12px;
    border-bottom-right-radius: 12px;
}}
QPushButton#footer_btn {{
    background-color: {p['card_bg']};
    border: 1px solid {p['btn_border']};
    border-radius: 6px;
    color: {p['btn_text']};
    padding: 3px 10px;
    font-size: 11px;
    font-weight: 600;
}}
QPushButton#footer_btn:hover {{
    background-color: {p['btn_hover_bg']};
    border-color: {p['btn_hover_border']};
    color: {p['btn_hover_text']};
}}
QPushButton#footer_btn:checked {{
    background-color: {p['accent_bg']};
    border-color: {p['accent']};
    color: {p['accent_text']};
}}
#ver_label {{
    font-size: 10px;
    font-weight: 600;
    color: {p['text_dim']};
    font-family: "JetBrains Mono", "DejaVu Sans Mono", monospace;
}}
"""


def get_dialog_qss(mode="dark"):
    ensure_chevron_assets()
    p = get_palette(mode)
    chevron_path = str(ASSETS_DIR / p["chevron"])
    return f"""
QDialog {{
    background-color: {p['bg']};
    color: {p['text']};
    font-family: "Inter", "Noto Sans CJK SC", "Segoe UI", sans-serif;
    font-size: 12px;
}}
QLabel {{
    background-color: transparent;
}}
#dlg_header {{
    background-color: {p['header_bg']};
    border-bottom: 1px solid {p['header_border']};
}}
#accent_bar {{
    background-color: {p['accent']};
    border-radius: 2px;
}}
#dlg_title {{
    font-size: 13px;
    font-weight: 700;
    color: {p['text_strong']};
    letter-spacing: 0.4px;
}}
#dlg_sub {{
    font-size: 10px;
    font-weight: 600;
    color: {p['text_muted']};
}}
QPushButton#close_btn {{
    background-color: transparent;
    border: 1px solid transparent;
    border-radius: 6px;
    padding: 0;
}}
QPushButton#close_btn:hover {{
    background-color: {p['accent_bg']};
    border-color: {p['accent_border']};
}}

QTabWidget::pane {{
    border: none;
    border-top: 1px solid {p['header_border']};
    background-color: {p['bg']};
    top: -1px;
}}
QTabBar {{
    background-color: {p['tab_bar_bg']};
}}
QTabBar::tab {{
    background-color: transparent;
    color: {p['text_muted']};
    padding: 10px 20px;
    border: none;
    border-bottom: 2px solid transparent;
    font-weight: 600;
    font-size: 12px;
}}
QTabBar::tab:hover {{
    color: {p['text']};
    background-color: {p['tab_hover_bg']};
}}
QTabBar::tab:selected {{
    color: {p['text_strong']};
    border-bottom: 2px solid {p['accent']};
    background-color: {p['tab_sel_bg']};
}}

#card {{
    background-color: {p['card_bg']};
    border: 1px solid {p['card_border']};
    border-radius: 10px;
}}
#card_title {{
    font-size: 9px;
    font-weight: 700;
    color: {p['text_muted']};
    letter-spacing: 1.0px;
}}
#kv_key {{
    color: {p['text_muted']};
    font-size: 11px;
    font-weight: 500;
}}
#kv_val {{
    color: {p['text_strong']};
    font-size: 11px;
    font-weight: 600;
    font-family: "JetBrains Mono", "DejaVu Sans Mono", monospace;
}}

#badge {{
    font-size: 11px;
    font-weight: 600;
    padding: 3px 10px;
    border-radius: 11px;
    background-color: {p['btn_bg']};
    color: {p['text_sub']};
    border: 1px solid {p['btn_border']};
}}
#badge[state="serving"] {{
    background-color: {p['emerald_bg']};
    color: {p['emerald_text']};
    border: 1px solid {p['emerald_border']};
}}
#badge[state="warning"] {{
    background-color: {p['amber_bg']};
    color: {p['amber_text']};
    border: 1px solid {p['amber_border']};
}}
#badge[state="loading"] {{
    background-color: {p['sky_bg']};
    color: {p['sky_text']};
    border: 1px solid {p['sky_border']};
}}
#badge[state="stopped"] {{
    background-color: {p['stopped_bg']};
    color: {p['stopped_text']};
    border: 1px solid {p['stopped_border']};
}}

#warn_banner {{
    background-color: {p['warn_banner_bg']};
    border: 1px solid {p['amber_border']};
    border-radius: 8px;
    color: {p['warn_banner_text']};
    padding: 9px 12px;
    font-size: 11px;
}}

QPushButton#btn {{
    background-color: {p['btn_bg']};
    border: 1px solid {p['btn_border']};
    border-radius: 7px;
    color: {p['btn_text']};
    padding: 0 12px;
    font-size: 11px;
    font-weight: 600;
}}
QPushButton#btn:hover {{
    background-color: {p['btn_hover_bg']};
    border-color: {p['btn_hover_border']};
    color: {p['btn_hover_text']};
}}
QPushButton#btn:disabled {{
    color: {p['btn_dis_text']};
    background-color: {p['btn_dis_bg']};
    border-color: {p['btn_dis_border']};
}}
QPushButton#btn:checked {{
    background-color: {p['accent_bg']};
    border: 1px solid {p['accent']};
    color: {p['accent_text']};
}}

QPushButton#btn_green {{
    background-color: {p['emerald_bg']};
    border: 1px solid {p['emerald_border']};
    border-radius: 7px;
    color: {p['emerald_text']};
    padding: 0 14px;
    font-size: 11px;
    font-weight: 600;
}}
QPushButton#btn_green:hover {{
    background-color: {p['emerald_hover_bg']};
    border-color: {p['emerald_text']};
    color: {p['emerald_hover_text']};
}}
QPushButton#btn_green:disabled {{
    background-color: {p['btn_dis_bg']};
    color: {p['btn_dis_text']};
    border-color: {p['btn_dis_border']};
}}

QPushButton#btn_danger {{
    background-color: {p['danger_bg']};
    border: 1px solid {p['danger_border']};
    border-radius: 7px;
    color: {p['danger_text']};
    padding: 0 13px;
    font-size: 11px;
    font-weight: 600;
}}
QPushButton#btn_danger:hover {{
    background-color: {p['danger_hover_bg']};
    border-color: {p['danger_text']};
    color: {p['danger_hover_text']};
}}
QPushButton#btn_danger:disabled {{
    background-color: {p['btn_dis_bg']};
    color: {p['btn_dis_text']};
    border-color: {p['btn_dis_border']};
}}

QPushButton#btn_sky {{
    background-color: {p['sky_bg']};
    border: 1px solid {p['sky_border']};
    border-radius: 7px;
    color: {p['sky_text']};
    padding: 0 13px;
    font-size: 11px;
    font-weight: 600;
}}
QPushButton#btn_sky:hover {{
    background-color: {p['sky_hover_bg']};
    border-color: {p['sky_text']};
    color: {p['sky_hover_text']};
}}
QPushButton#btn_sky:disabled {{
    background-color: {p['btn_dis_bg']};
    color: {p['btn_dis_text']};
    border-color: {p['btn_dis_border']};
}}

QPushButton#btn_accent {{
    background-color: {p['accent_bg']};
    border: 1px solid {p['accent_border']};
    border-radius: 7px;
    color: {p['accent_text']};
    padding: 0 14px;
    font-size: 11px;
    font-weight: 600;
}}
QPushButton#btn_accent:hover {{
    background-color: {p['accent']};
    border-color: {p['accent']};
    color: #FFFFFF;
}}

QComboBox {{
    background-color: {p['input_bg']};
    border: 1px solid {p['input_border']};
    border-radius: 7px;
    color: {p['input_text']};
    padding: 5px 28px 5px 10px;
    font-size: 11px;
    font-weight: 500;
}}
QComboBox:hover {{
    border-color: {p['btn_hover_border']};
}}
QComboBox::drop-down {{
    subcontrol-origin: padding;
    subcontrol-position: center right;
    width: 24px;
    border: none;
}}
QComboBox::down-arrow {{
    image: url("{Path(chevron_path).as_posix()}");
    width: 12px;
    height: 12px;
}}
QComboBox QAbstractItemView {{
    background-color: {p['combo_popup_bg']};
    color: {p['text']};
    selection-background-color: {p['combo_sel_bg']};
    selection-color: {p['combo_sel_text']};
    border: 1px solid {p['card_border']};
    padding: 4px;
    outline: 0;
}}

#console_wrap {{
    background-color: {p['console_bg']};
    border: 1px solid {p['console_border']};
    border-radius: 9px;
}}
#console_hdr {{
    background-color: {p['console_hdr_bg']};
    border-top-left-radius: 8px;
    border-top-right-radius: 8px;
    border-bottom: 1px solid {p['console_border']};
}}
QPlainTextEdit#console {{
    background-color: {p['console_bg']};
    color: {p['console_text']};
    border: none;
    border-bottom-left-radius: 8px;
    border-bottom-right-radius: 8px;
    font-family: "JetBrains Mono", "DejaVu Sans Mono", monospace;
    font-size: 11px;
    padding: 8px;
}}

#metric_card {{
    background-color: {p['stat_bg']};
    border: 1px solid {p['stat_border']};
    border-radius: 9px;
}}
#metric_val {{
    font-size: 16px;
    font-weight: 700;
    color: {p['text_strong']};
    font-family: "JetBrains Mono", "DejaVu Sans Mono", monospace;
}}
#metric_sub {{
    font-size: 10px;
    color: {p['text_muted']};
}}
#llm_footer {{
    background-color: {p['footer_bg']};
    border-top: 1px solid {p['footer_border']};
}}
"""
