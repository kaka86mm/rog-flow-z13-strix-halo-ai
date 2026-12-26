#!/usr/bin/env python3
"""
Strix Halo Command Center — Precision Adaptive Edition (v8.8.6)
Unified Dashboard and System Tray Controller for ASUS ROG Flow Z13 (GZ302EA).
Native z13ctl (asus-armoury) + gufo DFlash2 + libosmos Muse + Ops Maintenance +
Auto System Light/Dark Theme + Live Bilingual (简体中文 / English) UI.
"""
import fcntl
import os
import signal
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Thread

from PyQt6.QtCore import QObject, QSize, QTimer, Qt, pyqtSignal
from PyQt6.QtGui import QAction, QActionGroup, QColor, QCursor, QIcon, QPainter, QPixmap
from PyQt6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QColorDialog,
    QDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QSystemTrayIcon,
    QVBoxLayout,
    QWidget,
)

try:
    from PyQt6.QtSvg import QSvgRenderer
except ImportError:
    QSvgRenderer = None

try:
    from PyQt6.QtNetwork import QLocalServer, QLocalSocket
except ImportError:
    QLocalServer = None
    QLocalSocket = None

sys.path.append(os.path.dirname(os.path.abspath(__file__)))
from modules.config import ConfigManager
from modules.display_controller import DisplayController
from modules.i18n import I18nManager
from modules.llm_controller import LLMController, LLM_MODEL_ID
from modules.notifications import NotificationManager
from modules.ops_controller import OpsManager
from modules.ops_dialog import OpsLogsDialog, OpsMaintenanceDialog
from modules.power_controller import POWER_PROFILES, PowerController
from modules.rgb_controller import RGBController
from modules.ui_theme import (
    SystemThemeWatcher,
    _set_btn_style,
    clear_svg_icon_cache,
    detect_system_theme,
    get_dashboard_qss,
    get_dialog_qss,
    get_palette,
    icon_color,
    retheme_icons,
    set_themed_icon,
    svg_icon,
    sync_service_buttons,
)

def _load_version():
    try:
        v = (Path(__file__).resolve().parent.parent / "VERSION").read_text(encoding="utf-8").strip()
        if v:
            return v
    except Exception:
        pass
    return "8.8.6"


TRAY_ICON_SIZE = 24
VERSION = _load_version()

DASHBOARD_WINDOW_TITLE = "Strix Halo Command Center"
DASHBOARD_WINDOW_ROLE = "strix-halo-dashboard"
RGB_COLOR_PRESETS = [
    ("Ice", "7FDBFF"),
    ("Mint", "34D399"),
    ("Amber", "FBBF24"),
    ("Orange", "FB923C"),
    ("Coral", "F87171"),
    ("Rose", "F43F5E"),
    ("Violet", "A78BFA"),
    ("White", "F8FAFC"),
]
UNDERVOLT_PRESETS = [0, -10, -15, -20, -25, -30]


class _DictRelay(QObject):
    got = pyqtSignal(dict)


class _TextRelay(QObject):
    got = pyqtSignal(str)


class _BoolRelay(QObject):
    done = pyqtSignal(bool)


def _safe_emit(relay, sig_name, *args):
    try:
        getattr(relay, sig_name).emit(*args)
    except RuntimeError:
        pass


def _fmt_duration(secs):
    if secs is None:
        return "--"
    secs = int(secs)
    d, secs = divmod(secs, 86400)
    h, secs = divmod(secs, 3600)
    m, _ = divmod(secs, 60)
    if d:
        return f"{d}d {h}h {m}m"
    if h:
        return f"{h}h {m}m"
    return f"{m}m"


def _set_pill(lbl, text, state):
    key = (text, state)
    if getattr(lbl, "_last_pill_state", None) == key:
        return
    lbl._last_pill_state = key
    if lbl.text() != text:
        lbl.setText(text)
    if lbl.property("state") != state:
        lbl.setProperty("state", state)
        lbl.style().unpolish(lbl)
        lbl.style().polish(lbl)


def _icon_btn(text, obj_name="action_btn", icon_name=None, role="muted", height=26, checkable=False, mode="dark"):
    b = QPushButton(text)
    b.setObjectName(obj_name)
    b.setFixedHeight(height)
    b.setCheckable(checkable)
    b.setCursor(Qt.CursorShape.PointingHandCursor)
    if icon_name:
        set_themed_icon(b, icon_name, role, 12, mode)
    return b


class LLMLogsDialog(OpsLogsDialog):
    """Scrollable live log viewer for the gufo-flashnext container."""

    def __init__(self, llm_ctrl, parent=None, theme_watcher=None, i18n=None):
        super().__init__(
            "AI Engine Logs (gufo-flashnext)",
            lambda: llm_ctrl.get_logs(160),
            parent,
            theme_watcher=theme_watcher,
            i18n=i18n,
        )


class LLMMetricsDialog(QDialog):
    """Live runtime metrics, speculative decode stats, logs, and 1-click benchmark for gufo."""

    def __init__(self, llm_ctrl, parent=None, theme_watcher=None, i18n=None):
        super().__init__(parent)
        self.llm = llm_ctrl
        self._theme_watcher = theme_watcher
        self._i18n = i18n or I18nManager(self)
        self._theme_mode = theme_watcher.mode if theme_watcher else detect_system_theme()
        self._closed = False
        self._fetching = False
        self._benching = False
        self.setWindowTitle(self._i18n.t("llm_win_title"))
        self.setWindowFlags(Qt.WindowType.Dialog | Qt.WindowType.WindowStaysOnTopHint)
        self.setMinimumWidth(640)

        self._relay = _DictRelay()
        self._relay.got.connect(self._apply)
        self._bench_relay = _TextRelay()
        self._bench_relay.got.connect(self._apply_bench)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        root.addWidget(self._build_header())

        body = QVBoxLayout()
        body.setContentsMargins(16, 14, 16, 12)
        body.setSpacing(12)
        body.addWidget(self._build_cards())
        body.addWidget(self._build_detail(self._i18n.t("llm_sec_engine"), [
            ("engine_info", self._i18n.t("llm_r_engine")),
            ("hw_flags", self._i18n.t("llm_r_hw")),
            ("requests", self._i18n.t("llm_r_inflight")),
            ("deferred", self._i18n.t("llm_r_deferred")),
            ("kv_ratio", self._i18n.t("llm_r_kv")),
            ("context_length", self._i18n.t("llm_r_ctx")),
        ]))
        body.addWidget(self._build_detail(self._i18n.t("llm_sec_tokens"), [
            ("predict_total", self._i18n.t("llm_r_gen")),
            ("prompt_total", self._i18n.t("llm_r_prefill")),
            ("predict_tps_last", self._i18n.t("llm_r_dec_tps")),
            ("prompt_tps_last", self._i18n.t("llm_r_pre_tps")),
            ("spec_stats", self._i18n.t("llm_r_draft")),
            ("spec_tpr", self._i18n.t("llm_r_tpr")),
        ]))

        self._bench_lbl = QLabel("")
        self._bench_lbl.setObjectName("badge")
        self._bench_lbl.setVisible(False)
        body.addWidget(self._bench_lbl)
        root.addLayout(body)
        root.addWidget(self._build_footer())

        self.apply_theme(self._theme_mode)
        if self._theme_watcher is not None:
            self._theme_watcher.changed.connect(self.apply_theme)
        self.finished.connect(self._on_finished)
        self.adjustSize()

        self._timer = QTimer(self)
        self._timer.timeout.connect(self._refresh)
        self._timer.start(2000)
        self._refresh()

    def _on_finished(self):
        self._closed = True
        self._timer.stop()
        if self._theme_watcher is not None:
            try:
                self._theme_watcher.changed.disconnect(self.apply_theme)
            except Exception:
                pass

    def apply_theme(self, mode):
        if self._closed:
            return
        self._theme_mode = mode
        self.setStyleSheet(get_dialog_qss(mode))
        retheme_icons(self, mode)

    def _build_header(self):
        header = QFrame()
        header.setObjectName("dlg_header")
        hbox = QHBoxLayout(header)
        hbox.setContentsMargins(18, 12, 14, 12)
        hbox.setSpacing(10)

        bar = QFrame()
        bar.setObjectName("accent_bar")
        bar.setFixedSize(3, 18)
        hbox.addWidget(bar)

        self._status_pill = QLabel(f"●  {self._i18n.t('st_loading')}")
        self._status_pill.setObjectName("badge")
        hbox.addWidget(self._status_pill)

        self._model_txt = QLabel("gufo")
        self._model_txt.setObjectName("kv_val")
        hbox.addWidget(self._model_txt)
        hbox.addStretch()

        close_btn = QPushButton()
        close_btn.setObjectName("close_btn")
        set_themed_icon(close_btn, "close", "muted", 14, self._theme_mode)
        close_btn.setFixedSize(28, 28)
        close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        close_btn.clicked.connect(self.accept)
        hbox.addWidget(close_btn)
        return header

    def _metric_card(self, label):
        card = QFrame()
        card.setObjectName("metric_card")
        card.setMinimumHeight(74)
        vbox = QVBoxLayout(card)
        vbox.setContentsMargins(12, 10, 12, 10)
        vbox.setSpacing(3)
        lbl = QLabel(label)
        lbl.setObjectName("card_title")
        val = QLabel("--")
        val.setObjectName("metric_val")
        sub = QLabel(" ")
        sub.setObjectName("metric_sub")
        vbox.addWidget(lbl)
        vbox.addWidget(val)
        vbox.addWidget(sub)
        card._value = val
        card._sub = sub
        return card

    def _build_cards(self):
        wrap = QWidget()
        hbox = QHBoxLayout(wrap)
        hbox.setContentsMargins(0, 0, 0, 0)
        hbox.setSpacing(10)
        self._cards = {}
        for key, tkey in [
            ("gpu", "llm_card_gpu"),
            ("predict_tps", "llm_card_decode"),
            ("cache", "llm_card_cache"),
            ("power_up", "llm_card_power"),
        ]:
            card = self._metric_card(self._i18n.t(tkey))
            self._cards[key] = card
            hbox.addWidget(card)
        return wrap

    def _build_detail(self, title, rows):
        section = QFrame()
        section.setObjectName("card")
        vbox = QVBoxLayout(section)
        vbox.setContentsMargins(14, 12, 14, 12)
        vbox.setSpacing(8)

        ttl = QLabel(title)
        ttl.setObjectName("card_title")
        vbox.addWidget(ttl)

        grid = QGridLayout()
        grid.setHorizontalSpacing(16)
        grid.setVerticalSpacing(6)
        self._rows = getattr(self, "_rows", {})
        for i, (key, label) in enumerate(rows):
            lbl = QLabel(label)
            lbl.setObjectName("kv_key")
            val = QLabel("--")
            val.setObjectName("kv_val")
            grid.addWidget(lbl, i // 2, (i % 2) * 2)
            grid.addWidget(val, i // 2, (i % 2) * 2 + 1)
            self._rows[key] = val
        grid.setColumnMinimumWidth(0, 118)
        grid.setColumnMinimumWidth(2, 118)
        grid.setColumnStretch(1, 1)
        grid.setColumnStretch(3, 1)
        vbox.addLayout(grid)
        return section

    def _build_footer(self):
        footer = QFrame()
        footer.setObjectName("llm_footer")
        hbox = QHBoxLayout(footer)
        hbox.setContentsMargins(16, 10, 16, 10)
        hbox.setSpacing(8)

        note = QLabel(self._i18n.t("llm_auto_note"))
        note.setObjectName("dlg_sub")
        hbox.addWidget(note)
        hbox.addStretch()

        self._bench_btn = _icon_btn(self._i18n.t("btn_quick_bench"), "btn_green", "zap", "emerald", height=30, mode=self._theme_mode)
        self._bench_btn.clicked.connect(self._run_bench)
        hbox.addWidget(self._bench_btn)

        logs_btn = _icon_btn(self._i18n.t("btn_logs"), "btn", "terminal", "muted", height=30, mode=self._theme_mode)
        logs_btn.clicked.connect(self._open_logs)
        hbox.addWidget(logs_btn)

        refresh_btn = _icon_btn(self._i18n.t("btn_refresh"), "btn", "refresh", "muted", height=30, mode=self._theme_mode)
        refresh_btn.clicked.connect(self._refresh)
        hbox.addWidget(refresh_btn)

        close_btn = _icon_btn(self._i18n.t("btn_close"), "btn", height=30, mode=self._theme_mode)
        close_btn.clicked.connect(self.accept)
        hbox.addWidget(close_btn)
        return footer

    def _open_logs(self):
        LLMLogsDialog(self.llm, self, theme_watcher=self._theme_watcher, i18n=self._i18n).exec()

    def _run_bench(self):
        if self._benching or self.llm is None:
            return
        self._benching = True
        self._bench_btn.setEnabled(False)
        self._bench_btn.setText(self._i18n.t("btn_benching"))
        _set_pill(self._bench_lbl, "Running 128-token greedy smoke benchmark on local gufo…", "loading")
        self._bench_lbl.setVisible(True)
        self.adjustSize()

        def work():
            try:
                r = self.llm.run_quick_bench()
                dtps = r.get("decode_tps")
                ptps = r.get("prefill_tps")
                ttft = r.get("ttft_ms")
                acc = r.get("draft_acc")
                dn = r.get("draft_n")
                acc_str = f" · draft {acc}/{dn} ({100.0 * acc / dn:.0f}%)" if dn else ""
                hit_str = " · cache HIT" if r.get("cache_hit") else ""
                dtps_str = f"{dtps:.1f} tok/s decode" if dtps is not None else "done"
                msg = (
                    f"Bench: {dtps_str}"
                    + (f" · {ptps:.0f} tok/s prefill" if ptps else "")
                    + (f" · TTFT {ttft:.0f}ms" if ttft is not None else "")
                    + acc_str
                    + hit_str
                )
            except Exception as e:
                msg = f"Bench failed: {e}"
            if not self._closed:
                _safe_emit(self._bench_relay, "got", msg)

        Thread(target=work, daemon=True).start()

    def _apply_bench(self, msg):
        if self._closed:
            return
        self._benching = False
        self._bench_btn.setEnabled(True)
        self._bench_btn.setText(self._i18n.t("btn_quick_bench"))
        _set_pill(self._bench_lbl, msg, "stopped" if msg.startswith("Bench failed") else "serving")
        self._bench_lbl.setVisible(True)
        self._refresh()

    def _refresh(self):
        if self._fetching or self._closed or self.llm is None:
            return
        self._fetching = True

        def work():
            data = {}
            try:
                data = self.llm.get_metrics() or {}
            except Exception:
                data = {}
            if not self._closed:
                _safe_emit(self._relay, "got", data)
            else:
                self._fetching = False

        Thread(target=work, daemon=True).start()

    def _apply(self, data):
        if self._closed:
            return
        self._fetching = False
        if not data:
            return
        st = data.get("status") or "stopped"
        st_lbl = self._i18n.t(f"st_{st}") if st in ("serving", "loading", "stopped") else st
        _set_pill(self._status_pill, f"●  {st_lbl}", st)
        ver = data.get("engine_version") or "gufo"
        spec = data.get("spec_mode") or "AR"
        self._model_txt.setText(f"{data.get('model') or '--'}  ·  {ver} ({spec})")

        gtt_u, gtt_t, busy = data.get("gtt_used_gib"), data.get("gtt_total_gib"), data.get("gpu_busy_pct")
        self._cards["gpu"]._value.setText(f"{gtt_u:.1f} GiB" if gtt_u is not None else "--")
        sub_parts = []
        if gtt_t:
            sub_parts.append(f"of {gtt_t:.0f}G")
        if busy is not None:
            sub_parts.append(f"{busy}% busy")
        self._cards["gpu"]._sub.setText(" · ".join(sub_parts) if sub_parts else " ")

        ptps = data.get("predict_tps")
        self._cards["predict_tps"]._value.setText(f"{ptps:.1f} t/s" if ptps is not None else "--")
        acc_pct = data.get("spec_accept_pct")
        self._cards["predict_tps"]._sub.setText(
            f"{spec} · {acc_pct:.0f}% acc" if acc_pct is not None else f"{spec} mode"
        )

        chit = data.get("cache_hit_pct")
        dcache = data.get("disk_cache_gib")
        self._cards["cache"]._value.setText(f"{chit:.0f}%{self._i18n.t('hit_suffix')}" if chit is not None else "--")
        self._cards["cache"]._sub.setText(
            f"{self._i18n.t('disk_prefix')}{dcache:.1f} GiB" if dcache is not None else self._i18n.t("disk_cache")
        )

        pwr = data.get("apu_power_w")
        up = data.get("uptime_secs")
        self._cards["power_up"]._value.setText(f"{pwr:.1f} W" if pwr is not None else "--")
        self._cards["power_up"]._sub.setText(f"{self._i18n.t('up_prefix')}{_fmt_duration(up)}")

        def setv(k, text):
            if k in self._rows:
                self._rows[k].setText(text)

        setv("engine_info", f"{ver} · {spec}")
        flags = ["Q=1" if data.get("hw_queues_1") else "Q=default"]
        flags.append("NPU" if data.get("npu_passed") else "NPU-")
        if data.get("device_lost_total"):
            flags.append(f"lost:{data['device_lost_total']}")
        setv("hw_flags", " · ".join(flags))
        setv("requests", "--" if data.get("processing") is None else str(data["processing"]))
        setv("deferred", "--" if data.get("deferred") is None else str(data["deferred"]))
        setv("kv_ratio", "--" if data.get("kv_ratio") is None else f"{data['kv_ratio'] * 100:.1f}%")
        setv("context_length", "--" if data.get("context_length") is None else f"{data['context_length']:,}")
        setv("predict_total", "--" if data.get("predict_total") is None else f"{data['predict_total']:,}")
        ptot = data.get("prompt_total")
        pcac = data.get("prompt_cached_total")
        setv("prompt_total", "--" if ptot is None else f"{ptot:,} / {(pcac or 0):,}")
        setv("predict_tps_last", "--" if ptps is None else f"{ptps:.1f} tok/s")
        prtps = data.get("prompt_tps")
        setv("prompt_tps_last", "--" if prtps is None else f"{prtps:.0f} tok/s")
        sa, sd = data.get("spec_accepted_tokens"), data.get("spec_draft_tokens")
        setv("spec_stats", "--" if not sd else f"{sa:,}/{sd:,} ({acc_pct:.1f}%)")
        tpr = data.get("spec_tok_per_round")
        setv("spec_tpr", "--" if tpr is None else f"{tpr:.2f} tok/rnd")


class DashboardWindow(QWidget):
    """Precision dual-tab adaptive bilingual Hardware & AI Ops Command Center popup."""

    PROFILE_CODES = (
        "emergency", "battery", "efficient", "quiet",
        "balanced", "performance", "gaming", "maximum",
    )

    def __init__(
        self,
        power_ctrl,
        rgb_controller,
        config,
        notifier,
        display_ctrl=None,
        llm_ctrl=None,
        ops_mgr=None,
        theme_watcher=None,
        i18n=None,
    ):
        super().__init__()
        self.power = power_ctrl
        self.rgb = rgb_controller
        self.config = config
        self.notifier = notifier
        self.display = display_ctrl
        self.llm = llm_ctrl
        self.ops = ops_mgr
        self._theme_watcher = theme_watcher
        self._i18n = i18n or I18nManager(self)
        self._theme_mode = theme_watcher.mode if theme_watcher else detect_system_theme()

        self._profile_btns = {}
        self._uv_btns = {}
        self._bat_btns = {}
        self._rgb_buttons = []
        self._swatch_items = []
        self._clash_mode_btns = {}
        self._i18n_bindings = []
        self._i18n_tips = []
        self._llm_busy = False
        self._llm_refresh_inflight = False
        self._ops_busy = set()
        self._ops_refresh_inflight = False
        self._cached_hz = None
        self._ops_cards = {}
        self._last_llm_info = None
        self._last_ops_summary = None
        self._current_uv = None
        self._fan_curve_placeholder = "48:2,53:22,57:30,60:43,63:56,65:68,70:89,76:102"

        self._llm_action_relay = _BoolRelay()
        self._llm_action_relay.done.connect(self._on_llm_action_done)
        self._llm_status_relay = _DictRelay()
        self._llm_status_relay.got.connect(self._apply_llm_status)
        self._ops_status_relay = _DictRelay()
        self._ops_status_relay.got.connect(self._apply_ops_status)
        self._ops_done_relay = _TextRelay()
        self._ops_done_relay.got.connect(self._on_ops_action_done)
        self._jev_quick_relay = _TextRelay()
        self._jev_quick_relay.got.connect(self._on_jev_quick_test)
        self._rtr_quick_relay = _TextRelay()
        self._rtr_quick_relay.got.connect(self._on_rtr_quick_test)
        self._hw_refresh_relay = _DictRelay()
        self._hw_refresh_relay.got.connect(self._on_hw_action_done)

        self._tray_available = QSystemTrayIcon.isSystemTrayAvailable()
        self.setWindowTitle(DASHBOARD_WINDOW_TITLE)
        self.setWindowRole(DASHBOARD_WINDOW_ROLE)
        if self._tray_available:
            self.setWindowFlags(
                Qt.WindowType.FramelessWindowHint
                | Qt.WindowType.Tool
                | Qt.WindowType.WindowStaysOnTopHint
            )
        else:
            self.setWindowFlags(Qt.WindowType.FramelessWindowHint | Qt.WindowType.Window)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, False)
        self.setFixedWidth(524)

        self.setup_ui()
        self.apply_styles()
        self.apply_backend_state()
        self._i18n.changed.connect(self.apply_language)

    def _t(self, key):
        return self._i18n.t(key)

    def _bind(self, widget, key, tip_key=None):
        self._i18n_bindings.append((widget, key))
        if tip_key:
            self._i18n_tips.append((widget, tip_key))
            widget.setToolTip(self._t(tip_key))
        return widget

    def apply_language(self, _lang=None):
        for widget, key in self._i18n_bindings:
            widget.setText(self._t(key))
            widget.updateGeometry()
        for widget, tip_key in self._i18n_tips:
            widget.setToolTip(self._t(tip_key))
        if hasattr(self, "_nav_track"):
            self._nav_track.updateGeometry()
            self._nav_track.adjustSize()
        if self._last_llm_info:
            self._apply_llm_status(self._last_llm_info)
        if self._last_ops_summary:
            self._apply_ops_status(self._last_ops_summary)
        self.update_ui_states()
        if self.layout():
            self.layout().activate()
        self.adjustSize()

    def setup_ui(self):
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        shell = QFrame()
        shell.setObjectName("root_frame")
        root = QVBoxLayout(shell)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        root.addWidget(self._build_header())
        root.addWidget(self._build_stats_bar())

        self._stack = QStackedWidget()
        self._stack.setObjectName("page_wrap")
        self._stack.addWidget(self._build_hardware_page())
        self._stack.addWidget(self._build_ops_page())
        root.addWidget(self._stack)

        root.addWidget(self._build_footer())
        outer.addWidget(shell)

    # ------------------------------------------------------------------
    # Header & Top Telemetry Strip
    # ------------------------------------------------------------------
    def _build_header(self):
        header = QFrame()
        header.setObjectName("header")
        hbox = QHBoxLayout(header)
        hbox.setContentsMargins(16, 11, 12, 11)
        hbox.setSpacing(9)

        accent = QFrame()
        accent.setObjectName("accent_bar")
        accent.setFixedSize(3, 16)
        hbox.addWidget(accent)

        title = QLabel("ROG FLOW Z13")
        title.setObjectName("title_label")
        self._title_label = title
        hbox.addWidget(title)

        sub = self._bind(QLabel(self._t("sub_chip")), "sub_chip")
        sub.setObjectName("subtitle_label")
        hbox.addWidget(sub)

        hbox.addStretch()

        nav = QFrame()
        nav.setObjectName("nav_track")
        self._nav_track = nav
        nh = QHBoxLayout(nav)
        nh.setContentsMargins(3, 3, 3, 3)
        nh.setSpacing(2)

        self._nav_group = QButtonGroup(self)
        self._nav_group.setExclusive(True)
        for idx, key in [(0, "nav_hw"), (1, "nav_ops")]:
            btn = self._bind(QPushButton(self._t(key)), key)
            btn.setObjectName("nav_tab")
            btn.setCheckable(True)
            btn.setChecked(idx == 0)
            btn.setFixedHeight(24)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _, i=idx: self._switch_page(i))
            self._nav_group.addButton(btn, idx)
            nh.addWidget(btn)
        hbox.addWidget(nav)

        close_btn = QPushButton()
        close_btn.setObjectName("close_btn")
        set_themed_icon(close_btn, "close", "muted", 14, self._theme_mode)
        close_btn.setFixedSize(26, 26)
        close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        close_btn.clicked.connect(self._on_close_clicked)
        hbox.addWidget(close_btn)
        return header

    def _on_close_clicked(self):
        if self._tray_available:
            self.hide()
        else:
            self.close()

    def _switch_page(self, idx):
        self._stack.setCurrentIndex(idx)
        btn = self._nav_group.button(idx)
        if btn:
            btn.setChecked(True)
        if idx == 1:
            self._refresh_llm_state_async()
            self._refresh_ops_state_async()
        self.adjustSize()

    def _build_stats_bar(self):
        bar = QFrame()
        bar.setObjectName("stats_bar")
        grid = QGridLayout(bar)
        grid.setContentsMargins(14, 10, 14, 10)
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(8)

        self.stat_temp = self._stat_widget("stat_apu", "--°C")
        self.stat_fans = self._stat_widget("stat_fans", "--")
        self.stat_tdp = self._stat_widget("stat_tdp", "--")
        self.stat_gpu = self._stat_widget("stat_gpu", "--")
        self.stat_bat = self._stat_widget("stat_bat", "--%")
        self.stat_disp = self._stat_widget("stat_disp", "--Hz", interactive=True)
        self._i18n_tips.append((self.stat_disp, "tip_disp"))
        self.stat_disp.setToolTip(self._t("tip_disp"))
        self.stat_disp.mousePressEvent = lambda _e: self._toggle_refresh()

        cards = [
            self.stat_temp, self.stat_fans, self.stat_tdp,
            self.stat_gpu, self.stat_bat, self.stat_disp,
        ]
        for idx, w in enumerate(cards):
            grid.addWidget(w, idx // 3, idx % 3)
        return bar

    def _stat_widget(self, label_key, value, interactive=False):
        frame = QFrame()
        frame.setObjectName("stat_card_interactive" if interactive else "stat_card")
        if interactive:
            frame.setCursor(Qt.CursorShape.PointingHandCursor)
        vbox = QVBoxLayout(frame)
        vbox.setContentsMargins(11, 8, 11, 8)
        vbox.setSpacing(2)
        lbl = self._bind(QLabel(self._t(label_key)), label_key)
        lbl.setObjectName("stat_label")
        val = QLabel(value)
        val.setObjectName("stat_value")
        vbox.addWidget(lbl)
        vbox.addWidget(val)
        frame._value_lbl = val
        return frame

    def _make_card(self, title_key=None, compact=False):
        card = QFrame()
        card.setObjectName("card")
        v = QVBoxLayout(card)
        if compact:
            v.setContentsMargins(12, 7, 12, 8)
            v.setSpacing(6)
        else:
            v.setContentsMargins(13, 10, 13, 11)
            v.setSpacing(8)
        if title_key:
            lbl = self._bind(QLabel(self._t(title_key)), title_key)
            lbl.setObjectName("section_title")
            v.addWidget(lbl)
        return card, v

    # ------------------------------------------------------------------
    # Page 0: Hardware Control
    # ------------------------------------------------------------------
    def _build_hardware_page(self):
        page = QWidget()
        page.setObjectName("page_wrap")
        root = QVBoxLayout(page)
        root.setContentsMargins(14, 12, 14, 12)
        root.setSpacing(10)

        c_prof, v_prof = self._make_card("sec_perf")
        grid = QGridLayout()
        grid.setHorizontalSpacing(7)
        grid.setVerticalSpacing(7)
        for i, code in enumerate(self.PROFILE_CODES):
            pkey = f"prof_{code}"
            btn = self._bind(QPushButton(self._t(pkey)), pkey)
            btn.setObjectName("profile_btn")
            btn.setCheckable(True)
            btn.setFixedHeight(44)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            spec = POWER_PROFILES.get(code, {})
            if spec.get("tdp"):
                p1, p2, p3 = spec["tdp"]
                btn.setToolTip(f"PL1 {p1}W · PL2 {p2}W · PL3 {p3}W")
            else:
                tip_key = f"tip_{code}_stock" if code in ("quiet", "performance") else "tip_quiet_stock"
                self._i18n_tips.append((btn, tip_key))
                btn.setToolTip(self._t(tip_key))
            btn.clicked.connect(lambda _, c=code: self._set_profile(c))
            self._profile_btns[code] = btn
            grid.addWidget(btn, i // 4, i % 4)
        v_prof.addLayout(grid)
        root.addWidget(c_prof)

        c_sys, v_sys = self._make_card("sec_uv_sys")
        uv_row = QHBoxLayout()
        uv_row.setSpacing(6)
        for off in UNDERVOLT_PRESETS:
            btn = QPushButton(self._t("uv_stock") if off == 0 else str(off))
            if off == 0:
                self._bind(btn, "uv_stock")
            btn.setObjectName("pill_btn")
            btn.setCheckable(True)
            btn.setFixedHeight(28)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _, v=off: self._set_undervolt(v))
            self._uv_btns[off] = btn
            uv_row.addWidget(btn)
        v_sys.addLayout(uv_row)

        bat_row = QHBoxLayout()
        bat_row.setSpacing(6)
        for lim in [60, 80, 100]:
            btn = QPushButton(f"{lim}%")
            btn.setObjectName("pill_btn")
            btn.setCheckable(True)
            btn.setFixedHeight(28)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _, l=lim: self._set_charge_limit(l))
            self._bat_btns[lim] = btn
            bat_row.addWidget(btn)

        self._hz_btn = _icon_btn("180Hz", "pill_btn", height=28, mode=self._theme_mode)
        self._i18n_tips.append((self._hz_btn, "tip_disp"))
        self._hz_btn.setToolTip(self._t("tip_disp"))
        self._hz_btn.clicked.connect(self._toggle_refresh)
        bat_row.addWidget(self._hz_btn)

        self._od_btn = self._bind(_icon_btn(self._t("btn_overdrive"), "pill_btn", height=28, checkable=True, mode=self._theme_mode), "btn_overdrive")
        self._od_btn.clicked.connect(lambda checked: self._set_overdrive(checked))
        bat_row.addWidget(self._od_btn)

        self._bs_btn = self._bind(_icon_btn(self._t("btn_bootsfx"), "pill_btn", height=28, checkable=True, mode=self._theme_mode), "btn_bootsfx")
        self._bs_btn.clicked.connect(lambda checked: self._set_bootsound(checked))
        bat_row.addWidget(self._bs_btn)
        v_sys.addLayout(bat_row)
        root.addWidget(c_sys)

        c_rgb, v_rgb = self._make_card("sec_rgb")
        v_rgb.setSpacing(7)
        v_rgb.addWidget(self._build_color_row("rgb_keyboard", self.rgb.set_keyboard_color, self.rgb.turn_off_keyboard))
        v_rgb.addWidget(self._build_color_row("rgb_backlight", self.rgb.set_lightbar_color, self.rgb.turn_off_lightbar))

        fx_row = QHBoxLayout()
        fx_row.setSpacing(5)
        fx_row.addWidget(self._rgb_row_label("rgb_level"))
        for key, val in [("rgb_off", 0), ("rgb_low", 1), ("rgb_med", 2), ("rgb_high", 3)]:
            btn = self._bind(_icon_btn(self._t(key), "action_btn", height=24, mode=self._theme_mode), key)
            btn.clicked.connect(lambda _, v=val: self.rgb.set_keyboard_brightness(v))
            self._rgb_buttons.append(btn)
            fx_row.addWidget(btn)
        fx_row.addStretch()
        for key, fx in [("rgb_rainbow", "rainbow"), ("rgb_breathing", "breathing")]:
            btn = self._bind(_icon_btn(self._t(key), "action_btn", height=24, mode=self._theme_mode), key)
            btn.clicked.connect(lambda _, e=fx: self.rgb.set_keyboard_animation(e))
            self._rgb_buttons.append(btn)
            fx_row.addWidget(btn)
        v_rgb.addLayout(fx_row)
        root.addWidget(c_rgb)

        c_fan, v_fan = self._make_card("sec_fan")
        fan_row = QHBoxLayout()
        fan_row.setSpacing(6)
        self.curve_input = QLineEdit()
        self.curve_input.setPlaceholderText(self._fan_curve_placeholder)
        self.curve_input.setObjectName("curve_input")
        self.curve_input.setFixedHeight(28)
        fan_row.addWidget(self.curve_input, 1)

        self._fan_apply_btn = self._bind(_icon_btn(self._t("btn_apply"), "primary_btn", height=28, mode=self._theme_mode), "btn_apply")
        self._fan_apply_btn.clicked.connect(self._apply_fan_curve)
        fan_row.addWidget(self._fan_apply_btn)

        self._fan_reset_btn = self._bind(
            _icon_btn(self._t("btn_auto"), "action_btn", height=28, mode=self._theme_mode),
            "btn_auto",
            tip_key="tip_fan_auto",
        )
        self._fan_reset_btn.clicked.connect(lambda: Thread(target=self.power.reset_fan_curve, daemon=True).start())
        fan_row.addWidget(self._fan_reset_btn)
        v_fan.addLayout(fan_row)
        root.addWidget(c_fan)

        return page

    def _build_color_row(self, zone_key, apply_color, turn_off):
        row = QWidget()
        hbox = QHBoxLayout(row)
        hbox.setContentsMargins(0, 0, 0, 0)
        hbox.setSpacing(6)
        hbox.addWidget(self._rgb_row_label(zone_key))

        for color_name, hex_color in RGB_COLOR_PRESETS:
            hbox.addWidget(self._build_color_swatch(zone_key, color_name, hex_color, apply_color))

        hbox.addStretch()
        custom_btn = self._bind(_icon_btn(self._t("rgb_custom"), "action_btn", height=24, mode=self._theme_mode), "rgb_custom")
        custom_btn.clicked.connect(
            lambda _, zk=zone_key, cb=apply_color: self._pick_custom_color(self._t(zk), cb)
        )
        self._rgb_buttons.append(custom_btn)
        hbox.addWidget(custom_btn)

        off_btn = self._bind(_icon_btn(self._t("rgb_off"), "action_btn", height=24, mode=self._theme_mode), "rgb_off")
        off_btn.clicked.connect(turn_off)
        self._rgb_buttons.append(off_btn)
        hbox.addWidget(off_btn)
        return row

    def _build_color_swatch(self, zone_key, color_name, hex_color, apply_color):
        btn = QPushButton()
        btn.setToolTip(f"{self._t(zone_key)}: {color_name}")
        btn.setFixedSize(20, 20)
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        btn.clicked.connect(lambda _, value=hex_color: apply_color(value))
        self._swatch_items.append((btn, hex_color))
        self._rgb_buttons.append(btn)
        return btn

    def _style_swatches(self, mode):
        p = get_palette(mode)
        for btn, hex_color in self._swatch_items:
            btn.setStyleSheet(
                f"QPushButton {{ background-color: #{hex_color}; border: 2px solid {p['swatch_border']}; border-radius: 10px; padding: 0; }}"
                f"QPushButton:hover {{ border: 2px solid {p['swatch_hover']}; }}"
                f"QPushButton:pressed {{ border: 2px solid {p['accent']}; }}"
            )

    def _pick_custom_color(self, zone_label, apply_color):
        color = QColorDialog.getColor(QColor("#FFFFFF"), self, f"{zone_label}")
        if color.isValid():
            apply_color(color.name().lstrip("#").upper())

    def _rgb_row_label(self, key):
        lbl = self._bind(QLabel(self._t(key)), key)
        lbl.setObjectName("rgb_zone_label")
        lbl.setFixedWidth(62)
        return lbl

    # ------------------------------------------------------------------
    # Page 1: AI & Ops Control
    # ------------------------------------------------------------------
    def _build_ops_page(self):
        page = QWidget()
        page.setObjectName("page_wrap")
        outer = QVBoxLayout(page)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        scroll = QScrollArea()
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        body = QWidget()
        body.setObjectName("page_wrap")
        root = QVBoxLayout(body)
        root.setContentsMargins(14, 10, 14, 10)
        root.setSpacing(8)

        # Card 0: Z13 Smart AI Router (:8082)
        c_rtr, v_rtr = self._make_card(compact=True)
        v_rtr.setSpacing(6)
        rh = QHBoxLayout()
        rname = self._bind(QLabel(self._t("svc_router")), "svc_router")
        rname.setObjectName("svc_name")
        rh.addWidget(rname)
        rtr_pill = QLabel(self._t("st_checking"))
        rtr_pill.setObjectName("status_pill")
        rtr_pill.setFixedHeight(21)
        rh.addWidget(rtr_pill)
        rtr_sub = QLabel(":8082 · auto")
        rtr_sub.setObjectName("svc_sub")
        rtr_sub.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        rh.addWidget(rtr_sub, 1)
        v_rtr.addLayout(rh)

        rb = QHBoxLayout()
        rb.setSpacing(6)
        rtr_mon_btn = self._bind(_icon_btn(self._t("btn_router_mon"), "emerald_btn", "activity", "emerald", height=25, mode=self._theme_mode), "btn_router_mon")
        rtr_mon_btn.clicked.connect(lambda: self._open_ops_center(0))
        rtr_test_btn = self._bind(_icon_btn(self._t("btn_selftest"), "action_btn", "zap", "muted", height=25, mode=self._theme_mode), "btn_selftest")
        rtr_test_btn.clicked.connect(self._rtr_quick_test)
        self._rtr_test_btn = rtr_test_btn
        rtr_log_btn = self._bind(_icon_btn(self._t("btn_logs"), "action_btn", "terminal", "muted", height=25, mode=self._theme_mode), "btn_logs")
        rtr_log_btn.clicked.connect(
            lambda: OpsLogsDialog(
                self._t("logs_rtr_title"), self.ops.router.get_logs, theme_watcher=self._theme_watcher, i18n=self._i18n
            ).exec()
        )
        rtr_rst_btn = self._bind(_icon_btn(self._t("btn_restart"), "sky_btn", "refresh", "sky", height=25, mode=self._theme_mode), "btn_restart")
        rtr_rst_btn.clicked.connect(lambda: self._ops_quick_restart("router"))
        rb.addWidget(rtr_mon_btn)
        rb.addWidget(rtr_test_btn)
        rb.addStretch()
        rb.addWidget(rtr_log_btn)
        rb.addWidget(rtr_rst_btn)
        v_rtr.addLayout(rb)
        self._ops_cards["router"] = (rtr_pill, rtr_sub, rtr_rst_btn)
        root.addWidget(c_rtr)

        # Card 1: Muse Glimmer 1.5 (:8081)
        c_ms, v_ms = self._make_card(compact=True)
        v_ms.setSpacing(6)
        mh = QHBoxLayout()
        mname = self._bind(QLabel(self._t("svc_muse")), "svc_muse")
        mname.setObjectName("svc_name")
        mh.addWidget(mname)
        ms_pill = QLabel(self._t("st_checking"))
        ms_pill.setObjectName("status_pill")
        ms_pill.setFixedHeight(21)
        mh.addWidget(ms_pill)
        ms_sub = QLabel("glimmer_1_5 · 1M · :8081")
        ms_sub.setObjectName("svc_sub")
        ms_sub.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        mh.addWidget(ms_sub, 1)
        v_ms.addLayout(mh)

        mb_row = QHBoxLayout()
        mb_row.setSpacing(6)
        ms_mon_btn = self._bind(_icon_btn(self._t("btn_metrics"), "emerald_btn", "activity", "emerald", height=25, mode=self._theme_mode), "btn_metrics")
        ms_mon_btn.clicked.connect(lambda: self._open_ops_center(0))
        ms_log_btn = self._bind(_icon_btn(self._t("btn_logs"), "action_btn", "terminal", "muted", height=25, mode=self._theme_mode), "btn_logs")
        ms_log_btn.clicked.connect(
            lambda: OpsLogsDialog(
                self._t("logs_muse_title"), self.ops.muse.get_logs, theme_watcher=self._theme_watcher, i18n=self._i18n
            ).exec()
        )
        ms_start_btn = self._bind(_icon_btn(self._t("btn_start"), "action_btn", "play", "dim", height=25, mode=self._theme_mode), "btn_start")
        ms_start_btn.setEnabled(False)
        ms_start_btn.clicked.connect(lambda: self._muse_quick_action("start"))
        ms_stop_btn = self._bind(_icon_btn(self._t("btn_stop"), "action_btn", "stop", "dim", height=25, mode=self._theme_mode), "btn_stop")
        ms_stop_btn.setEnabled(False)
        ms_stop_btn.clicked.connect(lambda: self._muse_quick_action("stop"))
        ms_rst_btn = self._bind(_icon_btn(self._t("btn_restart"), "action_btn", "refresh", "dim", height=25, mode=self._theme_mode), "btn_restart")
        ms_rst_btn.setEnabled(False)
        ms_rst_btn.clicked.connect(lambda: self._muse_quick_action("restart"))
        self._muse_btns = (ms_start_btn, ms_stop_btn, ms_rst_btn)
        mb_row.addWidget(ms_mon_btn)
        mb_row.addWidget(ms_log_btn)
        mb_row.addStretch()
        mb_row.addWidget(ms_start_btn)
        mb_row.addWidget(ms_stop_btn)
        mb_row.addWidget(ms_rst_btn)
        v_ms.addLayout(mb_row)
        self._ops_cards["muse"] = (ms_pill, ms_sub, ms_rst_btn)
        root.addWidget(c_ms)

        # Card 2: gufo LLM (:8080)
        c_llm, v_llm = self._make_card(compact=True)
        v_llm.setSpacing(6)
        lh = QHBoxLayout()
        lname = self._bind(QLabel(self._t("svc_gufo")), "svc_gufo")
        lname.setObjectName("svc_name")
        lh.addWidget(lname)
        self.llm_pill = QLabel(self._t("st_checking"))
        self.llm_pill.setObjectName("status_pill")
        self.llm_pill.setFixedHeight(21)
        lh.addWidget(self.llm_pill)
        self.llm_status_lbl = QLabel(LLM_MODEL_ID)
        self.llm_status_lbl.setObjectName("svc_sub")
        self.llm_status_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        lh.addWidget(self.llm_status_lbl, 1)
        v_llm.addLayout(lh)

        lb = QHBoxLayout()
        lb.setSpacing(6)
        metrics_btn = self._bind(_icon_btn(self._t("btn_metrics"), "emerald_btn", "activity", "emerald", height=26, mode=self._theme_mode), "btn_metrics")
        metrics_btn.clicked.connect(self._llm_show_metrics)
        logs_btn = self._bind(_icon_btn(self._t("btn_logs"), "action_btn", "terminal", "muted", height=26, mode=self._theme_mode), "btn_logs")
        logs_btn.clicked.connect(self._llm_show_logs)
        start_btn = self._bind(_icon_btn(self._t("btn_start"), "action_btn", "play", "dim", height=26, mode=self._theme_mode), "btn_start")
        start_btn.setEnabled(False)
        start_btn.clicked.connect(lambda: self._llm_action("start"))
        stop_btn = self._bind(_icon_btn(self._t("btn_stop"), "action_btn", "stop", "dim", height=26, mode=self._theme_mode), "btn_stop")
        stop_btn.setEnabled(False)
        stop_btn.clicked.connect(lambda: self._llm_action("stop"))
        restart_btn = self._bind(_icon_btn(self._t("btn_restart"), "action_btn", "refresh", "dim", height=26, mode=self._theme_mode), "btn_restart")
        restart_btn.setEnabled(False)
        restart_btn.clicked.connect(lambda: self._llm_action("restart"))
        self._llm_btns = (metrics_btn, logs_btn, start_btn, stop_btn, restart_btn)
        lb.addWidget(metrics_btn)
        lb.addWidget(logs_btn)
        lb.addStretch()
        lb.addWidget(start_btn)
        lb.addWidget(stop_btn)
        lb.addWidget(restart_btn)
        v_llm.addLayout(lb)
        root.addWidget(c_llm)

        # Card 2: Jev / NPU (FLM)
        c_jev, v_jev = self._make_card(compact=True)
        v_jev.setSpacing(7)
        jh = QHBoxLayout()
        jname = self._bind(QLabel(self._t("svc_jev")), "svc_jev")
        jname.setObjectName("svc_name")
        jh.addWidget(jname)
        jev_pill = QLabel(self._t("st_checking"))
        jev_pill.setObjectName("status_pill")
        jev_pill.setFixedHeight(21)
        jh.addWidget(jev_pill)
        jev_sub = QLabel("d1-omni:2b · :52625")
        jev_sub.setObjectName("svc_sub")
        jev_sub.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        jh.addWidget(jev_sub, 1)
        v_jev.addLayout(jh)

        jb = QHBoxLayout()
        jb.setSpacing(6)
        jev_test_btn = self._bind(_icon_btn(self._t("btn_selftest"), "emerald_btn", "zap", "emerald", height=26, mode=self._theme_mode), "btn_selftest")
        jev_test_btn.clicked.connect(self._jev_quick_test)
        self._jev_test_btn = jev_test_btn
        jev_mgr_btn = self._bind(_icon_btn(self._t("btn_models"), "action_btn", "sliders", "muted", height=26, mode=self._theme_mode), "btn_models")
        jev_mgr_btn.clicked.connect(lambda: self._open_ops_center(1))
        jev_log_btn = self._bind(_icon_btn(self._t("btn_logs"), "action_btn", "terminal", "muted", height=26, mode=self._theme_mode), "btn_logs")
        jev_log_btn.clicked.connect(
            lambda: OpsLogsDialog(
                self._t("logs_jev_title"), self.ops.jev.get_logs, theme_watcher=self._theme_watcher, i18n=self._i18n
            ).exec()
        )
        jev_rst_btn = self._bind(_icon_btn(self._t("btn_restart"), "sky_btn", "refresh", "sky", height=26, mode=self._theme_mode), "btn_restart")
        jev_rst_btn.clicked.connect(lambda: self._ops_quick_restart("jev"))
        jb.addWidget(jev_test_btn)
        jb.addWidget(jev_mgr_btn)
        jb.addStretch()
        jb.addWidget(jev_log_btn)
        jb.addWidget(jev_rst_btn)
        v_jev.addLayout(jb)
        self._ops_cards["jev"] = (jev_pill, jev_sub, jev_rst_btn)
        root.addWidget(c_jev)

        # Optional Card 2b: MiniSkydive-Z13 Desktop Agent (:8790)
        if self.ops.skydive.is_installed():
            c_sky, v_sky = self._make_card(compact=True)
            v_sky.setSpacing(6)
            sh = QHBoxLayout()
            sname = self._bind(QLabel(self._t("svc_skydive")), "svc_skydive")
            sname.setObjectName("svc_name")
            sh.addWidget(sname)
            sky_pill = QLabel(self._t("st_checking"))
            sky_pill.setObjectName("status_pill")
            sky_pill.setFixedHeight(21)
            sh.addWidget(sky_pill)
            sky_sub = QLabel(f":{self.ops.skydive._port()} · silero · wayland")
            sky_sub.setObjectName("svc_sub")
            sky_sub.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            sh.addWidget(sky_sub, 1)
            v_sky.addLayout(sh)

            sb = QHBoxLayout()
            sb.setSpacing(6)
            sky_con_btn = self._bind(_icon_btn(self._t("btn_console"), "emerald_btn", "external", "emerald", height=25, mode=self._theme_mode), "btn_console")
            sky_con_btn.clicked.connect(lambda: self.ops.skydive.open_console())
            sky_log_btn = self._bind(_icon_btn(self._t("btn_logs"), "action_btn", "terminal", "muted", height=25, mode=self._theme_mode), "btn_logs")
            sky_log_btn.clicked.connect(
                lambda: OpsLogsDialog(
                    self._t("logs_skydive_title"), self.ops.skydive.get_logs, theme_watcher=self._theme_watcher, i18n=self._i18n
                ).exec()
            )
            sky_live_btn = self._bind(
                _icon_btn(self._t("btn_live_mode"), "action_btn", "shield", "dim", height=25, checkable=True, mode=self._theme_mode),
                "btn_live_mode",
                tip_key="tip_live_mode",
            )
            sky_live_btn.setEnabled(False)
            sky_live_btn.setChecked(self.ops.skydive.is_live_env_enabled())
            sky_live_btn.clicked.connect(lambda checked: self._skydive_set_live(checked))
            sky_start_btn = self._bind(_icon_btn(self._t("btn_start"), "action_btn", "play", "dim", height=25, mode=self._theme_mode), "btn_start")
            sky_start_btn.setEnabled(False)
            sky_start_btn.clicked.connect(lambda: self._skydive_quick_action("start"))
            sky_stop_btn = self._bind(_icon_btn(self._t("btn_stop"), "action_btn", "stop", "dim", height=25, mode=self._theme_mode), "btn_stop")
            sky_stop_btn.setEnabled(False)
            sky_stop_btn.clicked.connect(lambda: self._skydive_quick_action("stop"))
            sky_rst_btn = self._bind(_icon_btn(self._t("btn_restart"), "action_btn", "refresh", "dim", height=25, mode=self._theme_mode), "btn_restart")
            sky_rst_btn.setEnabled(False)
            sky_rst_btn.clicked.connect(lambda: self._skydive_quick_action("restart"))
            self._skydive_con_btn = sky_con_btn
            self._skydive_live_btn = sky_live_btn
            self._skydive_btns = (sky_start_btn, sky_stop_btn, sky_rst_btn)
            sb.addWidget(sky_con_btn)
            sb.addWidget(sky_log_btn)
            sb.addWidget(sky_live_btn)
            sb.addStretch()
            sb.addWidget(sky_start_btn)
            sb.addWidget(sky_stop_btn)
            sb.addWidget(sky_rst_btn)
            v_sky.addLayout(sb)
            self._ops_cards["skydive"] = (sky_pill, sky_sub, sky_rst_btn)
            root.addWidget(c_sky)

        # Optional Card 3: Clash (Mihomo) — shown only when installed on this host
        if self.ops.clash.is_installed():
            c_cl, v_cl = self._make_card(compact=True)
            v_cl.setSpacing(7)
            ch = QHBoxLayout()
            cname = self._bind(QLabel(self._t("svc_clash")), "svc_clash")
            cname.setObjectName("svc_name")
            ch.addWidget(cname)
            cl_pill = QLabel(self._t("st_checking"))
            cl_pill.setObjectName("status_pill")
            cl_pill.setFixedHeight(21)
            ch.addWidget(cl_pill)
            cl_sub = QLabel(":7897")
            cl_sub.setObjectName("svc_sub")
            cl_sub.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            ch.addWidget(cl_sub, 1)
            v_cl.addLayout(ch)

            cb = QHBoxLayout()
            cb.setSpacing(5)
            for mode in ("rule", "global", "direct"):
                mk = f"mode_{mode}"
                mb = self._bind(_icon_btn(self._t(mk), "action_btn", height=26, checkable=True, mode=self._theme_mode), mk)
                mb.setMinimumWidth(54)
                mb.clicked.connect(lambda _, m=mode: self._clash_quick_mode(m))
                self._clash_mode_btns[mode] = mb
                cb.addWidget(mb)
            cb.addStretch()
            cl_mgr_btn = self._bind(_icon_btn(self._t("btn_nodes"), "action_btn", "globe", "muted", height=26, mode=self._theme_mode), "btn_nodes")
            cl_mgr_btn.clicked.connect(lambda: self._open_ops_center("clash"))
            cl_log_btn = self._bind(_icon_btn(self._t("btn_logs"), "action_btn", "terminal", "muted", height=26, mode=self._theme_mode), "btn_logs")
            cl_log_btn.clicked.connect(
                lambda: OpsLogsDialog(
                    "Clash Logs (verge-mihomo)", self.ops.clash.get_logs, theme_watcher=self._theme_watcher, i18n=self._i18n
                ).exec()
            )
            cl_rst_btn = self._bind(_icon_btn(self._t("btn_restart"), "sky_btn", "refresh", "sky", height=26, mode=self._theme_mode), "btn_restart")
            cl_rst_btn.clicked.connect(lambda: self._ops_quick_restart("clash"))
            cb.addWidget(cl_mgr_btn)
            cb.addWidget(cl_log_btn)
            cb.addWidget(cl_rst_btn)
            v_cl.addLayout(cb)
            self._ops_cards["clash"] = (cl_pill, cl_sub, cl_rst_btn)
            root.addWidget(c_cl)

        # Optional Card 4: NodeBabyLink Mesh — shown only when installed on this host
        if self.ops.nblink.is_installed():
            c_nb, v_nb = self._make_card(compact=True)
            v_nb.setSpacing(7)
            nh = QHBoxLayout()
            nname = self._bind(QLabel(self._t("svc_nblink")), "svc_nblink")
            nname.setObjectName("svc_name")
            nh.addWidget(nname)
            nb_pill = QLabel(self._t("st_checking"))
            nb_pill.setObjectName("status_pill")
            nb_pill.setFixedHeight(21)
            nh.addWidget(nb_pill)
            nb_sub = QLabel("--")
            nb_sub.setObjectName("svc_sub")
            nb_sub.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            nh.addWidget(nb_sub, 1)
            v_nb.addLayout(nh)

            nb_b = QHBoxLayout()
            nb_b.setSpacing(6)
            nb_diag_btn = self._bind(_icon_btn(self._t("btn_diagnose"), "emerald_btn", "link", "emerald", height=26, mode=self._theme_mode), "btn_diagnose")
            nb_diag_btn.clicked.connect(lambda: self._open_ops_center("nblink"))
            nb_log_btn = self._bind(_icon_btn(self._t("btn_clean_logs"), "action_btn", "terminal", "muted", height=26, mode=self._theme_mode), "btn_clean_logs")
            nb_log_btn.clicked.connect(
                lambda: OpsLogsDialog(
                    self._t("logs_nb_title"), self.ops.nblink.get_logs, theme_watcher=self._theme_watcher, i18n=self._i18n
                ).exec()
            )
            nb_rst_btn = self._bind(_icon_btn(self._t("btn_restart"), "sky_btn", "refresh", "sky", height=26, mode=self._theme_mode), "btn_restart")
            nb_rst_btn.clicked.connect(lambda: self._ops_quick_restart("nblink"))
            nb_b.addWidget(nb_diag_btn)
            nb_b.addStretch()
            nb_b.addWidget(nb_log_btn)
            nb_b.addWidget(nb_rst_btn)
            v_nb.addLayout(nb_b)
            self._ops_cards["nblink"] = (nb_pill, nb_sub, nb_rst_btn)
            root.addWidget(c_nb)

        full_btn = self._bind(
            _icon_btn(self._t("btn_open_ops_full"), "primary_btn", "wrench", "accent", height=32, mode=self._theme_mode),
            "btn_open_ops_full",
        )
        full_btn.clicked.connect(lambda: self._open_ops_center(0))
        root.addWidget(full_btn)
        root.addStretch()
        scroll.setWidget(body)
        outer.addWidget(scroll)

        return page

    # ------------------------------------------------------------------
    # Footer
    # ------------------------------------------------------------------
    def _build_footer(self):
        footer = QFrame()
        footer.setObjectName("footer")
        hbox = QHBoxLayout(footer)
        hbox.setContentsMargins(14, 8, 14, 9)
        hbox.setSpacing(6)

        auto_btn = self._bind(
            _icon_btn(self._t("btn_auto_switch"), "footer_btn", "zap", "muted", height=26, checkable=True, mode=self._theme_mode),
            "btn_auto_switch",
        )
        auto_btn.setChecked(self.power.is_auto_enabled())
        auto_btn.toggled.connect(lambda checked: self.power.set_auto(checked))
        self._auto_btn = auto_btn
        hbox.addWidget(auto_btn)

        guard_btn = self._bind(
            _icon_btn(self._t("btn_batt_guard"), "footer_btn", "shield", "muted", height=26, checkable=True, mode=self._theme_mode),
            "btn_batt_guard",
            tip_key="tip_batt_guard",
        )
        guard_btn.setChecked(self.power.is_auto_stop_llm_enabled())
        guard_btn.toggled.connect(lambda checked: self.power.set_auto_stop_llm(checked))
        self._guard_btn = guard_btn
        hbox.addWidget(guard_btn)

        if self.ops is not None:
            ops_btn = self._bind(
                _icon_btn(self._t("btn_ops_center"), "footer_btn", "wrench", "muted", height=26, mode=self._theme_mode),
                "btn_ops_center",
            )
            ops_btn.clicked.connect(lambda: self._open_ops_center(0))
            hbox.addWidget(ops_btn)

        hbox.addStretch()

        lang_btn = self._bind(
            _icon_btn(self._t("btn_lang_toggle"), "footer_btn", height=26, mode=self._theme_mode),
            "btn_lang_toggle",
            tip_key="tip_lang_toggle",
        )
        lang_btn.setFixedWidth(34)
        lang_btn.clicked.connect(self._i18n.toggle)
        hbox.addWidget(lang_btn)

        ver_lbl = QLabel(f"v{VERSION}")
        ver_lbl.setObjectName("ver_label")
        hbox.addWidget(ver_lbl)
        return footer

    # ------------------------------------------------------------------
    # LLM & Ops Actions
    # ------------------------------------------------------------------
    def _llm_show_metrics(self):
        if self.llm is None or not self.llm.available:
            self.notifier.notify("AI Engine", "gufo container not found on this device.", "warning", 4000)
            return
        LLMMetricsDialog(self.llm, theme_watcher=self._theme_watcher, i18n=self._i18n).exec()

    def _llm_show_logs(self):
        if self.llm is None or not self.llm.available:
            return
        LLMLogsDialog(self.llm, theme_watcher=self._theme_watcher, i18n=self._i18n).exec()

    def _sync_llm_buttons(self):
        if self.llm is None or not hasattr(self, "_llm_btns"):
            return
        avail = bool(self.llm.available)
        metrics_btn, logs_btn, start_btn, stop_btn, restart_btn = self._llm_btns
        metrics_btn.setEnabled(avail)
        logs_btn.setEnabled(avail)
        st = (self._last_llm_info or {}).get("state", "stopped")
        sync_service_buttons(
            start_btn, stop_btn, restart_btn, st,
            mode=self._theme_mode, busy=self._llm_busy, avail=avail, compact=True,
        )

    def _llm_action(self, action):
        if self.llm is None or self._llm_busy:
            return
        self._llm_busy = True
        self._sync_llm_buttons()
        act_key = {"start": "st_starting", "stop": "st_stopping", "restart": "st_restarting"}.get(action, "st_loading")
        _set_pill(self.llm_pill, self._t(act_key), "loading")

        def work():
            ok = False
            try:
                ok = bool(getattr(self.llm, action)())
            except Exception:
                ok = False
            finally:
                _safe_emit(self._llm_action_relay, "done", ok)

        Thread(target=work, daemon=True).start()

    def _on_llm_action_done(self, _ok):
        self._llm_busy = False
        self._refresh_llm_state_async()

    def _refresh_llm_state_async(self):
        if self.llm is None or not hasattr(self, "llm_pill") or self._llm_busy or self._llm_refresh_inflight:
            return
        self._llm_refresh_inflight = True

        def work():
            try:
                avail = self.llm.available
                running = self.llm.is_running() if avail else False
                ok, _ = self.llm.get_health() if running else (False, "")
                txt = self.llm.get_status_text() if avail else "Not found"
                short_txt = txt.replace("Running · ", "").replace("Serving · ", "")
                _safe_emit(self._llm_status_relay, "got", {
                    "ok": ok,
                    "running": running,
                    "avail": avail,
                    "short_txt": short_txt,
                    "sub": LLM_MODEL_ID if ok else (txt if avail else "container not found"),
                    "state": "serving" if ok else ("loading" if running else "stopped"),
                })
            finally:
                self._llm_refresh_inflight = False

        Thread(target=work, daemon=True).start()

    def _apply_llm_status(self, info):
        if self._llm_busy or not hasattr(self, "llm_pill"):
            return
        self._last_llm_info = info
        st = info.get("state", "stopped")
        st_lbl = self._t(f"st_{st}") if st in ("serving", "loading", "stopped") else st
        short_txt = info.get("short_txt", "")
        pill_txt = f"{st_lbl} · {short_txt}" if (st == "serving" and short_txt and len(short_txt) <= 18) else st_lbl
        _set_pill(self.llm_pill, pill_txt, st)
        sub = info.get("sub", "--")
        if len(sub) > 34:
            sub = sub[:33] + "…"
        self.llm_status_lbl.setText(sub)
        self.llm_status_lbl.updateGeometry()
        self._sync_llm_buttons()

    def _open_ops_center(self, tab_idx=0):
        if self.ops is None:
            return
        OpsMaintenanceDialog(self.ops, initial_tab=tab_idx, theme_watcher=self._theme_watcher, i18n=self._i18n).exec()
        self._refresh_ops_state_async()

    def _jev_quick_test(self):
        if self.ops is None or "jev_test" in self._ops_busy:
            return
        self._ops_busy.add("jev_test")
        pill, _, _ = self._ops_cards["jev"]
        _set_pill(pill, self._t("st_testing"), "loading")

        def work():
            try:
                ok, txt = self.ops.jev.run_self_test()
                first_line = txt.splitlines()[1].strip() if ok and len(txt.splitlines()) > 1 else txt.splitlines()[0]
                _safe_emit(self._jev_quick_relay, "got", ("OK|" if ok else "ERR|") + first_line)
            finally:
                self._ops_busy.discard("jev_test")

        Thread(target=work, daemon=True).start()

    def _on_jev_quick_test(self, payload):
        kind, msg = payload.split("|", 1) if "|" in payload else ("ERR", payload)
        pill, sub, _ = self._ops_cards["jev"]
        if kind == "OK":
            _set_pill(pill, self._t("st_verified"), "serving")
            sub.setText(msg.replace("Latency: ", ""))
        else:
            _set_pill(pill, self._t("st_error"), "stopped")
            sub.setText(msg[:34])

    def _clash_quick_mode(self, mode):
        if self.ops is None:
            return

        def work():
            self.ops.clash.set_mode(mode)
            _safe_emit(self._ops_status_relay, "got", self.ops.get_compact_summary())

        Thread(target=work, daemon=True).start()

    def _rtr_quick_test(self):
        if self.ops is None or "rtr_test" in self._ops_busy:
            return
        self._ops_busy.add("rtr_test")
        pill, _, _ = self._ops_cards["router"]
        _set_pill(pill, self._t("st_testing"), "loading")

        def work():
            try:
                ok, txt = self.ops.router.run_self_test()
                lines = [l.strip() for l in txt.splitlines() if l.strip()]
                if ok:
                    summary = lines[1] if len(lines) > 1 else (lines[0] if lines else "OK")
                else:
                    fail_ln = next((l for l in lines if l.startswith("✗") or "fail" in l.lower() or "error" in l.lower()), None)
                    summary = fail_ln or (lines[-1] if lines else "Failed")
                _safe_emit(self._rtr_quick_relay, "got", ("OK|" if ok else "ERR|") + summary)
            finally:
                self._ops_busy.discard("rtr_test")

        Thread(target=work, daemon=True).start()

    def _on_rtr_quick_test(self, payload):
        kind, msg = payload.split("|", 1) if "|" in payload else ("ERR", payload)
        pill, sub, _ = self._ops_cards["router"]
        if kind == "OK":
            _set_pill(pill, self._t("st_verified"), "serving")
            sub.setText(msg[:38])
        else:
            _set_pill(pill, self._t("st_error"), "stopped")
            sub.setText(msg[:38])

    def _muse_quick_action(self, action):
        if self.ops is None or "muse" in self._ops_busy:
            return
        self._ops_busy.add("muse")
        pill, _, _ = self._ops_cards["muse"]
        act_key = {"start": "st_starting", "stop": "st_stopping", "restart": "st_restarting"}.get(action, "st_loading")
        _set_pill(pill, self._t(act_key), "loading")
        if hasattr(self, "_muse_btns"):
            s_b, st_b, r_b = self._muse_btns
            sync_service_buttons(s_b, st_b, r_b, "loading", mode=self._theme_mode, busy=True, compact=True)

        def work():
            try:
                self.ops.muse.service_action(action)
            except Exception:
                pass
            finally:
                _safe_emit(self._ops_done_relay, "got", "muse")

        Thread(target=work, daemon=True).start()

    def _skydive_quick_action(self, action):
        if self.ops is None or "skydive" in self._ops_busy or "skydive" not in self._ops_cards:
            return
        self._ops_busy.add("skydive")
        pill, _, _ = self._ops_cards["skydive"]
        act_key = {"start": "st_starting", "stop": "st_stopping", "restart": "st_restarting"}.get(action, "st_loading")
        _set_pill(pill, self._t(act_key), "loading")
        if hasattr(self, "_skydive_btns"):
            s_b, st_b, r_b = self._skydive_btns
            sync_service_buttons(s_b, st_b, r_b, "loading", mode=self._theme_mode, busy=True, compact=True)
        if hasattr(self, "_skydive_live_btn"):
            self._skydive_live_btn.setEnabled(False)
            self._skydive_live_btn._last_btn_style = None

        def work():
            try:
                self.ops.skydive.service_action(action)
            except Exception:
                pass
            finally:
                _safe_emit(self._ops_done_relay, "got", "skydive")

        Thread(target=work, daemon=True).start()

    def _skydive_set_live(self, enabled):
        if self.ops is None or "skydive" in self._ops_busy or "skydive" not in self._ops_cards:
            return
        self._ops_busy.add("skydive")
        pill, _, _ = self._ops_cards["skydive"]
        cur_st = ((self._last_ops_summary or {}).get("skydive") or {}).get("state", "stopped")
        if cur_st in ("serving", "loading"):
            _set_pill(pill, self._t("st_restarting"), "loading")
        if hasattr(self, "_skydive_btns"):
            s_b, st_b, r_b = self._skydive_btns
            sync_service_buttons(s_b, st_b, r_b, "loading", mode=self._theme_mode, busy=True, compact=True)
        if hasattr(self, "_skydive_live_btn"):
            self._skydive_live_btn.setEnabled(False)
            self._skydive_live_btn._last_btn_style = None

        def work():
            try:
                self.ops.skydive.set_live_mode(bool(enabled))
            except Exception:
                pass
            finally:
                _safe_emit(self._ops_done_relay, "got", "skydive")

        Thread(target=work, daemon=True).start()

    def _ops_quick_restart(self, key):
        if self.ops is None or key in self._ops_busy or key not in self._ops_cards:
            return
        cur = (self._last_ops_summary or {}).get(key) or {}
        st = cur.get("state", "stopped")
        if st == "not_installed":
            return
        action = "restart" if st in ("serving", "warning", "loading") else "start"
        self._ops_busy.add(key)
        pill, _, rst_btn = self._ops_cards[key]
        rst_btn.setEnabled(False)
        rst_btn._last_btn_style = None
        _set_pill(pill, self._t("st_restarting" if action == "restart" else "st_starting"), "loading")

        def work():
            try:
                if key == "router":
                    self.ops.router.service_action(action)
                elif key == "jev":
                    self.ops.jev.service_action(action)
                elif key == "clash":
                    self.ops.clash.service_action(action)
                elif key == "nblink":
                    self.ops.nblink.service_action(action)
            except Exception:
                pass
            finally:
                _safe_emit(self._ops_done_relay, "got", key)

        Thread(target=work, daemon=True).start()

    def _on_ops_action_done(self, key):
        self._ops_busy.discard(key)
        if key in self._ops_cards and key not in ("muse", "skydive"):
            btn = self._ops_cards[key][2]
            btn.setEnabled(True)
            btn._last_btn_style = None
        self._refresh_ops_state_async()

    def _refresh_ops_state_async(self):
        if self.ops is None or not self._ops_cards or self._ops_refresh_inflight:
            return
        self._ops_refresh_inflight = True

        def work():
            try:
                _safe_emit(self._ops_status_relay, "got", self.ops.get_compact_summary())
            except Exception:
                pass
            finally:
                self._ops_refresh_inflight = False

        Thread(target=work, daemon=True).start()

    def _apply_ops_status(self, summary):
        self._last_ops_summary = summary

        rtr = summary.get("router") or {}
        if "router" not in self._ops_busy and "rtr_test" not in self._ops_busy and "router" in self._ops_cards:
            pill, sub, rst_btn = self._ops_cards["router"]
            st = rtr.get("state", "stopped")
            installed = st != "not_installed"
            st_lbl = (
                self._t("st_not_installed") if not installed
                else self._t("st_degraded") if st == "warning"
                else (self._t(f"st_{st}") if st in ("serving", "loading", "stopped") else st.title())
            )
            b_up = rtr.get("backends_up", 0)
            _set_pill(pill, f"{st_lbl} · {b_up}/3" if st in ("serving", "warning") else st_lbl, "stopped" if not installed else st)
            sub.setText(
                f":{rtr.get('port', 8082)} · Q4:{rtr.get('routed_qwen4', 0)} M:{rtr.get('routed_muse', 0)} · warm:{rtr.get('warmups_ok', 0)}"
                if installed else self._t("st_not_installed")
            )
            running = st in ("serving", "warning", "loading")
            if hasattr(self, "_rtr_test_btn"):
                _set_btn_style(self._rtr_test_btn, "action_btn", running, "zap", "emerald" if running else "dim", 11, self._theme_mode)
            _set_btn_style(
                rst_btn,
                "sky_btn" if running else ("emerald_btn" if installed else "action_btn"),
                installed,
                "refresh" if running else "play",
                "sky" if running else ("emerald" if installed else "dim"),
                11,
                self._theme_mode,
            )
            rst_btn.setText(self._t("btn_restart" if running else "btn_start"))

        muse = summary.get("muse") or {}
        if "muse" not in self._ops_busy and "muse" in self._ops_cards:
            pill, sub, _ = self._ops_cards["muse"]
            st = muse.get("state", "stopped")
            installed = st != "not_installed"
            st_lbl = self._t("st_not_installed") if not installed else (self._t(f"st_{st}") if st in ("serving", "loading", "stopped") else st.title())
            _set_pill(pill, f"{st_lbl} · 1M" if st == "serving" else st_lbl, "stopped" if not installed else st)
            dtps = f" · {muse['decode_tps']:.0f}t/s" if muse.get("decode_tps") else ""
            sub.setText(f"glimmer_1_5 · :{muse.get('port', 8081)} · hit {muse.get('cache_hit_pct', 0):.0f}%{dtps}" if installed else self._t("st_not_installed"))
            if hasattr(self, "_muse_btns"):
                s_b, st_b, r_b = self._muse_btns
                sync_service_buttons(s_b, st_b, r_b, st, mode=self._theme_mode, busy=False, avail=installed, compact=True)

        jev = summary.get("jev") or {}
        if "jev" not in self._ops_busy and "jev" in self._ops_cards:
            pill, sub, rst_btn = self._ops_cards["jev"]
            st = jev.get("state", "stopped")
            installed = st != "not_installed"
            st_lbl = self._t("st_not_installed") if not installed else (self._t(f"st_{st}") if st in ("serving", "loading", "stopped") else st.title())
            _set_pill(pill, st_lbl, "stopped" if not installed else st)
            sub.setText(f"{jev.get('model', '--')} · :{jev.get('port', 52625)} · {jev.get('npu_platform', 'npu')}" if installed else self._t("st_not_installed"))
            running = st in ("serving", "loading")
            if hasattr(self, "_jev_test_btn"):
                _set_btn_style(self._jev_test_btn, "emerald_btn" if running else "action_btn", running, "zap", "emerald", 11, self._theme_mode)
            _set_btn_style(
                rst_btn,
                "sky_btn" if running else ("emerald_btn" if installed else "action_btn"),
                installed,
                "refresh" if running else "play",
                "sky" if running else ("emerald" if installed else "dim"),
                11,
                self._theme_mode,
            )
            rst_btn.setText(self._t("btn_restart" if running else "btn_start"))

        sky = summary.get("skydive") or {}
        if "skydive" not in self._ops_busy and "skydive" in self._ops_cards:
            pill, sub, _ = self._ops_cards["skydive"]
            st = sky.get("state", "stopped")
            installed = st != "not_installed"
            unit_ok = bool(sky.get("installed_unit", installed))
            dry_run = bool(sky.get("dry_run", True))
            live_env = bool(sky.get("live_env", not dry_run))
            st_lbl = self._t("st_not_installed") if not installed else (self._t(f"st_{st}") if st in ("serving", "loading", "stopped") else st.title())
            mode_tag = self._t("st_dry_run" if dry_run else "st_live")
            pill_state = "warning" if (st == "serving" and not dry_run) else ("stopped" if not installed else st)
            _set_pill(pill, f"{st_lbl} · {mode_tag}" if st == "serving" else st_lbl, pill_state)
            if st == "serving":
                cap_lbl = str(sky.get("capture_backend") or "--").replace("wayland_", "")
                vad_lbl = str(sky.get("vad_backend") or "--")
                sub.setText(f":{sky.get('port', 8790)} · {vad_lbl} · {cap_lbl}")
            else:
                sub.setText(f":{sky.get('port', 8790)} · {mode_tag}" if installed else self._t("st_not_installed"))
            if hasattr(self, "_skydive_con_btn"):
                _set_btn_style(self._skydive_con_btn, "emerald_btn" if st == "serving" else "action_btn", st == "serving", "external", "emerald" if st == "serving" else "dim", 11, self._theme_mode)
            if hasattr(self, "_skydive_live_btn"):
                self._skydive_live_btn.blockSignals(True)
                self._skydive_live_btn.setChecked(live_env)
                _set_btn_style(
                    self._skydive_live_btn,
                    "live_active_btn" if live_env else "action_btn",
                    unit_ok,
                    "zap" if live_env else "shield",
                    "white" if live_env else "muted",
                    11,
                    self._theme_mode,
                )
                self._skydive_live_btn.blockSignals(False)
            if hasattr(self, "_skydive_btns"):
                s_b, st_b, r_b = self._skydive_btns
                sync_service_buttons(s_b, st_b, r_b, st, mode=self._theme_mode, busy=False, avail=unit_ok, compact=True)

        clash = summary.get("clash") or {}
        if "clash" not in self._ops_busy and "clash" in self._ops_cards:
            pill, sub, rst_btn = self._ops_cards["clash"]
            st = clash.get("state", "stopped")
            m = clash.get("mode") or ""
            m_lbl = self._t(f"mode_{m}") if m in ("rule", "global", "direct") else m.title()
            _set_pill(pill, f"{m_lbl} · :{clash.get('mixed_port', 7897)}" if clash.get("active") else self._t("st_stopped"), st)
            node = clash.get("resolved_node") or clash.get("primary_now") or "--"
            if len(node) > 26:
                node = node[:25] + "…"
            sub.setText(node)
            running = bool(clash.get("active"))
            for mode, mb in self._clash_mode_btns.items():
                mb.blockSignals(True)
                mb.setEnabled(running)
                mb.setChecked(running and mode == m)
                mb.blockSignals(False)
            _set_btn_style(rst_btn, "sky_btn" if running else "emerald_btn", True, "refresh" if running else "play", "sky" if running else "emerald", 11, self._theme_mode)
            rst_btn.setText(self._t("btn_restart" if running else "btn_start"))

        nb = summary.get("nblink") or {}
        if "nblink" not in self._ops_busy and "nblink" in self._ops_cards:
            pill, sub, rst_btn = self._ops_cards["nblink"]
            st = nb.get("state", "stopped")
            if st == "warning":
                _set_pill(pill, self._t("st_frozen"), "warning")
            elif st == "serving":
                _set_pill(pill, self._t("st_online"), "serving")
            else:
                _set_pill(pill, self._t("st_stopped"), st)
            sub.setText(f"{nb.get('vpn_ip', '--')} · {nb.get('peer_count', 0)} {self._t('unit_peers')} · v{nb.get('version', '--')}")
            running = st in ("serving", "warning", "loading")
            _set_btn_style(rst_btn, "sky_btn" if running else "emerald_btn", True, "refresh" if running else "play", "sky" if running else "emerald", 11, self._theme_mode)
            rst_btn.setText(self._t("btn_restart" if running else "btn_start"))

    # ------------------------------------------------------------------
    # State, Styling, Positioning
    # ------------------------------------------------------------------
    def refresh_device_label(self):
        label = self.config.get_device_label()
        self._title_label.setText(label.split("(")[0].strip() or "ROG FLOW Z13")

    def apply_backend_state(self):
        power_available = self.power.available
        rgb_available = self.rgb.is_available()

        for btn in self._profile_btns.values():
            btn.setEnabled(power_available)
        for btn in self._uv_btns.values():
            btn.setEnabled(power_available)
        for btn in self._bat_btns.values():
            btn.setEnabled(power_available)
        self._od_btn.setEnabled(power_available)
        self._bs_btn.setEnabled(power_available)
        disp_avail = bool(self.display and self.display.available)
        self._hz_btn.setEnabled(disp_avail)
        if not disp_avail:
            self._hz_btn.setText("--Hz")
            self.stat_disp.setCursor(Qt.CursorShape.ArrowCursor)
        else:
            self.stat_disp.setCursor(Qt.CursorShape.PointingHandCursor)

        self.curve_input.setEnabled(power_available)
        self._fan_apply_btn.setEnabled(power_available)
        self._fan_reset_btn.setEnabled(power_available)
        self._auto_btn.setEnabled(power_available)

        for btn in self._rgb_buttons:
            btn.setEnabled(rgb_available)

        if self.llm is not None and hasattr(self, "_llm_btns"):
            self._sync_llm_buttons()

    def apply_styles(self):
        self.apply_theme(self._theme_mode)

    def apply_theme(self, mode):
        self._theme_mode = mode
        self.setStyleSheet(get_dashboard_qss(mode))
        self._style_swatches(mode)
        self._sync_llm_buttons()
        if self._last_ops_summary:
            self._apply_ops_status(self._last_ops_summary)
        retheme_icons(self, mode)
        self.adjustSize()

    def popup_near_tray(self, _tray_icon):
        screen = QApplication.screenAt(QCursor.pos()) or QApplication.primaryScreen()
        screen_geom = screen.availableGeometry()
        self.setMaximumHeight(max(480, screen_geom.height() - 16))
        self.adjustSize()
        x = max(screen_geom.left() + 8, screen_geom.right() - self.width() - 8)
        y = max(screen_geom.top() + 8, screen_geom.bottom() - self.height() - 8)
        self.move(x, y)
        if self.windowHandle() is not None:
            self.windowHandle().setPosition(x, y)

    def focusOutEvent(self, event):
        super().focusOutEvent(event)
        QTimer.singleShot(150, self._check_hide)

    def _check_hide(self):
        if not self._tray_available:
            return
        if QApplication.activeModalWidget() is not None:
            return
        if not self.isActiveWindow():
            self.hide()

    # ------------------------------------------------------------------
    # Hardware Actions
    # ------------------------------------------------------------------
    def _set_profile(self, code):
        def work():
            self.power.set_profile(code)
            _safe_emit(self._hw_refresh_relay, "got", {})
        Thread(target=work, daemon=True).start()

    def _update_profile_buttons(self):
        active = self.power.current_profile
        for code, btn in self._profile_btns.items():
            btn.setChecked(code == active)

    def _set_undervolt(self, offset):
        def work():
            ok = self.power.set_undervolt(offset)
            _safe_emit(self._hw_refresh_relay, "got", {"uv": offset} if ok else {})
        Thread(target=work, daemon=True).start()

    def _update_uv_buttons(self):
        for off, btn in self._uv_btns.items():
            btn.setChecked(self._current_uv == off)

    def _set_charge_limit(self, lim):
        def work():
            ok = self.power.set_charge_limit(lim)
            _safe_emit(self._hw_refresh_relay, "got", {"charge_limit": lim} if ok else {"charge_limit": self.power.get_charge_limit()})
        Thread(target=work, daemon=True).start()

    def _set_overdrive(self, checked):
        def work():
            ok = self.power.set_panel_overdrive(checked)
            if not ok:
                _safe_emit(self._hw_refresh_relay, "got", {"overdrive": bool(self.power.get_panel_overdrive())})
        Thread(target=work, daemon=True).start()

    def _set_bootsound(self, checked):
        def work():
            ok = self.power.set_boot_sound(checked)
            if not ok:
                _safe_emit(self._hw_refresh_relay, "got", {"boot_sound": bool(self.power.get_boot_sound())})
        Thread(target=work, daemon=True).start()

    def _toggle_refresh(self):
        if not self.display or not self.display.available:
            return
        def work():
            cur = self.display.get_current_rate()
            rates = self.display.get_refresh_rates() or [180, 60]
            target = min(rates) if (cur and cur >= max(rates)) else max(rates)
            if self.display.set_refresh(target):
                _safe_emit(self._hw_refresh_relay, "got", {"hz": target})
        Thread(target=work, daemon=True).start()

    def _on_hw_action_done(self, info):
        if not isinstance(info, dict):
            info = {}
        if "uv" in info:
            self._current_uv = info["uv"]
        if "charge_limit" in info and info["charge_limit"] is not None:
            for l, btn in self._bat_btns.items():
                btn.setChecked(l == info["charge_limit"])
        if "overdrive" in info:
            self._od_btn.blockSignals(True)
            self._od_btn.setChecked(bool(info["overdrive"]))
            self._od_btn.blockSignals(False)
        if "boot_sound" in info:
            self._bs_btn.blockSignals(True)
            self._bs_btn.setChecked(bool(info["boot_sound"]))
            self._bs_btn.blockSignals(False)
        if "hz" in info and info["hz"]:
            self._cached_hz = info["hz"]
            self.stat_disp._value_lbl.setText(f"{info['hz']}Hz")
            self._hz_btn.setText(f"{info['hz']}Hz")
        self._update_profile_buttons()
        self._update_uv_buttons()

    def _apply_fan_curve(self):
        curve = self.curve_input.text().strip()
        if curve:
            Thread(target=self.power.set_fan_curve, args=(curve,), daemon=True).start()

    def set_cached_uv(self, uv_val):
        self._current_uv = uv_val
        self._update_uv_buttons()

    def update_ui_states(self):
        try:
            t = self.power.get_live_telemetry()

            temp_s = f"{t['apu_temp_c']}°C" if t["apu_temp_c"] is not None else "--°C"
            pwr_s = f" · {t['apu_power_w']:.0f}W" if t["apu_power_w"] is not None else ""
            self.stat_temp._value_lbl.setText(f"{temp_s}{pwr_s}")

            f1, f2 = t["fan_cpu_rpm"], t["fan_gpu_rpm"]
            if f1 is not None and f2 is not None:
                self.stat_fans._value_lbl.setText(f"{f1} / {f2}")
            elif f1 is not None:
                self.stat_fans._value_lbl.setText(f"{f1}")
            else:
                self.stat_fans._value_lbl.setText("--")

            if t["pl1_w"] is not None:
                self.stat_tdp._value_lbl.setText(f"{t['pl1_w']}/{t['pl2_w']}/{t['pl3_w']}W")
            else:
                pk = f"prof_{self.power.current_profile}"
                self.stat_tdp._value_lbl.setText(self._t(pk).split("\n")[0] if self.power.current_profile in self.PROFILE_CODES else self.power.current_profile)

            if t["gtt_used_gib"] is not None and t["gtt_total_gib"]:
                b = f" · {t['gpu_busy_pct']}%" if t["gpu_busy_pct"] is not None else ""
                self.stat_gpu._value_lbl.setText(f"{t['gtt_used_gib']:.0f}/{t['gtt_total_gib']:.0f}G{b}")
            else:
                self.stat_gpu._value_lbl.setText("--")

            pct = t["battery_pct"]
            if pct is not None:
                src = self._t("bat_ac") if t["battery_plugged"] else (
                    f"-{t['battery_power_w']:.0f}W" if t["battery_power_w"] else self._t("bat_dc")
                )
                self.stat_bat._value_lbl.setText(f"{int(pct)}% · {src}")

            if self._cached_hz:
                self.stat_disp._value_lbl.setText(f"{self._cached_hz}Hz")
                self._hz_btn.setText(f"{self._cached_hz}Hz")

            if t["battery_limit"] is not None:
                for l, btn in self._bat_btns.items():
                    btn.setChecked(l == t["battery_limit"])
            if t["panel_overdrive"] is not None:
                self._od_btn.blockSignals(True)
                self._od_btn.setChecked(bool(t["panel_overdrive"]))
                self._od_btn.blockSignals(False)
            if t["boot_sound"] is not None:
                self._bs_btn.blockSignals(True)
                self._bs_btn.setChecked(bool(t["boot_sound"]))
                self._bs_btn.blockSignals(False)
        except Exception:
            pass

        self._update_profile_buttons()
        self._update_uv_buttons()
        self._auto_btn.blockSignals(True)
        self._auto_btn.setChecked(self.power.is_auto_enabled())
        self._auto_btn.blockSignals(False)
        self._guard_btn.blockSignals(True)
        self._guard_btn.setChecked(self.power.is_auto_stop_llm_enabled())
        self._guard_btn.blockSignals(False)
        self.apply_backend_state()
        self._refresh_llm_state_async()
        self._refresh_ops_state_async()


class CommandCenterApp(QSystemTrayIcon):
    def __init__(self, app):
        super().__init__()
        self.app = app
        self.config = ConfigManager()
        self.notifier = NotificationManager(self)
        self.rgb = RGBController(self.notifier)
        self.display = DisplayController(self.notifier)
        self.llm = LLMController(self.notifier)
        self.ops = OpsManager(self.notifier)
        self.theme_watcher = SystemThemeWatcher(self)
        self.i18n = I18nManager(self)
        self._ops_cache = {}
        self._llm_cache = {}
        self._hw_cache = {}
        self.power = PowerController(
            self.notifier,
            display_ctrl=self.display,
            rgb_ctrl=self.rgb,
            llm_ctrl=self.llm,
            muse_ctrl=self.ops.muse,
            skydive_ctrl=self.ops.skydive,
        )

        self.dashboard = DashboardWindow(
            self.power,
            self.rgb,
            self.config,
            self.notifier,
            display_ctrl=self.display,
            llm_ctrl=self.llm,
            ops_mgr=self.ops,
            theme_watcher=self.theme_watcher,
            i18n=self.i18n,
        )
        self.theme_watcher.changed.connect(self.dashboard.apply_theme)
        self.dashboard._llm_action_relay.done.connect(lambda _: self._trigger_bg_refresh(force=True))
        self._bg_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="cc-bg")
        self.app.aboutToQuit.connect(self.theme_watcher.stop)
        self.app.aboutToQuit.connect(self._cleanup_resources)

        self._bg_busy = False
        self._last_bg_ts = 0.0
        self._last_icon_key = None
        self._reload_requested = False
        self._bg_relay = _DictRelay()
        self._bg_relay.got.connect(self._apply_bg_refresh)
        self._force_refresh_relay = _BoolRelay()
        self._force_refresh_relay.done.connect(lambda _: self._trigger_bg_refresh(force=True))

        self.menu = QMenu()
        self.menu.aboutToShow.connect(self.setup_menu)
        self.setup_menu()
        self.setContextMenu(self.menu)

        self.activated.connect(self._on_activated)
        self.setToolTip(self.config.get_app_name())
        self.update_icon()
        self.show()

        self.timer = QTimer()
        self.timer.timeout.connect(self.poll_status)
        self.timer.start(3000)

        self._trigger_bg_refresh(force=True)
        self.notifier.notify("Dashboard Ready", f"{self.config.get_device_label()} v{VERSION}", "success", 2000)

    def _t(self, key):
        return self.i18n.t(key)

    def _build_color_icon(self, hex_color):
        pixmap = QPixmap(14, 14)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setBrush(QColor(f"#{hex_color}"))
        painter.setPen(QColor("#2a2a2a"))
        painter.drawEllipse(1, 1, 12, 12)
        painter.end()
        return QIcon(pixmap)

    def _open_custom_color_dialog(self, zone_label, apply_color):
        color = QColorDialog.getColor(QColor("#FFFFFF"), self.dashboard, f"{zone_label}")
        if color.isValid():
            apply_color(color.name().lstrip("#").upper())

    def _populate_static_color_menu(self, menu, zone_label, apply_color, turn_off):
        for color_name, hex_color in RGB_COLOR_PRESETS:
            action = QAction(color_name, menu)
            action.setIcon(self._build_color_icon(hex_color))
            action.triggered.connect(lambda _, value=hex_color: apply_color(value))
            menu.addAction(action)
        menu.addSeparator()
        menu.addAction(self._t("rgb_custom") + "…").triggered.connect(
            lambda _=False, zone=zone_label, cb=apply_color: self._open_custom_color_dialog(zone, cb)
        )
        menu.addAction(self._t("rgb_off")).triggered.connect(turn_off)

    def _run_bg_action(self, fn):
        def work():
            try:
                fn()
            finally:
                _safe_emit(self._force_refresh_relay, "done", True)
        Thread(target=work, daemon=True).start()

    def _cleanup_resources(self):
        try:
            self._bg_pool.shutdown(wait=False, cancel_futures=True)
        except Exception:
            pass
        clear_svg_icon_cache()

    def setup_menu(self):
        self.menu.clear()
        for child in list(self.menu.children()):
            if isinstance(child, (QMenu, QActionGroup)):
                child.setParent(None)
                child.deleteLater()
        power_available = self.power.available
        hw = self._hw_cache
        rgb_available = bool(hw.get("rgb_avail", self.rgb.is_available()))
        tmode = self.theme_watcher.mode
        ic_m = icon_color("muted", tmode)
        ic_g = icon_color("emerald", tmode)
        ic_s = icon_color("sky", tmode)

        act_open = self.menu.addAction(svg_icon("sliders", ic_m, 14), self._t("menu_open_dash"))
        act_open.triggered.connect(lambda _=False: QTimer.singleShot(0, self._show_dashboard))
        act_ops = self.menu.addAction(svg_icon("wrench", ic_m, 14), self._t("menu_open_ops"))
        act_ops.triggered.connect(lambda _=False: self._show_ops_center(0))
        self.menu.addSeparator()

        # --- 1. Hardware & Power (converged submenu, zero blocking I/O) ---
        cur_prof_lbl = self._t(f"prof_{self.power.current_profile}").split("\n")[0] if self.power.current_profile in DashboardWindow.PROFILE_CODES else self.power.current_profile
        hw_menu = self.menu.addMenu(svg_icon("zap", ic_m, 14), f"{self._t('menu_hw_group')} ({cur_prof_lbl})")

        profiles_menu = hw_menu.addMenu(svg_icon("zap", ic_m, 14), self._t("menu_profiles"))
        profile_group = QActionGroup(profiles_menu)
        for code in DashboardWindow.PROFILE_CODES:
            lbl = self._t(f"prof_{code}").replace("\n", " · ")
            a = QAction(lbl, profiles_menu)
            a.setCheckable(True)
            a.setChecked(self.power.current_profile == code)
            a.triggered.connect(lambda _, c=code: self.dashboard._set_profile(c))
            profile_group.addAction(a)
            profiles_menu.addAction(a)
        custom_profs = self.power.list_custom_profiles()
        if custom_profs:
            profiles_menu.addSeparator()
            for cname in custom_profs:
                a = QAction(f"★ {cname}", profiles_menu)
                a.setCheckable(True)
                a.setChecked(self.power.current_profile == cname)
                a.triggered.connect(lambda _, c=cname: self.dashboard._set_profile(c))
                profile_group.addAction(a)
                profiles_menu.addAction(a)
        profiles_menu.setEnabled(power_available)

        uv_menu = hw_menu.addMenu(svg_icon("cpu", ic_m, 14), self._t("menu_uv"))
        uv_group = QActionGroup(uv_menu)
        for off in UNDERVOLT_PRESETS:
            a = QAction(f"{self._t('uv_stock')} (0)" if off == 0 else f"CO {off}", uv_menu)
            a.setCheckable(True)
            a.setChecked(self.dashboard._current_uv == off)
            a.triggered.connect(lambda _, v=off: self.dashboard._set_undervolt(v))
            uv_group.addAction(a)
            uv_menu.addAction(a)
        uv_menu.setEnabled(power_available)

        disp_menu = hw_menu.addMenu(svg_icon("activity", ic_m, 14), self._t("menu_disp_sys"))
        if self.display and self.display.available:
            cur_hz = hw.get("cur_hz")
            for r in (hw.get("rates") or [180, 60]):
                a = QAction(f"{r} Hz", disp_menu)
                a.setCheckable(True)
                a.setChecked(cur_hz == r)
                a.triggered.connect(lambda _, hz=r: self._run_bg_action(lambda: self.display.set_refresh(hz)))
                disp_menu.addAction(a)
            disp_menu.addSeparator()
        od_act = QAction(self._t("btn_overdrive"), disp_menu)
        od_act.setCheckable(True)
        od_act.setChecked(bool(hw.get("overdrive", False)))
        od_act.triggered.connect(lambda c: self._run_bg_action(lambda: self.power.set_panel_overdrive(c)))
        od_act.setEnabled(power_available)
        disp_menu.addAction(od_act)
        bs_act = QAction(self._t("btn_bootsfx"), disp_menu)
        bs_act.setCheckable(True)
        bs_act.setChecked(bool(hw.get("boot_sound", False)))
        bs_act.triggered.connect(lambda c: self._run_bg_action(lambda: self.power.set_boot_sound(c)))
        bs_act.setEnabled(power_available)
        disp_menu.addAction(bs_act)

        batt_menu = hw_menu.addMenu(svg_icon("shield", ic_m, 14), self._t("menu_batt_limit"))
        cur_lim = hw.get("charge_limit")
        for lim in (60, 80, 100):
            a = QAction(f"{lim}%", batt_menu)
            a.setCheckable(True)
            a.setChecked(cur_lim == lim)
            a.triggered.connect(lambda _, v=lim: self._run_bg_action(lambda: self.power.set_charge_limit(v)))
            batt_menu.addAction(a)
        batt_menu.setEnabled(power_available)

        rgb_menu = hw_menu.addMenu(self._t("menu_rgb"))
        kb_menu = rgb_menu.addMenu(self._t("menu_kb_color"))
        self._populate_static_color_menu(kb_menu, self._t("rgb_keyboard"), self.rgb.set_keyboard_color, self.rgb.turn_off_keyboard)
        lb_menu = rgb_menu.addMenu(self._t("menu_lb_color"))
        self._populate_static_color_menu(lb_menu, self._t("rgb_backlight"), self.rgb.set_lightbar_color, self.rgb.turn_off_lightbar)
        bright_menu = rgb_menu.addMenu(self._t("menu_brightness"))
        for key, val in [("rgb_off", 0), ("rgb_low", 1), ("rgb_med", 2), ("rgb_high", 3)]:
            a = QAction(self._t(key), bright_menu)
            a.triggered.connect(lambda _, v=val: self.rgb.set_keyboard_brightness(v))
            bright_menu.addAction(a)
        rgb_menu.addAction(self._t("menu_rgb_off_all")).triggered.connect(self.rgb.turn_off)
        rgb_menu.setEnabled(rgb_available)

        hw_menu.addSeparator()
        auto_action = QAction(self._t("menu_auto_adjust"), hw_menu)
        auto_action.setCheckable(True)
        auto_action.setChecked(self.power.is_auto_enabled())
        auto_action.triggered.connect(lambda checked: self.power.set_auto(checked))
        auto_action.setEnabled(power_available)
        hw_menu.addAction(auto_action)

        # --- 2. AI Stack & Router (zero blocking I/O; reads cached snapshots) ---
        rtr_c = self._ops_cache.get("router") or {}
        muse_c = self._ops_cache.get("muse") or {}
        jev_c = self._ops_cache.get("jev") or {}
        sky_c = self._ops_cache.get("skydive") or {}
        llm_c = self._llm_cache

        rtr_st = rtr_c.get("state")
        muse_st = muse_c.get("state")
        jev_st = jev_c.get("state")
        sky_installed = self.ops.skydive.is_installed()
        sky_st = sky_c.get("state")
        llm_running = bool(llm_c.get("running", False))
        llm_ok = bool(llm_c.get("ok", False))
        llm_avail = bool(llm_c.get("avail", self.llm.available))

        ai_total = 4 + (1 if sky_installed else 0)
        ai_up = sum(
            1 for x in (
                rtr_st == "serving",
                llm_ok,
                muse_st == "serving",
                jev_st == "serving",
                sky_installed and sky_st == "serving",
            ) if x
        )
        ai_menu = self.menu.addMenu(svg_icon("cpu", ic_g, 14), f"{self._t('menu_ai_stack')} ({ai_up}/{ai_total})")

        # 2a. Z13 Router (:8082)
        rtr_installed = rtr_st != "not_installed"
        if rtr_st == "serving":
            rtr_sum = f"{rtr_c.get('backends_up', 0)}/3 · Q4:{rtr_c.get('routed_qwen4', 0)} M:{rtr_c.get('routed_muse', 0)}"
        elif rtr_st == "warning":
            rtr_sum = f"{self._t('st_degraded')} · {rtr_c.get('backends_up', 0)}/3"
        elif rtr_st == "stopped":
            rtr_sum = self._t("st_stopped")
        elif rtr_st == "not_installed":
            rtr_sum = self._t("st_not_installed")
        else:
            rtr_sum = "…"
        rtr_sub = ai_menu.addMenu(f"{self._t('menu_ai_router')} ({rtr_sum})")
        rtr_sub.addAction(self._t("menu_open_rtr_mon")).triggered.connect(lambda _=False: self._show_ops_center(0))
        rtr_sub.addAction(self._t("menu_view_logs")).triggered.connect(
            lambda _=False: OpsLogsDialog(
                self._t("logs_rtr_title"), self.ops.router.get_logs, theme_watcher=self.theme_watcher, i18n=self.i18n
            ).exec()
        )
        rtr_sub.addSeparator()
        rtr_run = rtr_st in ("serving", "loading", "warning")
        for lbl_k, act, en in [
            ("btn_start", "start", rtr_installed and not rtr_run),
            ("btn_stop", "stop", rtr_installed and rtr_run),
            ("btn_restart", "restart", rtr_installed and rtr_run),
        ]:
            a = rtr_sub.addAction(self._t(lbl_k))
            a.setEnabled(en)
            a.triggered.connect(lambda _=False, ac=act: self._run_bg_action(lambda: self.ops.router.service_action(ac)))

        # 2b. Qwen4-35B (:8080)
        if not llm_avail:
            llm_sum = self._t("st_not_installed")
        elif llm_ok:
            llm_sum = f"{self._t('st_serving')} · {llm_c.get('spec_mode', 'DFlash2')}"
        elif llm_running:
            llm_sum = self._t("st_loading")
        elif llm_c:
            llm_sum = self._t("st_stopped")
        else:
            llm_sum = "…"
        q4_sub = ai_menu.addMenu(f"{self._t('menu_ai_gufo')} ({llm_sum})")
        q4_sub.addAction(self._t("menu_metrics_bench")).triggered.connect(lambda _=False: self._show_llm_metrics())
        q4_sub.addAction(self._t("menu_view_logs")).triggered.connect(lambda _=False: self.dashboard._llm_show_logs())
        q4_sub.addSeparator()
        for lbl_k, act, en in [("btn_start", "start", not llm_running), ("btn_stop", "stop", llm_running), ("btn_restart", "restart", llm_running)]:
            a = q4_sub.addAction(self._t(lbl_k))
            a.setEnabled(en)
            a.triggered.connect(lambda _=False, ac=act: self.dashboard._llm_action(ac))
        q4_sub.setEnabled(llm_avail)

        # 2c. Muse Glimmer 1.5 (:8081)
        muse_installed = muse_st != "not_installed"
        if muse_st == "serving":
            muse_sum = f"{self._t('st_serving')} · 1M · hit {muse_c.get('cache_hit_pct', 0):.0f}%"
        elif muse_st == "stopped":
            muse_sum = self._t("st_stopped")
        elif muse_st == "not_installed":
            muse_sum = self._t("st_not_installed")
        else:
            muse_sum = "…"
        muse_sub = ai_menu.addMenu(f"{self._t('menu_ai_muse')} ({muse_sum})")
        muse_sub.addAction(self._t("menu_open_rtr_mon")).triggered.connect(lambda _=False: self._show_ops_center(0))
        muse_sub.addAction(self._t("menu_view_logs")).triggered.connect(
            lambda _=False: OpsLogsDialog(
                self._t("logs_muse_title"), self.ops.muse.get_logs, theme_watcher=self.theme_watcher, i18n=self.i18n
            ).exec()
        )
        muse_sub.addSeparator()
        muse_run = muse_st in ("serving", "loading")
        for lbl_k, act, en in [
            ("btn_start", "start", muse_installed and not muse_run),
            ("btn_stop", "stop", muse_installed and muse_run),
            ("btn_restart", "restart", muse_installed and muse_run),
        ]:
            a = muse_sub.addAction(self._t(lbl_k))
            a.setEnabled(en)
            a.triggered.connect(lambda _=False, ac=act: self._run_bg_action(lambda: self.ops.muse.service_action(ac)))

        # 2d. Jev NPU (:52625)
        jev_installed = jev_st != "not_installed"
        if jev_st == "serving":
            jev_sum = f"{jev_c.get('model', '--')} · :{jev_c.get('port', 52625)}"
        elif jev_st == "stopped":
            jev_sum = self._t("st_stopped")
        elif jev_st == "not_installed":
            jev_sum = self._t("st_not_installed")
        else:
            jev_sum = "…"
        jev_sub = ai_menu.addMenu(f"{self._t('svc_jev')} ({jev_sum})")
        jev_sub.addAction(self._t("menu_jev_manage")).triggered.connect(lambda _=False: self._show_ops_center(1))
        jev_sub.addAction(self._t("menu_view_logs")).triggered.connect(
            lambda _=False: OpsLogsDialog(
                self._t("logs_jev_title"), self.ops.jev.get_logs, theme_watcher=self.theme_watcher, i18n=self.i18n
            ).exec()
        )
        jev_rst_act = jev_sub.addAction(self._t("btn_restart"))
        jev_rst_act.setEnabled(jev_installed and jev_st in ("serving", "loading"))
        jev_rst_act.triggered.connect(
            lambda _=False: self._run_bg_action(lambda: self.ops.jev.service_action("restart"))
        )

        # 2e. Optional MiniSkydive-Z13 (:8790)
        if sky_installed:
            if sky_st == "serving":
                mode_lbl = self._t("st_dry_run" if sky_c.get("dry_run", True) else "st_live")
                sky_sum = f"{mode_lbl} · {sky_c.get('vad_backend', '--')}"
            elif sky_st == "stopped":
                sky_sum = self._t("st_stopped")
            elif sky_st == "loading":
                sky_sum = self._t("st_loading")
            else:
                sky_sum = "…"
            sky_sub = ai_menu.addMenu(f"{self._t('menu_ai_skydive').format(port=sky_c.get('port', 8790))} ({sky_sum})")
            con_act = sky_sub.addAction(self._t("menu_open_console"))
            con_act.setEnabled(sky_st == "serving")
            con_act.triggered.connect(lambda _=False: self.ops.skydive.open_console())
            sky_sub.addAction(self._t("menu_view_logs")).triggered.connect(
                lambda _=False: OpsLogsDialog(
                    self._t("logs_skydive_title"), self.ops.skydive.get_logs, theme_watcher=self.theme_watcher, i18n=self.i18n
                ).exec()
            )
            sky_unit_ok = bool(sky_c.get("installed_unit", False))
            sky_live_act = QAction(self._t("menu_skydive_live"), sky_sub)
            sky_live_act.setCheckable(True)
            sky_live_act.setEnabled(sky_unit_ok)
            sky_live_act.setChecked(bool(sky_c.get("live_env", False)))
            sky_live_act.triggered.connect(
                lambda c: self._run_bg_action(lambda: self.ops.skydive.set_live_mode(bool(c)))
            )
            sky_sub.addAction(sky_live_act)
            sky_sub.addSeparator()
            sky_run = sky_st in ("serving", "loading")
            for lbl_k, act, en in [
                ("btn_start", "start", sky_unit_ok and not sky_run),
                ("btn_stop", "stop", sky_unit_ok and sky_run),
                ("btn_restart", "restart", sky_unit_ok and sky_run),
            ]:
                a = sky_sub.addAction(self._t(lbl_k))
                a.setEnabled(en)
                a.triggered.connect(lambda _=False, ac=act: self._run_bg_action(lambda: self.ops.skydive.service_action(ac)))

        ai_menu.addSeparator()
        guard_act = QAction(self._t("menu_batt_autostop"), ai_menu)
        guard_act.setCheckable(True)
        guard_act.setChecked(self.power.is_auto_stop_llm_enabled())
        guard_act.triggered.connect(lambda c: self.power.set_auto_stop_llm(c))
        ai_menu.addAction(guard_act)

        # --- 3. Network & System (Optional Clash / NodeBabyLink + System Health) ---
        net_menu = self.menu.addMenu(svg_icon("globe", ic_s, 14), self._t("menu_net_sys"))
        has_optional_net = False

        if self.ops.clash.is_installed():
            has_optional_net = True
            clash_c = self._ops_cache.get("clash") or {}
            cm = clash_c.get("mode") or ""
            cm_lbl = self._t(f"mode_{cm}") if cm in ("rule", "global", "direct") else cm.title()
            clash_sum = (
                f"{cm_lbl} · :{clash_c.get('mixed_port', 7897)}"
                if clash_c.get("active")
                else (self._t("st_stopped") if clash_c else "…")
            )
            clash_sub = net_menu.addMenu(f"{self._t('tab_clash')} ({clash_sum})")
            clash_sub.addAction(self._t("menu_clash_manage")).triggered.connect(lambda _=False: self._show_ops_center("clash"))
            for m in ("rule", "global", "direct"):
                ma = QAction(f"{self._t('lbl_mode')}: {self._t(f'mode_{m}')}", clash_sub)
                ma.setCheckable(True)
                ma.setChecked(clash_c.get("mode") == m)
                ma.triggered.connect(
                    lambda _, mode=m: self._run_bg_action(lambda: self.ops.clash.set_mode(mode))
                )
                clash_sub.addAction(ma)
            clash_sub.addSeparator()
            clash_sub.addAction(self._t("btn_reload_yaml")).triggered.connect(
                lambda _=False: self._run_bg_action(self.ops.clash.reload_config)
            )
            clash_sub.addAction(self._t("btn_flush_cache")).triggered.connect(
                lambda _=False: self._run_bg_action(self.ops.clash.flush_caches_and_conns)
            )
            clash_sub.addAction(self._t("btn_open_verge")).triggered.connect(lambda _=False: self.ops.clash.launch_gui())
            clash_sub.addAction(self._t("btn_restart")).triggered.connect(
                lambda _=False: self._run_bg_action(lambda: self.ops.clash.service_action("restart"))
            )

        if self.ops.nblink.is_installed():
            has_optional_net = True
            nb_c = self._ops_cache.get("nblink") or {}
            nb_st = nb_c.get("state")
            if nb_st == "warning":
                nb_sum = f"{self._t('st_frozen')} · {nb_c.get('vpn_ip', '--')}"
            elif nb_st == "serving":
                nb_sum = f"{self._t('st_online')} · {nb_c.get('vpn_ip', '--')}"
            elif nb_st:
                nb_sum = self._t("st_stopped")
            else:
                nb_sum = "…"
            nb_sub = net_menu.addMenu(f"{self._t('svc_nblink')} ({nb_sum})")
            nb_sub.addAction(self._t("menu_nb_diag")).triggered.connect(lambda _=False: self._show_ops_center("nblink"))
            nb_sub.addAction(self._t("btn_clean_logs")).triggered.connect(
                lambda _=False: OpsLogsDialog(
                    self._t("logs_nb_title"), self.ops.nblink.get_logs, theme_watcher=self.theme_watcher, i18n=self.i18n
                ).exec()
            )
            nb_sub.addAction(self._t("btn_restart")).triggered.connect(
                lambda _=False: self._run_bg_action(lambda: self.ops.nblink.service_action("restart"))
            )

        if has_optional_net:
            net_menu.addSeparator()
        net_menu.addAction(self._t("menu_sys_health")).triggered.connect(lambda _=False: self._show_ops_center("sys"))

        self.menu.addSeparator()
        lang_menu = self.menu.addMenu(svg_icon("globe", ic_m, 14), self._t("menu_lang"))
        lang_group = QActionGroup(lang_menu)
        for pref, tkey in [("auto", "menu_lang_auto"), ("zh", "menu_lang_zh"), ("en", "menu_lang_en")]:
            la = QAction(self._t(tkey), lang_menu)
            la.setCheckable(True)
            la.setChecked(self.i18n.pref == pref)
            la.triggered.connect(lambda _, p=pref: self.i18n.set_pref(p))
            lang_group.addAction(la)
            lang_menu.addAction(la)

        self.menu.addAction(self._t("menu_quit")).triggered.connect(self.app.quit)

    def _show_dashboard(self):
        if not self.theme_watcher.monitor_alive:
            self.theme_watcher.refresh()
        self.dashboard.update_ui_states()
        self.dashboard.show()
        QTimer.singleShot(0, self._finalize_dashboard_show)

    def _show_llm_metrics(self):
        if not self.llm.available:
            self.notifier.notify("AI Engine", "gufo container not found on this device.", "warning", 4000)
            return
        LLMMetricsDialog(self.llm, theme_watcher=self.theme_watcher, i18n=self.i18n).exec()

    def _show_ops_center(self, tab_idx=0):
        OpsMaintenanceDialog(self.ops, initial_tab=tab_idx, theme_watcher=self.theme_watcher, i18n=self.i18n).exec()
        self._trigger_bg_refresh(force=True)

    def _finalize_dashboard_show(self):
        self.dashboard.popup_near_tray(self)
        self.dashboard.raise_()
        self.dashboard.activateWindow()

    def request_reload(self):
        """Async-signal-safe reload trigger; processed on the Qt main thread in poll_status."""
        self._reload_requested = True

    def reload_config(self):
        self.config.load_config()
        self.power._load_auto_config()
        self.setToolTip(self.config.get_app_name())
        self.dashboard.refresh_device_label()
        self.dashboard.update_ui_states()

    def _on_activated(self, reason):
        if reason in (
            QSystemTrayIcon.ActivationReason.Trigger,
            QSystemTrayIcon.ActivationReason.DoubleClick,
            QSystemTrayIcon.ActivationReason.Unknown,
        ):
            if self.dashboard.isVisible():
                self.dashboard.hide()
            else:
                QTimer.singleShot(50, self._show_dashboard)

    def update_icon(self):
        batt = self.power.get_battery_info()
        if not self.power.available:
            icon_name = "battery" if batt.get("plugged") is False else "ac"
        else:
            icon_name = "battery" if self.power.is_auto_enabled() and not batt.get("plugged") else "ac"
        if self.power.available and not self.power.is_auto_enabled():
            icon_name = {
                "emergency": "profile-b",
                "battery": "profile-b",
                "efficient": "profile-b",
                "quiet": "profile-b",
                "balanced": "profile-b",
                "performance": "profile-p",
                "gaming": "profile-g",
                "maximum": "profile-g",
            }.get(self.power.current_profile, "profile-c")

        label = {"battery": "B", "ac": "A", "profile-b": "B", "profile-p": "P", "profile-g": "G", "profile-c": "C"}.get(icon_name, "Z")
        color = {"profile-p": "#F43F5E", "profile-g": "#FB923C", "profile-c": "#A855F7", "battery": "#38BDF8", "ac": "#34D399"}.get(icon_name, "#94A3B8")
        icon_key = (label, color)
        if icon_key == self._last_icon_key:
            return
        self._last_icon_key = icon_key
        pixmap = QPixmap(TRAY_ICON_SIZE, TRAY_ICON_SIZE)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setBrush(QColor(color))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawEllipse(1, 1, TRAY_ICON_SIZE - 2, TRAY_ICON_SIZE - 2)
        painter.setPen(QColor("#fff"))
        font = painter.font()
        font.setBold(True)
        font.setPixelSize(TRAY_ICON_SIZE - 8)
        painter.setFont(font)
        painter.drawText(pixmap.rect(), Qt.AlignmentFlag.AlignCenter, label)
        painter.end()
        self.setIcon(QIcon(pixmap))

    def _trigger_bg_refresh(self, force=False):
        now = time.monotonic()
        if self._bg_busy or (not force and (now - self._last_bg_ts) < 15.0):
            return
        self._bg_busy = True
        self._last_bg_ts = now

        def work():
            try:
                if not self.theme_watcher.monitor_alive:
                    self.theme_watcher.refresh(from_worker=True)
                self.power.check_auto_switch()
                self.power.refresh_availability()
                if self.display is not None:
                    self.display.refresh_availability()
                rgb_avail = self.rgb.refresh_availability()
                llm_avail = self.llm.refresh_availability()
                llm_running = self.llm.is_running() if llm_avail else False
                llm_ok, _ = self.llm.get_health() if llm_running else (False, "")
                llm_meta = self.llm.get_engine_meta() if llm_avail else {}
                uv = self.power.get_undervolt()
                hw_snap = {
                    "rgb_avail": bool(rgb_avail),
                    "cur_hz": self.display.get_current_rate() if (self.display and self.display.available) else None,
                    "rates": self.display.get_refresh_rates() if (self.display and self.display.available) else [180, 60],
                    "overdrive": bool(self.power.get_panel_overdrive()) if self.power.available else False,
                    "boot_sound": bool(self.power.get_boot_sound()) if self.power.available else False,
                    "charge_limit": self.power.get_charge_limit() if self.power.available else None,
                }
                llm_snap = {
                    "avail": bool(llm_avail),
                    "running": bool(llm_running),
                    "ok": bool(llm_ok),
                    "spec_mode": llm_meta.get("spec_mode", "DFlash2"),
                }
                ops_snap = self.ops.get_compact_summary()
                _safe_emit(self._bg_relay, "got", {"uv": uv, "ops": ops_snap, "llm": llm_snap, "hw": hw_snap})
            except Exception:
                _safe_emit(self._bg_relay, "got", {})

        try:
            self._bg_pool.submit(work)
        except Exception:
            self._bg_busy = False

    def _apply_bg_refresh(self, info):
        self._bg_busy = False
        if "uv" in info:
            self.dashboard.set_cached_uv(info["uv"])
        if "llm" in info:
            self._llm_cache = info["llm"]
        if "hw" in info:
            self._hw_cache = info["hw"]
            if info["hw"].get("cur_hz"):
                self.dashboard._cached_hz = info["hw"]["cur_hz"]
        if "ops" in info:
            self._ops_cache = info["ops"]
            self.dashboard._apply_ops_status(info["ops"])

    def poll_status(self):
        try:
            if self._reload_requested:
                self._reload_requested = False
                self.reload_config()
            self.power.check_auto_switch_async()
            self.update_icon()
            self._trigger_bg_refresh()
            if self.dashboard.isVisible():
                self.dashboard.update_ui_states()
        except Exception:
            pass


def _acquire_instance_lock(lock_path):
    """Atomically acquire a non-blocking single-instance flock.

    Returns the open file object on success (caller MUST keep it alive until exit),
    or None if another instance already holds the lock.
    """
    fh = open(lock_path, "a+")
    try:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        fh.close()
        return None
    fh.seek(0)
    fh.truncate()
    fh.write(f"{os.getpid()}\n")
    fh.flush()
    return fh


def main():
    show_window = "--show" in sys.argv[1:]
    app = QApplication(sys.argv)
    signal.signal(signal.SIGINT, signal.SIG_DFL)

    # Single-instance guard: atomic flock eliminates boot-time TOCTOU races on QLocalServer.removeServer()
    instance_server = None
    sock_name = f"strix-halo-command-center-{os.getuid()}"
    runtime_dir = Path(os.environ.get("XDG_RUNTIME_DIR") or "/tmp")
    lock_fh = _acquire_instance_lock(runtime_dir / f"{sock_name}.lock")
    if lock_fh is None:
        if QLocalSocket is not None:
            for _ in range(5):
                probe = QLocalSocket()
                probe.connectToServer(sock_name)
                if probe.waitForConnected(200):
                    probe.write(b"show\n" if show_window else b"ping\n")
                    probe.flush()
                    probe.waitForBytesWritten(200)
                    probe.disconnectFromServer()
                    break
                time.sleep(0.1)
        sys.exit(0)
    app.aboutToQuit.connect(lock_fh.close)

    if QLocalSocket is not None and QLocalServer is not None:
        QLocalServer.removeServer(sock_name)
        instance_server = QLocalServer()
        instance_server.listen(sock_name)

    if not show_window and not QSystemTrayIcon.isSystemTrayAvailable():
        for _ in range(10):
            time.sleep(1)
            if QSystemTrayIcon.isSystemTrayAvailable():
                break

    has_tray = QSystemTrayIcon.isSystemTrayAvailable()
    app.setQuitOnLastWindowClosed(not has_tray)

    tray = CommandCenterApp(app)
    app.setApplicationName(tray.config.get_app_name())
    signal.signal(signal.SIGUSR1, lambda *_: tray.request_reload())

    if instance_server is not None:
        def _on_ipc():
            conn = instance_server.nextPendingConnection()
            if conn is None:
                return
            conn.waitForReadyRead(200)
            cmd = bytes(conn.readAll()).decode("utf-8", "ignore").strip()
            conn.close()
            if cmd == "show":
                QTimer.singleShot(0, tray._show_dashboard)
        instance_server.newConnection.connect(_on_ipc)
        app.aboutToQuit.connect(instance_server.close)

    if show_window or not has_tray:
        QTimer.singleShot(150, tray._show_dashboard)
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
